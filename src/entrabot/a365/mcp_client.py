"""Low-level client for Microsoft-hosted Work IQ MCP servers."""

from __future__ import annotations

import json
from typing import Any

import httpx

from entrabot.a365.errors import A365ConsentMissingError, A365McpCallError

_MAX_ERROR_DETAIL = 500
_MAX_LIST_PAGES = 20


def _parse_sse_message(text: str) -> dict[str, Any]:
    """Return the first JSON ``data:`` payload from an MCP SSE response."""
    data_lines: list[str] = []
    for line in text.splitlines():
        if not line:
            if data_lines:
                break
            continue
        if line.startswith("data:"):
            data_lines.append(line.removeprefix("data:").strip())
    if not data_lines:
        raise ValueError("missing SSE data payload")
    parsed = json.loads("\n".join(data_lines))
    if not isinstance(parsed, dict):
        raise ValueError("SSE data payload is not a JSON object")
    return parsed


def _unwrap_tool_result(result: dict[str, Any]) -> dict[str, Any]:
    """Unwrap MCP ``tools/call`` text JSON content when present."""
    if result.get("isError") is True:
        return result
    content = result.get("content")
    if not isinstance(content, list) or not content:
        return result
    first = content[0]
    if not isinstance(first, dict) or first.get("type") != "text":
        return result
    text = first.get("text")
    if not isinstance(text, str):
        return result
    try:
        parsed = json.loads(text)
    except ValueError:
        return result
    if isinstance(parsed, dict):
        return parsed
    return result


class WorkIqMcpClient:
    """HTTP wrapper for Work IQ MCP tool calls."""

    def __init__(
        self,
        *,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._timeout = timeout
        self._transport = transport

    async def call_tool(
        self,
        *,
        endpoint: str,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
        token: str,
        scope: str = "",
        unwrap: bool = True,
    ) -> dict[str, Any]:
        """Call one tool on a Work IQ MCP server.

        With ``unwrap`` (the default) a result whose first block is JSON text comes back as
        that JSON object, for the typed adapters. Without it the MCP result comes back as
        is, for the Work IQ relay."""
        result = await self._rpc(
            endpoint=endpoint,
            server_name=server_name,
            label=tool_name,
            method="tools/call",
            params={"name": tool_name, "arguments": arguments},
            token=token,
            scope=scope,
        )
        return _unwrap_tool_result(result) if unwrap else result

    async def list_tools(
        self,
        *,
        endpoint: str,
        server_name: str,
        token: str,
        scope: str = "",
    ) -> list[dict[str, Any]]:
        """List a Work IQ MCP server's tools, following ``nextCursor`` pages."""
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(_MAX_LIST_PAGES):
            params: dict[str, Any] = {"cursor": cursor} if cursor else {}
            result = await self._rpc(
                endpoint=endpoint,
                server_name=server_name,
                label="tools/list",
                method="tools/list",
                params=params,
                token=token,
                scope=scope,
            )
            page = result.get("tools")
            if not isinstance(page, list):
                raise A365McpCallError(
                    server_name, "tools/list", "malformed MCP response: missing tools"
                )
            tools.extend(item for item in page if isinstance(item, dict))
            next_cursor = result.get("nextCursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                return tools
            cursor = next_cursor
        raise A365McpCallError(server_name, "tools/list", "too many pages")

    async def _rpc(
        self,
        *,
        endpoint: str,
        server_name: str,
        label: str,
        method: str,
        params: dict[str, Any],
        token: str,
        scope: str,
    ) -> dict[str, Any]:
        """Send one JSON-RPC request and return its ``result`` object, or raise."""
        tool_name = label
        payload = {
            "jsonrpc": "2.0",
            "id": "entrabot-work-iq-call",
            "method": method,
            "params": params,
        }
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(
                    endpoint,
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json",
                    },
                )
        except httpx.HTTPError as exc:
            # No answer at all (connect, proxy, timeout, dropped connection). The tools promise
            # a Work IQ error for every Work IQ failure; the exception's text is not included,
            # as it can carry the request.
            reason = f"the request failed before an answer ({type(exc).__name__})"
            raise A365McpCallError(server_name, tool_name, reason) from exc

        if response.status_code == 401:
            raise A365McpCallError(server_name, tool_name, "token rejected with 401")
        if response.status_code == 403:
            raise A365ConsentMissingError(server_name, scope or "unknown scope")
        if response.status_code >= 400:
            raise A365McpCallError(server_name, tool_name, f"HTTP {response.status_code}")

        try:
            if response.headers.get("content-type", "").lower().startswith("text/event-stream"):
                body = _parse_sse_message(response.text)
            else:
                body = response.json()
        except ValueError:
            raise A365McpCallError(
                server_name,
                tool_name,
                f"non-JSON MCP response (HTTP {response.status_code})",
            ) from None
        if not isinstance(body, dict):
            raise A365McpCallError(
                server_name,
                tool_name,
                "malformed MCP response: non-object body",
            )
        if "error" in body:
            from entrabot.security.xpia import wrap_external

            # The JSON-RPC error body is Work IQ-controlled text; it reaches the
            # model, so truncate first (keeping the envelope closed) and wrap.
            wrapped = wrap_external(
                str(body["error"])[:_MAX_ERROR_DETAIL],
                source=f"a365:{server_name}.{tool_name}",
            )
            raise A365McpCallError(server_name, tool_name, wrapped)
        result = body.get("result")
        if not isinstance(result, dict):
            raise A365McpCallError(server_name, tool_name, "malformed MCP response: missing result")
        return result
