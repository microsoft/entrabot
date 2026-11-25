"""The body-prompt gate covers the same actions behind the SPEAR gateway.

Behind the gateway Claude Code names tools ``mcp__gw__<server>_<tool>``: Entrabot's Teams
tools become ``mcp__gw__entrabot_*`` and Work IQ's mail and file tools are reached through
``workiq-mail`` and ``workiq-files``. A renamed tool that slips out of the gate would let a
send happen before the agent's rules were read.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOK_SCRIPT = REPO_ROOT / "scripts" / "hooks" / "require_body_prompt.py"
SETTINGS = REPO_ROOT / ".claude" / "settings.json"

GATEWAY_GATED = [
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
]


def _hook_module():  # noqa: ANN202
    spec = importlib.util.spec_from_file_location("require_body_prompt", HOOK_SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _gate_matcher() -> re.Pattern[str]:
    settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
    for entry in settings["hooks"]["PreToolUse"]:
        for hook in entry["hooks"]:
            if "require_body_prompt.py" in hook.get("command", ""):
                return re.compile(entry["matcher"])
    raise AssertionError("no PreToolUse entry runs require_body_prompt.py")


def _run_hook(tool_name: str) -> subprocess.CompletedProcess[str]:
    fd, path = tempfile.mkstemp(suffix=".jsonl", text=True)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps({"message": {"role": "assistant", "content": []}}) + "\n")
    try:
        env = {k: v for k, v in os.environ.items() if k != "ENTRABOT_SKIP_BODY_PROMPT_GATE"}
        return subprocess.run(
            [sys.executable, str(HOOK_SCRIPT)],
            input=json.dumps({"tool_name": tool_name, "transcript_path": path}),
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )
    finally:
        os.unlink(path)


@pytest.mark.parametrize("tool_name", GATEWAY_GATED)
def test_gateway_name_is_gated(tool_name: str) -> None:
    assert tool_name in _hook_module()._GATED_TOOLS


@pytest.mark.parametrize("tool_name", GATEWAY_GATED)
def test_gateway_name_blocks_without_rules_read(tool_name: str) -> None:
    result = _run_hook(tool_name)
    assert result.returncode == 2, result.stdout


def test_direct_names_still_gated() -> None:
    gated = _hook_module()._GATED_TOOLS
    assert "mcp__entrabot__send_teams_message" in gated
    assert "mcp__entrabot__send_email" in gated


def test_settings_matcher_covers_exactly_the_gated_tools() -> None:
    # The hook only runs for tools the matcher selects; a gated name the matcher misses
    # is never checked.
    matcher = _gate_matcher()
    gated = _hook_module()._GATED_TOOLS
    for name in gated:
        assert matcher.search(name), name
    for name in (
        "mcp__gw__entrabot_read_teams_messages",
        "mcp__gw__workiq-mail_GetMessage",
        "mcp__gw__workiq-files_readSmallTextFile",
        "mcp__entrabot__read_email",
    ):
        assert not matcher.search(name), name
