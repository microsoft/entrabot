"""WorkIqMcpClient additions the Work IQ relay needs: tools/list and raw tools/call results."""

from __future__ import annotations

import httpx
import pytest
import respx

from entrabot.a365.errors import A365ConsentMissingError, A365McpCallError
from entrabot.a365.mcp_client import WorkIqMcpClient

URL = "https://agent365.svc.cloud.microsoft/agents/servers/mcp_MailTools"
TOOLS = [
    {"name": "SendEmailWithAttachments", "inputSchema": {"type": "object"}},
    {"name": "GetMessage", "inputSchema": {"type": "object"}},
]


def _client() -> WorkIqMcpClient:
    return WorkIqMcpClient(transport=httpx.AsyncHTTPTransport())


@pytest.mark.asyncio
@respx.mock
async def test_list_tools_posts_tools_list() -> None:
    route = respx.post(URL).mock(
        return_value=httpx.Response(200, json={"result": {"tools": TOOLS}})
    )

    tools = await _client().list_tools(endpoint=URL, server_name="mcp_MailTools", token="t-1")

    assert tools == TOOLS
    request = route.calls.last.request
    assert request.headers["authorization"] == "Bearer t-1"
    assert b'"tools/list"' in request.content


@pytest.mark.asyncio
@respx.mock
async def test_list_tools_accepts_sse() -> None:
    respx.post(URL).mock(
        return_value=httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text='event: message\ndata: {"result": {"tools": [{"name": "GetMessage"}]}}\n\n',
        )
    )

    tools = await _client().list_tools(endpoint=URL, server_name="mcp_MailTools", token="t")

    assert tools == [{"name": "GetMessage"}]


@pytest.mark.asyncio
@respx.mock
async def test_list_tools_follows_pagination() -> None:
    respx.post(URL).mock(
        side_effect=[
            httpx.Response(200, json={"result": {"tools": TOOLS[:1], "nextCursor": "c2"}}),
            httpx.Response(200, json={"result": {"tools": TOOLS[1:]}}),
        ]
    )

    tools = await _client().list_tools(endpoint=URL, server_name="mcp_MailTools", token="t")

    assert tools == TOOLS
    assert b'"cursor": "c2"' in respx.calls.last.request.content.replace(b'":"', b'": "')


@pytest.mark.asyncio
@respx.mock
async def test_list_tools_403_is_consent_missing() -> None:
    respx.post(URL).mock(return_value=httpx.Response(403))

    with pytest.raises(A365ConsentMissingError):
        await _client().list_tools(
            endpoint=URL, server_name="mcp_MailTools", token="t", scope="McpServers.Mail.All"
        )


@pytest.mark.asyncio
@respx.mock
async def test_list_tools_missing_tools_is_malformed() -> None:
    respx.post(URL).mock(return_value=httpx.Response(200, json={"result": {}}))

    with pytest.raises(A365McpCallError, match="malformed"):
        await _client().list_tools(endpoint=URL, server_name="mcp_MailTools", token="t")


@pytest.mark.asyncio
@respx.mock
async def test_call_tool_raw_keeps_mcp_shape() -> None:
    raw = {"content": [{"type": "text", "text": '{"message": "Email sent successfully."}'}]}
    respx.post(URL).mock(return_value=httpx.Response(200, json={"result": raw}))

    result = await _client().call_tool(
        endpoint=URL,
        server_name="mcp_MailTools",
        tool_name="SendEmailWithAttachments",
        arguments={},
        token="t",
        unwrap=False,
    )

    assert result == raw


@pytest.mark.asyncio
@respx.mock
async def test_call_tool_still_unwraps_by_default() -> None:
    raw = {"content": [{"type": "text", "text": '{"message": "ok"}'}]}
    respx.post(URL).mock(return_value=httpx.Response(200, json={"result": raw}))

    result = await _client().call_tool(
        endpoint=URL, server_name="mcp_MailTools", tool_name="X", arguments={}, token="t"
    )

    assert result == {"message": "ok"}
