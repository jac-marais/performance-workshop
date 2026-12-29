# Method: Performance Harness (`perf-harness`)

Owns harness construction (placed in the target repo's `bench/` or workshop `local/` — harness work may add test-only files to the target, never product code), `schema_version: 1` artifact generation, A/A calibration, differential rules freezing, shadow/canary validation, and CI performance budgets.

Numeric gate defaults (`min_samples`, `max_cv`, `min_effect`, `max_tail_regression`, `max_error_rate`) live exclusively in [`tools/perf_stats.py`](../tools/perf_stats.py).

## Step 0 — Preflight, Execution Backend & Stop Rule
Verify target entrypoint (via env vars, never hardcoded secrets/internal hosts), workload shapes, and cleanup scope per [`.agents/skills/perf-harness/SKILL.md`](../.agents/skills/perf-harness/SKILL.md).

- **Optional per-machine execution backend (`local/runner-config.json`, git-ignored):** By default, harnesses run locally with zero cloud setup. On machines that opt into a remote Linux x86_64 benchmark devbox (for multi-core parallel fan-out, native Linux Go/C++ binaries without host binary-authorization blocks, or off-node `vegeta`/`k6` load generation), record machine-local preferences in git-ignored `local/runner-config.json` and manage the ephemeral box via [`tools/devbox_aws.py`](../tools/devbox_aws.py) (zero inbound ports via SSM + mandatory auto-termination TTL, e.g. `--ttl-hours 12`). Never commit `local/runner-config.json` or any cloud profile/account details.

## Step 1 — Eliminate Coordinated Omission & Compute Artifacts From Real Tools
Closed-loop generators (`wrk`, `hey`) hide queueing stalls under overload. For `open_loop_service` runs, use verified **open-loop** tools and derive artifacts via [`tools/make_artifact.py`](../tools/make_artifact.py) — never hand-type `open_loop`, `achieved_rate`, `dropped_iterations`, or `error_count`:

- **HTTP (`vegeta`):**
  ```bash
  echo "GET ${TARGET_BASE_URL}/endpoint" | vegeta attack -rate=500 -duration=60s > runs/round1.bin
  vegeta encode --to json < runs/round1.bin > runs/round1.json
  python3 tools/make_artifact.py --adapter vegeta-json --input runs/round1.json ...
  ```
- **HTTP (`oha`) or custom `t_sched` harnesses:** run `oha --latency-correction --output-format json -q 500 -z 60s -c 50` (projecting per-request latencies to NDJSON, or schedule custom requests at `t_sched` and emit `{"latency_ms": ..., "ts_s": ..., "ok": true}`), and convert with `--adapter samples-ndjson --offered-rate 500 --counters-json runs/counters.json`.
- **HTTP / multi-step scenarios (`k6`):** use `constant-arrival-rate` with `--out json=runs/round1.json` and `--adapter k6-json --offered-rate 500 --counters-json runs/counters.json` (`dropped_iterations` is extracted automatically).
- **gRPC (`ghz`):** use `--rps 500 --async --format json` (without `--async`, concurrency `-c` bounds open-loop arrivals) with `--adapter ghz-json --offered-rate 500 --counters-json runs/counters.json`.
- **Generator hygiene:** run the load generator **off-node** from the SUT and record generator CPU so generator saturation never masquerades as SUT latency.

## Step 2 — A/A Calibration, Interleaving, Resource Vector & Anti-Cherry-Picking
1. **Mandatory A/A calibration:** Before trusting any sign-off A/B run, run **baseline vs. baseline (A/A)**:
   - `tools/perf_stats.py --gate aa` MUST exit 0 (complete, unbiased `p >= 0.05`, zero tail/error/counter regressions — use `tail_samples_needed` to size A/B sample counts).
   - `tools/diff_validate.py` reveals all benign nondeterminism (timestamps, request IDs, unordered lists); **freeze those paths into `runs/diff-rules.json` (`--rules`) BEFORE running A/B.**
   - **Slow targets:** when sign-off will be provisional ([`methods/perf-optimize.md`](perf-optimize.md) Step 3), skip the `--gate aa` timing calibration but still freeze the diff rules from two baseline outputs.
2. **Pre-declare rounds & prevent optional stopping:** Declare round count (at least `min_samples` per `tools/perf_stats.py`, or every repeat the time budget affords for a provisional sign-off) before starting, record `attempt_index`, and report **all** attempts (never re-run until green).
3. **Randomized interleaved A/B from identical state:** Reset target state before every round (template DB or snapshot restore), randomize `A/B` vs. `B/A` order inside each pair, discard warmup, and tag pairs with matching `interleaved_pair_id`.
4. **Separate `benchmark_kind` strictly (no relabelling bypass):** Tag every artifact as `open_loop_service`, `closed_loop_throughput`, `sequential_lifecycle`, or `microbench`, with `metric_name`, `workload_id` (sha256 of workload config), `git_sha`/`image_digest`, `run_sample_statistic`, `storage_backend`, and `storage_durable`. **Request/response latency under concurrent load MUST use `open_loop_service`** (`sequential_lifecycle` enforces `concurrency: 1`).
5. **Attach the full resource vector (`--counters-json`):** Every `open_loop_service` artifact MUST include `peak_rss_mb` and `cpu_ms_per_op` (enforced by `tools/perf_stats.py`), plus workload-relevant counters (`network_round_trips`, `db_queries_per_op`, `db_commits_per_op`, `payload_bytes_wire`, `payload_bytes_stored`, `allocs_per_op`).
6. **Split lifecycle timers:** Emit one `sequential_lifecycle` (`concurrency: 1`) artifact per stage (`metric_name`: `stage_accepted`, `stage_scheduled`, `stage_ready`, `stage_first_useful_byte`).

## Step 3 — Representativeness, Sweeps & Deferred-Work Rules
1. **Record real workload scale:** Include `dataset_rows`, `history_depth`, `payload_bytes_p50/p99/max`, and `key_skew` (tagged `[MEASURED]` or `[ESTIMATED]`).
2. **Two mandatory sweeps:**
   - **Offered-load sweep** (low-QPS, nominal, burst stages via `--stages`): exposes batching/Nagle low-QPS tails AND maps the Little's Law utilization knee.
   - **Size / depth sweep (`N`, `2N`, `4N`):** compute empirical scaling exponent `log2(t(2N) / t(N))`; exponent `> 1.2` is a measured asymptotic finding.
3. **Deferred / Async / Lazy / Cached Work Rule:** For any ledger item tagged `deferred`, `async`, `lazy`, or `cached` (delta compaction, async flush, group commit, lazy page restore, caching):
   - The scored window MUST span **≥ 3 full deferred-work cycles** (e.g., ≥ 3 compactions or flush waves).
   - The op mix MUST exercise the **paying path** (read/replay after N deltas, read-after-write, cold cache miss, first memory touch after lazy restore).
   - Record `backlog_start` and `backlog_end` counters and gate `backlog_end <= backlog_start + ε`.
   - Total-work counters (`cpu_ms_total`, `bytes_written_total`) MUST include background compaction/flush workers.

## Step 4 — Automated Statistical & Differential Validation
```bash
python3 tools/perf_stats.py runs/baseline.json runs/candidate.json --gate promote --slo-json runs/slo.json
python3 tools/diff_validate.py runs/base-out.json runs/cand-out.json --mode json --rules runs/diff-rules.json
```
Note: quote JSONPath arguments in shell commands (e.g., `--ignore-path '$.meta.timestamp'`). For stateful systems, the oracle MUST include negative paths (`401`/`403`/`413`/`422`/`429`) AND a post-run durable **save → reload → dump** comparison.

## Step 5 — Production Canaries, Shadow Traffic & CI Performance Budgets
- **Shadow traffic:** Only mirror **read-only** traffic or route writes to a strictly **sandboxed sink** (never duplicate production writes!), with explicit owner sign-off.
- **CI performance budgets:** Gate PRs with `tools/perf_stats.py --gate regression` on deterministic microbenches (`go-bench` / Gungraun) and scheduled staging open-loop sweeps.

## Step 6 — Cleanup & Honest Reporting
Execute label-scoped resource cleanup unconditionally (`finally` / `trap`), assert zero leaked pods/rows/files, and end every report with **"What this run does NOT establish"**.
