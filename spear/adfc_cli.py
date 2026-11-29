r"""Show or clear this agent's ADFC exposure risk, which the SPEAR gateway records.

    .venv\Scripts\python.exe spear\adfc_cli.py status [--config PATH]
    .venv\Scripts\python.exe spear\adfc_cli.py reset  [--config PATH]

The gateway's action-policy middleware looks up each covered file's sensitivity label before
forwarding the read and records the agent's exposure in its store; HIGH stays until an
operator resets it here. This is for the operator, not the agent: the PoC launcher removes the
shell tools, and in the real design the agent cannot write to the store at all.

The agent's IDs and the store come from the [middleware.action-policy] section of the gateway
config (default: spear\gateway.toml, which configure.py or spear-dev writes). Standard
library only.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import tempfile
import time
import tomllib
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).resolve().parent / "gateway.toml"
# The gateway holds an exclusive OS lock on <store>.lock while it updates the store; a reset
# takes the same lock so neither overwrites the other.
LOCK_SUFFIX = ".lock"
LOCK_TIMEOUT = 5.0


class AdfcError(Exception):
    """The config, the store or the decision log can't be read or written."""


def _section(config: Path) -> dict:
    try:
        text = config.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise AdfcError(f"{config} does not exist; run spear\\configure.py first") from exc
    except OSError as exc:
        raise AdfcError(f"cannot read {config}: {exc}") from exc
    try:
        section = tomllib.loads(text).get("middleware", {}).get("action-policy")
    except tomllib.TOMLDecodeError as exc:
        raise AdfcError(f"{config}: {exc}") from exc
    if not isinstance(section, dict):
        raise AdfcError(f"{config} has no [middleware.action-policy] section")
    return section


def _setting(section: dict, config: Path, *names: str) -> str:
    value: object = section
    for name in names:
        value = value.get(name) if isinstance(value, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise AdfcError(f"{config}: [middleware.action-policy] has no {'.'.join(names)}")
    return value.strip()


def _paths(config: Path) -> tuple[tuple[str, str], Path, Path]:
    """This agent's two store keys, the store, and the decision log, as the gateway uses them."""
    section = _section(config)
    tenant = _setting(section, config, "agent", "tenant_id")
    keys = (
        f"{tenant}:{_setting(section, config, 'agent', 'identity_oid')}",
        f"{tenant}:{_setting(section, config, 'agent', 'user_oid')}",
    )
    # Relative paths resolve against the config's folder, as the gateway resolves them.
    store = config.parent / _setting(section, config, "exposure_store")
    log = config.parent / _setting(section, config, "decision_log")
    return keys, store, log


def _load(store: Path) -> dict:
    if not store.exists():
        return {}
    try:
        data = json.loads(store.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AdfcError(f"cannot read {store}: {exc}") from exc
    if not isinstance(data, dict):
        raise AdfcError(f"{store} is not an object")
    return data


@contextlib.contextmanager
def store_lock(store: Path) -> Iterator[None]:
    """Hold the gateway's exclusive lock on `<store>.lock`, waiting up to LOCK_TIMEOUT."""
    path = store.with_name(store.name + LOCK_SUFFIX)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as handle:
        deadline = time.monotonic() + LOCK_TIMEOUT
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise AdfcError(
                        f"{path} is locked (the gateway is updating the store)"
                    ) from exc
                time.sleep(0.05)
        try:
            yield
        finally:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _save(store: Path, data: dict) -> None:
    store.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=store.parent, prefix=".pip-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, store)
    except OSError as exc:
        Path(tmp).unlink(missing_ok=True)
        raise AdfcError(f"cannot write {store}: {exc}") from exc


def _log(log: Path, record: dict) -> None:
    line = {"at": datetime.now(UTC).isoformat(timespec="seconds"), **record}
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    except OSError as exc:
        raise AdfcError(f"cannot write {log}: {exc}") from exc


def _risk(data: dict, keys: tuple[str, str]) -> str:
    risks = [(data.get(key) or {}).get("risk", "LOW") for key in keys]
    return "HIGH" if "HIGH" in risks else "LOW"


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("status", "reset"):
        print(__doc__)
        return 2
    parser = argparse.ArgumentParser(prog="adfc_cli.py")
    parser.add_argument("command", choices=("status", "reset"))
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args(argv)
    try:
        keys, store, log = _paths(args.config)
        if args.command == "reset":
            with store_lock(store):
                data = _load(store)
                for key in keys:
                    data.pop(key, None)
                _save(store, data)
            _log(log, {"event": "reset", "by": "operator"})
            print("ADFC risk reset to LOW for this agent.")
        else:
            data = _load(store)
    except AdfcError as exc:
        print(f"adfc: {exc}", file=sys.stderr)
        return 1
    print(f"Store: {store}")
    print(f"Agent risk: {_risk(data, keys)}")
    for name, key in zip(("Agent Identity", "Agent User"), keys, strict=True):
        print(f"  {name}: {json.dumps(data.get(key))}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
