# Engineering history

These records explain past decisions. They are **not instructions, a backlog
or evidence of current support**. Dates, proposed commands, task lists, paths
and PR numbers can predate the repository move. See the [current documentation](../docs/index.md),
[active designs](../designs/README.md) and [contributor workflow](../designs/PROCESS.md).
This directory is outside MkDocs, not private.

## What stays here

- [Numbered decisions](decisions/README.md) preserve why a choice was made,
  including rejected alternatives and superseded decisions. The
  [learnings](research/hard-won-learnings.md) are append-only.
- [Fleet delivery](architecture/DESIGN-multi-instance-cursor-consistency.md)
  explains why cursor failures must not replay old instructions. Shared poll
  state landed in [#97](https://github.com/microsoft/entrabot/pull/97) and
  [#142](https://github.com/microsoft/entrabot/pull/142). The
  [mind/body design](architecture/DESIGN-persona-sati-integration.md) preserves
  the separation of responsibilities, not today's connection details.
- [Provisioner migration](investigations/cert-auth-migration.md) and its
  [debt record](investigations/SECURITY-DEBT-PROVISIONER-SECRET.md) distinguish a
  code fix from cleanup on existing machines. Use the [upgrade guide](../docs/troubleshooting/migrations-and-upgrades.md)
  for current steps. The [April disconnect investigation](investigations/mcp-disconnect-investigation.md)
  is resolved; [#111](https://github.com/microsoft/entrabot/issues/111) describes
  a different incident.
- The [documentation redesign](specs/2026-07-10-public-documentation-redesign.md)
  explains why historical files cannot just be omitted from navigation.
  [#109](https://github.com/microsoft/entrabot/pull/109) implemented the split;
  [MkDocs](../mkdocs.yml) and [site tests](../tests/docs/) define the current rules.

## Proposals and research, not commitments

| Record | Why it remains |
|---|---|
| [Feature comparison](plans/PLAN-entrabot-new-features.md) and [skills](plans/PLAN-skills-layer.md) | [#112](https://github.com/microsoft/entrabot/issues/112), [#113](https://github.com/microsoft/entrabot/issues/113), [#114](https://github.com/microsoft/entrabot/issues/114) and [#115](https://github.com/microsoft/entrabot/issues/115) cite this rationale. The original sequence is not a schedule. |
| [Files](plans/PLAN-files-mcp-tools.md) and [Office authoring](plans/PLAN-files-llm-authoring-v2.md) | [#116](https://github.com/microsoft/entrabot/issues/116), [#117](https://github.com/microsoft/entrabot/issues/117) and [#118](https://github.com/microsoft/entrabot/issues/118) cite the deferred section. The template/renderer proposal was deferred, not approved by the addition of Work IQ Word tools. |
| [Phase 3 broker](plans/PLAN-mind-body-nervous-system-phase-3.md) | An unconfirmed experiment in combining two MCP connections, not the deployed host protocol. |
| [Dual-track identity](specs/SPEC-dual-track-agent-identity.md) and [augmented tokens](specs/FOURPAGER-entrabot-cli-teams-augmented-token.md) | Platform proposals about interactive attribution versus persistent identities. Delegated support does not prove platform adoption. |
| [MXC execution design](research/DESIGN-mxc-sandbox.md) and [platform research](research/mxc-windows-sandbox.md) | [#84](https://github.com/microsoft/entrabot/issues/84) and [#92](https://github.com/microsoft/entrabot/issues/92) use older paths. [#86](https://github.com/microsoft/entrabot/pull/86) is an open, conflicting implementation PR for `run_code`, distinct from [server containment](../docs/guides/containment.md). Confirm intent with the owner before treating it as active or superseded. |
| [Other research](research/) | Dated comparisons of memory systems, Copilot, GitHub CLI and Teams SDKs. [ADR-006](decisions/006-remove-bot-gateway-mode.md) retired the gateway, not the platform research. |

## Where the old plans went

The [pre-cleanup snapshot](https://github.com/microsoft/entrabot/tree/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history)
preserves the original drafts and execution notes. In particular:

- The Windows alternatives separated **testing an Entra-joined VM** from
  proving that a standard user can sign locally. The [VM recipe](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/plans/next-windows-dev-environment.md#vm-provisioning-script)
  was a proposal, not acceptance evidence. Early PowerShell orchestration
  avoided rewriting Unix setup for a port. The shared wizard came later
  ([#149](https://github.com/microsoft/entrabot/pull/149), [#151](https://github.com/microsoft/entrabot/pull/151)).
  A TPM probe without elevation was inconclusive, so setup tries key creation.
  [ADR-003](decisions/003-certificate-auth-over-client-secrets.md) preserves the
  non-exportable signer and rollback rationale.
- Automatic local persona sync gave way to separate memory ownership. Hosts
  cannot rely on FastMCP instructions reaching the model. The
  [bootstrap proposal](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/plans/PLAN-persona-sati-bootstrap-phases-1-2.md#L680-L692)
  allowed additive fields and kept the memory catalog free of filenames.
  Use the [host protocol](../docs/clients/persona-sati-host-bootstrap.md), not
  the old cross-repository rollout script.
- The original MCP, tenant and lightweight-chat sketches predate the
  [current authentication paths](../docs/architecture/identity-and-token-flow.md).
  The competing inbox and watcher proposals gave way to
  [host-specific delivery](../docs/architecture/messaging-and-delivery.md)
  ([watcher retirement](https://github.com/microsoft/entrabot/commit/ed8b5aa867a52c526691a171439d5c28633f9150)).
  Learnings 69 and 70 retain the reasoning behind
  [UPN matching](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/plans/PLAN-agent-identity-by-upn.md) and
  [external-content boundaries](../docs/architecture/security-boundaries.md).
