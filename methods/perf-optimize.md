# Method: Performance Optimize (`perf-optimize`)

The only workbench that edits target product code. Consumes one item from `local/<target>/ledger.md`, applies one causal cut at a time with a quick smoke measurement, and proves speedup + exact correctness on the existing `perf-harness` suite at sign-off.

## Step 0 — Baseline, Oracle & Ledger Gate
Verify all required inputs per [`.agents/skills/perf-optimize/SKILL.md`](../.agents/skills/perf-optimize/SKILL.md) (baseline artifact, correctness oracle, and target ledger item ID in `local/<target>/ledger.md`).
- Exception (`CON-01` cheap hygiene): obvious non-invasive library hygiene (e.g., pre-sizing slices `make([]T, 0, n)`, avoiding `SELECT *` on unused blobs, fixing unclosed `resp.Body`) does not require an invasive rewrite ledger, but still requires tests and before/after confirmation before claiming any speedup.

## Step 1 — Load Only the Matching Stack Playbook
Load the one playbook that matches the target stack. The stack-to-file map (Go, Python, K8s/Linux/Network/Stateful, and the polyglot cards) is in [`.agents/skills/perf-optimize/SKILL.md`](../.agents/skills/perf-optimize/SKILL.md).

## Step 2 — Execute One Causal Cut (Authoritative Rules)
Follow the ranked attack ladder in [`methods/perf-audit.md`](perf-audit.md) (Step 4). Never bundle unrelated cuts before measuring.

### Contract-Changing Cuts (Authoritative Definition)
Any cut that changes **durability, consistency, staleness, trust/security boundary, or data retention** (e.g., per-event → per-batch saves, async off-path flush, `synchronous_commit = off`, bypassing a service-mesh sidecar, shortening retention) is a **contract-changing cut** and MUST have all three before implementation:
1. Recorded owner sign-off in `local/<target>/ledger.md`,
2. A **default-off feature flag / config toggle** for safe rollout and rollback,
3. A **fault-injection test** proving behavior under crash/failure stays within the signed-off contract (e.g., 100 random `kill -9` cycles asserting restored state ∈ `{pre, post}` and acked-but-lost within window).

### Deletion Responsibility Ledger (Mandatory for Deleted Hops, Steps, or Flags)
A repository grep alone cannot catch external callers, cron jobs, or implicit proxy duties. Before deleting any service hop, proxy, middleware, step, or feature flag, fill out a **Deletion Responsibility Ledger**:
1. List every responsibility of the deleted component (authn/z, tenant scoping, rate limiting, payload size caps, schema validation, retries/timeouts/idempotency keys, audit logging, metrics, backpressure) and map each to either its **new home (`file:line`)** or a **named owner who explicitly retired it**.
2. Cite runtime caller evidence (logs/traces/metrics over a full business cycle) showing no unmigrated callers remain.
3. Include **negative-path cases** in the differential oracle (`401`/`403`/`413`/`422`/`429` must match baseline).
4. Name the **kill switch / rollback path**, plus run a repo-wide grep (including string literals and configs) for dead flags (Knight Capital guardrail).

## Step 3 — Smoke While Iterating, Prove at Sign-Off

### During Iteration: Quick Before/After Smoke
After each cut, run one before/after pair on the smallest representative workload and compare the outputs with `tools/diff_validate.py`. Keep the cut if it is clearly faster and equivalent; otherwise revert it. Tag smoke numbers `[SMOKE]` in the ledger and never report them as proven speedups. Do not run the full multi-run suite per cut: sign off once on the final candidate that contains every kept cut.

### At Sign-Off: Full Statistical Proof (Default)
Run the existing `perf-harness` suite (interleaved A/B from identical starting state, randomized A/B order per pair, warmup discarded):
- **Service / lifecycle / throughput runs:**
  ```bash
  python3 tools/perf_stats.py runs/baseline.json runs/candidate.json --gate promote --slo-json runs/slo.json
  ```
  For multi-stage sweeps (low-QPS, nominal, burst), pass `--stages runs/stages.json` so promotion requires `improved` on the target stage and zero `regressed` stages.
- **Go microbenchmarks:** Build both binaries (`go test -c`) and alternate them (`-test.count=1`, inside Docker if host binary authorization blocks local unsigned binaries), parse with `tools/make_artifact.py --adapter go-bench`, and cross-check with `benchstat` + `go tool pprof -top -diff_base=old.prof new.prof`. **Never report a microbench win as a service win without an E2E artifact.**
- Report **both** component speedup and E2E speedup (bounded by Amdahl's Law).

### At Sign-Off: Provisional Override (Slow Targets Only)
Use this only when the full repeat count does not fit an explicit time budget:
1. Record the benchmark time budget in the ledger before the sign-off runs, and measure the wall minutes for one baseline + candidate repeat (including resets and all stages).
2. Run every repeat the budget affords (at least one), interleaved as above, then pass both numbers:
   ```bash
   python3 tools/perf_stats.py runs/baseline.json runs/candidate.json --gate promote \
     --provisional-time-budget-minutes 120 --measured-minutes-per-repeat 40
   ```
3. Label the result **provisional** wherever the speedup is reported, with the time budget and repeat count. The tool emits `measurement_status: provisional`, `verdict: provisional_improved`, and a `provisional_signoff` record. A later full proof replaces the label.

The override waives only the repeat count, the p-value, and a conclusive tail CI. The tool refuses it when the full repeats fit the budget, and still blocks early stopping, unpaired or un-warmed runs, relaxed thresholds, and any error, counter, SLO, or tail regression. Step 4 applies in full.

## Step 4 — Mandatory Differential Correctness & Invariant Proof
1. **Frozen A/A equivalence:** Run `tools/diff_validate.py` with the `--rules` file frozen from baseline A/A noise (justify any rule added after an A/B diff per path), covering every mandatory oracle case in [`methods/perf-harness.md`](perf-harness.md) (Step 4).
2. **Codec / format migrations:** For compression or binary rewrites, validate round-trip parity (`--decompress-baseline` / `--decompress-candidate`, or pre-decompress + `--mode bytes`) and verify a **readers-first rollout matrix** (old reader × new data / new reader × old data, plus historical dictionary ID reads).
3. **Concurrency, fencing & memory bounds:** Test concurrent overlapping writers against optimistic/fenced updates (assert stale writer rejected); test `unsafe` string views for non-mutation; verify bounded pool/cache memory under real container limits.

## Step 5 — Update Ledger, Re-Profile & Grade
1. Update `local/<target>/ledger.md` with the cut's status (`smoke_kept | promoted | promoted_provisional | rejected | reverted`) and artifacts. A `promoted_provisional` row also records the time budget and repeat count.
2. **Re-profile after each kept cut** — if Amdahl's Law shifted the dominant bottleneck away from the remaining ledger items, return to `perf-audit` to re-rank before starting the next cut.
3. At sign-off, fill [`templates/optimization-report.md`](../templates/optimization-report.md) and pass [`scorecards/perf-run.md`](../scorecards/perf-run.md) with zero critical failures.
