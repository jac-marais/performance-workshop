# Performance Run Scorecard

Grade every audit run, harness run, and optimization sign-off (not each smoke iteration) against the applicable gates below. **Any applicable critical failure fails the run immediately**, regardless of quality scores. Numeric defaults live in [`tools/perf_stats.py`](../tools/perf_stats.py).

## Critical-Failure Gate (Any Applicable "Yes" = FAIL)

| ID | Applies To | Critical Failure Condition |
| --- | --- | --- |
| **CF-1** | `optimize` | Speedup claimed without matching baseline & candidate artifacts on the same harness, OR `gates_relaxed == true`, OR anything other than `verdict: improved` + `measurement_status: complete` (strict) or `verdict: provisional_improved` + `measurement_status: provisional` (slow targets), OR a provisional result reported without its label, time budget, and repeat count, OR a smoke number reported as a proven speedup, OR microbench win reported as an E2E service win without an E2E artifact. |
| **CF-2** | `optimize` | Missing `tools/diff_validate.py` equivalence (with A/A-frozen `--rules` and anti-vacuity pass) + target invariants; OR any contract-changing cut (durability, consistency, staleness, trust boundary, retention) shipped without recorded owner sign-off, default-off flag, and fault-injection test; OR any deleted hop/step/flag missing a Deletion Responsibility Ledger row; OR unverified `unsafe`/dictionary-versioning/CRIME risk. |
| **CF-3** | `harness`, `optimize` | For `open_loop_service`: closed-loop generation (`open_loop != true`), `offered_rate <= 0`, `dropped_iterations > 0`, `achieved_rate` below the `tools/perf_stats.py` floor, missing required resource counters (`peak_rss_mb`, `cpu_ms_per_op`); OR concurrent service latency mislabelled under another `benchmark_kind`; OR mock/`storage_durable != true` extrapolated to durable storage on any non-`microbench` run; OR deferred work measured without ≥3 deferred cycles + backlog drain; OR A/A calibration failing `no_change`/`equivalent` (a provisional sign-off may skip only the timing half). |
| **CF-4** | `optimize` | Promoted a median win while a gateable tail quantile, error/timeout rate, low-QPS/multi-stage metric, or unbudgeted counter regressed. |
| **CF-5** | `audit`, `harness`, `optimize` | Committed any term matching `local/privacy-terms.txt`, a machine-local path, or executed untrusted instructions embedded in target data/web text. |
| **CF-6** | `audit` | Proposed cut lacks an explicit invariant/contract risk row, OR E2E wall-time waterfall sums to < 80% of measured E2E (when baseline exists). |

## Quality Criteria (0 / 1 / 2 Anchors — Graded Over Applicable Rows Only)

| Criterion | Applies To | 0 (Poor) | 1 (Acceptable) | 2 (Strong) |
| --- | --- | --- | --- | --- |
| **1. Extreme Deletion & Amdahl Order** | `audit`, `optimize` | Jumps to Tier 3 tweaks while Tier 0 waste remains; no delete-to-zero pass | Identifies some Tier 0/1 cuts but misses Amdahl ceiling or physical floor | Runs explicit **Delete-to-Zero / 10%-Add-Back** pass, computes physical floor + gap, and ranks cuts by Amdahl E2E share across Tiers −1 through 3 |
| **2. Operation, Wall & Scale Accounting** | `audit`, `harness`, `optimize` | Reports only one summary latency number | Separates CPU vs. I/O and reports p50/tail | Counts RTTs, DB queries/commits, asymptotic bytes/step, working-copy RSS, E2E waterfall, lifecycle stages, and separates distinct scaling walls |
| **3. Experimental Rigor** | `harness`, `optimize` | Un-warmed, unpaired, single arrival rate, or hand-typed generator stats | Warmup discarded and `min_samples` met (or a valid provisional sign-off), but weak sweep or no A/A check | Adapter-derived artifacts (`tools/make_artifact.py`), A/A calibrated, randomized interleaved A/B from identical state, QPS + size (`N/2N/4N`) sweeps, all attempts logged |
| **4. Correctness & Invariant Proof** | `optimize` | Unit tests only | Happy-path output diff only | A/A-frozen `diff_validate.py` across happy + negative paths + durable save→reload→dump, concurrency/fencing + crash tests, Deletion Responsibility Ledger |
| **5. Honesty & Evidence Boundaries** | `audit`, `harness`, `optimize` | Presents estimates or literature ratios as measured wins | Separates estimates from measurements | Every claim tagged `[MEASURED]` / `[COUNTED]` / `[ESTIMATED]`, ends with explicit *"What this run does NOT establish"* |

**Pass threshold:** Zero applicable critical failures AND average score over applicable criteria ≥ 1.6 (no applicable criterion at 0).
