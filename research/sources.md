# Domain Research Sources

All sources below are public technical references gathered and verified during domain research for `performance-workshop`.

## Verification Tags

- **[P]** Primary source read directly (paper, official documentation, compiler/runtime source, or tool README).
- **[S]** Secondary report, search snippet, or summary of a primary source. Claims relying solely on `[S]` are explicitly labeled and tracked in [`debt.md`](debt.md).
- **[I]** Arithmetic or first-principles derivation from verified premises.
- **[GAP]** Attempted, not obtained. Tracked in [`debt.md`](debt.md).

## Foundational Canon & Systems Performance

| ID | Source | Verification | Core Contribution |
| --- | --- | --- | --- |
| `SRC-01` | Andrew Kelley, *"Practical Data-Oriented Design"* (Handmade Seattle, YouTube `IroPQ150F6c` / Vimeo `649009599`) + Zig master `lib/std/zig/Ast.zig` & `lib/std/multi_array_list.zig` | `[P]` for Zig source; `[S]` for talk notes (`hisham.hm/2022/02/`, `andreashohmann.com/zig-struct-of-arrays/`) | Shrink dominant objects, 64-bit pointer → 32-bit typed index (`enum(u32)`), AoS → SoA (`MultiArrayList`), struct padding elimination, state encoding in tags / living-vs-dead array split, out-of-band sparse fields |
| `SRC-02` | Jeff Dean & Sanjay Ghemawat, *Performance Hints* (`https://abseil.io/fast/hints.html`, updated 2025-12-16) | `[P]` | Updated 2025 latency table, algorithmic class shifts (50x), deferred work (20x), flat/compound maps, indices over pointers, lock sharding (2x), no RPC inside locks, protobuf 20x/5x overhead warning, bulk APIs, out-of-line slow paths |
| `SRC-03` | SpaceX 5-Step Engineering Algorithm (Starbase / published summaries) | `[S]` | Strict ordering: (1) question/shrink requirements, (2) delete parts/steps until you must occasionally add back, (3) simplify/optimize only what survives, (4) accelerate cycle time, (5) automate last |
| `SRC-04` | Mike Acton, *"Data-Oriented Design and C++"* (CppCon 2014) & Richard Fabian, *Data-Oriented Design* (`https://dataorienteddesign.com/dodbook`) | `[P]`/`[S]` | Programs transform data; design around data access patterns and cache lines, batch homogeneous transforms |
| `SRC-05` | Ulrich Drepper, *What Every Programmer Should Know About Memory* v1.0 (`https://akkadia.org/drepper/cpumemory.pdf`) | `[P]` | Cache hierarchy, TLB flush cost, 2 MB huge pages (`hugetlbfs`), hardware prefetcher rules (≥2 misses, cannot cross 4 kB page boundary, ~512B stride window), non-temporal stores |
| `SRC-06` | Jeffrey Dean & Luiz André Barroso, *"The Tail at Scale"* (CACM 56(2), Feb 2013, `https://www.barroso.org/publications/TheTailAtScale.pdf`) | `[P]` | Hedged requests (p95 delay trigger: p99.9 1,800 ms → 74 ms for +2% load), tied requests (-32% to -38% p99.9, <1% disk overhead), synchronized background maintenance |
| `SRC-07` | Denis Bakhvalov, *Performance Analysis and Tuning on Modern CPUs* (`https://easyperf.net/blog/2020/06/24/Draft-Of-Perf-Book`) | `[S]` | Top-Down Microarchitecture Analysis (TMA): frontend-bound, backend-bound, bad speculation, retiring |
| `SRC-08` | Brendan Gregg, *Systems Performance* (2nd ed.), *BPF Performance Tools*, USE Method (`https://www.brendangregg.com/usemethod.html`), Off-CPU FlameGraphs | `[P]`/`[S]` | USE method (Utilization, Saturation, Errors), On-CPU + Off-CPU FlameGraphs, bpftrace vs BCC observability split |
| `SRC-09` | Martin Thompson, *Mechanical Sympathy* & Martin Fowler, *"The LMAX Architecture"* (`https://www.martinfowler.com/articles/lmax.html`) | `[P]` | Single-writer principle, lock-free cache-resident ring buffers (6M orders/s business logic on 1 thread), false sharing elimination, batching |
| `SRC-10` | Gil Tene, *"How NOT to Measure Latency"* (QCon SF 2015) & HdrHistogram | `[S]` | Coordinated omission in closed-loop benchmarks; open-loop arrival scheduling; full percentile spectrum + misery metrics (timeouts, retries, errors) |
| `SRC-11` | Frank McSherry, Michael Isard, Derek Murray, *"Scalability! But at what COST?"* (HotOS 2015) | `[P]` | Single-threaded local execution beats distributed clusters when coordination overhead exceeds work |
| `SRC-12` | Russ Cox, *"Regular Expression Matching with a Trigram Index"* (`https://swtch.com/~rsc/regexp/regexp4.html`) | `[P]` | ~100x search speedup by pruning 36,972 candidate files to 25 before scanning |
| `SRC-13` | TigerBeetle Performance Concepts (`https://docs.tigerbeetle.com/concepts/performance/`) | `[P]` | Amortizing fixed per-op replication/syscall cost across batches (up to 8,190 transfers), single-core contention-free design + hot-account caveat |
| `SRC-14` | Geoff Langdale & Daniel Lemire, *"Parsing Gigabytes of JSON per Second"* (simdjson, arXiv:1902.08318) | `[P]` | >2 GB/s single-core JSON parsing with full validation using ≤1/4 instructions via SIMD structural indexing |
| `SRC-15` | Neil Gunther, *Universal Scalability Law* (`https://arxiv.org/pdf/0808.1431`) | `[S]` | Contention (α) causes plateau; coherency (β) causes retrograde scaling (throughput drops as N rises) |
| `SRC-16` | Todd Mytkowicz et al. (ASPLOS 2009) & Charlie Curtsinger / Emery Berger, *Stabilizer* (ASPLOS 2013) & *Coz* (SOSP 2015) | `[S]` | Link-order/layout measurement bias (1–7% false signal); causal profiling via virtual speedups |
| `SRC-17` | Andrew Gallant (BurntSushi), *"ripgrep is faster than {grep, ag, ...}"* (`https://blog.burntsushi.net/ripgrep/`) | `[P]` | Disconfirming evidence: `mmap` ran ~4.8x slower than `read` on many-file search |
| `SRC-17b` | Casey Muratori, *Performance-Aware Programming / Repetition Testing* (`https://computerenhance.com/p/repetition-testing`) | `[P]` | Minimum-time repetition testing for isolating single-core CPU kernel bounds (paired with percentile spectra for production I/O) |

## Stack, Storage, Network & Polyglot References

| ID | Source | Verification | Core Contribution |
| --- | --- | --- | --- |
| `SRC-18` | Go Official Docs: `gc-guide`, `pkg.go.dev/unsafe`, `pkg.go.dev/sync`, `x/perf/cmd/benchstat`, `fieldalignment`, `checkbce.go`, `encoding/json/jsontext/pools.go`, golang/go#23199 | `[P]`/`[S]` | Escape analysis (`-m=2`), BCE (`check_bce`), `noscan` GC spans, `GOMEMLIMIT`, `sync.Pool` poisoning & 64 KiB cap, `unsafe.String` immutability contract |
| `SRC-19` | Python Official Docs (`3.12+/3.14` perf trampoline, free-threading) + `py-spy`, `scalene`, `memray` READMEs + Apache Arrow C Data Interface (`CDataInterface.html`) | `[P]` | Exact profiler flags, sampling vs tracing caveats, zero-copy cross-runtime Arrow C Data Interface, PyO3 batch-once crossings |
| `SRC-20` | PostgreSQL Current Docs (`storage-toast.html`, `storage-hot.html`, `populate.html`, `runtime-config-wal.html`, `sql-createtable.html`, `Fsync_Errors` / LWN 752063) + `pgx/v5` docs | `[P]`/`[S]` | `TOAST_TUPLE_THRESHOLD` (2 kB) / `STORAGE EXTERNAL` vs `EXTENDED`, `COPY` / `pgx.CopyFrom`, HOT updates & `fillfactor`, `synchronous_commit = off` vs `fsync = off` corruption risk |
| `SRC-21` | Facebook `zstd` README, `zstd.1.md`, `lib/zdict.h`, Zstd format spec + CVE-2012-4929 (CRIME) | `[P]`/`[S]` | Silesia compression Pareto (LZ4 vs Zstd-1 vs zlib), dictionary training (`>100` samples, 128 KiB cap, mandatory dict ID versioning), CRIME secret-leakage prohibition |
| `SRC-22` | Linux Kernel `sched-bwc.html`, `cgroup-v2.html`, `io_uring(7)`, Kubernetes `node-resource-managers`, Istio Perf Docs, AWS SOCI Paper, Grab Lazy-Pull Blog (2026), CRIU `lazy-pages` | `[P]`/`[S]` | 100 ms CFS quota throttling, Guaranteed + static CPU Manager + single-NUMA Topology Manager, Istio sidecar (~0.20 vCPU/1k rps) vs ztunnel (~0.06 vCPU), SOCI 7x cold-start (<80% access density), CRIU `userfaultfd` lazy restore |
| `SRC-23` | Open-Loop Load Generators: `k6` (`constant-arrival-rate`), `vegeta`, `ghz`, `oha`, `wrk2` READMEs | `[P]` | Verified open-loop flags avoiding coordinated omission (contrasted with closed-loop `hey`/`wrk`) |
| `SRC-24` | Polyglot Primary Docs: Node CLI & V8 Elements Kinds (`v8.dev/blog/elements-kinds`), Bun Benchmarking, `cargo-flamegraph`, Rust Perf Book / `criterion` / `divan` / `dhat` / `rkyv`, `perf-stat` / `google/benchmark` / `pahole` / LLVM Vectorizers, `async-profiler` / JFR / JMH / JEP 454, BenchmarkDotNet / `dotnet-trace` / .NET Spans & Pipelines | `[P]`/`[S]` | Verified commands, low-level DoD levers, and measurement traps across TS, Rust, C++, Java, and C# |
| `SRC-25` | Production Failure Postmortems: SEC Press Release 2013-222 (Knight Capital), Marc Brooker / Microsoft Nagle + Delayed ACK, Kafka `linger.ms` guides | `[S]` | Deletion/flag-reuse deployment discipline, Nagle+Delayed-ACK 40–300 ms stalls, batching low-QPS tail latency regressions |
