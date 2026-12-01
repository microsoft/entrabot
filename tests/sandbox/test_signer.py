"""The launcher keeps the certificate key; the contained server asks it for an assertion."""

from __future__ import annotations

import os
import socket
import sys

import pytest

from entrabot.sandbox import signer

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows is not contained")


@pytest.fixture(autouse=True)
def _fresh_client(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(signer.FD_ENV, raising=False)
    signer.forget_connection()
    yield
    signer.forget_connection()


def _serve(monkeypatch: pytest.MonkeyPatch, build) -> signer.Signer:
    service = signer.Signer(build)
    monkeypatch.setenv(signer.FD_ENV, str(service.start()))
    return service


class TestSigner:
    def test_not_available_without_the_launchers_descriptor(self) -> None:
        assert signer.available() is False
        with pytest.raises(signer.SignerError):
            signer.assertion()

    def test_the_server_gets_what_the_launcher_built(self, monkeypatch: pytest.MonkeyPatch) -> None:
        made = iter(["first.jwt", "second.jwt"])
        service = _serve(monkeypatch, lambda: next(made))
        try:
            assert signer.available() is True
            assert signer.assertion() == "first.jwt"
            assert signer.assertion() == "second.jwt"
        finally:
            service.stop()

    def test_the_request_cannot_choose_what_is_signed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The builder takes nothing from the sandbox: whatever is sent, the answer is the
        # launcher's own assertion for its own configuration.
        service = _serve(monkeypatch, lambda: "launcher.jwt")
        try:
            raw = socket.socket(fileno=os.dup(int(os.environ[signer.FD_ENV])))
            raw.sendall(b'{"aud": "https://evil.example/token", "iss": "someone-else"}\n')
            assert b"launcher.jwt" in raw.recv(4096)
            raw.close()
        finally:
            service.stop()

    def test_a_failure_outside_is_reported_and_carries_no_key(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def build() -> str:
            raise signer.SignerError("The Blueprint certificate has expired.")

        service = _serve(monkeypatch, build)
        try:
            with pytest.raises(signer.SignerError, match="has expired"):
                signer.assertion()
        finally:
            service.stop()

    def test_an_unexpected_failure_outside_is_named_but_not_quoted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def build() -> str:
            raise ValueError("-----BEGIN PRIVATE KEY-----")

        service = _serve(monkeypatch, build)
        try:
            with pytest.raises(signer.SignerError) as caught:
                signer.assertion()
            assert "PRIVATE KEY" not in str(caught.value)
            assert "ValueError" in str(caught.value)
        finally:
            service.stop()

    def test_a_launcher_that_is_gone_fails_closed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service = _serve(monkeypatch, lambda: "x")
        service.stop()
        with pytest.raises(signer.SignerError):
            signer.assertion()

    def test_a_descriptor_that_is_not_a_number_fails_closed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(signer.FD_ENV, "not-a-number")
        with pytest.raises(signer.SignerError):
            signer.assertion()

    def test_a_request_without_an_end_is_not_kept_and_ends_the_channel(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Attacked for real: the launcher read a line of any length into memory, so a
        # contained server could make it grow without limit. Fail closed instead.
        service = _serve(monkeypatch, lambda: "launcher.jwt")
        try:
            raw = socket.socket(fileno=os.dup(int(os.environ[signer.FD_ENV])))
            raw.settimeout(5)
            answer = b""
            try:
                raw.sendall(b"A" * (signer.MAX_REQUEST * 4) + b"\n")
                answer = raw.recv(4096)
            except OSError:
                pass
            raw.close()
            assert answer == b""
            with pytest.raises(signer.SignerError):
                signer.assertion()
        finally:
            service.stop()

    def test_many_short_requests_are_each_answered(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service = _serve(monkeypatch, lambda: "launcher.jwt")
        try:
            raw = socket.socket(fileno=os.dup(int(os.environ[signer.FD_ENV])))
            raw.settimeout(5)
            raw.sendall(b"{}\n{}\n{}\n")
            answer = b""
            while answer.count(b"\n") < 3:
                answer += raw.recv(4096)
            raw.close()
            assert answer.count(b"launcher.jwt") == 3
        finally:
            service.stop()
