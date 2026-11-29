"""spear/adfc_cli.py: the operator's view of the exposure store the SPEAR gateway keeps."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("adfc_cli", ROOT / "spear" / "adfc_cli.py")
assert _spec and _spec.loader
adfc_cli = importlib.util.module_from_spec(_spec)
sys.modules["adfc_cli"] = adfc_cli
_spec.loader.exec_module(adfc_cli)

IDENTITY, USER = "tenant-1:identity-1", "tenant-1:user-1"


@pytest.fixture
def state(tmp_path: Path) -> Path:
    return tmp_path / "adfc state"


@pytest.fixture
def config(tmp_path: Path, state: Path) -> Path:
    """A gateway.toml whose action-policy section names the agent and the store, as the
    gateway reads them."""
    path = tmp_path / "gateway.toml"
    path.write_text(
        "version = 2\n"
        'stack = ["action-policy"]\n\n'
        "[middleware.action-policy]\n"
        f"exposure_store = '{state / 'pip.json'}'\n"
        f"decision_log = '{state / 'decisions.jsonl'}'\n\n"
        "[middleware.action-policy.agent]\n"
        'tenant_id = "tenant-1"\nidentity_oid = "identity-1"\nuser_oid = "user-1"\n',
        encoding="utf-8",
    )
    return path


def _run(config: Path, command: str) -> int:
    return adfc_cli.main([command, "--config", str(config)])


def _store(state: Path, data: dict) -> None:
    state.mkdir(parents=True, exist_ok=True)
    (state / "pip.json").write_text(json.dumps(data), encoding="utf-8")


def test_status_of_an_empty_store_is_low(config: Path, state: Path, capsys) -> None:
    assert _run(config, "status") == 0
    out = capsys.readouterr().out
    assert "Agent risk: LOW" in out
    assert str(state / "pip.json") in out


def test_either_key_high_means_high(config: Path, state: Path, capsys) -> None:
    _store(state, {USER: {"risk": "HIGH", "session_id": "gateway"}, "other:x": {"risk": "LOW"}})
    assert _run(config, "status") == 0
    assert "Agent risk: HIGH" in capsys.readouterr().out


def test_reset_clears_only_this_agent_and_is_logged(config: Path, state: Path, capsys) -> None:
    _store(
        state,
        {IDENTITY: {"risk": "HIGH"}, USER: {"risk": "HIGH"}, "other:x": {"risk": "HIGH"}},
    )
    assert _run(config, "reset") == 0
    assert "Agent risk: LOW" in capsys.readouterr().out
    assert json.loads((state / "pip.json").read_text(encoding="utf-8")) == {
        "other:x": {"risk": "HIGH"}
    }
    logged = [json.loads(line) for line in (state / "decisions.jsonl").read_text().splitlines()]
    assert logged[-1]["event"] == "reset" and logged[-1]["by"] == "operator"


def test_reset_takes_the_gateways_store_lock(
    config: Path, state: Path, monkeypatch, capsys
) -> None:
    # The gateway holds <store>.lock while it updates the store; a reset must not race it.
    _store(state, {IDENTITY: {"risk": "HIGH"}})
    monkeypatch.setattr(adfc_cli, "LOCK_TIMEOUT", 0.3)
    with adfc_cli.store_lock(state / "pip.json"):
        assert _run(config, "reset") == 1
    assert "pip.json.lock" in capsys.readouterr().err
    assert json.loads((state / "pip.json").read_text(encoding="utf-8"))[IDENTITY]["risk"] == "HIGH"
    assert _run(config, "reset") == 0
    assert not (state / "pip.json.lock").read_text(encoding="utf-8")


def test_a_corrupt_store_is_an_error_not_low(config: Path, state: Path, capsys) -> None:
    state.mkdir(parents=True)
    (state / "pip.json").write_text("{not json", encoding="utf-8")
    assert _run(config, "status") == 1
    assert "pip.json" in capsys.readouterr().err


def test_a_config_without_the_send_check_is_reported(tmp_path: Path, capsys) -> None:
    path = tmp_path / "gateway.toml"
    path.write_text('version = 2\nstack = ["withhold"]\n', encoding="utf-8")
    assert _run(path, "status") == 1
    assert "action-policy" in capsys.readouterr().err


def test_a_missing_config_says_to_run_configure(tmp_path: Path, capsys) -> None:
    assert _run(tmp_path / "missing.toml", "status") == 1
    assert "configure.py" in capsys.readouterr().err


def test_the_default_config_is_this_repos_gateway_toml() -> None:
    assert adfc_cli.DEFAULT_CONFIG == ROOT / "spear" / "gateway.toml"


def test_unknown_command_prints_usage() -> None:
    assert adfc_cli.main([]) == 2
    assert adfc_cli.main(["decide"]) == 2


def test_the_cli_never_decides_anything() -> None:
    # The gateway checks labels and decides sends; the CLI only shows and clears exposure.
    text = (ROOT / "spear" / "adfc_cli.py").read_text(encoding="utf-8")
    for word in ("sensitivityLabel", "label_map", "send_email", "Cedar"):
        assert word not in text
