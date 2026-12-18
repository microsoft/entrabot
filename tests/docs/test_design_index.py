"""``designs/`` is the one home for design documents, in every state.

``designs/README.md`` indexes each design exactly once, under the section
that matches the state the design itself declares. Shipped designs stay;
they are not deleted or left behind in ``engineering-history/``.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.docs._helpers import FORBIDDEN_PREFIXES, REPO_ROOT

DESIGNS_DIR = REPO_ROOT / "designs"
INDEX = DESIGNS_DIR / "README.md"
HISTORY_DIR = REPO_ROOT / "engineering-history"

# Files in designs/ that are not designs.
NOT_DESIGNS = {"README.md", "PROCESS.md"}

# Index section (an ``## `` heading in README.md) -> states allowed under it.
SECTION_STATES: dict[str, set[str]] = {
    "In flight": {"Under review", "Approved", "Being built"},
    "Proposed, not yet reviewed": {"Draft"},
    "Shipped": {"Shipped", "Partly shipped"},
    "Not pursued": {"Not pursued"},
}

_STATE_LINE = re.compile(r"\*\*State:\*\*\s*([A-Za-z][A-Za-z ]*[a-z])")
_LOCAL_LINK = re.compile(r"\]\(([^)\s#]+\.md)(?:#[^)\s]*)?\)")


def _design_files() -> set[str]:
    return {p.name for p in DESIGNS_DIR.glob("*.md")} - NOT_DESIGNS


def _indexed_designs() -> dict[str, list[str]]:
    """Design filename -> the index sections whose tables link to it."""
    found: dict[str, list[str]] = {}
    section = ""
    for line in INDEX.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        if not line.startswith("|"):
            continue
        cells = line.split("|")
        # The design is the link in the row's first cell; later cells may
        # mention other designs.
        for target in _LOCAL_LINK.findall(cells[1] if len(cells) > 1 else ""):
            if "/" not in target and target not in NOT_DESIGNS:
                found.setdefault(target, []).append(section)
    return found


def _declared_state(name: str) -> str | None:
    head = (DESIGNS_DIR / name).read_text(encoding="utf-8").splitlines()[:15]
    for line in head:
        match = _STATE_LINE.search(line)
        if match:
            return match.group(1).strip()
    return None


def test_every_design_is_indexed_exactly_once() -> None:
    indexed = _indexed_designs()
    files = _design_files()
    assert files, "designs/ holds no design documents"
    missing = sorted(files - indexed.keys())
    assert missing == [], f"designs/README.md does not index: {missing}"
    stale = sorted(indexed.keys() - files)
    assert stale == [], f"designs/README.md indexes files that do not exist: {stale}"
    repeated = sorted(name for name, sections in indexed.items() if len(sections) > 1)
    assert repeated == [], f"indexed in more than one row: {repeated}"


def test_index_section_matches_each_designs_declared_state() -> None:
    problems: list[str] = []
    for name, sections in sorted(_indexed_designs().items()):
        if not (DESIGNS_DIR / name).exists():
            continue
        section = sections[0]
        allowed = SECTION_STATES.get(section)
        state = _declared_state(name)
        if allowed is None:
            problems.append(f"{name}: listed under unknown section {section!r}")
        elif state is None:
            problems.append(f"{name}: no '**State:**' line in its first 15 lines")
        elif state not in allowed:
            problems.append(f"{name}: declares {state!r} but is listed under {section!r}")
    assert problems == [], "\n".join(problems)


def test_index_links_resolve() -> None:
    text = INDEX.read_text(encoding="utf-8")
    broken = [
        target
        for target in re.findall(r"\]\(([^)\s]+)\)", text)
        if not target.startswith(("http://", "https://", "#", "mailto:"))
        and not (DESIGNS_DIR / target.split("#", 1)[0]).exists()
    ]
    assert broken == [], f"broken links in designs/README.md: {broken}"


def test_no_design_documents_left_in_engineering_history() -> None:
    offenders = sorted(
        p.relative_to(REPO_ROOT).as_posix()
        for p in HISTORY_DIR.rglob("*.md")
        if Path(p).name.startswith(FORBIDDEN_PREFIXES)
    )
    offenders += sorted(
        f"engineering-history/{name}/"
        for name in ("architecture", "plans", "prompts", "specs")
        if (HISTORY_DIR / name).exists()
    )
    assert offenders == [], (
        "Design documents belong in designs/, whatever their state; "
        f"move these out of engineering-history/: {offenders}"
    )
