"""Which part of Entrabot this process runs, for running behind the SPEAR gateway.

``ENTRABOT_ROLE`` picks one of three roles:

* ``all`` (the default): today's single server, with every tool, the background
  checks and channel pushes.
* ``tools``: the server the SPEAR gateway starts as an upstream. It serves Entrabot's
  tools minus :data:`BYPASS_TOOLS` (the ones that reach Microsoft 365 data through
  Graph when Work IQ offers a route) and runs no background checks: the gateway
  relays no channel pushes, so a poll here would only duplicate the channel's.
* ``channel``: the server registered directly in the host, beside the gateway. It
  runs the background checks and pushes into the session, and serves no tools, so it
  offers the model no route around the gateway.

``ENTRABOT_HOST`` names the host when the MCP client's name can't: behind the gateway
the client is ``gw``, which would make ``send_teams_message`` block waiting for a
sponsor reply that Claude Code delivers as a push instead. It is an environment
variable, not a tool parameter, so the model can't change it.
"""

from __future__ import annotations

import os
from enum import Enum

from mcp.server.fastmcp import FastMCP


class Role(Enum):
    ALL = "all"
    TOOLS = "tools"
    CHANNEL = "channel"


# Tools that reach Microsoft 365 data through Graph directly, where Work IQ has a route:
# mail through Work IQ Mail, files through Work IQ OneDrive/SharePoint. Teams tools stay:
# Teams has no Work IQ route yet. Word and Excel tools stay: they already call Work IQ.
BYPASS_TOOLS: frozenset[str] = frozenset(
    {
        # Mail
        "send_email",
        "read_email",
        "run_daily_summary",
        # Files, OneDrive, SharePoint and Excel ranges
        "resolve_file_url",
        "list_recent_files",
        "read_file",
        "list_workbook_worksheets",
        "read_workbook_range",
        "add_file_comment",
        "write_text_file",
        "upload_file",
        "share_file",
    }
)

CHANNEL_PUSH_HOSTS: frozenset[str] = frozenset({"claude-code", "claude-ai", "claude code"})


def get_role() -> Role:
    """The role from ``ENTRABOT_ROLE``; unset or empty is :attr:`Role.ALL`.

    An unknown value raises instead of falling back to ``all``, which would expose the
    bypass tools behind the gateway."""
    raw = os.environ.get("ENTRABOT_ROLE", "").strip().lower()
    if not raw:
        return Role.ALL
    try:
        return Role(raw)
    except ValueError:
        allowed = ", ".join(role.value for role in Role)
        raise ValueError(f"ENTRABOT_ROLE must be one of {allowed}, not {raw!r}") from None


def host_override() -> str | None:
    """The host named by ``ENTRABOT_HOST``, lowercased; None when unset or blank."""
    raw = os.environ.get("ENTRABOT_HOST", "").strip().lower()
    return raw or None


def has_channel_push(*, client_host: str, cached_host: str) -> bool:
    """Whether the host delivers sponsor replies as channel pushes.

    ``ENTRABOT_HOST`` decides when set; otherwise the MCP client's name does."""
    override = host_override()
    if override is not None:
        return override in CHANNEL_PUSH_HOSTS
    return client_host in CHANNEL_PUSH_HOSTS or cached_host in CHANNEL_PUSH_HOSTS


def apply_role(server: FastMCP, role: Role) -> None:
    """Remove the tools this role must not serve."""
    if role is Role.ALL:
        return
    names = [tool.name for tool in server._tool_manager.list_tools()]
    for name in names:
        if role is Role.CHANNEL or name in BYPASS_TOOLS:
            server.remove_tool(name)


def runs_chat_poll(role: Role) -> bool:
    """Whether this process polls the watched Teams chats."""
    return role is not Role.TOOLS


def runs_background_tasks(role: Role) -> bool:
    """Whether this process runs the email poll, chat discovery and persona-sati heartbeat."""
    return role is not Role.TOOLS


def runs_daily_summary(role: Role) -> bool:
    """Whether this process sends the daily summary, which goes out through Graph mail."""
    return role is Role.ALL


def declares_channel(role: Role) -> bool:
    """Whether this process declares the ``claude/channel`` capability."""
    return role is not Role.TOOLS
