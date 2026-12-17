# Performance Audit Report

- **Target:** `<service / repo / subsystem>`
- **Measurement Status:** `complete | incomplete`
- **Baseline Artifact(s):** `runs/<baseline>.json` (from `perf-harness`)
- **Scaling Walls Identified:** `<persistent-store writer | worker memory | network/hop | cold-start I/O>`

## 1. E2E Wall-Time Waterfall & Physical Floor (Must Sum ≥ 80% of Measured E2E)

| Stage | Wall p50 (ms) | Wall p99 (ms) | % of E2E | On/Off-CPU | Evidence (`[MEASURED]` / `[COUNTED]` / `[ESTIMATED]`) |
| --- | ---: | ---: | ---: | --- | --- |
| `<stage-1>` | | | | | |
| **Measured Total** | | | **100%** | | |
| **Physical Floor** | | | — | — | `<e.g. 1 RTT + 1 WAL flush + d bytes>` |
| **Gap (`measured / floor`)** | | | — | — | `<named waste items explaining gap>` |

## 2. Operation & Scale Accounting (Per Logical Action)

| Metric | Current Value | Tag | Notes |
| --- | ---: | --- | --- |
| Network round trips | | | |
| DB queries / commits | | | |
| Asymptotic bytes written (`N·s₀ + d·N(N+1)/2` vs `s₀ + N·d`) | | | |
| Peak working-copy RSS / payload ratio | | | |
| Lifecycle stages (`accepted → scheduled → ready → first_useful_byte`) | | | |
| Single-core COST baseline | | | |

## 3. 10%-Add-Back Deletion Audit
- **Requirements challenged (+ owner of surviving constraints):** `<list>`
- **Minimum physically necessary system (delete-to-zero design):** `<what survives after stripping every non-physical hop/write/envelope/layer>`
- **Expected ~10% add-backs:** `<only what concrete failure evidence or named owner requires>`

## 4. Ranked Bottleneck Ledger (`local/<target>/ledger.md`)

| id | tier | evidence | fraction_of_e2e | amdahl_ceiling | contract_change | signoff_ref | deferred_work | invariant_risk | first_command | status |
| --- | --- | --- | ---: | ---: | --- | --- | --- | --- | --- | --- |
| `OPT-01` | Tier 0 | `[MEASURED]` | | | `yes/no` | `<none or owner/date>` | `none/deferred/async/lazy/cached` | | | `open` |

## 5. What This Audit Does NOT Establish
- `<unprofiled paths, unverified load regimes, hardware differences, untested failure modes>`
