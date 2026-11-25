"""Tests for the hook entry points. Work IQ is replaced by a fake lookup."""

import io
import json

import pytest
from adfc import core, hook

CONF = "defa4170-0d19-0005-0006-bc88714345d2"
GENERAL = "defa4170-0d19-0005-0003-bc88714345d2"
ENV = {
    "ENTRABOT_TENANT_ID": "tid",
    "ENTRABOT_AGENT_OBJECT_ID": "agent-oid",
    "ENTRABOT_AGENT_USER_ID": "user-oid",
    "ENTRABOT_AGENT_UPN": "agent@contoso.onmicrosoft.com",
}
URL = "https://contoso-my.sharepoint.com/doc.docx"


class FakeLookup:
    def __init__(self):
        self.calls = []
        self.result = {"name": "doc.docx", "id": "i1", "sensitivityLabel": {"id": GENERAL}}

    def __call__(self, target):
        self.calls.append(target)
        return self.result


@pytest.fixture
def lookup():
    return FakeLookup()


@pytest.fixture
def ctx(tmp_path, lookup):
    return hook.Context(
        env=dict(ENV), state_dir=tmp_path, config_dir=core.PLUGIN_ROOT / "config", lookup=lookup
    )


def _event(tool, tool_input):
    return {"session_id": "s1", "tool_name": f"mcp__entrabot__{tool}", "tool_input": tool_input}


def _denied(out):
    return bool(out) and out["hookSpecificOutput"].get("permissionDecision") == "deny"


def _read_confidential(ctx, lookup):
    lookup.result = {"name": "n", "id": "i", "sensitivityLabel": {"id": CONF}}
    hook.pre_read(_event("read_word_document", {"url": URL}), ctx)


def _risk(ctx):
    return core.PipStore(ctx.state_dir).risk(core.agent_keys(ENV))


class TestPreRead:
    def test_every_read_looks_up_metadata(self, ctx, lookup):
        hook.pre_read(_event("read_word_document", {"url": URL}), ctx)
        hook.pre_read(_event("read_excel_workbook", {"url": URL}), ctx)
        assert lookup.calls == [{"url": URL}, {"url": URL}]

    def test_a365_reads_look_up_by_ids(self, ctx, lookup):
        ev = _event("read_a365_binary_file", {"document_library_id": "d", "file_id": "f"})
        hook.pre_read(ev, ctx)
        assert lookup.calls == [{"document_library_id": "d", "file_id": "f"}]

    def test_general_label_allows_and_records_low(self, ctx):
        assert not _denied(hook.pre_read(_event("read_word_document", {"url": URL}), ctx))
        assert _risk(ctx) == "LOW"

    def test_confidential_label_allows_and_records_high(self, ctx, lookup):
        lookup.result = {"name": "n", "id": "i", "sensitivityLabel": {"id": CONF}}
        assert not _denied(hook.pre_read(_event("read_word_document", {"url": URL}), ctx))
        assert _risk(ctx) == "HIGH"

    def test_unlabeled_records_high(self, ctx, lookup):
        lookup.result = {"name": "n", "id": "i"}
        hook.pre_read(_event("read_word_document", {"url": URL}), ctx)
        assert _risk(ctx) == "HIGH"

    def test_lookup_failure_denies_read(self, ctx):
        def boom(target):
            raise RuntimeError("Work IQ down")

        ctx.lookup = boom
        out = hook.pre_read(_event("read_word_document", {"url": URL}), ctx)
        assert _denied(out)
        assert "metadata" in out["hookSpecificOutput"]["permissionDecisionReason"]

    def test_missing_target_denies_read(self, ctx, lookup):
        assert _denied(hook.pre_read(_event("read_word_document", {}), ctx))
        assert lookup.calls == []

    def test_broken_pip_denies_read(self, ctx):
        (ctx.state_dir / "pip.json").write_text("{corrupt")
        assert _denied(hook.pre_read(_event("read_word_document", {"url": URL}), ctx))

    def test_read_is_logged_with_session(self, ctx):
        hook.pre_read(_event("read_word_document", {"url": URL}), ctx)
        rec = json.loads((ctx.state_dir / "decisions.jsonl").read_text().splitlines()[-1])
        assert rec["event"] == "read" and rec["session_id"] == "s1"
        assert rec["label_id"] == GENERAL and rec["risk"] == "LOW"


class TestPostRead:
    def test_tells_model_its_risk(self, ctx, lookup):
        _read_confidential(ctx, lookup)
        out = hook.post_read(_event("read_word_document", {"url": URL}), ctx)
        assert "HIGH" in out["hookSpecificOutput"]["additionalContext"]


class TestNoSendHook:
    """Sends are decided by the SPEAR gateway's action-policy, not by a hook."""

    def test_there_is_no_send_hook(self):
        assert set(hook.HANDLERS) == {"pre_read", "post_read"}
        assert not hasattr(hook, "pre_send")

    def test_post_read_names_the_gateway_as_the_enforcer(self, ctx, lookup):
        _read_confidential(ctx, lookup)
        out = hook.post_read(_event("read_word_document", {"url": URL}), ctx)
        assert "SPEAR gateway" in out["hookSpecificOutput"]["additionalContext"]


def _gw(tool, tool_input):
    return {"session_id": "s1", "tool_name": f"mcp__gw__{tool}", "tool_input": tool_input}


class TestGatewayReads:
    """Behind the SPEAR gateway the same reads arrive as mcp__gw__<server>_<tool>."""

    @pytest.mark.parametrize("tool", ["read_word_document", "read_excel_workbook"])
    def test_entrabot_url_reads_look_up_metadata(self, ctx, lookup, tool):
        assert not _denied(hook.pre_read(_gw(f"entrabot_{tool}", {"url": URL}), ctx))
        assert lookup.calls == [{"url": URL}]

    @pytest.mark.parametrize("tool", ["read_a365_text_file", "read_a365_binary_file"])
    def test_entrabot_id_reads_look_up_metadata(self, ctx, lookup, tool):
        ev = _gw(f"entrabot_{tool}", {"document_library_id": "d", "file_id": "f"})
        assert not _denied(hook.pre_read(ev, ctx))
        assert lookup.calls == [{"document_library_id": "d", "file_id": "f"}]

    @pytest.mark.parametrize("tool", ["readSmallTextFile", "readSmallBinaryFile"])
    def test_work_iq_file_reads_look_up_metadata(self, ctx, lookup, tool):
        ev = _gw(f"workiq-files_{tool}", {"documentLibraryId": "d", "fileId": "f"})
        assert not _denied(hook.pre_read(ev, ctx))
        assert lookup.calls == [{"document_library_id": "d", "file_id": "f"}]

    def test_gateway_read_of_confidential_records_high(self, ctx, lookup):
        lookup.result = {"name": "n", "id": "i", "sensitivityLabel": {"id": CONF}}
        hook.pre_read(_gw("entrabot_read_word_document", {"url": URL}), ctx)
        assert _risk(ctx) == "HIGH"

    def test_unknown_read_tool_denied(self, ctx, lookup):
        assert _denied(hook.pre_read(_gw("workiq-files_somethingNew", {"fileId": "f"}), ctx))
        assert lookup.calls == []


class TestEnvFile:
    def test_entrabot_env_file_is_read(self, tmp_path, monkeypatch):
        env_file = tmp_path / "elsewhere.env"
        env_file.write_text("ENTRABOT_AGENT_OBJECT_ID=from-env-file\n")
        monkeypatch.setenv("ENTRABOT_ENV_FILE", str(env_file))
        monkeypatch.delenv("ENTRABOT_AGENT_OBJECT_ID", raising=False)
        assert hook._load_env(tmp_path / "no-env-here")["ENTRABOT_AGENT_OBJECT_ID"] == (
            "from-env-file"
        )

    def test_project_env_used_without_override(self, tmp_path, monkeypatch):
        (tmp_path / ".env").write_text("ENTRABOT_AGENT_OBJECT_ID=from-project\n")
        monkeypatch.delenv("ENTRABOT_ENV_FILE", raising=False)
        monkeypatch.delenv("ENTRABOT_AGENT_OBJECT_ID", raising=False)
        assert hook._load_env(tmp_path)["ENTRABOT_AGENT_OBJECT_ID"] == "from-project"


class TestMain:
    def test_context_failure_in_pre_hook_denies(self, monkeypatch, capsys):
        def broken():
            raise OSError("no state dir")

        monkeypatch.setattr(hook, "build_context", broken)
        ev = _event("read_word_document", {"url": URL})
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(ev)))
        assert hook.main(["pre_read"]) == 0
        assert _denied(json.loads(capsys.readouterr().out))

    def test_pre_send_is_no_longer_a_hook(self, monkeypatch, capsys):
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
        assert hook.main(["pre_send"]) == 2
        assert "unknown hook" in capsys.readouterr().err

    def test_bad_stdin_in_pre_hook_denies(self, monkeypatch, capsys):
        monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
        hook.main(["pre_read"])
        assert _denied(json.loads(capsys.readouterr().out))
