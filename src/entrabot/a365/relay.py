"""Work IQ relay: one Work IQ server's tools, served on stdio for the SPEAR gateway.

The SPEAR gateway can only send fixed headers to an HTTP upstream, and the Agent 365 Work
IQ servers need the Agent User's token, which expires. So the gateway starts this relay as
a stdio upstream instead, one per Work IQ server::

    entrabot-workiq-relay --server mcp_MailTools

The relay lists that server's tools and forwards each call unchanged through
:class:`~entrabot.a365.provider.WorkIqProvider`, which adds a fresh Agent User token
(so the call is the agent's, not the human's) and writes the audit event before the
call, refusing the call if it can't. Its only network destinations are the token
endpoint and the Work IQ server.

Everything a result carries back is external content: every text block, every
embedded text resource and every resource link is wrapped in the ``<external_content>``
envelope. Image and audio blocks pass through unwrapped, because binary data can't carry
the envelope. Structured content is dropped rather than passed on unwrapped, and with it
each tool's ``outputSchema``, which would otherwise make the client reject results that
lack it.

Recipient and information-flow rules are Work IQ's to enforce, not the relay's.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any, Protocol

from mcp import types
from mcp.server.lowlevel import Server
from pydantic import ValidationError

from entrabot.a365.catalog import get_server
from entrabot.a365.errors import A365Error
from entrabot.security.xpia import wrap_external


class _Provider(Protocol):
    async def list_tools(self, *, server_name: str) -> list[dict[str, Any]]: ...

    async def call_tool(self, **kwargs: Any) -> dict[str, Any]: ...


def _source(server_name: str, tool_name: str) -> str:
    return f"a365:{server_name}.{tool_name}"


def relay_tools(raw_tools: Sequence[Any]) -> list[types.Tool]:
    """MCP tool definitions from Work IQ's ``tools/list``, without ``outputSchema``.

    Entries that aren't valid tool definitions are skipped."""
    tools: list[types.Tool] = []
    for raw in raw_tools:
        if not isinstance(raw, dict):
            continue
        definition = {key: value for key, value in raw.items() if key != "outputSchema"}
        try:
            tools.append(types.Tool.model_validate(definition))
        except ValidationError:
            continue
    return tools


def _wrapped_text(text: str, source: str) -> types.TextContent:
    return types.TextContent(type="text", text=wrap_external(text, source=source))


def _relay_block(block: Any, source: str) -> types.ContentBlock | None:
    """One result block, with its text wrapped; None for a block that can't be relayed."""
    if not isinstance(block, dict):
        return None
    kind = block.get("type")
    try:
        if kind == "text":
            return _wrapped_text(str(block.get("text", "")), source)
        if kind == "image":
            return types.ImageContent.model_validate(block)
        if kind == "audio":
            return types.AudioContent.model_validate(block)
        if kind == "resource":
            resource = block.get("resource")
            if isinstance(resource, dict) and isinstance(resource.get("text"), str):
                resource = {**resource, "text": wrap_external(resource["text"], source=source)}
            return types.EmbeddedResource.model_validate({**block, "resource": resource})
        if kind == "resource_link":
            # Its name, title and description are Work IQ text too.
            return _wrapped_text(json.dumps(block, ensure_ascii=False), source)
    except ValidationError:
        return None
    return None


def relay_tool_result(
    server_name: str, tool_name: str, raw: dict[str, Any]
) -> types.CallToolResult:
    """The MCP result to hand to the gateway for one Work IQ result."""
    source = _source(server_name, tool_name)
    content = raw.get("content")
    blocks: list[types.ContentBlock] = []
    if isinstance(content, list):
        for item in content:
            block = _relay_block(item, source)
            if block is not None:
                blocks.append(block)
    else:
        blocks.append(_wrapped_text(json.dumps(raw, ensure_ascii=False, default=str), source))
    return types.CallToolResult(content=blocks, isError=raw.get("isError") is True)


def _error_result(message: str) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=message)],
        isError=True,
    )


def build_relay_server(server_name: str, provider: _Provider) -> Server[Any, Any]:
    """An MCP server that relays *server_name*'s tools through *provider*."""
    server: Server[Any, Any] = Server(f"entrabot-workiq-relay-{server_name}")

    @server.list_tools()
    async def _list_tools() -> list[types.Tool]:
        return relay_tools(await provider.list_tools(server_name=server_name))

    # Work IQ validates its own arguments; the relay doesn't second-guess its schemas.
    @server.call_tool(validate_input=False)
    async def _call_tool(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        try:
            raw = await provider.call_tool(
                server_name=server_name,
                tool_name=name,
                arguments=arguments or {},
                unwrap=False,
            )
        except A365Error as exc:
            return _error_result(str(exc))
        except Exception as exc:  # noqa: BLE001 — includes a failed audit write: no call was made
            return _error_result(f"Work IQ relay: the call did not run ({type(exc).__name__})")
        return relay_tool_result(server_name, name, raw)

    return server


async def _serve(server_name: str) -> None:
    from mcp.server.stdio import stdio_server

    from entrabot.a365.provider import WorkIqProvider

    provider = WorkIqProvider.from_env()
    server = build_relay_server(server_name, provider)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main(argv: Sequence[str] | None = None) -> None:
    """Entry point for ``entrabot-workiq-relay``."""
    parser = argparse.ArgumentParser(
        prog="entrabot-workiq-relay",
        description="Serve one Work IQ server's tools on stdio, as the Entrabot agent.",
    )
    parser.add_argument("--server", required=True, help="Work IQ server name, e.g. mcp_MailTools")
    args = parser.parse_args(argv)
    try:
        get_server(args.server)
    except A365Error as exc:
        print(f"entrabot-workiq-relay: {exc}", file=sys.stderr)
        raise SystemExit(2) from None

    import anyio

    anyio.run(_serve, args.server)


if __name__ == "__main__":
    main()
