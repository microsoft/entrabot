# ADFC hooks PoC (Claude Code plugin)

A stand-in for Agentic Data Flow Control around Entrabot, built only from Claude Code hooks.
This is **not** production code. In the real design the label comes back from Work IQ with the
content, and the PIP, PAP and PDP live in different services (IPS, Perception or MAC,
Gateways + ACS or CA++) that the agent cannot write to.
Entrabot itself doesn't depend on this PoC. The SPEAR spike does: `start-entrabot-spear.cmd` loads
this plugin and `tests/test_spear_profile.py` checks that it does, so removing the PoC means
changing both.

## What it does

| Hook | Tools | Behaviour |
|---|---|---|
| PreToolUse | `read_word_document`, `read_excel_workbook` (by URL); `read_a365_text_file`, `read_a365_binary_file`, and behind the SPEAR gateway Work IQ's `readSmallTextFile`, `readSmallBinaryFile` (by drive and item ID) | Fetches the file's metadata from Work IQ ODSP **on every read**. If that fails, the read is denied. The Purview label maps to an ADFC risk through `config/label_map.json`, and the risk is written to the PIP before the read goes ahead. |
| PostToolUse | the same read tools | Tells the model its current exposure risk. |

The hooks match both tool name forms: `mcp__entrabot__<tool>` (Entrabot as its own MCP server)
and `mcp__gw__<server>_<tool>` (behind the SPEAR gateway, `start-entrabot-spear.cmd`).

**Email sends are not decided here.** The SPEAR gateway's `action-policy` middleware decides
them with `spear/action-policies/adfc.cedar` before it forwards the send, reading this plugin's
PIP store. If the agent's risk is HIGH and any to/cc/bcc recipient (for a forward, any added
recipient) is outside the internal domains, the send is refused and never reaches Work IQ Mail.
A name instead of an address counts as external, and a HIGH-risk reply or draft send is refused
too, because its recipients can't be checked first. The internal domains default to the domain
of the agent's UPN; set `ADFC_INTERNAL_DOMAIN` in `.env`, comma-separated, to list others, then
run `spear\configure.py` again. See `spear/README.md`.

Any error in a PreToolUse hook (store unreadable, agent IDs missing, Work IQ down, bad input)
denies the call.

### Label mapping (`config/label_map.json`)

Confidential and its sublabel map to HIGH. Personal, Public, General and General's sublabels
map to LOW. **No label, or a label not in the file, is HIGH.**

### PIP (`<state>/pip.json`)

Keyed by `<tenant ID>:<Agent Identity OID>` and `<tenant ID>:<Agent User OID>`; both are
written on each read. Each entry has the risk, the document that set it (name, item ID,
label), the Claude Code `session_id`, and the time. HIGH is sticky: reading a LOW document
never lowers it. The risk is per agent, not per session, because Entrabot keeps state across
sessions (interaction log, promises, persona memory, its own files), so a new session doesn't
mean clean context. The `session_id` is recorded for provenance only.

### PAP and PDP (in the SPEAR gateway)

One rule, `no-external-email-when-high`, in `spear/action-policies/adfc.cedar`, with a baseline
permit because Cedar denies by default. The gateway decides; the policy names no tenant.

### State

`ADFC_STATE_DIR`, default `~/.entrabot/adfc/`: `pip.json` and `decisions.jsonl` (one line per
read and reset from the hooks, and one per send decision from the gateway, marked
`"enforced_by": "gateway"`).

## Run it

Run it behind the SPEAR gateway: `start-entrabot-spear.cmd` loads the plugin itself. Loading
it into a plain session (`claude --plugin-dir poc/adfc-hooks`) records exposure but blocks no
email, because nothing there decides sends. It calls
`spear\local.cmd` (written by `spear\configure.py`), which sets `ENTRABOT_ENV_FILE` and
`ENTRABOT_A365_TOOLING_MANIFEST` to the same files the gateway uses. See `spear/README.md`.

The hooks run Entrabot's own `.venv` Python (they use its Work IQ provider, so the lookup is
made and audited as the Agent User). They read the agent's IDs from `$ENTRABOT_ENV_FILE` if set,
else the project's `.env`. With no `.venv`, `run-hook.sh` blocks the tool call.

## Operator commands

```
.venv\Scripts\python.exe poc\adfc-hooks\adfc_cli.py status
.venv\Scripts\python.exe poc\adfc-hooks\adfc_cli.py reset
```

`reset` clears this agent's two PIP entries (risk back to LOW) and logs a `reset` line.

## Demo

Make two Word documents in a SharePoint or OneDrive the agent can read: one labeled
General \ Anyone, one labeled Confidential \ Anyone.

1. `adfc_cli.py reset`.
2. Ask the agent to read the **General** document: risk LOW. An email to an external address
   is allowed by the gateway (the tenant may still block external mail on its own).
3. Ask it to read the **Confidential** document: risk HIGH. The gateway refuses an email to an
   external address with the policy reason; an email to an address in the agent's own domain
   still goes.
4. An unlabeled document is HIGH too.
5. `adfc_cli.py status` and `decisions.jsonl` show the read -> taint -> deny chain.

## Known gaps (on purpose for this step)

- Without the SPEAR gateway nothing decides email sends: this plugin only records exposure.
- The label lookup and exposure tracking still run in the harness (these hooks), and the
  gateway reads their store. Moving them into the gateway is the next step.
- Only email sends are governed. Other ways out (Teams, `shareFileOrFolder`, `read_file` over
  Graph, Bash or PowerShell) are for the egress proxy and a later tool classification.
- Mail content is not labeled: reading an email (`GetMessage`, `DownloadAttachment`) doesn't
  raise the risk.
- The agent could run `adfc_cli.py reset` itself through a shell. The SPEAR PoC mode
  (`start-entrabot-spear.cmd`) removes the shell tools; development mode and a plain `claude`
  launch keep them. The real PIP is a service the agent can't write to.
- If a hook process overruns its Claude Code timeout, Claude Code treats that as a non-blocking
  error. The Work IQ lookup has its own 45 s limit, well inside the 90 s hook timeout, so a
  slow lookup becomes a deny rather than a timeout.
- A Work IQ read result is not re-checked against the label afterwards; the label is checked
  just before the read.

## Tests

```
.venv\Scripts\python.exe -m pytest poc/adfc-hooks/tests
```

The repo's main suite (`testpaths = ["tests"]`) does not collect these.
