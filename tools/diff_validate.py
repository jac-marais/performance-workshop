#!/usr/bin/env python3
"""Differential correctness validator for aggressive performance rewrites.

Compares baseline vs. candidate outputs across JSON, NDJSON, or raw bytes:
- Exact integer equality (never coerces 64-bit ints through float)
- Relative float tolerance (abs_tol defaults to 0.0 so tiny values aren't collapsed)
- Strict duplicate JSON key rejection via object_pairs_hook
- Frozen A/A rules file (--rules <file>) with echoed rules_sha256 & CLI overrides
- Anti-vacuity & heavy-masking guards: fails if compared_leaf_count == 0,
  record_count < --min-records, or (ignored+masked)/(compared+ignored+masked) > --max-ignored-ratio
- Keyed NDJSON matching (--key-path) detecting duplicate keys AND record-count mismatch
- First differing byte offset + hex context in bytes mode
- Transparent decompression (--decompress-baseline / --decompress-candidate: gzip, zlib, zstd)
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import re
import shutil
import subprocess
import zlib
from pathlib import Path
from typing import Any


def _strict_object_pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key detected: {key!r}")
        obj[key] = value
    return obj


def _strict_json_loads(raw: str) -> Any:
    return json.loads(raw, object_pairs_hook=_strict_object_pairs_hook)


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _normalize(
    value: Any,
    *,
    path: str,
    ignored_keys: set[str],
    ignored_paths: set[str],
    unordered_paths: set[str],
    mask_patterns: list[re.Pattern[str]],
    counts: dict[str, int],
) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            child_path = f"{path}.{k}"
            if k in ignored_keys or child_path in ignored_paths:
                counts["ignored_node_count"] += 1
                continue
            out[k] = _normalize(
                v,
                path=child_path,
                ignored_keys=ignored_keys,
                ignored_paths=ignored_paths,
                unordered_paths=unordered_paths,
                mask_patterns=mask_patterns,
                counts=counts,
            )
        return out
    if isinstance(value, list):
        items = [
            _normalize(
                item,
                path=f"{path}[]",
                ignored_keys=ignored_keys,
                ignored_paths=ignored_paths,
                unordered_paths=unordered_paths,
                mask_patterns=mask_patterns,
                counts=counts,
            )
            for item in value
        ]
        if path in unordered_paths:
            items.sort(key=_canonical_json)
        return items
    if isinstance(value, str) and mask_patterns:
        masked = value
        for pat in mask_patterns:
            masked, n_sub = pat.subn("<MASKED>", masked)
            if n_sub:
                counts["masked_string_count"] += n_sub
        return masked
    return value


def _extract_path(obj: Any, dotted_path: str) -> Any:
    cur = obj
    parts = dotted_path.lstrip("$").lstrip(".").split(".")
    for part in parts:
        if not isinstance(cur, dict) or part not in cur:
            raise KeyError(f"key path {dotted_path!r} not found in record")
        cur = cur[part]
    return cur


def diff_values(
    baseline: Any,
    candidate: Any,
    *,
    path: str = "$",
    float_tol: float = 1e-9,
    abs_tol: float = 0.0,
    allow_int_float: bool = False,
    max_diffs: int = 20,
    diffs: list[str] | None = None,
    state: dict[str, Any] | None = None,
) -> tuple[list[str], dict[str, Any]]:
    if diffs is None:
        diffs = []
    if state is None:
        state = {"truncated": False, "total_diffs_seen": 0, "compared_leaf_count": 0}

    def add_diff(msg: str) -> None:
        state["total_diffs_seen"] += 1
        if len(diffs) < max_diffs:
            diffs.append(msg)
        else:
            state["truncated"] = True

    if isinstance(baseline, bool) or isinstance(candidate, bool):
        state["compared_leaf_count"] += 1
        if type(baseline) is not type(candidate) or baseline != candidate:
            add_diff(f"{path}: baseline={baseline!r} != candidate={candidate!r}")
        return diffs, state

    if isinstance(baseline, int) and isinstance(candidate, int):
        state["compared_leaf_count"] += 1
        if baseline != candidate:
            add_diff(f"{path}: int mismatch baseline={baseline} != candidate={candidate}")
        return diffs, state

    if isinstance(baseline, (int, float)) and isinstance(candidate, (int, float)):
        state["compared_leaf_count"] += 1
        if (type(baseline) is not type(candidate)) and not allow_int_float:
            add_diff(
                f"{path}: numeric type mismatch baseline={type(baseline).__name__}({baseline!r}) vs candidate={type(candidate).__name__}({candidate!r})"
            )
            return diffs, state
        b_f, c_f = float(baseline), float(candidate)
        if math.isnan(b_f) and math.isnan(c_f):
            return diffs, state
        if not math.isclose(b_f, c_f, rel_tol=float_tol, abs_tol=abs_tol):
            add_diff(f"{path}: baseline={baseline!r} != candidate={candidate!r} (rel_tol={float_tol}, abs_tol={abs_tol})")
        return diffs, state

    if type(baseline) is not type(candidate):
        state["compared_leaf_count"] += 1
        add_diff(f"{path}: type mismatch baseline={type(baseline).__name__} vs candidate={type(candidate).__name__}")
        return diffs, state

    if isinstance(baseline, dict):
        b_keys, c_keys = set(baseline.keys()), set(candidate.keys())
        for missing in sorted(b_keys - c_keys):
            add_diff(f"{path}.{missing}: missing in candidate")
        for extra in sorted(c_keys - b_keys):
            add_diff(f"{path}.{extra}: unexpected extra key in candidate")
        for key in sorted(b_keys & c_keys):
            diff_values(
                baseline[key],
                candidate[key],
                path=f"{path}.{key}",
                float_tol=float_tol,
                abs_tol=abs_tol,
                allow_int_float=allow_int_float,
                max_diffs=max_diffs,
                diffs=diffs,
                state=state,
            )
        return diffs, state

    if isinstance(baseline, list):
        if len(baseline) != len(candidate):
            add_diff(f"{path}: list length baseline={len(baseline)} != candidate={len(candidate)}")
        for idx in range(min(len(baseline), len(candidate))):
            diff_values(
                baseline[idx],
                candidate[idx],
                path=f"{path}[{idx}]",
                float_tol=float_tol,
                abs_tol=abs_tol,
                allow_int_float=allow_int_float,
                max_diffs=max_diffs,
                diffs=diffs,
                state=state,
            )
        return diffs, state

    state["compared_leaf_count"] += 1
    if baseline != candidate:
        add_diff(f"{path}: baseline={baseline!r} != candidate={candidate!r}")
    return diffs, state


def _maybe_decompress(raw: bytes, codec: str | None) -> bytes:
    if not codec or codec == "none":
        return raw
    if codec == "gzip":
        return gzip.decompress(raw)
    if codec == "zlib":
        return zlib.decompress(raw)
    if codec == "zstd":
        try:
            from compression import zstd as stdlib_zstd  # type: ignore[import-not-found]
            return stdlib_zstd.decompress(raw)
        except ImportError:
            zstd_bin = shutil.which("zstd")
            if not zstd_bin:
                raise RuntimeError(
                    "zstd decompression requires Python 3.14+ stdlib compression.zstd or `zstd` CLI on PATH"
                )
            res = subprocess.run([zstd_bin, "-d", "-c"], input=raw, capture_output=True, check=False)
            if res.returncode != 0:
                raise RuntimeError(f"zstd decompression failed: {res.stderr.decode('utf-8', errors='replace')}")
            return res.stdout
    raise ValueError(f"unsupported decompression codec: {codec}")


def _first_byte_diff_detail(b_bytes: bytes, c_bytes: bytes) -> str:
    min_len = min(len(b_bytes), len(c_bytes))
    offset = min_len
    for i in range(min_len):
        if b_bytes[i] != c_bytes[i]:
            offset = i
            break
    lo = max(0, offset - 4)
    b_ctx = b_bytes[lo : offset + 8].hex()
    c_ctx = c_bytes[lo : offset + 8].hex()
    return (
        f"byte mismatch at offset {offset}: baseline={len(b_bytes)}B "
        f"(sha256={hashlib.sha256(b_bytes).hexdigest()[:12]}, hex[{lo}:]={b_ctx}) "
        f"vs candidate={len(c_bytes)}B (sha256={hashlib.sha256(c_bytes).hexdigest()[:12]}, hex[{lo}:]={c_ctx})"
    )


def _check_mask_ratio(
    diffs: list[str],
    state: dict[str, Any],
    norm_counts: dict[str, int],
    max_ignored_ratio: float,
) -> None:
    masked_or_ignored = (norm_counts["ignored_node_count"] + norm_counts["masked_string_count"]) / 2.0
    denom = state["compared_leaf_count"] + masked_or_ignored
    if denom > 0 and (masked_or_ignored / denom) > max_ignored_ratio:
        diffs.append(
            f"heavy ignore/mask share ({masked_or_ignored / denom:.2%} > {max_ignored_ratio:.2%}); pass --max-ignored-ratio to override"
        )
        state["total_diffs_seen"] += 1


def compare_files(
    baseline_path: Path,
    candidate_path: Path,
    *,
    mode: str = "json",
    ignored_keys: set[str] | None = None,
    ignored_paths: set[str] | None = None,
    unordered_paths: set[str] | None = None,
    unordered_ndjson: bool = False,
    key_path: str | None = None,
    mask_regexes: list[str] | None = None,
    float_tol: float = 1e-9,
    abs_tol: float = 0.0,
    allow_int_float: bool = False,
    decompress_baseline: str | None = None,
    decompress_candidate: str | None = None,
    min_records: int = 1,
    max_ignored_ratio: float = 0.5,
    allow_empty: bool = False,
    max_diffs: int = 20,
    rules_sha256: str | None = None,
    cli_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ign_keys = ignored_keys or set()
    ign_paths = ignored_paths or set()
    unord_paths = unordered_paths or set()
    mask_pats = [re.compile(r) for r in (mask_regexes or [])]
    norm_counts = {"ignored_node_count": 0, "masked_string_count": 0}

    meta = {"rules_sha256": rules_sha256, "cli_overrides": cli_overrides or {}}

    if mode == "bytes":
        b_bytes = _maybe_decompress(baseline_path.read_bytes(), decompress_baseline)
        c_bytes = _maybe_decompress(candidate_path.read_bytes(), decompress_candidate)
        vacuous = (len(b_bytes) == 0 and len(c_bytes) == 0) and not allow_empty
        diffs: list[str] = []
        if vacuous:
            diffs.append("vacuous comparison: both byte payloads are 0 bytes (pass --allow-empty to override)")
        elif b_bytes != c_bytes:
            diffs.append(_first_byte_diff_detail(b_bytes, c_bytes))
        return {
            **meta,
            "mode": mode,
            "equivalent": len(diffs) == 0,
            "record_count": 1 if (b_bytes or c_bytes) else 0,
            "compared_leaf_count": min(len(b_bytes), len(c_bytes)),
            "ignored_node_count": 0,
            "masked_string_count": 0,
            "total_diffs_seen": len(diffs),
            "truncated": False,
            "diffs": diffs,
        }

    if mode == "json":
        b_raw = _maybe_decompress(baseline_path.read_bytes(), decompress_baseline).decode("utf-8")
        c_raw = _maybe_decompress(candidate_path.read_bytes(), decompress_candidate).decode("utf-8")
        b_obj = _normalize(
            _strict_json_loads(b_raw),
            path="$",
            ignored_keys=ign_keys,
            ignored_paths=ign_paths,
            unordered_paths=unord_paths,
            mask_patterns=mask_pats,
            counts=norm_counts,
        )
        c_obj = _normalize(
            _strict_json_loads(c_raw),
            path="$",
            ignored_keys=ign_keys,
            ignored_paths=ign_paths,
            unordered_paths=unord_paths,
            mask_patterns=mask_pats,
            counts=norm_counts,
        )
        diffs, state = diff_values(
            b_obj,
            c_obj,
            float_tol=float_tol,
            abs_tol=abs_tol,
            allow_int_float=allow_int_float,
            max_diffs=max_diffs,
        )
        if state["compared_leaf_count"] == 0 and not allow_empty:
            diffs.append("vacuous comparison: 0 leaf values compared after normalization (pass --allow-empty to override)")
            state["total_diffs_seen"] += 1
        _check_mask_ratio(diffs, state, norm_counts, max_ignored_ratio)
        return {
            **meta,
            "mode": mode,
            "equivalent": len(diffs) == 0,
            "record_count": 1,
            "compared_leaf_count": state["compared_leaf_count"],
            "ignored_node_count": norm_counts["ignored_node_count"],
            "masked_string_count": norm_counts["masked_string_count"],
            "total_diffs_seen": state["total_diffs_seen"],
            "truncated": state["truncated"],
            "diffs": diffs,
        }

    if mode == "ndjson":
        b_lines = [
            ln
            for ln in _maybe_decompress(baseline_path.read_bytes(), decompress_baseline)
            .decode("utf-8")
            .splitlines()
            if ln.strip()
        ]
        c_lines = [
            ln
            for ln in _maybe_decompress(candidate_path.read_bytes(), decompress_candidate)
            .decode("utf-8")
            .splitlines()
            if ln.strip()
        ]
        b_recs = [
            _normalize(
                _strict_json_loads(ln),
                path="$",
                ignored_keys=ign_keys,
                ignored_paths=ign_paths,
                unordered_paths=unord_paths,
                mask_patterns=mask_pats,
                counts=norm_counts,
            )
            for ln in b_lines
        ]
        c_recs = [
            _normalize(
                _strict_json_loads(ln),
                path="$",
                ignored_keys=ign_keys,
                ignored_paths=ign_paths,
                unordered_paths=unord_paths,
                mask_patterns=mask_pats,
                counts=norm_counts,
            )
            for ln in c_lines
        ]
        record_count = min(len(b_recs), len(c_recs))
        if key_path:
            # Detect duplicate keys within either side and record-count mismatches.
            dup_diffs: list[str] = []
            if len(b_recs) != len(c_recs):
                dup_diffs.append(f"record count mismatch: baseline={len(b_recs)} != candidate={len(c_recs)}")
            b_map: dict[str, Any] = {}
            for idx, r in enumerate(b_recs):
                k = str(_extract_path(r, key_path))
                if k in b_map:
                    dup_diffs.append(f"duplicate key in baseline at index {idx}: {key_path}={k!r}")
                else:
                    b_map[k] = r
            c_map: dict[str, Any] = {}
            for idx, r in enumerate(c_recs):
                k = str(_extract_path(r, key_path))
                if k in c_map:
                    dup_diffs.append(f"duplicate key in candidate at index {idx}: {key_path}={k!r}")
                else:
                    c_map[k] = r
            diffs, state = diff_values(
                b_map,
                c_map,
                path="$",
                float_tol=float_tol,
                abs_tol=abs_tol,
                allow_int_float=allow_int_float,
                max_diffs=max_diffs,
            )
            if dup_diffs:
                state["total_diffs_seen"] += len(dup_diffs)
                diffs = (dup_diffs + diffs)[:max_diffs]
                if state["total_diffs_seen"] > len(diffs):
                    state["truncated"] = True
        else:
            if unordered_ndjson:
                b_recs.sort(key=_canonical_json)
                c_recs.sort(key=_canonical_json)
            diffs, state = diff_values(
                b_recs,
                c_recs,
                path="$",
                float_tol=float_tol,
                abs_tol=abs_tol,
                allow_int_float=allow_int_float,
                max_diffs=max_diffs,
            )
        if not allow_empty and (record_count < min_records or state["compared_leaf_count"] == 0):
            diffs.append(
                f"vacuous comparison: record_count={record_count} (min={min_records}), compared_leaf_count={state['compared_leaf_count']}"
            )
            state["total_diffs_seen"] += 1
        _check_mask_ratio(diffs, state, norm_counts, max_ignored_ratio)
        return {
            **meta,
            "mode": mode,
            "equivalent": len(diffs) == 0,
            "record_count": record_count,
            "compared_leaf_count": state["compared_leaf_count"],
            "ignored_node_count": norm_counts["ignored_node_count"],
            "masked_string_count": norm_counts["masked_string_count"],
            "total_diffs_seen": state["total_diffs_seen"],
            "truncated": state["truncated"],
            "diffs": diffs,
        }

    raise ValueError(f"unsupported mode: {mode}")


def _load_rules_file(path: Path | None) -> tuple[dict[str, Any], str | None]:
    if path is None:
        return {}, None
    raw = path.read_bytes()
    return json.loads(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest()[:16]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--mode", choices=("json", "ndjson", "bytes"), default="json")
    parser.add_argument("--rules", type=Path, default=None)
    parser.add_argument("--ignore-key", action="append", default=[])
    parser.add_argument("--ignore-path", action="append", default=[])
    parser.add_argument("--unordered-path", action="append", default=[])
    parser.add_argument("--unordered", action="store_true")
    parser.add_argument("--key-path", default=None)
    parser.add_argument("--mask-regex", action="append", default=[])
    parser.add_argument("--float-tol", type=float, default=1e-9)
    parser.add_argument("--abs-tol", type=float, default=0.0)
    parser.add_argument("--allow-int-float", action="store_true")
    parser.add_argument("--decompress-baseline", choices=("none", "gzip", "zlib", "zstd"), default="none")
    parser.add_argument("--decompress-candidate", choices=("none", "gzip", "zlib", "zstd"), default="none")
    parser.add_argument("--min-records", type=int, default=1)
    parser.add_argument("--max-ignored-ratio", type=float, default=0.5)
    parser.add_argument("--allow-empty", action="store_true")
    parser.add_argument("--max-diffs", type=int, default=20)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    rules, rules_sha = _load_rules_file(args.rules)
    overrides = {
        k: v
        for k, v in {
            "ignore_key": args.ignore_key,
            "ignore_path": args.ignore_path,
            "mask_regex": args.mask_regex,
            "max_ignored_ratio": args.max_ignored_ratio if args.max_ignored_ratio != 0.5 else None,
        }.items()
        if v
    }
    result = compare_files(
        args.baseline,
        args.candidate,
        mode=args.mode,
        ignored_keys=set(args.ignore_key) | set(rules.get("ignore_keys", [])),
        ignored_paths=set(args.ignore_path) | set(rules.get("ignore_paths", [])),
        unordered_paths=set(args.unordered_path) | set(rules.get("unordered_paths", [])),
        unordered_ndjson=args.unordered or bool(rules.get("unordered_ndjson", False)),
        key_path=args.key_path or rules.get("key_path"),
        mask_regexes=list(args.mask_regex) + list(rules.get("mask_regexes", [])),
        float_tol=args.float_tol,
        abs_tol=args.abs_tol,
        allow_int_float=args.allow_int_float,
        decompress_baseline=args.decompress_baseline,
        decompress_candidate=args.decompress_candidate,
        min_records=args.min_records,
        max_ignored_ratio=args.max_ignored_ratio,
        allow_empty=args.allow_empty,
        max_diffs=args.max_diffs,
        rules_sha256=rules_sha,
        cli_overrides=overrides,
    )
    print(json.dumps(result, indent=2))
    return 0 if result["equivalent"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
