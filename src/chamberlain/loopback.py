"""This machine's own addresses, and an HTTP server that starts on one without a name lookup."""

import socketserver
from http.server import HTTPServer

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class QuickServer(HTTPServer):
    """Binds without the host-name lookup `HTTPServer.server_bind` does: slow on Windows, and up
    to half a minute on a Mac whose DNS is slow."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)
