"""The allowlisting CONNECT proxy: the contained server's only way out."""

from __future__ import annotations

import socket
import sys
import threading
from pathlib import Path

import pytest

from entrabot.sandbox.proxy import AllowlistProxy


@pytest.fixture
def echo_port() -> int:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)

    def serve() -> None:
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            data = conn.recv(1024)
            conn.sendall(b"echo:" + data)
            conn.close()

    threading.Thread(target=serve, daemon=True).start()
    yield server.getsockname()[1]
    server.close()


def _ask(port: int, request: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(request)
        reply = b""
        while b"\r\n\r\n" not in reply:
            chunk = sock.recv(1024)
            if not chunk:
                break
            reply += chunk
        if reply.startswith(b"HTTP/1.1 200"):
            sock.sendall(b"ping")
            reply += sock.recv(1024)
        return reply


def test_an_allowed_host_and_port_gets_a_tunnel(echo_port: int) -> None:
    proxy = AllowlistProxy(["127.0.0.1"], allowed_ports=[echo_port])
    port = proxy.start_tcp()
    try:
        reply = _ask(port, f"CONNECT 127.0.0.1:{echo_port} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    finally:
        proxy.stop()
    assert reply.startswith(b"HTTP/1.1 200") and reply.endswith(b"echo:ping")
    assert proxy.refused == []


def test_a_host_not_on_the_list_is_refused_and_recorded(echo_port: int) -> None:
    seen: list[str] = []
    proxy = AllowlistProxy(["graph.microsoft.com"], allowed_ports=[443], on_refusal=seen.append)
    port = proxy.start_tcp()
    try:
        reply = _ask(port, b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
    finally:
        proxy.stop()
    assert reply.startswith(b"HTTP/1.1 403")
    assert proxy.refused == ["example.com:443"] and seen == ["example.com:443"]


def test_an_allowed_host_on_another_port_is_refused(echo_port: int) -> None:
    proxy = AllowlistProxy(["127.0.0.1"], allowed_ports=[443])
    port = proxy.start_tcp()
    try:
        reply = _ask(port, f"CONNECT 127.0.0.1:{echo_port} HTTP/1.1\r\n\r\n".encode())
    finally:
        proxy.stop()
    assert reply.startswith(b"HTTP/1.1 403")


def test_plain_http_is_refused() -> None:
    proxy = AllowlistProxy(["graph.microsoft.com"])
    port = proxy.start_tcp()
    try:
        reply = _ask(port, b"GET http://graph.microsoft.com/ HTTP/1.1\r\n\r\n")
    finally:
        proxy.stop()
    assert reply.startswith(b"HTTP/1.1 405")


@pytest.mark.skipif(sys.platform == "win32", reason="Unix socket")
def test_the_unix_socket_is_private_to_this_user() -> None:
    import tempfile

    proxy = AllowlistProxy(["graph.microsoft.com"])
    # Short: a Unix socket path is limited to about 100 bytes.
    path = Path(tempfile.mkdtemp(prefix="eb", dir="/tmp")) / "p.sock"
    proxy.start_unix(path)
    try:
        assert (path.stat().st_mode & 0o077) == 0
    finally:
        proxy.stop()


def test_an_allowed_connection_is_reported(echo_port: int) -> None:
    seen: list[str] = []
    proxy = AllowlistProxy(["127.0.0.1"], allowed_ports=[echo_port], on_allowed=seen.append)
    port = proxy.start_tcp()
    try:
        reply = _ask(port, f"CONNECT 127.0.0.1:{echo_port} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    finally:
        proxy.stop()
    assert reply.startswith(b"HTTP/1.1 200")
    assert seen == [f"127.0.0.1:{echo_port}"]


@pytest.mark.parametrize(
    "target",
    [
        "example.com\x00.sharepoint.com:443",  # the resolver stops at the NUL: example.com
        "example.com\x00graph.microsoft.com:443",
        "example.com%00.sharepoint.com:443",
        "example.com/.sharepoint.com:443",
        "example.com#.sharepoint.com:443",
        "example.com?.sharepoint.com:443",
        "user@graph.microsoft.com:443",
        "example.com\\.sharepoint.com:443",
        "graph.microsoft.com:+443",  # int() takes these; a port is digits only
        "graph.microsoft.com:4_43",
        "graph.microsoft.com: 443",
    ],
)
def test_a_target_that_is_not_a_plain_host_and_port_is_refused(target: str) -> None:
    # Attacked for real on macOS 27: "example.com\0.sharepoint.com" ends with an allowed
    # name, and the resolver, which stops at the NUL, connected to example.com.
    reached: list[tuple] = []

    def connect(address: tuple, timeout: float = 0) -> socket.socket:
        reached.append(address)
        raise OSError("nothing should be reached")

    hosts = ["graph.microsoft.com", "*.sharepoint.com"]
    proxy = AllowlistProxy(hosts, connect=connect)
    port = proxy.start_tcp()
    try:
        reply = _ask(port, b"CONNECT " + target.encode("latin-1") + b" HTTP/1.1\r\n\r\n")
    finally:
        proxy.stop()
    assert reply.startswith((b"HTTP/1.1 400", b"HTTP/1.1 403", b"HTTP/1.1 405")), reply
    assert reached == []
    assert proxy.refused


def test_a_header_that_never_ends_is_refused_and_not_reported_as_allowed(echo_port: int) -> None:
    # Attacked for real: a valid first line and a header padded past the limit with no
    # blank line raised IndexError in the handler, after the connection was recorded.
    seen: list[str] = []
    proxy = AllowlistProxy(["127.0.0.1"], allowed_ports=[echo_port], on_allowed=seen.append)
    port = proxy.start_tcp()
    try:
        request = f"CONNECT 127.0.0.1:{echo_port} HTTP/1.1\r\nX: ".encode() + b"A" * 9000
        reply = _ask(port, request)
    finally:
        proxy.stop()
    assert reply.startswith(b"HTTP/1.1 431")
    assert seen == []
    assert len(proxy.refused) == 1


class _FailsOnce:
    """A listening socket whose first accept fails as it does with no file descriptor left."""

    def __init__(self, real: socket.socket) -> None:
        self.real = real
        self.failed = False

    def listen(self, backlog: int) -> None:
        self.real.listen(backlog)

    def accept(self) -> tuple[socket.socket, object]:
        if not self.failed:
            self.failed = True
            raise OSError(24, "Too many open files")
        return self.real.accept()

    def close(self) -> None:
        self.real.close()


def test_the_proxy_goes_on_accepting_after_a_failed_accept(echo_port: int) -> None:
    # A contained server that used up the launcher's file descriptors must not end the
    # proxy for the rest of the run.
    proxy = AllowlistProxy(["127.0.0.1"], allowed_ports=[echo_port])
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    wrapped = _FailsOnce(listener)
    proxy._serve(wrapped)  # type: ignore[arg-type]
    try:
        reply = _ask(
            listener.getsockname()[1],
            f"CONNECT 127.0.0.1:{echo_port} HTTP/1.1\r\n\r\n".encode(),
        )
    finally:
        proxy.stop()
    assert wrapped.failed
    assert reply.startswith(b"HTTP/1.1 200")
