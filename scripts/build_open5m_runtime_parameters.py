#!/usr/bin/env python3
"""将 601 日通用核与九组结构参数绑定为可审计的整库运行参数。"""

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_structural_binding import build_runtime_parameters, validate_runtime_parameters
from algobench.ml.artifacts import atomic_write_json


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel-bundle", type=Path, required=True)
    parser.add_argument("--structural-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--benchmark-only", action="store_true")
    args = parser.parse_args(argv)
    kernel = json.loads(args.kernel_bundle.read_text(encoding="utf-8"))
    structural_path = args.structural_root / ("benchmark_calibration_bundle.json" if args.benchmark_only else "calibration_bundle.json")
    if args.benchmark_only:
        from build_open5m_selected_date_calibration_result import build_selected_date_bundle
        summary = json.loads((args.structural_root / "run_summary.json").read_text())
        structural, correctness = build_selected_date_bundle(output_root=args.structural_root,
            expected_dates=summary["dates"], expected_revision=summary["business_revision"],
            expected_dates_sha256="single_day_benchmark_not_formal_200_date_calibration", benchmark_only=True)
        atomic_write_json(structural_path, structural)
        atomic_write_json(args.structural_root / "benchmark_bundle_correctness.json", correctness)
    else:
        structural = json.loads(structural_path.read_text(encoding="utf-8"))
    sources = {name: {"path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        for name, path in (("kernel", args.kernel_bundle), ("structural", structural_path))}
    specs = load_formal_evaluation_specs(ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = specs.factor_windows["open5m_v1"]
    result = build_runtime_parameters(kernel, structural, window_spec=window, source_files=sources, benchmark_only=args.benchmark_only)
    validate_runtime_parameters(result, window_spec=window)
    if args.output.exists():
        raise FileExistsError(args.output)
    atomic_write_json(args.output, result)
    print(json.dumps({"output": str(args.output.resolve()), "content_sha256": result["bundle_content_sha256"], "benchmark_only": args.benchmark_only}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
