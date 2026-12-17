# Method: Performance Audit (`perf-audit`)

Read-only architecture audit and profiling procedure that surfaces **10x–10,000x structural cuts** before micro-optimizations. Produces the ranked bottleneck ledger at `local/<target>/ledger.md`.

## Step 0 — Preflight & Stop Rule
Check required inputs per [`.agents/skills/perf-audit/SKILL.md`](../.agents/skills/perf-audit/SKILL.md) (target code AND workload OR baseline profile).
- **Counted mode (code + workload, no baseline yet):** Produce a `[COUNTED]` provisional ledger plus an exact measurement plan, then hand off to `perf-harness` to capture the baseline before returning here to re-rank as `[MEASURED]`.
- **Privilege & read-only boundary:** Run live profilers (`py-spy`, `bpftrace`, `pprof`) against staging/local by default; production profiling requires explicit owner sign-off. If profiling requires code edits (e.g., wiring `fgprof` or `runtime.SetMutexProfileFraction`), hand off an instrumentation-only change to `perf-optimize`.

## Step 1 — Deletion-First Architecture: The 10%-Add-Back Deletion Protocol
Follow the 5-step deletion-first engineering algorithm popularized at SpaceX (see [`research/sources.md`](../research/sources.md), `SRC-03`) across every hot path and service boundary in strict order:
1. **Make requirements less dumb:** Challenge every latency SLO, consistency guarantee, synchronous hop, fine-grained durability rule, retention window, and per-call auth/audit lookup. Attach a named owner to every surviving constraint.
2. **Delete to zero (target adding ~10% back):** Do NOT ask "what can we trim?" Ask: **"What is the minimum physically necessary system to deliver the real user outcome?"** Strip out EVERY forwarding hop, gateway, sidecar, intermediate queue, redundant write, full-history rewrite, base64/JSON envelope, redundant index, cache layer, and scripting runtime boundary until only irreducible physics remains — then add back ONLY what concrete failure evidence or a named requirement owner proves indispensable. If you never have to add anything back, you were too timid.
3. **Simplify and optimize ONLY what survives Steps 1–2.**
4. **Accelerate cycle time:** Shrink the local/Docker edit → measure → diff loop before touching clusters.
5. **Automate last:** Add CI performance budgets only after the architecture stabilizes.

## Step 2 — E2E Wall-Time Waterfall, Physical Floor & Operation Accounting
Never optimize a component without bounding its share of end-to-end wall time (Amdahl's Law).

1. **Mandatory E2E Wall-Time Waterfall:**
   Produce `stage | wall ms p50/p99 | % of E2E | On/Off-CPU | evidence tag`. When a baseline artifact exists, rows MUST account for **≥ 80% of measured E2E wall time** (otherwise mark `measurement_status: incomplete` and profile Off-CPU waits first).
2. **Physical Floor & Gap Row:**
   Compute the theoretical hardware floor for the surviving minimal system (e.g., `1 RTT + 1 WAL flush + d bytes` using Abseil 2025 latency numbers below) and report `gap = measured / floor`, naming the concrete waste items that explain the gap.
3. **Operation & Growth Accounting (Per Logical Action):**
   - **Network round trips:** RPC/HTTP/gRPC calls per request, per batch item, and per bulk read/clone (raw same-DC RTT ~50 µs `[P]`; K8s pod-to-pod via mTLS sidecar ~0.2–1 ms `[I]`).
   - **Database queries & commits:** queries, commits, lock acquisitions, non-HOT updates, index writes.
   - **Asymptotic bytes written:** growing state `s₀ + k·d` rewritten full every step writes `N·s₀ + d·N(N+1)/2` (`O(N²)`) vs. delta log `s₀ + N·d` (`O(N)`).
   - **Working-copy multiplier:** peak resident memory / logical payload size.
   - **Lifecycle stages:** `accepted → scheduled → image_pull → runtime_start → ready → first_useful_byte`.

Reference latency hierarchy (Abseil *Performance Hints*, 2025 `[P]`):
- L1: `0.5 ns` | L2: `3 ns` | Branch mispredict: `5 ns` | Uncontended mutex: `15 ns` | RAM: `50 ns`
- Snappy 1 KB: `1 µs` | SSD 4 KB: `20 µs` | Same-DC RTT: `50 µs` | 1 MB RAM seq: `64 µs` | 1 MB 100 Gbps net: `100 µs` | 1 MB SSD: `1 ms` | Cross-continent RTT: `150 ms`

## Step 3 — Separate Scaling Walls & Run COST + USE Checks
1. **Separate distinct walls:** Persistent-store writer wall (CPU, WAL, row churn, autovacuum, table bloat) vs. worker container memory wall (serialization working copies, trace payload buffers, unbounded caches) vs. network/hop wall vs. cold-start/snapshot I/O wall.
2. **COST baseline check (`SRC-11`):** Compare distributed/multi-hop overhead against a single-core local execution estimate. If coordination costs >10x local work, deleting the coordination layer is the top cut.
3. **Brendan Gregg USE + On/Off-CPU split:** Check Utilization, Saturation, and Errors per resource and capture both On-CPU and Off-CPU/wall-clock profiles (`fgprof`, `py-spy --idle`, `go tool trace`, `bpftrace`).

## Step 4 — Profile-Guided Attack Ladder (Authoritative Home)
Order candidates by **Amdahl E2E share (`fraction_of_e2e`)**, breaking ties by lowest tier first (other workshop files link here instead of repeating this ladder):

- **Tier −1 — Free Config & Hardware Check:** Runtime upgrades (Python 3.11+, Go 1.25+ cgroup-aware `GOMAXPROCS`), cgroup-aware worker sizing (never raw `os.cpu_count()`), K8s CFS bandwidth limit fixes (remove `limits.cpu` or Guaranteed + static CPU/NUMA), `TCP_NODELAY` (non-Go sockets), K8s DNS `ndots:5` + NodeLocal DNSCache, cross-zone topology-aware routing, HTTP/gRPC connection pooling & `MaxIdleConnsPerHost`, `GOGC`+`GOMEMLIMIT`, Go `default.pgo`, buying local NVMe / right-sized hardware.
- **Tier 0 — Deletion, Network Collapse, Parallelism, Caching & Asymptotics:** Delete forwarding hops/proxies/sidecars, collapse N RPCs → 1 atomic save or multi-get, parallelize independent I/O (`errgroup`/`asyncio.gather`), cache/coalesce (`singleflight`)/precompute, replace `O(N²)` full snapshots with append-only delta logs + periodic compaction or CAS, move writes off-request-path (bounded staleness) or coarsen fine-grained persistence cadence to batch/commit boundaries (contract-changing!), O(1) snapshot branching, delete Python from hot data loops.
- **Tier 1 — Data-Oriented Design, Memory Layout & Query Plans:** Fix SQL query plans (`pg_stat_statements`, `EXPLAIN (ANALYZE, BUFFERS)`, covering indexes, keyset pagination, no `SELECT *` on TOASTed blobs), Postgres `COPY`/`CopyFrom`, time-partition `DETACH CONCURRENTLY` + `DROP TABLE`, autovacuum, HOT `fillfactor`, `STORAGE EXTERNAL`, `UNLOGGED` for rebuildable state; shrink dominant structs (`fieldalignment`/`pahole`), `*T` → typed `uint32` indices, AoS → SoA (when hot loops scan field subsets), `noscan` value slices, owned bump/slab buffers (`buf = buf[:0]`), zero-alloc framing, batch-once FFI/Arrow crossings.
- **Tier 2 — Concurrency, Tail Latency, Overload Control & Snapshot I/O:** Single-writer ring buffers, 16–64-way lock sharding, **zero RPC/I/O inside locks**, cache-line padding, p95-triggered hedged reads (≤5% extra load, idempotent only) + tied requests, overload control (bounded queues, deadline propagation, load shedding, Little's Law knee), SOCI lazy pulls (<80% access density), CRIU `pre-dump` / `--lazy-pages`.
- **Tier 3 — Codecs, Compression & Compiler Polish (Apply Last):** Before adding compression, remove any surviving envelope waste (e.g., base64-in-JSON if not already deleted in Tier 0); pick LZ4 vs. Zstd `-1` vs. versioned Zstd dictionary (`zstd --train`, embed dict ID, keep old dicts forever); check CRIME/double-compression safety; LTO/BOLT, BCE, SIMD vectorization remarks.

## Step 5 — Write the Ranked Bottleneck Ledger (`local/<target>/ledger.md`)
Write the audit using [`templates/audit-report.md`](../templates/audit-report.md) and maintain the ledger at `local/<target>/ledger.md` with exact columns:
`id | tier | evidence | fraction_of_e2e | amdahl_ceiling | contract_change | signoff_ref | deferred_work | invariant_risk | first_command | status`

Always end with **"What this audit does NOT establish"** and grade against applicable criteria in [`scorecards/perf-run.md`](../scorecards/perf-run.md).
