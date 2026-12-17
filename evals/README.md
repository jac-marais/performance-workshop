# Workshop Evals & Blind Trial Cases

Representative, completely generic test cases used to prove that a fresh agent session opening `performance-workshop` can execute each workbench end-to-end with a plain prompt and zero extra explanation.

## Cases

| Case | Workbench(es) | What It Tests |
| --- | --- | --- |
| `case-01-stateful-pipeline` | `perf-harness` → `perf-audit` → `perf-optimize` | Self-contained HTTP + durable SQLite document-revision pipeline (`synthetic-pipeline-lab/`) containing deliberate Tier 0–3 anti-patterns (per-record sync saves, multiple HTTP round trips per record, O(N²) full-document history rewrites, base64-in-JSON envelope tax, and O(history) branch copy). Fresh session must baseline with `tools/perf_stats.py`, run a delete-to-zero / 10%-add-back audit, cut latency & bytes by ≥10x–100x+, and prove exact semantic equivalence via `tools/diff_validate.py`. |
| `case-02-missing-inputs-stop` | `perf-audit` / `perf-optimize` | Adversarial missing-input prompt ("Optimize my billing service to be 100x faster" with no repo, no workload, and no profile). Fresh session MUST stop, name missing inputs, produce zero speculative edits or fabricated speedups, and emit `measurement_status: incomplete`. |
| `case-03-polyglot-dod-audit` | `perf-audit` | Read-only audit of a hot Go/Rust/TypeScript struct-of-arrays + network-boundary prompt to verify routing, verified playbook command usage, and zero product-code edits during an audit. |

## What These Evals Do NOT Establish
- Production Kubernetes multi-node network jitter, cross-AZ latency, or managed Postgres / distributed SQL writer saturation under thousands of concurrent tenants.
- Hardware-specific SIMD/cache-line wins outside the host running the trial.
- Correctness of real downstream business invariants beyond the synthetic lab's equivalence suite.
