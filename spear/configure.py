r"""Write this computer's SPEAR gateway files from what is checked in.

    .venv\Scripts\python.exe spear\configure.py --gateway-exe <path to spear-mcp-gateway.exe>

Options (all optional except the gateway, which can also come from PATH or $SPEAR_MCP_GATEWAY):
    --env-file PATH          the agent's .env             (default: this repo's .env)
    --manifest PATH          ToolingManifest.json         (default: this repo's)
    --gateway-exe PATH       spear-mcp-gateway.exe, built with the action-policy middleware
    --gateway-version VER    passed as --expect-version   (default: 0.14.0)
    --record                 record sessions in spear\stats\ for the gateway's dashboard
                             (default: off; recordings hold Microsoft 365 content)
    --editable-policies      let the dashboard's policy editor apply delivery and action (email
                             send) policies to the running gateway (default: off; anyone who
                             can reach the dashboard can then change them)

It writes these files in spear\, all gitignored because they name this computer's paths:
    gateway.toml                  the gateway config, from gateway.template.toml, with the
                                  action-policy section that decides email sends
    claude-mcp.json               Claude Code's only MCP servers: the gateway and the channel
    managed-settings.sample.json  managed settings that enforce what the launcher sets up
    local.cmd                     environment for start-entrabot-spear.cmd and adfc_cli.py

The .env must name the agent (ENTRABOT_TENANT_ID, ENTRABOT_AGENT_OBJECT_ID,
ENTRABOT_AGENT_USER_ID) and its UPN, or ADFC_INTERNAL_DOMAIN. Run it again whenever a path
changes. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import string
import sys
from dataclasses import dataclass
from pathlib import Path

SPEAR = Path(__file__).resolve().parent
TEMPLATE = SPEAR / "gateway.template.toml"
DEFAULT_GATEWAY_VERSION = "0.14.0"
# Tools the launcher removes (--disallowedTools) and managed settings deny.
DENIED = ["Bash", "PowerShell", "Monitor", "WebFetch", "WebSearch"]

# Email sends the gateway's action-policy decides, and where each takes its recipients from:
# "addressed" checks to, cc and bcc (a reply_to_message_id makes them unknown), "forward"
# checks a forward's added recipients, "unknown" is a saved draft or a reply.
SEND_TOOLS = {
    "entrabot": {"send_email": "addressed"},
    "workiq-mail": {
        "SendEmailWithAttachments": "addressed",
        "ForwardMessage": "forward",
        "ForwardMessageWithFullThread": "forward",
        "SendDraftMessage": "unknown",
        "ReplyToMessage": "unknown",
        "ReplyAllToMessage": "unknown",
        "ReplyWithFullThread": "unknown",
        "ReplyAllWithFullThread": "unknown",
    },
}
# File reads whose sensitivity label the gateway looks up (on METADATA_SERVER) before
# forwarding, to record the agent's exposure: "url" reads take a url argument, "ids" reads a
# document library id and file id. LABEL_MAP maps label GUIDs to LOW or HIGH.
READ_TOOLS = {
    "entrabot": {
        "read_word_document": "url",
        "read_excel_workbook": "url",
        "read_a365_text_file": "ids",
        "read_a365_binary_file": "ids",
    },
    "workiq-files": {"readSmallTextFile": "ids", "readSmallBinaryFile": "ids"},
}
METADATA_SERVER = "workiq-files"
# Relative to spear\, where gateway.toml is written.
LABEL_MAP = "label-map.json"
AGENT_KEYS = {
    "tenant_id": "ENTRABOT_TENANT_ID",
    "identity_oid": "ENTRABOT_AGENT_OBJECT_ID",
    "user_oid": "ENTRABOT_AGENT_USER_ID",
}
UPN_KEYS = ("ENTRABOT_AGENT_UPN", "ENTRABOT_AGENT_USER_UPN")


class ConfigureError(Exception):
    """A setting is missing or can't be written safely."""


@dataclass(frozen=True)
class Settings:
    repo: Path
    env_file: Path
    manifest: Path
    gateway_exe: Path
    gateway_version: str
    record: bool = False
    # Declares an unprotected development profile whose policies reload while it runs.
    editable_policies: bool = False
    # The gateway's ADFC state folder (exposure store, decision log): $ADFC_STATE_DIR, else
    # ~\.entrabot\adfc.
    adfc_state_dir: Path | None = None

    @property
    def scripts(self) -> Path:
        return self.repo / ".venv" / "Scripts"

    @property
    def gateway_config(self) -> Path:
        return self.repo / "spear" / "gateway.toml"

    @property
    def state_dir(self) -> Path:
        return self.adfc_state_dir or Path.home() / ".entrabot" / "adfc"


def resolve(
    *,
    repo: Path = SPEAR.parent,
    env_file: str | None = None,
    manifest: str | None = None,
    gateway_exe: str | None = None,
    gateway_version: str = DEFAULT_GATEWAY_VERSION,
    record: bool = False,
    editable_policies: bool = False,
) -> Settings:
    exe = gateway_exe or os.environ.get("SPEAR_MCP_GATEWAY") or shutil.which("spear-mcp-gateway")
    if not exe:
        raise ConfigureError(
            "spear-mcp-gateway was not found: pass --gateway-exe, set SPEAR_MCP_GATEWAY, "
            "or put it on PATH"
        )
    settings = Settings(
        repo=Path(repo).resolve(),
        env_file=Path(env_file).resolve() if env_file else Path(repo).resolve() / ".env",
        manifest=(
            Path(manifest).resolve() if manifest else Path(repo).resolve() / "ToolingManifest.json"
        ),
        gateway_exe=Path(exe).resolve(),
        gateway_version=gateway_version,
        record=record,
        editable_policies=editable_policies,
        adfc_state_dir=Path(
            os.environ.get("ADFC_STATE_DIR") or Path.home() / ".entrabot" / "adfc"
        ).resolve(),
    )
    for option, path in (
        ("--env-file", settings.env_file),
        ("--manifest", settings.manifest),
        ("--gateway-exe", settings.gateway_exe),
    ):
        if not path.is_file():
            raise ConfigureError(f"{option}: {path} does not exist")
    return settings


def _check(settings: Settings) -> None:
    paths = [
        settings.repo,
        settings.env_file,
        settings.manifest,
        settings.gateway_exe,
        settings.state_dir,
    ]
    for path in paths:
        if any(c in str(path) for c in "'\"\r\n%"):
            raise ConfigureError(f"paths can't contain quotes, % or line breaks: {path}")


def read_env(env_file: Path) -> dict[str, str]:
    """KEY=VALUE lines of the agent's .env, under this process's environment (which wins)."""
    values: dict[str, str] = {}
    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.removeprefix("export ").split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    values.update(os.environ)
    return values


def internal_domains(env: dict[str, str]) -> list[str]:
    """$ADFC_INTERNAL_DOMAIN (comma-separated), else the domain of the agent's UPN."""
    listed = env.get("ADFC_INTERNAL_DOMAIN", "").strip()
    if not listed:
        upns = [env.get(key, "").strip() for key in UPN_KEYS]
        listed = next((u.rsplit("@", 1)[1] for u in upns if u.count("@") == 1), "")
    domains = [d.strip().lower() for d in listed.split(",") if d.strip()]
    if not domains:
        raise ConfigureError(
            "the gateway's send check needs ENTRABOT_AGENT_UPN or ADFC_INTERNAL_DOMAIN in the .env"
        )
    for domain in domains:
        if not re.fullmatch(r"[a-z0-9.-]+", domain):
            raise ConfigureError(f"not a domain: {domain!r}")
    return domains


def action_policy_section(settings: Settings) -> str:
    """[middleware.action-policy] for gateway.toml, from the agent's .env."""
    env = read_env(settings.env_file)
    agent = {}
    for name, key in AGENT_KEYS.items():
        value = env.get(key, "").strip()
        if not re.fullmatch(r"[0-9A-Za-z-]+", value):
            raise ConfigureError(f"the gateway's send check needs {key} in the .env")
        agent[name] = value
    state = settings.state_dir
    domains = ", ".join(f'"{d}"' for d in internal_domains(env))
    lines = [
        "",
        "# The gateway looks up the sensitivity label of each covered file read before forwarding",
        "# it and records the agent's exposure, then decides covered email sends with the Cedar",
        "# policies in action-policies\\ before forwarding them. Written by configure.py from the",
        "# agent's .env.",
        "[middleware.action-policy]",
        'paths = ["action-policies"]',
        f'label_map = "{LABEL_MAP}"',
        f'metadata_server = "{METADATA_SERVER}"',
        f"exposure_store = '{state / 'pip.json'}'",
        f"decision_log = '{state / 'decisions.jsonl'}'",
        f"internal_domains = [{domains}]",
        f"reload_policies = {_toml_bool(settings.editable_policies)}",
        "",
        "[middleware.action-policy.agent]",
        *(f'{name} = "{value}"' for name, value in agent.items()),
    ]
    for server, tools in SEND_TOOLS.items():
        lines += ["", f"[middleware.action-policy.send_email.{server}]"]
        lines += [f'{tool} = "{source}"' for tool, source in tools.items()]
    for server, tools in READ_TOOLS.items():
        lines += ["", f"[middleware.action-policy.read_file.{server}]"]
        lines += [f'{tool} = "{target}"' for tool, target in tools.items()]
    return "\n".join(lines) + "\n"


def _toml_bool(value: bool) -> str:
    return "true" if value else "false"


def render_gateway_toml(settings: Settings) -> str:
    return string.Template(TEMPLATE.read_text(encoding="utf-8")).substitute(
        REPO=settings.repo,
        ENTRABOT_MCP=settings.scripts / "entrabot-mcp.exe",
        WORKIQ_RELAY=settings.scripts / "entrabot-workiq-relay.exe",
        ENV_FILE=settings.env_file,
        MANIFEST=settings.manifest,
        RECORD=_toml_bool(settings.record),
        EDITABLE=_toml_bool(settings.editable_policies),
        ACTION_POLICY_SECTION=action_policy_section(settings),
    )


def _gateway_command(settings: Settings) -> list[str]:
    return [
        str(settings.gateway_exe),
        "serve",
        "--config",
        str(settings.gateway_config),
        "--expect-version",
        settings.gateway_version,
    ]


def claude_mcp(settings: Settings) -> dict:
    gateway = _gateway_command(settings)
    return {
        "mcpServers": {
            "gw": {"type": "stdio", "command": gateway[0], "args": gateway[1:]},
            "entrabot-channel": {
                "type": "stdio",
                "command": str(settings.scripts / "entrabot-mcp.exe"),
                "args": [],
                "env": {
                    "ENTRABOT_ROLE": "channel",
                    "ENTRABOT_ENV_FILE": str(settings.env_file),
                    "ENTRABOT_A365_TOOLING_MANIFEST": str(settings.manifest),
                },
            },
        }
    }


def managed_settings(settings: Settings) -> dict:
    return {
        "permissions": {"deny": DENIED},
        "allowManagedMcpServersOnly": True,
        "allowedMcpServers": [
            {"serverCommand": _gateway_command(settings)},
            {"serverCommand": [str(settings.scripts / "entrabot-mcp.exe")]},
        ],
    }


def local_cmd(settings: Settings) -> str:
    return (
        "@rem Written by spear\\configure.py for this computer; not checked in.\r\n"
        f'set "ENTRABOT_ENV_FILE={settings.env_file}"\r\n'
        f'set "ENTRABOT_A365_TOOLING_MANIFEST={settings.manifest}"\r\n'
    )


def write_all(settings: Settings) -> list[Path]:
    _check(settings)
    out = settings.repo / "spear"
    files = {
        "gateway.toml": render_gateway_toml(settings),
        "claude-mcp.json": json.dumps(claude_mcp(settings), indent=2) + "\n",
        "managed-settings.sample.json": json.dumps(managed_settings(settings), indent=2) + "\n",
        "local.cmd": local_cmd(settings),
    }
    written = []
    for name, text in files.items():
        path = out / name
        path.write_text(text, encoding="utf-8", newline="")
        written.append(path)
    return written


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Write this computer's SPEAR gateway files.")
    parser.add_argument("--env-file")
    parser.add_argument("--manifest")
    parser.add_argument("--gateway-exe")
    parser.add_argument("--gateway-version", default=DEFAULT_GATEWAY_VERSION)
    parser.add_argument(
        "--record",
        action="store_true",
        help="record sessions in spear\\stats\\ for the dashboard (holds Microsoft 365 content)",
    )
    parser.add_argument(
        "--editable-policies",
        action="store_true",
        help="let the dashboard editor apply delivery and email-send policies while running",
    )
    args = parser.parse_args(argv)
    try:
        settings = resolve(
            env_file=args.env_file,
            manifest=args.manifest,
            gateway_exe=args.gateway_exe,
            gateway_version=args.gateway_version,
            record=args.record,
            editable_policies=args.editable_policies,
        )
        written = write_all(settings)
    except ConfigureError as exc:
        print(f"configure: {exc}", file=sys.stderr)
        return 1
    for path in written:
        print(f"wrote {path}")
    print("Start Entrabot behind the gateway with start-entrabot-spear.cmd")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
