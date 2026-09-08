#!/usr/bin/env python3
"""单日全市场结构定标与F40完整阶段的真实数据验收。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import run_open5m_real_data_calibration as day_runner
from calibrate_open5m_f40_stages import calibrate_f40_stages
from algobench.ml.artifacts import atomic_write_json


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--kernel-bundle", type=Path)
    parser.add_argument("--reuse-depth-root", type=Path)
    parser.add_argument("--date", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    args = parser.parse_args(argv)
    root = args.output_root.resolve()
    started = time.perf_counter()
    result = {"schema_version": "open5m-structural-repair-benchmark-v1", "business_revision": args.expected_revision,
              "date": args.date, "scope": "nine_structural_parameters_and_f40_stages", "full_factor_bank_benchmark": False}
    try:
        raw = day_runner._load_raw_config(args.config)
        if raw["structural_calibration"].get("f40_staged_calibration") is not True:
            raise ValueError("benchmark requires F40 staged fact capture")
        dependencies = []
        if args.kernel_bundle is not None:
            dependencies.extend(["--kernel-bundle", str(args.kernel_bundle)])
        if args.reuse_depth_root is not None:
            dependencies.extend(["--reuse-depth-root", str(args.reuse_depth_root)])
        day_runner.main(["--config", str(args.config), "--date", args.date, "--output-root", str(root),
            "--scratch-root", str(args.scratch_root), "--expected-revision", args.expected_revision, "--mode", "single-day-benchmark", *dependencies])
        first_phase_seconds = time.perf_counter()-started
        correctness = json.loads((root / "business_correctness.json").read_text())
        if correctness["passed"] is not True:
            raise RuntimeError("single-day support correctness failed")
        staged = calibrate_f40_stages(output_root=root, dates=[args.date], revision=args.expected_revision,
            dates_sha256="single_day_benchmark_not_formal_200_date_calibration", workers=16,
            initial_parameters=day_runner.load_calibration_kernels(args.kernel_bundle)[0])
        from build_open5m_selected_date_calibration_result import build_selected_date_bundle
        bundle, bundle_check = build_selected_date_bundle(output_root=root, expected_dates=[args.date],
            expected_revision=args.expected_revision, expected_dates_sha256="single_day_benchmark_not_formal_200_date_calibration", benchmark_only=True)
        atomic_write_json(root / "benchmark_calibration_bundle.json", bundle)
        atomic_write_json(root / "benchmark_bundle_correctness.json", bundle_check)
        result.update(passed=True, raw_replay_and_support_seconds=first_phase_seconds,
            f40_stage_seconds=time.perf_counter()-started-first_phase_seconds,
            f40_staged_content_sha256=staged["content_sha256"], formal_parameter_publication=False,
            correctness_path=str(root / "business_correctness.json"), f40_stages_path=str(root / "f40_stages.json"))
    except Exception as exc:
        result.update(passed=False, error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        result["wall_seconds"] = time.perf_counter()-started
        atomic_write_json(root / "result.json", result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
