"""The certificate key stays with the launcher, outside the sandbox.

Attacked for real on macOS 27, a process inside the Seatbelt sandbox read another program's
keychain item: to sign in, the server had to reach the key service (``securityd``) and read
``~/Library/Keychains``, and those open every item the same program may open, not only
Entrabot's. So under Seatbelt the contained server no longer reads the key at all. The
launcher keeps one end of a socket pair and gives the server the other. When the server needs
its Hop 1 client assertion it sends a line, and the launcher answers with an assertion it
built itself, from its own configuration, with the key it read outside.

What the server can still do is what the agent can do anyway: get assertions for its own
Blueprint for as long as it runs. What it cannot do is take the key away, or read anything
else in the key store. Nothing the server sends decides what is signed.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import threading
from collections.abc import Callable

FD_ENV = "ENTRABOT_SIGNER_FD"
_TIMEOUT_SECONDS = 60.0
_MAX_REPLY = 65536
MAX_REQUEST = 4096  # a request says nothing the launcher uses


class SignerError(Exception):
    """The launcher did not give an assertion. Its message is safe to show."""


class Signer:
    """The launcher's side: answers each request line with an assertion from *build*."""

    def __init__(self, build: Callable[[], str]) -> None:
        self._build = build
        self._ours: socket.socket | None = None
        self._theirs: socket.socket | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> int:
        """Start answering; returns the descriptor to pass to the contained server."""
        self._ours, self._theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self._theirs.set_inheritable(True)
        self._thread = threading.Thread(target=self._loop, daemon=True, name="signer")
        self._thread.start()
        return self._theirs.fileno()

    def child_started(self) -> None:
        """The server holds its end now; the launcher lets go of its copy."""
        if self._theirs is not None:
            self._theirs.close()
            self._theirs = None

    def stop(self) -> None:
        for end in (self._ours, self._theirs):
            if end is not None:
                with contextlib.suppress(OSError):
                    end.shutdown(socket.SHUT_RDWR)
                end.close()
        self._ours = self._theirs = None

    def _answer(self) -> dict[str, str]:
        try:
            return {"assertion": self._build()}
        except SignerError as exc:
            return {"error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - never pass an unknown message inside
            return {"error": f"The launcher could not sign ({type(exc).__name__})."}

    def _loop(self) -> None:
        ours = self._ours
        if ours is None:
            return
        try:
            # Whatever a request says, the answer is the launcher's own assertion, so its
            # bytes are counted and dropped, never kept: one answer for each line end. A
            # request longer than MAX_REQUEST ends the channel, and the server fails closed.
            pending = 0
            while True:
                chunk = ours.recv(4096)
                if not chunk:
                    return
                lines = chunk.count(b"\n")
                pending = len(chunk) - chunk.rindex(b"\n") - 1 if lines else pending + len(chunk)
                if pending > MAX_REQUEST:
                    ours.close()
                    return
                for _ in range(lines):
                    ours.sendall(json.dumps(self._answer()).encode() + b"\n")
        except (OSError, ValueError):
            return  # the server is gone, or stop() closed the socket


_lock = threading.Lock()
_connection: socket.socket | None = None


def available() -> bool:
    """Is this the contained server of a launcher that holds the key?"""
    return bool(os.environ.get(FD_ENV))


def forget_connection() -> None:
    global _connection
    with _lock:
        if _connection is not None:
            _connection.close()
        _connection = None


def _connect() -> socket.socket:
    global _connection
    if _connection is None:
        try:
            _connection = socket.socket(fileno=os.dup(int(os.environ.get(FD_ENV, ""))))
        except (OSError, ValueError) as exc:
            raise SignerError("The launcher that holds the certificate key is gone.") from exc
        _connection.settimeout(_TIMEOUT_SECONDS)
    return _connection


def assertion() -> str:
    """Ask the launcher for a Hop 1 client assertion. Fails closed."""
    if not available():
        raise SignerError("No launcher holds the certificate key for this process.")
    with _lock:
        try:
            connection = _connect()
            connection.sendall(b"{}\n")
            data = b""
            while not data.endswith(b"\n"):
                chunk = connection.recv(4096)
                if not chunk or len(data) > _MAX_REPLY:
                    raise OSError("no answer")
                data += chunk
            reply = json.loads(data)
        except (OSError, ValueError) as exc:
            raise SignerError("The launcher that holds the certificate key is gone.") from exc
    if not isinstance(reply, dict) or not isinstance(reply.get("assertion"), str):
        message = reply.get("error") if isinstance(reply, dict) else None
        raise SignerError(str(message or "The launcher could not sign."))
    return reply["assertion"]
