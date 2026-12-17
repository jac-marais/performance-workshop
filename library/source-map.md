# Source Map (Job-Oriented)

Look up references by the job you are performing. Full bibliographic records and IDs live in [`manifest.json`](manifest.json); verified claims and caveats live in [`../research/claims.md`](../research/claims.md).

## 1. Auditing Architecture & Finding 10x–10,000x Cuts (`perf-audit`)
- **Deletion-first triage:** `spacex-five-step-algorithm`, `mcsherry-cost`, `abseil-perf-hints` (updated 2025 latency numbers & algorithmic shifts).
- **Distributed & network boundary elimination:** `dean-barroso-tail-at-scale`, `k8s-linux-net-soci` (sidecar tax, CFS throttling, SOCI lazy pulls).
- **System bottleneck triage:** `gregg-systems-bpf` (USE method, On-CPU + Off-CPU flamegraphs), `thompson-lmax-tigerbeetle`.
- **Stateful persistence math:** `postgres-storage-pgx` (TOAST, COPY, HOT, durability), `zstd-compression-dict`.

## 2. Executing Concrete Optimizations (`perf-optimize`)
- **Data-Oriented Design & memory layout:** `kelley-dod-zig` (`MultiArrayList`, `enum(u32)` indices, tag packing), `acton-fabian-dod`, `drepper-cpumemory` (TLB, hugepages, hardware prefetch), `abseil-perf-hints`.
- **Go hot paths:** `go-runtime-perf` (`-gcflags="-m=2"`, BCE, `noscan` slices, `fieldalignment`, `benchstat`, `GOMEMLIMIT`, `sync.Pool` pitfalls, `unsafe.String` immutability).
- **Python hot paths & boundary deletion:** `python-perf-boundary` (`py-spy`, `scalene`, `memray`, `python -X perf`, Arrow C Data Interface, PyO3 batching).
- **Compression & serialization (apply last):** `zstd-compression-dict` (LZ4 vs. Zstd-1 Pareto, versioned `zstd --train` dictionaries, CRIME guardrail).
- **Polyglot reference cards (TS, Rust, C++, Java, C#):** `polyglot-perf-docs`.

## 3. Building Trustworthy Benchmarks & E2E Validators (`perf-harness`)
- **Avoiding coordinated omission & measurement bias:** `tene-coordinated-omission`, `berger-stabilizer-coz`, `k8s-linux-net-soci` (`vegeta`, `k6`, `ghz`, `oha`, `wrk2`).
- **Statistical comparison & differential correctness:** workshop tools [`../tools/perf_stats.py`](../tools/perf_stats.py) and [`../tools/diff_validate.py`](../tools/diff_validate.py).
