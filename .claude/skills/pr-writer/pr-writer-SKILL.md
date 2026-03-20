---
name: pr-writer
description: >
  Enforces structured, audited pull requests with clear What/Why/How descriptions. Trigger
  this skill whenever Claude is about to create or submit a pull request — after completing
  a full story, a set of related stories, or a phase of work. Also trigger when the user says
  "let's open a PR", "create a pull request", "ready to merge", "submit for review", or when
  the dev-workflow skill completes a story or phase. This skill ensures every PR is collectively
  audited across all changes, describes the work using the What/Why/How framework, lists the
  tech stack, and gives reviewers everything they need to evaluate the change. Use this skill
  even for small PRs — undocumented merges erode codebase understanding over time.
---

# PR Writer

A discipline for writing structured, audited pull requests. A PR is the narrative wrapper
around a body of work — it tells reviewers (and future archaeologists of the codebase)
what was built, why it was built, and how it works.

## Core Principle

A PR should let someone who has no context understand the full scope of the change in
under two minutes. The description is not a formality — it is the primary communication
artifact for every significant change to the codebase.

---

## When to Open a PR

A PR corresponds to a completed unit of reviewable work. The right granularity depends
on the project, but the general rule is: one PR per completed story, or one PR per
logical group of related stories within a phase.

**Open a PR when:**
- A user story from `docs/STORIES.md` is fully complete — all chunks done, unit tests
  passing, e2e tests passing, docs updated.
- A group of tightly related stories are complete and make more sense reviewed together.
- A phase of work is complete and ready to merge into the main branch.

**Do not open a PR when:**
- Tests are failing or incomplete.
- The work is half-finished and would require follow-up PRs to function.
- The changes haven't been audited (see below).

---

## Pre-PR Audit

Before opening a PR, audit the collective changes across all commits. This is different
from the per-commit audit in the `commit-writer` skill — the PR audit looks at the
*combined* impact of all changes together.

**Step 1: Inspect the full scope of changes.**
Run these commands to understand the collective diff against the target branch:
```bash
git log --oneline main..HEAD             # All commits in this PR
git diff main...HEAD --stat              # Summary of all files changed
git diff main...HEAD                     # Full combined diff
git diff main...HEAD --name-only         # Just the file list
```
Replace `main` with whatever the target branch is. Review the output before
proceeding to the checklist.

**Step 2: Run through the checklist.**

```
[ ] Review the full diff (all files changed across all commits)
[ ] No debug code, temporary files, or commented-out blocks survived across commits
[ ] No secrets, API keys, or credentials anywhere in the diff
[ ] All new dependencies are documented and intentional
[ ] No unintended breaking changes to existing interfaces or APIs
[ ] Test coverage is adequate — unit tests per chunk, e2e tests for the story
[ ] All tests pass (unit, e2e, and regression)
[ ] Code style and patterns are consistent with the rest of the codebase
[ ] Architecture docs and STORIES.md are up to date
[ ] No merge conflicts with the target branch
[ ] Commit history is clean — no "fix typo" or "oops" commits (squash or rebase if needed)
```

**Step 3: Check collective concerns.**
These are issues that individual commit audits miss because they only emerge when
all changes are active together:
- Changes that individually look fine but create circular dependencies when combined.
- Naming inconsistencies across files touched by different chunks.
- Overlapping or duplicate logic introduced by separate chunks.
- Migration or schema changes that conflict across commits.
- Performance implications that only emerge when all changes are active together.

**If the audit finds issues:** Fix them, commit the fixes, and re-audit before opening
the PR. Do not document issues as "known problems" in the PR description — fix them.

---

## PR Description Format

Every PR description follows the **What / Why / How** framework. This is a standard
software engineering communication pattern that ensures completeness without bloat.

**Template:**

```markdown
## What

[One to three sentences. What does this PR deliver? Describe the functional outcome
at the user or system level — not the file-level changes.]

## Why

[One to three sentences. What problem does this solve, or what goal does this advance?
Reference the user story, phase, or business need. Include context that a reviewer
might not have — why now, why this approach.]

## Why Not [Alternative]

[Optional. One to two sentences. If there was a meaningful design decision or a rejected
alternative, briefly note what was considered and why this path was chosen. Skip this
section if the approach was straightforward.]

## How

[Describe the implementation approach. This is the technical summary — what components
were added or changed, how they interact, and the key design decisions. Use enough
detail for a reviewer to understand the architecture without reading every line.]

### Key changes:
- [Component/module]: [What changed and why]
- [Component/module]: [What changed and why]
- ...

## Tech Stack

[For the first PR in a project, list the full stack. For subsequent PRs, list only
new or changed stack elements — do not repeat the full stack every time.]

- [New dependencies added]: [package name — why it was added]
- [Version changes]: [what was upgraded and why]
- [Infrastructure changes]: [new services, databases, queues, etc.]

## Risks & Known Limitations

[What tradeoffs were made? What is deliberately out of scope? Are there performance
concerns, edge cases not yet handled, or assumptions that could break? Reviewers need
to know what *isn't* covered as much as what is. If there are none, state "None identified"
rather than omitting the section.]

## Migration & Rollback

[Include this section if the PR contains database migrations, schema changes, config
changes, infrastructure modifications, or any change that alters persistent state.
Omit for pure code changes with no state impact.]

- Migrations: [what migrations are included, are they reversible?]
- Rollback plan: [can this PR be safely reverted? What steps are needed?]
- Data impact: [does this change affect existing data? Is backfill needed?]

## Output & Examples

[Include this section when the PR changes anything with visible output — API responses,
CLI output, dashboard views, log formats, or generated files. Show concrete examples
so reviewers can evaluate the change without running the code.]

Example request/response, CLI output, or screenshot description here.

## Testing

- Unit tests: [summary — what's covered, number of tests, pass status]
- E2e tests: [summary — what flows are covered]
- Regression: [all existing tests pass / any notes]

## Related

- Story: [reference from docs/STORIES.md]
- Architecture: [note any updates to docs/ARCHITECTURE.md]
- Depends on: [other PRs if applicable]
- Blocked by: [external dependencies if applicable]
```

---

## Example PR Description

```markdown
## What

Adds email notification alerts when a monitored metric breaches a user-defined threshold.
Users can configure per-metric thresholds and receive alerts within 60 seconds of a breach.

## Why

Users currently have no way to know when metrics exceed critical values without manually
checking the dashboard. This was the top-requested feature in the Q1 feedback survey and
is a prerequisite for the upcoming automated response system (Phase 3).

## Why Not Webhooks

We considered a webhook-based notification system instead of email. Webhooks would offer
more flexibility but require users to maintain endpoints — email was chosen as the v1
delivery method because it works immediately for all users with zero setup.

## How

The implementation adds three components: a breach detection engine that runs on each
data ingestion cycle, a threshold configuration layer stored per-user in PostgreSQL,
and an async email sender using the existing SMTP integration.

The detector compares incoming values against stored thresholds using a configurable
comparison operator (gt, lt, gte, lte, eq). When a breach is detected, it queues an
alert record and triggers the email sender via the existing task queue.

### Key changes:
- `detector.py`: Breach detection logic with comparison operators and cooldown window
- `notifications.py`: Email template rendering and async send via SMTP
- `models.py`: ThresholdConfig and AlertRecord schemas with DB migrations
- `scheduler.py`: Hook detector into the ingestion cycle post-processing step
- `tests/`: 14 unit tests covering detection edge cases, 3 e2e tests for full flow

## Tech Stack

- New dependency: `aiosmtplib` — async SMTP client for non-blocking email delivery
- New dependency: `Jinja2` — email template rendering

## Risks & Known Limitations

- Cooldown window is per-metric, not per-user — if two users monitor the same metric,
  they share the cooldown. Acceptable for v1; per-user cooldowns scoped for v2.
- No rate limiting on outbound email yet. A metric that oscillates around a threshold
  could generate excessive alerts. Will address in the alerting improvements story.
- SMTP failures are logged but not retried. Dead letter queue is planned for Phase 3.

## Migration & Rollback

- Migrations: Two new tables (threshold_configs, alert_records). Forward-only migration
  included; reverse migration drops both tables with no data loss to existing schema.
- Rollback plan: Revert the PR and run the down migration. No impact on existing data.
- Data impact: No existing data modified. New tables only.

## Output & Examples

Example alert email:
```
Subject: [Alert] CPU utilization breached 90% threshold

Metric: cpu_utilization
Current value: 94.2%
Threshold: 90% (greater than)
Detected at: 2025-03-15 14:23:07 UTC

View dashboard: https://app.example.com/metrics/cpu_utilization
```

## Testing

- Unit tests: 14 tests covering threshold comparison logic, cooldown windows,
  missing data handling, and email template rendering. All passing.
- E2e tests: 3 tests covering ingestion → detection → email delivery flow,
  including multi-user and concurrent breach scenarios. All passing.
- Regression: Full existing test suite (47 tests) passes.

## Related

- Story: "Email alerts on threshold breach" (docs/STORIES.md, Story 3)
- Architecture: Updated docs/ARCHITECTURE_V2.md with notification subsystem diagram
- Depends on: None
- Blocked by: None
```

---

## PR Size Guidelines

Keep PRs reviewable. A PR that changes 50+ files or 2000+ lines becomes difficult to
review thoroughly and is more likely to hide issues.

**Target:** Under 500 lines changed (excluding tests and auto-generated files).

**If a PR is too large:**
- Split by story — each story gets its own PR.
- Split by layer — infrastructure changes in one PR, business logic in the next.
- Use stacked PRs if the work has sequential dependencies.

**Tests don't count against size.** A PR with 200 lines of implementation and 600 lines
of tests is fine — that's thorough, not bloated.

---

## Commit History Cleanup

Before opening the PR, review the commit history. The commits should tell a coherent
story of how the work was built.

**Clean up if needed:**
- Squash "fix typo" or "oops" commits into the commit they fix.
- Rebase to reorder commits into logical sequence if they got out of order.
- Ensure every commit in the PR passes tests independently (no "break then fix" pairs).

**Do not squash everything into one commit** unless the PR is genuinely a single logical
change. The commit history within a PR should reflect the chunked development process —
each commit maps to a chunk from `docs/STORIES.md`.

---

## Integration with dev-workflow and commit-writer

When using all three skills together, the natural flow is:

1. **dev-workflow** governs the overall process (stories → chunks → build → test).
2. **commit-writer** handles each chunk completion (audit → commit).
3. **pr-writer** handles story or phase completion (collective audit → PR).

The PR description's "Key changes" section naturally maps to the commit history — each
commit corresponds to a chunk, and the PR wraps them into the full story.
