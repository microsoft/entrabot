"""Tests for the pure ADFC logic: label mapping, PIP store, decision log."""

import json

import pytest
from adfc import core

CONF = "defa4170-0d19-0005-0005-bc88714345d2"
GENERAL_ANYONE = "defa4170-0d19-0005-0003-bc88714345d2"
MAPPING = {CONF: "HIGH", GENERAL_ANYONE: "LOW"}
ENV = {
    "ENTRABOT_TENANT_ID": "tid",
    "ENTRABOT_AGENT_OBJECT_ID": "agent-oid",
    "ENTRABOT_AGENT_USER_ID": "user-oid",
    "ENTRABOT_AGENT_UPN": "agent@contoso.onmicrosoft.com",
}


class TestRiskForLabel:
    def test_mapped_confidential_is_high(self):
        assert core.risk_for_label({"id": CONF}, MAPPING) == "HIGH"

    def test_mapped_general_is_low(self):
        assert core.risk_for_label({"id": GENERAL_ANYONE}, MAPPING) == "LOW"

    def test_no_label_is_high(self):
        assert core.risk_for_label(None, MAPPING) == "HIGH"
        assert core.risk_for_label({}, MAPPING) == "HIGH"

    def test_unknown_label_is_high(self):
        assert core.risk_for_label({"id": "something-else"}, MAPPING) == "HIGH"

    def test_label_id_match_ignores_case(self):
        assert core.risk_for_label({"id": GENERAL_ANYONE.upper()}, MAPPING) == "LOW"


class TestLabelMapFile:
    def test_loads_and_validates(self, tmp_path):
        p = tmp_path / "m.json"
        p.write_text(json.dumps({"labels": {CONF: {"name": "Confidential", "risk": "HIGH"}}}))
        assert core.load_label_map(p) == {CONF: "HIGH"}

    def test_rejects_unknown_risk_value(self, tmp_path):
        p = tmp_path / "m.json"
        p.write_text(json.dumps({"labels": {CONF: {"risk": "MEDIUM"}}}))
        with pytest.raises(core.AdfcError):
            core.load_label_map(p)

    def test_shipped_map_covers_the_tenant_labels(self):
        m = core.load_label_map(core.PLUGIN_ROOT / "config" / "label_map.json")
        assert m[CONF] == "HIGH"
        assert m["defa4170-0d19-0005-0006-bc88714345d2"] == "HIGH"
        for n in range(5):
            assert m[f"defa4170-0d19-0005-000{n}-bc88714345d2"] == "LOW"


class TestAgentKeys:
    def test_two_keys_from_env(self):
        keys = core.agent_keys(ENV)
        assert keys.identity == "tid:agent-oid"
        assert keys.user == "tid:user-oid"

    def test_missing_id_raises(self):
        with pytest.raises(core.AdfcError):
            core.agent_keys({"ENTRABOT_TENANT_ID": "tid"})


class TestPipStore:
    def test_empty_store_reads_low(self, tmp_path):
        pip = core.PipStore(tmp_path)
        assert pip.risk(core.agent_keys(ENV)) == "LOW"

    def test_high_is_recorded_for_both_keys(self, tmp_path):
        pip = core.PipStore(tmp_path)
        keys = core.agent_keys(ENV)
        pip.record(keys, "HIGH", source={"name": "doc"}, session_id="s1")
        data = json.loads((tmp_path / "pip.json").read_text())
        assert data["tid:agent-oid"]["risk"] == "HIGH"
        assert data["tid:user-oid"]["risk"] == "HIGH"
        assert data["tid:agent-oid"]["session_id"] == "s1"
        assert pip.risk(keys) == "HIGH"

    def test_high_is_sticky(self, tmp_path):
        pip = core.PipStore(tmp_path)
        keys = core.agent_keys(ENV)
        pip.record(keys, "HIGH", source={"name": "secret"}, session_id="s1")
        pip.record(keys, "LOW", source={"name": "agenda"}, session_id="s2")
        assert pip.risk(keys) == "HIGH"
        assert pip.entry(keys.identity)["source"]["name"] == "secret"

    def test_either_key_high_means_high(self, tmp_path):
        (tmp_path / "pip.json").write_text(json.dumps({"tid:user-oid": {"risk": "HIGH"}}))
        assert core.PipStore(tmp_path).risk(core.agent_keys(ENV)) == "HIGH"

    def test_corrupt_store_raises(self, tmp_path):
        (tmp_path / "pip.json").write_text("{not json")
        with pytest.raises(core.AdfcError):
            core.PipStore(tmp_path).risk(core.agent_keys(ENV))

    def test_reset_clears_only_this_agent(self, tmp_path):
        (tmp_path / "pip.json").write_text(
            json.dumps({"tid:agent-oid": {"risk": "HIGH"}, "other:x": {"risk": "HIGH"}})
        )
        pip = core.PipStore(tmp_path)
        pip.reset(core.agent_keys(ENV))
        data = json.loads((tmp_path / "pip.json").read_text())
        assert "tid:agent-oid" not in data
        assert data["other:x"]["risk"] == "HIGH"


class TestNoSendPolicyHere:
    """Email sends are decided by the SPEAR gateway (spear/action-policies), not this plugin."""

    def test_the_plugin_ships_no_pap(self):
        assert not (core.PLUGIN_ROOT / "config" / "pap.json").exists()

    def test_core_has_no_send_decision(self):
        assert not hasattr(core, "decide_send_email")
        assert not hasattr(core, "load_pap")


class TestDecisionLog:
    def test_appends_jsonl(self, tmp_path):
        core.log_decision(tmp_path, {"event": "a"})
        core.log_decision(tmp_path, {"event": "b"})
        lines = (tmp_path / "decisions.jsonl").read_text().splitlines()
        assert [json.loads(x)["event"] for x in lines] == ["a", "b"]
        assert "at" in json.loads(lines[0])
