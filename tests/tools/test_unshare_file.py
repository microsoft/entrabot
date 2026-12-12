"""One audited, sponsor-authorized revocation per known permission."""

import json
import time
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from entrabot import mcp_server
from entrabot.identity.active_channel import get_bindings, reset_for_tests
from entrabot.identity.sponsors import AgentIdentitySponsor
from entrabot.tools import files

EMAIL = "sponsor@example.com"
CHAT = "19:active"
TARGET = dict(
    drive_id="d!1", item_id="i1", permission_id="p+1=", requester_email=EMAIL, chat_id=CHAT
)


@pytest.fixture
def world(monkeypatch):
    reset_for_tests()
    get_bindings().record(
        sponsor_user_id="s1", chat_id=CHAT, graph_sent_at_epoch=time.time(), message_id="m1"
    )
    monkeypatch.delenv("ENTRABOT_FILES_DENIED_SITES", raising=False)
    monkeypatch.setattr("entrabot.config.get_config", lambda: None)
    monkeypatch.setattr(
        files,
        "_get_sponsor_records",
        AsyncMock(return_value=[AgentIdentitySponsor("s1", EMAIL, EMAIL)]),
    )
    members = Mock(return_value=[{"user_id": "s1"}])
    monkeypatch.setattr("entrabot.identity.sponsors.fetch_chat_members", members)
    audit = Mock()
    monkeypatch.setattr(files, "log_event", audit)
    graph = Mock(return_value=httpx.Response(204))
    monkeypatch.setattr(mcp_server, "_initialize", AsyncMock())
    monkeypatch.setattr(mcp_server, "_ensure_valid_token", AsyncMock())
    monkeypatch.setitem(mcp_server._state, "token", "synthetic")
    monkeypatch.setattr(files, "_make_transport", lambda **kwargs: httpx.MockTransport(graph))
    yield graph, audit, members
    reset_for_tests()


async def test_exact_permission_and_replay(world):
    graph, audit, _ = world

    def delete(request):
        assert request.method == "DELETE"
        assert request.url.raw_path == b"/v1.0/drives/d%211/items/i1/permissions/p%2B1%3D"
        intent = audit.call_args.kwargs
        assert intent["outcome"] == "pending"
        assert intent["action"] == "files.unshare_file"
        assert intent["resource"] == "d!1:i1"
        assert intent["metadata"]["permission_id"] == "p+1="
        assert intent["metadata"]["chat_id"] == CHAT
        assert intent["metadata"]["requester_email"] == EMAIL
        return httpx.Response(204 if graph.call_count == 1 else 404)

    graph.side_effect = delete
    for status in ("revoked", "already_absent"):
        assert json.loads(await mcp_server.unshare_file(**TARGET)) == {"status": status}
        assert audit.call_args.kwargs["outcome"] == "success"
    assert graph.call_count == 2


@pytest.mark.parametrize("reason", ["sponsor", "chat", "unbound", "member", "audit"])
async def test_refusal_precedes_file_access(world, reason):
    graph, audit, members = world
    args = TARGET.copy()
    if reason == "sponsor":
        args["requester_email"] = "stranger@example.com"
    elif reason == "chat":
        args["chat_id"] = "other-chat"
    elif reason == "unbound":
        reset_for_tests()
    elif reason == "member":
        members.return_value = []
    else:
        audit.side_effect = OSError("private diagnostic")

    response = await mcp_server.unshare_file(**args)
    assert EMAIL not in response and CHAT not in response and "private diagnostic" not in response
    payload = json.loads(response)
    if reason == "audit":
        files._get_sponsor_records.assert_not_awaited()
        assert payload["status"] == "failed"
    else:
        assert payload["status"] == "denied"
        assert [c.kwargs["outcome"] for c in audit.call_args_list] == ["pending", "failure"]
    assert payload["error_type"]
    graph.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("drive_id", ".."),
        ("item_id", ""),
        ("permission_id", "."),
        ("permission_id", " "),
        ("permission_id", "p/other"),
        ("permission_id", "p?x"),
        ("permission_id", "p#x"),
        ("requester_email", ""),
        ("chat_id", ""),
    ],
)
async def test_invalid_target(world, field, value):
    graph, _, _ = world
    result = await files.unshare_file(**{**TARGET, field: value}, token="synthetic")
    assert result.status == "failed" and result.error_type == "InvalidInput"
    graph.assert_not_called()


@pytest.mark.parametrize(
    "code,status,error",
    [
        (400, "failed", "GraphFilesError"),
        (403, "denied", "PermissionDenied"),
        (409, "failed", "GraphFilesError"),
        (429, "failed", "Throttled"),
        (503, "failed", "GraphFilesError"),
    ],
)
async def test_graph_errors_are_typed_and_redacted(world, code, status, error):
    graph, audit, _ = world
    graph.return_value = httpx.Response(code, json={"error": {"message": "private tenant"}})
    response = await mcp_server.unshare_file(**TARGET)
    assert json.loads(response) == {"status": status, "error_type": error}
    assert "private tenant" not in str(audit.call_args_list)
    assert audit.call_args.kwargs["outcome"] == "failure"
    assert graph.call_count == 1


async def test_wrong_id_never_retargets(world):
    graph, _, _ = world
    graph.return_value = httpx.Response(404)
    result = await files.unshare_file(**{**TARGET, "permission_id": "unknown"}, token="synthetic")
    assert result.status == "already_absent"
    assert graph.call_count == 1
    assert graph.call_args.args[0].url.path.endswith("/permissions/unknown")


async def test_site_denial_stops_delete(world, monkeypatch):
    graph, _, _ = world
    monkeypatch.setenv("ENTRABOT_FILES_DENIED_SITES", "blocked")
    graph.return_value = httpx.Response(200, json={"parentReference": {"siteId": "blocked"}})
    result = await files.unshare_file(**TARGET, token="synthetic")
    assert result.status == "denied"
    assert [c.args[0].method for c in graph.call_args_list] == ["GET"]


async def test_timeout(world):
    graph, _, _ = world
    graph.side_effect = httpx.ReadTimeout("private tenant")
    response = await mcp_server.unshare_file(**TARGET)
    assert json.loads(response) == {"status": "failed", "error_type": "GraphFilesError"}
    assert graph.call_count == 1


async def test_delegated_session_does_not_revoke_as_a_human(world, monkeypatch):
    graph, _, _ = world
    identity = Mock()
    identity.session.auth_mode = "delegated"
    identity.session.attribution_type = "delegated-human"
    monkeypatch.setattr(mcp_server, "_identity", identity)
    audit = Mock()
    monkeypatch.setattr("entrabot.tools.audit.log_event", audit)
    response = await mcp_server.unshare_file(**TARGET)
    assert json.loads(response)["status"] == "denied"
    assert audit.call_args.kwargs["outcome"] == "denied"
    assert audit.call_args.kwargs["attribution_type"] == "delegated-human"
    graph.assert_not_called()
