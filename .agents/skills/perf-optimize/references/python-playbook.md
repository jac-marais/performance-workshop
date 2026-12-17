# Python Extreme Performance Core Playbook

Apply deletion-first thinking ruthlessly in Python: **the fastest Python code is Python deleted from the hot data path.** When Python must stay, cross the Python↔native boundary **once per batch** with zero-copy buffers.

## 1. Exact Profiling Stack (Verified Primary Flags)

Never rely on `cProfile` alone (tracing overhead distorts hotspots; cross-check with a sampling profiler):

```bash
# 1. Live low-overhead sampling (no restart; add `--idle` for On+Off-CPU wall-clock!)
py-spy record -o profile.svg --pid <PID> --native --subprocesses
py-spy record -o wall.svg --pid <PID> --idle --subprocesses
py-spy record -o gil.svg --pid <PID> --gil --nonblocking
py-spy top --pid <PID>

# 2. Cold-start import profiler
python -X importtime -c "import your_app" 2> imports.txt

# 3. Line-level Python vs. C/native CPU + allocation split
scalene run --cpu-only --reduced-profile app.py

# 4. Peak & cumulative memory allocations (Linux + macOS; finds working-copy spikes & OOMs)
memray run --native -o mem.bin app.py
memray flamegraph mem.bin

# 5. Python 3.12+ Linux hardware counters + unified Python/C perf stacks
python -m sysconfig | grep HAVE_PERF_TRAMPOLINE
perf record -F 99 -g -- python -X perf app.py
perf report -g
```

*Note:* Drop `pytest-benchmark` whenever measuring I/O, networking, serialization pipelines, or service latency — use `perf-harness` open-loop runs so queueing and GC are visible.

## 2. Tier −1 Free Config & Common Python Footguns
- **Runtime upgrade:** Upgrading to Python 3.11+ (specializing adaptive interpreter) often yields 10–60% free speedup.
- **Container worker-sizing trap:** `os.cpu_count()` reads host cores and `os.process_cpu_count()` follows CPU affinity — **neither reads Kubernetes CFS `limits.cpu` quota!** Compute `ceil(quota / period)` from `/sys/fs/cgroup/cpu.max`, or inject `limits.cpu` via Kubernetes Downward API into `WEB_CONCURRENCY` / `PYTHON_CPU_COUNT`.
- **Client-per-request connection trap:** Instantiating `httpx.AsyncClient()` or calling bare `requests.get()` inside a request handler destroys TCP+TLS pooling and spikes latency + sockets. Reuse one long-lived `AsyncClient` / `requests.Session` per process/loop.
- **ORM lazy-load N+1 trap:** Eager-load relationships (`selectinload`/`joinedload` in SQLAlchemy) or replace ORM hot reads with explicit SQL queries that never `SELECT *` across large TOASTed blob columns.
- **Pre-fork `gc.freeze()`:** Call `gc.freeze()` after preloading modules/models and before `fork()` to prevent GC traversal of frozen pre-fork objects (note: Python refcount increments on mutated/read objects can still dirty CoW pages — measure RSS across workers).

## 3. Tier 0 — Delete Python From the Hot Loop
Ask before optimizing a single Python line:
1. **Can this proxy/gateway/serializer be deleted completely?** (e.g., client calls the compiled Go/Rust backend directly instead of traversing an extra Python serialization/validation proxy).
2. **Are you serializing or persisting on every inner event instead of once per batch/commit boundary?** Eliminating redundant `dumps` + network round trips cuts BOTH wall time AND peak working-copy memory (often 3x–100x).
3. **Are you running independent I/O serially?** Parallelize independent async calls with `asyncio.gather` / `TaskGroup` to slash critical-path wall time.
4. **Are you storing base64-encoded binary inside JSON?** Base64 adds +33% bytes *plus* JSON escaping + UTF-8 decoding + extra working copies. Switch to raw binary frames (`application/octet-stream` / msgpack / protobuf) with explicit `Content-Encoding`.

## 4. Tier 1 — Cross the Native Boundary Once Per Batch (Zero-Copy)
Crossing Python↔C/Rust/Go per item pays GIL handoff, reference counting, and Python object allocation overhead on every element.
- **Batch rule:** Pass one contiguous buffer, Arrow array, or tuple/list of 1,000+ items into native code once, release the GIL (`Python::detach` in PyO3; `nogil` in Cython), do all work in compiled native code, and return one compact result.
- **Zero-copy buffers & vectorization:**
  - Use `memoryview`, `bytearray`, and `struct.unpack_from` (never slice `bytes` inside tight loops — slicing `bytes` copies).
  - Share columnar data in-process with zero copies via the **Apache Arrow C Data Interface** (consumer MUST call base release callback; producer releases children).
  - Vectorize via NumPy, Polars, or DuckDB instead of scalar Python `for` loops.
- **Offload hot kernels:** Rust (`PyO3` / `maturin`), Cython (`cdef` typed memoryviews + `nogil`), or `mypyc`.

## 5. Working-Copy Memory, Asyncio & Free-Threading
- **Prevent container OOMs:** Python serialization chains routinely hold **2x–4x payload size** simultaneously (object graph + serialized dict + JSON string + UTF-8 bytes + compressed bytes + HTTP buffer). Stream directly into chunked compression/uploads, drop intermediate references explicitly, and cap observability/tracing span payload buffers.
- **Blocking calls starve the event loop** (whether standard `asyncio` or `uvloop`): synchronous compression (`gzip.compress` on 50 MB), heavy JSON/msgpack dumps, or sync I/O freezes every concurrent coroutine. Detect stalls in staging with `loop.set_debug(True)` + `loop.slow_callback_duration = 0.02` (never leave asyncio debug mode on in production).
- **Serialization:** Benchmark `msgspec`, `orjson`, `ormsgpack`, and binary protobuf directly on your real payloads; never run heavy Pydantic validators inside trusted internal hot loops.
- **Free-threaded Python (`3.13t`/`3.14t`):** Check `sys._is_gil_enabled()` at startup — any non-free-threaded C extension silently re-enables the GIL; benchmark single-thread overhead and extra memory before adopting.
