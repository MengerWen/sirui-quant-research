#!/usr/bin/env python3
"""计算冻结的 Open5m 目标因子库并检查日期、列、数值和运行耗时。"""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
import tempfile
from contextlib import ExitStack
from functools import partial

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

import numpy as np
import pyarrow.parquet as pq
from algobench.config import load_config
from algobench.formal_engine import load_frozen_gate_bundle
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_panel import run_formal_windows, resolve_day_manifest
from algobench.formal_preregister_loader import load_count_proxy_registry, COUNT_PROXY_RAW_BANK_SCHEMA_VERSION
from algobench.formal_structural_binding import validate_runtime_parameters
from algobench.ml.artifacts import atomic_write_json
from algobench.formal_f40_execution import F40Execution, f40_execution
from algobench.formal_f40_cache import index_matching_cache, validate_matching_references
from algobench.formal_raw_bank_startup import startup_record, raw_bank_scheduler_factory, raw_bank_settings_factory, object_publication_settings, retire_day_with_memory_reclaim


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("resource counts must be positive")
    return number


def nonnegative_int(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("resource counts must be non-negative")
    return number


def bind_run_identity(root, identity, *, resume, source_revision=None):
    path = root / "run_identity.json"
    if path.exists():
        if not resume:
            raise ValueError("existing factor run requires --resume")
        original = json.loads(path.read_text(encoding="utf-8"))
        if original != identity:
            if not source_revision or original["business_revision"] != source_revision:
                raise ValueError("factor resume input, parameter or registry identity differs")
            from algobench.formal_audit_retention import validate_storage_resume
            validate_storage_resume(ROOT, original, identity)
            atomic_write_json(root / "storage_resume_identity.json", dict(
                original_run_identity_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                original_identity=original, active_identity=identity, storage_only=True))
    elif resume:
        raise ValueError("factor resume requires an existing run identity")
    else:
        if any((root / name).exists() for name in ("result.json", "progress.json", "f40_matches", "f40_references")):
            raise ValueError("existing factor output has no compatible run identity")
        atomic_write_json(path, identity)


def compute_panel(args, specs, window, dates, registry_path, gate, *, cfg=None, effective_config=None):
    variant = getattr(args, "execution_variant", "optimized")
    profile_stock = args.diagnostic_stock or getattr(args, "profile_stock", None)
    reference = variant == "reference"
    cache = args.output_root / "f40_matches"
    cache.mkdir(parents=True, exist_ok=True)
    roots = [cache, *args.f40_reuse_root]
    entries = index_matching_cache(roots)
    args.local_temp_root.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        local = stack.enter_context(tempfile.TemporaryDirectory(prefix="raw-bank-", dir=args.local_temp_root))
        spool = local
        if getattr(args, "local_spool_root", None) is not None:
            args.local_spool_root.mkdir(parents=True, exist_ok=True)
            spool = stack.enter_context(tempfile.TemporaryDirectory(prefix="raw-bank-", dir=args.local_spool_root))
        derived_root = Path(spool) / "derived" if getattr(args, "local_derived_scratch", False) else args.scratch_root
        candidate_root = Path(spool) / "f40-candidates" if getattr(args, "f40_candidate_spool", False) else None
        policy = getattr(args, "output_policy", "diagnostic_full_v1")
        transient_audit_root = (
            Path(spool) / "audit-output"
            if policy == "production_compact_v1"
            else None
        )
        retirement = None
        if getattr(args, "audit_retention_outbox", None):
            from algobench.formal_audit_retention import DailyAuditRetention
            retirement = DailyAuditRetention(
                args.output_root, dates, window.output_token,
                outbox_root=args.audit_retention_outbox,
                object_publication=object_publication_settings(args),
                release_telemetry=policy == "production_compact_v1",
                detail_output_root=transient_audit_root,
                workers=getattr(args, "audit_workers", 4),
            )
        if effective_config is not None:
            atomic_write_json((getattr(args, "execution_record_root", None) or args.output_root) / "effective_config.json", {
                **effective_config, "effective_derived_scratch_root": str(derived_root.resolve()),
                "effective_f40_candidate_spool_root": str(candidate_root.resolve()) if candidate_root else None})
        verified_day_callback = retirement
        if retirement is not None and getattr(args, "release_worker_memory", False):
            verified_day_callback = partial(retire_day_with_memory_reclaim, retirement)
        index = Path(local) / "matching-index.json"
        atomic_write_json(index, entries)
        resources = F40Execution(matching_lock=str(Path(local) / "matching.lock"),
            candidate_spool_root=str(candidate_root) if candidate_root else None,
            business_revision=args.expected_revision,
            cache_root=str(cache.resolve()), reuse_roots=tuple(str(p.resolve()) for p in roots[1:]),
            reference_root=str((args.output_root / "f40_references").resolve()), cache_index_path=str(index))
        with f40_execution(resources):
            outcome = run_formal_windows(cfg or load_config(args.config), evaluation_config=specs,
                scheduler_factory=raw_bank_scheduler_factory(args),
                settings_factory=raw_bank_settings_factory(args),
                evaluation_ids=["intraday_open5m_vwap0944_0945_v1"], start=dates[0], end=dates[-1], dates=dates,
                workers=args.extract_workers, compute_workers=args.compute_workers,
                compute_queue_depth=args.compute_queue_depth, parser_threads_per_stream=args.parser_threads,
                materialized_day_limit=args.materialized_day_limit, worker_internal_threads=1,
                resume=args.resume, phase="evaluation", output_root=args.output_root, preregister_path=registry_path,
                frozen_parameters_by_window={window.window_id: args.runtime_parameters},
                candidate_gate_configs_by_window={window.window_id: gate.gate},
                frozen_gate_bundle_hashes_by_window={window.window_id: gate.bundle_sha256},
                train_artifact_mode="full" if variant != "optimized" else "sufficient",
                pair_scoring_mode={"reference": "store", "shadow": "shadow", "optimized": "stream"}[variant],
                event_replay_mode="legacy" if reference else "fused",
                response_execution_mode="legacy" if reference else "optimized", emit_stock_day_progress=True,
                capture_exactness_evidence=True,
                codes=[args.diagnostic_stock] if args.diagnostic_stock else None,
                profile_code=profile_stock or "", profile_date=args.date if profile_stock else "",
                profile_output=args.output_root / "stock_profile.pstats" if profile_stock else None,
                derived_scratch_root=derived_root, build_labels=args.build_labels,
                retain_full_day_manifests=False,
                on_verified_panel_day=verified_day_callback,
                output_policy=policy,
                transient_audit_root=transient_audit_root,
                object_publication=object_publication_settings(args),
                compress_day_manifests=getattr(args, "compress_day_manifests", False),
                release_worker_memory=getattr(args, "release_worker_memory", False),
                worker_reclaim_threshold_bytes=getattr(args, "worker_reclaim_threshold_mib", 0) * 1024**2,
                require_quote_tick_daily_validation=True)
            if retirement is not None:
                retirement.finish()
            return outcome


def validate_factor_statuses(manifests):
    for record in manifests:
        manifest = resolve_day_manifest(record)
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
    specs_path = ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
    specs = load_formal_evaluation_specs(specs_path)
    window = specs.factor_windows["open5m_v1"]
    validate_runtime_parameters(runtime, window_spec=window)
    dates = [args.date] if args.date else runtime["kernel_calibration"]["dates"]
    from algobench.formal_day_resources import execution_dates_arguments
    execution_dates = execution_dates_arguments(args, dates)
    record_root = getattr(args, "execution_record_root", None) or args.output_root
    if (args.diagnostic_stock or getattr(args, "profile_stock", None)) and not args.date:
        raise ValueError("stock profiling requires an explicit date")
    variant = getattr(args, "execution_variant", "optimized")
    output_policy = getattr(args, "output_policy", "diagnostic_full_v1")
    if output_policy == "production_compact_v1" and not getattr(args, "audit_retention_outbox", None):
        raise ValueError("production compact output requires --audit-retention-outbox")
    if output_policy == "production_compact_v1" and (
        args.diagnostic_stock or getattr(args, "profile_stock", None)
    ):
        raise ValueError("profile runs require diagnostic_full_v1 output")
    if variant != "optimized" and (not args.diagnostic_stock or args.f40_reuse_root or args.resume):
        raise ValueError("reference validation requires a fresh explicit stock-day without matching reuse")
    if runtime["structural_benchmark_only"] and dates != runtime["structural_calibration"]["dates"]:
        raise ValueError("benchmark parameters cannot be used on other dates")
    registry_path = ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"
    registry = load_count_proxy_registry(registry_path)
    if registry.schema_version != COUNT_PROXY_RAW_BANK_SCHEMA_VERSION:
        raise ValueError("raw-bank registry is required")
    gate = load_frozen_gate_bundle(args.runtime_parameters, window_spec=window)
    cfg = load_config(args.config)
    if getattr(args, "day_resource_policy", None) is not None:
        from algobench.formal_raw_bank_startup import day_resource_policy_arguments
        day_resource_policy_arguments(args)
        policy = args._loaded_day_resource_policy
        if (args.compute_workers != 16 or policy["runtime_content_sha256"] != runtime["bundle_content_sha256"]
                or args.compute_memory_bytes_per_input_row != policy["bytes_per_input_row"]):
            raise ValueError("daily resource policy differs from the frozen run or 16-worker default")
        if args.resume and hashlib.sha256((args.output_root / "run_identity.json").read_bytes()).hexdigest() != policy["run_identity_sha256"]:
            raise ValueError("daily resource prescan belongs to a different run identity")
    effective = startup_record(cfg, args, runtime, registry, registry_path, specs, specs_path)
    args.output_root.mkdir(parents=True, exist_ok=True)
    if args.preflight_only:
        atomic_write_json(record_root / "startup_preflight.json", effective)
        return 0
    bind_run_identity(args.output_root, {"schema_version": "open5m-raw-bank-resume-v2",
        "business_revision": revision,
        "dates": dates, "runtime_content_sha256": runtime["bundle_content_sha256"],
        "registry_sha256": hashlib.sha256(registry_path.read_bytes()).hexdigest(),
        "config_sha256": hashlib.sha256(args.config.read_bytes()).hexdigest(),
        "resolved_base_config": effective["base_config"],
        "scheduler_settings": effective["scheduler_settings"],
        "window_config": effective["window_config"],
        "l1_manifest": effective["l1_manifest"],
        "python_runtime": effective["python_runtime"],
        "object_publication": effective["day_bucket_publication"]["object_publication"],
        "day_manifest_compression": "gzip" if getattr(args, "compress_day_manifests", False) else None,
        "output_policy_schema_version": output_policy,
        "execution_variant": variant,
        "diagnostic_stock": args.diagnostic_stock, "profile_stock": getattr(args, "profile_stock", None),
        "labels_built": args.build_labels}, resume=args.resume,
        source_revision=getattr(args, "resume_source_revision", None))
    atomic_write_json(record_root / "effective_config.json", effective)
    validate_matching_references(args.output_root / "f40_references")
    result = {"schema_version": "open5m-raw-bank-run-v1", "business_revision": revision,
        "dates": execution_dates, "contract_dates": dates,
        "execution_dates_file_sha256": (hashlib.sha256(args.execution_dates_file.read_bytes()).hexdigest()
            if getattr(args, "execution_dates_file", None) else None),
        "runtime_parameters": str(args.runtime_parameters.resolve()), "runtime_content_sha256": runtime["bundle_content_sha256"],
        "registry_sha256": hashlib.sha256(registry_path.read_bytes()).hexdigest(), "full_factor_bank_benchmark": bool(args.date and not args.diagnostic_stock),
        "diagnostic_stock": args.diagnostic_stock, "profile_stock": getattr(args, "profile_stock", None),
        "profile_instrumented": bool(args.diagnostic_stock or getattr(args, "profile_stock", None)),
        "execution_variant": variant,
        "benchmark_parameters": runtime["structural_benchmark_only"], "formal_column_count": len(registry.formal_factor_ids),
        "diagnostic_column_count": len(registry.diagnostic_factor_ids),
        "labels_built": args.build_labels, "performance_limit_seconds": 300., "passed": False,
        "day_resource_policy": ({"path": str(args.day_resource_policy), "file_sha256": args._day_resource_policy_sha256}
            if getattr(args, "day_resource_policy", None) is not None else None),
        "resources": {**{name: getattr(args, name) for name in ("extract_workers", "compute_workers",
            "compute_queue_depth", "parser_threads", "materialized_day_limit",
            "compute_memory_budget_gib", "compute_memory_bytes_per_input_row",
            "memory_high_watermark_gib", "memory_resume_watermark_gib",
            "compute_ramp_initial_workers", "prefetch_queue_depth",
            "day_callback_cpu_tokens", "overlap_day_callbacks")},
            "publication_workers": effective["scheduler_settings"]["derived_publication_workers"],
            "streaming_dispatch_after_extraction": getattr(args, "streaming_dispatch_after_extraction", False),
            "release_worker_memory": getattr(args, "release_worker_memory", False),
            "parent_memory_reclaim_after_verified_day": bool(
                getattr(args, "release_worker_memory", False) and getattr(args, "audit_retention_outbox", None)),
            "worker_reclaim_threshold_mib": getattr(args, "worker_reclaim_threshold_mib", 0)},
        "f40_reuse_roots": [str(p.resolve()) for p in args.f40_reuse_root],
        "audit_retention": {"policy": "verified_daily" if getattr(args, "audit_retention_outbox", None) else "full_details",
                            "verification_workers": getattr(args, "audit_workers", 4)
                            if getattr(args, "audit_retention_outbox", None) else 1,
                            "output_policy_schema_version": output_policy,
                            "factor_blocks_persistent": output_policy == "diagnostic_full_v1",
                            "full_telemetry_persistent": output_policy == "diagnostic_full_v1"},
        "f40_matching_cache": str((args.output_root / "f40_matches").resolve())}
    args.output_root.mkdir(parents=True, exist_ok=True)
    atomic_write_json(record_root / "progress.json", {"phase": "raw_bank_start", "dates": execution_dates})
    phase_started = time.perf_counter()
    result["runner_phase_seconds"] = {"startup_validation": phase_started-started}
    try:
        outcome = compute_panel(args, specs, window, execution_dates, registry_path, gate, cfg=cfg, effective_config=effective)
        result["runner_phase_seconds"]["compute_panel"] = time.perf_counter()-phase_started
        phase_started = time.perf_counter()
        run_result = outcome.window_runs[window.window_id]
        if run_result.failed_dates or sorted((*run_result.processed_dates, *run_result.skipped_dates)) != execution_dates:
            raise ValueError("factor panel has missing or failed dates")
        if args.build_labels:
            label_runs = outcome.label_runs
            label_run = label_runs[registry.label_family_id]
            if label_run.failed_dates or sorted((*label_run.processed_dates, *label_run.skipped_dates)) != dates:
                raise ValueError("intraday labels have missing or failed dates")
        files = []
        for path in run_result.shard_paths:
            frame = pq.read_table(path).to_pandas()
            if not set(registry.factor_ids).issubset(frame.columns) or frame.duplicated(["date", "code"]).any():
                raise ValueError("factor panel columns or stock-day identities are invalid")
            values = frame[list(registry.factor_ids)].to_numpy(dtype=float)
            if np.isinf(values).any() or (np.abs(values[np.isfinite(values)]) > 1 + 1e-12).any():
                raise ValueError("factor panel contains invalid bounded values")
            if not set(frame["date"].astype(str)).issubset(set(execution_dates)):
                raise ValueError("factor panel contains an out-of-scope date")
            files.append({"path": str(path), "rows": len(frame), "columns": len(registry.factor_ids),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "finite_values": int(np.isfinite(values).sum())})
        validate_factor_statuses(run_result.manifests)
        result["f40_matching_references_checked"] = validate_matching_references(args.output_root / "f40_references")
        result["runner_phase_seconds"]["post_compute_validation"] = time.perf_counter()-phase_started
        result.update(passed=True, output_files=files, processed_dates=list(run_result.processed_dates),
            reused_dates=list(run_result.skipped_dates), complete_manifest_path=str(outcome.complete_manifest_path),
            factor_manifests=run_result.manifests)
    except Exception as exc:
        result.update(error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        result["wall_seconds"] = time.perf_counter() - started
        result["runner_body_300s_pass"] = bool(args.date and not args.diagnostic_stock
            and not result["profile_instrumented"]
            and not args.build_labels and not args.resume and not args.f40_reuse_root and result["passed"] and result["wall_seconds"] <= 300.)
        result["single_day_300s_pass"] = None
        result["timing_scope"] = "runner body; process startup/import and guard resource evidence require post-exit acceptance"
        atomic_write_json(record_root / "result.json", result)
        atomic_write_json(record_root / "progress.json", {"phase": "complete" if result["passed"] else "failed", "wall_seconds": result["wall_seconds"]})
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--runtime-parameters", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--date")
    profiler = parser.add_mutually_exclusive_group()
    profiler.add_argument("--diagnostic-stock", help="Profile one stock; excluded from the full-day performance gate")
    profiler.add_argument("--profile-stock", help="Profile one worker stock while computing the full universe; excluded from the performance gate")
    parser.add_argument("--execution-variant", choices=("optimized", "reference", "shadow"), default="optimized",
        help="Reference uses materialized pairs and legacy replay/response on one diagnostic stock-day")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--execution-dates-file", type=Path,
        help="Sorted JSON date list for this resume; the frozen calendar remains unchanged")
    parser.add_argument("--execution-record-root", type=Path,
        help="Separate records for the selected execution dates")
    parser.add_argument("--resume-source-revision", help="已校验的存储策略兼容版本；保留原运行身份")
    parser.add_argument("--audit-retention-outbox", type=Path, help="每日校验收据暂存目录；远端提交后释放")
    parser.add_argument("--audit-workers", type=int, choices=range(1, 17), default=4)
    parser.add_argument(
        "--output-policy",
        choices=("production_compact_v1", "diagnostic_full_v1"),
        default="production_compact_v1",
        help="生产只保留权威面板、可用性和紧凑收据；诊断模式保留完整遥测与因子块",
    )
    parser.add_argument("--build-labels", action="store_true")
    parser.add_argument("--preflight-only", action="store_true", help="Validate and record launch inputs without L2 extraction or factor computation")
    parser.add_argument("--python-runtime-manifest", type=Path,
        help="Verified company-server dependency-copy receipt; binds the interpreter to the run identity")
    parser.add_argument("--extract-workers", type=positive_int, default=1)
    parser.add_argument("--compute-workers", type=positive_int, default=2)
    parser.add_argument("--day-resource-policy", type=Path,
        help="Complete frozen-run input prescan: 16 ordinary workers, fewer on heavy dates")
    parser.add_argument("--compute-queue-depth", type=positive_int, default=4)
    parser.add_argument("--parser-threads", type=positive_int, default=2)
    parser.add_argument("--materialized-day-limit", type=positive_int, default=1)
    parser.add_argument("--streaming-dispatch-after-extraction", action="store_true",
        help="Prioritize stocks by complete input row counts after the three projected streams finish")
    parser.add_argument("--publication-workers", type=positive_int,
        help="Daily bucket publication threads, bounded by the CPU quota; default min(4, compute workers)")
    parser.add_argument("--object-publication-prefix", help="Verified company mc alias/bucket mapped to the mounted result filesystem")
    parser.add_argument("--object-publication-mount", type=Path, help="Filesystem mount corresponding to the object publication prefix")
    parser.add_argument("--compress-day-manifests", action="store_true", help="Losslessly gzip complete day telemetry; references bind compressed file bytes")
    parser.add_argument("--release-worker-memory", action="store_true",
        help="Return unused allocator pages after each complete stock task inside business timing")
    parser.add_argument("--worker-reclaim-threshold-mib", type=positive_int, default=0,
        help="With worker memory release, skip reclaim below this resident size; default every stock")
    parser.add_argument("--compute-memory-budget-gib", type=positive_int, default=0,
        help="Optional estimated working-set admission budget; the process guard remains authoritative")
    parser.add_argument("--compute-memory-bytes-per-input-row", type=positive_int, default=0,
        help="Measured conservative stock working-set estimate; set together with the admission budget")
    parser.add_argument("--memory-high-watermark-gib", type=positive_int, default=0,
        help="Pause new stock dispatch when the guarded cgroup reaches this memory use")
    parser.add_argument("--memory-resume-watermark-gib", type=positive_int, default=0,
        help="Resume stock dispatch after cgroup memory falls to this value")
    parser.add_argument("--compute-ramp-initial-workers", type=positive_int,
        help="Initial stock-task concurrency before completion-driven ramp-up")
    parser.add_argument("--prefetch-queue-depth", type=positive_int, default=0,
        help="Bounded next-day stock slices prefetched while the current day computes")
    parser.add_argument("--day-callback-cpu-tokens", type=nonnegative_int, default=0,
        help="CPU tokens reserved while the prior day validates and publishes")
    parser.add_argument("--overlap-day-callbacks", action="store_true",
        help="Validate and publish asynchronously alongside next-day computation")
    parser.add_argument("--local-temp-root", type=Path, default=Path.home() / ".cache/sirui-f40")
    parser.add_argument("--local-spool-root", type=Path,
        help="Optional separate local filesystem for bulk temporary fragments and F40 candidates; locks stay in local-temp-root")
    parser.add_argument("--local-derived-scratch", action="store_true",
        help="Stage derived fragments in a run-owned local temporary directory before daily publication")
    parser.add_argument("--f40-reuse-root", type=Path, action="append", default=[],
        help="Read-only compatible f40_matches directory; may be repeated")
    parser.add_argument("--f40-candidate-spool", action="store_true",
        help="Replay exact large-graph candidates from run-owned local disk instead of recomputing them")
    args = parser.parse_args(argv)
    if args.worker_reclaim_threshold_mib and not args.release_worker_memory:
        parser.error("--worker-reclaim-threshold-mib requires --release-worker-memory")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
