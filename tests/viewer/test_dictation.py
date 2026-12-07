"""Voice input in the viewer: what the transcribe route refuses, and that a long transcription
leaves the rest of the viewer answering (05-grants.md G-23). A fake engine stands in for speech.
"""

import http.client
import io
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from test_server import serving
from viewer_rig import Rig

from chamberlain.dictation import MAX_WAV_BYTES, DictationStatus, Transcript
from chamberlain.surface.viewer import server
from chamberlain.surface.viewer.dictation_api import DictationAPI
from support.wsgi import HOST, ORIGIN

WAV = b"RIFF" + (36).to_bytes(4, "little") + b"WAVEfmt " + bytes(32)
READY = DictationStatus(
    True, "ready", None, 1_000_000, "Fake model", "example.org/fake", None, None
)


class FakeEngine:
    def __init__(self, hold: threading.Event | None = None) -> None:
        self.hold = hold
        self.entered = threading.Event()
        self.heard: list[int] = []

    def status(self) -> DictationStatus:
        return READY

    def start_download(self) -> DictationStatus:
        return READY

    def transcribe(self, wav: bytes) -> Transcript:
        self.heard.append(len(wav))
        self.entered.set()
        if self.hold is not None:
            self.hold.wait(10)
        return Transcript("hello there", "cpu", 0.5)


class Unread(io.BytesIO):
    def read(self, size: int | None = -1) -> bytes:
        raise AssertionError("an oversize recording must be refused before it is read")


def post_wav(
    rig: Rig,
    body: bytes | io.BytesIO,
    *,
    length: int,
    content_type: str = "audio/wav",
    token: str | None = None,
) -> tuple[int, dict[str, Any]]:
    environ: dict[str, Any] = {
        "REQUEST_METHOD": "POST",
        "PATH_INFO": "/api/dictation/transcribe",
        "QUERY_STRING": "",
        "REMOTE_ADDR": "127.0.0.1",
        "HTTP_HOST": HOST,
        "HTTP_ORIGIN": ORIGIN,
        "HTTP_X_CHAMBERLAIN_TOKEN": token or rig.token,
        "CONTENT_TYPE": content_type,
        "CONTENT_LENGTH": str(length),
        "wsgi.input": io.BytesIO(body) if isinstance(body, bytes) else body,
    }
    seen: dict[str, Any] = {}

    def start_response(status: str, *_: Any) -> None:
        seen["status"] = int(status.split()[0])

    chunks = b"".join(rig.viewer(environ, start_response))
    return seen["status"], json.loads(chunks)


def test_g23_an_oversize_recording_is_refused_before_it_is_read(rig: Rig) -> None:
    engine = FakeEngine()
    rig.viewer = type(rig.viewer)(
        lambda: rig.app.context,
        token=rig.token,
        origin=ORIGIN,
        dictation=DictationAPI(engine),
    )
    status, data = post_wav(rig, Unread(), length=MAX_WAV_BYTES + 1)
    assert status == 413
    assert engine.heard == []
    assert "too long" in data["message"]


def test_g23_a_json_body_is_not_a_recording_and_a_wav_is_transcribed(rig: Rig) -> None:
    engine = FakeEngine()
    rig.viewer = type(rig.viewer)(
        lambda: rig.app.context,
        token=rig.token,
        origin=ORIGIN,
        dictation=DictationAPI(engine),
    )
    assert post_wav(rig, WAV, length=len(WAV), content_type="application/json")[0] == 415
    assert engine.heard == []
    status, data = post_wav(rig, WAV, length=len(WAV))
    assert (status, data) == (200, {"text": "hello there", "device": "cpu", "seconds": 0.5})


def test_g23_a_running_transcription_does_not_stop_the_viewer_answering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    engine = FakeEngine(release)
    monkeypatch.setattr(server, "local_engine", lambda root, wrap: engine)
    with serving(tmp_path / "data", []) as (viewer, _):
        token = (tmp_path / "data" / "run" / "viewer.token").read_text(encoding="utf-8")
        base = {"Host": f"127.0.0.1:{viewer.port}", "X-Chamberlain-Token": token}
        answer: dict[str, Any] = {}

        def upload() -> None:
            conn = http.client.HTTPConnection("127.0.0.1", viewer.port, timeout=15)
            headers = {**base, "Origin": viewer.origin, "Content-Type": "audio/wav"}
            conn.request("POST", "/api/dictation/transcribe", body=WAV, headers=headers)
            reply = conn.getresponse()
            answer["status"], answer["body"] = reply.status, json.loads(reply.read())
            conn.close()

        uploading = threading.Thread(target=upload)
        uploading.start()
        try:
            assert engine.entered.wait(10)
            conn = http.client.HTTPConnection("127.0.0.1", viewer.port, timeout=5)
            conn.request("GET", "/api/overview", headers=base)
            assert conn.getresponse().status == 200
            conn.close()
        finally:
            release.set()
            uploading.join(10)
        assert answer["status"] == 200
        assert answer["body"]["text"] == "hello there"


def test_g17_a_refused_recording_upload_is_audited_though_it_runs_off_the_serving_thread(
    rig: Rig,
) -> None:
    result: list[int] = []
    thread = threading.Thread(
        target=lambda: result.append(post_wav(rig, WAV, length=len(WAV), token="wrong")[0])
    )
    thread.start()
    thread.join(10)
    assert result == [403]
    assert rig.rows("SELECT * FROM audit_log WHERE kind = 'confirm.rejected'") == []
    rig.viewer.write_refusals()  # the server does this on the serving thread
    rows = rig.rows("SELECT summary FROM audit_log WHERE kind = 'confirm.rejected'")
    assert [row["summary"] for row in rows] == [
        "403 POST /api/dictation/transcribe: token invalid."
    ]
