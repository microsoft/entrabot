"""Tests for how mcp_server honours ENTRABOT_ROLE and ENTRABOT_HOST (see entrabot.runtime_role)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock

import pytest

from entrabot import mcp_server


@pytest.fixture
def clean_state() -> Iterator[None]:
    old = mcp_server._state.copy()
    mcp_server._state.clear()
    try:
        yield
    finally:
        mcp_server._state.clear()
        mcp_server._state.update(old)


class TestSendTeamsMessageHostOverride:
    """Behind the gateway the client name is ``gw``; ENTRABOT_HOST must decide the wait."""

    @staticmethod
    def _stub_send(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
        async def fake_with_token_retry(fn, **kwargs):  # noqa: ANN001, ANN003, ANN202
            return {"message_id": "m1", "sent_at": "2026-11-23T00:00:00+00:00"}

        monkeypatch.setattr(mcp_server, "_log_interaction_safe", lambda **kw: None)
        monkeypatch.setattr(mcp_server, "_initialize", AsyncMock(return_value=None))
        monkeypatch.setattr(mcp_server, "_ensure_valid_token", AsyncMock(return_value=None))
        monkeypatch.setattr(mcp_server, "_with_token_retry", fake_with_token_retry)
        from entrabot.tools import wait_tool

        wait = AsyncMock(
            return_value={
                "message_id": "in-1",
                "chat_id": "c1",
                "sender": "Sponsor",
                "sender_id": "u-sponsor",
                "sent_at": "2026-11-23T00:01:00+00:00",
                "content": "<p>ok</p>",
            }
        )
        monkeypatch.setattr(wait_tool, "wait_loop", wait)

        from collections import deque

        config = MagicMock()
        config.mode = "agent_user"
        config.agent_user_upn = "agent@example.com"
        mcp_server._state["config"] = config
        mcp_server._state["watched_chats"] = {"c1": {}}
        mcp_server._state["wait_tool_dedup"] = deque()
        gate = MagicMock()
        gate.user_ids = {"u-sponsor"}
        gate.upns = set()
        gate.mails = set()
        mcp_server._state["sponsor_gate"] = gate
        monkeypatch.setattr(mcp_server, "_current_host", lambda: "gw")
        return wait

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("clean_state")
    async def test_without_override_gw_client_waits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Control: proves the setup reaches the wait, so the override test below means something.
        wait = self._stub_send(monkeypatch)
        monkeypatch.delenv("ENTRABOT_HOST", raising=False)

        await mcp_server.send_teams_message(message="<p>hi</p>", chat_id="c1")

        wait.assert_called()

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("clean_state")
    async def test_claude_code_override_does_not_wait_behind_gw(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        wait = self._stub_send(monkeypatch)
        monkeypatch.setenv("ENTRABOT_HOST", "claude-code")

        result = json.loads(await mcp_server.send_teams_message(message="<p>hi</p>", chat_id="c1"))

        assert result["message_id"] == "m1"
        assert "sponsor_reply" not in result
        wait.assert_not_called()


class TestStartup:
    @pytest.mark.parametrize(
        ("role", "declared"), [("all", True), ("channel", True), ("tools", False)]
    )
    def test_channel_capability_per_role(
        self, monkeypatch: pytest.MonkeyPatch, role: str, declared: bool
    ) -> None:
        monkeypatch.setenv("ENTRABOT_ROLE", role)
        options = mcp_server._initialization_options()
        experimental = options.capabilities.experimental or {}
        assert ("claude/channel" in experimental) is declared

    def test_prepare_role_applies_role_to_server(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ENTRABOT_ROLE", "tools")
        calls: list[object] = []
        monkeypatch.setattr(
            mcp_server.runtime_role, "apply_role", lambda server, role: calls.append((server, role))
        )

        role = mcp_server._prepare_role()

        assert role is mcp_server.runtime_role.Role.TOOLS
        assert calls == [(mcp_server.mcp, mcp_server.runtime_role.Role.TOOLS)]

    def test_lock_is_shared_by_pollers_and_separate_for_tools(self) -> None:
        # all and channel both poll, so they must not run together; tools doesn't poll.
        role = mcp_server.runtime_role.Role
        assert mcp_server._singleton_lock_path(role.ALL) is None
        assert mcp_server._singleton_lock_path(role.CHANNEL) is None
        tools = mcp_server._singleton_lock_path(role.TOOLS)
        assert tools is not None
        assert tools.name == ".singleton-tools.lock"

    def test_prepare_role_refuses_unknown_role(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ENTRABOT_ROLE", "everything")
        with pytest.raises(ValueError, match="ENTRABOT_ROLE"):
            mcp_server._prepare_role()


class TestPollGating:
    @pytest.mark.usefixtures("clean_state")
    def test_tools_role_never_starts_the_chat_poll(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # create_chat in the gateway's process must not start a second poll of the same chats.
        monkeypatch.setenv("ENTRABOT_ROLE", "tools")
        mcp_server._state["watched_chats"] = {"c1": {}}
        loop = MagicMock()
        monkeypatch.setattr(mcp_server.asyncio, "get_event_loop", lambda: loop)

        mcp_server._ensure_poll_task_running()

        loop.create_task.assert_not_called()
        assert mcp_server._state.get("poll_task") is None

    @pytest.mark.usefixtures("clean_state")
    def test_channel_role_starts_the_chat_poll(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ENTRABOT_ROLE", "channel")
        loop = MagicMock()
        monkeypatch.setattr(mcp_server.asyncio, "get_event_loop", lambda: loop)
        monkeypatch.setattr(mcp_server, "_background_poll", MagicMock())

        mcp_server._ensure_poll_task_running()

        loop.create_task.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("clean_state")
    @pytest.mark.parametrize(
        ("role", "expected"),
        [
            ("all", {"email", "daily", "discover", "heartbeat"}),
            ("channel", {"email", "discover", "heartbeat"}),
            ("tools", set()),
        ],
    )
    async def test_background_tasks_per_role(
        self, monkeypatch: pytest.MonkeyPatch, role: str, expected: set[str]
    ) -> None:
        monkeypatch.setenv("ENTRABOT_ROLE", role)
        started: set[str] = set()

        def fake(name: str):  # noqa: ANN202
            async def _task() -> None:
                started.add(name)

            return _task

        monkeypatch.setattr(mcp_server, "_background_poll_email", fake("email"))
        monkeypatch.setattr(mcp_server, "_background_daily_summary", fake("daily"))
        monkeypatch.setattr(mcp_server, "_background_discover_chats", fake("discover"))
        monkeypatch.setattr(mcp_server, "_background_persona_sati_heartbeat", fake("heartbeat"))
        monkeypatch.setattr(mcp_server, "_ensure_poll_task_running", lambda: None)
        identity = MagicMock()
        identity.session.auth_mode = "agent_user"
        monkeypatch.setattr(mcp_server, "_identity", identity)

        await mcp_server._init_poll()
        import asyncio

        await asyncio.sleep(0)

        assert started == expected
