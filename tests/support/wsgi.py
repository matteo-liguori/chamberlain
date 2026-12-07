"""One request through a `ViewerApp`'s WSGI interface, with no socket."""

import io
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

ORIGIN = "http://127.0.0.1:5555"
HOST = "127.0.0.1:5555"


@dataclass(frozen=True)
class Response:
    status: int
    body: dict[str, Any]
    headers: dict[str, str]
    raw: bytes


def call(
    viewer: Callable[[dict[str, Any], Callable[..., object]], Iterable[bytes]],
    secret: str,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    token: str | None = "",
    origin: str | None = ORIGIN,
    host: str | None = HOST,
    remote: str = "127.0.0.1",
    content_type: str | None = "application/json",
    headers: Mapping[str, str] | None = None,
) -> Response:
    """The viewer's reply; `token` is "" for the right `secret`, None for none, else wrong."""
    payload = json.dumps(body).encode() if body is not None else b""
    target, _, query = path.partition("?")
    environ: dict[str, Any] = {
        "REQUEST_METHOD": method,
        "PATH_INFO": target,
        "QUERY_STRING": query,
        "REMOTE_ADDR": remote,
        "CONTENT_LENGTH": str(len(payload)),
        "wsgi.input": io.BytesIO(payload),
    }
    if host is not None:
        environ["HTTP_HOST"] = host
    if token is not None:
        environ["HTTP_X_CHAMBERLAIN_TOKEN"] = secret if token == "" else token
    if origin is not None:
        environ["HTTP_ORIGIN"] = origin
    if content_type is not None:
        environ["CONTENT_TYPE"] = content_type
    for name, value in (headers or {}).items():
        environ["HTTP_" + name.upper().replace("-", "_")] = value
    seen: dict[str, Any] = {}

    def start_response(status: str, response_headers: list[tuple[str, str]], *_: Any) -> None:
        seen["status"] = int(status.split()[0])
        seen["headers"] = dict(response_headers)

    chunks = b"".join(viewer(environ, start_response))
    try:
        decoded: dict[str, Any] = json.loads(chunks) if chunks else {}
    except ValueError:
        decoded = {}
    return Response(seen["status"], decoded, seen["headers"], chunks)
