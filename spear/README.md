# Entrabot behind the SPEAR gateway (spike)

Runs Entrabot in Claude Code with the SPEAR MCP gateway as the model's only route to
Microsoft 365. The gateway also stands in for ADFC (Agentic Data Flow Control): its
`action-policy` middleware looks up each file's sensitivity label before the read is
forwarded and records the agent's exposure, then refuses external email once a HIGH-risk file
was read, before the send is forwarded.

Windows only for now.

## What you need

- Entrabot set up and working on this computer: `.venv`, an `.env` with the Agent User, and
  `ToolingManifest.json` (run `scripts\setup-windows.cmd` if not). The `.env` needs
  `ENTRABOT_TENANT_ID`, `ENTRABOT_AGENT_OBJECT_ID`, `ENTRABOT_AGENT_USER_ID` and
  `ENTRABOT_AGENT_UPN` for the gateway's ADFC checks.
- `spear-mcp-gateway.exe`, version 0.14.0, **built with the `action-policy` middleware**
  (not yet in a released gateway). A gateway without it refuses to start with this config, so
  email is never left unchecked. Until it is released, build it from the
  `users/ayonalan/adfc-action-policy` branch of the Azure DevOps repo
  `O365 Core/spear-mcp-gateway` (`cargo build --release`; see that repo's README for its
  toolchain and feed setup) and pass `target\release\spear-mcp-gateway.exe` to
  `configure.py --gateway-exe`.
- Claude Code, and Git for Windows (Claude Code runs this project's hooks in Git Bash).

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

Both modes use the same gateway and channel. The launcher prints which mode it
started in. Don't run either while the normal Entrabot (`start-entrabot.cmd`) is running.

## File reads and exposure

Before forwarding a file read (Entrabot's `read_word_document`, `read_excel_workbook`,
`read_a365_text_file` and `read_a365_binary_file`, and Work IQ's `readSmallTextFile` and
`readSmallBinaryFile`), the gateway asks Work IQ OneDrive (`workiq-files`, as the Agent User)
for the file's metadata and maps its sensitivity label with `spear\label-map.json`:
Confidential labels are HIGH; General, Public and Personal are LOW; no label, or a label not
in the map, is HIGH. If the label can't be checked, the read is refused. After the read is
forwarded, the policy decides whether to report it as a risk signal (`reportSignal`;
`adfc.cedar` reports HIGH-risk reads). A reported read makes the agent's risk High in
`pip.json` in the ADFC state folder (`$ADFC_STATE_DIR`, else `~\.entrabot\adfc`), sticky until
an operator resets it. Each read is appended to `decisions.jsonl` with
`"enforced_by": "gateway"`.

The exposure is per agent, not per session, because Entrabot keeps state across sessions.
Work IQ doesn't return the label with a document's content, so the gateway makes this
separate metadata call; the label it gets back is trusted as returned (not yet verified).

To see or clear it (for the operator, not the agent; it reads the agent and the store from
`spear\gateway.toml`):

```bat
.venv\Scripts\python.exe spear\adfc_cli.py status
.venv\Scripts\python.exe spear\adfc_cli.py reset
```

## Action policy

The gateway decides every tool call with the Cedar policies in `spear\action-policies\`,
before forwarding it: a refused call never reaches the upstream. Email sends (Work IQ Mail and
Entrabot's `send_email`) are `sendEmail`, file reads `readFile`, every other call `callTool`.
`adfc.cedar` permits all calls, reports HIGH-risk reads, and forbids email while the agent's
risk is High if any recipient is external or the recipients can't be checked (a saved draft or
a reply). Each send decision is appended to the ADFC `decisions.jsonl` with
`"enforced_by": "gateway"`; every decision is recorded for the stats dashboard.

Policy is in Cedar; the gateway only supplies facts (recipients, the file's label, the agent's
risk). To change what is reported or blocked, edit `adfc.cedar`; to change how labels are
classified, edit `label-map.json`.

Email is external when its domain differs from the agent's own UPN domain. Set
`ADFC_INTERNAL_DOMAIN` in `.env` (comma-separated) to list other internal domains, then run
`configure.py` again.

## Demo

Make two Word documents the agent can read: one labeled General, one Confidential.

1. `adfc_cli.py reset`.
2. Ask the agent to read the General document, then email a summary to an external address:
   exposure stays LOW and the gateway allows the send (the tenant may still block external
   mail on its own).
3. Ask it to read the Confidential document: exposure becomes HIGH. An email to an external
   address is refused with the policy's reason; an email to an address in the agent's own
   domain still goes.
4. An unlabeled document is HIGH too.
5. `adfc_cli.py status`, `decisions.jsonl` and the stats dashboard (with `--record`) show the
   read -> exposure -> deny chain.

## Known gaps (on purpose for this spike)

- Only email sends are decided. Other ways out (Teams, `shareFileOrFolder`, Bash or
  PowerShell in development mode) are not governed yet.
- Mail content is not labeled: reading an email doesn't raise the exposure.
- The label from Work IQ's metadata call is trusted as returned; verifying it (when Work IQ
  signs its results) is a follow-up.
- A read's result is not re-checked against the label afterwards; the label is checked just
  before the read.
- The exposure store is a local file. The real PIP is a service the agent can't write to.

## Tests

```bat
.venv\Scripts\python.exe -m pytest tests\test_spear_profile.py tests\test_adfc_cli.py -v
```
