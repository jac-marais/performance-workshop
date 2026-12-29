# Performance Engineering Workshop

An operable agent workshop for **extreme, measurement-driven performance engineering** grounded in:

1. **Deletion-first architecture (the [10%-Add-Back Deletion Protocol](methods/perf-audit.md))** — designing the minimum physically necessary system across network boundaries, state persistence, and runtime layers before tuning what survives.
2. **Data-Oriented Design & Mechanical Sympathy** — Andrew Kelley's DoD practices, Mike Acton, Ulrich Drepper, Jeff Dean & Sanjay Ghemawat (*Performance Hints*, *The Tail at Scale*), Brendan Gregg (USE / On+Off-CPU FlameGraphs / eBPF), and Martin Thompson (LMAX / Single-Writer).
3. **Battle-tested measurement & end-to-end correctness validation** — adapter-derived open-loop sweeps (`tools/make_artifact.py`), A/A-calibrated interleaved statistical gating (`tools/perf_stats.py`), and anti-vacuity differential correctness validation (`tools/diff_validate.py`).

## Workbenches

| Workbench | Ownership | Skill |
| --- | --- | --- |
| **Audit** | Read-only architecture audit, E2E wall-time waterfall, physical floor, ranked bottleneck ledger (`local/<target>/ledger.md`) | [`.agents/skills/perf-audit/SKILL.md`](.agents/skills/perf-audit/SKILL.md) |
| **Harness** | Harness construction, `tools/make_artifact.py` adapters, `schema_version: 1` artifacts, A/A calibration, frozen diff rules, shadow/canaries, CI perf budgets | [`.agents/skills/perf-harness/SKILL.md`](.agents/skills/perf-harness/SKILL.md) |
| **Optimize** | Only workbench that edits target product code; core playbooks (Go, Python, K8s/Network/State) + reference cards (TS, Rust, C++, Java, C#) | [`.agents/skills/perf-optimize/SKILL.md`](.agents/skills/perf-optimize/SKILL.md) |

## Included Tools (Zero External Dependencies)

- `tools/perf_stats.py` — Non-parametric A/B comparator with 4 `benchmark_kind` modes, experiment-identity validation, non-inferiority tail CI gating, direction-aware counter budgets, `--gate promote|regression|aa`, `--paired`, `--stages`, and time-budgeted provisional sign-off for slow targets.
- `tools/make_artifact.py` — Parser adapters computing `schema_version: 1` artifacts directly from `vegeta`, `k6`, `ghz`, and `go test -bench`.
- `tools/diff_validate.py` — Anti-vacuity differential correctness validator for JSON, NDJSON (`--key-path`, `--unordered`), and raw bytes (first differing offset + hex context, exact integers, strict duplicate-key rejection, A/A-frozen `--rules`, gzip/zlib/zstd decompression).
- `tools/check_workshop.py` — Portable integrity, link, harness discoverability, secret/path hygiene, and privacy scanner (`--require-privacy-terms`, `--scan-text`, `--scan-git-commits`).

## Quick Verification

```bash
uv run --with pytest pytest -q tests/
python3 tools/check_workshop.py
```

If you keep a local blocklist at `local/privacy-terms.txt` while working against private targets, add `--require-privacy-terms` to that check. The privacy gate that applies before every commit or PR is in [AGENTS.md](AGENTS.md).

This is a **public open-source repository**. Private target notes, ledgers, real workload traces, `local/privacy-terms.txt`, and raw benchmark runs (`runs/`) are git-ignored and must never be committed.
