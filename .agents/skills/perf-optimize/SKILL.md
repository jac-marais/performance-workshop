---
name: perf-optimize
description: Code and config optimization workbench. The only workbench that edits target product code — consumes one item from local/<target>/ledger.md, applies one profile-guided Tier -1 through Tier 3 cut (core playbooks + polyglot cards), and proves speedup + equivalence on the existing perf-harness.
---

# Performance Optimize (`perf-optimize`)

Execute [`methods/perf-optimize.md`](../../../methods/perf-optimize.md) using [`templates/optimization-report.md`](../../../templates/optimization-report.md) and grade every sign-off against [`scorecards/perf-run.md`](../../../scorecards/perf-run.md).

## Trigger
- "Optimize this service, hot loop, storage layer, or data pipeline"
- "Apply Data-Oriented Design to this Go/Rust/C++/Python code"
- "Eliminate allocations, network hops, or DB write amplification here"
- "Execute ledger item OPT-XX and prove behavior is unchanged"

## Stack References (Load Only What Matches the Target)
- **Go Core Playbook:** [`references/go-playbook.md`](references/go-playbook.md)
- **Python Core Playbook:** [`references/python-playbook.md`](references/python-playbook.md)
- **Kubernetes, Linux, Network & Stateful Persistence Core Playbook:** [`references/k8s-network-state-playbook.md`](references/k8s-network-state-playbook.md)
- **Polyglot Reference Cards (TypeScript, Rust, C++, Java, C#):** [`references/polyglot-cards.md`](references/polyglot-cards.md)

## Required Inputs (Authoritative Stop Rule)
Before editing production code for any non-trivial optimization, you MUST have:
1. A reproducible **baseline artifact** on the target harness (built via `perf-harness`),
2. A **correctness oracle** (tests + A/A-frozen `tools/diff_validate.py` rules + invariants), AND
3. A target **ledger item ID** from `local/<target>/ledger.md` (produced by `perf-audit`).

If any is missing and cannot be satisfied in the current environment, **STOP before claiming any speedup**, name the missing prerequisite, and emit `measurement_status: incomplete`.

## Non-Negotiable Rules
1. **One causal cut per smoke measurement:** Follow the Amdahl-ranked ladder in [`methods/perf-audit.md`](../../../methods/perf-audit.md); re-profile after each cut and return to `perf-audit` if the top bottleneck shifted.
2. **Contract-changing cuts & deletions:** Follow the exact sign-off, default-off flag, fault-injection, and Deletion Responsibility Ledger rules in [`methods/perf-optimize.md`](../../../methods/perf-optimize.md) (Step 2).
3. **Smoke while iterating, prove at sign-off:** Sign off with `tools/perf_stats.py --gate promote` (`verdict: improved`, `gates_relaxed: false`), or label the result **provisional** when full repeats would blow the time budget ([`methods/perf-optimize.md`](../../../methods/perf-optimize.md) Step 3). `tools/diff_validate.py` + invariants are mandatory either way; never report a microbench win as a service win without an E2E artifact.
