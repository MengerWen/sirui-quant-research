"""Collect independent factor days through one bounded worker and hot-storage lifetime."""
from __future__ import annotations

from copy import copy
from dataclasses import dataclass
from pathlib import Path
import uuid

from snapshot.day_pipeline import SharedCompute
from .formal_factor_day_overlap import CanonicalFactorPipeline

from .formal_factor_resources import HotStagingMonitor
from .formal_factor_run_schedule import SOURCES, business_clock
from .formal_model328_sources import resource_settings, source_adapters
from .formal_raw_bank_startup import raw_bank_scheduler_factory, close_idle_raw_bank_workers


@dataclass
class CollectedFactorDay:
    day: str
    args: object
    started: float
    before: dict
    existing: object
    fresh_sources: bool
    source_seconds: float
    shared_compute: SharedCompute


def collect_factor_days(args, identity, manifest, store, dates, *, admit, counters, complete_source,
                        overlap_days=2):
    """Yield canonical source sets; the caller owns each day's final signing and audit."""
    settings = resource_settings(identity['resource_configs'])
    import pyarrow as pa
    pa.set_cpu_count(settings.parser_threads_per_stream)
    import json
    from .formal_raw_bank_startup import prepare_worker_parameter_preload
    preflight = json.loads(args.input_preflight.read_text(encoding='utf-8'))
    prepare_worker_parameter_preload(preflight['fixed_inputs']['runtime']['path'])
    factory = raw_bank_scheduler_factory()(settings).compute_executor_factory
    monitor = HotStagingMonitor(args.hot_root, identity['resource_configs']['hot_derived_limit_bytes']).start()
    pipeline = shared = None
    try:
        with factory(max_workers=settings.streaming_compute_workers_after_extraction) as executor:
            from snapshot.resource_ledger import ResourceLedger
            shard_config = identity['resource_configs'].get('production_pair_sharding', {})
            from .formal_factor_native_execution import native_factor_settings, NativeFactorCompute
            native, parent_bytes = native_factor_settings(identity['resource_configs'])
            ledger = (ResourceLedger(str(args.hot_root/'pair-resource-ledger'/uuid.uuid4().hex),
                settings.streaming_compute_workers_after_extraction, settings.streaming_memory_budget_bytes)
                if shard_config.get('enabled', False) or native.enabled else None)
            fused_native = native.enabled and native.fused_stock
            compute_type = NativeFactorCompute if fused_native else SharedCompute
            shared = compute_type(executor, workers=settings.streaming_compute_workers_after_extraction,
                memory_bytes=settings.streaming_memory_budget_bytes, resource_ledger=ledger,
                **(dict(native_parent_bytes=parent_bytes) if fused_native else {}))
            pipeline = CanonicalFactorPipeline(max_days=overlap_days, admission=shared,
                unsigned_backlog=identity['resource_configs'].get('source_unsigned_backlog_days', 2))
            def collect(day, tail):
                admit(day)
                day_args = copy(args)
                day_args.shared_compute = shared
                day_args.shared_staging_monitor = monitor
                day_args.streaming_tail = lambda actual:tail() if actual == day else _wrong_date()
                before, started = counters(), business_clock()
                existing = store.load(day, 'model328')
                fresh = existing is None and all(store.load(day, source) is None for source in SOURCES)
                if existing is None:
                    adapters = source_adapters(day_args, identity, manifest)
                    try:
                        for source in SOURCES:
                            if store.load(day, source) is None:
                                complete_source(store, adapters, day, source, day_args.attempt)
                    finally:
                        history = day_args._model_sources.close()
                        store.write_json(Path('production_days')/day/'resource_history.json', history)
                return CollectedFactorDay(day, day_args, started, before, existing, fresh,
                    business_clock()-started, shared)
            iterator = pipeline.map(dates, collect)
            try:
                for result in iterator:
                    if result.error is not None:
                        raise result.error
                    yield result.value
            finally:
                iterator.close()
    finally:
        import sys
        active_error = sys.exc_info()[1]
        cleanup_errors = []
        history = None
        for operation in (monitor.close, close_idle_raw_bank_workers):
            try:
                value = operation()
                if operation == monitor.close:
                    history = value
            except Exception as error:
                cleanup_errors.append(dict(type=type(error).__name__, message=str(error)))
        if pipeline is not None:
            unsigned = []
            for row in pipeline.unaccepted:
                day = row['item']
                unsigned.append({**row, 'receipt_prefix':str(store.root/'day_receipts'/day),
                    'attempt_state_prefix':str(store.root/'attempts'/args.attempt/'source_states'/day),
                    'raw_bank_prefix':str(store.root/'old256'/'runs'/day/args.attempt),
                    'requires_signed_inventory':True})
            store.write_json('production_pipeline.json', dict(schema_version='factor-day-pipeline-v1',
                overlap_days=overlap_days, peak_days=pipeline.peak_days, dispatched_dates=pipeline.dispatched,
                unsigned_backlog=pipeline.unsigned_backlog, peak_unsigned_days=pipeline.peak_unsigned_days,
                delivered_dates=pipeline.delivered, unsigned_dates=unsigned,
                compute=shared.snapshot(), hot_staging=history, cleanup_errors=cleanup_errors))
        if cleanup_errors and active_error is None:
            raise RuntimeError('factor pipeline cleanup failed: ' + repr(cleanup_errors))


def _wrong_date():
    raise ValueError('factor tail signal belongs to a different date')
