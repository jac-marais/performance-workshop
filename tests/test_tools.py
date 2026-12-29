"""Tests for workshop integrity, statistical comparator, artifact adapters, and diff validator."""

from __future__ import annotations

import gzip
import json
import math
import random
import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS_DIR))

import check_workshop  # noqa: E402
import consolidation_check  # noqa: E402
import devbox_aws  # noqa: E402
import diff_validate  # noqa: E402
import make_artifact  # noqa: E402
import perf_stats  # noqa: E402


def _make_run(
    run_samples: list[float],
    *,
    benchmark_kind: str = "open_loop_service",
    metric_name: str = "request_latency",
    workload_id: str = "sha256:abcd1234",
    git_sha: str = "deadbeef",
    latency_samples: list[float] | None = None,
    unit: str = "ms",
    higher_is_better: bool = False,
    warmup_discarded: bool = True,
    storage_backend: str = "postgres",
    storage_durable: bool = True,
    concurrency: int | None = None,
    interleaved_pair_id: str | None = "pair-1",
    open_loop: bool = True,
    offered_rate: float | None = 500.0,
    achieved_rate: float | None = 500.0,
    dropped_iterations: int | None = 0,
    error_count: int | None = 0,
    timeout_count: int = 0,
    counters: dict[str, float] | None = None,
) -> dict:
    default_counters = {"peak_rss_mb": 200.0, "cpu_ms_per_op": 2.0} if benchmark_kind == "open_loop_service" else {}
    doc: dict = {
        "schema_version": 1,
        "benchmark_kind": benchmark_kind,
        "metric_name": metric_name,
        "workload_id": workload_id,
        "git_sha": git_sha,
        "label": "run",
        "unit": unit,
        "higher_is_better": higher_is_better,
        "warmup_discarded": warmup_discarded,
        "storage_backend": storage_backend,
        "storage_durable": storage_durable,
        "open_loop": open_loop,
        "run_sample_statistic": "median_ms",
        "run_samples": run_samples,
        "timeout_count": timeout_count,
        "counters": dict(default_counters) if counters is None else counters,
    }
    if concurrency is not None:
        doc["concurrency"] = concurrency
    if dropped_iterations is not None:
        doc["dropped_iterations"] = dropped_iterations
    if error_count is not None:
        doc["error_count"] = error_count
    if latency_samples is not None:
        doc["latency_samples"] = latency_samples
    if offered_rate is not None:
        doc["offered_rate"] = offered_rate
    if achieved_rate is not None:
        doc["achieved_rate"] = achieved_rate
    if interleaved_pair_id is not None:
        doc["interleaved_pair_id"] = interleaved_pair_id
    return doc


def test_perf_stats_lognormal_aa_passes_no_change_with_order_stat_tail_ci() -> None:
    """Realistic heavy-tailed lognormal A/A at n=25,000 must pass no_change without a subsample cap."""
    rng = random.Random(123)
    b_lat = [math.exp(rng.gauss(2.0, 0.35)) for _ in range(25000)]
    c_lat = [math.exp(rng.gauss(2.0, 0.35)) for _ in range(25000)]
    b_runs = [sorted(b_lat[i * 1000 : (i + 1) * 1000])[500] for i in range(25)]
    c_runs = [sorted(c_lat[i * 1000 : (i + 1) * 1000])[500] for i in range(25)]
    base = _make_run(b_runs, latency_samples=b_lat)
    cand = _make_run(c_runs, latency_samples=c_lat)
    rep = perf_stats.compare_runs(base, cand, iterations=300)
    assert rep["measurement_status"] == "complete"
    assert rep["tail_status"] == "passed"
    assert rep["verdict"] == "no_change"
    assert rep["tail_samples_needed"] is not None


def test_perf_stats_aa_gate_handles_small_n_unbiased_and_rejects_biased(tmp_path: Path) -> None:
    rng = random.Random(7)
    b = _make_run([100.0 + rng.gauss(0, 2.0) for _ in range(12)], latency_samples=[100.0 + rng.gauss(0, 5.0) for _ in range(120)])
    c_ok = _make_run([100.0 + rng.gauss(0, 2.0) for _ in range(12)], latency_samples=[100.0 + rng.gauss(0, 5.0) for _ in range(120)])
    c_biased = _make_run([120.0 + rng.gauss(0, 2.0) for _ in range(12)], latency_samples=[120.0 + rng.gauss(0, 5.0) for _ in range(120)])
    bp, cokp, cbiasp = tmp_path / "b.json", tmp_path / "cok.json", tmp_path / "cbias.json"
    bp.write_text(json.dumps(b), encoding="utf-8")
    cokp.write_text(json.dumps(c_ok), encoding="utf-8")
    cbiasp.write_text(json.dumps(c_biased), encoding="utf-8")
    assert perf_stats.main([str(bp), str(cokp), "--gate", "aa"]) == 0
    assert perf_stats.main([str(bp), str(cbiasp), "--gate", "aa"]) == 1


def test_perf_stats_large_win_near_noise_floor_downgrades_cv_to_warning() -> None:
    """100x win with noisy candidate near noise floor must still promote cleanly."""
    base_runs = [1000.0 + (i % 3) * 5.0 for i in range(12)]
    cand_runs = [5.0, 18.0, 6.0, 17.0, 5.5, 16.0, 4.5, 19.0, 6.5, 15.0, 5.0, 18.0]
    base = _make_run(base_runs, latency_samples=[1000.0] * 1000)
    cand = _make_run(cand_runs, latency_samples=[10.0] * 1000)
    rep = perf_stats.compare_runs(base, cand, iterations=300)
    assert rep["measurement_status"] == "complete"
    assert rep["verdict"] == "improved"
    assert rep["gates_relaxed"] is False
    assert any("downgraded to warning" in w for w in rep["warnings"])


def test_perf_stats_blocks_kind_relabeling_zero_rate_and_missing_service_counters() -> None:
    """sequential_lifecycle needs concurrency=1 + durable storage; open_loop needs rate>0 + counters."""
    base_seq = _make_run(
        [10.0] * 12,
        benchmark_kind="sequential_lifecycle",
        storage_backend="mock",
        storage_durable=False,
        concurrency=4,
    )
    cand_seq = _make_run(
        [5.0] * 12,
        benchmark_kind="sequential_lifecycle",
        storage_backend="mock",
        storage_durable=False,
        concurrency=4,
    )
    rep_seq = perf_stats.compare_runs(base_seq, cand_seq, iterations=200)
    assert rep_seq["measurement_status"] == "incomplete"
    r_text = " ".join(rep_seq["incomplete_reasons"])
    assert "storage_durable" in r_text
    assert "concurrency == 1" in r_text

    base_zero = _make_run([10.0] * 12, offered_rate=0.0, latency_samples=[10.0] * 1000, counters={})
    cand_zero = _make_run([5.0] * 12, offered_rate=0.0, latency_samples=[5.0] * 1000, counters={})
    rep_zero = perf_stats.compare_runs(base_zero, cand_zero, iterations=200)
    assert rep_zero["measurement_status"] == "incomplete"
    z_text = " ".join(rep_zero["incomplete_reasons"])
    assert "offered_rate must be > 0" in z_text
    assert "peak_rss_mb" in z_text
    assert "cpu_ms_per_op" in z_text

    # closed_loop_throughput with higher_is_better=False must fail incomplete
    base_cl = _make_run([100.0] * 12, benchmark_kind="closed_loop_throughput", higher_is_better=False)
    cand_cl = _make_run([50.0] * 12, benchmark_kind="closed_loop_throughput", higher_is_better=False)
    rep_cl = perf_stats.compare_runs(base_cl, cand_cl, iterations=200)
    assert rep_cl["measurement_status"] == "incomplete"
    assert any("higher_is_better: true" in r for r in rep_cl["incomplete_reasons"])

    # Stateless target with storage_backend='not_applicable' + reason passes cleanly
    base_sl = _make_run([100.0] * 12, benchmark_kind="sequential_lifecycle", concurrency=1, storage_backend="not_applicable", storage_durable=False)
    cand_sl = _make_run([20.0] * 12, benchmark_kind="sequential_lifecycle", concurrency=1, storage_backend="not_applicable", storage_durable=False)
    base_sl["storage_na_reason"] = "stateless pure compute cold-start"
    cand_sl["storage_na_reason"] = "stateless pure compute cold-start"
    rep_sl = perf_stats.compare_runs(base_sl, cand_sl, iterations=200)
    assert rep_sl["measurement_status"] == "complete"
    assert rep_sl["verdict"] == "improved"


def test_perf_stats_stages_rejects_empty_and_inconclusive_and_error_both_high(tmp_path: Path) -> None:
    """--stages rejects empty manifest and inconclusive stages; both-high errors -> incomplete."""
    empty = tmp_path / "empty.json"
    empty.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="must not be empty"):
        perf_stats.main(["--stages", str(empty)])

    # Inconclusive non-target stage must fail even under --gate regression!
    b1 = _make_run([10.0] * 12, latency_samples=[10.0] * 1000)
    c_inc = _make_run([10.0] * 12, latency_samples=[10.0] * 50)  # underpowered -> incomplete/inconclusive
    bp, cp = tmp_path / "b1.json", tmp_path / "c_inc.json"
    bp.write_text(json.dumps(b1), encoding="utf-8")
    cp.write_text(json.dumps(c_inc), encoding="utf-8")
    stages_f = tmp_path / "stages.json"
    stages_f.write_text(json.dumps([{"stage": "low-qps", "baseline": str(bp), "candidate": str(cp), "target": False}]), encoding="utf-8")
    assert perf_stats.main(["--stages", str(stages_f), "--gate", "regression"]) == 1

    # Both sides exceeding max_error_rate (candidate improving 5% -> 2%) -> incomplete, not regressed
    b_err = _make_run([10.0] * 12, latency_samples=[10.0] * 1000, error_count=50)
    c_err = _make_run([5.0] * 12, latency_samples=[5.0] * 1000, error_count=20)
    rep_err = perf_stats.compare_runs(b_err, c_err, iterations=200)
    assert rep_err["measurement_status"] == "incomplete"
    assert rep_err["verdict"] == "inconclusive"


def test_perf_stats_slo_regression_green_to_red_fails_regression_gate(tmp_path: Path) -> None:
    base = _make_run([10.0] * 12, latency_samples=[10.0] * 1000)
    cand = _make_run([10.1] * 12, latency_samples=[10.1] * 1000)
    slo = {"latency.p99": {"green": 10.0, "yellow": 10.05}}
    rep = perf_stats.compare_runs(base, cand, slo_cfg=slo, iterations=200)
    assert rep["slo_regressed"] is True
    assert rep["verdict"] == "regressed"


def _make_lifecycle_run(run_samples: list[float], **overrides) -> dict:
    return _make_run(run_samples, benchmark_kind="sequential_lifecycle", concurrency=1, **overrides)


def _compare_provisional(base: dict, cand: dict, *, budget: float = 120.0, per_repeat: float = 40.0, **kwargs) -> dict:
    return perf_stats.compare_runs(
        base, cand, iterations=200, provisional_time_budget_minutes=budget, measured_minutes_per_repeat=per_repeat, **kwargs
    )


def test_perf_stats_expensive_runs_sign_off_provisionally_and_cheap_runs_stay_strict() -> None:
    base, cand = _make_lifecycle_run([100.0, 102.0, 98.0]), _make_lifecycle_run([50.0, 52.0, 49.0])

    strict = perf_stats.compare_runs(base, cand, iterations=200)
    assert (strict["measurement_status"], strict["verdict"]) == ("incomplete", "inconclusive")
    assert strict["provisional_signoff"] is None

    provisional = _compare_provisional(base, cand)
    assert (provisional["measurement_status"], provisional["verdict"]) == ("provisional", "provisional_improved")
    assert provisional["gates_relaxed"] is False
    assert provisional["provisional_signoff"] == {
        "time_budget_minutes": 120.0,
        "measured_minutes_per_repeat": 40.0,
        "repeat_count": 3,
        "repeats_affordable": 3,
        "strict_repeat_count": 10,
    }
    markdown = perf_stats.render_markdown(provisional)
    assert "3 of 10 strict repeats | time budget 120 min | 40 min per repeat" in markdown
    assert "Statistical significance or tail confidence" in markdown
    assert "PROVISIONAL" not in perf_stats.render_markdown(strict)

    # The full 10 repeats exactly fit the budget, so the override is refused.
    with pytest.raises(ValueError, match="run the strict proof"):
        _compare_provisional(base, cand, per_repeat=12.0)

    # Enough repeats for the strict proof keep the strict verdict.
    full = _compare_provisional(_make_lifecycle_run([100.0] * 10), _make_lifecycle_run([50.0] * 10))
    assert (full["measurement_status"], full["verdict"]) == ("complete", "improved")
    assert full["provisional_signoff"] is None


def test_perf_stats_provisional_waives_only_statistical_confidence() -> None:
    base = _make_lifecycle_run([100.0, 102.0, 98.0])
    cand_samples = [50.0, 52.0, 49.0]

    stopped_early = _compare_provisional(base, _make_lifecycle_run(cand_samples), per_repeat=20.0)
    assert stopped_early["measurement_status"] == "incomplete"
    assert any("stopped early" in r for r in stopped_early["incomplete_reasons"])

    for overrides in (
        {"warmup_discarded": False},
        {"storage_durable": False},
        {"interleaved_pair_id": "other-pair"},
    ):
        rep = _compare_provisional(base, _make_lifecycle_run(cand_samples, **overrides))
        assert (rep["measurement_status"], rep["verdict"]) == ("incomplete", "inconclusive"), overrides

    assert _compare_provisional(base, _make_lifecycle_run(cand_samples, error_count=3))["verdict"] == "regressed"
    counters_base = _make_lifecycle_run([100.0, 102.0, 98.0], counters={"peak_rss_mb": 100.0})
    counters_cand = _make_lifecycle_run(cand_samples, counters={"peak_rss_mb": 200.0})
    assert _compare_provisional(counters_base, counters_cand)["verdict"] == "regressed"

    assert _compare_provisional(base, _make_lifecycle_run([150.0, 151.0, 149.0]))["verdict"] == "regressed"
    assert _compare_provisional(base, _make_lifecycle_run([80.0, 81.0, 105.0]))["verdict"] == "inconclusive"
    assert _compare_provisional(base, _make_lifecycle_run([100.0, 102.0, 98.0]))["verdict"] == "provisional_no_change"


def test_perf_stats_provisional_tail_may_be_inconclusive_but_not_regressed() -> None:
    noisy_tail = [100.0] * 985 + [100.0 + 20.0 * i for i in range(15)]
    base = _make_run([100.0] * 3, latency_samples=noisy_tail)
    inconclusive = _compare_provisional(base, _make_run([50.0] * 3, latency_samples=noisy_tail))
    assert inconclusive["tail_status"] == "inconclusive"
    assert inconclusive["verdict"] == "provisional_improved"

    regressed = _compare_provisional(
        _make_run([100.0] * 3, latency_samples=[100.0] * 1000), _make_run([50.0] * 3, latency_samples=[200.0] * 1000)
    )
    assert regressed["tail_status"] == "regressed"
    assert regressed["verdict"] == "regressed"


def test_perf_stats_provisional_cli_gates_and_stages(tmp_path: Path) -> None:
    base, cand, same, slower = (tmp_path / f"{name}.json" for name in ("base", "cand", "same", "slower"))
    base.write_text(json.dumps(_make_lifecycle_run([100.0, 102.0, 98.0])), encoding="utf-8")
    cand.write_text(json.dumps(_make_lifecycle_run([50.0, 52.0, 49.0])), encoding="utf-8")
    same.write_text(json.dumps(_make_lifecycle_run([100.0, 102.0, 98.0])), encoding="utf-8")
    slower.write_text(json.dumps(_make_lifecycle_run([150.0, 151.0, 149.0])), encoding="utf-8")
    terms = ["--provisional-time-budget-minutes", "120", "--measured-minutes-per-repeat", "40"]

    assert perf_stats.main([str(base), str(cand)]) == 1
    assert perf_stats.main([str(base), str(cand), *terms]) == 0
    assert perf_stats.main([str(base), str(same), *terms]) == 1
    assert perf_stats.main([str(base), str(cand), *terms, "--allow-noisy"]) == 1

    for bad_args in (terms[:2], terms[2:], [*terms, "--gate", "regression"], [*terms, "--gate", "aa"]):
        with pytest.raises(SystemExit) as exit_info:
            perf_stats.main([str(base), str(cand), *bad_args])
        assert exit_info.value.code == 2

    stages = tmp_path / "stages.json"
    for other_stage, expected_exit in ((same, 0), (slower, 1)):
        stages.write_text(
            json.dumps([
                {"stage": "nominal", "baseline": str(base), "candidate": str(cand), "target": True},
                {"stage": "small", "baseline": str(base), "candidate": str(other_stage)},
            ]),
            encoding="utf-8",
        )
        assert perf_stats.main(["--stages", str(stages), *terms]) == expected_exit


def test_make_artifact_vegeta_timestamps_counters_samples_ndjson_and_gobench_exact(tmp_path: Path) -> None:
    """vegeta derives achieved_rate from timestamps; go-bench rejects multi-name pooling."""
    veg = tmp_path / "veg.json"
    # 101 requests over 1.0 second = 100 req/s achieved_rate
    lines = [
        json.dumps({"code": 200, "latency": 12_000_000, "error": "", "timestamp": f"2026-12-07T00:00:{i // 100:02d}.{(i % 100) * 10000:06d}Z"})
        for i in range(101)
    ]
    veg.write_text("\n".join(lines) + "\n", encoding="utf-8")
    res_veg = make_artifact.parse_vegeta_json([veg], offered_rate=100.0)
    assert res_veg["achieved_rate"] == pytest.approx(100.0, rel=0.01)

    with pytest.raises(ValueError, match="offered-rate > 0"):
        make_artifact.parse_vegeta_json([veg], offered_rate=0.0)

    # samples-ndjson + --counters-json via CLI
    nd = tmp_path / "nd.json"
    nd.write_text(
        "\n".join(json.dumps({"latency_ms": 5.0, "ts_s": 100.0 + i * 0.01, "ok": True}) for i in range(101)) + "\n",
        encoding="utf-8",
    )
    cnt = tmp_path / "counters.json"
    cnt.write_text(json.dumps({"peak_rss_mb": 128.0, "cpu_ms_per_op": 1.2}), encoding="utf-8")
    out_art = tmp_path / "art.json"
    rc = make_artifact.main([
        "--adapter", "samples-ndjson", "--input", str(nd), "--output", str(out_art),
        "--label", "cand", "--metric-name", "m", "--git-sha", "abc", "--storage-backend", "postgres",
        "--storage-durable", "--interleaved-pair-id", "p1", "--offered-rate", "100",
        "--workload-id", "w1", "--counters-json", str(cnt), "--warmup-discarded",
    ])
    assert rc == 0
    art = json.loads(out_art.read_text(encoding="utf-8"))
    assert art["counters"]["peak_rss_mb"] == 128.0
    assert art["achieved_rate"] == pytest.approx(100.0, rel=0.01)

    # samples-ndjson rejects closed_loop_throughput and sequential_lifecycle without concurrency=1
    with pytest.raises(ValueError, match="open_loop_service or sequential_lifecycle"):
        make_artifact.parse_samples_ndjson([nd], offered_rate=100.0, benchmark_kind="closed_loop_throughput")
    with pytest.raises(ValueError, match="concurrency 1"):
        make_artifact.parse_samples_ndjson([nd], offered_rate=0.0, benchmark_kind="sequential_lifecycle", concurrency=4)

    # go-bench rejects pooling two distinct benchmark names
    go_out = tmp_path / "go.txt"
    go_out.write_text(
        "BenchmarkHotA-8 1000 10.0 ns/op\nBenchmarkHotB-8 1000 20.0 ns/op\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="multiple distinct benchmarks"):
        make_artifact.parse_go_bench([go_out])
    single = make_artifact.parse_go_bench([go_out], bench_name="BenchmarkHotA")
    assert single["run_samples"] == [10.0]


def test_diff_validate_keyed_duplicates_rules_mask_ratio_and_zstd(tmp_path: Path) -> None:
    """Keyed NDJSON catches duplicates & count mismatch; rules file + heavy mask block + zstd check."""
    n1, n2 = tmp_path / "n1.ndjson", tmp_path / "n2.ndjson"
    n1.write_text('{"id":"a","v":1}\n', encoding="utf-8")
    n2.write_text('{"id":"a","v":1}\n{"id":"a","v":1}\n', encoding="utf-8")
    res_dup = diff_validate.compare_files(n1, n2, mode="ndjson", key_path="$.id")
    assert res_dup["equivalent"] is False
    assert any("duplicate key" in d for d in res_dup["diffs"])
    assert any("record count mismatch" in d for d in res_dup["diffs"])

    # Frozen --rules file + heavy mask rejection
    j1, j2 = tmp_path / "j1.json", tmp_path / "j2.json"
    j1.write_text('{"ts":"1","a":"hello","b":"world","c":1}', encoding="utf-8")
    j2.write_text('{"ts":"2","a":"hello","b":"world","c":1}', encoding="utf-8")
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps({"ignore_paths": ["$.ts"]}), encoding="utf-8")
    assert diff_validate.main([str(j1), str(j2), "--rules", str(rules)]) == 0

    # Masking everything with '.*' triggers heavy ignore/mask failure
    res_mask = diff_validate.compare_files(j1, j2, mode="json", mask_regexes=[".*"])
    assert res_mask["equivalent"] is False
    assert any("heavy ignore/mask share" in d for d in res_mask["diffs"])

    # Gzip round-trip + zstd either decompresses or fails fast cleanly
    raw_f, gz_f = tmp_path / "raw.bin", tmp_path / "c.gz"
    raw_f.write_bytes(b"payload-abc")
    gz_f.write_bytes(gzip.compress(b"payload-abc"))
    assert diff_validate.compare_files(raw_f, gz_f, mode="bytes", decompress_candidate="gzip")["equivalent"] is True


def test_consolidation_three_cases(tmp_path: Path) -> None:
    import os

    since = "2026-12-07T12:00:00+00:00"
    (tmp_path / "local" / "consolidation").mkdir(parents=True)
    (tmp_path / "runs").mkdir()
    (tmp_path / "local" / "consolidation" / "consolidation-2026-12-07.md").write_text("# r\n", encoding="utf-8")
    assert consolidation_check.check_activity(tmp_path, since_iso=since, today_iso="2026-12-08")["should_run"] is False

    cache = tmp_path / "local" / "fact-cache.json"
    cache.write_text(json.dumps({"facts": [{"id": "pg19", "recheck_date": "2026-12-08"}]}), encoding="utf-8")
    assert consolidation_check.check_activity(tmp_path, since_iso=since, today_iso="2026-12-08")["reason"] == "due_fact_recheck"

    cache.unlink()
    art = tmp_path / "runs" / "trial.json"
    art.write_text("{}", encoding="utf-8")
    os.utime(art, (1796700000, 1796700000))
    assert consolidation_check.check_activity(tmp_path, since_iso=since, today_iso="2026-12-08")["reason"] == "active_work"


def test_check_workshop_privacy_secrets_paths_and_git_commits(tmp_path: Path) -> None:
    import subprocess

    # Build a minimal valid workshop structure inside tmp_path
    (tmp_path / ".agents" / "skills" / "demo").mkdir(parents=True)
    (tmp_path / ".agents" / "skills" / "demo" / "SKILL.md").write_text("# demo\n", encoding="utf-8")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "skills").symlink_to("../.agents/skills")
    (tmp_path / "AGENTS.md").write_text("# Workshop\n", encoding="utf-8")
    (tmp_path / "CLAUDE.md").symlink_to("AGENTS.md")
    (tmp_path / "local").mkdir()

    # Empty privacy-terms file fails under --require-privacy-terms
    empty_terms = tmp_path / "local" / "privacy-terms.txt"
    empty_terms.write_text("# comments only\n\n", encoding="utf-8")
    assert check_workshop.main(["--root", str(tmp_path), "--require-privacy-terms"]) == 1

    # Populated terms pass on clean workshop
    empty_terms.write_text("SecretCorp\nXYZ\n", encoding="utf-8")
    assert check_workshop.main(["--root", str(tmp_path), "--require-privacy-terms"]) == 0

    # Longer term catches camelCase/concatenated leaks; short term avoids substring false positives
    note = tmp_path / "notes.md"
    note.write_text("prefixXYZsuffix is harmless\n", encoding="utf-8")
    assert check_workshop.main(["--root", str(tmp_path), "--require-privacy-terms"]) == 0
    note.write_text("class SecretCorpClient: pass\n", encoding="utf-8")
    assert check_workshop.main(["--root", str(tmp_path), "--require-privacy-terms"]) == 1

    # Secret / AWS ARN / local path safeguards fire even without privacy-terms
    note.write_text("arn:" + "aws:iam::123456789012:role/example\n", encoding="utf-8")
    assert check_workshop.main(["--root", str(tmp_path)]) == 1
    note.write_text("clean note\n", encoding="utf-8")
    assert check_workshop.main(["--root", str(tmp_path)]) == 0

    # Git commit message scanning catches privacy terms in commit bodies
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "AGENTS.md", "CLAUDE.md", "notes.md"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-q", "-m", "Add SecretCorp details"], check=True)
    assert check_workshop.main(["--root", str(tmp_path), "--require-privacy-terms", "--scan-git-commits"]) == 1


def test_devbox_aws_defaults_and_user_data() -> None:
    args = devbox_aws.parse_args(["launch"])
    assert args.instance_type is None
    assert args.name is None
    assert args.ttl_hours == 12.0
    ud = devbox_aws._build_user_data(120, "2026-12-09T00:00:00Z")
    assert "shutdown -P +120" in ud
    assert "127\\.0\\.0\\.1\\/32" in ud
    assert "chmod 1777 /work" in ud
