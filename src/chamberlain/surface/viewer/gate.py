"""The request checks and response headers of the viewer (G-17), ported from the old viewer.

One gate applies to every route: a Host header is required and must be the viewer's own (this
is what stops DNS rebinding), the method must be GET or POST, a browser
must say the request is same-origin (`Sec-Fetch-Site`), and a POST must be JSON. The viewer's own
Host is its loopback address and, when the owner turned the tailnet on, the tailnet name.
"""

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass

TOKEN_HEADER = "X-Chamberlain-Token"
LOOPBACK = frozenset({"127.0.0.1"})
SAME_SITE_OK = frozenset({"same-origin", "none"})
ALLOWED_METHODS = frozenset({"GET", "POST"})
JSON_TYPES = frozenset({"application/json"})

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; "
    "manifest-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
    "form-action 'none'"
)

SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Content-Security-Policy", CSP),
)


@dataclass(frozen=True)
class Refusal:
    """Why a request was refused, for the audit row (never contains the token)."""

    status: int
    why: str


def header(environ: Mapping[str, object], name: str) -> str | None:
    """A request header from a WSGI environ."""
    value = environ.get("HTTP_" + name.upper().replace("-", "_"))
    return value if isinstance(value, str) else None


def check_basics(environ: Mapping[str, object], hosts: Collection[str]) -> Refusal | None:
    """Checks every route needs: method, loopback peer, Host, same-origin fetch. `hosts` are
    the lower-case Host values the viewer answers to."""
    method = str(environ.get("REQUEST_METHOD", ""))
    if method not in ALLOWED_METHODS:
        return Refusal(405, "method not allowed")
    if environ.get("REMOTE_ADDR") not in LOOPBACK:
        return Refusal(403, "not from the loopback address")
    if (header(environ, "Host") or "").lower() not in hosts:
        return Refusal(403, "unexpected host")
    site = header(environ, "Sec-Fetch-Site")
    if site is not None and site not in SAME_SITE_OK:
        return Refusal(403, "cross-site request")
    return None


def check_api(
    environ: Mapping[str, object],
    accepts: Callable[[str], bool] | None,
    origin: str,
    body_types: frozenset[str] = JSON_TYPES,
) -> Refusal | None:
    """Checks the data routes add: the token (or device key) that `accepts` names, then Origin
    and a known body type for a POST. `accepts` is None for the one route open to a device that
    has no key yet: pairing, whose one-time code is its credential."""
    if accepts is not None:
        supplied = header(environ, TOKEN_HEADER)
        if not supplied:
            return Refusal(403, "token missing")
        if not accepts(supplied):
            return Refusal(403, "token invalid")
    if environ.get("REQUEST_METHOD") == "POST":
        if header(environ, "Origin") != origin:
            return Refusal(403, "origin mismatch")
        content_type = str(environ.get("CONTENT_TYPE") or "")
        if content_type.partition(";")[0].strip().lower() not in body_types:
            return Refusal(415, "not json" if "application/json" in body_types else "wrong type")
    return None
