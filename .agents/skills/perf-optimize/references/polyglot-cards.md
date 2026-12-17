# Polyglot Reference Cards

All five stacks follow the same ladder, gates, and correctness oracle as the core playbooks ([`methods/perf-audit.md`](../../../../methods/perf-audit.md) Step 4 and [`methods/perf-harness.md`](../../../../methods/perf-harness.md)). Commands below are verified from primary docs (`polyglot-perf-docs`); caveats and gaps are noted explicitly.

---

## 1. TypeScript / JavaScript (Node.js, V8, Bun)

### Profilers & Benchmarks
```bash
# Node.js built-in V8 CPU & allocation profilers (defaults: 1000 us / 524,288 bytes)
node --cpu-prof --cpu-prof-dir=runs/prof app.js
node --heap-prof --heap-prof-dir=runs/prof app.js
node --v8-options | grep -i deopt    # verify exact V8 deopt flags on your Node binary

# Bun CPU profiler (verify --heap-prof output format on your build; see research/debt.md #6)
bun --cpu-prof --cpu-prof-dir=runs/prof app.ts
```

### Concrete DoD & V8 Levers
- **Respect V8 Elements Kinds (one-way transitions, `v8.dev/blog/elements-kinds`):** Keep arrays packed and monomorphic (`PACKED_SMI_ELEMENTS`). Writing past array length (`arr[9] = 1`) permanently degrades to `HOLEY_ELEMENTS`; mixing floats degrades permanently to `DOUBLE` or `ELEMENTS`.
- **SoA with `TypedArray` / `ArrayBuffer` / `DataView`:** Store numeric hot columns in flat `Uint32Array`/`Float64Array` buffers instead of arrays of JS objects to slash GC scan cost and pointer chasing.
- **Monomorphic object shapes:** Initialize every property in the same order inside constructors/factories; never `delete` properties on hot objects.
- **Batch async boundaries:** Never `await` inside tight per-item loops (Promise allocation storms); batch work into one Promise or synchronous pass over contiguous buffers.
- **Traps:** Short runs profile JIT warmup and deopts rather than steady state; always discard warmup.

---

## 2. Rust

### Profilers & Benchmarks
```bash
# CPU flamegraph (release by default; set `[profile.bench] debug = true` in Cargo.toml)
cargo flamegraph --bench <name> -- --bench   # macOS uses xctrace; use `--root` (not sudo cargo)

# Statistical benchmarks & allocation counting
cargo bench                                  # criterion (stats) or divan (built-in AllocProfiler)
# Heap allocation breakdown via `dhat` crate (global allocator, `--features dhat-heap`, release + debug=1)
# Deterministic instruction-count CI gate: Gungraun (formerly iai-callgrind; requires Valgrind)

# Inspect exact struct sizes & padding (nightly)
RUSTFLAGS="-Z print-type-sizes" cargo +nightly build --release

# Final-stage PGO + BOLT (verify subcommands on your cargo-pgo version, research/debt.md #7; do not strip symbols for BOLT)
cargo pgo instr run && cargo pgo opt run
```

### Concrete DoD & Memory Levers
- **Flat indices & SoA:** Use `Vec<T>` arenas with typed `u32` newtype indices (`struct NodeId(u32)`) or parallel column `Vec`s instead of `Box`/`Rc`/`Arc` pointer graphs.
- **Zero-copy parsing & buffers:** `bytes::Bytes`/`BytesMut` for network framing; `rkyv` 0.8 (`rkyv::access` with default `bytecheck` validation) for zero-copy deserialization.
- **Layout control:** Rust reorders fields automatically for compact size; add `#[repr(C)]` only when FFI or cache-line layout requires fixed ordering.
- **Traps:** Instruction-count benchmarks (Gungraun/Valgrind) ignore DRAM latency and branch mispredicts — never treat instruction counts alone as proof of wall-clock speedup; always keep debug symbols in release profiles for readable flamegraphs.

---

## 3. C++

### Profilers & Benchmarks
```bash
# Hardware counters & sampling
perf stat -d -d -- ./target_bin
perf record -F 99 -g -o perf.data -- ./target_bin

# Struct padding & cache-line hole audit (DWARF debug info)
pahole -H 1 -P ./target_bin

# Auto-vectorization remarks (fix the exact blocking statement reported!)
g++   -O3 -fopt-info-vec-missed ...
clang++ -O3 -Rpass=loop-vectorize -Rpass-missed=loop-vectorize -Rpass-analysis=loop-vectorize ...

# Binary layout optimization (link with --emit-relocs; verify flags for your LLVM version)
perf2bolt -p perf.data -o perf.fdata ./target_bin
llvm-bolt ./target_bin -o ./target_bin.bolt -data=perf.fdata -reorder-blocks=ext-tsp -reorder-functions=hfsort -split-functions
```

### Concrete DoD & Memory Levers
- **Shrink & pack structs first (`pahole -H 1`):** Separate hot read-only, hot mutable, and cold fields; move rare data out-of-band; replace pointers with `uint32_t` indices into contiguous arenas (Abseil `SRC-02`).
- **Avoid `std::map` / node-based containers:** Use flat open-addressing hash maps (`absl::flat_hash_map`) and inlined small vectors (`absl::InlinedVector`) for small `sizeof(T)`.
- **Out-of-line slow paths:** Keep error/logging paths out of hot inlined functions to protect i-cache and branch predictors (`SRC-02`).
- **Prevent false sharing:** Separate per-thread hot counters onto distinct cache lines (`alignas(64)`).
- **Traps:** In `google/benchmark`, `benchmark::DoNotOptimize(x)` does NOT prevent the compiler from optimizing the inner expression — pair with `benchmark::ClobberMemory()` on written memory; link-order/layout bias can shift microbenchmarks 1–7% (Mytkowicz / Stabilizer `SRC-16`).

---

## 4. Java (JVM)

### Profilers & Benchmarks
```bash
# async-profiler: low-overhead CPU, allocation, lock, and wall-clock profiling (avoids safepoint bias)
asprof -d 30 -f flamegraph.html <PID>
asprof -e cpu,alloc --alloc 512k -f profile.jfr <PID>
asprof -e wall -d 30 -f wall.html <PID>

# JDK Flight Recorder (verify `:` vs `=` syntax on your JDK version)
java -XX:StartFlightRecording=duration=60s,filename=recording.jfr -jar app.jar
jcmd <PID> JFR.start name=perf maxage=5m

# JMH microbenchmarks (with GC & assembly attribution)
java -jar benchmarks.jar -prof gc -prof perfasm
```

### Concrete DoD & Memory Levers
- **Kill autoboxing & pointer-chasing graphs:** Replace `HashMap<Long, Integer>` and object-per-row structures with primitive array-backed collections (**Agrona**) or parallel primitive arrays (`long[]`, `int[]`).
- **Off-heap flat memory:** Use the finalized Foreign Function & Memory API (`MemorySegment`, `Arena` — JEP 454, JDK 22+) for contiguous zero-GC-scan byte layouts.
- **GC selection by latency vs. throughput:** Use Generational ZGC (sub-millisecond pauses independent of heap size; verify its defaults on your JDK, [debt #8](../../../../research/debt.md)) for latency-critical services; G1 for balanced throughput.
- **Traps:** Never discard benchmark outputs without returning them or passing to JMH `Blackhole` (dead-code elimination); check JDK patch level before enabling `-XX:+DebugNonSafepoints` (`JDK-8201516` wrong-attribution bug on older builds).

---

## 5. C# (.NET)

### Profilers & Benchmarks
```bash
# BenchmarkDotNet: ALWAYS run in Release with [MemoryDiagnoser] (no CLI --memory flag!)
dotnet run -c Release -- --filter "*HotBench*" --disasm   # verify --disasm OS support on non-Windows (research/debt.md #9)

# Live CPU traces (Speedscope) & runtime counters (same user + TMPDIR on Linux/macOS)
dotnet-trace collect -p <PID> --format Speedscope -o runs/trace.speedscope.json
dotnet-counters monitor -p <PID> --refresh-interval 1 --counters System.Runtime
```

### Concrete DoD & Memory Levers
- **Zero-alloc slicing:** Use `Span<T>` / `ReadOnlySpan<T>` on synchronous hot paths (`Memory<T>` across `await` or class fields).
- **Zero-copy I/O pipelines:** Use `System.IO.Pipelines` (built into shared .NET framework) instead of manual buffer-copy loops; use `ArrayPool<T>.Shared` with strict `try/finally` return discipline for transient buffers.
- **Value-type arrays (`struct[]`):** Store contiguous value structs or parallel primitive arrays to eliminate GC reference-graph traversal.
- **Traps:** Never trust disassembly without `[MemoryDiagnoser]` (allocations and Gen0/Gen2 pauses dominate real throughput); BenchmarkDotNet diagnosers run in a separate pass, so budget extra wall time.
