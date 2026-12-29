#!/usr/bin/env python3
"""Statistical A/B performance comparator, exact order-statistic tail analyzer, and gate.

Zero external dependencies (Python stdlib only). Supports four benchmark kinds:
  - open_loop_service      (open-loop, offered_rate > 0, durable storage, tail CI, resource counters)
  - closed_loop_throughput (durable storage, worst-case p5 tail CI)
  - sequential_lifecycle   (concurrency == 1, durable storage, cold-start/restore/batch durations)
  - microbench             (CPU kernels; >= 10 runs, skips tail & durable-storage gates)

Targets too slow for the full repeat count can sign off as `provisional` within an explicit time
budget (--provisional-time-budget-minutes + --measured-minutes-per-repeat). This waives only the
repeat count, p-value, and tail-confidence requirements; every other gate still applies.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
from pathlib import Path
from typing import Any


VALID_KINDS = {
    "open_loop_service",
    "closed_loop_throughput",
    "sequential_lifecycle",
    "microbench",
}
VALID_METRICS = {"min", "p1", "p5", "p50", "p90", "p95", "p99", "p999", "max", "mean"}
MOCK_BACKENDS = {"mock", "in-memory", "in_memory", "in-memory-mock", "memorysaver", "fake", "stub", "none", ""}
MAX_BOOTSTRAP_SUBSAMPLE = 5000
REQUIRED_SERVICE_COUNTERS = ("peak_rss_mb", "cpu_ms_per_op")

DEFAULTS = {
    "min_samples": 10,
    "max_cv": 0.25,
    "min_effect": 0.03,
    "max_tail_regression": 1.05,
    "max_counter_regression": 1.05,
    "max_error_rate": 0.01,
}


def percentile(sorted_values: list[float], pct: float) -> float:
    """Linear-interpolated percentile (R type 7) on pre-sorted values."""
    if not sorted_values:
        raise ValueError("cannot compute percentile of empty sample")
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return sorted_values[lo]
    weight = rank - lo
    return sorted_values[lo] * (1.0 - weight) + sorted_values[hi] * weight


def order_stat_quantile_ci(sorted_values: list[float], q: float, z: float = 1.959964) -> tuple[float, float, float]:
    """Exact-rank normal-approx binomial order-statistic CI on FULL sorted sample (no cap)."""
    n = len(sorted_values)
    point = percentile(sorted_values, q * 100.0)
    mu = n * q
    sigma = math.sqrt(max(n * q * (1.0 - q), 1e-12))
    lo_idx = max(0, min(n - 1, math.floor(mu - z * sigma)))
    hi_idx = max(0, min(n - 1, math.ceil(mu + z * sigma)))
    return point, sorted_values[lo_idx], sorted_values[hi_idx]


def summarize_series(values: list[float]) -> dict[str, float | None]:
    """Summarize one homogeneous series, nulling quantiles with insufficient tail samples."""
    if not values:
        raise ValueError("samples must not be empty")
    ordered = sorted(float(v) for v in values)
    n = len(ordered)
    mean_val = statistics.fmean(ordered)
    stdev_val = statistics.stdev(ordered) if n >= 2 else 0.0
    cv = (stdev_val / abs(mean_val)) if abs(mean_val) > 1e-12 else 0.0
    return {
        "n": float(n),
        "min": ordered[0],
        "p1": percentile(ordered, 1.0) if n >= 1000 else None,
        "p5": percentile(ordered, 5.0) if n >= 200 else None,
        "p50": percentile(ordered, 50.0),
        "p90": percentile(ordered, 90.0) if n >= 100 else None,
        "p95": percentile(ordered, 95.0) if n >= 200 else None,
        "p99": percentile(ordered, 99.0) if n >= 1000 else None,
        "p999": percentile(ordered, 99.9) if n >= 10000 else None,
        "max": ordered[-1],
        "mean": mean_val,
        "stdev": stdev_val,
        "cv": cv,
    }


def _safe_ratio(num: float, den: float) -> float | None:
    if abs(den) <= 1e-12:
        return None
    val = num / den
    return val if math.isfinite(val) else None


def _cap_for_bootstrap(values: list[float], rng: random.Random) -> list[float]:
    if len(values) <= MAX_BOOTSTRAP_SUBSAMPLE:
        return values
    return rng.sample(values, MAX_BOOTSTRAP_SUBSAMPLE)


def bootstrap_speedup_ci(
    baseline: list[float],
    candidate: list[float],
    stat_fn,
    *,
    higher_is_better: bool = False,
    iterations: int = 1000,
    seed: int = 42,
) -> tuple[float | None, float | None, float | None]:
    rng = random.Random(seed)
    b_stat = stat_fn(baseline)
    c_stat = stat_fn(candidate)
    point = _safe_ratio(c_stat, b_stat) if higher_is_better else _safe_ratio(b_stat, c_stat)

    b_pool = _cap_for_bootstrap(baseline, rng)
    c_pool = _cap_for_bootstrap(candidate, rng)
    n_b, n_c = len(b_pool), len(c_pool)
    ratios: list[float] = []
    for _ in range(iterations):
        b_v = stat_fn([b_pool[rng.randrange(n_b)] for _ in range(n_b)])
        c_v = stat_fn([c_pool[rng.randrange(n_c)] for _ in range(n_c)])
        r = _safe_ratio(c_v, b_v) if higher_is_better else _safe_ratio(b_v, c_v)
        if r is not None:
            ratios.append(r)
    if not ratios:
        return point, None, None
    ratios.sort()
    return point, percentile(ratios, 2.5), percentile(ratios, 97.5)


def paired_ratio_analysis(
    pairs: list[tuple[float, float]],
    *,
    higher_is_better: bool = False,
    iterations: int = 1000,
    seed: int = 42,
) -> tuple[float | None, float | None, float | None, float, float]:
    """Return (median_speedup, ci_low, ci_high, sign_p_value, log_ratio_sd)."""
    if not pairs:
        raise ValueError("pairs must not be empty")
    ratios: list[float] = []
    log_ratios: list[float] = []
    wins = 0
    non_ties = 0
    for b_val, c_val in pairs:
        r = _safe_ratio(c_val, b_val) if higher_is_better else _safe_ratio(b_val, c_val)
        if r is not None and r > 0:
            ratios.append(r)
            log_ratios.append(math.log(r))
        if (c_val > b_val) if higher_is_better else (c_val < b_val):
            wins += 1
            non_ties += 1
        elif (c_val < b_val) if higher_is_better else (c_val > b_val):
            non_ties += 1
    if not ratios:
        return None, None, None, 1.0, 0.0

    point = statistics.median(ratios)
    log_sd = statistics.stdev(log_ratios) if len(log_ratios) >= 2 else 0.0
    rng = random.Random(seed)
    n = len(ratios)
    boot = sorted(statistics.median([ratios[rng.randrange(n)] for _ in range(n)]) for _ in range(iterations))

    if non_ties == 0:
        p_val = 1.0
    else:
        k = min(wins, non_ties - wins)
        tail = sum(math.comb(non_ties, i) for i in range(k + 1)) * (0.5 ** non_ties)
        p_val = min(1.0, 2.0 * tail)
    return point, percentile(boot, 2.5), percentile(boot, 97.5), p_val, log_sd


def permutation_pvalue(
    baseline: list[float],
    candidate: list[float],
    *,
    iterations: int = 1000,
    seed: int = 42,
) -> float:
    rng = random.Random(seed)
    b_pool = _cap_for_bootstrap(baseline, rng)
    c_pool = _cap_for_bootstrap(candidate, rng)
    observed = abs(statistics.median(b_pool) - statistics.median(c_pool))
    combined = list(b_pool) + list(c_pool)
    n_b = len(b_pool)
    extreme = 0
    for _ in range(iterations):
        rng.shuffle(combined)
        diff = abs(statistics.median(combined[:n_b]) - statistics.median(combined[n_b:]))
        if diff >= observed - 1e-12:
            extreme += 1
    return (extreme + 1.0) / (iterations + 1.0)


def _select_tail_quantiles(n_min: int, higher_is_better: bool) -> list[tuple[str, float]]:
    """Select gateable tail quantiles (p99.9 gated only at n >= 100,000; reported below)."""
    if higher_is_better:
        return [("p5", 0.05)] if n_min >= 200 else []
    out: list[tuple[str, float]] = []
    if n_min >= 100000:
        out.append(("p999", 0.999))
    if n_min >= 1000:
        out.append(("p99", 0.99))
    elif n_min >= 200:
        out.append(("p95", 0.95))
    elif n_min >= 100:
        out.append(("p90", 0.90))
    return out


def _tail_order_stat_ratio_ci(
    b_sorted: list[float],
    c_sorted: list[float],
    q: float,
    *,
    higher_is_better: bool,
) -> tuple[float | None, float | None, float | None, int]:
    """Order-statistic ratio CI on full sorted samples + estimated samples needed for +/-2.5% half-width."""
    # Use z=1.96/sqrt(2) per side so combined independent ratio interval approximates 95% coverage
    z_side = 1.959964 / math.sqrt(2.0)
    b_pt, b_lo, b_hi = order_stat_quantile_ci(b_sorted, q, z=z_side)
    c_pt, c_lo, c_hi = order_stat_quantile_ci(c_sorted, q, z=z_side)
    if higher_is_better:
        pt = _safe_ratio(c_pt, b_pt)
        lo = _safe_ratio(c_lo, b_hi)
        hi = _safe_ratio(c_hi, b_lo)
    else:
        pt = _safe_ratio(b_pt, c_pt)
        lo = _safe_ratio(b_lo, c_hi)
        hi = _safe_ratio(b_hi, c_lo)
    # Estimate samples needed to shrink relative CI half-width below 2.5%
    n_min = min(len(b_sorted), len(c_sorted))
    if pt and lo and hi and pt > 0:
        half_w = (hi - lo) / (2.0 * pt)
        needed = max(n_min, int(math.ceil(n_min * ((half_w / 0.025) ** 2)))) if half_w > 0.025 else n_min
    else:
        needed = n_min
    return pt, lo, hi, needed


def evaluate_slo(
    run_summary: dict[str, float | None],
    latency_summary: dict[str, float | None] | None,
    slo_cfg: dict[str, Any] | None,
    *,
    higher_is_better: bool,
) -> tuple[str, bool | None, list[str]]:
    if not slo_cfg:
        return "UNCONFIGURED", None, []
    metric_limits = {k: v for k, v in slo_cfg.items() if k != "counters"}
    if not metric_limits:
        return "UNCONFIGURED", None, []
    severity = {"GREEN": 0, "YELLOW": 1, "RED": 2}
    worst = "GREEN"
    reasons: list[str] = []
    for raw_key, limits in metric_limits.items():
        if "." in raw_key:
            ns, metric = raw_key.split(".", 1)
            if ns not in {"run", "latency"} or metric not in VALID_METRICS:
                raise ValueError(f"unknown SLO metric '{raw_key}'")
            target_summary = latency_summary if ns == "latency" else run_summary
        else:
            metric = raw_key
            if metric not in VALID_METRICS:
                raise ValueError(f"unknown SLO metric '{raw_key}'; valid: {sorted(VALID_METRICS)}")
            target_summary = (
                latency_summary
                if (latency_summary is not None and metric in {"p1", "p5", "p90", "p95", "p99", "p999"})
                else run_summary
            )
        if "green" not in limits or "yellow" not in limits:
            raise ValueError(f"SLO metric '{raw_key}' must define 'green' and 'yellow'")
        green, yellow = float(limits["green"]), float(limits["yellow"])
        if higher_is_better and green < yellow:
            raise ValueError(f"inverted throughput SLO for '{raw_key}': green < yellow")
        if not higher_is_better and green > yellow:
            raise ValueError(f"inverted latency SLO for '{raw_key}': green > yellow")
        val = target_summary.get(metric) if target_summary is not None else None
        if val is None:
            reasons.append(f"{raw_key}=null (insufficient tail samples for SLO check)")
            return "UNDER_SAMPLED", None, reasons
        if higher_is_better:
            zone = "GREEN" if val >= green else ("YELLOW" if val >= yellow else "RED")
        else:
            zone = "GREEN" if val <= green else ("YELLOW" if val <= yellow else "RED")
        if severity[zone] > severity[worst]:
            worst = zone
        reasons.append(f"{raw_key}={val:.3f} -> {zone} (green={green}, yellow={yellow})")
    return worst, worst != "RED", reasons


def _error_counts(doc: dict[str, Any], default_total: int) -> tuple[int, int]:
    total = int(doc.get("total_requests") or default_total or 1)
    bad = int(doc.get("error_count", 0)) + int(doc.get("timeout_count", 0))
    return bad, max(total, 1)


def _error_regression_pvalue(b_bad: int, b_tot: int, c_bad: int, c_tot: int) -> float:
    p_b = b_bad / b_tot
    p_c = c_bad / c_tot
    if p_c <= p_b:
        return 1.0
    p_pool = (b_bad + c_bad) / (b_tot + c_tot)
    se = math.sqrt(max(p_pool * (1.0 - p_pool) * (1.0 / b_tot + 1.0 / c_tot), 1e-18))
    z = (p_c - p_b) / se
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def _check_identity_and_schema(baseline_doc: dict[str, Any], candidate_doc: dict[str, Any]) -> str:
    if baseline_doc.get("schema_version") != 1 or candidate_doc.get("schema_version") != 1:
        raise ValueError("both artifacts must declare schema_version == 1")
    for field in ("benchmark_kind", "metric_name", "workload_id", "unit"):
        if not baseline_doc.get(field) or not candidate_doc.get(field):
            raise ValueError(f"both artifacts must declare non-empty '{field}'")
        if baseline_doc[field] != candidate_doc[field]:
            raise ValueError(
                f"{field} mismatch: baseline={baseline_doc[field]!r} vs candidate={candidate_doc[field]!r}"
            )
    kind = str(baseline_doc["benchmark_kind"])
    if kind not in VALID_KINDS:
        raise ValueError(f"unsupported benchmark_kind '{kind}'; valid: {sorted(VALID_KINDS)}")
    if bool(baseline_doc.get("higher_is_better", False)) != bool(candidate_doc.get("higher_is_better", False)):
        raise ValueError("higher_is_better mismatch between baseline and candidate")
    if baseline_doc.get("storage_backend") != candidate_doc.get("storage_backend"):
        raise ValueError(
            f"storage_backend mismatch: baseline={baseline_doc.get('storage_backend')!r} vs candidate={candidate_doc.get('storage_backend')!r}"
        )
    if kind == "open_loop_service":
        b_rate = baseline_doc.get("offered_rate")
        c_rate = candidate_doc.get("offered_rate")
        if b_rate is not None and c_rate is not None and float(b_rate) > 0 and float(c_rate) > 0:
            if abs(float(b_rate) - float(c_rate)) / float(b_rate) > 0.01:
                raise ValueError(f"offered_rate mismatch (>1%): baseline={b_rate} vs candidate={c_rate}")
    return kind


def _provisional_signoff_terms(
    repeat_count: int,
    min_samples: int,
    time_budget_minutes: float | None,
    measured_minutes_per_repeat: float | None,
) -> dict[str, Any] | None:
    """Return the provisional terms to record, or None when the strict proof applies."""
    if time_budget_minutes is None and measured_minutes_per_repeat is None:
        return None
    if time_budget_minutes is None or measured_minutes_per_repeat is None:
        raise ValueError("provisional sign-off requires both a time budget and measured minutes per repeat")
    for value in (time_budget_minutes, measured_minutes_per_repeat):
        if not math.isfinite(value) or value <= 0:
            raise ValueError("provisional time budget and measured minutes per repeat must be finite and > 0")
    if min_samples * measured_minutes_per_repeat <= time_budget_minutes:
        raise ValueError(
            f"provisional sign-off refused: the full {min_samples} repeats fit the {time_budget_minutes:g} minute budget; run the strict proof"
        )
    if repeat_count >= min_samples:
        return None
    return {
        "time_budget_minutes": time_budget_minutes,
        "measured_minutes_per_repeat": measured_minutes_per_repeat,
        "repeat_count": repeat_count,
        "repeats_affordable": max(1, math.floor(time_budget_minutes / measured_minutes_per_repeat)),
        "strict_repeat_count": min_samples,
    }


def compare_runs(
    baseline_doc: dict[str, Any],
    candidate_doc: dict[str, Any],
    *,
    min_samples: int = DEFAULTS["min_samples"],
    max_cv: float = DEFAULTS["max_cv"],
    min_effect: float = DEFAULTS["min_effect"],
    max_tail_regression: float = DEFAULTS["max_tail_regression"],
    max_counter_regression: float = DEFAULTS["max_counter_regression"],
    max_error_rate: float = DEFAULTS["max_error_rate"],
    allow_noisy: bool = False,
    allow_unpaired: bool = False,
    slo_cfg: dict[str, Any] | None = None,
    iterations: int = 1000,
    provisional_time_budget_minutes: float | None = None,
    measured_minutes_per_repeat: float | None = None,
) -> dict[str, Any]:
    kind = _check_identity_and_schema(baseline_doc, candidate_doc)
    higher_is_better = bool(baseline_doc.get("higher_is_better", False))

    if "run_samples" not in baseline_doc or "run_samples" not in candidate_doc:
        raise ValueError("both artifacts must provide explicit 'run_samples'")
    base_runs = [float(x) for x in baseline_doc["run_samples"]]
    cand_runs = [float(x) for x in candidate_doc["run_samples"]]
    if not base_runs or not cand_runs:
        raise ValueError("run_samples must not be empty")

    base_lat = [float(x) for x in baseline_doc["latency_samples"]] if baseline_doc.get("latency_samples") else None
    cand_lat = [float(x) for x in candidate_doc["latency_samples"]] if candidate_doc.get("latency_samples") else None

    base_run_summary = summarize_series(base_runs)
    cand_run_summary = summarize_series(cand_runs)
    base_lat_summary = summarize_series(base_lat) if base_lat else None
    cand_lat_summary = summarize_series(cand_lat) if cand_lat else None

    warnings: list[str] = []
    incomplete_reasons: list[str] = []
    accepted_trades: list[str] = []

    gates_relaxed = (
        min_samples < DEFAULTS["min_samples"]
        or max_cv > DEFAULTS["max_cv"]
        or min_effect < DEFAULTS["min_effect"]
        or max_tail_regression > DEFAULTS["max_tail_regression"]
        or max_counter_regression > DEFAULTS["max_counter_regression"]
        or max_error_rate > DEFAULTS["max_error_rate"]
        or allow_noisy
        or allow_unpaired
    )

    for side_name, doc in (("baseline", baseline_doc), ("candidate", candidate_doc)):
        if not (doc.get("git_sha") or doc.get("image_digest")):
            incomplete_reasons.append(f"{side_name} missing git_sha or image_digest")
        if not doc.get("run_sample_statistic"):
            incomplete_reasons.append(f"{side_name} missing run_sample_statistic")

    provisional_signoff = _provisional_signoff_terms(
        min(len(base_runs), len(cand_runs)), min_samples, provisional_time_budget_minutes, measured_minutes_per_repeat
    )
    if provisional_signoff:
        if provisional_signoff["repeat_count"] < provisional_signoff["repeats_affordable"]:
            incomplete_reasons.append(
                f"provisional run stopped early ({provisional_signoff['repeat_count']} repeats < {provisional_signoff['repeats_affordable']} affordable in the time budget)"
            )
    elif len(base_runs) < min_samples or len(cand_runs) < min_samples:
        incomplete_reasons.append(f"run_samples below minimum ({len(base_runs)}, {len(cand_runs)} < {min_samples})")
    if not baseline_doc.get("warmup_discarded", False) or not candidate_doc.get("warmup_discarded", False):
        incomplete_reasons.append("warmup_discarded must be true on both sides")

    # Durable-storage check applies to every kind except microbench (stateless targets use storage_backend: "not_applicable" + storage_na_reason).
    storage_na_notes: list[str] = []
    if kind != "microbench":
        for side_name, doc in (("baseline", baseline_doc), ("candidate", candidate_doc)):
            backend = str(doc.get("storage_backend", "")).strip().lower()
            if backend == "not_applicable":
                reason = str(doc.get("storage_na_reason", "")).strip()
                if not reason:
                    incomplete_reasons.append(
                        f"{side_name} declared storage_backend='not_applicable' without required storage_na_reason"
                    )
                else:
                    storage_na_notes.append(f"{side_name}: {reason}")
            elif backend in MOCK_BACKENDS or doc.get("storage_durable") is not True:
                incomplete_reasons.append(
                    f"{side_name} ({kind}) must declare non-mock storage_backend and storage_durable: true (or storage_backend: 'not_applicable' with storage_na_reason)"
                )

    # closed_loop_throughput must be higher_is_better == True (cannot hide lower-is-better latency).
    if kind == "closed_loop_throughput" and not higher_is_better:
        incomplete_reasons.append(
            "closed_loop_throughput requires higher_is_better: true (concurrent service latency must use open_loop_service)"
        )

    # sequential_lifecycle must declare concurrency == 1.
    if kind == "sequential_lifecycle":
        for side_name, doc in (("baseline", baseline_doc), ("candidate", candidate_doc)):
            if doc.get("concurrency") != 1:
                incomplete_reasons.append(
                    f"{side_name} sequential_lifecycle must declare concurrency == 1 (concurrent service latency must use open_loop_service)"
                )

    # Strict open_loop_service checks (offered_rate > 0, required counters).
    if kind == "open_loop_service":
        for side_name, doc in (("baseline", baseline_doc), ("candidate", candidate_doc)):
            if doc.get("open_loop") is not True:
                incomplete_reasons.append(f"{side_name} open_loop must be true for open_loop_service")
            for req_key in ("offered_rate", "achieved_rate", "dropped_iterations", "error_count"):
                if req_key not in doc or doc[req_key] is None:
                    incomplete_reasons.append(f"{side_name} missing required open_loop_service field '{req_key}'")
            if doc.get("offered_rate") is not None and float(doc["offered_rate"]) <= 0.0:
                incomplete_reasons.append(f"{side_name} offered_rate must be > 0 for open_loop_service")
            if doc.get("dropped_iterations") is not None and int(doc["dropped_iterations"]) > 0:
                incomplete_reasons.append(
                    f"{side_name} dropped_iterations={doc['dropped_iterations']} (generator saturated)"
                )
            if doc.get("offered_rate") and float(doc["offered_rate"]) > 0 and doc.get("achieved_rate") is not None:
                if float(doc["achieved_rate"]) < 0.98 * float(doc["offered_rate"]):
                    incomplete_reasons.append(
                        f"{side_name} achieved_rate ({doc['achieved_rate']}) < 98% of offered_rate ({doc['offered_rate']})"
                    )
            counters_map = doc.get("counters") or {}
            for req_c in REQUIRED_SERVICE_COUNTERS:
                if req_c not in counters_map:
                    incomplete_reasons.append(f"{side_name} missing required open_loop_service counter '{req_c}'")

    # Error-rate check (if BOTH exceed ceiling and candidate improved -> incomplete, not regressed)
    b_bad, b_tot = _error_counts(baseline_doc, len(base_lat) if base_lat else len(base_runs))
    c_bad, c_tot = _error_counts(candidate_doc, len(cand_lat) if cand_lat else len(cand_runs))
    base_err_rate = b_bad / b_tot
    cand_err_rate = c_bad / c_tot
    err_p = _error_regression_pvalue(b_bad, b_tot, c_bad, c_tot)
    error_regressed = False
    if cand_err_rate > base_err_rate and err_p < 0.05:
        error_regressed = True
    elif cand_err_rate > max_error_rate:
        if base_err_rate > max_error_rate and cand_err_rate <= base_err_rate:
            incomplete_reasons.append(
                f"both baseline ({base_err_rate:.2%}) and candidate ({cand_err_rate:.2%}) exceed max_error_rate ({max_error_rate:.2%})"
            )
        else:
            error_regressed = True

    # Pairing & p50 analysis
    same_pair = bool(baseline_doc.get("interleaved_pair_id")) and (
        baseline_doc.get("interleaved_pair_id") == candidate_doc.get("interleaved_pair_id")
    )
    if not same_pair:
        msg = "runs lack matching interleaved_pair_id"
        (warnings if allow_unpaired else incomplete_reasons).append(msg)

    high_dispersion_msg: str | None = None
    if same_pair and len(base_runs) == len(cand_runs):
        speedup_p50, p50_lo, p50_hi, p_value, paired_log_sd = paired_ratio_analysis(
            list(zip(base_runs, cand_runs)), higher_is_better=higher_is_better, iterations=iterations
        )
        analysis_mode = "paired"
        if paired_log_sd > max_cv:
            high_dispersion_msg = f"high paired log-ratio dispersion ({paired_log_sd:.3f} > {max_cv})"
    else:
        speedup_p50, p50_lo, p50_hi = bootstrap_speedup_ci(
            base_runs, cand_runs, statistics.median, higher_is_better=higher_is_better, iterations=iterations
        )
        p_value = permutation_pvalue(base_runs, cand_runs, iterations=iterations)
        analysis_mode = "unpaired"
        if (base_run_summary["cv"] or 0.0) > max_cv or (cand_run_summary["cv"] or 0.0) > max_cv:
            high_dispersion_msg = f"high run CV (baseline={base_run_summary['cv']:.3f}, candidate={cand_run_summary['cv']:.3f}, max={max_cv})"

    # Downgrade dispersion to warning when p50_lo >= 1 + min_effect (large win near noise floor).
    if high_dispersion_msg:
        if allow_noisy or (p50_lo is not None and p50_lo >= 1.0 + min_effect):
            warnings.append(high_dispersion_msg + " (downgraded to warning because p50 lower CI clearly exceeds min_effect)" if not allow_noisy else high_dispersion_msg)
        else:
            incomplete_reasons.append(high_dispersion_msg)

    # Exact order-statistic tail CI on full sorted samples (no subsample cap).
    tail_checks: list[dict[str, Any]] = []
    tail_status = "skipped"
    tail_samples_needed: int | None = None
    if kind != "microbench":
        b_tail_src = sorted(base_lat if base_lat is not None else base_runs)
        c_tail_src = sorted(cand_lat if cand_lat is not None else cand_runs)
        n_tail = min(len(b_tail_src), len(c_tail_src))
        quantiles = _select_tail_quantiles(n_tail, higher_is_better)
        if not quantiles:
            if kind == "open_loop_service":
                incomplete_reasons.append(
                    f"open_loop_service has no gateable tail quantile (min tail samples={n_tail}; need >= 100 for p90, >= 1000 for p99)"
                )
            else:
                warnings.append(f"insufficient samples ({n_tail}) for tail quantile gate")
            tail_status = "underpowered"
            tail_samples_needed = 200 if higher_is_better else 1000
        else:
            tail_status = "passed"
            bound = 1.0 / max_tail_regression
            max_needed = n_tail
            for name, q in quantiles:
                pt, lo, hi, needed = _tail_order_stat_ratio_ci(
                    b_tail_src, c_tail_src, q, higher_is_better=higher_is_better
                )
                max_needed = max(max_needed, needed)
                if lo is None or hi is None:
                    q_status = "inconclusive"
                elif hi < bound:
                    q_status = "regressed"
                elif lo >= bound:
                    q_status = "passed"
                else:
                    q_status = "inconclusive"
                tail_checks.append(
                    {"quantile": name, "speedup": pt, "ci95": [lo, hi], "bound": bound, "status": q_status}
                )
                if q_status == "regressed":
                    tail_status = "regressed"
                elif q_status == "inconclusive" and tail_status != "regressed":
                    tail_status = "inconclusive"
            tail_samples_needed = max_needed

    # Counters check (zero baseline, direction, per-counter budgets echoed in output)
    counter_diffs: dict[str, dict[str, Any]] = {}
    base_counters = baseline_doc.get("counters") or {}
    cand_counters = candidate_doc.get("counters") or {}
    missing_keys = set(base_counters) ^ set(cand_counters)
    if missing_keys:
        incomplete_reasons.append(f"counter keys present on only one side: {sorted(missing_keys)}")
    counter_budgets = (slo_cfg or {}).get("counters", {})
    counter_regressed = False
    for key in sorted(set(base_counters) & set(cand_counters)):
        b_val = float(base_counters[key])
        c_val = float(cand_counters[key])
        budget = counter_budgets.get(key, {})
        direction = budget.get("direction", "lower")
        tol = float(budget.get("max_ratio", max_counter_regression))
        abs_tol = float(budget.get("abs_tol", 0.0))
        abs_max = budget.get("abs_max")
        abs_min = budget.get("abs_min")

        regressed_flag = False
        if direction == "higher":
            if b_val > 0 and c_val < (b_val / tol) - abs_tol:
                regressed_flag = True
            if abs_min is not None and c_val < float(abs_min):
                regressed_flag = True
        else:
            if b_val == 0.0:
                if c_val > abs_tol:
                    regressed_flag = True
            elif c_val > b_val * tol + abs_tol:
                regressed_flag = True
            if abs_max is not None and c_val > float(abs_max):
                regressed_flag = True

        ratio = _safe_ratio(b_val, c_val) if direction == "lower" else _safe_ratio(c_val, b_val)
        counter_diffs[key] = {
            "baseline": b_val,
            "candidate": c_val,
            "direction": direction,
            "improvement_ratio": ratio,
            "regressed": regressed_flag,
        }
        if regressed_flag:
            counter_regressed = True
            warnings.append(f"counter '{key}' regressed ({direction}-is-better): {b_val} -> {c_val}")
        elif key in counter_budgets and ((direction == "lower" and c_val > b_val) or (direction == "higher" and c_val < b_val)):
            accepted_trades.append(f"accepted trade on '{key}': {b_val} -> {c_val} (within budget)")

    base_slo_zone, base_slo_pass, _ = evaluate_slo(
        base_run_summary, base_lat_summary, slo_cfg, higher_is_better=higher_is_better
    )
    slo_zone, slo_pass, slo_reasons = evaluate_slo(
        cand_run_summary, cand_lat_summary, slo_cfg, higher_is_better=higher_is_better
    )
    slo_regressed = (base_slo_pass is True and slo_pass is False)

    if incomplete_reasons:
        status = "incomplete"
    else:
        status = "provisional" if provisional_signoff else "complete"
    # The sign test cannot reach p < 0.05 below 6 pairs, so provisional verdicts rest on effect size and CI direction.
    p_value_gate_met = provisional_signoff is not None or p_value < 0.05
    low_band = 1.0 / (1.0 + min_effect)
    high_band = 1.0 + min_effect

    if status == "incomplete":
        verdict = "inconclusive"
    elif error_regressed or tail_status == "regressed" or counter_regressed or slo_regressed:
        verdict = "regressed"
    elif speedup_p50 is None or p50_lo is None or p50_hi is None:
        verdict = "inconclusive"
    elif p_value_gate_met and p50_hi < 1.0 and speedup_p50 <= low_band:
        verdict = "regressed"
    elif tail_status == "inconclusive" and not provisional_signoff:
        verdict = "inconclusive"
    elif p_value_gate_met and p50_lo > 1.0 and speedup_p50 >= high_band:
        verdict = "improved"
    elif p50_lo >= low_band and p50_hi <= high_band:
        verdict = "no_change"
    else:
        verdict = "inconclusive"
    if provisional_signoff and verdict in {"improved", "no_change"}:
        verdict = f"provisional_{verdict}"

    return {
        "schema_version": 1,
        "benchmark_kind": kind,
        "metric_name": baseline_doc["metric_name"],
        "workload_id": baseline_doc["workload_id"],
        "measurement_status": status,
        "verdict": verdict,
        "analysis_mode": analysis_mode,
        "gates_relaxed": gates_relaxed,
        "provisional_signoff": provisional_signoff,
        "gate_parameters": {
            "min_samples": min_samples,
            "max_cv": max_cv,
            "min_effect": min_effect,
            "max_tail_regression": max_tail_regression,
            "max_counter_regression": max_counter_regression,
            "max_error_rate": max_error_rate,
            "allow_noisy": allow_noisy,
            "allow_unpaired": allow_unpaired,
            "counter_budgets": counter_budgets,
        },
        "incomplete_reasons": incomplete_reasons,
        "warnings": warnings,
        "accepted_trades": accepted_trades,
        "unit": baseline_doc["unit"],
        "higher_is_better": higher_is_better,
        "run_summary": {"baseline": base_run_summary, "candidate": cand_run_summary},
        "latency_summary": {"baseline": base_lat_summary, "candidate": cand_lat_summary},
        "speedup_p50": speedup_p50,
        "speedup_p50_ci95": [p50_lo, p50_hi],
        "p_value": p_value,
        "tail_status": tail_status,
        "tail_samples_needed": tail_samples_needed,
        "tail_checks": tail_checks,
        "error_rates": {"baseline": base_err_rate, "candidate": cand_err_rate, "p_value": err_p, "regressed": error_regressed},
        "counter_regressed": counter_regressed,
        "counter_diffs": counter_diffs,
        "slo_zone": slo_zone,
        "slo_pass": slo_pass,
        "slo_regressed": slo_regressed,
        "slo_reasons": slo_reasons,
        "storage_na_notes": storage_na_notes,
    }


def _fmt_opt(val: float | None) -> str:
    return "n/a" if val is None else f"{val:.3f}"


def render_markdown(report: dict[str, Any]) -> str:
    unit = report["unit"]
    b = report["run_summary"]["baseline"]
    c = report["run_summary"]["candidate"]
    ci = report["speedup_p50_ci95"]
    lines = [
        f"## Performance Comparison (`verdict: {report['verdict']}`, `measurement_status: {report['measurement_status']}`, kind: `{report['benchmark_kind']}`, mode: `{report['analysis_mode']}`)",
        "",
        f"- **Metric:** `{report['metric_name']}` ({unit}) | **Workload ID:** `{report['workload_id']}` | **Gates Relaxed:** `{report['gates_relaxed']}`",
        f"- **SLO Zone:** `{report['slo_zone']}` (`slo_pass: {report['slo_pass']}`, `slo_regressed: {report['slo_regressed']}`)",
        "",
        f"| Run Aggregate ({unit}) | Baseline (n={int(b['n'])}) | Candidate (n={int(c['n'])}) | Speedup (95% CI) |",
        "| --- | ---: | ---: | ---: |",
        f"| p50 | {_fmt_opt(b['p50'])} | {_fmt_opt(c['p50'])} | **{_fmt_opt(report['speedup_p50'])}x** [{_fmt_opt(ci[0])}x, {_fmt_opt(ci[1])}x] (p={report['p_value']:.4f}) |",
        f"| mean (CV) | {b['mean']:.3f} ({b['cv']:.2%}) | {c['mean']:.3f} ({c['cv']:.2%}) | min_effect={report['gate_parameters']['min_effect']:.1%} |",
    ]
    provisional = report["provisional_signoff"]
    if provisional:
        lines.insert(
            4,
            f"- **PROVISIONAL sign-off terms:** {provisional['repeat_count']} of {provisional['strict_repeat_count']} strict repeats | "
            f"time budget {provisional['time_budget_minutes']:g} min | {provisional['measured_minutes_per_repeat']:g} min per repeat",
        )
    if report["tail_checks"]:
        lines.extend(["", f"### Tail Non-Inferiority Checks (`tail_status: {report['tail_status']}`, `tail_samples_needed: {report['tail_samples_needed']}`)", "", "| Quantile | Speedup | 95% CI | Min Bound | Status |", "| --- | ---: | ---: | ---: | --- |"])
        for t in report["tail_checks"]:
            lines.append(
                f"| `{t['quantile']}` | {_fmt_opt(t['speedup'])}x | [{_fmt_opt(t['ci95'][0])}x, {_fmt_opt(t['ci95'][1])}x] | {t['bound']:.3f}x | `{t['status']}` |"
            )
    if report["counter_diffs"]:
        lines.extend(["", "### Resource Counters", "", "| Counter | Direction | Baseline | Candidate | Ratio | Regressed |", "| --- | --- | ---: | ---: | ---: | --- |"])
        for k, v in report["counter_diffs"].items():
            lines.append(
                f"| `{k}` | {v['direction']} | {v['baseline']:.2f} | {v['candidate']:.2f} | {_fmt_opt(v['improvement_ratio'])}x | `{v['regressed']}` |"
            )
    if report.get("storage_na_notes"):
        lines.extend(["", "### Storage Not-Applicable Notes"])
        lines.extend(f"- {n}" for n in report["storage_na_notes"])
    if report["accepted_trades"]:
        lines.extend(["", "### Accepted Trades"])
        lines.extend(f"- {t}" for t in report["accepted_trades"])
    if report["incomplete_reasons"]:
        lines.extend(["", "### Incomplete Gate Failures (DO NOT PROMOTE)"])
        lines.extend(f"- {r}" for r in report["incomplete_reasons"])
    if report["warnings"]:
        lines.extend(["", "### Measurement Warnings"])
        lines.extend(f"- {w}" for w in report["warnings"])
    lines.extend(
        [
            "",
            "### What This Run Does NOT Establish",
            "- Correctness equivalence (must be paired with `tools/diff_validate.py` + A/A-frozen rules and invariant checks).",
            "- Behavior outside the tested dataset size, history depth, arrival rate, storage backend, and environment.",
        ]
    )
    if provisional:
        lines.append("- Statistical significance or tail confidence (provisional: the full repeat count did not fit the time budget).")
    return "\n".join(lines) + "\n"


def _load_paired_file(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    pairs = doc.get("pairs") or []
    if not pairs:
        raise ValueError("paired file must contain non-empty 'pairs'")
    pair_id = doc.get("interleaved_pair_id") or path.stem
    common = {k: v for k, v in doc.items() if k != "pairs"}
    base_doc = dict(common, label="baseline", interleaved_pair_id=pair_id, run_samples=[p["baseline"] for p in pairs])
    cand_doc = dict(common, label="candidate", interleaved_pair_id=pair_id, run_samples=[p["candidate"] for p in pairs])
    return base_doc, cand_doc


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, nargs="?", default=None)
    parser.add_argument("candidate", type=Path, nargs="?", default=None)
    parser.add_argument("--paired", type=Path, default=None)
    parser.add_argument("--stages", type=Path, default=None)
    parser.add_argument("--gate", choices=("promote", "regression", "aa"), default="promote")
    parser.add_argument("--min-samples", type=int, default=DEFAULTS["min_samples"])
    parser.add_argument("--max-cv", type=float, default=DEFAULTS["max_cv"])
    parser.add_argument("--min-effect", type=float, default=DEFAULTS["min_effect"])
    parser.add_argument("--max-tail-regression", type=float, default=DEFAULTS["max_tail_regression"])
    parser.add_argument("--max-counter-regression", type=float, default=DEFAULTS["max_counter_regression"])
    parser.add_argument("--max-error-rate", type=float, default=DEFAULTS["max_error_rate"])
    parser.add_argument("--allow-noisy", action="store_true")
    parser.add_argument("--allow-unpaired", action="store_true")
    parser.add_argument(
        "--provisional-time-budget-minutes",
        type=float,
        default=None,
        help="benchmark time budget declared before the runs; refused when the full repeat count fits it",
    )
    parser.add_argument(
        "--measured-minutes-per-repeat",
        type=float,
        default=None,
        help="measured wall minutes for one baseline + candidate repeat, including resets and all stages",
    )
    parser.add_argument("--slo-json", type=Path, default=None)
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    args = parser.parse_args(argv)
    provisional_args = (args.provisional_time_budget_minutes, args.measured_minutes_per_repeat)
    if any(value is not None for value in provisional_args):
        if None in provisional_args:
            parser.error("--provisional-time-budget-minutes and --measured-minutes-per-repeat must be used together")
        if args.gate != "promote":
            parser.error("provisional sign-off applies only to --gate promote")
    return args


def _exit_code_for_verdict(verdict: str, gate: str, gates_relaxed: bool) -> int:
    if gates_relaxed:
        return 1
    if gate == "promote":
        return 0 if verdict in {"improved", "provisional_improved"} else 1
    if gate == "aa":
        # A/A calibration passes when complete and not statistically regressed/improved (no_change, or inconclusive only due to wide tail CI with p_value >= 0.05 handled in main)
        return 0 if verdict == "no_change" else 1
    return 0 if verdict in {"improved", "no_change", "provisional_improved", "provisional_no_change"} else 1


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    slo_cfg = json.loads(args.slo_json.read_text(encoding="utf-8")) if args.slo_json else None

    if args.stages is not None:
        stages = json.loads(args.stages.read_text(encoding="utf-8"))
        if not stages:
            raise ValueError("--stages manifest must not be empty")
        reports: list[dict[str, Any]] = []
        all_passed = True
        has_target = False
        for entry in stages:
            b_doc = json.loads(Path(entry["baseline"]).read_text(encoding="utf-8"))
            c_doc = json.loads(Path(entry["candidate"]).read_text(encoding="utf-8"))
            rep = compare_runs(
                b_doc,
                c_doc,
                min_samples=args.min_samples,
                max_cv=args.max_cv,
                min_effect=args.min_effect,
                max_tail_regression=args.max_tail_regression,
                max_counter_regression=args.max_counter_regression,
                max_error_rate=args.max_error_rate,
                allow_noisy=args.allow_noisy,
                allow_unpaired=args.allow_unpaired,
                slo_cfg=slo_cfg,
                provisional_time_budget_minutes=args.provisional_time_budget_minutes,
                measured_minutes_per_repeat=args.measured_minutes_per_repeat,
            )
            rep["stage"] = entry.get("stage", "unnamed")
            is_target = bool(entry.get("target", False))
            if is_target:
                has_target = True
            stage_gate = "promote" if (args.gate == "promote" and is_target) else "regression"
            stage_ok = _exit_code_for_verdict(rep["verdict"], stage_gate, rep["gates_relaxed"]) == 0
            rep["stage_passed"] = stage_ok
            if not stage_ok:
                all_passed = False
            reports.append(rep)
        if args.gate == "promote" and not has_target:
            all_passed = False
        out = {"schema_version": 1, "stages": reports, "passed": all_passed}
        if args.json_out:
            args.json_out.write_text(json.dumps(out, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        print(json.dumps(out, indent=2, allow_nan=False))
        return 0 if all_passed else 1

    if args.paired is not None:
        base_doc, cand_doc = _load_paired_file(args.paired)
    elif args.baseline is not None and args.candidate is not None:
        base_doc = json.loads(args.baseline.read_text(encoding="utf-8"))
        cand_doc = json.loads(args.candidate.read_text(encoding="utf-8"))
    else:
        raise SystemExit("provide either <baseline> <candidate>, --paired <file>, or --stages <file>")

    report = compare_runs(
        base_doc,
        cand_doc,
        min_samples=args.min_samples,
        max_cv=args.max_cv,
        min_effect=args.min_effect,
        max_tail_regression=args.max_tail_regression,
        max_counter_regression=args.max_counter_regression,
        max_error_rate=args.max_error_rate,
        allow_noisy=args.allow_noisy,
        allow_unpaired=args.allow_unpaired,
        slo_cfg=slo_cfg,
        provisional_time_budget_minutes=args.provisional_time_budget_minutes,
        measured_minutes_per_repeat=args.measured_minutes_per_repeat,
    )
    if args.json_out:
        args.json_out.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    if args.format == "json":
        print(json.dumps(report, indent=2, allow_nan=False))
    else:
        print(render_markdown(report))
    if args.gate == "aa":
        # Explicit A/A calibration gate: must be complete, not relaxed, p50 unbiased (p >= 0.05), zero tail/error/counter regressions
        aa_ok = (
            report["measurement_status"] == "complete"
            and not report["gates_relaxed"]
            and report["p_value"] >= 0.05
            and report["tail_status"] != "regressed"
            and not report["error_rates"]["regressed"]
            and not report["counter_regressed"]
        )
        return 0 if aa_ok else 1
    return _exit_code_for_verdict(report["verdict"], args.gate, report["gates_relaxed"])


if __name__ == "__main__":
    raise SystemExit(main())
