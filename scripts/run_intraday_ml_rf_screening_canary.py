#!/usr/bin/env python3
"""Freeze, run, and finalize the approved two-stage RF calibration canary."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json
from algobench.ml.random_forest_canary import (
    finalize_canary_calibration,
    freeze_canary_workload,
    run_canary_case,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="phase", required=True)
    freeze = subparsers.add_parser("freeze")
    freeze.add_argument("--prompt10-root", type=Path, required=True)
    freeze.add_argument("--output-root", type=Path, required=True)
    freeze.add_argument("--scratch-root", type=Path, required=True)
    freeze.add_argument("--expected-revision", required=True)

    case = subparsers.add_parser("case")
    case.add_argument("--workload-manifest", type=Path, required=True)
    case.add_argument("--workload-manifest-sha256", required=True)
    case.add_argument("--output-root", type=Path, required=True)
    case.add_argument("--scratch-root", type=Path, required=True)
    case.add_argument("--progress", type=Path, required=True)
    case.add_argument("--workers", type=int, choices=(10, 12), required=True)
    case.add_argument("--repeat", type=int, required=True)
    case.add_argument("--expected-revision", required=True)

    finalize = subparsers.add_parser("finalize")
    finalize.add_argument("--workload-manifest", type=Path, required=True)
    finalize.add_argument("--case-result", type=Path, action="append", required=True)
    finalize.add_argument("--guard-pointer", type=Path, action="append", required=True)
    finalize.add_argument("--output-root", type=Path, required=True)
    finalize.add_argument("--expected-revision", required=True)
    args = parser.parse_args()
    try:
        if args.phase == "freeze":
            result = freeze_canary_workload(
                repo=ROOT, config_dir=ROOT / "因子/algobench/configs",
                prompt10_root=args.prompt10_root, output_root=args.output_root,
                scratch_root=args.scratch_root,
                expected_revision=args.expected_revision,
            )
        elif args.phase == "case":
            result = run_canary_case(
                repo=ROOT, workload_path=args.workload_manifest,
                expected_workload_sha256=args.workload_manifest_sha256,
                output_root=args.output_root, scratch_root=args.scratch_root,
                progress_path=args.progress, workers=args.workers,
                repeat=args.repeat, expected_revision=args.expected_revision,
            )
        else:
            result = finalize_canary_calibration(
                repo=ROOT, workload_path=args.workload_manifest,
                case_result_paths=args.case_result,
                guard_pointer_paths=args.guard_pointer,
                output_root=args.output_root,
                expected_revision=args.expected_revision,
            )
        print(json.dumps(result, sort_keys=True))
        return 0 if result.get("status") != "failed" else 2
    except Exception as exc:
        if args.phase == "case":
            args.output_root.mkdir(parents=True, exist_ok=True)
            failure_path = args.output_root / "CASE_FAILURE.json"
            if not failure_path.exists():
                atomic_write_json(failure_path, {
                    "schema_version": "intraday_ml_rf_screening_canary_failure_v1",
                    "status": "failed", "error_type": type(exc).__name__,
                    "error": str(exc), "eligible_as_parent": False,
                    "restricted_label_roles_opened": [],
                })
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
