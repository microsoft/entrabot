"""WorkIqProvider additions the Work IQ relay needs: list_tools and raw call results."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from entrabot.a365.errors import A365ServerNotConfiguredError
from entrabot.a365.provider import WorkIqProvider
from entrabot.a365.tokens import WorkIqTokenRequest

MAIL_AUDIENCE = "ea9ffc3e-8a23-4a7d-836d-234d7c7565c1"


class FakeClient:
    def __init__(self) -> None:
        self.list_calls: list[dict[str, Any]] = []
        self.calls: list[dict[str, Any]] = []

    async def list_tools(self, **kwargs: Any) -> list[dict[str, Any]]:
        self.list_calls.append(kwargs)
        return [{"name": "GetMessage"}]

    async def call_tool(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"content": []}


class Tokens:
    def __init__(self) -> None:
        self.requests: list[WorkIqTokenRequest] = []

    async def get_token(self, request: WorkIqTokenRequest) -> str:
        self.requests.append(request)
        return "tok"


def _manifest(tmp_path: Path) -> Path:
    path = tmp_path / "ToolingManifest.json"
    path.write_text(
        json.dumps(
            {
                "mcpServers": [
                    {
                        "mcpServerName": "mcp_MailTools",
                        "mcpServerUniqueName": "mcp_MailTools",
                        "url": "https://example.test/mail",
                        "scope": "McpServers.Mail.All",
                        "audience": MAIL_AUDIENCE,
                    }
                ]
            }
        )
    )
    return path


@pytest.mark.asyncio
async def test_list_tools_uses_manifest_endpoint_and_agent_token(tmp_path: Path) -> None:
    client, tokens = FakeClient(), Tokens()
    provider = WorkIqProvider(
        manifest_path=_manifest(tmp_path), token_provider=tokens, mcp_client=client
    )

    tools = await provider.list_tools(server_name="mcp_MailTools")

    assert tools == [{"name": "GetMessage"}]
    assert client.list_calls == [
        {
            "endpoint": "https://example.test/mail",
            "server_name": "mcp_MailTools",
            "token": "tok",
            "scope": "McpServers.Mail.All",
        }
    ]
    assert tokens.requests[0].audience == MAIL_AUDIENCE


@pytest.mark.asyncio
async def test_list_tools_refuses_server_missing_from_manifest(tmp_path: Path) -> None:
    provider = WorkIqProvider(
        manifest_path=_manifest(tmp_path), token_provider=Tokens(), mcp_client=FakeClient()
    )

    with pytest.raises(A365ServerNotConfiguredError):
        await provider.list_tools(server_name="mcp_WordServer")


@pytest.mark.asyncio
async def test_call_tool_passes_unwrap_through(tmp_path: Path) -> None:
    client = FakeClient()
    provider = WorkIqProvider(
        manifest_path=_manifest(tmp_path), token_provider=Tokens(), mcp_client=client
    )

    await provider.call_tool(
        server_name="mcp_MailTools", tool_name="GetMessage", arguments={}, unwrap=False
    )

    assert client.calls[0]["unwrap"] is False


@pytest.mark.asyncio
async def test_call_tool_default_does_not_send_unwrap(tmp_path: Path) -> None:
    # Existing adapters and fakes don't know the keyword; the default call stays unchanged.
    client = FakeClient()
    provider = WorkIqProvider(
        manifest_path=_manifest(tmp_path), token_provider=Tokens(), mcp_client=client
    )

    await provider.call_tool(server_name="mcp_MailTools", tool_name="GetMessage", arguments={})

    assert "unwrap" not in client.calls[0]
