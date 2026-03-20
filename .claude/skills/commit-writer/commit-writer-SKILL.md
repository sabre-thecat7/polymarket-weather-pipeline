---
name: commit-writer
description: >
  Enforces clean, audited git commits with concise conventional commit messages. Trigger
  this skill whenever Claude is about to commit code — after completing a chunk, feature,
  or any unit of work. Also trigger when the user says "commit this", "save progress",
  "let's commit", or when the dev-workflow skill completes a chunk. This skill ensures
  every commit is audited for quality before it enters the git history, and that the commit
  message clearly describes what changed without being verbose. Use this skill even for
  small changes — sloppy commits compound into an unreadable history.
---

# Commit Writer

A discipline for writing clean, audited git commits. Every commit should be a meaningful,
self-contained snapshot of progress. The git history is documentation — treat it that way.

## Core Principle

A good commit message lets someone scanning `git log --oneline` understand what changed
and why in under 10 seconds. Commits are written for future readers (including future you),
not for the moment.

---

## When to Commit

Commit after each completed chunk or feature — not after every file save, and not in a
single massive commit at the end of a story. Each commit should represent one logical
unit of change.

**Commit when:**
- A chunk from `docs/STORIES.md` is complete and unit tests pass.
- A bug fix is complete and verified.
- Infrastructure or config changes are applied and validated.
- A refactor is complete and all existing tests still pass.

**Do not commit when:**
- Tests are failing (fix first, then commit).
- The change is half-finished and would leave the codebase in a broken state.
- Multiple unrelated changes are staged together (split them).

---

## Pre-Commit Audit

Before every commit, audit the staged changes. Do not skip this step — it catches
mistakes, debug artifacts, and unintended changes before they enter the history.

**Step 1: Inspect what's staged.**
Run these commands to understand the scope of the commit:
```bash
git diff --cached --name-only        # List all staged files
git diff --cached --stat             # Summary of changes per file
git diff --cached                    # Full diff of all staged changes
```

Review the output before proceeding to the checklist.

**Step 2: Verify `.gitignore` coverage.**
If the staged files include anything that looks like a build artifact, IDE config,
or environment file, check whether `.gitignore` is properly configured. Fix the
`.gitignore` first — that prevents the problem at the root, not just for this commit.

**Step 3: Run through the checklist.**

```
[ ] Review all staged files — are there any files that shouldn't be committed?
[ ] .gitignore covers build artifacts, IDE configs, env files, and OS files
[ ] No debug code left behind (print statements, console.log, commented-out blocks)
[ ] No hardcoded secrets, API keys, tokens, or credentials
[ ] No unrelated changes mixed in — every staged file belongs to this commit's purpose
[ ] No temporary files, build artifacts, or IDE config files
[ ] Imports are clean — no unused imports added
[ ] New dependencies are intentional and documented (requirements.txt, package.json, etc.)
[ ] Tests pass for the changed code
[ ] File formatting is consistent with the project (no stray whitespace, encoding issues)
```

**If the audit finds issues:** Fix them before committing. Do not commit with a "will
fix later" note — that fix rarely happens.

---

## Commit Message Format

Use Conventional Commits style. Messages should be concise and generalized — describe
*what* the change accomplishes at a functional level, not a line-by-line inventory.

**Format:**
```
<type>(<scope>): <description>

[optional body]

[optional footer(s)]
```

**Type** — what kind of change:
- `feat` — new feature or capability
- `fix` — bug fix
- `refactor` — restructuring without behavior change
- `test` — adding or updating tests
- `docs` — documentation changes
- `chore` — maintenance, dependencies, config
- `perf` — performance improvement
- `ci` — CI/CD pipeline changes

**Breaking changes** — use `!` after the type/scope to flag breaking changes:
```
feat(api)!: change authentication endpoint response format

BREAKING CHANGE: /auth/token now returns { access_token, expires_in }
instead of { token, expiry }. All API clients must update.
```
Breaking changes are the most important thing to communicate in a commit. Always
include a `BREAKING CHANGE:` footer explaining what broke and what consumers need
to update. This applies regardless of commit type — a refactor or fix can also break
existing contracts.

**Scope** — what area of the codebase (optional but encouraged):
- Use the module, component, or system name (e.g., `collector`, `api`, `auth`, `db`)
- Keep it short — one word when possible

**Description** — what changed (imperative mood, lowercase, no period):
- Generalize the change into its functional purpose
- Keep under 72 characters
- Use imperative mood: "add", "fix", "remove", "update" — not "added", "fixes", "removed"

**Body** — include a body for traceability and context:
- Always reference the chunk and story ID from `docs/STORIES.md` for traceability:
  `Story 3, Chunk 2: Email alerts on threshold breach`
- If the *why* isn't obvious from the description, add one to two lines of motivation
  or context — not implementation details.
- Reference related issues, tickets, or upstream dependencies if applicable.
- Keep the body concise — three lines max beyond the story reference.

### Examples

**Good commits — concise and functional:**
```
feat(collector): add Chicago station config and data pipeline

Story 2, Chunk 1: Multi-city expansion

fix(scheduler): correct timezone offset in D-1 trigger window

Story 1, Chunk 3: Scheduler reliability
Off-by-one in UTC→ET conversion caused D-1 checks to fire at 08:30 instead of 09:30.

refactor(db): normalize calibration state into per-city table

Story 2, Chunk 2: Multi-city expansion

test(breach-detection): add edge cases for threshold boundary

Story 3, Chunk 4: Email alerts on threshold breach

chore(deps): upgrade httpx to 0.27 for connection pool fix

docs(architecture): update data flow diagram for multi-city support

Story 2: Multi-city expansion — story complete
```

**Bad commits — too specific, too vague, or noisy:**
```
# Too vague
fix: fix stuff
update: changes

# Too specific / line-by-line inventory
feat: add chicago_config dict on line 42 of cities.py and update
      the for loop in collector.py lines 89-102 to iterate over
      the new config and also add a try/except block

# Not imperative mood
feat(api): added the new endpoint for users

# Multiple unrelated changes
feat: add auth endpoint and fix database timeout and update readme
```

### Generalizing Commit Messages

The goal is to describe the *functional change*, not the mechanical edits.

**Think:** "If I read this in `git log` six months from now, what do I need to know?"

- Instead of "add try/except in fetch_data" → `fix(collector): handle API timeout gracefully`
- Instead of "update lines 30-50 in config.py" → `feat(config): add multi-city station mappings`
- Instead of "rename variables and move function" → `refactor(utils): consolidate date parsing logic`

---

## Multi-File Commits

When a chunk touches multiple files, the commit should still have one clear purpose.
If the staged changes serve different purposes, split them into separate commits.

**One commit, one purpose:**
```
feat(notifications): add email alert on threshold breach
  - adds breach detection logic (detector.py)
  - adds email template and send function (notifications.py)
  - adds threshold config schema (models.py)
  - adds unit tests for detection and sending
```

All four files serve the same purpose: the notification feature. One commit.

**Split when purposes diverge:**
```
# Commit 1
refactor(db): extract connection pooling into shared module

# Commit 2
feat(notifications): add email alert on threshold breach
```

The refactor and the feature are independent changes — separate commits.

---

## Integration with dev-workflow

When using the `dev-workflow` skill, the natural commit rhythm is:

- **One commit per completed chunk** (after unit tests pass and audit clears)
- **Additional commits for test and doc updates** when completing a story:
  - `test(story-name): add e2e tests for [story description]`
  - `docs: update architecture and stories for [completed story]`

Always include the story and chunk reference in the commit body for traceability.
This creates a direct link between the git history and `docs/STORIES.md`, making it
easy to trace any line of code back to the story that introduced it.
