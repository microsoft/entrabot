"""scripts/macvm.sh: throwaway Macs (Tart VMs) for attacking the macOS sandbox.

Run against a fake ``tart`` that records what it was asked to do.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a macOS tool, written in bash")

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "macvm.sh"

FAKE_TART = """#!/bin/bash
echo "$*" >> "$FAKE_TART_LOG"
case "$1" in
  list) cat "$FAKE_TART_VMS" 2>/dev/null ;;
  clone) echo "$3" >> "$FAKE_TART_VMS" ;;
esac
exit 0
"""


@pytest.fixture
def fake(tmp_path: Path) -> dict:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tart = bin_dir / "tart"
    tart.write_text(FAKE_TART)
    tart.chmod(0o755)
    log = tmp_path / "tart.log"
    log.write_text("")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "FAKE_TART_LOG": str(log),
        "FAKE_TART_VMS": str(tmp_path / "vms"),
    }
    return {"env": env, "log": log, "vms": tmp_path / "vms"}


def _run(fake: dict, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["/bin/bash", str(SCRIPT), *args],
        env={**fake["env"], **(env or {})},
        capture_output=True,
        text=True,
        timeout=60,
    )


def _calls(fake: dict) -> list[str]:
    time.sleep(0.2)  # "tart run" is started in the background
    return fake["log"].read_text().splitlines()


def test_up_clones_starts_and_copies_the_tree_without_secrets(fake: dict) -> None:
    done = _run(fake, "up")
    assert done.returncode == 0, done.stderr
    calls = _calls(fake)
    clone = next(call for call in calls if call.startswith("clone "))
    assert clone == "clone ghcr.io/cirruslabs/macos-golden-gate-base:latest entrabot-test-1"
    start = next(call for call in calls if call.startswith("run "))
    assert start.startswith("run entrabot-test-1 ")
    # No window, and nothing shared with the host but the repository, read-only.
    assert "--no-graphics" in start and "--no-clipboard" in start
    assert f"--dir=entrabot:{SCRIPT.parents[1]}:ro" in start
    copy = next(call for call in calls if "rsync" in call)
    for kept_out in ("--exclude=.env", "--exclude=.venv", "--exclude=.entrabot-state.json"):
        assert kept_out in copy


def test_up_does_not_clone_a_mac_that_is_already_there(fake: dict) -> None:
    fake["vms"].write_text("entrabot-test-1\n")
    assert _run(fake, "up").returncode == 0
    assert not any(call.startswith("clone ") for call in _calls(fake))


def test_another_image_and_another_name(fake: dict) -> None:
    image = "ghcr.io/cirruslabs/macos-tahoe-base:latest"
    done = _run(fake, "up", "tahoe", env={"ENTRABOT_MACVM_IMAGE": image})
    assert done.returncode == 0, done.stderr
    assert f"clone {image} entrabot-test-tahoe" in _calls(fake)


def test_down_stops_and_deletes_only_its_own_mac(fake: dict) -> None:
    fake["vms"].write_text("entrabot-test-1\nmy-own-vm\n")
    done = _run(fake, "down")
    assert done.returncode == 0, done.stderr
    calls = _calls(fake)
    assert "stop entrabot-test-1" in calls and "delete entrabot-test-1" in calls
    assert not any("my-own-vm" in call for call in calls)


def test_down_all_leaves_other_peoples_macs_alone(fake: dict) -> None:
    fake["vms"].write_text("entrabot-test-1\nmy-own-vm\nentrabot-test-tahoe\n")
    done = _run(fake, "down", "--all")
    assert done.returncode == 0, done.stderr
    deleted = sorted(call.split()[1] for call in _calls(fake) if call.startswith("delete "))
    assert deleted == ["entrabot-test-1", "entrabot-test-tahoe"]


def test_a_name_that_is_not_plain_is_refused(fake: dict) -> None:
    for name in ("../x", "a b", "--all-of-them", ""):
        done = _run(fake, "down", name)
        assert done.returncode != 0, name
    assert not any(call.startswith(("stop", "delete")) for call in _calls(fake))


def test_run_passes_a_command_to_the_mac(fake: dict) -> None:
    fake["vms"].write_text("entrabot-test-1\n")
    done = _run(fake, "run", "1", "--", "sw_vers", "-productVersion")
    assert done.returncode == 0, done.stderr
    assert any(
        call.startswith("exec entrabot-test-1 ") and "sw_vers -productVersion" in call
        for call in _calls(fake)
    )


def test_without_tart_it_says_how_to_get_it(fake: dict) -> None:
    done = _run(fake, "up", env={"PATH": "/usr/bin:/bin"})
    assert done.returncode != 0
    assert "brew install" in done.stderr


def test_the_script_parses() -> None:
    assert os.access(SCRIPT, os.X_OK)
    assert subprocess.run(["/bin/bash", "-n", str(SCRIPT)], capture_output=True).returncode == 0
