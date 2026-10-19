"""生产回放性能门、全股票审计一致性及授权三日复核。"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import nullcontext
from dataclasses import asdict, replace
import hashlib
import io
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import time
import traceback

import numpy as np
import pandas as pd

import szse_production_common as C
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import ROOT, cfg, write
from algobench.config import BenchConfig
from algobench.data import events_from_tables
from algobench.event_prestate import build_event_prestate
from algobench.event_prestate_accel import prepare_event_prestate_kernel
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_f40_execution import f40_execution
from algobench.formal_pair_batch_execution import PairBatchExecution, pair_batch_execution
from algobench.historical_baselines import load_hist_baseline_bundle
from algobench.cancel_phase_panel import compute_cancel_phase_directions_stock_day
from algobench.depth_match_panel import project_depth_match_events, prepare_depth_match_kernels
from algobench.depth_match_factors import aggregate_depth_match
from algobench.szse_replay import ReplayPlan, ChannelClosureEvidence, SZSEReplayBook, replay_context

RAW, ENGINES, AUDITED = {}, {}, {}
CLOSURES = None
DAY, STAGE = '', ''
COLUMNS, FROZEN = (), ()
CONFIG, REFERENCE = None, None
SNAPSHOTS = {}
REMAINING = None


def raw_events(code):
    return events_from_tables(*RAW[code], CONFIG, continuous_only=False, passthrough_vendor_side=True)


def stock_plan(code):
    return ReplayPlan.from_tables(*RAW[code], day=DAY).with_channel_closures(CLOSURES)


def compute_values(engine, events, code, baselines, options, plan, *, observer=None, audit=False):
    started, cpu = time.perf_counter(), time.process_time()
    pair_workers = 3 if REMAINING is not None and REMAINING.value == 1 else 1
    pair_settings = PairBatchExecution(pair_workers, str(C.HOT/'pair-cpu.lock') if pair_workers > 1 else None)
    with pair_batch_execution(pair_settings), (replay_context(plan, fix_a=options.fix_a, fix_c=options.fix_c,
                        post_state=options.post_event_hold) if audit else nullcontext()):
        kwargs = {} if audit else dict(replay_plan=plan, event_prestate_observer=observer)
        result = engine.run_stock_day(events, date=DAY, code=code, historical_baselines=baselines, **kwargs)
        values = result.row.iloc[0].to_dict()
        if result.pair_candidates is not None:
            result.pair_candidates.close()
        depth = aggregate_depth_match(project_depth_match_events(events,
            **(dict(compact=False) if audit else dict(replay_options=options, replay_plan=plan))))
        values.update(depth[0] if isinstance(depth, tuple) else depth)
    return values, dict(wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu,
        engine_phases=dict(result.phase_seconds), replay_metadata=dict(result.replay_metadata),
        pair_batch_workers=pair_workers)


def factor_worker(code):
    started, cpu = time.perf_counter(), time.process_time()
    events = raw_events(code)
    empty = events.empty
    plan = None if empty else stock_plan(code)
    phases, values, parity, factor_parity = {}, {}, {}, {}
    if empty:
        result = ENGINES['original'].empty_stock_day_result(code=code, date=DAY)
        scalar = result.row.iloc[0].to_dict()
        if result.pair_candidates is not None:
            result.pair_candidates.close()
        depth = aggregate_depth_match(project_depth_match_events(events))
        scalar.update(depth[0] if isinstance(depth, tuple) else depth)
    else:
        scalar = {}
    phase = compute_cancel_phase_directions_stock_day(events, day=DAY, code=code)
    cancellation = {name+f'__side_{side}': value for side in ('buy', 'sell')
        for name, value in phase[side][0].items() if name.startswith('cph')}
    original = ENGINES['original']
    baselines = {} if empty else load_hist_baseline_bundle(original.config.output_root, date=DAY, code=code,
        window_spec=original.config.window_spec, required_kinds=original.historical_baseline_kinds)
    audit_state_seconds = audit_state_cpu = audit_factor_seconds = audit_factor_cpu = 0.
    resources = C.f40_resources(DAY, code)
    with f40_execution(resources):
        for name, options in C.VARIANTS.items():
            def observe(windows, frame):
                nonlocal audit_state_seconds, audit_state_cpu
                begin, used = time.perf_counter(), time.process_time()
                if not frame.attrs.get('szse_replay_accelerated'):
                    raise ValueError(f'{code}/{name}: numeric replay fell back to Python')
                reference = build_event_prestate(windows, top_n=original.config.prestate_top_n,
                    accelerated=False, _capture_post=True,
                    _replay_book=SZSEReplayBook(plan, fix_a=options.fix_a, fix_c=options.fix_c, validate=False))
                C.assert_state_values(frame, reference, label=f'{code}/{name}/pre')
                C.assert_state_values(frame.attrs['szse_post_state_frame'].frame,
                    reference.attrs['szse_post_state_frame'].frame, label=f'{code}/{name}/post')
                parity[name] = dict(passed=True, pre_rows=len(frame), post_rows=len(reference), columns=len(frame.columns))
                audit_state_seconds += time.perf_counter()-begin
                audit_state_cpu += time.process_time()-used
            if empty:
                row = dict(scalar)
                measured = dict(wall_seconds=0., cpu_seconds=0., engine_phases={})
            else:
                observer_wall_before, observer_cpu_before = audit_state_seconds, audit_state_cpu
                row, measured = compute_values(ENGINES[name], events, code, baselines, options, plan,
                    observer=observe if STAGE in ('pilot', 'certify') and name in ('original', 'A', 'AC') else None)
                measured['audit_state_wall_seconds'] = audit_state_seconds-observer_wall_before
                measured['audit_state_cpu_seconds'] = audit_state_cpu-observer_cpu_before
                measured['wall_seconds'] -= measured['audit_state_wall_seconds']
                measured['cpu_seconds'] -= measured['audit_state_cpu_seconds']
            row.update(cancellation)
            missing = set(COLUMNS)-set(row)
            if missing:
                raise ValueError(f'{code}/{name}: absent factor columns: {sorted(missing)}')
            values[name] = [float(row[column]) for column in COLUMNS]
            phases[name] = measured
            if STAGE in ('pilot', 'certify'):
                if empty or not plan.closure_proofs or name in ('original', 'B'):
                    expected = AUDITED[code][name]
                    source = 'accepted_audit_matrix'
                else:
                    begin, used = time.perf_counter(), time.process_time()
                    audit_row, _ = compute_values(original, events, code, baselines, options, plan, audit=True)
                    audit_row.update(cancellation)
                    expected = [float(audit_row[column]) for column in COLUMNS]
                    audit_factor_seconds += time.perf_counter()-begin
                    audit_factor_cpu += time.process_time()-used
                    source = 'audit_book_with_native_channel_closure'
                comparison = C.numeric_comparison(values[name], expected, COLUMNS)
                factor_parity[name] = dict(comparison, source=source)
                if not comparison['passed']:
                    raise ValueError(f'{code}/{name}: 348 audit factor parity differs: {comparison}')
    baseline = None
    if REFERENCE is not None and code in REFERENCE.index:
        indices = [COLUMNS.index(column) for column in FROZEN]
        baseline = C.numeric_comparison(np.asarray(values['original'])[indices],
            REFERENCE.loc[code, list(FROZEN)].to_numpy(float), FROZEN)
    record = dict(code=code, date=DAY, empty_input=empty, source_events=len(events), values=values,
        phases=phases, state_parity=parity, factor_parity=factor_parity, frozen_baseline=baseline,
        f40_memory_reuse=resources.matching_memo.telemetry(),
        closure=plan.closure_diagnostics if plan is not None else {},
        unknown_trade_references=plan.diagnostics.get('unknown_trade_references', 0) if plan is not None else 0,
        audit_state_wall_seconds=audit_state_seconds, audit_state_cpu_seconds=audit_state_cpu,
        audit_factor_wall_seconds=audit_factor_seconds, audit_factor_cpu_seconds=audit_factor_cpu,
        wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)
    record['production_cpu_seconds'] = record['cpu_seconds']-audit_state_cpu-audit_factor_cpu
    record['production_wall_seconds'] = record['wall_seconds']-audit_state_seconds-audit_factor_seconds
    print(json.dumps(dict(code=code, stage=STAGE, seconds=record['wall_seconds'],
        audit_passed=all(r['passed'] for r in factor_parity.values()) if factor_parity else None)), flush=True)
    return record


def state_worker(code):
    started, cpu = time.perf_counter(), time.process_time()
    events = raw_events(code)
    plan = stock_plan(code)
    windows = split_event_windows(canonicalize_event_block(events, window_spec=ENGINES['AC'].config.window_spec))
    frame = build_event_prestate(windows, replay_options=C.VARIANTS['AC'], replay_plan=plan, capture_post=True)
    if not frame.attrs.get('szse_replay_accelerated'):
        raise ValueError('state performance sample requires the numeric kernel')
    identity = dict(pre=frame_exactness_identity(frame),
        post=frame_exactness_identity(frame.attrs['szse_post_state_frame'].frame))
    return dict(code=code, source_events=len(events), rows=len(frame), identity=identity,
        wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)


def diagnostic_worker(code):
    import diagnose_szse_snapshots as diagnosis
    from audit_szse_replay_rules import initial_block_audit
    started, cpu = time.perf_counter(), time.process_time()
    if not any(len(frame) for frame in RAW[code]):
        return dict(code=code, empty_input=True, snapshot=None, continuity=None,
            wall_seconds=0., cpu_seconds=0.)
    plan = stock_plan(code)
    continuity = initial_block_audit(*RAW[code], day=DAY)
    snapshots = SNAPSHOTS.get(code, pd.DataFrame())
    snapshot = diagnosis.audit_stock(RAW[code], snapshots, code, day=DAY, replay_plan=plan,
        validate=True, probe_intervals=True, fit_offset=True)
    return dict(code=code, continuity=continuity, snapshot=snapshot,
        source_events=snapshot['source_events'],
        closure=plan.closure_diagnostics, unknown_trade_references=plan.diagnostics.get('unknown_trade_references', 0),
        wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)


def execute(codes, worker, workers, *, on_result=None):
    global REMAINING
    started = time.perf_counter()
    REMAINING = multiprocessing.get_context('fork').Value('i', len(codes))
    ordered = sorted(codes, key=lambda code: (-sum(len(frame) for frame in RAW[code]), code))
    records, errors = [], []
    with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('fork')) as pool:
        futures = {pool.submit(worker, code): code for code in ordered}
        for future in as_completed(futures):
            code = futures[future]
            with REMAINING.get_lock():
                REMAINING.value -= 1
            try:
                record = future.result()
            except Exception as error:
                errors.append(dict(code=code, type=type(error).__name__, error=str(error), traceback=traceback.format_exc()[-6000:]))
                print(traceback.format_exc(), flush=True)
                continue
            records.append(record)
            if on_result is not None:
                on_result(record)
    seconds = time.perf_counter()-started
    cpu = sum(row['cpu_seconds'] for row in records)
    return records, dict(workers=workers, stocks=len(records), errors=errors,
        wall_seconds=seconds, worker_cpu_seconds=cpu, average_worker_cores=cpu/seconds,
        events=sum(row.get('source_events', 0) for row in records),
        stock_throughput=len(records)/seconds)


def load_inputs(day):
    from algobench.formal_reference import load_formal_universe
    effective = json.loads((C.LEGACY/'orig-2026-06-30/effective_config.json').read_text())
    base = effective['base_config']
    cache_root = Path(base['l1_cache_root'])
    reference_root = Path(effective['l1_reference_root'])
    config = BenchConfig(raw={'runtime': {'price_scale': float(base['price_scale'])}},
        path=ROOT/'因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml', output_root=cache_root,
        lowlat_src=ROOT/'因子/lowlat/src', snapshot_src=ROOT/'lv2_snapshot_workspace/src',
        config_hash='szse-production-explicit-reference-v1')
    universe = load_formal_universe(config, [day], exchanges=('XSHE',))
    codes = sorted(set(universe.code.astype(str).str.zfill(6)))
    started = time.perf_counter()
    if day == '2026-06-30':
        tables = {}
        sources = {}
        excluded = {}
        certified = C.read_receipt(C.AUDIT/'continuity-full.json.gz')
        for table in ('order', 'trade', 'cancel'):
            path = C.OLD/'szse-input'/f'{table}-complete.json'
            digest = C.sha(path)
            if digest != certified['sources'][table]['sha256']:
                raise ValueError('certified source manifest differs')
            sources[table] = dict(path=str(path), sha256=digest)
            frame = C.load_raw(path.parent, table)
            selected = frame.code.astype(str).str.startswith(('00', '30'))
            excluded[table] = int((~selected).sum())
            tables[table] = frame.loc[selected].reset_index(drop=True)
        indices = {table: frame.groupby('code', sort=False).indices for table, frame in tables.items()}
        codes = sorted(set(codes).union(*(set(frame.code.astype(str)) for frame in tables.values())))
        raw = {code: tuple(tables[table].iloc[indices[table].get(code, [])]
            for table in ('order', 'trade', 'cancel')) for code in codes}
        telemetry = []
    else:
        excluded = {}
        from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
        plan = QueryPlan.for_research(day, codes, tables=('order', 'trade', 'cancel'),
            data_time_upper_bound=day+' 09:35:00')
        marker = C.RUN/f'{day}-query-started.json'
        if marker.exists():
            raise ValueError('day input query already started; inspect its receipt before another authorized attempt')
        write(marker, dict(date=day, code_revision=revision(), tables=list(plan.tables), codes=len(codes)))
        raw, telemetry = {}, []
        for stock in iter_raw_day_by_code(plan, arrow_threads=4,
                telemetry_sink=lambda row: telemetry.append(asdict(row))):
            raw[stock.code] = (stock.order, stock.trade, stock.cancel)
        tables = {table: pd.concat([row[i] for row in raw.values()], ignore_index=True)
            for i, table in enumerate(('order', 'trade', 'cancel'))}
        sources = dict(query_plan=dict(date=day, codes=len(codes), tables=list(plan.tables),
            upper_exclusive=day+' 09:35:00'), telemetry=telemetry,
            content_identity={table: frame_exactness_identity(frame) for table, frame in tables.items()})
    closures = ChannelClosureEvidence.from_tables(*(tables[table] for table in ('order', 'trade', 'cancel')))
    input_rows = {table: len(frame) for table, frame in tables.items()}
    input_bytes = sum(int(frame.memory_usage(deep=True).sum()) for frame in tables.values())
    return raw, closures, dict(date=day, sources=sources, input_rows=input_rows,
        input_retained_bytes=input_bytes, read_seconds=time.perf_counter()-started,
        l1_reference_root=str(reference_root), universe_stocks=len(codes),
        native_channel_source=closures.source_diagnostics, excluded_non_stock_rows=excluded), config


def revision():
    return subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()


def checkpoint_writer(directory, identity):
    parts, pending = [], []
    def flush():
        if not pending:
            return
        path = directory/f'part-{len(parts):04d}.json.gz'
        C.save_receipt(path, dict(identity=identity, records=sorted(pending, key=lambda row: row['code'])))
        parts.append(dict(path=str(path), sha256=C.sha(path), stocks=len(pending), bytes=path.stat().st_size))
        pending.clear()
        C.save_receipt(directory/'progress.json.gz', dict(identity=identity, parts=parts))
    def accept(row):
        pending.append(row)
        if len(pending) >= 64:
            flush()
    return parts, accept, flush


def cost_estimate(records, raw):
    sample_events = sum(row['source_events'] for row in records)
    if not sample_events:
        return dict(kind='not_estimable', reason='no accepted nonempty performance sample')
    total_events = sum(sum(len(frame) for frame in parts) for parts in raw.values())
    ratio = total_events/sample_events
    variants = {}
    storage = {}
    for name in C.VARIANTS:
        cpu = sum(row['phases'][name]['cpu_seconds'] for row in records)
        variants[name] = dict(sample_cpu_seconds=cpu, includes_state_reference=False,
            estimated_daily_cpu_seconds=cpu*ratio, ideal_16_core_daily_seconds=cpu*ratio/16,
            estimated_601_day_cpu_seconds=cpu*ratio*601,
            ideal_16_core_601_day_seconds=cpu*ratio*601/16)
        variants[name]['daily_wall_seconds_by_effective_cores'] = {
            str(cores): max(cpu*ratio/cores, max(row['phases'][name]['wall_seconds'] for row in records))
            for cores in (8, 12, 16)}
        if records and 'values' in records[0]:
            import pyarrow.parquet as pq
            matrix = pd.DataFrame([row['values'][name] for row in records], columns=COLUMNS, dtype=np.float64)
            buffer = io.BytesIO()
            matrix.to_parquet(buffer, compression='zstd', index=False)
            payload = buffer.getvalue()
            footer = pq.ParquetFile(io.BytesIO(payload)).metadata.serialized_size+12
            daily = int((len(payload)-footer)*len(raw)/len(records)+footer)
            storage[name] = dict(sample_parquet_bytes=len(payload), footer_bytes=footer,
                estimated_daily_parquet_bytes=daily, estimated_601_day_parquet_bytes=daily*601,
                estimated_five_day_publish_peak_bytes=daily*5*2)
    return dict(kind='mechanical_extrapolation', dates=601, period=['2024-01-01', '2026-06-30'],
        sample_stocks=len(records), sample_events=sample_events, total_events=total_events, event_ratio=ratio,
        production_cpu_seconds=sum(row['production_cpu_seconds'] for row in records), variants=variants,
        storage=storage, batch_plan=dict(date_slots=1, cpu_cores=16, memory_gib=100,
            suggested_days_per_batch=5, retain_variants=['AC', 'ACB'],
            acceptance='逐日签收后释放输入和加工缓存；每五日检查实际成本及存储预算'),
        caveat='按事件量外推；含最重股票的分层样本和单股尾部使墙钟不随股票数线性变化。仅估计，不运行全历史。')


def main():
    global RAW, CLOSURES, ENGINES, AUDITED, DAY, STAGE, COLUMNS, FROZEN, CONFIG, REFERENCE, SNAPSHOTS
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--stage', choices=('pilot', 'certify', 'day'), required=True)
    p.add_argument('--day', choices=C.DATES, default='2026-06-30')
    p.add_argument('--workers', type=int, choices=(4, 8, 16), default=16)
    args = p.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        p.error('only wenjie may run the authorized three-date task')
    DAY, STAGE = args.day, args.stage
    if STAGE in ('pilot', 'certify') and DAY != '2026-06-30':
        p.error('accelerator certification uses only the existing 2026-06-30 input')
    C.RUN.mkdir(parents=True, exist_ok=True)
    if STAGE == 'day':
        gate = C.read_receipt(C.RUN/'certification.json.gz')
        if gate.get('status') != 'passed':
            raise ValueError('full-stock accelerated/audit certification must pass before multi-day review')
    started = time.perf_counter()
    COLUMNS, FROZEN, inventory = C.column_inventory()
    contract = C.execution_contract(inventory)
    if STAGE == 'day' and any(gate['identity'].get(key) != value for key, value in contract.items()):
        raise ValueError('full-stock certification scientific contract differs')
    if STAGE != 'pilot':
        accepted_review = C.accepted_review(DAY, contract, COLUMNS, FROZEN)
        if accepted_review is not None:
            print(json.dumps(accepted_review), flush=True)
            return 0
    import pyarrow as pa
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    RAW, CLOSURES, inputs, CONFIG = load_inputs(DAY)
    ENGINES = {name: C.build_engine(DAY, options) for name, options in C.VARIANTS.items()}
    REFERENCE, reference_identity = C.frozen_reference(DAY, COLUMNS, FROZEN)
    if REFERENCE is not None:
        for code in REFERENCE.index:
            if code not in RAW:
                RAW[code] = tuple(next(iter(RAW.values()))[i].iloc[:0] for i in range(3))
    audit_sources = []
    if STAGE in ('pilot', 'certify'):
        AUDITED, audit_sources = C.read_audit_values()
    prepare_event_prestate_kernel()
    prepare_depth_match_kernels()
    identity = dict(date=DAY, sources=inputs['sources'], **contract)
    state_performance = []
    prior = []
    if STAGE == 'pilot':
        codes = C.stratified_sample(RAW)
        previous = None
        for workers in (4, 8, 16):
            sample, measured = execute(codes, state_worker, workers)
            if measured['errors']:
                raise ValueError('numeric performance sample failed: '+str(measured['errors']))
            identities = {row['code']: row['identity'] for row in sample}
            if previous is not None and identities != previous:
                raise ValueError('worker-count scientific state identity differs')
            previous = identities
            measured['scientific_sha256'] = hashlib.sha256(json.dumps(identities, sort_keys=True).encode()).hexdigest()
            state_performance.append(measured)
    else:
        codes = sorted(RAW)
        if DAY == '2026-06-30':
            accepted = C.read_receipt(C.RUN/'pilot.json.gz')
            C.verify_prior_identity(accepted['identity'], identity,
                producer_code_identity=C.scientific_code_identity(accepted['code_revision']))
            if accepted['status'] != 'passed':
                raise ValueError('accepted 30-stock production performance identity differs')
            prior = C.load_records(accepted).values()
            existing = {row['code'] for row in prior}
            codes = [code for code in codes if code not in existing]
    directory = C.RUN/f'{STAGE}-{DAY}-{revision()[:8]}'
    parts, accept, flush = checkpoint_writer(directory, identity)
    records, measured = execute(codes, factor_worker, args.workers, on_result=accept)
    flush()
    records = [*prior, *records]
    failure = measured['errors'] or []
    result = dict(schema='szse-replay-production-v1', status='failed' if failure else 'passed',
        stage=STAGE, date=DAY, code_revision=revision(), identity=identity, inputs=inputs,
        columns=COLUMNS, frozen_columns=FROZEN, parts=parts, source_stocks=len(RAW),
        stocks=len(records), measurements=measured, state_performance=state_performance,
        frozen_reference=reference_identity, audit_reference_sources=audit_sources,
        frozen_mismatch_stocks=[row['code'] for row in records if row['frozen_baseline'] is not None
            and not row['frozen_baseline']['passed']],
        cost_estimate=cost_estimate(records, RAW), wall_seconds=time.perf_counter()-started)
    if prior:
        result['parts'] = [*accepted['parts'], *parts]
    target = C.RUN/('pilot.json.gz' if STAGE == 'pilot' else 'certification.json.gz'
        if STAGE == 'certify' else f'{DAY}-factors.json.gz')
    C.save_receipt(target, result)
    print(json.dumps(dict(result=str(target), status=result['status'], stocks=len(records),
        measurements=measured, cost_estimate=result['cost_estimate'])), flush=True)
    if failure or STAGE == 'pilot':
        return 1 if failure else 0
    from szse_quiet_snapshots import COLUMNS as SNAPSHOT_COLUMNS, read_snapshots
    snapshot_marker = C.RUN/f'{DAY}-snapshot-query-started.json'
    if snapshot_marker.exists():
        raise ValueError('snapshot acquisition already started; inspect accepted material before querying again')
    write(snapshot_marker, dict(date=DAY, code_revision=revision()))
    SNAPSHOTS, snapshot_telemetry = read_snapshots(sorted(RAW), day=DAY,
        columns=(*SNAPSHOT_COLUMNS, 'total_volume', 'num_trades', 'last_price'))
    snapshot_digest = hashlib.sha256()
    for code in sorted(SNAPSHOTS):
        snapshot_digest.update(code.encode())
        snapshot_digest.update(json.dumps(frame_exactness_identity(SNAPSHOTS[code]), sort_keys=True).encode())
    snapshot_source = dict(date=DAY, stocks=len(SNAPSHOTS), rows=sum(map(len, SNAPSHOTS.values())),
        content_identity_sha256=snapshot_digest.hexdigest(),
        columns=[*SNAPSHOT_COLUMNS, 'total_volume', 'num_trades', 'last_price'])
    diagnostics, diagnostic_measured = execute(sorted(RAW), diagnostic_worker, args.workers)
    if diagnostic_measured['errors']:
        raise ValueError('diagnostic worker failed: '+str(diagnostic_measured['errors']))
    diag_parts, diag_accept, diag_flush = checkpoint_writer(C.RUN/f'diagnostics-{DAY}', identity)
    for row in diagnostics:
        diag_accept(row)
    diag_flush()
    snapshot_rows = [row['snapshot'] for row in diagnostics if row.get('snapshot') is not None]
    import diagnose_szse_snapshots as diagnosis
    comparisons = C.factor_comparisons(records, COLUMNS, FROZEN)
    comparison_path = C.RUN/f'{DAY}-comparisons.json.gz'
    C.save_receipt(comparison_path, dict(date=DAY, records=comparisons,
        valid=not result['frozen_mismatch_stocks']))
    C.save_receipt(C.RUN/f'{DAY}-review.json.gz', dict(date=DAY, code_revision=revision(),
        factor_receipt=dict(path=str(target), sha256=C.sha(target)), diagnostics_parts=diag_parts,
        diagnostics_measurements=diagnostic_measured, rules=C.aggregate_rules(diagnostics),
        snapshot_boards=diagnosis.summarize(snapshot_rows), snapshot_telemetry=snapshot_telemetry,
        snapshot_source=snapshot_source,
        comparison_receipt=dict(path=str(comparison_path), sha256=C.sha(comparison_path)),
        factor_comparison_valid=not result['frozen_mismatch_stocks'],
        frozen_mismatch_stocks=result['frozen_mismatch_stocks'], status='complete'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
