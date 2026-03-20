---
name: git-workflow
description: >
  Enforces disciplined git branch management, sync hygiene, and merge workflow. Trigger
  this skill at the start of any new story or feature work, before the first commit in a
  session, when the user says "start a new branch", "let's branch off", "create a feature
  branch", "sync with main", "is my branch up to date", or when the dev-workflow skill
  begins a new story. Also trigger when merging, rebasing, or preparing to open a PR.
  This skill ensures work happens on the correct branch, branches stay current with
  upstream, and merges follow a clean, predictable flow. Use this skill even for quick
  fixes — working on the wrong branch or a stale branch causes painful rework.
---

# Git Workflow

A discipline for branch management, sync hygiene, and merge flow. Every piece of work
should happen on the right branch, from a clean and current starting point, with a
predictable path back to the main line.

## Core Principle

Branches are cheap. Mistakes on the wrong branch are expensive. Always verify where you
are and that you're current before starting work, and always follow a consistent flow
from branch creation through merge.

---

## Branch Strategy

### Detecting the Base Branch

Not every project uses the same branching model. Before creating a feature branch,
determine the correct base branch:

```bash
git fetch --all --prune
git branch -a
```

**Rules:**
- If `develop` (or `dev`) exists → branch from `develop`. This is the integration branch;
  `main` is reserved for releases.
- If only `main` exists → branch from `main`. The project uses trunk-based development
  or a simplified flow.
- If neither exists → flag to the user. The repo may be uninitialized or using a
  non-standard convention. Ask before proceeding.
- Always respect the project's existing convention. If there are other long-lived branches
  (e.g., `staging`, `release/*`), ask the user which to branch from if it's ambiguous.

### Feature Branch Naming

Create a feature branch for every story or unit of work. Never commit directly to
`main` or `develop`.

**Format:**
```
<type>/<short-description>
```

**Type** — matches the primary commit type for this work:
- `feat/` — new feature
- `fix/` — bug fix
- `refactor/` — restructuring
- `chore/` — maintenance, infrastructure
- `docs/` — documentation only

**Description** — kebab-case, concise, descriptive:
- Derived from the story title in `docs/STORIES.md`
- Keep under 50 characters total (type + description)

**Examples:**
```
feat/email-threshold-alerts
fix/scheduler-timezone-offset
refactor/multi-city-config
chore/upgrade-httpx
docs/architecture-v2
```

**Do not use:**
```
# Too vague
feat/updates
fix/bug

# Too long
feat/add-email-notification-alerts-for-threshold-breaches-with-cooldown

# No type prefix
email-alerts
JIRA-1234
```

### Creating a Feature Branch

```bash
# 1. Ensure you're on the base branch and it's current
git checkout develop          # or main
git pull origin develop       # pull latest

# 2. Create and switch to the feature branch
git checkout -b feat/email-threshold-alerts

# 3. Verify
git branch                    # confirm you're on the new branch
git log --oneline -3          # confirm you branched from the right point
```

---

## Sync Hygiene

Stale branches cause merge conflicts, failed tests, and wasted time. Keep branches
current throughout the development process.

### Session Start Checklist

Run this at the start of every working session — before writing any code, before
making any commits, and before any other git operations:

```bash
# 1. Fetch all remote changes and prune deleted branches
git fetch --all --prune

# 2. Check current branch
git branch

# 3. Check if your branch is behind the base branch
git log HEAD..origin/develop --oneline    # or origin/main
```

**If your branch is behind:**
```bash
# Rebase your work on top of the latest base branch
git rebase origin/develop                 # or origin/main

# If conflicts arise, resolve them file by file:
# - Edit the conflicted files
# - git add <resolved-file>
# - git rebase --continue
# If the conflicts are too complex, abort and consult the user:
# - git rebase --abort
```

**When to sync:**
- At the start of every working session (mandatory).
- Before opening a PR (mandatory).
- After the base branch receives significant changes (e.g., another PR was merged).
- If your branch has been idle for more than a day.

### Staleness Check

Before any major operation (committing, opening a PR, merging), verify freshness:

```bash
# How far ahead/behind is your branch?
git rev-list --left-right --count origin/develop...HEAD
# Output: <behind>\t<ahead>
# If <behind> > 0, sync before proceeding
```

---

## Workflow: Branch → Build → Commit → PR → Merge

This is the full lifecycle for a story. Each step references the skill responsible
for that phase.

### 1. Branch (this skill)

At the start of a new story from `dev-workflow`:

```bash
git fetch --all --prune
git checkout develop && git pull origin develop
git checkout -b feat/story-name-here
```

### 2. Build (dev-workflow skill)

Work through the story's chunks following the `dev-workflow` process.

### 3. Commit (commit-writer skill)

After each chunk, the `commit-writer` skill handles audit and commit.
All commits land on the feature branch.

### 4. Pre-PR Sync (this skill)

Before opening a PR, ensure the branch is current:

```bash
git fetch --all --prune
git rebase origin/develop           # or origin/main

# Run all tests after rebase to confirm nothing broke
pytest                              # or project-specific test command

# Force push if needed (only on feature branches, never on shared branches)
git push origin feat/story-name-here --force-with-lease
```

`--force-with-lease` is safer than `--force` — it refuses to push if someone else
has pushed to the same branch, preventing accidental overwrites.

### 5. PR (pr-writer skill)

The `pr-writer` skill handles the collective audit and PR description.

### 6. Merge

After the PR is approved:

```bash
# Ensure branch is still current (someone may have merged to develop since PR opened)
git fetch --all --prune
git rebase origin/develop
pytest                              # re-run tests after rebase

# Merge via the PR interface (GitHub/GitLab) — prefer squash merge or rebase merge
# depending on project convention. If merging locally:
git checkout develop
git pull origin develop
git merge --no-ff feat/story-name-here    # --no-ff preserves merge commit for history
git push origin develop
```

### 7. Cleanup

After merge is complete:

```bash
# Delete the feature branch locally and remotely
git branch -d feat/story-name-here
git push origin --delete feat/story-name-here

# Return to base branch
git checkout develop
git pull origin develop
```

---

## Branch Rules

**Never commit directly to `main` or `develop`.** All work happens on feature branches.

**Never force push to shared branches** (`main`, `develop`, `staging`). Only force push
to your own feature branches, and only with `--force-with-lease`.

**One branch per story.** Do not reuse a feature branch for a different story after
merging. Create a fresh branch from the current base.

**Delete branches after merge.** Stale branches clutter the repo and cause confusion.
Clean up immediately after a successful merge.

**If multiple people work on the same branch** (rare, but it happens): coordinate
pushes, never force push, and use `git pull --rebase` to stay in sync.

---

## Handling Common Scenarios

### You started work on the wrong branch

```bash
# Stash your uncommitted changes
git stash

# Create or switch to the correct branch
git checkout -b feat/correct-branch    # or git checkout feat/correct-branch

# Apply your stashed changes
git stash pop
```

### You need to pull in a specific commit from another branch

```bash
# Cherry-pick a single commit
git cherry-pick <commit-hash>

# If it conflicts, resolve and continue
git cherry-pick --continue
```

### A PR was merged to develop and your branch needs it

```bash
git fetch --all --prune
git rebase origin/develop
# Resolve any conflicts, then continue working
```

### You need to undo the last commit (before pushing)

```bash
git reset --soft HEAD~1    # keeps changes staged
git reset HEAD~1           # keeps changes unstaged
git reset --hard HEAD~1    # discards changes entirely (dangerous)
```

---

## Integration with the Skill System

This skill is called by `dev-workflow` at specific points:

- **Story start:** Create a feature branch from the correct base (Step 1 above).
- **Session start:** Run the sync hygiene checklist before any work begins.
- **Pre-PR:** Sync the branch and verify freshness (Step 4 above).
- **Post-merge:** Clean up the branch and return to base (Step 7 above).

The `commit-writer` and `pr-writer` skills handle their respective phases; this
skill handles everything about *where* the work lives in the branch graph.