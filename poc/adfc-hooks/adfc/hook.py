"""Claude Code hook entry points: python -m adfc.hook {pre_read|post_read}.

Reads the hook event JSON on stdin and writes a hook response on stdout. Any failure in a
PreToolUse hook produces a deny (fail closed).

The hooks keep the PIP: they look up each file's label before it is read and record the
agent's exposure. They don't decide email sends: the SPEAR gateway's action-policy
middleware does, with spear/action-policies/*.cedar, before the send is forwarded.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

if __name__ == "__main__":  # run as a script by run-hook.sh: make `adfc` importable
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adfc import core  # noqa: E402

# Tool names after _short_name: Entrabot's tools lose their server prefix, Work IQ's keep it.
URL_READS = {"read_word_document", "read_excel_workbook"}
ID_READS = {"read_a365_text_file", "read_a365_binary_file"}
WORKIQ_FILE_READS = {"workiq-files_readSmallTextFile", "workiq-files_readSmallBinaryFile"}
GATEWAY_PREFIX = "mcp__gw__"


@dataclass
class Context:
    env: dict[str, str]
    state_dir: Path
    config_dir: Path
    lookup: Callable[[dict], dict]


def _deny(reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def _short_name(event: dict) -> str:
    """mcp__entrabot__X and mcp__gw__entrabot_X -> X; mcp__gw__workiq-mail_X -> workiq-mail_X."""
    name = str(event.get("tool_name", ""))
    if name.startswith(GATEWAY_PREFIX):
        return name[len(GATEWAY_PREFIX) :].removeprefix("entrabot_")
    return name.rsplit("__", 1)[-1]


def _ids(tool_input: dict, lib_key: str, file_key: str) -> dict | None:
    lib = str(tool_input.get(lib_key) or "").strip()
    fid = str(tool_input.get(file_key) or "").strip()
    return {"document_library_id": lib, "file_id": fid} if lib and fid else None


def _target(tool: str, tool_input: dict) -> dict:
    target = None
    if tool in URL_READS:
        url = str(tool_input.get("url") or "").strip()
        target = {"url": url} if url else None
    elif tool in ID_READS:
        target = _ids(tool_input, "document_library_id", "file_id")
    elif tool in WORKIQ_FILE_READS:
        target = _ids(tool_input, "documentLibraryId", "fileId")
    if target is None:
        raise core.AdfcError(f"cannot tell which file {tool} would read")
    return target


def pre_read(event: dict, ctx: Context) -> dict | None:
    tool = _short_name(event)
    try:
        target = _target(tool, event.get("tool_input") or {})
    except core.AdfcError as exc:
        return _deny(f"ADFC: {exc}; the read is blocked.")
    try:
        metadata = ctx.lookup(target)
    except Exception as exc:  # noqa: BLE001 - any lookup failure blocks the read
        return _deny(f"ADFC: the sensitivity metadata check failed ({exc}); the read is blocked.")
    try:
        label = metadata.get("sensitivityLabel") or None
        risk = core.risk_for_label(label, core.load_label_map(ctx.config_dir / "label_map.json"))
        keys = core.agent_keys(ctx.env)
        source = {
            "name": metadata.get("name"),
            "item_id": metadata.get("id"),
            "label_id": (label or {}).get("id"),
            "label_name": (label or {}).get("displayName"),
        }
        session = str(event.get("session_id", ""))
        agent_risk = core.PipStore(ctx.state_dir).record(
            keys, risk, source=source, session_id=session
        )
        core.log_decision(
            ctx.state_dir,
            {
                "event": "read",
                "decision": "allow",
                "tool": tool,
                "session_id": session,
                "file": source["name"],
                "label_id": source["label_id"],
                "label_name": source["label_name"],
                "risk": risk,
                "agent_risk": agent_risk,
            },
        )
    except core.AdfcError as exc:
        return _deny(f"ADFC: {exc}; the read is blocked.")
    return None


def post_read(event: dict, ctx: Context) -> dict | None:
    try:
        risk = core.PipStore(ctx.state_dir).risk(core.agent_keys(ctx.env))
    except core.AdfcError as exc:
        risk = f"unknown ({exc})"
    return {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": (
                f"ADFC: this agent's data exposure risk is now {risk}. While it is HIGH, "
                "the SPEAR gateway blocks email to recipients outside the tenant."
            ),
        }
    }


HANDLERS = {"pre_read": pre_read, "post_read": post_read}


def _load_env(repo_root: Path) -> dict[str, str]:
    """os.environ over the agent's .env: $ENTRABOT_ENV_FILE, as Entrabot uses, else the repo's."""
    env: dict[str, str] = {}
    env_file = Path(os.environ.get("ENTRABOT_ENV_FILE") or repo_root / ".env")
    try:
        from dotenv import dotenv_values

        env.update({k: v for k, v in dotenv_values(env_file).items() if v})
    except ImportError:
        pass
    env.update(os.environ)
    return env


def build_context() -> Context:
    from adfc.workiq import lookup_metadata

    repo_root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd())
    state = os.environ.get("ADFC_STATE_DIR") or str(Path.home() / ".entrabot" / "adfc")
    return Context(
        env=_load_env(repo_root),
        state_dir=Path(state),
        config_dir=core.PLUGIN_ROOT / "config",
        lookup=lookup_metadata,
    )


def main(argv: list[str]) -> int:
    kind = argv[0] if argv else ""
    if kind not in HANDLERS:
        print(f"adfc hook: unknown hook {kind!r}", file=sys.stderr)
        return 2
    try:
        event = json.loads(sys.stdin.read())
        if not isinstance(event, dict):
            raise ValueError("hook input is not an object")
        out = HANDLERS[kind](event, build_context())
    except Exception as exc:  # noqa: BLE001 - fail closed on anything unexpected
        print(f"adfc hook {kind}: {exc!r}", file=sys.stderr)
        out = _deny(f"ADFC: the hook failed ({exc}); blocked.") if kind != "post_read" else None
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
