# Architecture Decision Records

These numbered decisions predate the [contributor workflow](../../designs/PROCESS.md).
The series is closed: a new decision is recorded in its design, in
[`designs/`](../../designs/README.md). Keep these records, including the
superseded ones. When a design replaces one, link both directions.

| # | Decision | Status | Summary |
|---|----------|--------|---------|
| [001](001-obo-flows-for-device-agents.md) | On-behalf-of exchange | Superseded by 002 | Link agent actions to a consenting human. |
| [002](002-agent-user-over-obo.md) | Agent User over OBO | Accepted | Support autonomous sign-in under the agent's own identity. |
| [003](003-certificate-auth-over-client-secrets.md) | Certificate authentication | Accepted | Avoid plaintext Blueprint secrets on disk. |
| [005](005-cloud-hosted-memory.md) | Optional Azure Blob storage | Accepted | Share operational state across machines. See [current storage behavior](../../docs/architecture/storage-and-memory.md), not the original phase estimates. |
| [006](006-remove-bot-gateway-mode.md) | Remove Teams Bot Gateway | Accepted | Remove a path that bypassed Agent Identity, refusing obsolete `bot` configurations rather than silently changing identity. |

> **Note on numbering.** ADR 004 was reserved during planning but never landed as a separate decision — its scope was folded into ADR 005 Phase 5. The number is kept out of circulation to avoid confusion.

007 appears in [an unmerged proposal](https://github.com/microsoft/entrabot/pull/86),
not as an accepted record on `main`. If that work continues, its decision
belongs in the [MXC design](../../designs/DESIGN-mxc-sandbox.md).
