"""Pure ADFC logic, standard library only: label mapping, PIP store, decision log."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
RISKS = ("LOW", "HIGH")


class AdfcError(Exception):
    """Any ADFC failure. Callers on a security path treat it as deny."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _load_json(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AdfcError(f"cannot read {Path(path).name}: {exc}") from exc


# ---- Purview label -> ADFC risk -------------------------------------------------------------


def load_label_map(path: Path) -> dict[str, str]:
    """Return {label GUID (lower case): risk}. Any malformed entry is an error."""
    data = _load_json(path)
    labels = data.get("labels") if isinstance(data, dict) else None
    if not isinstance(labels, dict):
        raise AdfcError("label map has no 'labels' object")
    mapping = {}
    for guid, entry in labels.items():
        risk = entry.get("risk") if isinstance(entry, dict) else None
        if risk not in RISKS:
            raise AdfcError(f"label {guid}: risk must be one of {RISKS}")
        mapping[guid.lower()] = risk
    return mapping


def risk_for_label(label: dict | None, mapping: dict[str, str]) -> str:
    """No label, or a label the mapping doesn't know, is HIGH."""
    label_id = (label or {}).get("id")
    if not isinstance(label_id, str) or not label_id:
        return "HIGH"
    return mapping.get(label_id.lower(), "HIGH")


# ---- Agent identity -------------------------------------------------------------------------


@dataclass(frozen=True)
class AgentKeys:
    tenant_id: str
    identity_oid: str
    user_oid: str

    @property
    def identity(self) -> str:
        return f"{self.tenant_id}:{self.identity_oid}"

    @property
    def user(self) -> str:
        return f"{self.tenant_id}:{self.user_oid}"

    def all(self) -> tuple[str, str]:
        return (self.identity, self.user)


def agent_keys(env: dict[str, str]) -> AgentKeys:
    names = ("ENTRABOT_TENANT_ID", "ENTRABOT_AGENT_OBJECT_ID", "ENTRABOT_AGENT_USER_ID")
    values = [env.get(n, "").strip() for n in names]
    missing = [n for n, v in zip(names, values, strict=True) if not v]
    if missing:
        raise AdfcError(f"agent identity not configured: {', '.join(missing)}")
    return AgentKeys(*values)


# ---- PIP: per-agent risk --------------------------------------------------------------------


class PipStore:
    """{"<TID>:<OID>": {"risk", "source", "session_id", "at"}} in <state_dir>/pip.json.

    HIGH is sticky: a LOW read never lowers it. Only reset() clears it.
    """

    def __init__(self, state_dir: Path):
        self.path = Path(state_dir) / "pip.json"

    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        data = _load_json(self.path)
        if not isinstance(data, dict):
            raise AdfcError("pip.json is not an object")
        return data

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".pip-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp, self.path)
        except OSError as exc:
            Path(tmp).unlink(missing_ok=True)
            raise AdfcError(f"cannot write pip.json: {exc}") from exc

    def entry(self, key: str) -> dict | None:
        return self._load().get(key)

    def risk(self, keys: AgentKeys) -> str:
        data = self._load()
        risks = [(data.get(k) or {}).get("risk", "LOW") for k in keys.all()]
        return "HIGH" if "HIGH" in risks else "LOW"

    def record(self, keys: AgentKeys, risk: str, *, source: dict, session_id: str) -> str:
        """Record a read's risk for both keys; returns the agent's risk afterwards."""
        if risk not in RISKS:
            raise AdfcError(f"bad risk {risk!r}")
        data = self._load()
        for key in keys.all():
            current = data.get(key) or {}
            if current.get("risk") == "HIGH":
                continue
            data[key] = {"risk": risk, "source": source, "session_id": session_id, "at": _now()}
        self._save(data)
        return "HIGH" if any(data[k]["risk"] == "HIGH" for k in keys.all()) else "LOW"

    def reset(self, keys: AgentKeys) -> None:
        data = self._load()
        for key in keys.all():
            data.pop(key, None)
        self._save(data)


# PAP and PDP for email sends: the SPEAR gateway's action-policy middleware, with
# spear/action-policies/adfc.cedar. It reads the PIP store above.


# ---- Decision log ---------------------------------------------------------------------------


def log_decision(state_dir: Path, record: dict) -> None:
    path = Path(state_dir) / "decisions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": _now(), **record}) + "\n")
    except OSError as exc:
        raise AdfcError(f"cannot write decision log: {exc}") from exc
