# Optimization Sign-Off Report

- **Ledger ID:** `<OPT-XX>` (`local/<target>/ledger.md`)
- **Tier:** `<Tier -1 | Tier 0 | Tier 1 | Tier 2 | Tier 3>`
- **Verdict:** `improved | provisional_improved | regressed | no_change | provisional_no_change | inconclusive`
- **Measurement Status:** `complete | provisional | incomplete` (`gates_relaxed: false`)
- **Provisional Terms (if provisional):** `<time budget (min), measured min per repeat, repeats run of strict count>`
- **Artifacts:** Baseline `runs/<base>.json` vs. Candidate `runs/<cand>.json` (component + E2E)

## 1. Causal Change Implemented
- **What changed:** `<single focused deletion or transformation>`
- **Why the profile pointed here:** `<flamegraph/counter/waterfall evidence>`
- **Contract-changing cut?** `<no | yes — owner sign-off ref, default-off flag name, fault-injection result>`

## 2. Deletion Responsibility Ledger (Required if Any Hop, Step, or Flag Was Deleted)

| Deleted Responsibility | New Home (`file:line`) or Named Owner Who Retired It | Runtime Caller Evidence | Negative-Path Oracle Case | Kill Switch |
| --- | --- | --- | --- | --- |
| `<e.g., authn/z, size cap, rate limit>` | | | `<401/403/413/422/429>` | |

## 3. Same-Harness Statistical Proof (`tools/perf_stats.py --gate promote`)
- **Component speedup:** `<p50 + tail CI>`
- **E2E speedup (bounded by Amdahl):** `<from E2E artifact>`
- `<paste markdown output from tools/perf_stats.py (including all attempts & multi-stage sweep)>`

## 4. Correctness & Safety Validation (`tools/diff_validate.py` + Invariants)
- **A/A-frozen `--rules` diff:** `<command, compared_leaf_count, record_count, equivalent: true>`
- **Save → reload → dump & negative-path checks:** `<results>`
- **Concurrency/fencing & crash-injection checks:** `<results>`
- **Deferred-work cycles & backlog drain (if applicable):** `<cycles >= 3, backlog_end <= backlog_start>`

## 5. Re-Profile Shift & Next Bottleneck
- **New dominant bottleneck after this cut:** `<re-run perf-audit if top item shifted>`

## 6. What This Run Does NOT Establish
- `<explicit limits of tested dataset size, history depth, arrival rates, hardware, or failure modes>`
