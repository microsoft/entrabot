"""Server-side polling-loop circuit breaker tests.

Verifies that DIY host-scheduled polling loops (calling ``read_interactions``,
``read_teams_messages``, or ``watch_teams_replies`` repeatedly with unchanged
or empty results) are mechanically blocked with ``PollingLoopDetectedError``,
while legitimate reads and the built-in zero-token dog (``wait_for_sponsor_dm``
and ``send_teams_message`` auto-wait) are never blocked.
"""

from __future__ import annotations

import json as _json
from collections import deque
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.fixture
def isolated_state():
    """Reset ``mcp_server._state`` for each test and restore on teardown."""
    from entrabot import mcp_server

    old_state = mcp_server._state.copy()
    mcp_server._state.clear()
    fake_config = MagicMock()
    fake_config.mode = "agent_user"
    fake_config.agent_user_upn = "agent@example.com"
    fake_config.agent_user_id = "agent-oid-1"
    fake_config.agent_object_id = "agent-oid-1"
    fake_config.agent_id = "agent-id-1"
    fake_config.blueprint_app_id = "bp-app-1"
    mcp_server._state["config"] = fake_config
    mcp_server._state["cached_host"] = "github-copilot-cli"
    mcp_server._state["recent_placeholders"] = {}
    mcp_server._state["poll_loop_history"] = {}
    mcp_server._state["seen_message_ids"] = set()
    mcp_server._state["seen_id_timestamps"] = {}
    mcp_server._state["last_seen_timestamp"] = None
    yield mcp_server
    mcp_server._state.clear()
    mcp_server._state.update(old_state)


class TestReadInteractionsPollingGuard:
    @pytest.mark.asyncio
    async def test_blocks_third_consecutive_empty_inbound_poll_even_with_advancing_since(
        self, monkeypatch, isolated_state
    ):
        """A /every timer passing an advancing `since=` cursor still trips on call 3."""
        mcp_server = isolated_state
        monkeypatch.setattr(mcp_server, "_current_host", lambda: "github-copilot-cli")
        monkeypatch.setattr(
            "entrabot.tools.read_interactions.read_interactions",
            lambda **kw: [],
        )

        r1 = _json.loads(
            await mcp_server.read_interactions(
                direction="inbound", since="2026-12-03T17:00:00Z"
            )
        )
        r2 = _json.loads(
            await mcp_server.read_interactions(
                direction="inbound", since="2026-12-03T17:00:30Z"
            )
        )
        r3 = _json.loads(
            await mcp_server.read_interactions(
                direction="inbound", since="2026-12-03T17:01:00Z"
            )
        )

        assert r1 == []
        assert r2 == []
        assert r3["error_type"] == "PollingLoopDetectedError"
        assert "wait_for_sponsor_dm" in r3["error"]
        assert "manage_schedule" in r3["error"]

    @pytest.mark.asyncio
    async def test_claude_code_host_error_points_to_channel_push(
        self, monkeypatch, isolated_state
    ):
        """On Claude Code, remediation points to channel push instead of wait_for_sponsor_dm."""
        mcp_server = isolated_state
        mcp_server._state["cached_host"] = "claude-code"
        monkeypatch.setattr(mcp_server, "_current_host", lambda: "claude-code")
        monkeypatch.setattr(
            "entrabot.tools.read_interactions.read_interactions",
            lambda **kw: [],
        )

        await mcp_server.read_interactions(direction="inbound")
        await mcp_server.read_interactions(direction="inbound")
        r3 = _json.loads(await mcp_server.read_interactions(direction="inbound"))

        assert r3["error_type"] == "PollingLoopDetectedError"
        assert "notifications/claude/channel" in r3["error"]

    @pytest.mark.asyncio
    async def test_new_inbound_entry_resets_streak(self, monkeypatch, isolated_state):
        """When new data actually arrives, the streak resets and the data is returned."""
        mcp_server = isolated_state
        monkeypatch.setattr(mcp_server, "_current_host", lambda: "github-copilot-cli")
        responses = [
            [{"timestamp": "2026-12-03T17:00:00Z", "content_ref": "m1"}],
            [{"timestamp": "2026-12-03T17:00:00Z", "content_ref": "m1"}],
            [{"timestamp": "2026-12-03T17:01:00Z", "content_ref": "m2"}],
        ]
        monkeypatch.setattr(
            "entrabot.tools.read_interactions.read_interactions",
            lambda **kw: responses.pop(0),
        )

        r1 = _json.loads(await mcp_server.read_interactions(direction="inbound"))
        r2 = _json.loads(await mcp_server.read_interactions(direction="inbound"))
        r3 = _json.loads(await mcp_server.read_interactions(direction="inbound"))

        assert len(r1) == 1
        assert len(r2) == 1
        assert isinstance(r3, list)
        assert r3[0]["content_ref"] == "m2"

    @pytest.mark.asyncio
    async def test_outbound_queries_are_not_blocked(self, monkeypatch, isolated_state):
        """Checking outbound history is never treated as an inbound polling loop."""
        mcp_server = isolated_state
        monkeypatch.setattr(mcp_server, "_current_host", lambda: "github-copilot-cli")
        monkeypatch.setattr(
            "entrabot.tools.read_interactions.read_interactions",
            lambda **kw: [],
        )

        for _ in range(5):
            parsed = _json.loads(await mcp_server.read_interactions(direction="outbound"))
            assert parsed == []

    @pytest.mark.asyncio
    async def test_bypass_env_var_disables_guard(self, monkeypatch, isolated_state):
        """ENTRABOT_SKIP_POLLING_LOOP_CHECK=true allows repeated calls."""
        mcp_server = isolated_state
        monkeypatch.setenv("ENTRABOT_SKIP_POLLING_LOOP_CHECK", "true")
        monkeypatch.setattr(mcp_server, "_current_host", lambda: "github-copilot-cli")
        monkeypatch.setattr(
            "entrabot.tools.read_interactions.read_interactions",
            lambda **kw: [],
        )

        for _ in range(5):
            parsed = _json.loads(await mcp_server.read_interactions(direction="inbound"))
            assert parsed == []

    @pytest.mark.asyncio
    async def test_old_calls_outside_window_expire(self, monkeypatch, isolated_state):
        """Calls separated by more than the configured window do not trip the guard."""
        mcp_server = isolated_state
        monkeypatch.setenv("ENTRABOT_POLLING_LOOP_WINDOW_SECONDS", "60")
        monkeypatch.setattr(mcp_server, "_current_host", lambda: "github-copilot-cli")
        monkeypatch.setattr(
            "entrabot.tools.read_interactions.read_interactions",
            lambda **kw: [],
        )

        clock = [1000.0]
        monkeypatch.setattr(mcp_server.time, "monotonic", lambda: clock[0])

        assert _json.loads(await mcp_server.read_interactions(direction="inbound")) == []
        clock[0] += 10.0
        assert _json.loads(await mcp_server.read_interactions(direction="inbound")) == []
        # Jump beyond the 60s window — prior entries expire.
        clock[0] += 120.0
        assert _json.loads(await mcp_server.read_interactions(direction="inbound")) == []


class TestReadTeamsMessagesPollingGuard:
    @pytest.mark.asyncio
    async def test_blocks_repeated_unchanged_reads_of_same_chat(
        self, monkeypatch, isolated_state
    ):
        """Polling read_teams_messages on the same chat with no new messages blocks on call 3."""
        mcp_server = isolated_state
        monkeypatch.setattr(mcp_server, "_initialize", AsyncMock(return_value=None))
        monkeypatch.setattr(mcp_server, "_ensure_valid_token", AsyncMock(return_value=None))
        monkeypatch.setattr(mcp_server, "_current_host", lambda: "github-copilot-cli")

        async def fake_retry(fn, **kw):
            return [{"message_id": "msg-1", "content": "hi"}]

        monkeypatch.setattr(mcp_server, "_with_token_retry", fake_retry)

        r1 = _json.loads(await mcp_server.read_teams_messages(chat_id="chat-A"))
        r2 = _json.loads(await mcp_server.read_teams_messages(chat_id="chat-A"))
        r3 = _json.loads(await mcp_server.read_teams_messages(chat_id="chat-A"))

        assert isinstance(r1, list)
        assert isinstance(r2, list)
        assert r3["error_type"] == "PollingLoopDetectedError"
        assert "wait_for_sponsor_dm" in r3["error"]

    @pytest.mark.asyncio
    async def test_reading_different_chats_is_never_blocked(
        self, monkeypatch, isolated_state
    ):
        """Reading multiple distinct chats once each is normal inspection, not polling."""
        mcp_server = isolated_state
        monkeypatch.setattr(mcp_server, "_initialize", AsyncMock(return_value=None))
        monkeypatch.setattr(mcp_server, "_ensure_valid_token", AsyncMock(return_value=None))
        monkeypatch.setattr(mcp_server, "_current_host", lambda: "github-copilot-cli")

        async def fake_retry(fn, **kw):
            return [{"message_id": f"msg-{kw['chat_id']}", "content": "hi"}]

        monkeypatch.setattr(mcp_server, "_with_token_retry", fake_retry)

        for cid in ("chat-1", "chat-2", "chat-3", "chat-4"):
            parsed = _json.loads(await mcp_server.read_teams_messages(chat_id=cid))
            assert isinstance(parsed, list)


class TestWatchTeamsRepliesPollingGuard:
    @pytest.mark.asyncio
    async def test_blocks_third_consecutive_timed_out_watch_before_polling(
        self, monkeypatch, isolated_state
    ):
        """Calling watch_teams_replies repeatedly after timeouts blocks before sleeping again."""
        mcp_server = isolated_state
        monkeypatch.setattr(mcp_server, "_initialize", AsyncMock(return_value=None))
        monkeypatch.setattr(mcp_server, "_ensure_valid_token", AsyncMock(return_value=None))
        monkeypatch.setattr(mcp_server, "_current_host", lambda: "github-copilot-cli")
        mcp_server._state["last_seen_timestamp"] = "2026-12-03T17:00:00Z"

        read_calls = 0

        async def fake_retry(fn, **kw):
            nonlocal read_calls
            read_calls += 1
            return []

        monkeypatch.setattr(mcp_server, "_with_token_retry", fake_retry)

        r1 = _json.loads(
            await mcp_server.watch_teams_replies(chat_id="chat-A", timeout=0, interval=0)
        )
        r2 = _json.loads(
            await mcp_server.watch_teams_replies(chat_id="chat-A", timeout=0, interval=0)
        )
        calls_before_third = read_calls
        r3 = _json.loads(
            await mcp_server.watch_teams_replies(chat_id="chat-A", timeout=0, interval=0)
        )

        assert r1["timed_out"] is True
        assert r2["timed_out"] is True
        assert r3["error_type"] == "PollingLoopDetectedError"
        assert "wait_for_sponsor_dm" in r3["error"]
        # Blocked BEFORE issuing another Graph read or sleep.
        assert read_calls == calls_before_third


class TestDogNeverBlockedAndResetsTracker:
    @pytest.mark.asyncio
    async def test_wait_for_sponsor_dm_never_blocked_and_resets_tracker(
        self, monkeypatch, isolated_state
    ):
        """The built-in dog (wait_for_sponsor_dm) is never blocked and clears poll-loop history."""
        mcp_server = isolated_state
        monkeypatch.setattr(mcp_server, "_initialize", AsyncMock(return_value=None))
        monkeypatch.setattr(mcp_server, "_ensure_valid_token", AsyncMock(return_value=None))
        monkeypatch.setattr(mcp_server, "_current_host", lambda: "github-copilot-cli")
        monkeypatch.setattr(
            "entrabot.tools.read_interactions.read_interactions",
            lambda **kw: [],
        )
        monkeypatch.setattr("entrabot.tools.audit.log_event", lambda **kw: None)

        # Build up 2 empty inbound polls (one shy of tripping).
        await mcp_server.read_interactions(direction="inbound")
        await mcp_server.read_interactions(direction="inbound")
        assert mcp_server._state["poll_loop_history"]

        # Now invoke the real dog (wait_for_sponsor_dm) and simulate 6 empty internal
        # poll cycles before a sponsor DM arrives — the dog must NEVER be blocked!
        gate = MagicMock()
        gate.accepts.return_value = True
        gate.user_ids = {"sponsor-1"}
        gate.upns = {"sponsor@example.com"}
        gate.mails = {"sponsor@example.com"}
        mcp_server._state["sponsor_gate"] = gate
        mcp_server._state["watched_chats"] = {
            "chat-dm": {"chat_type": "oneOnOne"},
        }
        mcp_server._state["wait_tool_dedup"] = deque()

        poll_attempt = 0

        async def fake_retry(fn, **kw):
            nonlocal poll_attempt
            poll_attempt += 1
            if poll_attempt < 6:
                return []
            return [
                {
                    "message_id": "m-sponsor-1",
                    "sender": "Sponsor",
                    "sender_id": "sponsor-1",
                    "sender_upn": "sponsor@example.com",
                    "sent_at": "2099-01-01T00:00:00Z",
                    "content": "<p>hey dog</p>",
                }
            ]

        monkeypatch.setattr(mcp_server, "_with_token_retry", fake_retry)
        monkeypatch.setenv("WAIT_TOOL_POLL_INTERVAL_S", "0.001")

        dog_result = _json.loads(await mcp_server.wait_for_sponsor_dm(timeout_seconds=5))
        assert dog_result["timed_out"] is False
        assert dog_result["message_id"] == "m-sponsor-1"
        assert poll_attempt >= 6

        # Tracker was cleared by entering wait_for_sponsor_dm, so a fresh read_interactions
        # call afterward is allowed.
        after = _json.loads(await mcp_server.read_interactions(direction="inbound"))
        assert after == []

    @pytest.mark.asyncio
    async def test_send_teams_message_resets_tracker(self, monkeypatch, isolated_state):
        """Sending a Teams message resets any accumulated poll-loop streak."""
        mcp_server = isolated_state
        monkeypatch.setattr(mcp_server, "_initialize", AsyncMock(return_value=None))
        monkeypatch.setattr(mcp_server, "_ensure_valid_token", AsyncMock(return_value=None))
        monkeypatch.setattr(mcp_server, "_log_interaction_safe", lambda **kw: None)
        monkeypatch.setattr(mcp_server, "_audit_before", lambda *a, **kw: None)
        # Skip auto-wait in this unit test so send returns cleanly.
        monkeypatch.setattr(mcp_server, "_current_host", lambda: "claude-code")
        mcp_server._state["cached_host"] = "claude-code"
        monkeypatch.setattr(
            "entrabot.tools.read_interactions.read_interactions",
            lambda **kw: [],
        )

        async def fake_send_retry(fn, **kw):
            return {"message_id": "msg-out-1", "sent_at": "2026-12-03T17:00:00Z"}

        monkeypatch.setattr(mcp_server, "_with_token_retry", fake_send_retry)

        await mcp_server.read_interactions(direction="inbound")
        await mcp_server.read_interactions(direction="inbound")
        assert mcp_server._state["poll_loop_history"]

        sent = _json.loads(
            await mcp_server.send_teams_message(chat_id="chat-A", message="<p>ok</p>")
        )
        assert sent["message_id"] == "msg-out-1"
        assert mcp_server._state["poll_loop_history"] == {}


class TestChannelDisciplineDocsBanSchedulers:
    def test_channel_discipline_bans_host_schedulers_and_documents_dog(self):
        """Body prompt explicitly bans /every & manage_schedule and names wait_for_sponsor_dm."""
        repo_root = Path(__file__).resolve().parents[1]
        text = (repo_root / "prompts" / "anatomy" / "channel-discipline.md").read_text(
            encoding="utf-8"
        )
        assert "manage_schedule" in text
        assert "/every" in text
        assert "wait_for_sponsor_dm" in text
        assert "PollingLoopDetectedError" in text
