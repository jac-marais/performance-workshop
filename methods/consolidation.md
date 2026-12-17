# Method: Workshop Consolidation Pass

This document is completely self-contained. Scheduled runs and consolidation passes follow these instructions directly without loading external skills.

## Setup Choices
- **Cadence:** **Weekly** by default (owner may switch to nightly during active optimization sprints; if a nightly schedule skips 5 consecutive days for lack of activity, revert to weekly and note it in the skip log).
- **Merge policy:** **PR-only.** Every consolidation pass opens a pull request and **never** merges it automatically.
- **Public repository warning:** This repository is **public and open-source**, even though consolidation reads private local evidence (`local/`, `runs/`, and session history). Every PR title, body, branch name, commit message, diff, and example pushed here is permanently world-readable.
- **Privacy terms:** Loaded from `<main-checkout>/local/privacy-terms.txt` via `tools/check_workshop.py --require-privacy-terms` (in addition to mandatory semantic de-identification below).
- **External actions:** None. The pass never posts comments, sends messages, creates accounts, or mutates external services.

## Signals to Review

| Signal Type | Where It Lives | What to Look For |
| --- | --- | --- |
| **Process signals** | Recent workshop threads (via chat history), `runs/` artifacts, and `local/` notes | Scripts or benchmark parsers written separately in 2+ runs; repeated profiling workarounds; missing CLI flags; dead-end commands; slow loops |
| **Outcome signals** | Owner corrections in threads, scorecard failures (`scorecards/perf-run.md`), rejected optimization PRs, post-merge regressions | Speedup claims rejected for noise/coordinated omission; subtle correctness bugs missed by `diff_validate.py`; missing stack pitfalls |
| **External / aging signals** | `research/debt.md`, `library/manifest.json`, and cached facts in `local/fact-cache.json` (`checked_date`, `recheck_date`) | Tool flags, runtime defaults (e.g., PG19 TOAST default, Python free-threading, ZGC JEPs, Go arena/regions), or debt items closed by real runs |

## Finding-to-Change Table

| Finding | Smallest Durable Change |
| --- | --- |
| Helper/parser/harness code written in ≥2 runs (or 1 clearly generic helper) | Promote to `tools/` with behavior tests in `tests/` (including a regression test for any bug replaced) and link from the owning method/skill |
| A fact looked up across multiple runs | Cache in `local/fact-cache.json` with `source`, `checked_date`, and `recheck_date` |
| A rule or command runs keep getting wrong | Update the single owning skill, method, reference playbook, or `AGENTS.md` |
| A confirmed failed optimization, false speedup, or correctness regression | Add a regression check/test in `tests/` and tighten `scorecards/perf-run.md` or the owning method |
| A research debt item resolved by a primary source or real measurement | Move the verified claim into `research/claims.md` and remove/update it in `research/debt.md` |
| An unverified preference or open disagreement | Record in `research/contradictions.md` or `memory/decisions.md` with a "Reopen when" condition |

## Trigger Steps (Scheduled Coordinator Run)
1. Determine the review period since the last completed report in `<main-checkout>/local/consolidation/`.
2. Skip if a report for this period already exists or a pass for this period is currently running (retry if a prior pass crashed without writing a report). Write a one-line skip note to `<main-checkout>/local/consolidation/skip.log`.
3. Inspect activity across: (a) workshop threads/sessions since the last pass (excluding consolidation threads themselves), (b) new artifacts in `runs/` or notes in `local/` (excluding `local/consolidation/`), and (c) due entries in `local/fact-cache.json` (`recheck_date <= today`).
   - If zero activity and zero due rechecks exist, log a one-line skip and stop (applying the 5-day idle nightly→weekly downgrade rule if nightly).
4. Otherwise, launch the consolidation pass in a new isolated worktree on branch `consolidation-performance-workshop-<YYYY-MM-DD>` cut from the default branch (reusing the existing branch/PR on retry). Pass absolute main-checkout paths for evidence (`local/`, `runs/`, `local/privacy-terms.txt`, `local/fact-cache.json`, `local/consolidation/`) because git-ignored files do not exist in a fresh worktree.
5. On completion, verify tests pass, the privacy scan passes, and the claims check passed, then leave the PR open for owner review.

## Pass Rules
- **Output:** One PR (or "no PR" with reason if only git-ignored caches changed) + a concise report at `<main-checkout>/local/consolidation/consolidation-<YYYY-MM-DD>.md` covering: items reviewed, repeated costs/outcomes (with counts), durable changes made, deferred items with reasons, and an honest estimate of time saved (never invent unmeasured speedups).
- **Scope:** Change only what the period's evidence justifies.
- **Safety:** Never touch files used by an active run; preserve historical run artifacts untouched.
- **Tests:** Run `uv run --with pytest pytest -q tests/` before pushing.
- **Public PR & De-identification Gate:** Before pushing or opening a PR, generalize every finding, example, endpoint/schema shape, and benchmark fixture so nothing traces back to a private target, internal architecture, incident figure, unreleased model codename, or private tool name. Then run `python3 tools/check_workshop.py --privacy-terms <main-checkout>/local/privacy-terms.txt --require-privacy-terms --scan-text <pr-title-and-body-file> --scan-git-commits main..HEAD` and verify zero matches before pushing.
- **Pre-Review Claims Check (Say Each Rule Once):** Before opening/updating the PR, manually inspect the PR description and every rule/claim touched in the diff for repeats or contradictions. Every rule must have one authoritative home and be linked from elsewhere.
- **Merging:** Never merge the PR.
