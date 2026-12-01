"""A real Radicale server on a free loopback port, started as a subprocess.

A subprocess (not an in-process import) keeps Radicale's own warnings out of the
`filterwarnings = error` gate. One server per test session; one new calendar per test.
"""

import base64
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# macOS reads system proxy settings for urllib; a loopback request must never go through one.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# Radicale under faulthandler, so a server that never answers can be asked where it is stuck.
# Its HTTP server looks up this host's name before listening, which took 35 s on a macOS
# runner; a loopback test server has no use for the name.
_LAUNCH = (
    "import faulthandler, runpy, signal, socket\n"
    "socket.getfqdn = lambda name='': name or 'localhost'\n"
    "if hasattr(signal, 'SIGUSR1'):\n"
    "    faulthandler.register(signal.SIGUSR1, all_threads=True)\n"
    "runpy.run_module('radicale', run_name='__main__', alter_sys=True)\n"
)

USER = "alice"
PASSWORD = "radicale-test-password"
_MKCALENDAR = (
    '<?xml version="1.0"?><C:mkcalendar xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
    "<D:set><D:prop><D:displayname>{name}</D:displayname>"
    "<C:supported-calendar-component-set>"
    '<C:comp name="VEVENT"/></C:supported-calendar-component-set>'
    "</D:prop></D:set></C:mkcalendar>"
)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class RadicaleServer:
    def __init__(self, folder: Path) -> None:
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        users = folder / "users"
        users.write_text(f"{USER}:{PASSWORD}\n", encoding="utf-8")
        self._counter = 0
        self._log_path = folder / "radicale.log"
        self._log = self._log_path.open("wb")
        self._process = subprocess.Popen(
            [
                sys.executable,
                "-c",
                _LAUNCH,
                "--storage-filesystem-folder",
                str(folder / "collections"),
                "--server-hosts",
                f"127.0.0.1:{self.port}",
                "--auth-type",
                "htpasswd",
                "--auth-htpasswd-filename",
                str(users),
                "--auth-htpasswd-encryption",
                "plain",
                "--logging-level",
                "info",
            ],
            stdout=self._log,
            stderr=subprocess.STDOUT,
        )
        try:
            self._wait()
        except BaseException:
            self.stop()
            raise

    def request(self, method: str, path: str, body: bytes | None = None) -> int:
        token = base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        request = urllib.request.Request(
            self.base + path,
            data=body,
            method=method,
            headers={"Authorization": f"Basic {token}", "Content-Type": "application/xml"},
        )
        try:
            with _DIRECT.open(request, timeout=5) as reply:
                return int(reply.status)
        except urllib.error.HTTPError as error:
            error.close()
            return int(error.code)

    def _wait(self) -> None:
        deadline = time.monotonic() + 30
        last: OSError | None = None
        while time.monotonic() < deadline:
            code = self._process.poll()
            if code is not None:
                raise RuntimeError(f"Radicale exited with code {code}: {self._log_tail()}")
            try:
                self.request("PROPFIND", "/")
                return
            except OSError as error:
                last = error
                time.sleep(0.2)
        probe = self._probe()
        if sys.platform != "win32":
            self._process.send_signal(signal.SIGUSR1)
            time.sleep(1)
        raise RuntimeError(f"Radicale did not start ({last!r}; {probe}): {self._log_tail()}")

    def _probe(self) -> str:
        """Whether the port refuses, accepts but stays silent, or answers a bare request."""
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=3) as raw:
                raw.sendall(b"GET / HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
                return f"raw socket got {raw.recv(200)!r}"
        except OSError as error:
            return f"raw socket: {error!r}"

    def _log_tail(self) -> str:
        self._log.flush()
        text = self._log_path.read_text(encoding="utf-8", errors="replace")
        return text[-8000:] or "(no output)"

    def new_calendar(self) -> str:
        """Create an empty calendar collection and return its URL."""
        self._counter += 1
        name = f"cal{self._counter}"
        status = self.request(
            "MKCALENDAR", f"/{USER}/{name}/", _MKCALENDAR.format(name=name).encode()
        )
        if status != 201:
            raise RuntimeError(f"MKCALENDAR answered {status}")
        return f"{self.base}/{USER}/{name}/"

    def stop(self) -> None:
        self._process.terminate()
        try:
            self._process.wait(10)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        self._log.close()
