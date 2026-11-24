"""Four-source factor execution, scientific acceptance and ordered daily merge."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import asdict
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
import pandas as pd

from .config import load_config
from .formal_reference import load_formal_universe
from .formal_model328_manifest import content_hash, source_columns
from .formal_factor_resources import observe_scope_resources, SourceFailure, HotStagingMonitor, staging_bytes
from .formal_factor_run_schedule import business_clock, FATAL_FAILURES
from .ml.artifacts import atomic_write_json, sha256_file
from .paths import ensure_reuse_paths
from .artifact_io import publish_file
from .replay_options import DEFAULT_REPLAY_OPTIONS, ReplayOptions

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "scripts"))
DIRECTORIES = dict(old="old256", cancel_buy="cancel-buy24", cancel_sell="cancel-sell24", depth="depth24")


def source_panel_frame(store, artifact, *, columns=None):
    if store.publisher:
        with TemporaryDirectory(prefix="source-panel-", dir=store.hot_root) as temporary:
            local = Path(temporary) / "factors.parquet"
            store.publisher.stage_verified(artifact["path"], local,
                expected_sha256=artifact["sha256"], maximum_bytes=64 * 1024**2)
            return pd.read_parquet(local, columns=columns)
    return pd.read_parquet(artifact["path"], columns=columns)


def resource_settings(resources):
    from snapshot.io import validate_codes, validate_date
    from snapshot.scheduler import ResourceQuota, SchedulerSettings
    if (resources.get("schema_version") != "szse-model328-resources-v1" or resources.get("cpu_cores") != 16 or
            resources.get("memory_gib") != 100 or resources.get("date_slots") != 1 or
            not 0 < resources.get("hot_derived_limit_bytes", 0) <= 8 * 1024**3):
        raise ValueError("model328 resource limits differ from the single-slot 100G contract")
    settings = SchedulerSettings(ResourceQuota(resources["cpu_cores"], resources["memory_gib"]), **resources["scheduler"])
    priorities = resources.get("measured_range_priority_codes_by_date", {})
    if not isinstance(priorities, dict):
        raise ValueError("measured range priority must map dates to complete stock codes")
    for day, codes in priorities.items():
        validate_date(day)
        validate_codes(codes)
    pair_workers = resources.get("pair_batch_workers", 1)
    from .formal_pair_shard_execution import PairShardExecution
    from .formal_workload_priority import HeavyStockPriority
    HeavyStockPriority(**resources.get('heavy_stock_priority', {}))
    shards = PairShardExecution(**resources.get('production_pair_sharding', {}))
    from .formal_factor_native_execution import native_factor_settings
    native_factor_settings(resources)
    from .formal_array_native import array_native_settings
    array_native_settings(resources)
    if shards.enabled and pair_workers != 1:
        raise ValueError('production pair sharding and pair batch threads cannot share the same CPU reservation')
    if type(pair_workers) is not int or pair_workers not in (1, 3):
        raise ValueError("pair batch workers must be one or three")
    unified = resources.get('shared_compute_budget', False)
    if type(unified) is not bool:
        raise ValueError('model328 shared compute budget setting must be boolean')
    if settings.streaming_next_day_after_extraction and not unified:
        raise ValueError('early next-day extraction requires the shared compute budget')
    if (not unified and settings.compute_workers + settings.parser_threads_per_stream + pair_workers - 1 > settings.quota.cpu_cores
            or settings.streaming_compute_workers_after_extraction + pair_workers - 1 > settings.quota.cpu_cores):
        raise ValueError("pair batch CPU allocation exceeds the sixteen-core source budget")
    if settings.extract_workers != 1 or settings.parser_threads_per_stream != 4 or settings.compute_workers > (16 if unified else 12):
        raise ValueError("model328 mixed extraction/compute allocation exceeds 16 cores")
    if type(resources.get("share_depth_replay", False)) is not bool:
        raise ValueError("model328 shared depth replay setting must be boolean")
    if type(resources.get('record_worker_cpu', False)) is not bool:
        raise ValueError('model328 worker CPU recording setting must be boolean')
    if type(resources.get("clock_delta_encoding", False)) is not bool:
        raise ValueError("channel clock delta encoding must be boolean")
    if type(resources.get("f40_grouped_assignment", False)) is not bool:
        raise ValueError("F40 grouped assignment must be boolean")
    if resources.get("order_audit_storage", "full") not in ("full", "memory_summary"):
        raise ValueError("model328 order audit policy must be full or memory_summary")
    backlog = resources.get('source_unsigned_backlog_days', 2)
    if type(backlog) is not int or not 0 <= backlog <= 64:
        raise ValueError('model328 unsigned source backlog must fit sixty-four days')
    if backlog > 2 and (not unified or resources.get('order_audit_storage') != 'memory_summary'):
        raise ValueError('larger unsigned source backlog requires shared compute and memory summaries')
    if resources.get("stock_scoring_mode", "reference") not in ("reference", "matrix"):
        raise ValueError("model328 stock scoring mode must be reference or matrix")
    threshold = resources.get("worker_reclaim_threshold_mib", 0)
    if (type(threshold) is not int or not 0 <= threshold <= resources["memory_gib"] * 1024
            or threshold and not resources.get("release_worker_memory")):
        raise ValueError("model328 worker reclaim threshold requires enabled release within the memory budget")
    audit_workers = resources.get("order_audit_workers", min(4, settings.compute_workers))
    if type(audit_workers) is not int or not 1 <= audit_workers <= min(12, settings.quota.cpu_cores):
        raise ValueError("model328 order audit workers must be between one and twelve within the CPU quota")
    if type(resources.get("f40_candidate_spool", True)) is not bool:
        raise ValueError("model328 F40 candidate spool setting must be boolean")
    if type(resources.get("persist_f40_matching_cache", True)) is not bool:
        raise ValueError("model328 persistent F40 matching cache setting must be boolean")
    candidate_memory = resources.get("f40_candidate_memory_mib", 16)
    if type(candidate_memory) is not int or not 0 <= candidate_memory <= 1024:
        raise ValueError("model328 F40 candidate memory must be between zero and 1024 MiB")
    buckets = resources.get("derived_bucket_count", 64)
    if type(buckets) is not int or not 1 <= buckets <= 64:
        raise ValueError("model328 derived bucket count must be between one and sixty-four")
    target_bytes = resources.get("streaming_day_bucket_bytes", 0)
    if type(target_bytes) is not int or not 0 <= target_bytes <= 512 * 1024**2:
        raise ValueError("model328 streaming day bucket bytes must be an integer within 512 MiB")
    return settings


def validate_source_keys(panel, day, codes, columns):
    if (list(panel.columns) != ["date", "code", *columns] or panel.code.astype(str).tolist() != list(codes) or
            not panel.date.astype(str).eq(day).all() or panel.duplicated(["date", "code"]).any() or
            np.isinf(panel[list(columns)].to_numpy(float)).any()):
        raise SourceFailure("factor source columns, values or canonical stock-day coverage differs")


def publish_source(store, day, source, attempt, panel, audit, acceptance, measured, resources,
                   *, prepare_mounted_parent=True, keep_staged_panel=False):
    columns = list(source_columns(store.manifest, source))
    validate_source_keys(panel, day, panel.code.astype(str).tolist(), columns)
    if content_hash(panel.code.astype(str).tolist()) != store.identity["stock_keys_sha256"][day]:
        raise SourceFailure("factor source differs from the accepted L1 stock universe")
    relative = Path(DIRECTORIES[source]) / "days" / day / attempt
    local = store.hot_root / relative
    local.mkdir(parents=True, exist_ok=False)
    if store.publisher and prepare_mounted_parent:
        # 已有面板读取接口使用挂载路径；每个来源目录先建立账户权限。
        (store.root / relative).mkdir(parents=True, exist_ok=True)
    panel.to_parquet(local / "factors.parquet", index=False)
    audit.to_parquet(local / "audit.parquet", index=False)
    atomic_write_json(local / "telemetry.json", measured)
    atomic_write_json(local / "acceptance.json", acceptance)
    files = [local / name for name in ("factors.parquet", "audit.parquet", "telemetry.json", "acceptance.json")]
    if staging_bytes(store.hot_root) > resources["hot_derived_limit_bytes"]:
        raise SourceFailure("model328 hot derived staging exceeds its verified byte limit", "guard")
    def publish(path):
        target = store.root / relative / path.name
        size = path.stat().st_size
        digest = publish_file(path, target, object_publication=store.publisher,
            remove_source=not (keep_staged_panel and path.name == "factors.parquet"),
            prepare_parent=not bool(store.publisher))
        return dict(path=str(target), sha256=digest, bytes=size,
                    role={"factors.parquet": "panel", "audit.parquet": "audit"}.get(path.name, "evidence"))
    with ThreadPoolExecutor(max_workers=resources["scheduler"]["derived_publication_workers"]) as pool:
        artifacts = list(pool.map(publish, files))
    scope = observe_scope_resources()
    manifest = dict(date=day, source=source, attempt=attempt, rows=len(panel), columns=columns,
                    artifacts=artifacts, acceptance=acceptance, run_identity_sha256=store.identity_hash,
                    scope_resource_observation=scope)
    digest = store.write_json(relative / "manifest.json", manifest)
    artifacts.append(dict(path=str(store.root / relative / "manifest.json"), sha256=digest, role="manifest"))
    return dict(date=day, source=source, attempt=attempt, status="accepted", columns=columns,
                **({"registered_source_gaps": acceptance["registered_source_gaps"]} if acceptance.get("registered_source_gaps") else {}),
                run_identity_sha256=store.identity_hash, stock_keys_sha256=store.identity["stock_keys_sha256"][day],
                artifacts=artifacts, business_correctness_passed=True, resource_passed=True,
                scope_resource_observation=scope)


def _order_audit_result(future):
    try:
        return future.result()
    except SourceFailure:
        raise
    except Exception as error:
        raise SourceFailure("old256 independent order evidence failed", "global_contract") from error


def merge_factor_sources(store, day, attempt, *, codes, started, source_gap_registry=None, prepare_parent=True,
                         use_staged_panels=False):
    from .formal_factor_merge_native import panel_merger, write_native_panel
    from .formal_production_source_gaps import validate_gap_proofs, validate_gap_rows
    def read_receipt(source):
        accepted = store.load_with_sha256(day, source)
        if accepted is None: raise SourceFailure("328-column merge requires all four accepted sources")
        receipt, receipt_sha256 = accepted
        artifact = next(item for item in receipt["artifacts"] if item["role"] == "panel")
        return source, artifact, receipt_sha256, receipt.get("registered_source_gaps", [])
    receipts = store.read_sources(read_receipt,sources=DIRECTORIES)
    artifacts = {source:artifact for source,artifact,_,_ in receipts}
    source_receipts = {source:digest for source,_,digest,_ in receipts}
    source_gaps = {source:gaps for source,_,_,gaps in receipts}
    model_columns = [item["model_column"] for item in store.manifest["features"]]
    gaps = source_gaps["old"]
    if any(value != gaps for value in source_gaps.values()):
        raise SourceFailure("four-source registered gap evidence differs", "global_contract")
    registry = source_gap_registry
    if registry is not None:
        expected_gaps = {row["code"] for row in registry["document"]["entries"] if row["date"] == day}
        if {row.get("code") for row in gaps} != expected_gaps:
            raise SourceFailure("production registered source-gap coverage differs", "global_contract")
    relative = Path("model328/shards") / ("date=" + day + ".parquet")
    local = store.hot_root / relative
    local.parent.mkdir(parents=True, exist_ok=True)
    features = {source:[{"original_column":item["original_column"],"model_column":item["model_column"]}
                        for item in store.manifest["features"] if item["source"]==source] for source in DIRECTORIES}
    native = panel_merger()
    written = False
    with TemporaryDirectory(prefix="merge-panel-",dir=store.hot_root) as directory:
        paths = {}
        if native is not None or use_staged_panels:
            def stage(source):
                artifact = artifacts[source]
                path = Path(artifact["path"])
                if use_staged_panels:
                    relative_source = Path(DIRECTORIES[source]) / "days" / day / attempt / "factors.parquet"
                    if path != store.root / relative_source:
                        raise SourceFailure("staged panel receipt is outside its current source attempt")
                    path = store.hot_root / relative_source
                    # Publication has already read back the full remote bytes for this digest.
                    if sha256_file(path) != artifact["sha256"]:
                        raise SourceFailure("staged source panel differs from its accepted object receipt")
                elif store.publisher:
                    path = Path(directory)/(source+".parquet")
                    store.publisher.stage_verified(artifact["path"],path,expected_sha256=artifact["sha256"],
                                                   maximum_bytes=64*1024**2)
                return source,path
            paths = dict(store.read_sources(stage,sources=DIRECTORIES))
        if native is not None:
            request = dict(date=day,codes=list(codes),gap_codes=sorted(validate_gap_proofs(gaps,day)),model_columns=model_columns,
                sources={source:dict(path=str(path),sha256=artifacts[source]["sha256"],features=features[source])
                         for source,path in paths.items()})
            written = write_native_panel(native,request,Path(directory)/"merged.parquet",local)
        if not written:
            def read_frame(source):
                if source in paths and not store.publisher and sha256_file(paths[source]) != artifacts[source]["sha256"]:
                    raise SourceFailure("local source panel digest differs from its accepted receipt")
                frame = pd.read_parquet(paths[source]) if source in paths else source_panel_frame(store,artifacts[source])
                columns = list(source_columns(store.manifest,source))
                validate_source_keys(frame,day,codes,columns)
                return frame[columns].rename(columns={item["original_column"]:item["model_column"] for item in features[source]})
            keys = pd.DataFrame(dict(date=[day]*len(codes),code=codes))
            panels = store.read_sources(read_frame,sources=DIRECTORIES)
            result = pd.concat([keys,*panels],axis=1)[["date","code",*model_columns]]
            validate_gap_rows(result,model_columns,gaps,day)
            result.to_parquet(local,index=False)
        if use_staged_panels:
            for path in paths.values():
                path.unlink()
    digest = publish_file(local, store.root / relative, object_publication=store.publisher, remove_source=True, prepare_parent=prepare_parent)
    audit_relative = Path("model328/audits") / (day + ".json")
    audit_hash = store.write_json(audit_relative, dict(date=day, rows=len(codes), columns=model_columns,
        **({"registered_source_gaps": gaps, "availability_reason": "registered_source_gap"} if gaps else {}),
        source_receipts=source_receipts, stock_keys_sha256=store.identity["stock_keys_sha256"][day]))
    scope = observe_scope_resources()
    manifest_relative = Path("model328/manifests") / (day + ".json")
    manifest_hash = store.write_json(manifest_relative, dict(date=day, source_receipts=source_receipts,
        **({"native_panel_merge":native[1]} if written else {}),
        parquet_sha256=digest, scope_resource_observation=scope, run_identity_sha256=store.identity_hash))
    seconds = business_clock() - started
    pressure = day in store.identity["priority_dates"]
    return dict(date=day, source="model328", status="accepted", attempt=attempt,
        columns=model_columns, run_identity_sha256=store.identity_hash, stock_keys_sha256=store.identity["stock_keys_sha256"][day],
        source_receipts=source_receipts, business_correctness_passed=True, resource_passed=True,
        business_wall_seconds=seconds, date_class="pressure" if pressure else "ordinary",
        performance_target_kind="best_effort" if pressure else "300_seconds", performance_passed=pressure or seconds <= 300.,
        timing_scope="first date source work through complete 328-column durable artifacts; process benchmark separately binds startup and final exit",
        scope_resource_observation=scope, artifacts=[dict(path=str(store.root / relative), sha256=digest, role="panel"),
            dict(path=str(store.root / audit_relative), sha256=audit_hash, role="audit"),
            dict(path=str(store.root / manifest_relative), sha256=manifest_hash, role="manifest")])



class ModelSources:
    def __init__(self, args, identity, manifest):
        self.args, self.identity, self.manifest = args, identity, manifest
        self.preflight = json.loads(args.input_preflight.read_text(encoding="utf-8"))
        replay = self.preflight.get("replay_parameter_binding", {}).get("replay_options", DEFAULT_REPLAY_OPTIONS.metadata())
        self.replay_options = ReplayOptions(replay["version"], replay["post_event_hold"])
        if self.replay_options.metadata() != replay:
            raise SourceFailure("factor source replay metadata differs from its parameter binding")
        if self.preflight["revision"] != identity["revision"]:
            raise SourceFailure("model328 source preflight belongs to a different revision")
        runtime = self.preflight["python_runtime"]
        if runtime.get('schema_version') == 'factor-production-runtime-v1':
            from .formal_factor_runtime import validate_runtime_acceptance
            validate_runtime_acceptance(runtime, self.preflight['business_runtime_request'])
        if runtime.get("runtime_cache"):
            from .formal_model328_runtime import model_runtime_identity
            if model_runtime_identity(runtime["runtime_cache"]["path"], runtime["lock"]["path"]) != runtime:
                raise SourceFailure("model328 actual dependency cache differs from startup preflight")
        self.resources = identity["resource_configs"]
        self.cfg = load_config(self.preflight["config"]["path"])
        ensure_reuse_paths(lowlat_src=self.cfg.lowlat_src, snapshot_src=self.cfg.snapshot_src)
        self.settings = resource_settings(self.resources)
        if self.resources.get('shared_compute_budget', False):
            shared = getattr(args, 'shared_compute', None)
            if (shared is None or shared.workers != self.resources['cpu_cores']
                    or shared.memory_bytes != self.settings.streaming_memory_budget_bytes):
                raise SourceFailure('unified compute configuration requires the matching SharedCompute ledger', 'global_contract')
        self.pending_cancel = {}
        self.pending_auxiliary = {}
        self.day_clocks = {}
        self.staging_monitor = None
        self._codes_by_day = {}
        self.runtime = Path(self.preflight["fixed_inputs"]["runtime"]["path"])
        self.quote_root = Path(self.preflight["quote_tick_validation_root"])
        if sha256_file(self.runtime) != self.preflight["fixed_inputs"]["runtime"]["file_sha256"]:
            raise SourceFailure("model328 formal parameter file changed after preflight")
        from .formal_production_source_gaps import production_source_registry
        self.source_gap_registry = production_source_registry(json.loads(self.runtime.read_text(encoding="utf-8")))
        if sha256_file(Path(self.preflight["config"]["path"])) != self.preflight["config"]["file_sha256"]:
            raise SourceFailure("model328 source config changed after preflight")
        scope = self.preflight.get('production_scope')
        if scope:
            from .formal_raw_bank_startup import file_identity
            if file_identity(Path(scope['path'])) != scope:
                raise SourceFailure('独立生产范围在预检后发生变化', 'global_contract')

    def codes(self, day):
        cache = getattr(self, '_codes_by_day', None)
        if cache is None:
            self._codes_by_day = cache = {}
        if day in cache:
            return list(cache[day])
        codes = sorted(load_formal_universe(self.cfg, [day]).code.astype(str).tolist())
        if content_hash(codes) != self.identity["stock_keys_sha256"][day]:
            raise SourceFailure("model328 current L1 universe changed after preflight")
        cache[day] = tuple(codes)
        return codes

    def begin(self, day):
        self.day_clocks.setdefault(day, business_clock())
        observe_scope_resources()
        if getattr(self, "args", None) and self.staging_monitor is None:
            self.staging_monitor = getattr(self.args, 'shared_staging_monitor', None)
            if self.staging_monitor is None:
                self.staging_monitor = HotStagingMonitor(self.args.hot_root, self.resources["hot_derived_limit_bytes"]).start()

    def close(self):
        if getattr(getattr(self, 'args', None), 'shared_staging_monitor', None) is not None:
            return self.staging_monitor.snapshot() if self.staging_monitor else None
        return self.staging_monitor.close() if self.staging_monitor else None

    def old(self, day, attempt, store):
        self.begin(day)
        import run_open5m_raw_bank as old_runner
        root = store.root / "old256" / "runs" / day / attempt
        hot = store.hot_root / "old256" / "runs" / day / attempt
        scheduler = self.resources["scheduler"]
        argv = ["--config", self.preflight["config"]["path"], "--feature-manifest", str(self.args.feature_manifest),
                "--runtime-parameters", str(self.runtime), "--quote-tick-validation-root", str(self.quote_root),
                "--output-root", str(root), "--scratch-root", str(self.args.scratch_root / "old256" / day / attempt),
                "--expected-revision", self.identity["revision"], "--date", day,
                "--local-temp-root", str(hot / "temp"), "--local-spool-root", str(hot / "spool"),
                "--local-derived-scratch",
                "--compute-memory-budget-gib", str(scheduler["streaming_memory_budget_bytes"] // 1024**3),
                "--compute-memory-bytes-per-input-row", str(scheduler["streaming_memory_bytes_per_input_row"]),
                "--derived-bucket-count", str(self.resources.get("derived_bucket_count", 64))]
        if self.preflight.get('production_scope'):
            scope = self.preflight['production_scope']
            argv.extend(['--production-scope', scope['path'], '--production-scope-sha256', scope['file_sha256']])
        if self.resources.get("share_depth_replay", False):
            argv.append("--share-depth-replay")
        argv.extend(["--order-audit-storage", self.resources.get("order_audit_storage", "full")])
        argv.extend(["--stock-scoring-mode", self.resources.get("stock_scoring_mode", "reference")])
        if self.resources.get("f40_candidate_spool", True):
            argv.append("--f40-candidate-spool")
        if self.preflight.get("scope_runtime_mode") == "z3_c_old_runtime":
            from .formal_scope_runtime import validate_contrast_dates
            validate_contrast_dates(self.preflight["scope_runtime_mode"], [day])
            if self.identity.get("scope_runtime_mode") != self.preflight["scope_runtime_mode"]:
                raise SourceFailure("scope/runtime contrast differs from its preflight")
            argv.extend(["--scope-runtime-contrast", self.preflight["scope_runtime_mode"]])
        if self.resources.get("streaming_day_bucket_bytes", 0):
            argv.extend(["--streaming-day-bucket-bytes", str(self.resources["streaming_day_bucket_bytes"])])
        argv.extend(["--f40-candidate-memory-mib", str(self.resources.get("f40_candidate_memory_mib", 16))])
        if not self.resources.get("persist_f40_matching_cache", True):
            argv.append("--no-persist-f40-matching-cache")
        argv.extend(["--pair-batch-workers", str(self.resources.get("pair_batch_workers", 1))])
        from .formal_workload_priority import HeavyStockPriority, automatic_stock_priority
        priority_settings = HeavyStockPriority(**self.resources.get('heavy_stock_priority', {}))
        priority_codes = self.resources.get("measured_range_priority_codes_by_date", {}).get(day, ())
        if priority_settings.enabled:
            shared = getattr(self.args, 'shared_compute', None)
            parser_threads = scheduler['parser_threads_per_stream']
            with shared.extraction(parser_threads) if shared is not None else nullcontext():
                import pyarrow as pa
                pa.set_cpu_count(parser_threads)
                priority = automatic_stock_priority(self.cfg, day, self.codes(day), priority_settings)
            store.write_json(Path('production_days')/day/'workload_priority.json', priority)
            priority_codes = priority['priority_codes']
        for code in priority_codes:
            argv.extend(["--range-priority-code", code])
        for argument, key in (("extract-workers", "extract_workers"), ("compute-workers", "compute_workers"),
                              ("compute-queue-depth", "compute_queue_depth"), ("parser-threads", "parser_threads_per_stream"),
                              ("materialized-day-limit", "materialized_day_limit"), ("publication-workers", "derived_publication_workers")):
            argv.extend(["--" + argument, str(scheduler[key])])
        if scheduler.get("streaming_compute_workers_after_extraction"):
            argv.extend(["--compute-workers-after-extraction", str(scheduler["streaming_compute_workers_after_extraction"])])
        if scheduler.get("streaming_next_day_after_extraction", False):
            argv.append("--streaming-next-day-after-extraction")
        for option in ("compress_day_manifests", "release_worker_memory"):
            if self.resources[option]: argv.append("--" + option.replace("_", "-"))
        if self.resources.get("worker_reclaim_threshold_mib", 0):
            argv.extend(["--worker-reclaim-threshold-mib", str(self.resources["worker_reclaim_threshold_mib"])])
        if store.publisher:
            argv.extend(["--object-publication-prefix", store.publisher.prefix, "--object-publication-mount", store.publisher.mount_root])
        dependency = self.preflight["python_runtime"].get("dependency_copy")
        if dependency: argv.extend(["--python-runtime-manifest", dependency["path"]])
        missing_directions = tuple(side for side in ("buy", "sell") if store.load(day, "cancel_" + side) is None)
        missing_depth = store.load(day, "depth") is None
        query = []
        started = perf_counter()
        auxiliary = {}
        def scheduler_factory(settings, *, telemetry_sink):
            from .formal_raw_bank_startup import raw_bank_scheduler_factory
            from .formal_cancel_source import CancellationConsumer
            from .formal_depth_source import DepthConsumer
            from .formal_panel import FORMAL_L2_COLUMNS_BY_TABLE
            from .formal_cancel_source import QUERY_COLUMNS as cancel_columns
            from .formal_depth_source import QUERY_COLUMNS as depth_columns
            for columns in (cancel_columns, depth_columns):
                if any(set(names) - set(FORMAL_L2_COLUMNS_BY_TABLE[table]) for table, names in columns.items()):
                    raise SourceFailure("shared factor stream lacks a required source column")
            def capture(row):
                query.append(asdict(row))
                telemetry_sink(row)
            scheduler = raw_bank_scheduler_factory()(settings, telemetry_sink=capture)
            if self.resources.get('record_worker_cpu', False):
                from .formal_source_cpu import SourceCpuConsumer
                register = scheduler.register
                def register_measured(name, handler, **options):
                    return register(name, SourceCpuConsumer(handler), **options)
                scheduler.register = register_measured
            shared = getattr(self.args, 'shared_compute', None)
            if shared is not None:
                scheduler.compute_executor_factory = shared.borrow
                scheduler.shared_compute = shared
                scheduler.streaming_tail = getattr(self.args, 'streaming_tail', None)
            if missing_directions:
                scheduler.register("cancel_directions", CancellationConsumer(missing_directions,
                    source_gap_registry=getattr(self, "source_gap_registry", None),
                    replay_options=getattr(self, "replay_options", DEFAULT_REPLAY_OPTIONS)))
            if missing_depth:
                depth = DepthConsumer(
                    source_gap_registry=getattr(self, "source_gap_registry", None),
                    replay_options=getattr(self, "replay_options", DEFAULT_REPLAY_OPTIONS))
                if self.resources.get('share_depth_replay', False):
                    from .formal_shared_depth_replay import register_depth_after_main
                    register_depth_after_main(scheduler, depth)
                else:
                    scheduler.register('depth24', depth)
            return scheduler
        def finalize_auxiliary(date_record, day_tasks, settings):
            from snapshot.scheduler import SchedulerRun
            if date_record.date != day:
                raise SourceFailure("shared factor stream date differs")
            if self.resources.get('record_worker_cpu', False):
                from .formal_source_cpu import worker_cpu_summary
                store.write_json(Path('production_days')/day/'worker_cpu.json', worker_cpu_summary(day, day_tasks))
            from .formal_cancel_source import finalize_direction_day
            from .formal_depth_source import finalize_depth_day
            def source_run(name):
                return SchedulerRun(settings, (date_record,), tuple(item for item in day_tasks if item.consumer == name))
            seconds = perf_counter() - started
            if missing_directions:
                panels, audits, accepted, measured = finalize_direction_day(day, self.codes(day),
                    source_run("cancel_directions"), directions=missing_directions, query=query,
                    business_wall_seconds=seconds)
                measured["shared_raw_extraction"] = True
                for side in missing_directions:
                    auxiliary["cancel_" + side] = (panels[side], audits[side], accepted[side], measured)
            if missing_depth:
                panel, audit, accepted, measured = finalize_depth_day(day, self.codes(day), source_run("depth24"),
                    query=query, business_wall_seconds=seconds)
                measured["shared_raw_extraction"] = True
                auxiliary["depth"] = (panel, audit, accepted, measured)
        audits = {}
        def order_audit(manifest):
            from .formal_raw_bank_diagnostics import order_audit_worker_count, verify_published_order_audits
            workers = order_audit_worker_count(manifest,
                workers=self.resources.get('order_audit_workers', min(4, scheduler['compute_workers'])))
            shared = getattr(self.args, 'shared_compute', None)
            with shared.external(workers) if shared is not None else nullcontext():
                return verify_published_order_audits(root, manifest, workers=workers,
                    object_publication=store.publisher,
                    staging_root=hot / 'order-audit-readback' / day if store.publisher else None)
        def start_order_audit(manifest):
            if manifest["date"] != day or day in audits:
                raise SourceFailure("shared order audit day differs or is duplicated")
            audits[day] = audit_pool.submit(order_audit, manifest)
        if not hasattr(self, "order_audit_futures"):
            self.order_audit_futures = {}
        if not hasattr(self, "validated_day_manifests"):
            self.validated_day_manifests = {}
        def validated_manifest(record, manifest):
            if manifest["date"] != day or (day, attempt) in self.validated_day_manifests:
                raise SourceFailure("validated day manifest ownership differs or is duplicated")
            self.validated_day_manifests[(day, attempt)] = (record, manifest)
        try:
            with ThreadPoolExecutor(max_workers=1) as audit_pool:
                try:
                    from .formal_pair_shard_execution import PairShardExecution, pair_shard_execution
                    shared = getattr(self.args, 'shared_compute', None)
                    shards = PairShardExecution(**self.resources.get('production_pair_sharding', {}),
                        ledger=getattr(shared, 'resource_ledger', None))
                    if shards.enabled and shards.ledger is None:
                        raise ValueError('production pair sharding requires the shared day compute ledger')
                    from .formal_factor_native_execution import native_factor_settings
                    from .formal_pair_native import pair_native_execution
                    from .formal_array_native import array_native_execution, array_native_settings
                    native, _ = native_factor_settings(self.resources, ledger=getattr(shared, 'resource_ledger', None))
                    if native.enabled and native.ledger is None:
                        raise ValueError('native factors require the shared day compute ledger')
                    with pair_shard_execution(shards), pair_native_execution(native), array_native_execution(array_native_settings(self.resources)):
                        old_runner.main(argv, scheduler_factory=scheduler_factory, day_finalizer=finalize_auxiliary,
                            day_manifest_ready=start_order_audit, day_manifest_validated=validated_manifest)
                except Exception as runner_error:
                    for future in audits.values():
                        try:
                            _order_audit_result(future)
                        except Exception as audit_error:
                            if (getattr(audit_error, "failure_kind", "global_contract") in FATAL_FAILURES
                                and getattr(runner_error, "failure_kind", "date_local") not in FATAL_FAILURES):
                                raise audit_error from runner_error
                    raise
                self.order_audit_futures[(day, attempt)] = audits
                shared = getattr(self.args, 'shared_compute', None)
                with shared.publication(4) if shared is not None else nullcontext():
                    return self.publish_shared_day(day, attempt, store, auxiliary, root, hot)
        finally:
            self.order_audit_futures.pop((day, attempt), None)
            self.validated_day_manifests.pop((day, attempt), None)

    def publish_shared_day(self, day, attempt, store, auxiliary, root, hot):
        if not hasattr(self, "pending_auxiliary"):
            self.pending_auxiliary = {}
        for source, payload in auxiliary.items():
            self.pending_auxiliary[(day, attempt, source)] = payload
        scheduler = self.resources["scheduler"]
        audit_workers = self.resources.get("order_audit_workers", min(4, scheduler["compute_workers"]))
        available = self.resources["cpu_cores"] - audit_workers - 1
        sources = min(3, scheduler["derived_publication_workers"], available)
        file_workers = max(1, min(4, scheduler["derived_publication_workers"] // sources, available // sources))
        publication_resources = {**self.resources, "scheduler": {**scheduler, "derived_publication_workers": file_workers}}
        try:
            with ThreadPoolExecutor(max_workers=sources) as pool:
                self.submit_shared_sources(pool, day, attempt, store, publication_resources, accept_receipts=True)
                old_receipt = self.publish_accepted_old(day, attempt, store, root, hot)
            for key, future in self.auxiliary_publications.items():
                if key[:2] == (day, attempt):
                    error = future.exception()
                    if error is not None and getattr(error, "failure_kind", "global_contract") in FATAL_FAILURES:
                        raise error
            return old_receipt
        except Exception as old_error:
            publications = getattr(self, "auxiliary_publications", {})
            auxiliary_fatal = None
            for key in tuple(publications):
                if key[:2] != (day, attempt):
                    continue
                future = publications.pop(key)
                try:
                    future.result()
                except Exception as error:
                    if auxiliary_fatal is None and getattr(error, "failure_kind", "global_contract") in FATAL_FAILURES:
                        auxiliary_fatal = error
                    try:
                        store.state(day, key[2], "failed", attempt=attempt,
                            failure_kind=getattr(error, "failure_kind", "global_contract"),
                            error_type=type(error).__name__, error=str(error))
                    except Exception as state_error:
                        old_error.add_note(f"auxiliary source {key[2]} recovery state failed: {type(state_error).__name__}")
            if auxiliary_fatal is not None and getattr(old_error, "failure_kind", "date_local") not in FATAL_FAILURES:
                raise auxiliary_fatal
            raise

    def publish_accepted_old(self, day, attempt, store, root, hot):
        from build_open5m_raw_bank_acceptance import build as accept_old
        scheduler = self.resources["scheduler"]
        audit_futures = getattr(self, "order_audit_futures", {}).get((day, attempt), {})
        completed_audits = lambda date: _order_audit_result(audit_futures[date]) if date in audit_futures else None
        readback = getattr(self, "validated_day_manifests", {}).get((day, attempt))
        acceptance = accept_old(root, active_scope_resources=observe_scope_resources(),
            audit_workers=self.resources.get("order_audit_workers", min(4, scheduler["compute_workers"])),
            object_publication=store.publisher,
            audit_staging_root=hot / "order-audit-readback" if store.publisher else None,
            completed_order_audits=completed_audits,
            completed_day_manifests={day: readback} if readback is not None else None)
        if not acceptance["passed"] or len(acceptance["factor_files"]) != 1:
            raise SourceFailure("old256 source failed complete scientific acceptance")
        columns = list(source_columns(self.manifest, "old"))
        panel = source_panel_frame(store, acceptance["factor_files"][0], columns=["date", "code", *columns]).sort_values("code").reset_index(drop=True)
        validate_source_keys(panel, day, self.codes(day), columns)
        # The complete acceptance binds order audits, state/context projections and all raw-bank manifests.
        acceptance_hash = store.publisher.readback_sha256(root / "FACTOR_BANK_RESULT.json") if store.publisher else sha256_file(root / "FACTOR_BANK_RESULT.json")
        audit = pd.DataFrame([dict(date=day, code=code, acceptance_path=str(root / "FACTOR_BANK_RESULT.json"),
                                  acceptance_sha256=acceptance_hash) for code in panel.code])
        if acceptance.get("registered_source_gaps"):
            gaps = {row["code"] for row in acceptance["registered_source_gaps"]}
            audit["availability_reason"] = ["registered_source_gap" if code in gaps else "available" for code in panel.code]
        return publish_source(store, day, "old", attempt, panel, audit, acceptance,
                              store.publisher.read_json(root / "result.json") if store.publisher else json.loads((root / "result.json").read_text()), self.resources)

    def submit_shared_sources(self, pool, day, attempt, store, resources, *, accept_receipts=False):
        pending = getattr(self, "pending_auxiliary", {})
        if not hasattr(self, "auxiliary_publications"):
            self.auxiliary_publications = {}
        for candidate in tuple(pending):
            if candidate[:2] != (day, attempt):
                continue
            payload = pending.pop(candidate)
            if store.load(day, candidate[2]) is not None:
                continue
            def publish(source=candidate[2], payload=payload):
                receipt = publish_source(store, day, source, attempt, *payload, resources)
                if accept_receipts:
                    try:
                        store.accept(receipt)
                    except Exception as error:
                        raise SourceFailure(f"shared source {source} durable acceptance failed", "global_contract") from error
                return receipt
            self.auxiliary_publications[candidate] = pool.submit(publish)

    def shared_source_receipt(self, day, attempt, source, store):
        key = day, attempt, source
        pending = getattr(self, "pending_auxiliary", {})
        if not hasattr(self, "auxiliary_publications"):
            self.auxiliary_publications = {}
        publications = self.auxiliary_publications
        if key not in publications and key in pending:
            workers = min(3, max(1, self.resources["scheduler"]["derived_publication_workers"] // 4))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                self.submit_shared_sources(pool, day, attempt, store, self.resources)
        future = publications.pop(key, None)
        return future.result() if future is not None else None

    def cancel(self, side, day, attempt, store):
        self.begin(day)
        shared = self.shared_source_receipt(day, attempt, "cancel_" + side, store)
        if shared is not None:
            return shared
        key = day, attempt, side
        if key in self.pending_cancel:
            return self.pending_cancel.pop(key)
        from run_open5m_cancel_phase_directions import compute_factor_only_day
        directions = tuple(name for name in ("buy", "sell") if store.load(day, "cancel_" + name) is None)
        panels, audits, acceptance, measured = compute_factor_only_day(day, self.codes(day), self.settings,
            store.hot_root / "cancel-directions" / day / attempt, directions=directions,
            **({"source_gap_registry": self.source_gap_registry, "replay_options": self.replay_options}
               if getattr(self, "source_gap_registry", None) is not None else {}))
        for direction in directions:
            receipt = publish_source(store, day, "cancel_" + direction, attempt, panels[direction], audits[direction],
                                     acceptance[direction], measured, self.resources)
            self.pending_cancel[(day, attempt, direction)] = receipt
        return self.pending_cancel.pop(key)

    def depth(self, day, attempt, store):
        self.begin(day)
        shared = self.shared_source_receipt(day, attempt, "depth", store)
        if shared is not None:
            return shared
        from run_open5m_depth_match_panel import compute_factor_only_day
        panel, audit, acceptance, measured = compute_factor_only_day(day, self.codes(day), self.settings,
            store.hot_root / "depth24" / "scheduler" / day / attempt,
            **({"source_gap_registry": self.source_gap_registry, "replay_options": self.replay_options}
               if getattr(self, "source_gap_registry", None) is not None else {}))
        return publish_source(store, day, "depth", attempt, panel, audit, acceptance, measured, self.resources)

    def merge(self, day, attempt, store):
        self.begin(day)
        return merge_factor_sources(store, day, attempt, codes=self.codes(day), started=self.day_clocks[day],
            source_gap_registry=getattr(self, 'source_gap_registry', None))


def source_adapters(args, identity, manifest):
    sources = ModelSources(args, identity, manifest)
    args._model_sources = sources
    return dict(old=sources.old, cancel_buy=lambda day, attempt, store: sources.cancel("buy", day, attempt, store),
                cancel_sell=lambda day, attempt, store: sources.cancel("sell", day, attempt, store), depth=sources.depth)


def merge_day(args):
    return args._model_sources.merge
