"""在封存的每日 F40 有序支持上比较精确排序归约与多路归并。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import time

import numpy as np
from algobench.formal_calibration_quantiles import WeightedSupportRun, _rle, merge_equal_dates, right_continuous_quantiles
from algobench.formal_f40_stages import file_sha256, _archive_reader
from algobench.ml.artifacts import atomic_write_json


def sort_reference(runs):
    present = [run for run in runs if run.eligible_observations]
    return _rle(np.concatenate([run.values for run in present]),
        np.concatenate([run.weights / (run.total_weight * len(present)) for run in present]),
        sum(run.eligible_observations for run in present))


def benchmark(runs):
    warm = [WeightedSupportRun(np.array([1., 2.]), np.array([.5, .5]), 2)] * len(runs)
    merge_equal_dates(warm)
    right_continuous_quantiles(warm, [.5])
    start = time.perf_counter()
    expected = sort_reference(runs)
    before = time.perf_counter()-start
    start = time.perf_counter()
    actual = merge_equal_dates(runs)
    after = time.perf_counter()-start
    for field in ("values", "weights"):
        if not np.array_equal(getattr(actual, field).view(np.uint64), getattr(expected, field).view(np.uint64)):
            raise ValueError("exact support merge bits differ")
    if actual.eligible_observations != expected.eligible_observations:
        raise ValueError("exact support merge counts differ")
    probabilities = [.01, .05, .5, .99, .999]
    if right_continuous_quantiles([actual], probabilities) != right_continuous_quantiles([expected], probabilities):
        raise ValueError("exact support quantiles differ")
    return {"sort_seconds": before, "merge_seconds": after, "speedup": before/after,
        "input_support_count": sum(len(run.values) for run in runs), "output_support_count": len(actual.values),
        "eligible_observations": actual.eligible_observations, "support_arrays_bitwise_equal": True,
        "quantiles_equal": True, "full_601d_two_day_capacity": {
            "method": "sum of fixed two-day counts times 601/2; capacity upper bound before deduplication",
            "input_bytes": sum(len(run.values) for run in runs)*16*601/2,
            "input_plus_output_capacity_bytes": sum(len(run.values) for run in runs)*32*601/2,
            "input_output_normalized_weights_cumulative_bytes": sum(len(run.values) for run in runs)*48*601/2}}


def run(args):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("support benchmark revision differs")
    sources = {}
    runs = {}
    for path in args.day_support:
        receipt = json.loads(path.with_name("receipt.json").read_text())
        if file_sha256(path) != receipt["support_sha256"]:
            raise ValueError("daily F40 support hash differs")
        sources[str(path)] = receipt["support_sha256"]
        with _archive_reader(path) as handle, np.load(handle, allow_pickle=False) as arrays:
            for name, count in receipt["eligible"].items():
                runs.setdefault(name, []).append(WeightedSupportRun(arrays[name+"_values"], arrays[name+"_weights"], count))
    result = {"business_revision": revision, "source_sha256": sources,
        "groups": {name: benchmark(values) for name, values in runs.items()}, "passed": True}
    atomic_write_json(args.output, result)
    print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day-support", type=Path, action="append", required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    run(parser.parse_args())
