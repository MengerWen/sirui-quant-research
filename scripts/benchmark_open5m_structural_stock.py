"""同输入比较完整股票日的逐批与全日 BBO 支持，不保存原始行情。"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import time

import run_open5m_real_data_calibration as day_runner


def support_identity(payload):
    return {name: {"sha256": day_runner._support_array_sha256(run.values, run.weights),
                   "eligible_observations": run.eligible_observations,
                   "support_count": len(run.values)} for name, run in payload["supports"].items()}


def run(args):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("stock benchmark revision differs")
    from algobench.config import load_config
    from algobench.paths import ensure_reuse_paths
    from algobench.formal_reference import load_formal_universe
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_real_data_calibration import StructuralCalibrationConsumer, prepare_structural_calibration_kernels
    from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE
    from algobench.ml.artifacts import atomic_write_json
    cfg = load_config(args.config)
    raw_config = day_runner._load_raw_config(args.config)
    from algobench.formal_calibration_scope import configured_parameter_groups, corrected344_scope_identity
    groups = configured_parameter_groups(raw_config)
    scope = corrected344_scope_identity(raw_config)
    parameters, kernel = day_runner.load_calibration_kernels(args.kernel_bundle)
    if scope is not None and (kernel is None or kernel.get("parameter_table") is not None):
        raise ValueError("corrected scope benchmark requires explicitly identified global temporary kernels")
    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    from snapshot.query_plan import iter_raw_day_by_code
    metadata = day_runner._metadata(load_formal_universe(cfg, (args.date,)))
    if args.code not in metadata:
        raise ValueError("stock benchmark is outside the point-in-time universe")
    args.output_root.mkdir(parents=True, exist_ok=False)
    args.hot_root.mkdir(parents=True, exist_ok=False)
    result = {"business_revision": revision, "date": args.date, "code": args.code,
              "raw_data_persisted": False, "formal_parameter_publication": False,
              "feature_scope_identity": scope, "active_groups": list(groups),
              "temporary_kernel_source": kernel,
              "modes": {}, "passed": False}
    progress = args.output_root / "progress.json"
    atomic_write_json(progress, {"phase": "read"})
    queries = []
    started = time.perf_counter()
    plan = day_runner.structural_query_plan(args.date, (args.code,), FORMAL_L2_COLUMNS_BY_TABLE)
    items = list(iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=lambda row: queries.append(asdict(row))))
    result["read_seconds"] = time.perf_counter() - started
    result["queries"] = queries
    if len(items) != 1 or items[0].code != args.code:
        raise ValueError("complete stock input identity differs")
    item = items[0]
    window = load_formal_evaluation_specs(day_runner.REPO_ROOT /
        "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml").factor_windows["open5m_v1"]
    prepare_structural_calibration_kernels()
    baseline = None
    modes = [(mode, args.pair_workers) for mode in args.modes]
    if getattr(args, 'pair_worker_counts', None):
        modes = [('batch', 1)] + [('sharded', count) for count in args.pair_worker_counts]
    try:
        for execution, pair_workers in modes:
            mode = (f'sharded-{pair_workers}' if execution == 'sharded'
                and getattr(args, 'pair_worker_counts', None) else execution)
            whole = execution == "whole_day" or (execution == "sharded" and args.sharded_whole_day_actions)
            atomic_write_json(progress, {"phase": mode, "completed_modes": list(result["modes"])})
            consumer = StructuralCalibrationConsumer(cfg=cfg, window_spec=window, metadata_by_code=metadata,
                parameters=parameters, kernel_parameter_table=kernel.get("parameter_table") if kernel else None,
                active_groups=groups if scope is not None else None,
                bbo_whole_day_actions=whole, bbo_record_action_diagnostics=args.record_action_diagnostics,
                f40_source_root=args.hot_root / mode)
            if execution == "sharded":
                from dataclasses import replace
                consumer = replace(consumer, pair_cancel_workers=pair_workers, pair_parallel_min_rows=0,
                    pair_cpu_slot_root=args.hot_root / "cpu_slots")
            mark = time.perf_counter()
            if getattr(args, "profile_output", None) is not None:
                import cProfile
                profiler = cProfile.Profile()
                payload = profiler.runcall(consumer, item).payload
                args.profile_output.mkdir(parents=True, exist_ok=True)
                profiler.dump_stats(str(args.profile_output / (mode + ".pstats")))
            else:
                payload = consumer(item).payload
            facts = payload["f40_source"]
            identity = {"supports": support_identity(payload), "coverage": payload["coverage"],
                        "rows": payload["rows"], "f40_facts_sha256": facts["sha256"],
                        "calibration_lineage": payload.get("calibration_lineage"),
                        "lambda42_positive_counts": {name: row["positive_response_candidates"]
                            for name, row in payload["bbo_telemetry"].items()}}
            if baseline is None:
                baseline = identity
            elif identity != baseline:
                raise ValueError("stock benchmark supports, coverage, F40 facts or lambda42 counts differ")
            result["modes"][mode] = {"wall_seconds": time.perf_counter() - mark,
                "worker_seconds": payload["worker_seconds"],
                "normalize_replay_seconds": payload["normalize_replay_seconds"],
                "collect_seconds": payload["collect_seconds"],
                "artifact_phase_seconds": payload["artifact_phase_seconds"],
                "bbo_telemetry": payload["bbo_telemetry"], "identity": identity}
            atomic_write_json(args.output_root / "result.json", result)
            from algobench.formal_f40_stages import archive_f40_sources
            archive_f40_sources(args.hot_root / mode, args.output_root / (mode + "-f40-facts.tar"), [facts])
        result["passed"] = True
        timings = list(result['modes'].values())
        result["speedup"] = timings[0]["wall_seconds"] / timings[-1]["wall_seconds"]
    finally:
        atomic_write_json(args.output_root / "result.json", result)
        atomic_write_json(progress, {"phase": "complete" if result["passed"] else "failed",
                                     "completed_modes": list(result["modes"])})
    print(json.dumps({"passed": result["passed"], "speedup": result["speedup"], "output_root": str(args.output_root)}))
    return 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "kernel-bundle", "output-root", "hot-root"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("date", "code", "expected-revision"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--modes", nargs="+", choices=("batch", "whole_day", "sharded"), default=("batch", "whole_day"))
    parser.add_argument("--pair-workers", type=int, default=4)
    parser.add_argument('--pair-worker-counts', nargs='+', type=int, choices=(4, 8, 16))
    parser.add_argument("--record-action-diagnostics", action="store_true")
    parser.add_argument("--sharded-whole-day-actions", action="store_true")
    parser.add_argument("--profile-output", type=Path)
    return parser.parse_args(argv)


if __name__ == "__main__":
    raise SystemExit(run(parse_args()))
