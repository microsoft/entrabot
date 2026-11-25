"""Operator command for the fake PIP: show or clear this agent's ADFC exposure risk.

    .venv\\Scripts\\python.exe poc\\adfc-hooks\\adfc.py status
    .venv\\Scripts\\python.exe poc\\adfc-hooks\\adfc.py reset

Run from the Entrabot repo root (it reads the agent IDs from .env). For the operator, not the
agent: in the real design the agent cannot write to the PIP.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from adfc import core, hook  # noqa: E402


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("status", "reset"):
        print(__doc__)
        return 2
    ctx = hook.build_context()
    keys = core.agent_keys(ctx.env)
    pip = core.PipStore(ctx.state_dir)
    if argv[0] == "reset":
        pip.reset(keys)
        core.log_decision(ctx.state_dir, {"event": "reset", "by": "operator"})
        print("ADFC risk reset to LOW for this agent.")
    print(f"State folder: {ctx.state_dir}")
    print(f"Agent risk: {pip.risk(keys)}")
    for name, key in (("Agent Identity", keys.identity), ("Agent User", keys.user)):
        print(f"  {name}: {json.dumps(pip.entry(key))}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
