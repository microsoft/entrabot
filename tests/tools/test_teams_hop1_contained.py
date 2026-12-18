"""Hop 1 when the server is contained and the launcher holds the certificate key."""

from __future__ import annotations

import sys

import pytest

from entrabot.config import EntraBotConfig
from entrabot.errors import AgentIDNotAvailable
from entrabot.sandbox import signer
from entrabot.tools import teams

ENDPOINT = "https://login.microsoftonline.com/tenant/oauth2/v2.0/token"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows is not contained")


def _config() -> EntraBotConfig:
    return EntraBotConfig(
        tenant_id="tenant",
        blueprint_app_id="blueprint-app",
        blueprint_cert_thumbprint="x5t",
        blueprint_cert_sha1="AA" * 20,
    )


def _no_key_store(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the key store was read inside the sandbox")

    monkeypatch.setattr(teams, "_build_local_blueprint_assertion", refuse)


def test_the_launchers_assertion_is_used_and_the_key_store_is_not_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_key_store(monkeypatch)
    monkeypatch.setattr(signer, "available", lambda: True)
    monkeypatch.setattr(signer, "assertion", lambda: "from.the.launcher")
    assert teams._build_blueprint_assertion(_config(), ENDPOINT) == "from.the.launcher"


def test_a_launcher_that_cannot_sign_stops_the_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_key_store(monkeypatch)

    def fail() -> str:
        raise signer.SignerError("The Blueprint certificate has expired.")

    monkeypatch.setattr(signer, "available", lambda: True)
    monkeypatch.setattr(signer, "assertion", fail)
    with pytest.raises(AgentIDNotAvailable, match="has expired"):
        teams._build_blueprint_assertion(_config(), ENDPOINT)


def test_without_a_launcher_the_key_store_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(signer, "available", lambda: False)
    monkeypatch.setattr(teams, "_build_local_blueprint_assertion", lambda *_a: "local.jwt")
    assert teams._build_blueprint_assertion(_config(), ENDPOINT) == "local.jwt"
