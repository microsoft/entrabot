# Entrabot behind the SPEAR gateway (spike)

Runs Entrabot in Claude Code with the SPEAR MCP gateway as the model's only route to
Microsoft 365. The ADFC hooks PoC (`poc/adfc-hooks`) checks each file's sensitivity label
before it is read and records the agent's exposure; the gateway's `action-policy` middleware
then refuses external email once a HIGH-risk file was read, before the send is forwarded.

Windows only for now.

## What you need

- Entrabot set up and working on this computer: `.venv`, an `.env` with the Agent User, and
  `ToolingManifest.json` (run `scripts\setup-windows.cmd` if not). The `.env` needs
  `ENTRABOT_TENANT_ID`, `ENTRABOT_AGENT_OBJECT_ID`, `ENTRABOT_AGENT_USER_ID` and
  `ENTRABOT_AGENT_UPN` for the ADFC hooks.
- `spear-mcp-gateway.exe`, version 0.12.1, **built with the `action-policy` middleware**
  (not yet in a released gateway). A gateway without it refuses to start with this config, so
  email is never left unchecked.
- Claude Code, and Git for Windows (the hooks run in Git Bash).

## Set up (once per computer)

From the repo root:

```bat
.venv\Scripts\python.exe spear\configure.py --gateway-exe PATH-TO\spear-mcp-gateway.exe
```

It writes four files into `spear\`. They hold this computer's paths, so they are gitignored:
`gateway.toml`, `claude-mcp.json`, `managed-settings.sample.json` and `local.cmd`.
`gateway.toml` includes the `action-policy` section, filled in from the agent's `.env`: the
agent's IDs, its internal domains, and the ADFC exposure store and decision log.

By default it uses this repo's `.env` and `ToolingManifest.json`. If they live elsewhere (for
example, you run from a git worktree and keep them in the main checkout), add
`--env-file PATH` and `--manifest PATH`. Run it again whenever a path changes. To change the
gateway profile itself, edit `gateway.template.toml`, not `gateway.toml`.

The gateway doesn't record sessions by default. To see them in its stats dashboard, add
`--record`: the gateway then keeps each session's tool calls and results in `spear\stats\`
(gitignored). Those results include document text and email, so don't share that folder.
Restart the SPEAR session after running configure, because the gateway reads its config only
at start.

The policies can't be changed while the gateway runs by default. To edit them in the stats
dashboard's policy editor and apply them live, add `--editable-policies`: `gateway.toml` then
declares `unprotected_development_profile = true` and `reload_policies = true` for both
delivery policies (`[middleware.cedar-policy]`, what results reach the model) and action
policies (`[middleware.action-policy]`, which email sends go out). Anyone who can reach the
dashboard can then change the email send policy, so use it only on your own computer.

## Run

| Mode | Start with | Shell and web tools |
|---|---|---|
| PoC (default) | `start-entrabot-spear.cmd` | Removed: the gateway is the model's only route to Microsoft 365. Use this for demos. |
| Development | `start-entrabot-spear-dev.cmd` | Available, for git and tests. The model can work around the gateway, so don't demo in this mode. |

Both modes use the same gateway, channel and ADFC hooks. The launcher prints which mode it
started in. Don't run either while the normal Entrabot (`start-entrabot.cmd`) is running.

## ADFC operator commands

```bat
.venv\Scripts\python.exe poc\adfc-hooks\adfc_cli.py status
.venv\Scripts\python.exe poc\adfc-hooks\adfc_cli.py reset
```

## Email send policy

The gateway decides every email send through Work IQ Mail (and Entrabot's `send_email`) with
the Cedar policies in `spear\action-policies\`, before forwarding it: a refused send never
reaches the upstream. `adfc.cedar` permits sends, and forbids them while the agent's exposure
is HIGH if any recipient is external or the recipients can't be checked (a saved draft or a
reply). Each decision is appended to the ADFC `decisions.jsonl` with
`"enforced_by": "gateway"`.

Email is external when its domain differs from the agent's own UPN domain. Set
`ADFC_INTERNAL_DOMAIN` in `.env` (comma-separated) to list other internal domains, then run
`configure.py` again. See `poc/adfc-hooks/README.md` for a demo.

## Tests

```bat
.venv\Scripts\python.exe -m pytest tests\test_spear_profile.py poc\adfc-hooks\tests -v
```
