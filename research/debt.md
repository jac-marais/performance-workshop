# Research Debt & Known Gaps

Explicitly tracked gaps so no agent treats unverified claims as settled facts. Consolidation passes and future optimization runs should close these with real primary measurements.

## High-Priority Gaps

1. **Andrew Kelley Handmade Seattle talk verbatim transcript (`IroPQ150F6c`):** YouTube blocked automated fetch ("Sign in to confirm you're not a bot"), `media.handmade-seattle.com` failed DNS resolution, and Vimeo had no caption track. Concrete Zig AST / `MultiArrayList` / `enum(u32)` index mechanics were verified directly against `ziglang/zig` master source, while talk-specific slide measurements and tagged-union payload splitting remain `[S]`/`[GAP]`.
   - *Close via:* Local caption export or user-supplied transcript, plus re-deriving AoS vs. SoA numbers on our own benchmark harness.
2. **Zstd dictionary vs. raw Zstd/LZ4 on 1–64 KB structured state blobs:** Format rules (`zstd.1.md`, `lib/zdict.h`) are verified `[P]`, but exact speedup/ratio numbers on small JSON/msgpack state payloads lack a primary benchmark.
   - *Close via:* Running `zstd --train` + `zstd -b1 -e3` directly on representative workload corpora inside `perf-harness`.
3. **Content-addressed deduplication (CAS) & structural-sharing benchmarks:** Asymptotic `O(N²)` vs. `O(N)` math is exact (`[I]`), but real storage/index overhead under high churn depends on chunk size and GC/compaction cost.
   - *Close via:* Measuring bytes/op, commits/op, and read amplification on the target store.
4. **Storage & snapshot I/O primary benchmarks:** `O_DIRECT` vs. page cache, `FICLONE` reflinks, overlayfs snapshot overhead, `io_uring` batched vs. sync I/O, and streaming compress-while-upload pipelines need primary numbers on the target cloud storage class (RWX network FS vs. local NVMe vs. object store).
5. **Go `pgx/v5` `SendBatch` pipelining & Go serializer benchmarks (`vtprotobuf` / `sonic` / `easyjson`):** No authoritative up-to-date primary benchmark was found; benchmark on the actual message types with `go test -bench . -benchmem -count=10` + `benchstat`.

## Medium-Priority Gaps (Tier 2 Polyglot & Tool Details)

6. **TypeScript / Node / Bun:** Verify `--trace-deopt` via `node --v8-options` on the target Node binary; test Bun's `--heap-prof` output format directly (official Bun docs contradict themselves between `.heapprofile` and `.heapsnapshot`).
7. **Rust:** Verify `Gungraun` (renamed from `iai-callgrind`) crate API and `cargo-pgo` subcommands against pinned versions before wiring into CI.
8. **Java:** Verify Generational ZGC defaults on JDK 23–25 (JEPs 474/490) and exact `asprof -e alloc` CLI flags on the installed `async-profiler` build; beware `JDK-8201516` with `-XX:+DebugNonSafepoints` on unpatched JDKs.
9. **C# / .NET:** Verify whether BenchmarkDotNet `[DisassemblyDiagnoser]` supports Linux/macOS on current .NET versions (official page still says Windows-only for .NET Core) and verify Dynamic PGO defaults against Microsoft Learn.
10. **Service Mesh Latency Percentiles:** Istio's official performance page reports sidecar/ztunnel CPU & RAM in text (`[P]`) while p50/p90/p99 latency resides in unreadable chart images. Measure with and without sidecar directly on the target cluster.
11. **PostgreSQL 19 Default TOAST Compression:** Verify whether PG19 ships `lz4` as default TOAST compression once final release notes publish; assume `pglz` on PG14–18.
