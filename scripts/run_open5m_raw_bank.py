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
from algobench.formal_runtime_v2 import validate_runtime_document as validate_runtime_parameters
from algobench.formal_quote_tick_cache import load_cached_quote_tick_validations
from algobench.formal_reference import load_formal_universe
from algobench.ml.artifacts import atomic_write_json
from algobench.formal_order_audit_storage import resolve_order_audit_storage
from algobench.formal_f40_execution import F40Execution, f40_execution
from algobench.formal_pair_batch_execution import PairBatchExecution, pair_batch_execution
from algobench.formal_f40_cache import index_matching_cache, validate_matching_references
from algobench.formal_raw_bank_startup import startup_record, raw_bank_scheduler_factory, raw_bank_settings_factory, object_publication_settings, profiling_active


def validate_sse_runtime(runtime, codes):
    from algobench.formal_structural_binding import resolve_stock_structural_scales, SSEStructuralCalibrationRequired
    for code in codes:
        if str(code).startswith("6"):
            resolve_stock_structural_scales(dict(bundle=runtime["structural_calibration"]), code)
            if "XSHG" not in runtime["kernel_calibration"].get("calibrated_exchanges", ()):
                raise SSEStructuralCalibrationRequired("SSE runtime also needs an independently accepted XSHG kernel calibration")


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("resource counts must be positive")
    return number


def publication_options(args):
    from algobench.formal_raw_bank_startup import object_publication_settings
    return dict(object_publication=object_publication_settings(args),
                staging_root=getattr(args, "local_spool_root", None) or getattr(args, "local_temp_root", None))


def write_control_json(args, path, payload):
    return atomic_write_json(path, payload, **publication_options(args))


def bind_run_identity(root, identity, *, resume, publication=None):
    path = root / "run_identity.json"
    publisher = (publication or {}).get("object_publication")
    current = publisher.read_json(path, optional=True) if publisher else json.loads(path.read_text()) if path.exists() else None
    if current is not None:
        if not resume:
            raise ValueError("existing factor run requires --resume")
        if current != identity:
            raise ValueError("factor resume input, parameter or registry identity differs")
    elif resume:
        raise ValueError("factor resume requires an existing run identity")
    else:
        if any((root / name).exists() for name in ("result.json", "progress.json", "f40_matches", "f40_references")):
            raise ValueError("existing factor output has no compatible run identity")
        atomic_write_json(path, identity, **(publication or {}))


def compute_panel(args, specs, window, dates, registry_path, gate, *, cfg=None, effective_config=None):
    from algobench.formal_raw_bank_startup import prepare_worker_parameter_preload
    prepare_worker_parameter_preload(args.runtime_parameters)
    audit_policy = getattr(args, 'order_audit_storage', 'full')
    if audit_policy != 'full' and len(dates) != 1:
        raise ValueError('memory order-audit policy requires one explicit production date')
    audit_storage = resolve_order_audit_storage(audit_policy, dates[0])
    variant = getattr(args, "execution_variant", "optimized")
    profile_stock = args.diagnostic_stock or getattr(args, "profile_stock", None)
    reference = variant == "reference"
    cache = args.output_root / "f40_matches" if getattr(args, "persist_f40_matching_cache", True) else None
    if cache is not None:
        cache.mkdir(parents=True, exist_ok=True)
    roots = [*([cache] if cache is not None else []), *args.f40_reuse_root]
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
        if effective_config is not None:
            write_control_json(args, args.output_root / "effective_config.json", {
                **effective_config, "effective_derived_scratch_root": str(derived_root.resolve()),
                "effective_f40_candidate_spool_root": str(candidate_root.resolve()) if candidate_root else None})
        index = Path(local) / "matching-index.json" if cache is not None or entries else None
        if index is not None:
            atomic_write_json(index, entries)
        resources = F40Execution(matching_lock=str(Path(local) / "matching.lock"),
            candidate_spool_root=str(candidate_root) if candidate_root else None,
            candidate_memory_bytes=getattr(args, "f40_candidate_memory_mib", 16) * 1024**2,
            business_revision=args.expected_revision,
            cache_root=str(cache.resolve()) if cache is not None else None,
            reuse_roots=tuple(str(p.resolve()) for p in args.f40_reuse_root),
            reference_root=str((args.output_root / "f40_references").resolve()) if index is not None else None,
            cache_index_path=str(index) if index is not None else None)
        pair_resources = PairBatchExecution(workers=getattr(args, "pair_batch_workers", 1),
            parallel_lock=str(Path(local) / "pair-batch.lock"))
        with f40_execution(resources), pair_batch_execution(pair_resources):
            return run_formal_windows(cfg or load_config(args.config), evaluation_config=specs,
                research_queries=True,
                sse_clock_profiles_by_date=getattr(args, "sse_profiles", {}),
                scheduler_factory=getattr(args, '_scheduler_factory', None) or
                    getattr(args, '_sse_scheduler_factory', None) or raw_bank_scheduler_factory(),
                universe_loader=(partial(load_formal_universe,
                    exchanges=('XSHG',)) if getattr(args, 'exchange', 'XSHE') == 'XSHG' else None),
                settings_factory=raw_bank_settings_factory(args),
                day_finalizer=getattr(args, '_day_finalizer', None),
                day_manifest_ready=getattr(args, '_day_manifest_ready', None),
                evaluation_ids=["intraday_open5m_vwap0944_0945_v1"], start=dates[0], end=dates[-1], dates=dates,
                workers=args.extract_workers, compute_workers=args.compute_workers,
                compute_queue_depth=args.compute_queue_depth, parser_threads_per_stream=args.parser_threads,
                materialized_day_limit=args.materialized_day_limit, worker_internal_threads=1,
                resume=args.resume, phase="evaluation", output_root=args.output_root, preregister_path=registry_path,
                feature_manifest_path=getattr(args, "feature_manifest", None),
                scope_runtime_contrast=getattr(args, "scope_runtime_contrast", None),
                priority_dates=tuple(day for day in getattr(args, "priority_dates", ()) if day in dates),
                range_priority_codes_by_date={args.date: tuple(getattr(args, "range_priority_code", ()))},
                frozen_parameters_by_window={window.window_id: args.runtime_parameters},
                candidate_gate_configs_by_window={window.window_id: gate.gate},
                frozen_gate_bundle_hashes_by_window={window.window_id: gate.bundle_sha256},
                train_artifact_mode="full" if variant != "optimized" else "sufficient",
                pair_scoring_mode={"reference": "store", "shadow": "shadow", "optimized": "stream"}[variant],
                event_replay_mode="legacy" if reference else "fused",
                response_execution_mode="legacy" if reference else "optimized", emit_stock_day_progress=True,
                stock_scoring_mode="reference" if reference else getattr(args, "stock_scoring_mode", "reference"),
                order_audit_storage=audit_storage,
                share_depth_replay=getattr(args, "share_depth_replay", False),
                capture_exactness_evidence=True,
                codes=[args.diagnostic_stock] if args.diagnostic_stock else None,
                profile_code=profile_stock or "", profile_date=args.date if profile_stock else "",
                profile_output=args.output_root / "stock_profile.pstats" if profile_stock else None,
                derived_scratch_root=derived_root, build_labels=args.build_labels,
                derived_bucket_count=getattr(args, "derived_bucket_count", 64),
                streaming_day_bucket_bytes=getattr(args, "streaming_day_bucket_bytes", 0),
                retain_full_day_manifests=False,
                object_publication=object_publication_settings(args),
                compress_day_manifests=getattr(args, "compress_day_manifests", False),
                release_worker_memory=getattr(args, "release_worker_memory", False),
                worker_reclaim_threshold_bytes=getattr(args, "worker_reclaim_threshold_mib", 0) * 1024**2,
                require_quote_tick_daily_validation=True,
                quote_tick_validation_loader=partial(load_cached_quote_tick_validations,
                    root=args.quote_tick_validation_root, window_token=window.output_token))


def validate_factor_statuses(manifests, *, object_publication=None, staging_root=None):
    for record in manifests:
        manifest = resolve_day_manifest(record, object_publication=object_publication, staging_root=staging_root)
        counts = manifest.get("factor_status_counts", {})
        missing = int(manifest.get("no_evidence_stock_count", 0))
        from algobench.formal_production_source_gaps import validate_gap_proofs
        if manifest.get("registered_source_gaps"):
            missing += len(validate_gap_proofs(manifest["registered_source_gaps"], manifest["date"]))
        if not counts or manifest.get("pending_calibration_count", 0):
            raise ValueError("factor status evidence is missing or parameters are pending")
        for factor, statuses in counts.items():
            if statuses.get("skipped", 0) != missing or any(count for status, count in statuses.items() if status not in {"computed", "skipped"}):
                raise ValueError(f"unexpected factor scorer status: {factor}: {statuses}")


def read_factor_panel(path, manifest, *, object_publication=None, staging_root=None):
    """按日清单绑定的内容身份回读面板。"""
    path = Path(path)
    if object_publication is None:
        return pq.read_table(path).to_pandas(), hashlib.sha256(path.read_bytes()).hexdigest()
    if staging_root is None:
        raise ValueError("object factor panel requires owned local readback staging")
    Path(staging_root).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="factor-panel-readback-", dir=staging_root) as temporary:
        local = Path(temporary) / "factors.parquet"
        digest = manifest["panel_parquet_sha256"]
        object_publication.stage_verified(path, local, expected_sha256=digest, maximum_bytes=64 * 1024**2)
        return pq.read_table(local).to_pandas(), digest


def run(args):
    started = time.perf_counter()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("business revision differs from the deployed checkout")
    if getattr(args,'clock_rate_basis','sequence') != 'sequence':
        raise ValueError('messages clock basis is incompatible with the native-sequence adapter unit')
    if getattr(args, 'clock_only', False):
        if not args.date or getattr(args, 'exchange', 'XSHE') != 'XSHG' or args.build_labels:
            raise ValueError('clock-only requires one XSHG date without labels')
        from algobench.sse_clock_runtime import prepare_daily_clock, prepare_saved_daily_clock
        from algobench.formal_reference import load_formal_universe
        cfg=load_config(args.config)
        target_universe=load_formal_universe(cfg,[args.date],exchanges=('XSHG',))
        if getattr(args,'clock_existing_raw',None) or getattr(args,'clock_existing_reference',None):
            if not (args.clock_existing_raw and args.clock_existing_reference):
                raise ValueError('saved clock-only needs both raw and reference observations')
            prepare_saved_daily_clock(args.date,raw_root=args.clock_existing_raw,
                reference_path=args.clock_existing_reference,root=args.output_root/'sse-clock'/args.date,
                revision=revision,bucket_seconds=args.clock_bucket_seconds,resume=args.resume,
                rate_basis=args.clock_rate_basis,target_codes=target_universe.code.tolist(),
                target_pool_identity=target_universe.attrs['xshg_reference_identity'],
                mapping=getattr(args,'clock_mapping','v2'),gap_seconds=getattr(args,'clock_gap_seconds',.3))
            return 0
        reference_codes=load_formal_universe(cfg,[args.date]).code.tolist()
        prepare_daily_clock(args.date,sse_codes=target_universe.code.tolist(),szse_codes=reference_codes,
            root=args.output_root/'sse-clock'/args.date,revision=revision,
            bucket_seconds=args.clock_bucket_seconds,resume=args.resume,rate_basis=args.clock_rate_basis,
            target_pool_identity=target_universe.attrs['xshg_reference_identity'],
            mapping=getattr(args,'clock_mapping','v2'),gap_seconds=getattr(args,'clock_gap_seconds',.3))
        return 0
    if "formal-results" in args.output_root.resolve().parts or args.output_root.resolve() == args.scratch_root.resolve():
        raise ValueError("output and scratch must be separate physical run roots")
    runtime = json.loads(args.runtime_parameters.read_text(encoding="utf-8"))
    specs_path = ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
    specs = load_formal_evaluation_specs(specs_path)
    window = specs.factor_windows["open5m_v1"]
    validate_runtime_parameters(runtime, window_spec=window)
    selected_code = args.diagnostic_stock or getattr(args, "profile_stock", None)
    if selected_code and str(selected_code).startswith("6"):
        validate_sse_runtime(runtime, [selected_code])
    args.sse_profiles = {}
    if getattr(args,'sse_clock_profiles',None) is not None:
        raise ValueError('v2 profiles are descriptive controls; formal SSE requires --sse-channel-index-root')
    include_sse=getattr(args,'exchange','XSHE')=='XSHG' or bool(selected_code and str(selected_code).startswith('6'))
    if include_sse:
        args.exchange='XSHG'
    dates = [args.date] if args.date else runtime["kernel_calibration"]["dates"]
    if getattr(args, 'production_scope', None) is not None:
        from algobench.formal_factor_production_scope import load_scope
        scope = load_scope(args.production_scope, expected_sha256=args.production_scope_sha256,
            runtime_path=args.runtime_parameters, runtime=runtime,
            exchange=getattr(args, 'exchange', 'XSHE'), selected_date=args.date)
        dates = [args.date] if args.date else scope['dates']
    from algobench.formal_scope_runtime import validate_contrast_dates
    validate_contrast_dates(getattr(args, "scope_runtime_contrast", None), dates)
    if getattr(args, "range_priority_code", ()) and not args.date:
        raise ValueError("measured range priority requires one explicit date")
    if getattr(args, "priority_dates_file", None):
        from algobench.formal_factor_run_schedule import load_priority_dates, ordered_dates
        args.priority_dates = load_priority_dates(args.priority_dates_file)
        ordered_dates(scope['dates'] if getattr(args, 'production_scope', None) is not None
                      else runtime["kernel_calibration"]["dates"], args.priority_dates)
    if (args.diagnostic_stock or getattr(args, "profile_stock", None)) and not args.date:
        raise ValueError("stock profiling requires an explicit date")
    variant = getattr(args, "execution_variant", "optimized")
    if variant != "optimized" and (not args.diagnostic_stock or args.f40_reuse_root or args.resume):
        raise ValueError("reference validation requires a fresh explicit stock-day without matching reuse")
    if runtime.get("structural_benchmark_only", False) and dates != runtime["structural_calibration"]["dates"]:
        raise ValueError("benchmark parameters cannot be used on other dates")
    registry_path = ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"
    if getattr(args, "feature_manifest", None):
        if args.build_labels or getattr(args, "exchange", "XSHE") != "XSHE":
            raise ValueError("model328 old-source mode requires XSHE factor-only computation")
        from algobench.formal_model328_manifest import load_feature_registry
        registry = load_feature_registry(args.feature_manifest)
        registry_path = registry.path
    else:
        registry = load_count_proxy_registry(registry_path)
    if registry.schema_version != COUNT_PROXY_RAW_BANK_SCHEMA_VERSION:
        raise ValueError("raw-bank registry is required")
    contrast = getattr(args, "scope_runtime_contrast", None)
    if contrast is not None:
        from algobench.formal_model328_manifest import load_feature_manifest
        from algobench.formal_runtime_v2 import current_replay_parameter_binding
        from algobench.formal_scope_runtime import validate_scope_binding
        if args.build_labels or not args.feature_manifest:
            raise ValueError("Z3-C requires an explicit factor-only scope")
        validate_scope_binding(load_feature_manifest(args.feature_manifest), current_replay_parameter_binding(runtime),
            runtime_sha256=hashlib.sha256(args.runtime_parameters.read_bytes()).hexdigest(), comparison_old_runtime=True)
    gate = load_frozen_gate_bundle(args.runtime_parameters, window_spec=window)
    cfg = load_config(args.config)
    if not args.preflight_only and getattr(args, 'quote_tick_validation_root', None) is None:
        raise ValueError('research scoring requires --quote-tick-validation-root with an accepted cached validation; live legacy L1 queries are disabled')
    if include_sse and not args.diagnostic_stock:
        from algobench.formal_reference import load_formal_universe
        sse_universe=load_formal_universe(cfg, dates, exchanges=('XSHG',))
        if sse_universe.empty:
            # Resolve a native SSE code so missing independent calibration is
            # diagnosed before any clock or scoring data is read.
            validate_sse_runtime(runtime,['600000'])
            raise ValueError('accepted XSHG L1 universe is required for scoring')
        validate_sse_runtime(runtime,sse_universe.code.unique())
    if include_sse:
        from algobench.sse_channel_sequence import load_equity_indices
        index_root=getattr(args,'sse_channel_index_root',None)
        if index_root is None:raise ValueError('formal SSE requires explicit Q_equity channel indices')
        if args.build_labels:raise ValueError('SSE reconstruction evidence ends exclusively at 09:35')
        args.sse_profiles=load_equity_indices(index_root,dates)
    effective = startup_record(cfg, args, runtime, registry, registry_path, specs, specs_path)
    from algobench.formal_pair_shard_execution import current_pair_shard_execution
    effective['production_pair_sharding'] = current_pair_shard_execution().metadata()
    from algobench.formal_factor_native_execution import native_pair_metadata
    from algobench.formal_pair_native import current_pair_native_execution
    native_identity = native_pair_metadata(current_pair_native_execution())
    if native_identity is not None:
        effective['native_pair_engine'] = native_identity
    args.output_root.mkdir(parents=True, exist_ok=True)
    if args.preflight_only:
        write_control_json(args, args.output_root / "startup_preflight.json", effective)
        return 0
    bind_run_identity(args.output_root, {"schema_version": "open5m-raw-bank-resume-v2",
        "business_revision": revision,
        "dates": dates, "runtime_content_sha256": runtime["bundle_content_sha256"],
        "registry_sha256": hashlib.sha256(registry_path.read_bytes()).hexdigest(),
        "feature_manifest": effective.get("feature_manifest"),
        **({"scope_runtime_contrast": contrast} if contrast else {}),
        "date_schedule": effective.get("date_schedule"),
        "range_priority_codes": effective.get("range_priority_codes", []),
        "pair_batch_workers": getattr(args, "pair_batch_workers", 1),
        "production_pair_sharding": effective['production_pair_sharding'],
        **({'native_pair_engine':native_identity} if native_identity is not None else {}),
        "persist_f40_matching_cache": getattr(args, "persist_f40_matching_cache", True),
        "config_sha256": hashlib.sha256(args.config.read_bytes()).hexdigest(),
        "resolved_base_config": effective["base_config"],
        "scheduler_settings": effective["scheduler_settings"],
        "window_config": effective["window_config"],
        "l1_manifest": effective["l1_manifest"],
        "sse_clock_profiles": effective.get("sse_clock_profiles"),
        **({"sse_channel_indices": effective.get("sse_channel_indices")} if include_sse else {}),
        "research_query_policy": "single-day-code-range-v1",
        "quote_tick_validation_root": str(args.quote_tick_validation_root.resolve()) if getattr(args, 'quote_tick_validation_root', None) else None,
        "python_runtime": effective["python_runtime"],
        "object_publication": effective["day_bucket_publication"]["object_publication"],
        "day_manifest_compression": "gzip" if getattr(args, "compress_day_manifests", False) else None,
        "execution_variant": variant,
        "diagnostic_stock": args.diagnostic_stock, "profile_stock": getattr(args, "profile_stock", None),
        "labels_built": args.build_labels}, resume=args.resume, publication=publication_options(args))
    write_control_json(args, args.output_root / "effective_config.json", effective)
    validate_matching_references(args.output_root / "f40_references")
    result = {"schema_version": "open5m-raw-bank-run-v1", "business_revision": revision,
        **({"scope_runtime_contrast": contrast} if contrast else {}),
        "feature_manifest": effective.get("feature_manifest"),
        "dates": dates, "runtime_parameters": str(args.runtime_parameters.resolve()), "runtime_content_sha256": runtime["bundle_content_sha256"],
        "registry_sha256": hashlib.sha256(registry_path.read_bytes()).hexdigest(), "full_factor_bank_benchmark": bool(args.date and not args.diagnostic_stock),
        "diagnostic_stock": args.diagnostic_stock, "profile_stock": getattr(args, "profile_stock", None),
        "profile_instrumented": bool(args.diagnostic_stock or getattr(args, "profile_stock", None)
                                     or profiling_active()),
        "execution_variant": variant,
        "benchmark_parameters": runtime.get("structural_benchmark_only", False), "formal_column_count": len(registry.formal_factor_ids),
        "diagnostic_column_count": len(registry.diagnostic_factor_ids),
        "labels_built": args.build_labels, "performance_limit_seconds": 300., "passed": False,
        "resources": {**{name: getattr(args, name) for name in ("extract_workers", "compute_workers",
            "compute_queue_depth", "parser_threads", "materialized_day_limit",
            "compute_memory_budget_gib", "compute_memory_bytes_per_input_row")},
            "publication_workers": effective["scheduler_settings"]["derived_publication_workers"],
            "streaming_dispatch_after_extraction": getattr(args, "streaming_dispatch_after_extraction", False),
            "compute_workers_after_extraction": effective["scheduler_settings"]["streaming_compute_workers_after_extraction"],
            "derived_bucket_count": getattr(args, "derived_bucket_count", 64),
            "release_worker_memory": getattr(args, "release_worker_memory", False),
            "worker_reclaim_threshold_mib": getattr(args, "worker_reclaim_threshold_mib", 0)},
        "f40_reuse_roots": [str(p.resolve()) for p in args.f40_reuse_root],
        "f40_matching_cache": (str((args.output_root / "f40_matches").resolve())
            if getattr(args, "persist_f40_matching_cache", True) else None)}
    args.output_root.mkdir(parents=True, exist_ok=True)
    write_control_json(args, args.output_root / "progress.json", {"phase": "raw_bank_start", "dates": dates})
    phase_started = time.perf_counter()
    result["runner_phase_seconds"] = {"startup_validation": phase_started-started}
    try:
        outcome = compute_panel(args, specs, window, dates, registry_path, gate, cfg=cfg, effective_config=effective)
        result["runner_phase_seconds"]["compute_panel"] = time.perf_counter()-phase_started
        result["multiwindow_phase_seconds"] = dict(getattr(outcome, "phase_seconds", {}))
        phase_started = time.perf_counter()
        run_result = outcome.window_runs[window.window_id]
        if run_result.failed_dates or sorted((*run_result.processed_dates, *run_result.skipped_dates)) != dates:
            raise ValueError("factor panel has missing or failed dates")
        if args.build_labels:
            label_runs = outcome.label_runs
            label_run = label_runs[registry.label_family_id]
            if label_run.failed_dates or sorted((*label_run.processed_dates, *label_run.skipped_dates)) != dates:
                raise ValueError("intraday labels have missing or failed dates")
        files = []
        if len(run_result.shard_paths) != len(run_result.manifests):
            raise ValueError("factor panels and day manifests have different coverage")
        publication = publication_options(args)
        for path, record in zip(run_result.shard_paths, run_result.manifests):
            manifest = resolve_day_manifest(record, share_feature_scopes=True, **publication)
            frame, digest = read_factor_panel(path, manifest, **publication)
            if not set(registry.factor_ids).issubset(frame.columns) or frame.duplicated(["date", "code"]).any():
                raise ValueError("factor panel columns or stock-day identities are invalid")
            values = frame[list(registry.factor_ids)].to_numpy(dtype=float)
            if np.isinf(values).any() or (np.abs(values[np.isfinite(values)]) > 1 + 1e-12).any():
                raise ValueError("factor panel contains invalid bounded values")
            if not set(frame["date"].astype(str)).issubset(set(dates)):
                raise ValueError("factor panel contains an out-of-scope date")
            files.append({"path": str(path), "rows": len(frame), "columns": len(registry.factor_ids),
                "sha256": digest, "finite_values": int(np.isfinite(values).sum())})
            validate_factor_statuses((manifest,))
            if getattr(args, "_day_manifest_validated", None) is not None:
                args._day_manifest_validated(record, manifest)
        result["f40_matching_references_checked"] = validate_matching_references(args.output_root / "f40_references")
        result["runner_phase_seconds"]["post_compute_validation"] = time.perf_counter()-phase_started
        result.update(passed=True, output_files=files, processed_dates=list(run_result.processed_dates),
            reused_dates=list(run_result.skipped_dates), complete_manifest_path=str(outcome.complete_manifest_path),
            factor_manifests=run_result.manifests)
    except Exception as exc:
        result.update(error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        if getattr(args,'_sse_spool_owner',None) is not None:
            args._sse_spool_owner.cleanup()
        result["wall_seconds"] = time.perf_counter() - started
        result["runner_body_300s_pass"] = bool(args.date and not args.diagnostic_stock
            and not result["profile_instrumented"]
            and not args.build_labels and not args.resume and not args.f40_reuse_root and result["passed"] and result["wall_seconds"] <= 300.)
        result["single_day_300s_pass"] = None
        result["timing_scope"] = "runner body; process startup/import and guard resource evidence require post-exit acceptance"
        write_control_json(args, args.output_root / "result.json", result)
        write_control_json(args, args.output_root / "progress.json", {"phase": "complete" if result["passed"] else "failed", "wall_seconds": result["wall_seconds"]})
    return 0


def main(argv=None, *, scheduler_factory=None, day_finalizer=None, day_manifest_ready=None,
         day_manifest_validated=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--feature-manifest", type=Path, help="Frozen 328-input manifest selecting the 256 old outputs")
    parser.add_argument("--scope-runtime-contrast", choices=("z3_c_old_runtime",))
    parser.add_argument("--priority-dates-file", type=Path, help="Execution priority; canonical coverage remains sorted")
    parser.add_argument("--runtime-parameters", type=Path, required=True)
    parser.add_argument('--production-scope', type=Path, help='独立且已验收的生产日期和股票覆盖')
    parser.add_argument('--production-scope-sha256', help='独立生产范围文件的完整SHA-256')
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--date")
    parser.add_argument("--range-priority-code", action="append", default=[], help="Read a measured complete stock range before remaining disjoint ranges")
    parser.add_argument("--share-depth-replay", action="store_true")
    parser.add_argument("--order-audit-storage", choices=("full", "memory_summary"), default="full")
    parser.add_argument("--stock-scoring-mode", choices=("reference", "matrix"), default="reference")
    parser.add_argument("--pair-batch-workers", type=int, choices=(1, 3), default=1, help="Reserved CPU slots for independent heavy pair batch outputs")
    parser.add_argument('--exchange',choices=('XSHE','XSHG'),default='XSHE')
    parser.add_argument('--clock-only',action='store_true',help='Generate causal XSHG clocks without parameter binding or scoring')
    parser.add_argument('--clock-bucket-seconds',type=float,default=1.)
    parser.add_argument('--clock-mapping',choices=('v2','v3'),default='v2')
    parser.add_argument('--sse-channel-index-root',type=Path,help='Verified Q_equity channel-index directory')
    parser.add_argument('--clock-gap-seconds',type=float,default=.3)
    parser.add_argument('--clock-rate-basis',choices=('messages','sequence'),default='sequence',
        help='Native sequence boundary mapping; messages is rejected because its unit differs')
    parser.add_argument('--clock-existing-raw',type=Path,help='Retained three-table directory for query-free clock-only')
    parser.add_argument('--clock-existing-reference',type=Path,help='Retained top3 reference parquet for query-free clock-only')
    parser.add_argument("--sse-clock-profiles", type=Path,
        help="Accepted stock-day channel profiles built by build_sse_clock_profiles.py")
    parser.add_argument('--quote-tick-validation-root', type=Path,
        help='Existing hash-bound formal quote validation and panel membership; required for scoring without live L1 queries')
    profiler = parser.add_mutually_exclusive_group()
    profiler.add_argument("--diagnostic-stock", help="Profile one stock; excluded from the full-day performance gate")
    profiler.add_argument("--profile-stock", help="Profile one worker stock while computing the full universe; excluded from the performance gate")
    parser.add_argument("--execution-variant", choices=("optimized", "reference", "shadow"), default="optimized",
        help="Reference uses materialized pairs and legacy replay/response on one diagnostic stock-day")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--build-labels", action="store_true")
    parser.add_argument("--preflight-only", action="store_true", help="Validate and record launch inputs without L2 extraction or factor computation")
    parser.add_argument("--python-runtime-manifest", type=Path,
        help="Verified company-server dependency-copy receipt; binds the interpreter to the run identity")
    parser.add_argument("--extract-workers", type=positive_int, default=1)
    parser.add_argument("--compute-workers", type=positive_int, default=2)
    parser.add_argument("--compute-workers-after-extraction", type=positive_int,
        help="Streaming compute capacity after all daily SQL and parsing have completed")
    parser.add_argument("--compute-queue-depth", type=positive_int, default=4)
    parser.add_argument("--parser-threads", type=positive_int, default=4)
    parser.add_argument("--materialized-day-limit", type=positive_int, default=1)
    parser.add_argument("--streaming-dispatch-after-extraction", action="store_true",
        help="Prioritize stocks by complete input row counts after the three projected streams finish")
    parser.add_argument("--streaming-next-day-after-extraction", action="store_true",
        help="本日取数结束并提交首批股票后，通知有界日流水线准入下一日")
    parser.add_argument("--publication-workers", type=positive_int,
        help="Daily bucket publication threads, bounded by the CPU quota; default min(4, compute workers)")
    parser.add_argument("--derived-bucket-count", type=positive_int, default=64,
        help="派生制品的日内存储桶数；不改变股票覆盖、数值和订单审计")
    parser.add_argument("--object-publication-prefix", help="Verified company mc alias/bucket mapped to the mounted result filesystem")
    parser.add_argument("--object-publication-mount", type=Path, help="Filesystem mount corresponding to the object publication prefix")
    parser.add_argument("--compress-day-manifests", action="store_true", help="Losslessly gzip complete day telemetry; references bind compressed file bytes")
    parser.add_argument("--streaming-day-bucket-bytes", type=positive_int, default=0,
        help="已完成提取后，与评分共享计算池，按完整股票和字节预算提前发布日桶")
    parser.add_argument("--release-worker-memory", action="store_true",
        help="Return unused allocator pages after each complete stock task inside business timing")
    parser.add_argument("--worker-reclaim-threshold-mib", type=positive_int, default=0,
        help="With worker memory release, skip reclaim below this resident size; default every stock")
    parser.add_argument("--compute-memory-budget-gib", type=positive_int, default=0,
        help="Optional estimated working-set admission budget; the 100 GiB guard remains authoritative")
    parser.add_argument("--compute-memory-bytes-per-input-row", type=positive_int, default=0,
        help="Measured conservative stock working-set estimate; set together with the admission budget")
    parser.add_argument("--local-temp-root", type=Path, default=Path.home() / ".cache/sirui-f40")
    parser.add_argument("--local-spool-root", type=Path,
        help="Optional separate local filesystem for bulk temporary fragments and F40 candidates; locks stay in local-temp-root")
    parser.add_argument("--local-derived-scratch", action="store_true",
        help="Stage derived fragments in a run-owned local temporary directory before daily publication")
    parser.add_argument("--f40-reuse-root", type=Path, action="append", default=[],
        help="Read-only compatible f40_matches directory; may be repeated")
    parser.add_argument("--persist-f40-matching-cache", action=argparse.BooleanOptionalAction, default=True,
        help="保存供其他执行复用的 F40 匹配缓存；完整订单审计始终保留")
    parser.add_argument("--f40-candidate-spool", action="store_true",
        help="Replay exact large-graph candidates from run-owned local disk instead of recomputing them")
    parser.add_argument("--f40-candidate-memory-mib", type=int, default=16,
        help="单股票精确候选的只读内存复用上限，0 至 1024 MiB；超限按原规则重新生成")
    args = parser.parse_args(argv)
    args._scheduler_factory, args._day_finalizer = scheduler_factory, day_finalizer
    args._day_manifest_ready = day_manifest_ready
    args._day_manifest_validated = day_manifest_validated
    if not 0 <= args.f40_candidate_memory_mib <= 1024:
        parser.error("--f40-candidate-memory-mib must be between zero and 1024")
    if args.worker_reclaim_threshold_mib and not args.release_worker_memory:
        parser.error("--worker-reclaim-threshold-mib requires --release-worker-memory")
    try:
        return run(args)
    finally:
        if getattr(args,'_sse_spool_owner',None) is not None:
            args._sse_spool_owner.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
