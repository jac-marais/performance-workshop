# Kubernetes, Linux, Network Boundaries & Stateful Persistence Core Playbook

In distributed cloud applications, **network boundaries, SQL query plans, persistence asymptotics, and scheduler/storage stalls routinely dominate CPU micro-kernels by 100x–10,000x.** Attack these layers first per [`methods/perf-audit.md`](../../../../methods/perf-audit.md) (Step 4).

---

## 1. Network-Boundary Deletion & Collapse

1. **Count round trips & shorten critical-path I/O before looking at payload bytes.**
   - Raw same-DC RTT is ~50 µs (`abseil-perf-hints`), while Kubernetes pod-to-pod hops through an mTLS sidecar commonly cost ~0.2–1 ms, plus per-request authz/policy DB lookups and serialization conversions.
   - **Collapse multi-call state protocols:** Replace multi-call read-modify-write sequences with **one atomic batched request** carrying all updates and a single fence check.
   - **Parallelize independent calls & coalesce duplicates:** Run independent reads concurrently (`errgroup`/`asyncio.gather`); deduplicate hot lookups via caching, precomputation, or `singleflight`.
   - **Kill N+1 reads & polling loops:** Replace per-item fetches (`2N+1` RTTs on list) with a single batched multi-get / paged descriptor query; replace poll loops with push/streaming notifications.
   - **Cache authz/config lookups per request/session:** Avoid hitting the primary database on every sub-call inside an already-authenticated request or workflow execution.
2. **Audit Kubernetes DNS, cross-zone hops & service-mesh sidecar tax:**
   - **DNS `ndots:5` storm:** Default K8s `ndots:5` forces external hostnames through multiple search-domain lookups — use trailing dots, tune `ndots`, and deploy **NodeLocal DNSCache**.
   - **Cross-zone hops:** Enable topology-aware routing so pod-to-pod calls stay in-zone instead of paying cross-AZ RTT and egress charges.
   - **Sidecar tax:** Istio baseline (`k8s-linux-net-soci`, per 1,000 rps, 1 KB payload): sidecar ~0.20 vCPU / 60 MB vs. ambient `ztunnel` ~0.06 vCPU / 12 MB (~3x lower CPU). Measure with and without the sidecar hop; changing mesh topology is a **contract-changing cut** requiring trust-boundary sign-off.
3. **TCP, HTTP/2, gRPC & Overload Control:**
   - **Kill Nagle + Delayed-ACK stalls (40–300 ms):** Set `TCP_NODELAY` on raw Python/C request-response sockets (Go sets `TCP_NODELAY` by default) or coalesce multi-part writes into one `writev`/buffer flush.
   - **Connection reuse & TLS:** Keep HTTP/gRPC pools warm with keepalive pings tuned below LB idle timeouts and TLS session resumption enabled.
   - **gRPC flow control:** Ensure HTTP/2 receive windows ≥ `bandwidth × RTT` (BDP); scale connection count rather than cranking `MaxConcurrentStreams` far above ~100 on one connection.
   - **Tail-latency hedging + overload control:** Trigger hedged reads after **p95 expected latency** (~5% extra load cap, idempotent reads only — `dean-barroso-tail-at-scale`). Pair hedging with **bounded queues, deadline propagation, and load shedding** tuned against the Little's Law utilization knee, so retries and hedges never trigger collapse.

---

## 2. Kubernetes & Linux Observability / Tuning

### A. Eliminate 100 ms CFS Bandwidth Throttling (Tier −1)
Linux CFS bandwidth control enforces `limits.cpu` in **100 ms periods** (`cpu.cfs_period_us=100000`, even under newer EEVDF schedulers). Bursty pods throttle even when averaging well below their CPU limit (`k8s-linux-net-soci`).
```promql
rate(container_cpu_cfs_throttled_periods_total[5m]) / rate(container_cpu_cfs_periods_total[5m])
```
- **Fixes:** Remove `limits.cpu` (keep accurate `requests.cpu`) on latency-critical services, OR use **Guaranteed QoS** (integer CPUs) + `cpuManagerPolicy: static` + `topologyManagerPolicy: single-numa-node` (verify kubelet disables CFS quota for exclusive CPUs).

### B. Linux Hardware Counters & eBPF Triage
```bash
perf stat -d -d -- ./target_bin   # IPC, L1/LLC misses, dTLB/iTLB, branch misses
bpftrace runqlat.bt               # CPU run-queue wait histogram (30–60s)
bpftrace biosnoop.bt              # Per-block-I/O latency by process
tcplife -L <port>                 # Per-TCP-session duration & bytes (BCC)
```

### C. Container Cold-Start & Image Pulls
- **SOCI lazy image pulls** (`k8s-linux-net-soci`): ~7x faster cold start (20 s → 2.5 s on a 1.3 GB Python image touching ~80 MB) when startup access density < ~80%; full parallel pull wins above 80%.
- Emit separate `sequential_lifecycle` artifacts per stage ([perf-harness Step 2.6](../../../../methods/perf-harness.md)). Warm pools are the Tier 0 deletion move.

---

## 3. Stateful Workflow & Append-Only Persistence Core Playbook (Concrete Mechanics)

Compression alone is the smallest lever (~2–3x on Silesia, ~5–10x on repetitive JSON). Structural cuts unlock **100x–10,000x**:

### A. Concrete Delta-Log + Compaction + Fenced-Save Pattern (Tier 0)
- **Schema (composite PK allows base + delta at the same `seq`; time-partitioned when retention drops old partitions):**
  ```sql
  CREATE TABLE state_entries (
    stream_id  TEXT NOT NULL,
    seq        BIGINT NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('base', 'delta')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    codec      TEXT NOT NULL,          -- 'identity' | 'lz4' | 'zstd'
    dict_id    INTEGER NOT NULL DEFAULT 0,
    payload    BYTEA NOT NULL,         -- ALTER COLUMN payload SET STORAGE EXTERNAL when app-compressed
    PRIMARY KEY (stream_id, seq, kind, created_at)
  ) PARTITION BY RANGE (created_at);   -- omit created_at from PK/partitioning if unpartitioned

  CREATE TABLE state_heads (
    stream_id   TEXT PRIMARY KEY,
    latest_seq  BIGINT NOT NULL,
    latest_base BIGINT NOT NULL,
    epoch       BIGINT NOT NULL
  );
  ```
- **Single-transaction fenced save (writer NEVER overwrites `latest_base`!):**
  1. On writer lease/takeover, increment `epoch`: `UPDATE state_heads SET epoch = epoch + 1 WHERE stream_id = $s RETURNING epoch, latest_seq`.
  2. Inside **one transaction**, `INSERT INTO state_entries (stream_id, seq, kind, ...) VALUES ($s, $new_seq, 'delta', ...)` AND run:
     ```sql
     UPDATE state_heads
        SET latest_seq = $new_seq
      WHERE stream_id = $stream_id AND latest_seq = $expected_seq AND epoch = $epoch;
     ```
  3. If `rows_affected == 0`, **ROLLBACK the transaction** (preventing orphaned uncommitted entries or `seq` collisions) and return a fencing conflict! Verify with a 2-writer concurrency test asserting the stale writer is rejected cleanly.
- **Compactor & bounded read path (zero head-clobber race):**
  - Only the compactor advances `latest_base` monotonically inside its own transaction after writing the `kind = 'base'` row at `$seq`:
    ```sql
    UPDATE state_heads
       SET latest_base = GREATEST(latest_base, $seq)
     WHERE stream_id = $stream_id;
    ```
  - Read path (1 head lookup + 1 bounded scan): load `(latest_seq, latest_base)` from `state_heads`, fetch the newest base row `(seq = latest_base AND kind = 'base' ORDER BY created_at DESC LIMIT 1)` (if missing due to concurrent prune, re-read `state_heads` once) plus deltas `(seq > latest_base AND seq <= latest_seq AND kind = 'delta') ORDER BY seq`, and replay onto the base. Derive compaction interval `K` from your p99 replay budget.
- **Safe pruning & partition retention (never drop a live stream's base!):**
  - Prune or detach old rows ONLY when `seq < state_heads.latest_base` **after** the compactor's `latest_base` update has committed (for time-partitioned tables, ensure live streams have a newer base in an active partition before detaching). Expire data by partition `DETACH`/`DROP`, not massive `DELETE`s:
    ```sql
    ALTER TABLE state_entries DETACH PARTITION state_entries_2026_10 CONCURRENTLY;
    DROP TABLE state_entries_2026_10;
    ```
- **Coarsen cadence / off-request-path flush (contract-changing!):** Per-event → per-batch saves or async group-commit flush need the three gates in [perf-optimize Step 2](../../../../methods/perf-optimize.md). The fault-injection test for it: `kill -9` the writer at random points 100 times, restart, and assert state ∈ `{pre, post}` with acked-but-lost inside the signed-off window.
- **O(1) snapshot branching:** Branch/clone a stream by writing ONE `kind = 'base'` snapshot row at `seq = 0` into the new `stream_id` instead of cloning `O(history)` ancestor rows.

### B. SQL Read-Path, Query Plans & Writer-Churn Hygiene (Tier 1)
- **Inspect real query plans first:** Sort `pg_stat_statements` by `total_exec_time` and run `EXPLAIN (ANALYZE, BUFFERS)` on the top queries.
- **Never `SELECT *` across TOASTed blob columns** on metadata, list, or head queries — project only needed columns and add a covering index (`INCLUDE (...)`) for "latest entry per stream".
- **Use keyset pagination** (`WHERE (stream_id, seq) > ($1, $2) ORDER BY stream_id, seq LIMIT N`) instead of `OFFSET`.
- **Writer hygiene:** Bulk-load with `COPY`/`pgx.CopyFrom`, drop redundant indexes, tune **autovacuum** on hot tables, use `UNLOGGED` for rebuildable ephemeral state, keep hot row updates eligible for **HOT updates** (`fillfactor`), offload large blobs (>1–2 MiB) to object storage, and set `STORAGE EXTERNAL` on app-compressed `BYTEA` columns (>2 kB `TOAST_TUPLE_THRESHOLD`; verify actual CPU savings, [CON-06](../../../../research/contradictions.md)). Never set `fsync = off` on durable state; cap both stored AND declared-uncompressed bytes to block zip-bomb OOMs.

### C. Safe Format Migration & Compression (Tier 3 — Apply Last)
- **Rollout order:** Deploy **readers first** (supporting old + new envelope/codec), then flip **writers** behind a flag, keeping a rollback window. Gate CI with a compatibility matrix: `(old reader × new data)` during dual-read and `(new reader × old data)` forever ([perf-optimize Step 4.2](../../../../methods/perf-optimize.md)).
- **Remove any remaining base64-in-JSON (+33%) before picking a compressor**, then choose on the Pareto frontier ([literature ratios: claims C-16](../../../../research/claims.md)): **LZ4** for CPU-bound paths, **Zstd `-1`** for wire/storage-bound paths, or versioned **Zstd dictionaries** (`zstd --train`, embedding `dict_id` and retaining old dicts forever). Never mix secrets + attacker-controlled bytes in one compressed stream (CRIME).

---

## 4. Live Container Checkpoint & Restore (CRIU)

1. **Write fewer pages BEFORE tuning storage throughput:**
   - Use incremental **`criu pre-dump`** to transfer dirty pages while the process stays live so final pause-and-dump only writes the delta.
   - Skip clean file-backed pages, and drop/free releasable heap and page cache before dumping.
2. **Measure real storage-class MB/s:** Compare shared network storage throughput/IOPS against local NVMe and streaming object-store multipart uploads (zero temp-file disk spill).
3. **Eliminate serial restore stalls:** Overlap pod provisioning and restore via warm pod pools and evaluate `criu restore --lazy-pages` (`userfaultfd`), measuring `stage_first_useful_byte` and verifying the paying path (first memory touches across pages) per the deferred-work harness rule.
4. **State-equivalence test:** Verify filesystem diff, process tree, env vars, cross-node restore (never same-node cache luck), and clean reconnection of dropped streams.
