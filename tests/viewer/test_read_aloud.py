"""Read aloud: the voice runtime gets only the pinned archive; an external voice gets the text
only on this computer, and the built-in voice stands in for it when it fails."""

import base64
import hashlib
import io
import json
import tarfile
import threading
import wave
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, BinaryIO

import pytest
from viewer_rig import Rig

from chamberlain.connections.load import profile_path
from chamberlain.dictation.model import ModelFile
from chamberlain.readaloud import EXTERNAL_MAX_CHARS, MAX_CHARS
from chamberlain.readaloud import engine as readaloud
from chamberlain.readaloud.server import ServerReadAloud
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.viewer.read_aloud_api import ReadAloudAPI, external_voice


def packed_voice() -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:bz2") as archive:
        entry = tarfile.TarInfo(f"{readaloud.VOICE}/tokens.txt")
        entry.size = 3
        archive.addfile(entry, io.BytesIO(b"abc"))
    return out.getvalue()


class FakeVoice:
    def say(self, text: str, speed: float) -> tuple[Sequence[float], int]:
        return [0.0, 2.0, -2.0], 8000


@pytest.mark.parametrize("tampered", [False, True])
def test_only_the_pinned_archive_is_unpacked_and_spoken(tmp_path: Path, tampered: bool) -> None:
    served = packed_voice()
    pinned = hashlib.sha256(b"other" if tampered else served).hexdigest()

    def opener(url: str) -> AbstractContextManager[BinaryIO]:
        return io.BytesIO(served)

    voice = readaloud.LocalReadAloud(
        tmp_path,
        archive=ModelFile("voice.tar.bz2", len(served), pinned),
        opener=opener,
        voice_factory=lambda directory: FakeVoice(),
        runtime_ready=lambda: True,
    )
    voice.start_download()
    voice.wait_for_download(10)
    left = sorted(path.name for path in readaloud.voices_dir(tmp_path).iterdir())
    if tampered:
        assert voice.status().model == "failed"
        assert left == []
        with pytest.raises(ChamberlainError):
            voice.speak("Hello", 1.0)
        return
    assert voice.status().model == "ready"
    assert left == [readaloud.VOICE]
    with wave.open(io.BytesIO(voice.speak("Hello", 1.0))) as wav:
        assert (wav.getframerate(), wav.getnframes()) == (8000, 3)


class SpeechServer:
    """A loopback speech server that records each request and answers as told."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, Any]] = []
        self.answer: tuple[int, bytes] = (200, b"RIFF\x04\x00\x00\x00WAVE")
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.asked.append((self.path, json.loads(body)))
                status, content = outer.answer
                self.send_response(status)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def speech() -> Iterator[SpeechServer]:
    server = SpeechServer()
    try:
        yield server
    finally:
        server.server.shutdown()
        server.server.server_close()


class BuiltInVoice:
    def speak(self, text: str, speed: float) -> bytes:
        return b"cori"


def speak_externally(
    rig: Rig, address: str, text: str = "Water the plants.", engine: Any = None
) -> dict[str, Any]:
    """What the page gets for one passage when the profile names `address` and it asks for it."""
    path = profile_path(rig.ctx.data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"version: 1\nviewer:\n  read_aloud_server: {address}\n", encoding="utf-8")
    voice: Any = engine or BuiltInVoice()
    rig.serve(read_aloud=ReadAloudAPI(voice, external_voice(rig.ctx.data_root)))
    body = {"text": text, "speed": "slow", "voice": "server"}
    reply = rig.call("POST", "/api/read-aloud/speak", body)
    assert reply.status == 200, reply.body
    return reply.body


def test_an_external_voice_gets_the_speech_request_and_its_wav_is_played(
    rig: Rig, speech: SpeechServer
) -> None:
    reply = speak_externally(rig, speech.address)
    assert reply == {"audio": base64.b64encode(speech.answer[1]).decode("ascii")}
    assert speech.asked == [
        (
            "/v1/audio/speech",
            {
                "model": "tts-1",
                "input": "Water the plants.",
                "voice": "alloy",
                "speed": 0.85,
                "response_format": "wav",
            },
        )
    ]


@pytest.mark.parametrize("answer", [(500, b"out of memory"), (200, b'{"error": "no voice"}')])
def test_cori_reads_the_passage_when_the_external_voice_fails(
    rig: Rig, speech: SpeechServer, answer: tuple[int, bytes]
) -> None:
    speech.answer = answer
    reply = speak_externally(rig, speech.address)
    assert base64.b64decode(reply["audio"]) == b"cori"
    assert reply["notice"].endswith("; Cori is reading instead.")


class LimitedVoice:
    """Speaks only short lines, like the built-in voice, in a WAV of one sample per word."""

    def speak(self, text: str, speed: float) -> bytes:
        assert len(text) <= MAX_CHARS
        assert "\n" not in text
        out = io.BytesIO()
        with wave.open(out, "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(8000)
            writer.writeframes(b"\0\0" * len(text.split()))
        return out.getvalue()


def test_cori_reads_a_long_external_passage_line_by_line(rig: Rig, speech: SpeechServer) -> None:
    speech.answer = (500, b"")
    lines = ["Water the plants."] * 3 + ["Then the ferns."] * 3
    text = "\n".join(" ".join([line] * 15) for line in lines)
    assert MAX_CHARS < len(text) <= EXTERNAL_MAX_CHARS
    reply = speak_externally(rig, speech.address, text, LimitedVoice())
    with wave.open(io.BytesIO(base64.b64decode(reply["audio"]))) as wav:
        assert wav.getnframes() == 3 * 45 + 3 * 45
    assert "Cori is reading instead" in reply["notice"]


@pytest.mark.parametrize(
    "address",
    ["http://192.0.2.1:8880", "http://127.0.0.1.example.org", "http://127.0.0.1@example.org"],
)
def test_text_is_never_sent_off_this_computer(address: str) -> None:
    with pytest.raises(ChamberlainError) as refused:
        ServerReadAloud(address).speak("Water the plants.", 1.0)
    assert refused.value.code is ErrorCode.CONFIG_INVALID
