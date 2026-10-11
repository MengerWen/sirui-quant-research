#!/usr/bin/env python3
"""用已发布支持校验精确分位数的数值边界和数组预算。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "因子/algobench/src"))
import algobench.formal_calibration_quantiles as quantiles
from algobench.formal_f40_stages import file_sha256, _archive_reader
from algobench.ml.artifacts import atomic_write_json


def compare(runs, *, probabilities=(0., .05, .5, .999, 1.)):
    capacity = sum(len(run.values) for run in runs)
    if capacity * 48 > quantiles._REDUCTION_ARRAY_BUDGET:
        raise MemoryError("validation reference exceeds the unchanged array budget")
    started = time.perf_counter()
    expected = quantiles.right_continuous_quantiles((quantiles.merge_equal_dates(runs),), probabilities)
    reference_seconds = time.perf_counter() - started
    progress = []
    original_budget = quantiles._REDUCTION_ARRAY_BUDGET
    input_bytes = sum(run.values.nbytes + run.weights.nbytes for run in runs)
    workspace_bytes = len(runs) * 64 + 128 * 8 + len(probabilities) * 48
    quantiles._REDUCTION_ARRAY_BUDGET = input_bytes + workspace_bytes
    try:
        started = time.perf_counter()
        actual = quantiles.equal_date_quantiles(runs, probabilities, progress_callback=progress.append)
        streaming_seconds = time.perf_counter() - started
    finally:
        quantiles._REDUCTION_ARRAY_BUDGET = original_budget
    bits = lambda value: int(np.float64(value).view(np.uint64))
    assert len(progress) == 3, "validation must exercise bounded streaming"
    assert all(bits(actual[p]) == bits(expected[p]) for p in probabilities)
    return {"passed": True, "stream_count": len(runs), "support_value_count": capacity,
        "input_array_bytes": input_bytes, "workspace_array_bytes": workspace_bytes,
        "reference_array_admission_bytes": capacity * 48,
        "reference_wall_seconds": reference_seconds, "streaming_wall_seconds": streaming_seconds,
        "quantiles": {str(p): {"value": actual[p], "float64_bits": bits(actual[p])} for p in probabilities},
        "progress": progress}


def run(args):
    runs, inputs = [], []
    for receipt_path in args.receipt:
        receipt = json.loads(receipt_path.read_text())
        support = receipt_path.parent / "supports.npz"
        audit = receipt_path.parent / "stock_audit.jsonl"
        if (receipt.get("stage") != "cost" or file_sha256(support) != receipt["support_sha256"]
                or file_sha256(audit) != receipt["audit_sha256"]):
            raise ValueError("published cost support failed validation")
        with _archive_reader(support) as handle, np.load(handle, allow_pickle=False) as arrays:
            runs.append(quantiles.WeightedSupportRun(arrays["lambda40_values"], arrays["lambda40_weights"],
                receipt["eligible"]["lambda40"]))
        inputs.append({"receipt": str(receipt_path.resolve()), "receipt_sha256": file_sha256(receipt_path),
            "support_sha256": receipt["support_sha256"], "audit_sha256": receipt["audit_sha256"]})
    if args.stream_count < len(runs):
        raise ValueError("stress stream count must cover each input")
    scientific_sample = compare(runs)
    partitions = []
    for index, support in enumerate(runs):
        count = args.stream_count // len(runs) + int(index < args.stream_count % len(runs))
        if count > len(support.values):
            raise ValueError("stress partitions must be non-empty")
        for position in range(count):
            values, weights = support.values[position::count], support.weights[position::count]
            partitions.append(quantiles.WeightedSupportRun(values, weights, len(values)))
    stress = compare(partitions)
    result = {"passed": True, "business_revision": args.expected_revision, "inputs": inputs,
        "real_complete_date_supports": scientific_sample,
        "algorithm_partition_stress": stress,
        "compiled_backend": hasattr(quantiles._stream_sorted_phase, "signatures"),
        "boundary": "read existing supports only; stress partitions test the kernel and are not formal date estimates"}
    atomic_write_json(args.output, result)
    print(json.dumps(result, sort_keys=True))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path, action="append", required=True)
    parser.add_argument("--stream-count", type=int, default=601)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from subprocess import check_output
    if check_output(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True).strip() != args.expected_revision:
        raise ValueError("validation revision does not match the checkout")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
