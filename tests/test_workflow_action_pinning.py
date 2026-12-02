"""Every GitHub Action a workflow uses must be pinned to a full commit SHA.

A tag such as ``actions/checkout@v4`` can be moved to different code by
whoever controls the action's repository, and the workflow would then run
that code with this repository's permissions. A 40-character commit SHA
names one exact commit and cannot be moved. The microsoft organization
refuses to run a workflow that uses an action by tag or branch.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"

USES_LINE = re.compile(r"^\s*(?:-\s*)?uses:\s*(?P<ref>[^\s#]+)")
FULL_SHA = re.compile(r"[0-9a-f]{40}")
DOCKER_DIGEST = re.compile(r"docker://.+@sha256:[0-9a-f]{64}")


def is_pinned(ref: str) -> bool:
    """Say whether a ``uses:`` value names code that cannot change under it."""
    ref = ref.strip("'\"")
    if ref.startswith("./"):
        return True
    if ref.startswith("docker://"):
        return DOCKER_DIGEST.fullmatch(ref) is not None
    _, separator, version = ref.rpartition("@")
    return bool(separator) and FULL_SHA.fullmatch(version) is not None


def workflow_uses() -> list[tuple[str, int, str]]:
    """Return (file name, line number, reference) for each ``uses:`` line."""
    found: list[tuple[str, int, str]] = []
    for path in sorted(WORKFLOWS_DIR.glob("*.y*ml")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            match = USES_LINE.match(line)
            if match:
                found.append((path.name, number, match.group("ref")))
    return found


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("actions/checkout@11d5960a326750d5838078e36cf38b85af677262", True),
        ("github/codeql-action/init@915412ff23e8b7659517e607487dbeae018f2934", True),
        ("./.github/actions/local", True),
        ("docker://alpine@sha256:" + "a" * 64, True),
        ("actions/checkout@v4", False),
        ("actions/checkout@v4.4.0", False),
        ("actions/checkout@main", False),
        ("actions/checkout@11d5960", False),
        ("actions/checkout", False),
        ("docker://alpine:3.20", False),
    ],
)
def test_is_pinned(ref: str, expected: bool) -> None:
    assert is_pinned(ref) is expected


def test_workflows_are_found() -> None:
    assert workflow_uses(), f"no 'uses:' lines found under {WORKFLOWS_DIR}"


def test_every_action_is_pinned_to_a_full_commit_sha() -> None:
    unpinned = [
        f"{name}:{number}: {ref}" for name, number, ref in workflow_uses() if not is_pinned(ref)
    ]
    assert not unpinned, (
        "These actions are used by tag or branch. Pin each to its 40-character "
        "commit SHA, with the version in a comment after it:\n" + "\n".join(unpinned)
    )
