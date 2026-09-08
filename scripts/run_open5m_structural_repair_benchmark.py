#!/usr/bin/env python3
"""单日全市场结构定标与F40完整阶段的真实数据验收。"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import time

import run_open5m_real_data_calibration as day_runner
from calibrate_open5m_f40_stages import calibrate_f40_stages
from algobench.ml.artifacts import atomic_write_json


def reuse_benchmark_observations(args):
    """Publish compatible observed supports with their original source identity."""
    from build_open5m_selected_date_calibration_result import _selected_runs
    from algobench.formal_structural_calibration import SUPPORT_IDS, F40_STAGED_SUPPORT_IDS, StructuralCalibrationParameters
    source = args.reuse_day_root.resolve()
    summary = json.loads((source / "run_summary.json").read_text())
    if summary["business_revision"] != "e7c0c052951db5e86aff3ca5a9edbc64cff4632b" or summary["dates"] != [args.date]:
        raise ValueError("benchmark observation source compatibility is not established")
    if json.loads((source / "business_correctness.json").read_text())["passed"] is not True:
        raise ValueError("benchmark observation source correctness failed")
    parameters, kernel = day_runner.load_calibration_kernels(args.kernel_bundle)
    if asdict(parameters) != asdict(StructuralCalibrationParameters()) or kernel is None:
        raise ValueError("benchmark observation source kernel differs")
    day_runner.validate_depth_reuse_source(args.reuse_depth_root)
    manifest = json.loads((source / "daily_supports/manifest.json").read_text())
    entry = next(row for row in manifest["files"] if row["date"] == args.date)
    path = source / "daily_supports" / f"date={args.date}" / "day_pack.arrow"
    if day_runner._sha256_file(path) != entry["sha256"]:
        raise ValueError("benchmark observation source hash differs")
    pack = None
    support_values = {}
    for name in SUPPORT_IDS:
        if (name in F40_STAGED_SUPPORT_IDS and name not in {"f40.episode_gap_seconds", "f40.episode_gap_events"}) or name in day_runner.GROUPED_SUPPORT_IDS:
            continue
        metadata, rows = _selected_runs(path, name, kinds=("support",))
        if len(rows) != 1:
            raise ValueError("benchmark observation source support is incomplete")
        pack = metadata if pack is None else pack
        support_values[name] = rows[0][2]
    pack.update(business_revision=args.expected_revision, supports=support_values, grouped_supports={}, stock_supports={}, kernel_source=kernel,
        observation_source={"path": str(path), "sha256": entry["sha256"], "business_revision": summary["business_revision"]})
    pack["coverage"] = {name: pack["coverage"][name] for name in support_values}
    pack["config_hash"] = day_runner._sha256_file(args.config)
    pack["calculation_contract_hash"] = day_runner.calibration_contract_hash()
    day_runner.bind_calibration_dependencies(pack, args.kernel_bundle, args.reuse_depth_root)
    day_runner.reuse_depth_day_supports(pack, args.reuse_depth_root)
    root = args.output_root.resolve()
    paths = day_runner.commit_day_pack(pack, output_root=root, scratch_root=args.scratch_root)
    original_source = path.parent / "f40_sources.json"
    facts = json.loads(original_source.read_text())
    facts["source_business_revision"] = facts["business_revision"]
    facts["source_manifest_sha256"] = day_runner._sha256_file(original_source)
    facts["business_revision"] = args.expected_revision
    original_archive = original_source.parent / facts["archive"]["file"]
    if day_runner._sha256_file(original_archive) != facts["archive"]["sha256"]:
        raise ValueError("benchmark source archive hash differs")
    (paths.pack_path.parent / facts["archive"]["file"]).symlink_to(original_archive)
    atomic_write_json(paths.pack_path.parent / "f40_sources.json", facts)
    receipt = json.loads(paths.receipt_path.read_text())
    receipt["f40_sources_sha256"] = day_runner._sha256_file(paths.pack_path.parent / "f40_sources.json")
    atomic_write_json(paths.receipt_path, receipt)
    atomic_write_json(root / "daily_supports/manifest.json", {"dates": [args.date], "files": [{"date": args.date,
        "path": str(paths.pack_path), "receipt_path": str(paths.receipt_path), "sha256": day_runner._sha256_file(paths.pack_path)}]})
    atomic_write_json(root / "run_summary.json", {**{key: summary[key] for key in ("dates", "stock_days", "evidence_stock_days", "no_evidence_stock_days", "rows")}, "business_revision": args.expected_revision,
        "observation_source_revision": summary["business_revision"], "observation_reused": True})
    atomic_write_json(root / "business_correctness.json", {"passed": True, "source_support_hashes_verified": True,
        "observation_source": pack["observation_source"], "depth_reuse": pack["reused_supports"]})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--kernel-bundle", type=Path)
    parser.add_argument("--reuse-depth-root", type=Path)
    parser.add_argument("--reuse-day-root", type=Path)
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
        if args.reuse_day_root is not None:
            reuse_benchmark_observations(args)
        else:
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
