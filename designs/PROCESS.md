# From feature request to shipped change

Humans and agents follow the same process. **Small fixes, routine documentation
and refactors that preserve behavior** go straight through the normal
[pull request workflow](../CONTRIBUTING.md). **New capabilities or changes to
public contracts, trust boundaries, storage or architecture across components**
need a short design and human approval before implementation. Judge by impact,
not line count: correcting a tool description is routine; changing who can use
the tool needs review.

For suspected vulnerabilities, follow [SECURITY.md](../SECURITY.md) instead of
opening a public issue or design. Keep credentials, tenant details and private
data out of examples and review evidence.

## 1. Propose a significant change

Find or open a [GitHub issue](https://github.com/microsoft/entrabot/issues).
Describe who is affected, what happens today, the desired outcome and how to
tell it works. Issues are the backlog: keep the implementation checklist there
and link separate issues for deferred work. Do not copy the task list into a
design, a `TODO` file or the public docs.

Read the [repository rules and topic-specific references](../AGENTS.md),
check current behavior and look for related issues, PRs and
[architecture decision records (ADRs)](../engineering-history/decisions/README.md).
If the scope is unclear, ask a maintainer before coding.

## 2. Review one design per change

Open a design PR with one short
`designs/<issue-number>-<topic>.md` and a row in `designs/README.md`.
Link the issue and design both ways. The index lists **only** designs under
review, approved or being built. Keep each row current: link the design,
issue and relevant PRs, name the owner, give the state and identify the next
decision. Update the row and design together at each transition.

```markdown
# <Change>
Issue: <link> | Owner: <name> | State: Under review
Approval: Pending (replace with human approver, date and decision link)

## Problem and scope
Who needs this, why now, and what is out of scope?
## Alternatives
What else could we do, including nothing? Why choose this approach?
## Architecture
Which components, interfaces, identities and data flows change?
## Risks
What can fail? How do we protect permissions, audit, privacy and stored data?
## Rollout
How do we migrate, enable, verify and roll back safely?
## Acceptance tests
Which observable outcomes, including failures and denied actions, prove it works?
```

Wait for a human maintainer to explicitly approve the design in the PR or
issue. Then mark it **Approved**, record who approved which revision and link
the decision from the design and issue. Agents cannot approve designs.
Silence and passing checks are not approval. Return material changes to review.

## 3. Build and verify in slices

Mark the design **Being built** when work starts. Link each focused PR to the
issue. Write a failing test first, implement the smallest useful change, then
run `pytest -v --tb=short && ruff check .` before each commit. Follow the
additional checks in [AGENTS.md](../AGENTS.md). Resolve review findings and
wait for required checks before merging. Design approval is not code approval.

Keep proposals out of [public docs](../docs/index.md). Document behavior as
it lands, distinguishing unreleased changes from the latest release. For site
changes, run `mkdocs build --strict`. Follow [RELEASING.md](../RELEASING.md)
for changelog and [verification evidence](../docs/project/verification.md).
Keep [project status](../docs/project/status.md) and issues in sync when work
changes stage or a limitation surfaces.

## 4. Close out without losing the reasons

Record the outcome and evidence in the issue. For enduring architectural
choices, add `engineering-history/decisions/NNN-short-name.md` and update
the ADR index with a link, status and one-line reason.
Include context, date, deciders, decision, alternatives, consequences and
links. Never reuse reserved numbers. Keep superseded ADRs and link both ways.

When work ships or stops, link the last design revision by commit from the
issue, then remove the temporary design and index row together. Close completed
work. For paused or unbuilt changes, record why, what remains and when to
reconsider. Link duplicates and superseded proposals to their successors.
Keep deferred work in issues, not in the active index.

Before pruning stale material, check code, tests, history, issues, PRs and incoming links.
Preserve unique research and migration evidence, all ADRs and the
[append-only learnings](../engineering-history/research/hard-won-learnings.md).
Repair references and preserve public URL redirects in [MkDocs](../mkdocs.yml).
Age or missing code alone does not mean abandonment. If intent is uncertain,
leave the material in place and flag it for human review.
