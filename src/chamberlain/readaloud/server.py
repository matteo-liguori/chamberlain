"""The external voice: a speech server of the owner's own, on this computer.

Chamberlain only sends it text, one passage at a time, in the common OpenAI speech request, and
takes a WAV back. What runs behind the address is the owner's: nothing here installs, starts or
manages it. Only a loopback address is accepted, so the report never leaves the computer.
"""

import http.client
import json
import logging
from urllib.parse import urlsplit

from chamberlain.schema.errors import ChamberlainError, ErrorCode

log = logging.getLogger(__name__)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
CONNECT_SECONDS = 2.0
READ_SECONDS = 90.0
"""A big voice on a graphics card can take a minute over a long passage; with the built-in
voice's turn after it, still inside the `SPEAK_TIMEOUT_MS` the page waits."""
MAX_WAV_BYTES = 50_000_000


class ServerReadAloud:
    """`Speaker` backed by `<address>/v1/audio/speech`.

    `http.client` follows no redirect and uses no system proxy, so the text goes to the loopback
    address and nowhere else.
    """

    def __init__(self, address: str, model: str | None = None, voice: str | None = None) -> None:
        self._address = address
        self._model = model or "tts-1"
        self._voice = voice or "alloy"

    def speak(self, text: str, speed: float) -> bytes:
        host, port, path = _loopback_target(self._address)
        body = json.dumps(
            {
                "model": self._model,
                "input": text,
                "voice": self._voice,
                "speed": speed,
                "response_format": "wav",
            }
        ).encode("utf-8")
        connection = http.client.HTTPConnection(host, port, timeout=CONNECT_SECONDS)
        try:
            connection.connect()
            connection.sock.settimeout(READ_SECONDS)
            connection.request("POST", path, body, {"Content-Type": "application/json"})
            response = connection.getresponse()
            status, wav = response.status, response.read(MAX_WAV_BYTES + 1)
        except (OSError, http.client.HTTPException) as error:
            raise _unavailable("The external voice could not be reached.", repr(error)) from None
        finally:
            connection.close()
        if status != 200:
            raise _unavailable("The external voice answered with an error.", f"HTTP {status}")
        if len(wav) > MAX_WAV_BYTES or wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
            raise _unavailable("The external voice did not send back a WAV.", f"{len(wav)} bytes")
        return wav


def _loopback_target(address: str) -> tuple[str, int, str]:
    """Where to connect and what to ask for; `config.invalid` for any address off this computer."""
    try:
        parts = urlsplit(address)
        host, port = parts.hostname, parts.port or 80
    except ValueError:
        host, port, parts = None, 0, None
    if parts is None or parts.scheme != "http" or host not in LOOPBACK_HOSTS:
        raise ChamberlainError(
            ErrorCode.CONFIG_INVALID,
            "The external voice must be an http address on this computer "
            "(127.0.0.1, ::1 or localhost).",
            field="viewer.read_aloud_server",
        )
    return host, port, parts.path.rstrip("/") + "/v1/audio/speech"


def _unavailable(message: str, detail: str) -> ChamberlainError:
    log.warning("external voice: %s %s", message, detail)
    return ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, message, detail=detail)
