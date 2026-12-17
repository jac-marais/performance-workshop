#!/usr/bin/env python3
"""Compute schema_version 1 perf artifacts directly from real benchmark tool outputs.

Derives open_loop, achieved_rate, dropped_iterations, error_count, run_samples,
and latency_samples from raw generator outputs instead of hand-typed fields.

Supported adapters:
  - vegeta-json    : NDJSON output of `vegeta encode --to json < results.bin`
  - k6-json        : NDJSON output of `k6 run --out json=out.json`
  - ghz-json       : JSON output of `ghz --format json`
  - samples-ndjson : Generic NDJSON for custom open-loop / `t_sched` or `oha` harnesses
                     (each line: `{"latency_ms": 12.3, "ts_s": 1700000.1, "ok": true}`)
  - go-bench       : stdout of `go test -bench=... -benchmem` (exact benchmark name required)
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import statistics
from pathlib import Path
from typing import Any


GO_BENCH_RE = re.compile(
    r"^(Benchmark\S+)\s+(\d+)\s+([0-9.]+)\s+ns/op(?:\s+([0-9.]+)\s+B/op\s+([0-9.]+)\s+allocs/op)?"
)


def _parse_iso_ts(raw: str) -> float:
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Truncate nanosecond fractions to 6 digits for Python <3.11 / strict fromisoformat
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\.(\d+)([+-]\d{2}:\d{2})$", text)
    if m:
        frac = m.group(2)[:6].ljust(6, "0")
        text = f"{m.group(1)}.{frac}{m.group(3)}"
    return dt.datetime.fromisoformat(text).timestamp()


def parse_vegeta_json(paths: list[Path], *, offered_rate: float) -> dict[str, Any]:
    if offered_rate <= 0:
        raise ValueError("vegeta-json requires --offered-rate > 0")
    run_medians: list[float] = []
    all_latencies_ms: list[float] = []
    errors = 0
    total = 0
    achieved_rates: list[float] = []
    for path in paths:
        lats_ms: list[float] = []
        ts_vals: list[float] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            total += 1
            lat_ms = float(rec.get("latency", 0)) / 1e6
            lats_ms.append(lat_ms)
            all_latencies_ms.append(lat_ms)
            code = int(rec.get("code", 0))
            if rec.get("error") or code < 200 or code >= 400:
                errors += 1
            if rec.get("timestamp"):
                ts_vals.append(_parse_iso_ts(str(rec["timestamp"])))
        if lats_ms:
            run_medians.append(statistics.median(lats_ms))
        if len(ts_vals) >= 2:
            span = max(ts_vals) - min(ts_vals)
            if span > 0:
                achieved_rates.append((len(ts_vals) - 1) / span)
    if not achieved_rates:
        raise ValueError("vegeta-json requires >= 2 valid timestamped records per round to derive achieved_rate")
    return {
        "benchmark_kind": "open_loop_service",
        "unit": "ms",
        "higher_is_better": False,
        "open_loop": True,
        "offered_rate": offered_rate,
        "achieved_rate": min(achieved_rates),
        "dropped_iterations": 0,
        "error_count": errors,
        "timeout_count": 0,
        "total_requests": total,
        "run_sample_statistic": "median_ms",
        "run_samples": run_medians,
        "latency_samples": all_latencies_ms,
    }


def parse_k6_json(paths: list[Path], *, offered_rate: float) -> dict[str, Any]:
    if offered_rate <= 0:
        raise ValueError("k6-json requires --offered-rate > 0")
    run_medians: list[float] = []
    all_latencies_ms: list[float] = []
    dropped = 0
    errors = 0
    total = 0
    for path in paths:
        lats_ms: list[float] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("type") != "Point":
                continue
            metric = rec.get("metric")
            val = float(rec.get("data", {}).get("value", 0.0))
            if metric == "http_req_duration":
                lats_ms.append(val)
                all_latencies_ms.append(val)
                total += 1
            elif metric == "http_req_failed" and val >= 1.0:
                errors += 1
            elif metric == "dropped_iterations":
                dropped += int(val)
        if lats_ms:
            run_medians.append(statistics.median(lats_ms))
    return {
        "benchmark_kind": "open_loop_service",
        "unit": "ms",
        "higher_is_better": False,
        "open_loop": True,
        "offered_rate": offered_rate,
        "achieved_rate": offered_rate * (total / max(total + dropped, 1)),
        "dropped_iterations": dropped,
        "error_count": errors,
        "timeout_count": 0,
        "total_requests": total,
        "run_sample_statistic": "median_ms",
        "run_samples": run_medians,
        "latency_samples": all_latencies_ms,
    }


def parse_ghz_json(paths: list[Path], *, offered_rate: float) -> dict[str, Any]:
    if offered_rate <= 0:
        raise ValueError("ghz-json requires --offered-rate > 0")
    run_medians: list[float] = []
    all_latencies_ms: list[float] = []
    errors = 0
    total = 0
    rps_vals: list[float] = []
    for path in paths:
        doc = json.loads(path.read_text(encoding="utf-8"))
        details = doc.get("details") or []
        lats_ms = [float(d.get("latency", 0)) / 1e6 for d in details]
        if lats_ms:
            run_medians.append(statistics.median(lats_ms))
            all_latencies_ms.extend(lats_ms)
        total += int(doc.get("count", len(details)))
        errors += sum(int(v) for v in (doc.get("errorDistribution") or {}).values())
        if doc.get("rps") is not None:
            rps_vals.append(float(doc["rps"]))
    if not rps_vals:
        raise ValueError("ghz-json input missing 'rps' field needed to derive achieved_rate")
    return {
        "benchmark_kind": "open_loop_service",
        "unit": "ms",
        "higher_is_better": False,
        "open_loop": True,
        "offered_rate": offered_rate,
        "achieved_rate": min(rps_vals),
        "dropped_iterations": 0,
        "error_count": errors,
        "timeout_count": 0,
        "total_requests": total,
        "run_sample_statistic": "median_ms",
        "run_samples": run_medians,
        "latency_samples": all_latencies_ms,
    }


def parse_samples_ndjson(
    paths: list[Path],
    *,
    offered_rate: float,
    benchmark_kind: str = "open_loop_service",
    concurrency: int | None = None,
) -> dict[str, Any]:
    """Generic NDJSON adapter for custom `t_sched` or `oha` harnesses (lower-is-better ms)."""
    if benchmark_kind not in {"open_loop_service", "sequential_lifecycle"}:
        raise ValueError(
            "samples-ndjson supports only --benchmark-kind open_loop_service or sequential_lifecycle"
        )
    if benchmark_kind == "sequential_lifecycle" and concurrency != 1:
        raise ValueError("samples-ndjson with sequential_lifecycle requires --concurrency 1")
    if benchmark_kind == "open_loop_service" and offered_rate <= 0:
        raise ValueError("samples-ndjson with open_loop_service requires --offered-rate > 0")
    run_medians: list[float] = []
    all_latencies_ms: list[float] = []
    errors = 0
    timeouts = 0
    dropped = 0
    total = 0
    achieved_rates: list[float] = []
    for path in paths:
        lats_ms: list[float] = []
        ts_vals: list[float] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("dropped"):
                dropped += 1
                continue
            total += 1
            lat = float(rec["latency_ms"])
            lats_ms.append(lat)
            all_latencies_ms.append(lat)
            if rec.get("timeout"):
                timeouts += 1
            elif rec.get("ok") is False:
                errors += 1
            if "ts_s" in rec:
                ts_vals.append(float(rec["ts_s"]))
        if lats_ms:
            run_medians.append(statistics.median(lats_ms))
        if len(ts_vals) >= 2 and (max(ts_vals) - min(ts_vals)) > 0:
            achieved_rates.append((len(ts_vals) - 1) / (max(ts_vals) - min(ts_vals)))
    out: dict[str, Any] = {
        "benchmark_kind": benchmark_kind,
        "unit": "ms",
        "higher_is_better": False,
        "open_loop": benchmark_kind == "open_loop_service",
        "dropped_iterations": dropped,
        "error_count": errors,
        "timeout_count": timeouts,
        "total_requests": total,
        "run_sample_statistic": "median_ms",
        "run_samples": run_medians,
        "latency_samples": all_latencies_ms,
    }
    if benchmark_kind == "open_loop_service":
        if not achieved_rates:
            raise ValueError("samples-ndjson open_loop_service requires >= 2 `ts_s` timestamps per round")
        out["offered_rate"] = offered_rate
        out["achieved_rate"] = min(achieved_rates)
    return out


def parse_go_bench(paths: list[Path], *, bench_name: str | None = None) -> dict[str, Any]:
    samples_ns: list[float] = []
    bytes_vals: list[float] = []
    allocs_vals: list[float] = []
    matched_names: set[str] = set()
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            m = GO_BENCH_RE.match(line.strip())
            if not m:
                continue
            full_name = m.group(1)
            base_name = re.sub(r"-\d+$", "", full_name)
            if bench_name and full_name != bench_name and base_name != bench_name:
                continue
            matched_names.add(base_name)
            samples_ns.append(float(m.group(3)))
            if m.group(4) is not None:
                bytes_vals.append(float(m.group(4)))
            if m.group(5) is not None:
                allocs_vals.append(float(m.group(5)))
    if len(matched_names) > 1:
        raise ValueError(
            f"go-bench matched multiple distinct benchmarks {sorted(matched_names)}; pass exact --bench-name"
        )
    if not samples_ns:
        raise ValueError("go-bench matched zero benchmark samples")
    counters: dict[str, float] = {}
    if bytes_vals:
        counters["bytes_per_op"] = statistics.median(bytes_vals)
    if allocs_vals:
        counters["allocs_per_op"] = statistics.median(allocs_vals)
    return {
        "benchmark_kind": "microbench",
        "unit": "ns/op",
        "higher_is_better": False,
        "open_loop": False,
        "run_sample_statistic": "ns_per_op",
        "run_samples": samples_ns,
        "counters": counters,
    }


def compute_workload_id(workload_config: Path | None, raw_id: str | None) -> str:
    if workload_config is not None:
        return "sha256:" + hashlib.sha256(workload_config.read_bytes()).hexdigest()[:16]
    if raw_id:
        return raw_id
    raise ValueError("provide either --workload-config <file> or --workload-id <str>")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--adapter",
        choices=("vegeta-json", "k6-json", "ghz-json", "samples-ndjson", "go-bench"),
        required=True,
    )
    parser.add_argument("--input", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--metric-name", required=True)
    parser.add_argument("--git-sha", required=True)
    parser.add_argument("--storage-backend", default="none")
    parser.add_argument("--storage-durable", action="store_true")
    parser.add_argument("--interleaved-pair-id", required=True)
    parser.add_argument("--offered-rate", type=float, default=0.0)
    parser.add_argument("--benchmark-kind", default="open_loop_service")
    parser.add_argument("--concurrency", type=int, default=None)
    parser.add_argument("--workload-config", type=Path, default=None)
    parser.add_argument("--workload-id", default=None)
    parser.add_argument("--bench-name", default=None, help="Exact benchmark name for go-bench adapter")
    parser.add_argument("--counters-json", type=Path, default=None, help="JSON file of measured resource counters")
    parser.add_argument("--warmup-discarded", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.adapter == "vegeta-json":
        parsed = parse_vegeta_json(args.input, offered_rate=args.offered_rate)
    elif args.adapter == "k6-json":
        parsed = parse_k6_json(args.input, offered_rate=args.offered_rate)
    elif args.adapter == "ghz-json":
        parsed = parse_ghz_json(args.input, offered_rate=args.offered_rate)
    elif args.adapter == "samples-ndjson":
        parsed = parse_samples_ndjson(
            args.input,
            offered_rate=args.offered_rate,
            benchmark_kind=args.benchmark_kind,
            concurrency=args.concurrency,
        )
    else:
        parsed = parse_go_bench(args.input, bench_name=args.bench_name)

    counters = dict(parsed.get("counters") or {})
    if args.counters_json is not None:
        counters.update(json.loads(args.counters_json.read_text(encoding="utf-8")))

    artifact: dict[str, Any] = {
        "schema_version": 1,
        "label": args.label,
        "metric_name": args.metric_name,
        "workload_id": compute_workload_id(args.workload_config, args.workload_id),
        "git_sha": args.git_sha,
        "storage_backend": args.storage_backend,
        "storage_durable": bool(args.storage_durable),
        "warmup_discarded": bool(args.warmup_discarded),
        "interleaved_pair_id": args.interleaved_pair_id,
        **parsed,
        "counters": counters,
    }
    if args.concurrency is not None:
        artifact["concurrency"] = args.concurrency
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(artifact, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
