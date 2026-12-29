---
name: perf-harness
description: Harness construction, calibration, differential validation, shadow/canary, and CI budget workbench. Owns harness code, tools/make_artifact.py adapters, schema_version 1 artifacts, A/A calibration, and frozen diff_validate.py rules for local, Docker, and K8s targets.
---

# Performance Harness (`perf-harness`)

Execute [`methods/perf-harness.md`](../../../methods/perf-harness.md) and grade against applicable criteria in [`scorecards/perf-run.md`](../../../scorecards/perf-run.md).

## Trigger
- "Build or calibrate a benchmark or load harness for this service or data pipeline"
- "Set up E2E speed measurement and differential correctness validation in staging or K8s"
- "Verify whether this speedup is real, noisy, or hiding deferred work"
- "Add a CI performance budget or read-only shadow canary"

## Required Inputs (Authoritative Stop Rule)
You MUST have:
1. Target endpoint, binary, or command injected strictly via env vars (never hardcoded secrets or internal hosts),
2. Representative workload shapes (dataset size, history depth, payload distribution, arrival rates),
3. Label/prefix cleanup scope so every created test resource is cleaned up unconditionally.

If the target environment is unreachable or required env vars are absent, **STOP before fabricating numbers**, print the exact missing prerequisite, and report `measurement_status: incomplete`.

## Non-Negotiable Rules
1. **Open-loop, adapter-derived artifacts:** Pick an open-loop generator and build artifacts with [`tools/make_artifact.py`](../../../tools/make_artifact.py) (method Step 1). Never hand-type generator stats.
2. **A/A calibration first:** `tools/perf_stats.py --gate aa` must exit 0 before any sign-off A/B run (slow-target exception in method Step 2), and benign nondeterminism is frozen into `--rules` for `tools/diff_validate.py` (method Step 2).
3. **Interleaved, swept & deferred-work honest:** Follow method Steps 2.3 and 3 (identical-state interleaving, QPS and size sweeps, and ≥ 3 deferred cycles plus backlog drain for async, lazy, or cached cuts), and end every report with *"What this run does NOT establish"* (Step 6).
