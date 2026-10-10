#!/usr/bin/env python3
"""在两天完整事实上测量冻结门限的 F40 全阶段资源配置。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import time
import os
import tempfile
from contextlib import ExitStack
import numpy as np

from benchmark_open5m_f40_components import DATES, R19_HASH, frozen_parameters
from calibrate_open5m_f40_stages import _load_sources, _matching_pool, _day_stage, _bounded_days, stage_concurrency
from algobench.formal_f40_stages import file_sha256, validate_f40_sources, ValidatedF40SourceCache
from algobench.ml.artifacts import atomic_write_json

CONFIGURATIONS = (("workers4-components3-days1", 4, 3, 1),
                  ("workers12-components1-days1", 12, 1, 1),
                  ("workers12-components1-days2", 12, 1, 2))
STAGES = ("episode", "anchor", "cost", "match_1")


def compare_stage(reference, actual):
    supports_a, audit_a, receipt_a = reference
    supports_b, audit_b, receipt_b = actual
    if set(supports_a) != set(supports_b):
        raise ValueError("F40 stage support groups differ")
    for name in supports_a:
        a, b = supports_a[name], supports_b[name]
        if a.eligible_observations != b.eligible_observations:
            raise ValueError("F40 stage eligible counts differ")
        for field in ("values", "weights"):
            if not np.array_equal(getattr(a, field).view(np.uint64), getattr(b, field).view(np.uint64)):
                raise ValueError("F40 stage support arrays differ")
    for field in ("counts", "eligible", "completed_stocks", "parameters", "facts_sha256", "identity_sha256"):
        if receipt_a.get(field) != receipt_b.get(field):
            raise ValueError(f"F40 stage receipt differs: {field}")
    def audits(path):
        result = {}
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                row = json.loads(line)
                key = row.get("code", "daily")
                if key in result:
                    raise ValueError("F40 stage audit contains duplicate stocks")
                result[key] = {k: v for k, v in row.items() if k not in
                    {"worker_pid", "worker_process_peak_rss_bytes", "worker_wall_seconds"}}
        return result
    if audits(audit_a) != audits(audit_b):
        raise ValueError("F40 stage stock audit differs")
    return {"passed": True, "support_arrays_bitwise_equal": True,
            "stock_audits_equal": True, "receipt_counts_equal": True}


def run(args):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("benchmark checkout differs from its pinned revision")
    root = args.output_root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    parameters = frozen_parameters(json.loads(args.r19_runtime.read_text(encoding="utf-8")))
    sources = {}
    for day, source_root in zip(DATES, args.collection_root, strict=True):
        result = json.loads((source_root / "business_correctness.json").read_text())
        if result.get("passed") is not True or result.get("date") != day:
            raise ValueError("benchmark requires passed collections in the fixed date order")
        summary = json.loads((source_root / "run_summary.json").read_text())
        if summary.get("business_revision") != args.source_revision:
            raise ValueError("benchmark collection revision differs from its pinned source")
        sources.update(_load_sources(source_root, (day,), args.source_revision))
        validate_f40_sources(sources[day][0], read_only=True)
    manifests = {row.get("kernel_table_manifest_sha256") for _, source in sources.values() for row in source["sources"]}
    if len(manifests) != 1 or None in manifests:
        raise ValueError("benchmark requires one grouped kernel table")
    configurations = (("workers12-components1-hybrid-cache",12,1,2),) if args.hybrid_resources else CONFIGURATIONS
    identity = {"business_revision": revision, "source_revision": args.source_revision,
        "dates": list(DATES), "r19_content_sha256": R19_HASH,
        "r19_file_sha256": file_sha256(args.r19_runtime),
        "kernel_table_manifest_sha256": next(iter(manifests)),
        "source_manifest_sha256_by_date": {day: file_sha256(path) for day, (path, _) in sources.items()},
        "configurations": configurations, "stages": STAGES,
        "immutable_reference_root": str(args.reference_root) if args.reference_root else None,
        "input_cache_max_bytes": 8*1024**3 if args.hybrid_resources else 0,
        "boundary": "frozen R19 gates; grouped kernels; fresh episodes, every stage, pool shutdown, reduction and publication"}
    atomic_write_json(root / "identity.json", identity)
    baseline, measurements, comparisons = {}, {}, {}
    if args.reference_root:
        from algobench.formal_calibration_quantiles import WeightedSupportRun
        for stage in STAGES:
            for day in DATES:
                prior = args.reference_root/"f40_stages"/stage/f"date={day}"
                receipt = json.loads((prior/"receipt.json").read_text())
                if file_sha256(prior/"supports.npz") != receipt["support_sha256"] or file_sha256(prior/"stock_audit.jsonl") != receipt["audit_sha256"]:
                    raise ValueError("immutable benchmark reference hash differs")
                with np.load(prior/"supports.npz", allow_pickle=False) as arrays:
                    supports = {name: WeightedSupportRun(arrays[name+"_values"], arrays[name+"_weights"], eligible) for name,eligible in receipt["eligible"].items()}
                baseline[stage,day] = supports, prior/"stock_audit.jsonl", receipt
    stack = ExitStack()
    try:
        _run_configurations(args, root, parameters, sources, baseline, measurements, comparisons, configurations, stack)
    finally:
        stack.close()


def _run_configurations(args, root, parameters, sources, baseline, measurements, comparisons, configurations, stack):
    revision = args.expected_revision
    for label, workers, components, days in configurations:
        mode_root = root / label
        input_cache = None
        if args.hybrid_resources:
            local = stack.enter_context(tempfile.TemporaryDirectory(prefix="sirui-f40-benchmark-cache-", dir=os.environ.get("SIRUI_F40_TEMP_ROOT")))
            input_cache = ValidatedF40SourceCache(Path(local)/"inputs")
        started = time.perf_counter()
        stage_measurements = {}
        for stage in STAGES:
            stage_started = time.perf_counter()
            with _matching_pool(workers, components) as pool:
                def run_day(day, inputs):
                    path, source = inputs
                    day_started = time.perf_counter()
                    supports, receipt = _day_stage(root=mode_root, day=day, source_path=path,
                        source=source, stage=stage, parameters=parameters, theta_length=1.,
                        pool=pool, progress_path=args.progress_path, input_cache=input_cache)
                    return supports, receipt, time.perf_counter() - day_started
                per_day = {}
                date_workers = stage_concurrency(stage, days) if args.hybrid_resources else days
                for day, (supports, receipt, seconds) in _bounded_days(sources.items(), run_day, date_workers):
                    audit = mode_root / "f40_stages" / stage / f"date={day}" / "stock_audit.jsonl"
                    value = supports, audit, receipt
                    if not args.reference_root and label == configurations[0][0]:
                        baseline[stage, day] = value
                    else:
                        comparisons.setdefault(label, {}).setdefault(stage, {})[day] = compare_stage(baseline[stage, day], value)
                    per_day[day] = {"wall_seconds": seconds, "receipt_wall_seconds": receipt["wall_seconds"],
                                    "counts": receipt["counts"], "eligible": receipt["eligible"]}
            stage_measurements[stage] = {"wall_seconds": time.perf_counter() - stage_started,
                                          "daily": per_day, "date_concurrency": date_workers,
                                          "input_cache": input_cache.telemetry() if input_cache is not None else None}
            atomic_write_json(root / "measurements.json", {**measurements, label: {"stages": stage_measurements}})
        measurements[label] = {"wall_seconds": time.perf_counter() - started, "stages": stage_measurements}
    atomic_write_json(root / "result.json", {"passed": True,
        "scope": "frozen_f40_complete_resource_pipeline", "business_revision": revision,
        "dates": list(DATES), "measurements": measurements, "comparisons": comparisons,
        "new_runtime_parameters_published": False})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collection-root", type=Path, action="append", required=True)
    parser.add_argument("--r19-runtime", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    parser.add_argument("--reference-root", type=Path)
    parser.add_argument("--hybrid-resources", action="store_true")
    args = parser.parse_args()
    if len(args.collection_root) != 2:
        parser.error("requires the two complete fixed-date inputs")
    run(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
