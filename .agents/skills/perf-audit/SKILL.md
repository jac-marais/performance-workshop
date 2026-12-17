---
name: perf-audit
description: Read-only architecture audit and profiling workbench. Counts operations, builds an E2E wall-time waterfall + physical floor, applies the 10%-Add-Back Deletion Protocol, and outputs a ranked bottleneck ledger at local/<target>/ledger.md. Edits no product code.
---

# Performance Audit (`perf-audit`)

Execute [`methods/perf-audit.md`](../../../methods/perf-audit.md) using [`templates/audit-report.md`](../../../templates/audit-report.md) and grade against applicable criteria in [`scorecards/perf-run.md`](../../../scorecards/perf-run.md).

## Trigger
- "Audit this service/repo/endpoint for extreme performance"
- "Where is all the latency/CPU/memory going?"
- "How do we make this 100x–10,000x faster?"
- "Should we add compression / caching / more replicas here?"

## Required Inputs (Authoritative Stop Rule)
You MUST have **target source code (or manifests/schema)** AND at least one of:
1. Concrete workload characteristics (payload sizes, iteration/step counts, arrival rates, target SLO), OR
2. Real baseline profile, trace, or `perf-harness` artifact.

If target code is inaccessible or neither workload nor profile exists, **STOP before producing a speculative cut plan**: name the missing input, output only the exact measurement commands needed (routing to `perf-harness`), and set `measurement_status: incomplete`.

## Non-Negotiable Rules
1. **Deletion first:** Run the 10%-Add-Back Deletion Protocol before tuning any surviving layer ([`methods/perf-audit.md`](../../../methods/perf-audit.md) Step 1).
2. **Waterfall, floor, Amdahl:** Build the E2E waterfall and physical floor, and bound every candidate by Amdahl's Law (Steps 2 and 4; scorecard CF-6).
3. **Count before bytes; separate walls:** Count RTTs, DB queries/commits, asymptotic bytes, and working-copy RSS (Step 2.3). Never conflate persistent-store writer walls with worker container memory walls (Step 3.1).
4. **Output one concrete ledger:** Write `local/<target>/ledger.md` with invariant risks and first measurement commands (Step 5). Edit zero target product code.
