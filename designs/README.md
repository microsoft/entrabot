# Designs

Every Entrabot design lives in this folder, whatever its state: under review,
being built, shipped or not pursued. A design stays here after it ships, so
the folder shows what was decided and why, not only what is pending. Use the
[contributor workflow](PROCESS.md) to propose a change.

A design is not a description of current behavior; read the
[documentation](../docs/index.md) for that. Tasks and deferrals are in the
[issue backlog](https://github.com/microsoft/entrabot/issues).
[Engineering history](../engineering-history/README.md) holds the older
numbered decisions, the learnings, investigations and research.

Each design states its **State** near the top. `tests/docs/test_design_index.py`
fails if a design is missing from this index or listed under the wrong heading.

## In flight

Under review, approved or being built. An open PR is not approval.

| Design | State | Tracking | Owner | Next decision |
|---|---|---|---|---|
| [Foundry Autopilot identity proof](200-foundry-autopilot.md) | Under review | Feature [#200](https://github.com/microsoft/entrabot/issues/200), design Task [#201](https://github.com/microsoft/entrabot/issues/201), PR [#210](https://github.com/microsoft/entrabot/pull/210) | brandwe | Decide whether to pursue a single-hire proof after the first headless slice runs. Any earlier SDK exception needs an explicit human decision. |
| [Headless and cloud operation](198-headless-cloud-runtime.md) | Approved | Feature [#198](https://github.com/microsoft/entrabot/issues/198), design Task [#199](https://github.com/microsoft/entrabot/issues/199), PR [#161](https://github.com/microsoft/entrabot/pull/161) | brandwe | Consult the authors of PR #122, then open implementation Tasks under #198. |
| [MXC execution containers](DESIGN-mxc-sandbox.md) | Under review | Feature [#84](https://github.com/microsoft/entrabot/issues/84), design Task [#202](https://github.com/microsoft/entrabot/issues/202); tasks [#92](https://github.com/microsoft/entrabot/issues/92), [#93](https://github.com/microsoft/entrabot/issues/93), [#94](https://github.com/microsoft/entrabot/issues/94); implementation [#86](https://github.com/microsoft/entrabot/pull/86) | brandwe | Continue or withdraw the `run_code` tool. If it continues, revise the design for the `sandbox` package now on `main`, and decide what happens to #86. |
| [New features comparison](PLAN-entrabot-new-features.md) | Under review | Features [#113](https://github.com/microsoft/entrabot/issues/113) and [#114](https://github.com/microsoft/entrabot/issues/114), design Tasks [#204](https://github.com/microsoft/entrabot/issues/204) and [#205](https://github.com/microsoft/entrabot/issues/205); Task [#115](https://github.com/microsoft/entrabot/issues/115) | Unassigned; brandwe reviews | For the approval broker and the permission rules: proceed or not, and whether each needs its own design. Sandboxed third-party MCP servers are deferred, with no issue. |
| [Skills layer](PLAN-skills-layer.md) | Under review | Feature [#112](https://github.com/microsoft/entrabot/issues/112), design Task [#203](https://github.com/microsoft/entrabot/issues/203) | Unassigned; brandwe reviews | Proceed or not, and whether skills belong in the body, the harness or both. |
| [Office-format authoring](PLAN-files-llm-authoring-v2.md) | Under review | Feature [#206](https://github.com/microsoft/entrabot/issues/206), design Task [#207](https://github.com/microsoft/entrabot/issues/207) | Unassigned; brandwe reviews | Whether the gap is still real now that the Work IQ tools create Word and Excel files. The stub needs a full design before any code. |
| [Mind and body broker, phase 3](PLAN-mind-body-nervous-system-phase-3.md) | Under review | Feature [#208](https://github.com/microsoft/entrabot/issues/208), design Task [#209](https://github.com/microsoft/entrabot/issues/209) | Unassigned; brandwe reviews | Whether a broker still makes sense beside the harness and the efferent-copy dispatch. It is a task plan and needs a design first. |

Designs under review await a human decision. Each design review Task lists
the questions to answer and what has changed since the design was written.
An agent cannot approve a design.

## Proposed, not yet reviewed

None. Every earlier draft now has a Feature and a design review Task, and is listed
above as Under review.

## Shipped

Records of what was decided, not of how the code works today. **Partly
shipped** means part was built and the rest is not planned.

| Design | State | What shipped | Current behavior |
|---|---|---|---|
| [External-content wrapping](PLAN-xpia-content-wrapping.md) | Shipped | [#100](https://github.com/microsoft/entrabot/pull/100) | [Security boundaries](../docs/architecture/security-boundaries.md) |
| [Agent identity by UPN](PLAN-agent-identity-by-upn.md) | Shipped | [#98](https://github.com/microsoft/entrabot/pull/98) | [Messaging and delivery](../docs/architecture/messaging-and-delivery.md) |
| [Fleet-safe Teams delivery](DESIGN-multi-instance-cursor-consistency.md) | Shipped | [#97](https://github.com/microsoft/entrabot/pull/97), [#142](https://github.com/microsoft/entrabot/pull/142) | [Messaging and delivery](../docs/architecture/messaging-and-delivery.md) |
| [Windows port](PLAN-windows-port.md) | Shipped | Windows setup, CNG signing and certificate rotation. Setup later became a wizard shared by all three systems ([#149](https://github.com/microsoft/entrabot/pull/149), [#151](https://github.com/microsoft/entrabot/pull/151)). | [Windows and platforms](../docs/architecture/windows-and-platforms.md) |
| [Mind and body split](DESIGN-persona-sati-integration.md) | Shipped | The v1 split between this repository and persona-sati ([`e91fc71`](https://github.com/microsoft/entrabot/commit/e91fc719708d3446c72160f7a68d1e96ed154718)) | [Storage and memory](../docs/architecture/storage-and-memory.md) |
| [persona-sati host bootstrap](PLAN-persona-sati-bootstrap-phases-1-2.md) | Shipped | `bootstrap_session()` as the session entry point ([`e79daa6`](https://github.com/microsoft/entrabot/commit/e79daa6a81a1ba5f82b44f1f1d8b7358bb6bfa70)) | [Host protocol](../docs/clients/persona-sati-host-bootstrap.md) |
| [Files tools](PLAN-files-mcp-tools.md) | Shipped | Read, comment, upload, share, text authoring and bounded Excel reads. Deferred items are [#116](https://github.com/microsoft/entrabot/issues/116), [#117](https://github.com/microsoft/entrabot/issues/117) and [#118](https://github.com/microsoft/entrabot/issues/118) (in review as [#193](https://github.com/microsoft/entrabot/pull/193)). | [MCP tools](../docs/reference/mcp-tools.md) |
| [Public documentation redesign](2026-07-10-public-documentation-redesign.md) | Shipped | [#109](https://github.com/microsoft/entrabot/pull/109) | [MkDocs configuration](../mkdocs.yml) |
| [Lightweight Teams chat](NEXT-WhatsApp-lightweight-teams-chat.md) | Partly shipped | Delegated sign-in (`c8ec521`). Background Agent User provisioning and the token swap were not built. | [Identity and token flow](../docs/architecture/identity-and-token-flow.md) |
| [Progressive identity plan](PLAN-multi-tenant-lightweight-chat.md) | Partly shipped | The implementation plan for the row above, with its 19 decisions. | [Identity and token flow](../docs/architecture/identity-and-token-flow.md) |
| [Copilot CLI delivery](claude-copilot-cli-channel-port.md) | Partly shipped | Sponsor replies returned as a blocking tool result, in a different form from the one proposed. The proposed inbound queue was not built. | [Messaging and delivery](../docs/architecture/messaging-and-delivery.md) |
| [Persona persistence](persona-persistence.md) | Partly shipped | Phase 6a of ADR-005. Automatic sync was later retired, and phases 6b to 6f were not built here; persona-sati owns persona memory. | [Storage and memory](../docs/architecture/storage-and-memory.md) |

## Not pursued

| Design | Why it is kept |
|---|---|
| [Dual-track agent identity](SPEC-dual-track-agent-identity.md) | The alternatives debated in April 2026. Entrabot follows the Agent User track ([ADR-002](../engineering-history/decisions/002-agent-user-over-obo.md)). |
| [Augmented delegated tokens](FOURPAGER-entrabot-cli-teams-augmented-token.md) | A proposal to platform teams about attributing delegated actions to an agent. No Entrabot work is tracked against it. |

## Decisions recorded before this folder

[Numbered decisions 001 to 006](../engineering-history/decisions/README.md)
are in engineering history. That series is closed. A new decision is recorded
in its design, here.

## Finding a file cited somewhere else

Older documents, issues and code comments cite these designs under
`docs/architecture/`, `docs/` or `engineering-history/plans/`. The file names
have not changed, so look for the name in this folder. Drafts that were
retired are listed, with links to their last revision, in
[engineering history](../engineering-history/README.md#retired-drafts).
