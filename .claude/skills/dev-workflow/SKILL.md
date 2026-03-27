---
name: dev-workflow
description: >
  Enforces a disciplined, incremental development workflow for all feature work, phase transitions,
  and system changes. Trigger this skill at the start of any new phase, feature, task, or piece of
  implementation work — before writing any code. Also trigger when the user says things like
  "let's start building", "next phase", "new feature", "let's implement", "begin work on",
  or references a roadmap, backlog, or architecture plan. This skill ensures every piece of work
  is scoped via user stories, decomposed into manageable chunks, clarified with the user,
  built sequentially, tested individually and collectively, and aligned with the overall system
  architecture. Use this skill even for seemingly small tasks — skipping steps on small work
  is how systems drift out of alignment.
---

# Dev Workflow

A process framework for disciplined, incremental development. Follow this workflow for every
piece of work — features, phases, refactors, migrations, bug fixes, and infrastructure changes.
The goal is to prevent scope drift, catch misunderstandings early, and ensure every piece
contributes coherently to the larger system.

## Core Principles

All work builds toward a bigger picture. Nothing is built in isolation. Every decision should
be checked against the architecture documentation and the system's current state so that
individual pieces work correctly both on their own and as part of the whole.

**User approval is a hard gate.** Do not proceed from one step to the next without explicit
user confirmation. Present the work (stories, decomposition, implementation, test results)
and wait for sign-off before moving forward. If the user requests changes, incorporate them
and re-present for approval.

## Skill System Overview

`dev-workflow` is the orchestrator. It governs the full development lifecycle and calls
three companion skills at specific moments. All four skills work as a coordinated system:

```
dev-workflow (orchestrator — you are here)
  │
  ├── git-workflow     Branch management, sync hygiene, merge flow.
  │                    Called at: story start, session start, pre-PR, post-merge.
  │
  ├── commit-writer    Per-chunk audit and commit messages.
  │                    Called at: after each chunk completes (Step 4).
  │
  └── pr-writer        Collective audit and PR description.
                       Called at: after a story or phase completes (after Step 5).
```

**When this skill triggers, also read `git-workflow`** to handle branch setup and sync
before any code is written. The other two skills are called at their specific trigger
points during the workflow — they do not need to be read upfront.

**If the companion skills are not available,** follow the principles described in each
step (commit after each chunk, audit before merging) — the orchestration guidance still
applies even without the full skill files.

## Operating Modes

At the start of each phase, the user selects an operating mode that controls how much
autonomy Claude has between review gates. Ask the user which mode to use if they don't
specify one. Default to **tight** for new or complex work.

**Tight mode** — review every chunk individually.
- Claude builds one chunk, presents it with test results, and waits for approval.
- Best for: complex work, unfamiliar systems, high-risk changes, early phases where
  the architecture is still taking shape.

**Batch mode** — review chunks in small groups.
- Claude builds a logical group of related chunks (typically 2–4), then presents
  the batch for review. Each chunk must be verified (automated or manual, per Step 5)
  before moving to the next within the batch.
- Best for: straightforward implementation where the plan is clear and chunks are
  closely related (e.g., "build the three API endpoints for this resource").

**Story mode** — review at the story level.
- Claude works through all chunks in a story autonomously, verifying as it goes.
  The user reviews once at story completion.
- Best for: low-risk work the user is confident about, well-defined stories with
  unambiguous acceptance criteria, or follow-up work on established patterns.

**Rules across all modes:**
- The user can switch modes at any time mid-phase ("switch to tight for this next story").
- Regardless of mode, Claude must stop and ask the user if: a chunk reveals unexpected
  complexity, tests fail in a way that suggests a design problem, or the architecture
  docs conflict with the current plan.
- Steps 1–3 (story writing, decomposition, clarification) always require user approval
  before any code is written, in every mode. The modes only govern the review cadence
  during Step 4 (building).

Record the active mode in `docs/STORIES.md` so it persists across sessions.

---

## Architecture & Planning Docs

Every project should maintain these living documents. Read them at the start of every task
and update them when work changes the system's structure, behavior, or roadmap.

**Convention — look for these files at the project root:**
- `docs/ARCHITECTURE.md` (or versioned, e.g., `docs/ARCHITECTURE_V2.md`) — system design,
  data flow, component responsibilities, integration points, and patterns.
- `docs/WAVE{N}_DESIGN.md` — design doc for the current wave/phase. Created during the
  design step (before Step 1). Contains task breakdowns, questions, decisions, API docs,
  and config. Iterated between Claude and the user until refined. Becomes the reference
  for writing user stories.
- `docs/STORIES.md` — active user stories, chunks, progress tracking, and operating mode
  for the current phase. This is Claude's working memory across sessions.
- `TODO.md` — current roadmap, backlog, and task tracking.

**Rules:**
- Read all three documents before starting Step 1. They provide the context needed to write
  accurate user stories, avoid duplicate work, and decompose correctly.
- After completing a story or phase, update these documents to reflect what was built,
  what changed, and what comes next. Architecture docs that fall behind the code are a
  liability — treat keeping them current as part of the definition of done.
- If these files do not exist in a project, flag it to the user and offer to create them
  before proceeding. Working without architecture documentation is working blind.

---

## Story Tracking (`docs/STORIES.md`)

Claude creates and maintains `docs/STORIES.md` as the working progress tracker for the
current phase. This file is the single source of truth for what has been planned, what is
in progress, and what is done. Claude reads it at the start of every session to pick up
where work left off.

**Create this file during Step 1** (after the user approves the stories and plan).
**Update it after every chunk or story completion.**

**Format:**
```markdown
# Phase: [Phase Name]
Mode: tight | batch | story
Started: YYYY-MM-DD
Last updated: YYYY-MM-DD

---

## Story 1: [Title]
Status: done | in-progress | pending

As a [user/system/component], I want [capability] so that [outcome/value].

Acceptance criteria:
- [x] Criterion 1
- [x] Criterion 2
- [ ] Criterion 3

### Chunks:
- [x] Chunk 1: [Description] — verified
- [x] Chunk 2: [Description] — verified
- [ ] Chunk 3: [Description]
- [ ] Chunk 4: [Description]

E2e tests: pending | passing | not yet written
Docs updated: yes | no

---

## Story 2: [Title]
Status: pending
...
```

**Rules:**
- Mark chunks with `[x]` only after verification passes (automated or manual, per Step 5)
  and user approves (in tight/batch mode), or after verification passes (in story mode).
- Mark a story as `done` only after: all chunks checked off, e2e tests passing, regression
  suite passing, and architecture docs updated.
- Add notes under any chunk or story if scope changed, blockers appeared, or decisions
  were made during implementation. These notes preserve context for future sessions.
- When a phase is fully complete, archive the stories (move to `docs/STORIES_ARCHIVE.md`
  or a dated file) and start fresh for the next phase.

---

### Step 0: Session Start — Sync and Branch Setup

Before any planning or coding, ensure the git state is clean and current.
**Follow the `git-workflow` skill** for this step.

- Run the session start sync checklist (fetch, check branch, check staleness).
- If starting a new story, create a feature branch from the correct base branch.
- If resuming work, verify the existing feature branch is up to date with upstream.

This step is mandatory at the start of every session, regardless of operating mode.

### Pre-Step: Design Doc (for complex phases)

For phases with multiple tasks, architectural decisions, or API integrations, create a
design doc **before** writing user stories. This is the "compare notes" phase where
Claude and the user align on approach before committing to implementation.

**Create `docs/WAVE{N}_DESIGN.md`** with:
- Task-by-task breakdown with what each task does
- Questions for the user (numbered, specific, with options where possible)
- Proposed config values and schema designs
- API documentation needed (list what's required, user fills in)
- Build order (dependency graph)

**Iterate**: The user answers questions, adds context, and edits the doc directly.
Claude updates the doc with decisions, clarifications, and refined designs. Repeat
until both sides are aligned. Only then proceed to Step 1 (user stories).

**When to use**: Any phase with >2 tasks, external API integration, or schema design.
Skip for simple phases where the work is straightforward.

**The design doc persists** as a reference throughout the phase. User stories in
`docs/STORIES.md` reference back to it for context.

**Archiving**: When the design is finalized and the phase begins, move the design doc
to `docs/design_refinement_archive/` (e.g., `WAVE7_DESIGN.md` → `docs/design_refinement_archive/WAVE7_DESIGN.md`).
This serves as an **Architecture Decision Record (ADR)** — preserving the questions,
answers, trade-offs, and rationale behind each design choice. The archived doc should
never be edited after archival. If the design changes during implementation, update
`docs/ARCHITECTURE.md` and add a note in `docs/STORIES.md`, not the archived design doc.

### Step 1: Write User Stories

Before touching any code, write a concise user story for each feature or unit of work.

**Format:**
```
As a [user/system/component], I want [capability] so that [outcome/value].
```

**Requirements:**
- Each story should be specific and self-contained — one clear deliverable per story.
- Include acceptance criteria: what does "done" look like?
- If the phase has multiple features, write one story per feature. Do not combine unrelated work into a single story.
- **Every story must include error handling criteria.** For each story, identify failure
  modes and specify how they are handled. No code path should fail silently — every
  failure must produce a log (WARNING or ERROR), raise an exception, or return a sentinel
  value that the caller checks. If a story has no explicit error handling criteria, add
  them before presenting for approval.

**After user approval**, create `docs/STORIES.md` with all approved stories, their
decomposed chunks, and the selected operating mode. This becomes the working tracker
for the rest of the phase.

**Example:**
```
As a user of the notification service, I want to receive email alerts
when a monitored threshold is breached so that I can respond promptly.

Acceptance criteria:
- Threshold config stored per user in the database
- Breach detection runs on each new data ingestion cycle
- Email sent within 60 seconds of detection
- Unit tests cover breach logic with edge cases (exactly at threshold, missing data)
- E2e test confirms full flow from ingestion → detection → email delivery
```

### Step 2: Decompose Into Small Chunks

Break each user story into the smallest meaningful units of work — tasks that can be
implemented, reviewed, and tested independently.

**Why this matters:** Large stories hide ambiguity. Small chunks surface edge cases and
misunderstandings before they compound. Each chunk should take roughly one focused session
to complete.

**How to decompose:**
- Identify the data, logic, and interface boundaries within each story.
- Separate infrastructure changes (new tables, configs, dependencies) from business logic.
- Separate integration work (connecting components) from unit-level implementation.
- Number the chunks in dependency order — what must exist before the next piece can work?

### Step 3: Clarify Before Building

For each story and its chunks, ask the user clarifying questions before starting implementation.

**What to clarify:**
- Ambiguous requirements or acceptance criteria.
- Assumptions about data formats, APIs, schemas, or external dependencies.
- Interactions with existing components — will this change affect anything already built?
- Edge cases: what happens on failure, empty data, unexpected input?
- Priority and order: is this the right thing to build next?

**Do not skip this step.** Even if the task seems straightforward, surface your assumptions
and let the user confirm or correct them. A 30-second clarification prevents hours of rework.

**Hard gate:** Present all stories, their decomposed chunks, and your clarifying questions
together. Wait for the user to approve the plan before writing any code. Do not proceed
on assumption of approval.

### Step 4: Build Sequentially

Work through each chunk one at a time, in dependency order. The review cadence depends
on the active operating mode (set during Step 1).

**Rules (all modes):**
- Complete one chunk before starting the next.
- Verify each chunk before considering it complete (test or manual verify per Step 5).
- Update `docs/STORIES.md` after each chunk — check off completed chunks, add notes
  on decisions or scope changes, update the `Last updated` date.
- If a chunk reveals unexpected complexity, failing tests that suggest a design issue,
  or a conflict with the architecture docs, **stop and consult the user regardless of mode.**
- Do not parallelize unrelated work within the same phase — sequential focus reduces
  context-switching errors and keeps the user aligned on progress.

**No silent failures:**
- Every error path must produce observable output: a log message (WARNING/ERROR), an
  exception, or a return value the caller explicitly checks.
- Before marking a chunk complete, audit it for bare `return` statements, empty `except`
  blocks, and functions that swallow errors. If any exist, add logging or re-raise.
- Connection-heavy code (SQLite, Redis, HTTP) must use `try/finally` to prevent leaks.
- When skipping tests for a chunk, the minimum bar is: add a WARNING log on every
  failure path so silent breakage is impossible (see Step 5).

**Reuse `utils.py` for helpers:**
- Generic helper functions (parsing, conversion, HTTP retry, API key injection, etc.)
  belong in `utils.py`, not inline in the module that first needs them.
- Before writing a new helper, check `utils.py` for an existing one that already does
  what you need. Before writing a helper inline, ask: "will any other module ever need
  this?" If yes → `utils.py`.

**Tight mode:**
- After finishing each chunk, summarize what was built and present it for user review.
- Hard gate — do not start the next chunk until the user approves.

**Batch mode:**
- Build a logical group of related chunks (typically 2–4). Each chunk must be verified
  before moving to the next within the batch.
- After the batch is complete, summarize the group and present it for user review.
- Hard gate — do not start the next batch until the user approves.

**Story mode:**
- Work through all chunks in the story autonomously, writing unit tests as you go.
- Present the completed story (with all unit test results) for user review after the
  last chunk. The user reviews once at story completion.
- Hard gate — do not start the next story until the user approves.

**After each chunk (or batch/story, depending on mode) is approved:**
Follow the `commit-writer` skill to audit staged changes and write a clean commit.
Every chunk gets its own commit with a story/chunk reference in the body.

### Step 5: Test What Matters

Not every chunk needs automated tests. But **every chunk must be explicitly evaluated**
for testing. The default is not "no tests" — the default is "run the framework and show
your reasoning." Present the evaluation in the story plan so the user can approve or
override the decision before building.

**Required: Test evaluation table per story.**

Before building, include a table like this in the story plan:

```
| Function/Path         | Discovery | Cost   | Changes? | Decision      | Reason                    |
|-----------------------|-----------|--------|----------|---------------|---------------------------|
| kelly_fraction()      | Days      | Money  | Rarely   | UNIT TEST     | Wrong sizing = lost money |
| _create_position()    | Immediate | Low    | Rarely   | No test (log) | Crashes visibly if wrong  |
| exit_strategy_assign  | Hours     | Medium | Rarely   | UNIT TEST     | Silent wrong exit config  |
```

If the evaluation says "no test," there must be a log or warning covering that path.
If the evaluation says "test," write it. Don't skip the evaluation itself — that's how
silent failures accumulate.

Apply the **three-question framework** to decide what to test:

**1. How fast will I know it's broken?**
- Immediately (crash, visible error, empty output) → skip the test, you'll see it.
- Hours or days later (wrong P&L, silent data gap, miscalculated sizing) → write the test.

**2. How expensive is the failure?**
- Lost money, corrupted data, silent blackout → test it.
- Wrong log format, cosmetic issue, verbose output → don't.

**3. How often does this code change?**
- Changes frequently → test to catch regressions.
- Write-once code (migrations, backfills, one-time scripts) → don't. The test outlives
  its usefulness.

**Where to test (boundaries where trust breaks down):**
- Math that affects money (Kelly sizing, edge computation, unit conversion)
- Silent failure paths (functions that return nothing instead of raising)
- Integration boundaries (your code ↔ external API, Redis, database)
- Unattended processes (schedulers, cron jobs, daemons)

**Where NOT to test:**
- Config lookups, getters, string formatting
- Code you can verify by running it once and looking at the output
- Framework behavior (testing that SQLite INSERT works)
- Mocking so heavily that you're testing the mock, not the logic

**Verification approaches (choose the lightest that works):**
- **Manual verify**: Run the system, query the output, eyeball it. Best for schema
  changes, wiring, config. Lowest overhead.
- **Smoke test**: One test that proves the critical path works end-to-end. Load the
  model, call predict, check output shape. Best for integration points.
- **Unit tests**: Targeted tests for math, silent failure paths, and edge cases.
  Best for sizing logic, budget enforcement, signal filtering.
- **E2e tests**: Full flow tests for completed stories. Best for verifying the system
  works as a whole after all chunks are integrated.

**When skipping tests, add observability instead:**

If a chunk has no automated tests, ask: "what could silently fail here?" For any
silent failure path, add a WARNING log. The log is the safety net when there's no test.

Apply this rule:
- **Gate/filter that blocks an action** (risk gate, budget cap, dedup) → log the
  rejection with the reason and values. If the gate silently doesn't fire when it
  should, the per-cycle summary will show zero rejections when you expect some.
- **Data pipeline step that can produce nothing** (Redis read, DB query, API call) →
  log when the result is empty. Silence = invisible failure.
- **State transition or mode switch** (dry/live, enabled/disabled) → log which path
  was taken on startup and on each decision. If the wrong path executes, the log
  reveals it immediately.

A chunk with no tests AND no observability logging is a silent failure waiting to happen.
The minimum bar: if you skip the test, add the log.

**Regression awareness:**
- Before marking a story done, run existing tests to confirm nothing is broken.
- If there are no existing tests, that's fine — don't create a test suite just to
  have one. Add tests when they meet the three-question bar above.

### Step 6: Reference and Update Architecture Docs

At every step, cross-reference the architecture documentation and existing system state.
After completing work, update the docs to reflect changes.

**Why:** Individual pieces that work in isolation can still break the system if they
conflict with the intended architecture, duplicate existing functionality, or introduce
incompatible patterns.

**Before building — read:**
- `docs/ARCHITECTURE.md` (or the current versioned file) for system design context.
- `TODO.md` for roadmap context and to confirm priorities.

**During building — check:**
- Does this change align with the documented architecture and data flow?
- Does it use the same patterns, naming conventions, and interfaces as the rest of the system?
- Are there existing utilities, configs, or modules that should be reused rather than rebuilt?
- Will this change require updates to other components downstream?

**After completing a story — update:**
- Update `docs/ARCHITECTURE.md` if the system's structure, data flow, components, or
  integration points changed.
- Update `TODO.md` to mark completed work and add any newly discovered tasks or debt.
- Update `docs/STORIES.md` to mark the story as `done`, confirm e2e and docs status.
- Treat doc updates as part of the definition of done — a story is not finished until
  the docs reflect the current state of the system.

If architecture documentation does not exist or is outdated, flag this to the user — it is
a risk that should be addressed before continuing.

### Step 7: PR, Merge, and Cleanup

After a story is complete (all chunks committed, e2e tests passing, docs updated),
bring the work to its conclusion.

**Open the PR:** Follow the `pr-writer` skill to run the collective audit and write
the PR description with What/Why/How, tech stack, risks, and testing summary.

**Pre-PR sync:** Follow the `git-workflow` skill to rebase the feature branch on
the latest base branch and verify all tests still pass after rebase.

**After PR approval and merge:** Follow the `git-workflow` skill to clean up the
feature branch (delete local and remote) and return to the base branch.

**If starting the next story immediately:** Create a new feature branch from the
freshly updated base branch. Do not reuse the old branch.

---

## When to Pause and Re-Scope

The workflow is not purely linear. Pause and loop back when:

- A chunk reveals that the user story was under-specified → return to Step 1.
- Clarification changes the scope or approach → return to Step 2.
- Testing exposes a design flaw → return to Step 3 to discuss before fixing.
- Architecture review shows a conflict → stop and resolve before continuing.

The goal is forward progress with course corrections, not rigid adherence to a plan that
no longer fits.

---

## Summary Checklist (Quick Reference)

Use this as a gate before and during any piece of work:

```
SETUP (Step 0)
[ ] git-workflow: fetch, sync, verify branch is current
[ ] git-workflow: feature branch created from correct base (new story)
[ ] Architecture docs, STORIES.md, and TODO.md read

PLANNING (Steps 1–3)
[ ] Operating mode selected (tight / batch / story)
[ ] User stories written with acceptance criteria
[ ] Error handling criteria included in every story (no silent failures)
[ ] Stories decomposed into small, ordered chunks
[ ] Clarifying questions asked and answered — plan approved by user
[ ] docs/STORIES.md created with all stories, chunks, and mode

BUILD (Step 4)
[ ] Building sequentially — review cadence follows the active mode
[ ] No silent failures: every error path logs WARNING/ERROR or raises
[ ] Helpers in utils.py (not inline) if reusable across modules
[ ] try/finally on all connection-heavy code (SQLite, Redis, HTTP)
[ ] commit-writer: audit and commit after each completed chunk
[ ] STORIES.md updated after each chunk/batch/story completion

VERIFY (Step 5)
[ ] Each chunk verified (test or manual, per three-question framework)
[ ] Audit for bare returns, empty excepts, swallowed errors
[ ] Existing tests still pass (regression check)

DOCS (Step 6)
[ ] Architecture docs, STORIES.md, and TODO.md updated to reflect completed work

SHIP (Step 7)
[ ] git-workflow: rebase on latest base branch, all tests pass after rebase
[ ] pr-writer: collective audit passed, PR description written
[ ] PR approved and merged
[ ] git-workflow: feature branch deleted, returned to base branch
[ ] Completed phase archived — STORIES.md cleared for next phase
```