"""在单股原有父预算内逐个求完整BBO侧，复用规范扫描和原生断点。"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path.cwd() / 'scripts'))
import _bootstrap
import run_sse_public340_factor_production as production
from algobench import formal_parallel_production_pairs as parallel
from algobench.formal_bbo_checkpoint import source_identity
from algobench.formal_bbo_side_execution import run_bbo_side, merge_bbo_sides
from algobench.formal_pair_reducers import PairReducerSink
from algobench.formal_pair_stream import PreparedPairCandidateInputs
from algobench.formal_pairing import _prepare_order_columns, _flatten_cancel_columns, _build_child_event_csr

_ACCEPTED_REFERENCE = production.accepted_stock_reference


def read_reference_json(read, store, relative, *, optional=False):
    relative = Path(relative)
    if relative.parts[0] == 'stock_diagnostics' and relative.suffix == '.json':
        value = read(store, relative, optional=True)
        if value is not None:
            return value
        return read(store, relative.with_suffix('.json.gz'), optional=optional)
    return read(store, relative, optional=optional)


def accepted_stock_reference(*args, **kwargs):
    read = production.ReceiptStore.read_json
    with patch.object(production.ReceiptStore, 'read_json',
            lambda store, relative, **options:read_reference_json(read, store, relative, **options)):
        return _ACCEPTED_REFERENCE(*args, **kwargs)


def complete_side_source(lifecycle, prestate, context, original, settings, kwargs):
    prepared = kwargs.get('prepared_inputs')
    if prepared is None:
        orders = _prepare_order_columns(lifecycle)
        prepared = PreparedPairCandidateInputs(orders, _flatten_cancel_columns(orders), _build_child_event_csr(orders))
    projected = (None if kwargs.get('compute_logical_fingerprint', True)
        or kwargs['execution'].create_parquet_sink else kwargs.get('projected_columns'))
    side_kwargs = dict(kwargs, prepared_inputs=prepared, compute_logical_fingerprint=False,
        collect_replacement_order_ids=False, projected_columns=projected,
        execution=replace(kwargs['execution'], create_parquet_sink=False, persist_full_pairs=False))
    source = dict(lifecycle=lifecycle, prestate=prestate, context=context,
        kwargs=side_kwargs, bbo_specs=original.bbo_specs,
        bbo_native_build_manifest=settings.bbo_native_build_manifest)
    if settings.bbo_checkpoint_root:
        source.update(bbo_checkpoint_root=settings.bbo_checkpoint_root,
            bbo_checkpoint_scratch=settings.bbo_checkpoint_scratch,
            bbo_checkpoint_identity=source_identity(source, settings.bbo_checkpoint_contract))
    source['resource_ledger'] = settings.ledger
    return source, prepared


def produce_complete_sides(*, lifecycle, prestate, context, sink, settings, **kwargs):
    from algobench.formal_engine import _produce_pair_candidate_source
    if (not settings.enabled or not sink.plan.bbo_specs
            or sink.response_execution_mode != 'optimized'
            or kwargs.get('pair_candidate_replay') is not None
            or kwargs.get('candidate_batch_workers', 1) != 1
            or sink.plan.bbo_support_only or sink.plan.bbo_whole_day_actions
            or sink.plan.bbo_record_action_diagnostics):
        raise ValueError('独占BBO恢复要求规范生产扫描及完整规格')
    started = time.perf_counter()
    original = sink.plan
    source, prepared = complete_side_source(lifecycle, prestate, context, original, settings, kwargs)
    # 非BBO赢家、组和burst沿用一次完整规范扫描；不同时保留四个响应图。
    serial = PairReducerSink(replace(original, bbo_specs=()),
        response_execution_mode='optimized', capture_exactness_evidence=sink.capture_exactness_evidence,
        enable_adaptive_response_prelookup=sink.enable_adaptive_response_prelookup)
    serial.bind_context(context)
    value = _produce_pair_candidate_source(lifecycle, prestate,
        pair_candidate_sinks=(serial,), **dict(kwargs, prepared_inputs=prepared))
    serial_seconds = time.perf_counter() - started
    results, records = {}, []
    for specification, spec in enumerate(original.bbo_specs):
        sides = [run_bbo_side(source, (specification, side)) for side in (0, 1)]
        if sum(row['stats'].candidate_row_count for row in sides) != value.stats.candidate_row_count:
            raise ValueError('BBO完整侧恢复改变候选计数')
        results[spec.identity] = merge_bbo_sides(sides)
        records.extend({name:row[name] for name in ('specification', 'side', 'pid',
            'wall_seconds', 'cpu_seconds', 'matching_seconds', 'response_seconds',
            'graph_edges', 'traversal', 'native_graph_identity', 'transferred_graph_edges')}
            | {name:row[name] for name in ('checkpoint_reused', 'checkpoint_key', 'historical_cost') if name in row}
            for row in sides)
        del sides
    result = value._pair_reduction_result
    details = dict(result.telemetry_details, response_plan=dict(original.response_plan.manifest),
        production_pair_admission=dict(status='exclusive_complete_sides', input_rows=settings.input_rows,
            child_processes=0, parent_reservation_unchanged=True),
        production_pair_shards=0, production_pair_serial_seconds=serial_seconds,
        production_pair_wall_seconds=time.perf_counter()-started,
        production_pair_bbo_side_records=records,
        production_pair_bbo_side_cpu_seconds=sum(row['cpu_seconds'] for row in records))
    value._pair_reduction_result = sink.result = replace(result, bbo_results=results,
        telemetry_counts=original.telemetry_counts, telemetry_details=details)
    value._stream_telemetry = dict(value.stream_telemetry,
        production_pair_shards={k:v for k,v in details.items() if k.startswith('production_pair_')})
    return value


def main():
    parser = production.parser(commands=('stock',))
    parser.add_argument('--helper-revision', required=True)
    args = parser.parse_args()
    if len(args.date or []) != 1 or len(args.code or []) != 1 or args.stock_mode != 'candidate':
        parser.error('独占BBO恢复只接受单日单股candidate；正确性由已签收完整日对照验收')
    production.revision(args.expected_revision)
    raw = subprocess.check_output(['git', 'show', args.helper_revision + ':scripts/recover_sse_bbo_exclusive.py'],
        cwd=production.ROOT)
    if hashlib.sha256(raw).digest() != hashlib.sha256(Path(__file__).read_bytes()).digest():
        raise ValueError('独占BBO入口与已发布Git对象不一致')
    resources = production.observe_scope_resources()
    if resources['cpu_cores'] != 16 or resources['memory_max_bytes'] != 100*1024**3:
        raise ValueError('独占BBO恢复要求16核100GiB guard')
    preflight = production.load_preflight(args)
    before = production.counter()
    with patch.object(parallel, 'produce_parallel_production_pairs', produce_complete_sides), \
            patch.object(production, 'accepted_stock_reference', accepted_stock_reference), \
            production.require_bbo_reuse(args.require_bbo_reuse):
        probe = production.stock_probe(args, preflight)
    result = json.loads((args.control/'probes'/(args.attempt+'.json')).read_bytes())
    production.save(args, Path('exclusive-bbo-operation.json'), dict(
        schema_version='sse-exclusive-bbo-operation-v1', passed=True,
        revision=args.expected_revision, operation_revision=args.helper_revision,
        preflight_sha256=preflight['content_sha256'], measurement=production.delta(before),
        probe=probe, records=result['records'], factor_production_accepted=bool(args.save_stock_result)))
    print(json.dumps(dict(event='sse_exclusive_bbo_complete', date=args.date, code=args.code)), flush=True)


if __name__ == '__main__':
    main()
