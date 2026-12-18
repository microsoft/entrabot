# Persona-Sati Host Bootstrap Phases 1-2

> **State:** Shipped
> Landed in [`e79daa6`](https://github.com/microsoft/entrabot/commit/e79daa6a81a1ba5f82b44f1f1d8b7358bb6bfa70) (2026-05-02). Current behavior: the [host protocol](../docs/clients/persona-sati-host-bootstrap.md) and the Session-Start Protocol in [AGENTS.md](../AGENTS.md). This page keeps the design sections of the original implementation plan, word for word. The step-by-step task list, which spanned two repositories, is in the [original](https://github.com/microsoft/entrabot/blob/126eced995c6d372da2fa2967bf06a07a1f2ef3c/engineering-history/plans/PLAN-persona-sati-bootstrap-phases-1-2.md) and is not instructions.

**Goal:** Make persona-sati session orientation reliable across host clients by first putting the bootstrap rule where hosts actually inject it, then replacing the fragile three-call startup ritual with a single `bootstrap_session()` MCP tool.

**Architecture:** Phase 1 is the host-visible bridge: entrabot documents and tests the instruction surfaces that actually reach Claude Code, Copilot CLI, and GitHub Copilot. Phase 2 is the persona-sati API change: persona-sati returns one bootstrap packet that includes the assembled mind contract, active context, memory catalog summary, cognition protocol, and degraded-mode state. Phases 1 and 2 should land together because Phase 1 should teach hosts the new `bootstrap_session()` entry point, not preserve the old three-call ritual as the long-term shape.

## Problem statement

`prompts/agent_system.md`, `prompts/anatomy/*`, and persona-sati's prompt hemispheres are treated as load-bearing operating context, but MCP `instructions=` is not reliably injected into the model context by Claude Code or Copilot CLI. The host LLM only reliably sees host-injected files (`CLAUDE.md`, `AGENTS.md`, `.github/copilot-instructions.md`), MCP tool descriptions, explicit tool results, and hook-provided additional context.

The result is that the model can have body and mind tools available while missing the protocol that tells it when to use them. Efferent-copy partially mitigates this by mechanically firing `observe()` around entrabot tools, but it does not solve session start, `reflect()`, `recall()`, thinking placeholders, memory reads, or non-tool replies.

## Boundary decisions

- Do not collapse body and mind back together.
- Do not try to load full memory into every session.
- Do not rely on FastMCP `instructions=` for behavior contracts.
- Do not make persona-sati know Teams, email, chat IDs, or entrabot-specific state.
- Do define a stable bootstrap packet that any body can request.
- Do mirror the bootstrap rule into every host-visible instruction surface until a broker runtime exists.

## Gate unlock rule

From Task 3 of the original plan:

Update `scripts/hooks/require_body_prompt.py` so a **successful**
`mcp__persona-sati__bootstrap_session` result is accepted as a body/mind
prompt sentinel alongside `mcp__persona-sati__get_system_prompt`. The
bootstrap result must parse as JSON and include `mind_contract_available:
true`; a failed tool call or a packet with `mind_contract_available: false`
must not unlock high-blast-radius tools. Keep the gate fail-closed for the
same high-blast-radius entrabot tools.

Add or update hook tests so a transcript containing a successful
`bootstrap_session` tool result allows `mcp__entrabot__send_teams_message`.
Also test that a transcript containing only the tool call, a malformed result,
or `mind_contract_available: false` still blocks.

## Bootstrap packet compatibility rules

From Task 6b of the original plan, schema v1:

- Clients must require `schema_version`, `required_first_call`,
  `mind_contract`, `mind_contract_available`, `available_mind_tools`,
  `cognition_protocol`, `context`, `memory_catalog`, `degraded_mode`, and
  `host_limitations`.
- Servers may add fields in schema v1.
- Clients must ignore unknown fields.
- Removing or renaming required fields requires `schema_version = 2`.
- If `mind_contract_available` is false, clients must not impersonate the
  persona; body-only behavior is allowed if body safety rules are loaded.
- `memory_catalog` must not expose memory filenames. Use `recall()` or
  `read_memory_file()` for intentional deeper access.

## Review outcome

- **CODEX:** Accepted material findings: implement Phase 2 before Phase 1, add schema contract, require successful bootstrap result for gate unlock, remove memory filenames from bootstrap, add deterministic fallback semantics, and derive `available_mind_tools` from registered tools.
- **UNRESOLVED:** 0
- **VERDICT:** ENG CLEARED — ready to implement Phase 2 first, then Phase 1.
