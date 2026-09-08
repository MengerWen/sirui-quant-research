#!/usr/bin/env python3
"""计算冻结的 Open5m 目标因子库并检查日期、列、数值和运行耗时。"""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

import numpy as np
import pyarrow.parquet as pq
from algobench.config import load_config
from algobench.formal_engine import load_frozen_gate_bundle
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_panel import run_formal_windows
from algobench.formal_preregister_loader import load_count_proxy_registry, COUNT_PROXY_RAW_BANK_SCHEMA_VERSION
from algobench.formal_structural_binding import validate_runtime_parameters
from algobench.ml.artifacts import atomic_write_json


def validate_factor_statuses(manifests):
    for manifest in manifests:
        counts = manifest.get("factor_status_counts", {})
        missing = int(manifest.get("no_evidence_stock_count", 0))
        if not counts or manifest.get("pending_calibration_count", 0):
            raise ValueError("factor status evidence is missing or parameters are pending")
        for factor, statuses in counts.items():
            if statuses.get("skipped", 0) != missing or any(count for status, count in statuses.items() if status not in {"computed", "skipped"}):
                raise ValueError(f"unexpected factor scorer status: {factor}: {statuses}")


def run(args):
    started = time.perf_counter()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("business revision differs from the deployed checkout")
    if "formal-results" in args.output_root.resolve().parts or args.output_root.resolve() == args.scratch_root.resolve():
        raise ValueError("output and scratch must be separate physical run roots")
    runtime = json.loads(args.runtime_parameters.read_text(encoding="utf-8"))
    specs = load_formal_evaluation_specs(ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = specs.factor_windows["open5m_v1"]
    validate_runtime_parameters(runtime, window_spec=window)
    dates = [args.date] if args.date else runtime["kernel_calibration"]["dates"]
    if args.diagnostic_stock and not args.date:
        raise ValueError("stock profiling requires an explicit date")
    if runtime["structural_benchmark_only"] and dates != runtime["structural_calibration"]["dates"]:
        raise ValueError("benchmark parameters cannot be used on other dates")
    registry_path = ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"
    registry = load_count_proxy_registry(registry_path)
    if registry.schema_version != COUNT_PROXY_RAW_BANK_SCHEMA_VERSION:
        raise ValueError("raw-bank registry is required")
    gate = load_frozen_gate_bundle(args.runtime_parameters, window_spec=window)
    result = {"schema_version": "open5m-raw-bank-run-v1", "business_revision": revision,
        "dates": dates, "runtime_parameters": str(args.runtime_parameters.resolve()), "runtime_content_sha256": runtime["bundle_content_sha256"],
        "registry_sha256": hashlib.sha256(registry_path.read_bytes()).hexdigest(), "full_factor_bank_benchmark": bool(args.date and not args.diagnostic_stock),
        "diagnostic_stock": args.diagnostic_stock, "profile_instrumented": bool(args.diagnostic_stock),
        "benchmark_parameters": runtime["structural_benchmark_only"], "formal_column_count": len(registry.factor_ids),
        "labels_built": args.build_labels, "performance_limit_seconds": 300., "passed": False}
    args.output_root.mkdir(parents=True, exist_ok=True)
    atomic_write_json(args.output_root / "progress.json", {"phase": "raw_bank_start", "dates": dates})
    try:
        outcome = run_formal_windows(load_config(args.config), evaluation_config=specs,
            evaluation_ids=["intraday_open5m_vwap0944_0945_v1"], start=dates[0], end=dates[-1], dates=dates,
            workers=2, compute_workers=16, compute_queue_depth=32, parser_threads_per_stream=4,
            materialized_day_limit=2, worker_internal_threads=1, resume=args.resume, phase="evaluation",
            output_root=args.output_root, preregister_path=registry_path,
            frozen_parameters_by_window={window.window_id: args.runtime_parameters},
            candidate_gate_configs_by_window={window.window_id: gate.gate}, frozen_gate_bundle_hashes_by_window={window.window_id: gate.bundle_sha256},
            train_artifact_mode="sufficient", pair_scoring_mode="stream", event_replay_mode="fused",
            response_execution_mode="optimized", emit_stock_day_progress=True,
            codes=[args.diagnostic_stock] if args.diagnostic_stock else None,
            profile_code=args.diagnostic_stock or "", profile_date=args.date if args.diagnostic_stock else "",
            profile_output=args.output_root / "stock_profile.pstats" if args.diagnostic_stock else None,
            derived_scratch_root=args.scratch_root, build_labels=args.build_labels, require_quote_tick_daily_validation=True)
        run_result = outcome.window_runs[window.window_id]
        if run_result.failed_dates or sorted((*run_result.processed_dates, *run_result.skipped_dates)) != dates:
            raise ValueError("factor panel has missing or failed dates")
        files = []
        for path in run_result.shard_paths:
            frame = pq.read_table(path).to_pandas()
            if not set(registry.factor_ids).issubset(frame.columns) or frame.duplicated(["date", "code"]).any():
                raise ValueError("factor panel columns or stock-day identities are invalid")
            values = frame[list(registry.factor_ids)].to_numpy(dtype=float)
            if np.isinf(values).any() or (np.abs(values[np.isfinite(values)]) > 1 + 1e-12).any():
                raise ValueError("factor panel contains invalid bounded values")
            if not set(frame["date"].astype(str)).issubset(set(dates)):
                raise ValueError("factor panel contains an out-of-scope date")
            files.append({"path": str(path), "rows": len(frame), "columns": len(registry.factor_ids),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "finite_values": int(np.isfinite(values).sum())})
        validate_factor_statuses(run_result.manifests)
        result.update(passed=True, output_files=files, processed_dates=list(run_result.processed_dates),
            reused_dates=list(run_result.skipped_dates), complete_manifest_path=str(outcome.complete_manifest_path),
            factor_manifests=run_result.manifests)
    except Exception as exc:
        result.update(error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        result["wall_seconds"] = time.perf_counter() - started
        result["runner_body_300s_pass"] = bool(args.date and not args.diagnostic_stock and result["passed"] and result["wall_seconds"] <= 300.)
        result["single_day_300s_pass"] = None
        result["timing_scope"] = "runner body; process startup/import and guard resource evidence require post-exit acceptance"
        atomic_write_json(args.output_root / "result.json", result)
        atomic_write_json(args.output_root / "progress.json", {"phase": "complete" if result["passed"] else "failed", "wall_seconds": result["wall_seconds"]})
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--runtime-parameters", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--date")
    parser.add_argument("--diagnostic-stock", help="Profile one stock; excluded from the full-day performance gate")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--build-labels", action="store_true")
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
