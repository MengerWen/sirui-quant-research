"""Resolve and record the inputs consumed by the formal raw-bank runner."""

from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import sys
import shutil

from .formal_reference import load_formal_dates
from .formal_pairing import SPECIAL_LANE_SIMILARITY_CONTRACT
from .ml.artifacts import sha256_file
from .paths import ensure_reuse_paths, rqdata_batch_manifest_path, rqdata_raw_path


def file_identity(path):
    path = Path(path).resolve()
    return {"path": str(path), "file_sha256": sha256_file(path)}


def list_identity(values):
    return hashlib.sha256(json.dumps(list(values), ensure_ascii=False,
        separators=(",", ":")).encode("utf-8")).hexdigest()


def scheduler_arguments(args):
    return dict(extract_workers=args.extract_workers,
        compute_workers=args.compute_workers, compute_queue_depth=args.compute_queue_depth,
        parser_threads_per_stream=args.parser_threads,
        materialized_day_limit=args.materialized_day_limit, worker_internal_threads=1,
        **raw_bank_settings_overrides(args))


def streaming_memory_arguments(args):
    budget_gib = getattr(args, "compute_memory_budget_gib", 0)
    if budget_gib > 80:
        raise ValueError("raw-bank compute estimate budget must leave 20 GiB inside the 100 GiB guard")
    return dict(streaming_memory_budget_bytes=budget_gib * 1024**3,
        streaming_memory_bytes_per_input_row=getattr(args, "compute_memory_bytes_per_input_row", 0))


def raw_bank_settings_factory(args):
    from functools import partial
    return partial(_raw_bank_settings_from_env, pair_batch_workers=getattr(args, "pair_batch_workers", 1),
        **raw_bank_settings_overrides(args))


def _raw_bank_settings_from_env(*, pair_batch_workers=1, **options):
    from snapshot.scheduler import SchedulerSettings
    settings = SchedulerSettings.from_env(**options)
    extra = pair_batch_workers - 1
    if extra and (settings.compute_workers + settings.parser_threads_per_stream + extra > settings.quota.cpu_cores
            or settings.streaming_compute_workers_after_extraction + extra > settings.quota.cpu_cores):
        raise ValueError("pair batch execution exceeds the unified parser/compute CPU budget")
    return settings


def raw_bank_settings_overrides(args):
    return dict(**streaming_memory_arguments(args),
        streaming_dispatch_after_extraction=getattr(args, "streaming_dispatch_after_extraction", False),
        streaming_next_day_after_extraction=getattr(args, "streaming_next_day_after_extraction", False),
        streaming_compute_workers_after_extraction=getattr(args, "compute_workers_after_extraction", None),
        derived_publication_workers=getattr(args, "publication_workers", None))


def object_publication_settings(args):
    from .artifact_io import ObjectPublication
    prefix = getattr(args, "object_publication_prefix", None)
    mount = getattr(args, "object_publication_mount", None)
    if bool(prefix) != bool(mount):
        raise ValueError("object publication prefix and mount must be supplied together")
    if not prefix:
        return None
    executable = shutil.which("mc")
    if not executable or sys.platform != "linux":
        raise ValueError("direct object publication requires the company Linux mc client")
    resolved_mount = str(Path(mount).resolve())
    return ObjectPublication(resolved_mount, prefix, str(Path(executable).resolve()),
        native_control_reads=resolved_mount == "/home/wangly/hdd-store" and prefix == "sirui-wangly/wangly")


def object_publication_identity(cfg, args):
    publisher = object_publication_settings(args)
    if publisher is None:
        return None
    reference = file_identity(rqdata_batch_manifest_path(cfg.output_root))
    publisher.target(args.output_root / "publication-mapping-check")
    if publisher.readback_sha256(reference["path"]) != reference["file_sha256"]:
        raise ValueError("object publication mount mapping differs from the accepted L1 manifest")
    return dict(settings=asdict(publisher), mapping_reference=reference,
        client=file_identity(publisher.executable), remote_mapping_verified=True)


def python_runtime_identity(manifest=None):
    result = dict(executable=sys.executable, prefix=sys.prefix, version=sys.version)
    if manifest is not None:
        source = json.loads(Path(manifest).read_text(encoding="utf-8"))
        if not source.get("passed") or Path(source["target"]).resolve() != Path(sys.prefix).resolve():
            raise ValueError("Python runtime differs from the verified company-server dependency copy")
        if source["staged_runtime"]["version"] != sys.version:
            raise ValueError("Python runtime version differs from the dependency-copy receipt")
        result["dependency_copy"] = file_identity(manifest)
    return result


def profiling_active():
    """兼容传统回调和 CPython monitoring 的插桩判定。"""
    monitoring = getattr(sys, "monitoring", None)
    return bool(os.environ.get('SIRUI_FACTOR_BOUNDARY_CPU_ROOT') or
        sys.getprofile() is not None or sys.gettrace() is not None or
        monitoring is not None and any(monitoring.get_tool(tool) is not None for tool in range(6)))


def native_allocation_environment(*, require_no_thp=False):
    import os
    import pyarrow as pa
    thp = None
    if sys.platform == "linux":
        status = Path("/proc/self/status").read_text()
        values = [line.split()[1] for line in status.splitlines() if line.startswith("THP_enabled:")]
        if len(values) == 1:
            thp = int(values[0])
    if require_no_thp and sys.platform == "linux" and thp != 0:
        raise ValueError("model328 requires disabled process transparent huge pages before native imports")
    return dict(environment={name: os.environ.get(name) for name in
        ("NUMPY_MADVISE_HUGEPAGE", "MIMALLOC_ALLOW_THP", "ARROW_DEFAULT_MEMORY_POOL")},
        arrow_memory_pool=pa.default_memory_pool().backend_name, process_thp_enabled=thp)


def resolve_scheduler_settings(cfg, args):
    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    return _raw_bank_settings_from_env(pair_batch_workers=getattr(args, "pair_batch_workers", 1),
        **scheduler_arguments(args))


def prepare_worker_parameter_preload(runtime_path):
    """Bind optional forkserver preparation to the exact frozen parameter file."""
    import os
    if sys.platform != 'linux':
        return
    os.environ['SIRUI_RAW_BANK_PARAMETER_PRELOAD'] = json.dumps(file_identity(runtime_path))


def parameter_preload_window():
    from .formal_evaluation_specs import load_formal_evaluation_specs
    root = Path(__file__).resolve().parents[4]
    path = root / '因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml'
    return load_formal_evaluation_specs(path).factor_windows['open5m_v1']


def raw_bank_scheduler_factory():
    """Use the existing scheduler with Linux forkserver kernel inheritance."""
    from snapshot.scheduler import DailyScheduler
    if sys.platform != "linux":
        return DailyScheduler
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    from functools import partial
    multiprocessing.set_forkserver_preload(["algobench.formal_raw_bank_worker_startup"])
    # Start the same forkserver inside business timing while reference loading
    # and extraction proceed. First submit still waits for complete preload.
    from multiprocessing import forkserver
    forkserver.ensure_running()
    return partial(DailyScheduler, compute_executor_factory=partial(
        ProcessPoolExecutor, mp_context=multiprocessing.get_context("forkserver")))


def close_idle_raw_bank_workers():
    """完整日签收后，退出当前业务进程拥有的空闲 forkserver。"""
    if sys.platform != "linux":
        return False
    import os
    from multiprocessing import active_children, forkserver
    server = forkserver._forkserver
    pid = server._forkserver_pid
    if pid is None:
        return False
    if active_children():
        raise RuntimeError("股票或审计工作进程仍在运行，不能关闭 forkserver")
    status = (Path("/proc") / str(pid) / "status").read_text()
    parent = int(next(line.split()[1] for line in status.splitlines() if line.startswith("PPid:")))
    if parent != os.getpid():
        raise RuntimeError("forkserver 不属于当前业务进程")
    # 已核对 Python 3.14 的停止入口：关闭本进程的存活 fd，并等待直属服务退出。
    server._stop()
    return True


def frozen_formal_calendar(runtime, selected_date):
    """Keep the accepted full calendar while restricting a binding regression."""
    dates = list(runtime["kernel_calibration"]["dates"])
    if runtime.get("binding_regression_only") is True:
        if not selected_date or dates != [selected_date]:
            raise ValueError("binding regression requires its single explicit date")
        from .formal_calibration_scope import FULL_DATES_SHA256
        from .paths import ALGOBENCH_ROOT
        inventory = ALGOBENCH_ROOT / "configs/open5m_calibration_dates_full_2024_2026q2_v1.txt"
        if sha256_file(inventory) != FULL_DATES_SHA256:
            raise ValueError("binding regression full calendar SHA-256 mismatch")
        dates = inventory.read_text(encoding="utf-8").splitlines()
    if len(dates) != 601 or dates != sorted(set(dates)) or (
        dates[0], dates[-1]) != ("2024-01-02", "2026-06-30"):
        raise ValueError("frozen formal calendar must contain the contracted 601 dates")
    if selected_date and selected_date not in dates:
        raise ValueError("single-day selection is outside the frozen formal calendar")
    return dates


def startup_record(cfg, args, runtime, registry, registry_path, specs, specs_path):
    """Validate the complete calendar and separate file and loader identities."""
    if args.date is None and getattr(args, "exchange", "XSHE") == "XSHE":
        from .formal_runtime_v2 import current_replay_parameter_binding
        current_replay_parameter_binding(runtime)
    scope_path = getattr(args, 'production_scope', None)
    scope_sha = getattr(args, 'production_scope_sha256', None)
    if bool(scope_path) != bool(scope_sha):
        raise ValueError('独立生产范围必须同时提供文件和SHA-256')
    production = None
    if scope_path is not None:
        from .formal_factor_production_scope import load_scope, validate_scope_universe
        frozen_formal_calendar(runtime, None)
        production = load_scope(scope_path, expected_sha256=scope_sha,
            runtime_path=args.runtime_parameters, runtime=runtime,
            exchange=getattr(args, 'exchange', 'XSHE'), selected_date=args.date)
        dates = production['dates']
    else:
        dates = frozen_formal_calendar(runtime, args.date)
    accepted = load_formal_dates(cfg, start_date=dates[0], end_date=dates[-1])
    accepted_scope = [day for day in accepted if day in set(dates)] if production is not None else accepted
    if accepted_scope != dates:
        raise ValueError("runtime dates differ from accepted L1 calendar: "
            f"missing={sorted(set(dates)-set(accepted))}; extra={sorted(set(accepted)-set(dates))}")
    if production is not None:
        selected_dates = [args.date] if args.date else dates
        from .formal_reference import load_formal_universe
        validate_scope_universe(production, load_formal_universe(cfg, selected_dates,
            exchanges=(production['exchange'],)), selected_dates)
    if cfg.output_root.resolve() == args.output_root.resolve():
        raise ValueError("accepted L1 cache root must differ from factor run output")
    price_scale = float(cfg.raw["runtime"]["price_scale"])
    if price_scale != 10000:
        raise ValueError("raw-bank base price_scale must match the accepted 10000 conversion")
    settings = resolve_scheduler_settings(cfg, args)
    binding = specs.evaluation("intraday_open5m_vwap0944_0945_v1")
    selected = [args.date] if args.date else dates
    from .formal_factor_run_schedule import ordered_dates
    priority = tuple(getattr(args, "priority_dates", ()))
    ordered_dates(dates, priority)
    feature_identity = None
    if getattr(args, "feature_manifest", None):
        from .formal_model328_manifest import load_feature_manifest
        from .formal_feature_scope import dependency_inventory
        from .formal_preregister_loader import load_count_proxy_registry
        manifest = load_feature_manifest(args.feature_manifest)
        feature_identity = {**file_identity(args.feature_manifest), "content_sha256": manifest["content_sha256"],
            "dependencies": dependency_inventory(load_count_proxy_registry(registry_path,
                historical_registration=True), manifest)}
    return {
        **({'production_scope': file_identity(scope_path),
            'calibration_dates_sha256': production['calibration_dates_sha256']} if production is not None else {}),
        "feature_manifest": feature_identity,
        **({"scope_runtime_contrast": args.scope_runtime_contrast}
           if getattr(args, "scope_runtime_contrast", None) else {}),
        "date_schedule": {"canonical_dates_sha256": list_identity(dates), "priority_dates": list(priority),
            "execution_dates": list(ordered_dates(selected, tuple(day for day in priority if day in selected)))},
        "schema_version": "open5m-raw-bank-startup-v1",
        "base_config": {**file_identity(cfg.path), "loader_config_hash": cfg.config_hash,
            "resolved_lowlat_src": str(cfg.lowlat_src), "resolved_snapshot_src": str(cfg.snapshot_src),
            "l1_cache_root": str(cfg.output_root), "price_scale": price_scale,
            "loader_only_sections": ["universe", "attention", "labels", "evaluation", "methods", "eval"],
            "loader_only_runtime_fields": ["time_bucket_s"],
            "consumer_continuous_only": False},
        "l1_manifest": file_identity(rqdata_batch_manifest_path(cfg.output_root)),
        "l1_reference_root": str(rqdata_raw_path(cfg.output_root)),
        "runtime": {**file_identity(args.runtime_parameters),
            "content_sha256": runtime["bundle_content_sha256"]},
        "registry": {**file_identity(registry_path), "formal_columns": list(registry.formal_factor_ids),
            "diagnostic_columns": list(registry.diagnostic_factor_ids),
            "formal_column_count": len(registry.formal_factor_ids),
            "diagnostic_column_count": len(registry.diagnostic_factor_ids)},
        "execution_variant": getattr(args, "execution_variant", "optimized"),
        "stock_scoring_mode": getattr(args, "stock_scoring_mode", "reference"),
        "share_depth_replay": getattr(args, "share_depth_replay", False),
        "order_audit_storage": getattr(args, "order_audit_storage", "full"),
        "scoring_implementation_contract": SPECIAL_LANE_SIMILARITY_CONTRACT,
        "research_query_policy": "single-day-code-range-v1",
        "quote_tick_validation_root": str(args.quote_tick_validation_root.resolve()) if getattr(args, 'quote_tick_validation_root', None) else None,
        "sse_clock_profiles": file_identity(args.sse_clock_profiles) if getattr(args, "sse_clock_profiles", None) else None,
        **({"sse_channel_indices": {d:{str(ch):i.identity for ch,i in indices.items()} for d,indices in args.sse_profiles.items()}}
           if getattr(args,'sse_profiles',{}) else {}),
        "profiling": {"stock": args.diagnostic_stock or getattr(args, "profile_stock", None),
            "limits_universe": bool(args.diagnostic_stock),
            "process_instrumented": profiling_active(),
            "eligible_for_performance_gate": not bool(args.diagnostic_stock or getattr(args, "profile_stock", None)
                                                       or profiling_active())},
        "python_runtime": python_runtime_identity(getattr(args, "python_runtime_manifest", None)),
        "native_allocation_environment": native_allocation_environment(),
        "window_config": {**file_identity(specs_path),
            "factor_window_id": binding.factor_window_id, "evaluation_id": binding.evaluation_id,
            "label_family_id": binding.label_family_id},
        "formal_dates": {"count": len(dates), "first": dates[0], "last": dates[-1],
            "dates": dates, "list_sha256": list_identity(dates), "accepted_l1_equal": True},
        "selected_dates": {"dates": selected, "list_sha256": list_identity(selected)},
        "range_priority_codes": list(getattr(args, "range_priority_code", ())),
        "pair_batch_execution": {"workers": getattr(args, "pair_batch_workers", 1),
            "reserved_extra_cores": getattr(args, "pair_batch_workers", 1) - 1,
            "minimum_rows": 250_000, "parallel_stock_limit": 1, "numeric_threads_per_task": 1},
        "day_manifest_retention": "verified_disk_reference",
        "day_manifest_compression": "gzip" if getattr(args, "compress_day_manifests", False) else None,
        "day_bucket_publication": {"workers": settings.derived_publication_workers,
            "streaming_target_bytes": getattr(args, "streaming_day_bucket_bytes", 0),
            "shared_compute_pool": bool(getattr(args, "streaming_day_bucket_bytes", 0)),
            "staging_root": "effective_derived_scratch_root", "readback_sha256": True,
            "object_publication": object_publication_identity(cfg, args)},
        "cli_resources": scheduler_arguments(args), "scheduler_settings": asdict(settings),
        "compute_process": {"start_method": "forkserver" if sys.platform == "linux" else "platform_default",
            "release_worker_memory": getattr(args, "release_worker_memory", False),
            "worker_reclaim_threshold_bytes": getattr(args, "worker_reclaim_threshold_mib", 0) * 1024**2,
            "preload_modules": ["algobench.formal_raw_bank_worker_startup"] if sys.platform == "linux" else [],
            "preload_start": "business_scheduler_factory_before_extraction",
            "preparation_timing": "inside business guard wall time"},
        "f40_local_temp_root": str(args.local_temp_root.resolve()),
        "local_spool_root": str(args.local_spool_root.resolve()) if getattr(args, "local_spool_root", None) else None,
        "f40_candidate_spool": getattr(args, "f40_candidate_spool", False),
        "persist_f40_matching_cache": getattr(args, "persist_f40_matching_cache", True),
        "effective_f40_candidate_spool_root": None,
        "local_derived_scratch": getattr(args, "local_derived_scratch", False),
        "effective_derived_scratch_root": None if getattr(args, "local_derived_scratch", False) else str(args.scratch_root.resolve()),
        "f40_reuse_roots": [str(path.resolve()) for path in args.f40_reuse_root],
        "build_labels": args.build_labels, "resume": args.resume,
        "output_root": str(args.output_root.resolve()), "scratch_root": str(args.scratch_root.resolve()),
        "business_revision": args.expected_revision,
    }
