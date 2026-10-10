#!/usr/bin/env python3
"""用两天已验收事实测量冻结 F40 匹配资源，不估计或发布运行参数。"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.formal_f40_stages import file_sha256, validate_f40_sources
from algobench.formal_structural_binding import validate_runtime_parameters
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from algobench.ml.artifacts import atomic_write_json
from calibrate_open5m_f40_stages import _load_sources, _matching_pool, _prepared_day, _day_stage

DATES = ("2025-04-02", "2024-12-30")
R19_HASH = "40513893b34f31abf82ea5c7e54aa5d3be15456169e05ef0a52cd84f68826f27"


def frozen_parameters(runtime):
    validate_runtime_parameters(runtime)
    if runtime["bundle_content_sha256"] != R19_HASH:
        raise ValueError("benchmark requires the authorized frozen R19 runtime")
    groups = runtime["structural_calibration"]["parameter_groups"]
    gates = groups["f40_matching_gates"]["values"]
    return replace(StructuralCalibrationParameters(),
        **{name: runtime["parameters"][name] for name in ("theta_wall_seconds", "theta_events", "theta_qty", "theta_price_ticks")},
        f40_episode_wall_seconds=gates["episode_wall_seconds"],
        f40_episode_event_gap=gates["episode_event_gate"],
        f40_search_wall_seconds=gates["search_wall_seconds"],
        f40_search_event_gap=gates["search_event_gate"],
        f40_price_upper_ticks=gates["price_upper_ticks"],
        lambda40=groups["lambda40"]["values"]["lambda40"])


def compare_matching(single, parallel):
    if set(single[0]) != set(parallel[0]):
        raise ValueError("F40 support groups differ")
    for name in single[0]:
        a, b = single[0][name], parallel[0][name]
        if a.eligible_observations != b.eligible_observations:
            raise ValueError("F40 eligible observation count differs")
        for field in ("values", "weights"):
            x, y = getattr(a, field), getattr(b, field)
            if not np.array_equal(x.view(np.uint64), y.view(np.uint64)):
                raise ValueError("F40 support values or weights differ")
    def audits(path):
        rows = [json.loads(line) for line in path.open(encoding="utf-8")]
        if len({row["code"] for row in rows}) != len(rows):
            raise ValueError("F40 stock audit has duplicate codes")
        return {row["code"]: {key: value for key, value in row.items()
            if key not in {"worker_pid", "worker_process_peak_rss_bytes", "worker_wall_seconds"}} for row in rows}
    if audits(single[1]) != audits(parallel[1]):
        raise ValueError("F40 exact matching, candidate counts or margins differ")
    return {"passed": True, "stock_count": len(audits(single[1])), "support_arrays_bitwise_equal": True,
        "all_stock_matching_hashes_equal": True, "candidate_counts_and_margins_equal": True}


def run(args):
    import subprocess
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("benchmark checkout differs from its pinned revision")
    root = args.output_root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    runtime = json.loads(args.r19_runtime.read_text(encoding="utf-8"))
    parameters = frozen_parameters(runtime)
    sources = {}
    for day, source_root in zip(DATES, args.collection_root, strict=True):
        result = json.loads((source_root / "business_correctness.json").read_text())
        if result.get("passed") is not True or result.get("date") != day:
            raise ValueError("benchmark requires passed day collection in the fixed date order")
        sources.update(_load_sources(source_root, (day,), args.source_revision))
        validate_f40_sources(sources[day][0], read_only=True)
    manifest_hashes = {row.get("kernel_table_manifest_sha256") for _, source in sources.values() for row in source["sources"]}
    if len(manifest_hashes) != 1 or None in manifest_hashes:
        raise ValueError("benchmark facts must bind one grouped kernel table")
    atomic_write_json(root / "identity.json", {"business_revision": revision, "source_revision": args.source_revision,
        "dates": list(DATES), "r19_content_sha256": R19_HASH, "r19_file_sha256": file_sha256(args.r19_runtime),
        "kernel_table_manifest_sha256": next(iter(manifest_hashes)),
        "source_manifest_sha256_by_date": {day: file_sha256(path) for day, (path, _) in sources.items()},
        "workers": args.workers, "component_workers": [1, args.component_workers],
        "boundary": "frozen R19 structural gates; grouped stock-day kernels; complete matching supports"})
    prepared_root = root / "prepared"
    with _matching_pool(args.workers) as pool:
        for day, (path, source) in sources.items():
            _prepared_day(prepared_root, day, path, source, parameters, pool, args.progress_path)
    measurements, compared = {}, {}
    single = {}
    for components in (1, args.component_workers):
        mode_root = root / f"components-{components}"
        with _matching_pool(args.workers, components) as pool:
            for day, (path, source) in sources.items():
                started = time.perf_counter()
                supports, receipt = _day_stage(root=mode_root, day=day, source_path=path, source=source,
                    stage="match_1", parameters=parameters, theta_length=1., pool=pool,
                    progress_path=args.progress_path, reuse_root=prepared_root)
                measurements.setdefault(str(components), {})[day] = {
                    "wall_seconds": time.perf_counter() - started, "receipt_wall_seconds": receipt["wall_seconds"],
                    "counts": receipt["counts"], "eligible": receipt["eligible"],
                    "boundary": "immutable episode validation, fact staging, all stocks, reduction and publication"}
                value = (supports, mode_root / "f40_stages/match_1" / f"date={day}" / "stock_audit.jsonl")
                if components == 1:
                    single[day] = value
                else:
                    compared[day] = compare_matching(single[day], value)
    atomic_write_json(root / "result.json", {"passed": True, "business_revision": revision,
        "scope": "frozen_f40_matching_resource_benchmark", "dates": list(DATES),
        "measurements": measurements, "comparisons": compared,
        "new_runtime_parameters_published": False})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collection-root", type=Path, action="append", required=True)
    parser.add_argument("--r19-runtime", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--component-workers", type=int, default=3)
    args = parser.parse_args()
    if len(args.collection_root) != 2 or args.workers < 1 or args.component_workers < 2 or args.workers * args.component_workers > 12:
        parser.error("requires two complete day inputs and at most 12 compute workers")
    run(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
