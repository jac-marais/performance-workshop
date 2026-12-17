# Go Extreme Performance Core Playbook

Concrete Data-Oriented Design, memory-layout, runtime, HTTP, and Postgres tactics for Go. Let live On-CPU + Off-CPU profiles pick the dominant bottleneck per [`methods/perf-audit.md`](../../../../methods/perf-audit.md) (Step 4).

## 1. Exact Profiling & Compiler Diagnostics

```bash
# Escape analysis + inlining cost budget (budget = 80) — run on the hot package only
go build -gcflags="-m=2" ./pkg/hot 2> escape.txt
grep -E "moved to heap|escapes to heap|cannot inline" escape.txt

# Bounds Check Elimination (BCE) — confirm hot loops with `go tool compile -S`
go build -gcflags="-d=ssa/check_bce/debug=1" ./pkg/hot

# Struct alignment & GC pointer-bytes audit (always verify sizes with unsafe.Sizeof)
fieldalignment ./pkg/hot/...

# Interleaved microbenchmarks (NEVER run all-A then all-B on shared hosts!)
# Note: On hosts where binary-auth blocks unsigned Go binaries, run inside Docker;
# Docker-on-macOS numbers are relative A/B only, never absolute Linux bare-metal timings.
go test -c -o /tmp/old.test ./pkg/hot   # on base commit
go test -c -o /tmp/new.test ./pkg/hot   # on candidate commit
for i in $(seq 1 10); do
  /tmp/old.test -test.run=^$ -test.bench=BenchmarkHot -test.benchmem -test.count=1 >> old.txt
  /tmp/new.test -test.run=^$ -test.bench=BenchmarkHot -test.benchmem -test.count=1 >> new.txt
done
benchstat old.txt new.txt
python3 tools/make_artifact.py --adapter go-bench --input old.txt --bench-filter BenchmarkHot ...

# CPU, allocation, mutex, block, wall-clock (fgprof), and execution trace
go test -run=^$ -bench=BenchmarkHot -cpuprofile cpu.out -memprofile mem.out -trace trace.out ./pkg/hot
go tool pprof -sample_index=alloc_objects mem.out   # also: alloc_space, inuse_space
go tool pprof -top -diff_base=old_cpu.out new_cpu.out
go tool trace trace.out                             # STW, scheduler latency, syscall/network stalls
# Wire `github.com/felixge/fgprof` on debug ports (via perf-optimize instrumentation PR) for On+Off-CPU stacks.
```
Enable `runtime.SetMutexProfileFraction(1)` and `runtime.SetBlockProfileRate(1)` during staging profiling runs (disable or sample lightly in production).

## 2. Tier −1 Free Config & Common Go Footguns
- **Container `GOMAXPROCS` trap:** Before Go 1.25, Go ignores cgroup CPU limits and spawns host-core threads, causing severe CFS throttling in K8s. Upgrade to Go 1.25+ or use `automaxprocs`.
- **`http.Transport.MaxIdleConnsPerHost` defaults to `2`!** Under concurrent outbound HTTP traffic, Go destroys and reconnects TCP+TLS sockets constantly unless you raise `MaxIdleConnsPerHost` (e.g., to match expected host concurrency) and `MaxIdleConns`.
- **Undrained `resp.Body`:** Failing to read `resp.Body` to EOF (`io.Copy(io.Discard, resp.Body)`) before `Close()` kills HTTP/1.1 keep-alive connection reuse!
- **Profile-Guided Optimization (`default.pgo`):** Place a merged production CPU pprof at `default.pgo` in the main package directory (`go build` consumes it automatically).
- **Pre-size slices & maps:** Use `make([]T, 0, n)` and `make(map[K]V, n)` whenever length is known to eliminate repeated growth reallocations and rehashing.
- **Note on TCP Nagle:** Go sets `TCP_NODELAY` by default on TCP sockets — do not chase Nagle in Go.

## 3. Data-Oriented Design in Go (Andrew Kelley / Abseil / GC Sympathy)

### A. Eliminate Pointer Graphs → Shrink GC Scan Work (`noscan` Spans)
Go's GC scans pointer-bearing reachable objects. A slice of pointer-free value structs (`[]Record` containing only integers, floats, fixed arrays) allocates in a **`noscan` span** — GC skips interior words:
```go
type NodeIdx uint32
const NoNode NodeIdx = math.MaxUint32

type NodeTable struct {
    Left  []NodeIdx // 4B/entry, noscan
    Right []NodeIdx // 4B/entry, noscan
    Tag   []uint8   // fold booleans into enum tag (1B/entry, noscan)
    // Sparse/cold payloads live out-of-band in map[NodeIdx]Payload
}
```
- Keep AoS (padding-packed) when hot loops read *all* fields of one record at once (`CON-02`).
- Split `living` and `dead` (or `hot` and `cold`) into separate slices to remove per-item state branches.

### B. Struct Alignment & Pointer-Bytes Minimization
Order struct fields: **pointers first** (minimizes GC pointer-bitmap prefix), then largest-to-smallest non-pointer fields. Verify with `fieldalignment` and confirm against `unsafe.Sizeof`.

### C. Owned Bump/Slab Buffers Over `sync.Pool`
- `sync.Pool` can pin oversized backing arrays, so one huge request bloats the pool ([research/claims.md C-09](../../../../research/claims.md) has the mechanism and sources).
- Prefer caller-owned reused slices (`buf = buf[:0]`) or typed slab arenas (`[]T`) for request/batch lifetimes.
- When using `sync.Pool`, enforce a strict max-retained-capacity cap (e.g., drop buffers `> 64 KiB` like Go's `encoding/json/jsontext`) and reject any pool where `allocs/op` drops while `ns/op` rises. Avoid `GOEXPERIMENT=arenas` (proposal #51317 on hold).

### D. Zero-Alloc Views & Framing
- `unsafe.String(unsafe.SliceData(b), len(b))` (Go 1.20+) avoids `[]byte → string` copies **only** when `b` is strictly immutable for the returned string's entire lifetime (`pkg.go.dev/unsafe`). Mandatory: ownership comment + non-mutation unit test.
- Reuse `bufio.Reader`/`bufio.Writer` per connection (`Reset()`), use `io.CopyBuffer`, and avoid `fmt.Sprintf` / reflection on hot paths. Benchmark `vtprotobuf` / `sonic` / `easyjson` on your real structs with `-benchmem`. Never use protobuf structs inside numeric hot loops (~5x memory, up to ~20x slower than plain value structs — `abseil-perf-hints`).

## 4. Concurrency, Locks, GC & Postgres (`pgx/v5`)
- **Parallelize & coalesce I/O:** Use `golang.org/x/sync/errgroup` for independent downstream calls and `golang.org/x/sync/singleflight` for thundering-herd deduplication.
- **Zero RPCs or disk I/O inside locks; shard hot maps** (16–64 power-of-two shards) and pad hot per-shard atomics to 64 bytes (`cpu.CacheLinePad`).
- **`GOMEMLIMIT` + `GOGC`:** Tune `GOMEMLIMIT` below the container limit (leaving headroom for stacks, runtime, cgo, and page cache) and benchmark under real container limits.
- **Postgres (`pgx/v5`):** Size `pgxpool` carefully (avoid over-allocating connections onto the writer), prefer `Conn.CopyFrom` over row-by-row INSERTs, benchmark `SendBatch` vs. `CopyFrom` on your exact `pgx` version (`CON-11`), and beware PgBouncer <1.21 transaction-mode prepared-statement conflicts (`QueryExecModeSimpleProtocol` or upgrade to PgBouncer 1.21+).
