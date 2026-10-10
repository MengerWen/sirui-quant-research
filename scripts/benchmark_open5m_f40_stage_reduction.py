#!/usr/bin/env python3
"""测量完整两日 F40 支持的精确跨日归约与分位数。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import time

import numpy as np

from calibrate_open5m_f40_stages import _canonical
from algobench.formal_calibration_quantiles import WeightedSupportRun, merge_equal_dates, right_continuous_quantiles
from algobench.formal_f40_stages import file_sha256
from algobench.ml.artifacts import atomic_write_json


def run(args):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("F40 reduction benchmark revision differs")
    pipeline = json.loads((args.pipeline_root / "result.json").read_text())
    if pipeline.get("passed") is not True or pipeline.get("business_revision") != args.source_revision:
        raise ValueError("F40 reduction requires a passed pinned pipeline")
    mode = args.source_configuration
    if mode not in pipeline["measurements"]:
        raise ValueError("F40 reduction resource configuration is missing")
    dates = sorted(pipeline["dates"])
    if dates != ["2024-12-30", "2025-04-02"]:
        raise ValueError("F40 reduction requires the complete benchmark dates")
    root = args.output_root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    atomic_write_json(root / "identity.json", {
        "business_revision": revision, "source_revision": args.source_revision,
        "pipeline_result_sha256": file_sha256(args.pipeline_root / "result.json"),
        "dates": dates, "source_configuration": mode,
        "boundary": "validated complete stage support reads, equal-date merge, exact quantiles and publication"})
    stages = {}
    for stage, probability in (("episode", .99), ("anchor", .999), ("cost", .05), ("match_1", .5)):
        started = time.perf_counter()
        by_name, source_hashes, sizes = {}, {}, {}
        for day in dates:
            source = args.pipeline_root / mode / "f40_stages" / stage / ("date=" + day)
            receipt_path = source / "receipt.json"
            receipt = json.loads(receipt_path.read_text())
            identity = {key: receipt[key] for key in ("schema_version", "stage", "facts_sha256", "parameters")}
            if receipt["identity_sha256"] != hashlib.sha256(_canonical(identity)).hexdigest():
                raise ValueError("F40 stage receipt identity differs")
            if receipt["stage"] != stage or receipt["support_sha256"] != file_sha256(source / "supports.npz"):
                raise ValueError("F40 stage support identity differs")
            if receipt["audit_sha256"] != file_sha256(source / "stock_audit.jsonl"):
                raise ValueError("F40 stage audit identity differs")
            source_hashes[day] = file_sha256(receipt_path)
            with np.load(source / "supports.npz", allow_pickle=False) as arrays:
                sizes[day] = {}
                for name, eligible in receipt["eligible"].items():
                    support = WeightedSupportRun(arrays[name + "_values"], arrays[name + "_weights"], eligible)
                    by_name.setdefault(name, {})[day] = support
                    sizes[day][name] = {"support_count": len(support.values),
                                        "array_bytes": support.values.nbytes + support.weights.nbytes}
        supports = {}
        for name, runs in by_name.items():
            merged = merge_equal_dates([runs[day] for day in dates])
            quantiles = right_continuous_quantiles([merged], [probability])
            output = root / stage / (name + ".npz")
            output.parent.mkdir(parents=True, exist_ok=True)
            np.savez(output, values=merged.values, weights=merged.weights)
            supports[name] = {"support_count": len(merged.values),
                              "eligible_observations": merged.eligible_observations,
                              "quantiles": quantiles, "array_sha256": file_sha256(output)}
            del merged
        stages[stage] = {"wall_seconds": time.perf_counter() - started,
                         "daily_receipt_hashes": source_hashes, "source_sizes": sizes, "supports": supports}
        del by_name, runs, support
        atomic_write_json(args.progress_path, {"stage": stage, "updated_unix": time.time()})
    atomic_write_json(root / "result.json", {"passed": True, "business_revision": revision,
        "scope": "complete_two_date_f40_exact_stage_reduction", "stages": stages,
        "new_runtime_parameters_published": False})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pipeline-root", type=Path, required=True)
    parser.add_argument("--source-configuration", default="workers12-components1-days2",
                        choices=("workers12-components1-days2", "workers12-components1-hybrid-cache"))
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    run(parser.parse_args())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
