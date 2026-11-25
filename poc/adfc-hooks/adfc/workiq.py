"""Fresh file metadata (including the Purview label) from Work IQ ODSP.

Runs inside Entrabot's venv so it can use the agent's own Work IQ provider, which audits
the call and authenticates as the Agent User.
"""

from __future__ import annotations

import asyncio
import json

TIMEOUT_SECONDS = 45
SERVER = "mcp_ODSPRemoteServer"


def _unwrap(result: object) -> dict:
    if isinstance(result, dict) and isinstance(result.get("content"), list) and result["content"]:
        text = result["content"][0].get("text") if isinstance(result["content"][0], dict) else None
        if isinstance(text, str):
            result = json.loads(text)
    if not isinstance(result, dict):
        raise ValueError("Work IQ returned no metadata object")
    if result.get("isError") or result.get("error"):
        raise ValueError(f"Work IQ error: {str(result.get('error') or result)[:200]}")
    if not (result.get("id") or result.get("name")):
        raise ValueError("Work IQ metadata has no file id or name")
    return result


async def _call(target: dict) -> dict:
    from entrabot.a365.provider import WorkIqProvider

    if "url" in target:
        tool, args = "getFileOrFolderMetadataByUrl", {"fileOrFolderUrl": target["url"]}
    else:
        tool = "getFileOrFolderMetadata"
        args = {
            "documentLibraryId": target["document_library_id"],
            "fileOrFolderId": target["file_id"],
        }
    result = await WorkIqProvider.from_env().call_tool(
        server_name=SERVER, tool_name=tool, arguments=args
    )
    return _unwrap(result)


def lookup_metadata(target: dict) -> dict:
    return asyncio.run(asyncio.wait_for(_call(target), TIMEOUT_SECONDS))
