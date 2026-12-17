# From feature request to shipped change

Humans and agents follow the same [PR workflow](../CONTRIBUTING.md).
**Every substantive PR needs an issue. Only significant changes need a design.**
Judge by impact, not line count.

| Change | Tracking | Design review |
|---|---|---|
| Trivial: typo, formatting or a broken link with no change in meaning | No issue required | No |
| Standalone: fix existing behavior, correct setup instructions or refactor without changing a contract | One Bug or Task | No |
| Significant: new capability or change to a public contract, trust boundary, storage or cross-component architecture | Parent Feature with Task sub-issues | Human approval before implementation |

For suspected vulnerabilities, follow [SECURITY.md](../SECURITY.md) instead of
opening a public issue or design. Keep credentials, tenant details and private
data out of examples and review evidence.

## 1. Track the work in GitHub Issues

Find or open the matching [issue](https://github.com/microsoft/entrabot/issues).
Keep the backlog, implementation checklists and deferrals there, not in a
design, `TODO` file or public docs. Use checkboxes only for steps within an
issue, not for independently assignable work.

Choose an [issue form](https://github.com/microsoft/entrabot/issues/new/choose).
The forms set the issue type. If you create an issue another way, check
**Type** and **Assignees** in GitHub or ask a maintainer to set them.

| Type | What to include |
|---|---|
| [Bug](../.github/ISSUE_TEMPLATE/bug.yml) | Impact, sanitized reproduction, expected vs. actual behavior and regression check |
| [Feature](../.github/ISSUE_TEMPLATE/feature.yml) | Who needs it, problem, scope, owner and acceptance criteria including docs and verification |
| [Task](../.github/ISSUE_TEMPLATE/task.yml) | Owner (human or agent), scope, acceptance criteria and relevant links; identify standalone, design review or implementation work |

For significant work, start with the Feature. Use **Create sub-issue** or
**Add existing issue** to attach a design review Task. After approval, attach
one Task per independently reviewable implementation slice. Assign each Task
to a human or agent. Use GitHub's
[native parent relationship](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/adding-sub-issues);
mentioning the parent in text alone does not create it.

Read the [repository rules and topic-specific references](../AGENTS.md),
check current behavior and look for related issues, PRs and
[architecture decision records (ADRs)](../engineering-history/decisions/README.md).
If the scope is unclear, ask a maintainer before coding.

## 2. Review one design per Feature

Open a design PR with one short `designs/<feature-number>-<topic>.md`
and a row in the [active index](README.md). Use the parent number, not the Task number.
Link the Feature and design both ways. The index lists **only** designs under
review, approved or being built. Keep each row current: link the design,
issue and relevant PRs, name the owner, give the state and identify the next
decision. Update the row and design together at each transition.

```markdown
# <Change>
Feature: <link> | Design Task: <link> | Owner: <name> | State: Under review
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
design Task. Mark it **Approved**, record who approved which revision and link
the decision from the design and Task. Agents cannot approve designs.
Silence and passing checks are not approval. Return material changes to review.
Completing design review closes only the design Task, never the Feature.

## 3. Build and verify in slices

Mark an approved design **Being built** when implementation starts. For each
code change, write a failing test first, implement the smallest useful slice, then
run `pytest -v --tb=short && ruff check .` before each commit. Follow the
additional checks in [AGENTS.md](../AGENTS.md). Resolve review findings and
wait for required checks before merging. Design approval is not code approval.

Keep proposals out of [public docs](../docs/index.md). Document behavior as
it lands, distinguishing unreleased changes from the latest release. For site
changes, run `mkdocs build --strict`. Follow [RELEASING.md](../RELEASING.md)
for changelog and [verification evidence](../docs/project/verification.md).
Keep [project status](../docs/project/status.md) and issues in sync when work
changes stage or a limitation surfaces.

## 4. Link each PR to the work it delivers

In the [PR template](../.github/pull_request_template.md), state what
changed and why, the issue or trivial-edit rationale, parent and design
approval if applicable, dependencies, acceptance evidence, documentation
updates and remaining risks. For example, a hypothetical PR to `main`:

```text
Add CSV export so operators can compare status reports across machines.
Closes #242
Refs #240

Tests passed for column order and empty reports. The operator guide is
tracked separately in #243.
```

Here `#242` is the completed export Task; `#240` is the Feature, which also
needs documentation and verification. Use `Closes` only for a finished Task
or standalone issue on a PR targeting the default branch (`main`). Use `Refs`
for parents and partial work. Do not link them through **Development** or put
closing keywords in commits: either can close work prematurely.

For stacked PRs, record the Task, parent, base and dependent PR links in each
description. [GitHub ignores closing keywords on non-default targets](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/linking-a-pull-request-to-an-issue).
Use `Refs` until the PR targeting `main` can close each completed Task.

## 5. Close out without losing the reasons

Close the parent Feature only after all its acceptance criteria are met,
including documentation and verification. Record the evidence on the Feature.

For enduring architectural choices, add
`engineering-history/decisions/NNN-short-name.md` and update
the ADR index with a link, status and one-line reason.
Include context, date, deciders, decision, alternatives, consequences and
links. Never reuse reserved numbers. Keep superseded ADRs and link both ways.

When work ships or stops, link the last design revision by commit from the
Feature, then remove the temporary design and index row together.
For paused or unbuilt changes, record why, what remains and when to
reconsider. Link duplicates and superseded proposals to their successors.
Keep deferred work in issues, not in the active index.

Before pruning stale material, check code, tests, history, issues, PRs and incoming links.
Preserve unique research and migration evidence, all ADRs and the
[append-only learnings](../engineering-history/research/hard-won-learnings.md).
Repair references and preserve public URL redirects in [MkDocs](../mkdocs.yml).
Age or missing code alone does not mean abandonment. If intent is uncertain,
leave the material in place and flag it for human review.
