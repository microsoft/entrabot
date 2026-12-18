# Engineering history

These records explain past decisions and findings. They are **not
instructions, a backlog or evidence of current support**. Dates, proposed
commands, task lists, paths and PR numbers can predate the repository move.
See the [current documentation](../docs/index.md) and the
[contributor workflow](../designs/PROCESS.md). This directory is outside
MkDocs, not private.

**Design documents are not here.** Every design, in every state, is in
[`designs/`](../designs/README.md), including the ones that shipped. A new
decision is recorded in its design, not in this directory.

## What stays here

- [Numbered decisions](decisions/README.md) 001 to 006 preserve why a choice
  was made, including rejected alternatives and superseded decisions. The
  series is closed.
- The [learnings](research/hard-won-learnings.md) are append-only and are
  still required reading before a change. Some entries cite designs under
  older paths such as `docs/architecture/`; the files are in
  [`designs/`](../designs/README.md) under the same names.
- [Provisioner migration](investigations/cert-auth-migration.md) and its
  [debt record](investigations/SECURITY-DEBT-PROVISIONER-SECRET.md) distinguish a
  code fix from cleanup on existing machines. Use the [upgrade guide](../docs/troubleshooting/migrations-and-upgrades.md)
  for current steps. The [April disconnect investigation](investigations/mcp-disconnect-investigation.md)
  is resolved; [#111](https://github.com/microsoft/entrabot/issues/111) describes
  a different incident.
- [MXC platform research](research/mxc-windows-sandbox.md) is the input to the
  [MXC design](../designs/DESIGN-mxc-sandbox.md).
  [#84](https://github.com/microsoft/entrabot/issues/84) and
  [#92](https://github.com/microsoft/entrabot/issues/92) cite both under older paths.
- [Other research](research/) holds dated comparisons of memory systems,
  Copilot, GitHub CLI and Teams SDKs. [ADR-006](decisions/006-remove-bot-gateway-mode.md)
  retired the gateway, not the platform research.

## Retired drafts

These files were removed because a later design replaced them or because they
were only a task list. Each link is the last revision. The
[snapshot](https://github.com/microsoft/entrabot/tree/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history)
has the whole directory as it was.

| Retired file | What it was | What replaced it |
|---|---|---|
| [`plans/next-mcp-server-design.md`](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/plans/next-mcp-server-design.md) | The first MCP server sketch, written around on-behalf-of exchange and client secrets. | [ADR-002](decisions/002-agent-user-over-obo.md), [ADR-003](decisions/003-certificate-auth-over-client-secrets.md) and the [MCP runtime](../docs/architecture/mcp-runtime.md) |
| [`plans/next-tenant-identity-setup.md`](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/plans/next-tenant-identity-setup.md) | A portal checklist for tenant setup. | The setup wizard: [quickstart](../docs/getting-started/quickstart.md) |
| [`plans/next-windows-dev-environment.md`](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/plans/next-windows-dev-environment.md) | An Azure virtual machine recipe for a Windows test PC. A proposal, not acceptance evidence. | The [Windows port](../designs/PLAN-windows-port.md) |
| [`plans/claude-windows-port.md`](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/plans/claude-windows-port.md) | A Windows draft. It contributed the CNG signer written with `ctypes` and no new dependency, the choice to prefer the TPM without requiring it, and the reason Credential Manager was rejected (a 2,560-byte limit for each credential). Setup now finds out whether the TPM works by creating a key (Learning #72). | The [Windows port](../designs/PLAN-windows-port.md) and [ADR-003](decisions/003-certificate-auth-over-client-secrets.md) |
| [`plans/openai-windows-agent-identity-port.md`](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/plans/openai-windows-agent-identity-port.md) | A Windows draft. It recommended one Python orchestrator behind thin PowerShell wrappers, so each fix lands once. The Windows port set that aside; the shared setup wizard later took that route ([#149](https://github.com/microsoft/entrabot/pull/149), [#151](https://github.com/microsoft/entrabot/pull/151)). | The [Windows port](../designs/PLAN-windows-port.md) and `src/entrabot/winsetup/` |
| [`plans/openai-copilot-cli-notifications.md`](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/plans/openai-copilot-cli-notifications.md) | A competing Copilot CLI proposal: a durable inbox that the model reads at each turn. Not adopted. | [Copilot CLI delivery](../designs/claude-copilot-cli-channel-port.md) and [messaging and delivery](../docs/architecture/messaging-and-delivery.md) ([watcher retirement](https://github.com/microsoft/entrabot/commit/ed8b5aa867a52c526691a171439d5c28633f9150)) |
| [`plans/PLAN-persona-sati-bootstrap-phases-1-2.md`](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/plans/PLAN-persona-sati-bootstrap-phases-1-2.md) (task list only) | The step-by-step tasks across two repositories. | Its design sections are kept in [`designs/`](../designs/PLAN-persona-sati-bootstrap-phases-1-2.md). Use the [host protocol](../docs/clients/persona-sati-host-bootstrap.md), not the old rollout script. |
| [`plans/2026-07-10-public-documentation-redesign-implementation.md`](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/plans/2026-07-10-public-documentation-redesign-implementation.md) | The task list for the documentation redesign. | Its [design](../designs/2026-07-10-public-documentation-redesign.md), delivered in [#109](https://github.com/microsoft/entrabot/pull/109) |
| [`prompts/multi-tenant-lightweight-chat-planning-prompt.md`](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/prompts/multi-tenant-lightweight-chat-planning-prompt.md) | The prompt that produced the progressive identity plan. | The [plan](../designs/PLAN-multi-tenant-lightweight-chat.md) |
| [`investigations/windows-setup.md`](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/investigations/windows-setup.md) | The runbook for the first Windows port. | [Windows setup](../docs/getting-started/windows.md) |
| [`research/docs-site.md`](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/research/docs-site.md) | Notes on the site layout before the redesign. | [MkDocs configuration](../mkdocs.yml) |
| [`research/qa-log.md`](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/research/qa-log.md) | Four smoke-test commands. | The Commands section of [AGENTS.md](../AGENTS.md) |
