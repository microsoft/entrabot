#!/usr/bin/env python3
"""Claude Code PreToolUse hook: gate high-blast-radius entrabot tools on body-prompt load.

Why this exists
---------------

The SessionStart hook (``inject_body_prompt.py``) reads
``prompts/agent_system.md`` and emits its content as
``additionalContext``. When the body is small enough Claude Code
inlines it; when it isn't (currently ~24KB) the harness persists it to
a file and inlines only a 2KB preview. The model can technically still
fetch the persisted file — but in practice it doesn't, and the safety
rules embedded in the body (audit-before-act, channel discipline,
attribution) get skipped.

This hook is the mechanical fallback. Before any of the gated tools
fire — all of which create state visible to humans outside this
terminal — the hook scans the transcript for evidence that the model
*itself* engaged with the body prompt this session. Two acceptable
sentinels:

  1. A ``Read`` tool call whose ``file_path`` lands on
     ``prompts/agent_system.md`` or any file under ``prompts/anatomy/``.
  2. A ``mcp__persona-sati__get_system_prompt`` tool call.

The SessionStart hook output is NOT a sentinel — that's the exact
failure mode this gate exists to catch.

Override: ``ENTRABOT_SKIP_BODY_PROMPT_GATE=true`` for emergency
bypass, mirroring ``block_local_memory_write.py``'s convention.

Exit codes (Claude Code convention):
  0 — allow
  2 — block; JSON decision on stdout, reason on stderr for the model

It never exits with any other code: input it cannot decode or parse, and any other
unexpected error, is a block (exit 2) with one line on stderr. See ``run()``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

_GATED_TOOLS = {
    "mcp__entrabot__send_email",
    "mcp__entrabot__send_teams_message",
    "mcp__entrabot__send_card",
    "mcp__entrabot__add_teams_member",
    "mcp__entrabot__create_chat",
    "mcp__entrabot__delete_teams_message",
    "mcp__entrabot__add_teams_reaction",
    "mcp__entrabot__remove_teams_reaction",
    # The same actions behind the SPEAR gateway (spear/gateway.toml): Claude Code names
    # them mcp__gw__<server>_<tool>. Mail and sharing go through Work IQ there.
    "mcp__gw__entrabot_send_teams_message",
    "mcp__gw__entrabot_send_card",
    "mcp__gw__entrabot_add_teams_member",
    "mcp__gw__entrabot_create_chat",
    "mcp__gw__entrabot_delete_teams_message",
    "mcp__gw__entrabot_add_teams_reaction",
    "mcp__gw__entrabot_remove_teams_reaction",
    "mcp__gw__workiq-mail_SendEmailWithAttachments",
    "mcp__gw__workiq-mail_SendDraftMessage",
    "mcp__gw__workiq-mail_ReplyToMessage",
    "mcp__gw__workiq-mail_ReplyAllToMessage",
    "mcp__gw__workiq-mail_ReplyWithFullThread",
    "mcp__gw__workiq-mail_ReplyAllWithFullThread",
    "mcp__gw__workiq-mail_ForwardMessage",
    "mcp__gw__workiq-mail_ForwardMessageWithFullThread",
    "mcp__gw__workiq-files_shareFileOrFolder",
}
_ENV_OVERRIDE = "ENTRABOT_SKIP_BODY_PROMPT_GATE"
_HOOK_NAME = "require_body_prompt"
_PERSONA_SENTINEL = "mcp__persona-sati__get_system_prompt"
_BOOTSTRAP_SENTINEL = "mcp__persona-sati__bootstrap_session"
_BODY_FILE_SUFFIX = "prompts/agent_system.md"
_ANATOMY_DIR_FRAGMENT = "prompts/anatomy/"
_MAX_TRANSCRIPT_BYTES = 50 * 1024 * 1024  # 50 MB ceiling — bounds worst-case scan


def _transcript_has_body_load(transcript_path: str) -> bool:
    """Return True iff the transcript contains a body-prompt sentinel.
    
    Acceptable sentinels:
      1. Read of prompts/agent_system.md or prompts/anatomy/*.md
      2. mcp__persona-sati__get_system_prompt tool_use
      3. Successful mcp__persona-sati__bootstrap_session tool result with
         mind_contract_available: true
    """
    p = Path(transcript_path)
    if not p.is_file():
        return False
    try:
        if p.stat().st_size > _MAX_TRANSCRIPT_BYTES:
            return False
    except OSError:
        return False

    # Track bootstrap_session tool_use IDs so we can validate their results
    bootstrap_tool_ids: set[str] = set()

    try:
        with p.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                msg = entry.get("message")
                if not isinstance(msg, dict):
                    continue
                content = msg.get("content")
                if not isinstance(content, list):
                    continue
                
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    
                    # Check for tool_use sentinels
                    if block.get("type") == "tool_use":
                        name = block.get("name", "")
                        if name == _PERSONA_SENTINEL:
                            return True
                        if name == _BOOTSTRAP_SENTINEL:
                            # Remember this tool_use ID to validate its result later
                            tool_id = block.get("id")
                            if tool_id:
                                bootstrap_tool_ids.add(tool_id)
                        if name == "Read":
                            fp = str(
                                (block.get("input") or {}).get("file_path", "")
                            ).replace("\\", "/")
                            if fp.endswith(_BODY_FILE_SUFFIX) or _ANATOMY_DIR_FRAGMENT in fp:
                                return True
                    
                    # Check for bootstrap_session tool_result
                    elif block.get("type") == "tool_result":
                        tool_use_id = block.get("tool_use_id")
                        if tool_use_id in bootstrap_tool_ids:
                            # Parse the result and check mind_contract_available
                            content_str = block.get("content", "")
                            if isinstance(content_str, str):
                                try:
                                    result = json.loads(content_str)
                                    if (
                                        isinstance(result, dict)
                                        and result.get("mind_contract_available") is True
                                    ):
                                        return True
                                except json.JSONDecodeError:
                                    pass
    except OSError:
        return False
    return False


def main() -> int:
    payload = _read_payload()  # raises on undecodable or malformed input; run() blocks

    tool_name = payload.get("tool_name")
    if tool_name not in _GATED_TOOLS:
        return 0
    if os.environ.get(_ENV_OVERRIDE, "").lower() == "true":
        return 0

    transcript_path = payload.get("transcript_path")
    if transcript_path and _transcript_has_body_load(transcript_path):
        return 0

    reason = (
        f"Body prompt gate: '{tool_name}' is high-blast-radius (creates state "
        f"visible to humans outside this terminal) and requires that the body "
        f"prompt be explicitly loaded this session before use. The SessionStart "
        f"hook injecting context does NOT count — the model must engage with "
        f"the rules itself.\n\n"
        f"To unblock, do ONE of these, then retry the tool:\n"
        f"  - Read prompts/agent_system.md (and the prompts/anatomy/*.md files "
        f"it @includes)\n"
        f"  - Call mcp__persona-sati__bootstrap_session() (if persona-sati is "
        f"connected) and receive a result with mind_contract_available: true\n"
        f"  - Call mcp__persona-sati__get_system_prompt() (if persona-sati is "
        f"connected, compatibility path)\n\n"
        f"Emergency bypass: set {_ENV_OVERRIDE}=true in the MCP server "
        f"environment. Use only when you've read the body prompt out-of-band "
        f"(e.g. a sub-agent that won't appear in this transcript)."
    )
    print(json.dumps({"decision": "block", "reason": reason}))
    print(
        f"blocked: {tool_name} — body prompt not loaded this session. "
        f"Read prompts/agent_system.md, call {_BOOTSTRAP_SENTINEL}, "
        f"or call {_PERSONA_SENTINEL} first.",
        file=sys.stderr,
    )
    return 2


def _use_utf8_output() -> None:
    """Write stdout and stderr as UTF-8 whatever the console code page is.

    Claude Code reads hook output as UTF-8, and a block message can quote a path that the
    Windows ANSI code page cannot encode at all.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            continue


def _read_payload() -> dict:
    """The hook input, decoded as UTF-8 from the raw bytes.

    Claude Code writes UTF-8 JSON. ``sys.stdin.read()`` would decode it in the locale's
    code page on Windows (cp1252), which raises on ordinary characters and turns a
    non-ASCII path into mojibake that no longer matches the real one. Raises on anything
    that is not a JSON object; an empty input is an empty payload.
    """
    buffer = getattr(sys.stdin, "buffer", None)
    text = buffer.read().decode("utf-8-sig") if buffer is not None else sys.stdin.read()
    if not text.strip():
        return {}
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("hook input is not a JSON object")
    return payload


def run() -> int:
    """``main()`` with the guarantee a gate needs: it only ever returns 0 or 2.

    Exit 1 means "the hook itself broke". Claude Code blocks on that only when the hook
    is configured with ``onFailure: block`` (2.1.295 and later); older versions let the
    tool call through. So anything unexpected, such as input that cannot be decoded or
    parsed, becomes an explicit block with one line saying why.
    """
    _use_utf8_output()
    try:
        return main()
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"[:200]
        print(
            f"blocked: the {_HOOK_NAME} hook could not evaluate this tool call "
            f"({detail!a}); failing closed",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    sys.exit(run())
