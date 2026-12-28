"""Paired devices: the owner's phone or laptop on their own tailnet.

Off unless `viewer.tailnet_name` is set. The per-launch token cannot reach another device, so a
device pairs once and keeps a device key (docs/safety.md, "The viewer gate"):

1. On the PC viewer the owner chooses Add a device: a one-time code, shown as `https://<name>/#pair=`
   plus the code, as a QR code and as text. The dialog asks for a new one every `CODE_SECONDS // 2`
   seconds while it is open. A code works once and for `CODE_SECONDS`.
2. The device scans the code in the viewer page (or opens or pastes the link) and the owner names
   it; `POST /api/pair` trades the code for a key.
   The key stays in that browser. Only its hash is stored, in `run/viewer-devices.json`.
3. The key opens the tailnet name only; the loopback address keeps its own token. Every change a
   device makes is audited with the device's name, never its key.

Devices are added, listed and revoked from the PC viewer only.
"""

import contextlib
import hashlib
import hmac
import json
import re
import secrets
import stat
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any, Final

import segno

from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.viewer.routes import Request

PAIR_PATH: Final = "/api/pair"
DEVICE: Final = r"dev_[0-9a-f]{8}"
FILE: Final = "viewer-devices.json"
CODE_SECONDS: Final = 20
MAX_DEVICES: Final = 20
MAX_CODES: Final = 2  # the code on screen and the one a scan may just have caught
_NAME: Final = re.compile(r"[\w .,'()-]{1,40}")


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class Devices:
    """The tailnet name, the paired devices and the pairing codes not yet used."""

    def __init__(self, path: Path | None, tailnet: str | None, now: Callable[[], float]) -> None:
        self.tailnet = tailnet
        self._path = path
        self._now = now
        self._lock = Lock()
        self._codes: dict[str, float] = {}
        self._devices: list[dict[str, str]] = _read(path) if tailnet and path else []

    @classmethod
    def off(cls) -> "Devices":
        return cls(None, None, lambda: 0.0)

    def name_of(self, key: str) -> str | None:
        """The name of the device that holds `key`, or None: unpaired or revoked."""
        digest = _hash(key)
        with self._lock:
            for device in self._devices:
                if hmac.compare_digest(device["key_sha256"], digest):
                    return device["name"]
        return None

    # --- handlers (rows of `ViewerApp._routes`) ------------------------------------------

    def listing(self, request: Request) -> dict[str, Any]:
        self._from_the_pc(request)
        with self._lock:
            shown = [{k: v for k, v in d.items() if k != "key_sha256"} for d in self._devices]
        return {"tailnet": self.tailnet, "devices": shown}

    def start(self, request: Request) -> dict[str, Any]:
        """A one-time pairing link, as text and as a QR code. The PC asks again every few seconds;
        a new code cancels all but the previous one."""
        self._from_the_pc(request)
        now = self._now()
        code = secrets.token_urlsafe(16)
        with self._lock:
            self._codes = {c: t for c, t in self._codes.items() if t > now}
            while len(self._codes) >= MAX_CODES:  # the oldest goes first
                del self._codes[min(self._codes, key=lambda c: self._codes[c])]
            self._codes[_hash(code)] = now + CODE_SECONDS
        link = f"https://{self.tailnet}/#pair={code}"
        return {"link": link, "expires_in": CODE_SECONDS, "qr": _qr(link)}

    def finish(self, request: Request) -> dict[str, Any]:
        """The device trades its code and a name for a key. The code is used up either way."""
        code, name = request.json.get("code"), request.json.get("name")
        if not isinstance(name, str) or not _NAME.fullmatch(name := name.strip()):
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID, "Give this device a name of up to 40 characters."
            )
        key = secrets.token_urlsafe(32)
        with self._lock:
            expires = self._codes.pop(_hash(code), None) if isinstance(code, str) else None
            if expires is None or expires <= self._now() or len(self._devices) >= MAX_DEVICES:
                raise ChamberlainError(
                    ErrorCode.REQUEST_INVALID,
                    "That pairing link has expired or was used. Make a new one on the PC.",
                )
            paired = datetime.fromtimestamp(self._now(), UTC).isoformat(timespec="seconds")
            device = {
                "id": f"dev_{secrets.token_hex(4)}",
                "name": name,
                "key_sha256": _hash(key),
                "paired_at": paired,
            }
            self._save([*self._devices, device])
        _audit(request, "viewer.device_paired", f"Device paired: {name}.")
        return {"key": key, "name": name}

    def revoke(self, request: Request) -> dict[str, Any]:
        self._from_the_pc(request)
        with self._lock:
            gone = [d for d in self._devices if d["id"] == request.match["device"]]
            if not gone:
                raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "No such device.")
            self._save([d for d in self._devices if d is not gone[0]])
        _audit(request, "viewer.device_revoked", f"Device revoked: {gone[0]['name']}.")
        return {}

    def _from_the_pc(self, request: Request) -> None:
        if self.tailnet is None:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID, "The tailnet is off: set viewer.tailnet_name."
            )
        if request.device is not None:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID, "Devices are managed on the PC viewer only."
            )

    def _save(self, devices: list[dict[str, str]]) -> None:
        """The new list, on disk first: a device revoked only in memory would be back after a
        restart."""
        assert self._path is not None
        partial = self._path.with_name(FILE + ".tmp")
        try:
            partial.write_text(json.dumps(devices, indent=1), encoding="utf-8")
            with contextlib.suppress(OSError):
                partial.chmod(stat.S_IRUSR | stat.S_IWUSR)
            partial.replace(self._path)
        except OSError as error:
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE,
                "The list of devices could not be saved, so nothing changed. Try again.",
            ) from error
        self._devices = devices


def _read(path: Path) -> list[dict[str, str]]:
    """The saved devices; a missing or damaged file is no devices, which is the safe side."""
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
        return [{k: str(d[k]) for k in ("id", "name", "key_sha256", "paired_at")} for d in data]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _audit(request: Request, kind: str, summary: str) -> None:
    request.ctx.services.audit.append(
        actor="human:viewer", kind=kind, subject=None, summary=summary
    )


def _qr(link: str) -> dict[str, Any]:
    """The code as one SVG path over a `size` square of modules, so the page draws it with no
    markup from here and no image to load."""
    rows = [list(row) for row in segno.make(link, error="m").matrix]
    path = ""
    for y, row in enumerate(rows):
        x = 0
        while x < len(row):
            if row[x]:
                start = x
                while x < len(row) and row[x]:
                    x += 1
                path += f"M{start} {y}h{x - start}v1h-{x - start}z"
            x += 1
    return {"size": len(rows), "path": path}
