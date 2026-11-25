"""The plugin's hook matchers catch the governed tools under both MCP setups.

Claude Code treats a matcher as a regular expression over the full tool name. Without the
SPEAR gateway the tools are mcp__entrabot__<tool>; behind it they are mcp__gw__<server>_<tool>.
"""

import json
import re

import pytest
from adfc import core

HOOKS = json.loads((core.PLUGIN_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))

READS = [
    "mcp__entrabot__read_word_document",
    "mcp__entrabot__read_excel_workbook",
    "mcp__entrabot__read_a365_text_file",
    "mcp__entrabot__read_a365_binary_file",
    "mcp__gw__entrabot_read_word_document",
    "mcp__gw__entrabot_read_excel_workbook",
    "mcp__gw__entrabot_read_a365_text_file",
    "mcp__gw__entrabot_read_a365_binary_file",
    "mcp__gw__workiq-files_readSmallTextFile",
    "mcp__gw__workiq-files_readSmallBinaryFile",
]
SENDS = [
    "mcp__entrabot__send_email",
    *(
        f"mcp__gw__workiq-mail_{t}"
        for t in (
            "SendEmailWithAttachments",
            "SendDraftMessage",
            "ReplyToMessage",
            "ReplyAllToMessage",
            "ReplyWithFullThread",
            "ReplyAllWithFullThread",
            "ForwardMessage",
            "ForwardMessageWithFullThread",
        )
    ),
]
NOT_GOVERNED = [
    "mcp__gw__entrabot_send_teams_message",
    "mcp__gw__workiq-mail_CreateDraftMessage",
    "mcp__gw__workiq-files_getFileOrFolderMetadataByUrl",
    "mcp__gw__entrabot_read_word_documentX",
]


def _hooks_for(event: str, tool: str) -> list[str]:
    commands = []
    for entry in HOOKS["hooks"][event]:
        if re.search(entry["matcher"], tool):
            commands += [h["command"] for h in entry["hooks"]]
    return commands


def _cmd(kind: str) -> str:
    return f'ADFC_HOOK={kind}; . "${{CLAUDE_PLUGIN_ROOT}}/run-hook.sh"'


@pytest.mark.parametrize("tool", READS)
def test_reads_get_pre_and_post_read(tool):
    assert _hooks_for("PreToolUse", tool) == [_cmd("pre_read")]
    assert _hooks_for("PostToolUse", tool) == [_cmd("post_read")]


@pytest.mark.parametrize("tool", SENDS)
def test_sends_are_left_to_the_spear_gateway(tool):
    # The gateway's action-policy decides sends (spear/action-policies); no hook runs.
    assert _hooks_for("PreToolUse", tool) == []
    assert _hooks_for("PostToolUse", tool) == []


@pytest.mark.parametrize("tool", NOT_GOVERNED)
def test_other_tools_are_not_matched(tool):
    assert _hooks_for("PreToolUse", tool) == []
    assert _hooks_for("PostToolUse", tool) == []
