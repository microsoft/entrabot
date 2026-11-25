"""Tests for entrabot.runtime_role: which part of Entrabot runs behind the SPEAR gateway."""

from __future__ import annotations

import pytest
from mcp.server.fastmcp import FastMCP

from entrabot import runtime_role
from entrabot.runtime_role import (
    BYPASS_TOOLS,
    Role,
    apply_role,
    get_role,
    has_channel_push,
    host_override,
)


def _server_with(*names: str) -> FastMCP:
    server = FastMCP("test")
    for name in names:

        def _tool() -> str:
            return "ok"

        server.add_tool(_tool, name=name)
    return server


async def _names(server: FastMCP) -> set[str]:
    return {tool.name for tool in await server.list_tools()}


class TestGetRole:
    def test_defaults_to_all(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ENTRABOT_ROLE", raising=False)
        assert get_role() is Role.ALL

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("all", Role.ALL),
            ("tools", Role.TOOLS),
            ("channel", Role.CHANNEL),
            (" Tools ", Role.TOOLS),
        ],
    )
    def test_reads_env(self, monkeypatch: pytest.MonkeyPatch, value: str, expected: Role) -> None:
        monkeypatch.setenv("ENTRABOT_ROLE", value)
        assert get_role() is expected

    def test_empty_is_all(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ENTRABOT_ROLE", "")
        assert get_role() is Role.ALL

    def test_unknown_value_refuses(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # A typo must not quietly fall back to "all", which would expose the bypass tools.
        monkeypatch.setenv("ENTRABOT_ROLE", "tool")
        with pytest.raises(ValueError, match="ENTRABOT_ROLE"):
            get_role()


class TestHostOverride:
    def test_unset_is_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ENTRABOT_HOST", raising=False)
        assert host_override() is None

    def test_empty_is_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ENTRABOT_HOST", "  ")
        assert host_override() is None

    def test_lowercased(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ENTRABOT_HOST", "Claude-Code")
        assert host_override() == "claude-code"


class TestHasChannelPush:
    def test_override_wins_over_client_name(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Behind the gateway the client name is "gw"; the configured host decides.
        monkeypatch.setenv("ENTRABOT_HOST", "claude-code")
        assert has_channel_push(client_host="gw", cached_host="gw") is True

    def test_override_can_say_no_push(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ENTRABOT_HOST", "copilot-cli")
        assert has_channel_push(client_host="claude-code", cached_host="") is False

    def test_without_override_uses_client_name(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ENTRABOT_HOST", raising=False)
        assert has_channel_push(client_host="claude-code", cached_host="") is True
        assert has_channel_push(client_host="unknown", cached_host="claude code") is True
        assert has_channel_push(client_host="gw", cached_host="") is False


class TestBypassTools:
    def test_mail_and_files_graph_tools_are_bypasses(self) -> None:
        for name in (
            "send_email",
            "read_email",
            "run_daily_summary",
            "resolve_file_url",
            "list_recent_files",
            "read_file",
            "list_workbook_worksheets",
            "read_workbook_range",
            "add_file_comment",
            "write_text_file",
            "upload_file",
            "share_file",
        ):
            assert name in BYPASS_TOOLS

    def test_teams_and_work_iq_tools_are_not_bypasses(self) -> None:
        # Teams has no Work IQ route yet (the declared exception); Word/Excel/ODSP tools
        # already go through Work IQ; the rest touch no Microsoft 365 data.
        for name in (
            "send_teams_message",
            "read_teams_messages",
            "create_chat",
            "read_word_document",
            "read_excel_workbook",
            "read_a365_text_file",
            "whoami",
            "add_promise",
        ):
            assert name not in BYPASS_TOOLS

    def test_every_bypass_tool_exists_on_the_server(self) -> None:
        # A renamed tool must not silently drop out of the list and stay exposed.
        from entrabot import mcp_server

        registered = {tool.name for tool in mcp_server.mcp._tool_manager.list_tools()}
        assert set(BYPASS_TOOLS) <= registered


class TestApplyRole:
    async def test_all_keeps_everything(self) -> None:
        server = _server_with("send_email", "send_teams_message")
        apply_role(server, Role.ALL)
        assert await _names(server) == {"send_email", "send_teams_message"}

    async def test_tools_hides_bypasses_only(self) -> None:
        server = _server_with("send_email", "share_file", "send_teams_message", "whoami")
        apply_role(server, Role.TOOLS)
        assert await _names(server) == {"send_teams_message", "whoami"}

    async def test_channel_has_no_tools(self) -> None:
        server = _server_with("send_email", "send_teams_message", "whoami")
        apply_role(server, Role.CHANNEL)
        assert await _names(server) == set()

    async def test_hidden_tool_cannot_be_called(self) -> None:
        server = _server_with("send_email", "whoami")
        apply_role(server, Role.TOOLS)
        with pytest.raises(Exception, match="send_email"):
            await server.call_tool("send_email", {})


class TestPollGates:
    @pytest.mark.parametrize(
        ("role", "chats", "background", "daily"),
        [
            (Role.ALL, True, True, True),
            (Role.TOOLS, False, False, False),
            # The daily summary sends mail through Graph, so the channel process skips it.
            (Role.CHANNEL, True, True, False),
        ],
    )
    def test_gates(self, role: Role, chats: bool, background: bool, daily: bool) -> None:
        assert runtime_role.runs_chat_poll(role) is chats
        assert runtime_role.runs_background_tasks(role) is background
        assert runtime_role.runs_daily_summary(role) is daily

    def test_tools_declares_no_channel_capability(self) -> None:
        assert runtime_role.declares_channel(Role.TOOLS) is False
        assert runtime_role.declares_channel(Role.CHANNEL) is True
        assert runtime_role.declares_channel(Role.ALL) is True
