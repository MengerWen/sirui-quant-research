#!/usr/bin/env python3
"""Fresh-process C3.3 business timing and complete daily artifact production."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from queue import Queue, Full
from threading import Event
from pathlib import Path
import subprocess
import sys
import time

MODULE_ENTRY = time.monotonic()

REPO = Path(__file__).resolve().parents[1]
for source in ('scripts', '因子/algobench/src', '因子/lowlat/src', 'lv2_snapshot_workspace/src'):
    sys.path.insert(0, str(REPO / source))


from functools import partial
from prescreen_runtime import sha256, write_json as _write_json, git_revision
from c33_run_storage import validate_hot_root, publish_work_files

write_json = partial(_write_json, allow_nan=False)
revision = partial(git_revision, REPO)


def prescreen_worker_ready():
    from algobench.event_prestate_accel import _compiled_replay
    return len(_compiled_replay.signatures)


def build_stock(raw_frames, day, window_spec, verify_reference=False, config=None):
    import numpy as np
    import pandas as pd
    from algobench.c33_contract import validate_orders
    from algobench.c33_state import attach_c33_state
    from algobench.event_prestate_accel import build_event_prestate_with_depth_accelerated, CompactDepthCheckpoints
    from algobench.event_windows import split_event_windows
    from algobench.prescreen_inputs import _canonical_prescreen_channel_block
    from snapshot.events import build_event_stream
    started, cpu = time.monotonic(), time.thread_time()
    summary = config is not None and config.schema_version == 'c33-full-market-summary-v2'
    checkpoint_width = 10 if summary else 8
    normalized_inputs = []
    invalid_events, first_invalid, first_invalid_time = 0, {}, {}
    for raw in raw_frames:
        data = raw
        quantities = pd.to_numeric(data.qty, errors='coerce')
        valid = quantities.notna() & np.isfinite(quantities) & quantities.gt(0) & quantities.lt(2**63) & quantities.eq(np.floor(quantities))
        invalid_events += int((~valid).sum())
        for row in data.loc[~valid, ['channel_no', 'seq', 'data_time']].itertuples(index=False):
            key = int(row.channel_no)
            if key not in first_invalid or int(row.seq) < first_invalid[key]:
                first_invalid[key] = int(row.seq)
                first_invalid_time[key] = pd.Timestamp(row.data_time).value
        if not valid.all():
            data = data.loc[valid].copy()
        if 'price' in data and (not pd.api.types.is_numeric_dtype(data.price) or data.price.isna().any()):
            data = data.assign(price=pd.to_numeric(data.price, errors='coerce').fillna(0))
        normalized_inputs.append(data)
    events = build_event_stream(*normalized_inputs)
    if events.empty:
        return pd.DataFrame(), pd.DataFrame(), {'date': day, 'code': next((str(v.code.iloc[0]) for v in raw_frames if len(v)), None), 'empty_stock': True, 'order_count': 0, 'invalid_qty': invalid_events}
    if events.duplicated(['code', 'channel_no', 'seq']).any():
        raise ValueError('duplicate raw event identity')
    if events.ts.ge(pd.Timestamp(day + ' 09:35')).any():
        raise ValueError('query included forbidden future L2 events')
    parts, grids = [], []
    quality = {'date': day, 'code': str(events.code.iloc[0]), 'raw_events': len(events),
               'raw_trades': int(events.evtype.eq('trade').sum()), 'empty_stock': False,
               'invalid_qty': invalid_events, 'unknown_side': 0, 'unknown_order_type': 0, 'replay_count': 0,
               'reference_events_checked': 0}
    for _, channel in events.groupby('channel_no', sort=False):
        channel = channel.reset_index(drop=True)
        original_orders = channel.loc[channel.evtype.eq('order'), ['seq', 'side', 'ord_type']].copy()
        unknown_side = channel.evtype.eq('order') & ~channel.side.isin(['B', 'S'])
        unknown_type = channel.evtype.eq('order') & ~channel.ord_type.isin(['L', 'M', 'U'])
        quality['unknown_side'] += int(unknown_side.sum())
        quality['unknown_order_type'] += int(unknown_type.sum())
        invalid_seq = first_invalid.get(int(channel.channel_no.iloc[0]))
        if (unknown_side | unknown_type).any():
            first_unknown = int(channel.loc[unknown_side | unknown_type, 'seq'].min())
            invalid_seq = min(invalid_seq, first_unknown) if invalid_seq is not None else first_unknown
            # Unresolved events invalidate subsequent book state; the replay carrier
            # does not grant their placeholder side/type any research eligibility.
            channel.loc[unknown_side, 'side'] = 'B'
            channel.loc[unknown_side | unknown_type, 'ord_type'] = 'M'
        block = _canonical_prescreen_channel_block(channel, window_spec=window_spec, compact=True)
        windows = split_event_windows(block)
        frame = block.frame.loc[block.frame.etype.eq('order') & block.frame.formal_view.eq('evidence')].copy()
        frame['date'] = day
        original = original_orders.set_index('seq')
        frame['side'] = frame.seq.map(original.side)
        frame['ord_type'] = frame.seq.map(original.ord_type)
        frame, q = validate_orders(frame)
        quality['invalid_qty'] += q['invalid_qty']
        replay = None if frame.empty else build_event_prestate_with_depth_accelerated(windows, top_n=5,
            event_prestate_columns=(), emitted_event_legs=(), include_future=False, checkpoint_top_n=5,
            checkpoint_level_counts=summary)
        if replay is None:
            # A channel without a usable order/price cannot establish a book.
            if not len(frame) or not channel.loc[channel.evtype.eq('order'), 'price_i'].gt(0).any():
                checkpoints = CompactDepthCheckpoints(channel.ts.to_numpy(dtype='datetime64[ns]').astype(np.int64),
                    channel.seq.to_numpy(np.int64), np.full((len(channel), checkpoint_width), -1, dtype=np.int64))
                replay = (None, checkpoints)
            else:
                raise ValueError('input does not satisfy the verified shared replay contract')
        quality['replay_count'] += 1
        _, checkpoints = replay
        if verify_reference:
            from snapshot.orderbook import OrderBook
            book = OrderBook(strict=False)
            for k, event in enumerate(block.frame.head(200).itertuples(index=False)):
                if event.etype == 'order':
                    book.apply_order(event.order_id, event.side, event.price_tick, event.qty, event.ord_type)
                elif event.etype == 'trade':
                    book.apply_trade(event.bid_id, event.ask_id, event.qty)
                else:
                    book.apply_cancel(event.order_id, event.qty)
                expected = [sum(book.depth('B', 5)[1]), sum(book.depth('S', 5)[1])]
                if not np.array_equal(checkpoints.values[k, 6:8], expected):
                    raise ValueError('real prefix five-level state differs from independent order book')
                quality['reference_events_checked'] += 1
        if invalid_seq is not None:
            checkpoints.values[checkpoints.seq >= invalid_seq] = -1
            channel_key = int(channel.channel_no.iloc[0])
            if channel_key in first_invalid and first_invalid[channel_key] not in checkpoints.seq:
                invalid_key = first_invalid[channel_key]
                position = np.searchsorted(checkpoints.seq, invalid_key)
                checkpoints = CompactDepthCheckpoints(
                    np.insert(checkpoints.ts_ns, position, first_invalid_time[channel_key]),
                    np.insert(checkpoints.seq, position, invalid_key),
                    np.insert(checkpoints.values, position, np.full(checkpoint_width, -1, dtype=np.int64), axis=0))
        state, frequency = attach_c33_state(frame, checkpoints,
            block.frame.loc[block.frame.etype.eq('trade')], day=day, config=config)
        frequency['code'] = str(channel.code.iloc[0])
        required = ['date', 'code', 'channel_no', 'order_id', 'seq', 'ts', 'qty', 'side',
                    'spread_0ms', 'depth_0ms', 'volume_1000ms', 'volume_10000ms']
        required += [name for name in state if name.startswith(('q_volume_', 'q_depth_', 'amount_', 'rv_', 'history_'))]
        if summary:
            required = ['date', 'code', 'channel_no', 'order_id', 'seq', 'ts', 'qty', 'side',
                        'spread_bps', 'q_opposite_depth5', 'q_volume_10s', 'amount_limit', 'amount_mid',
                        'volume_10000ms', 'history_10000ms', 'depth_invalid_reason', 'volume_invalid_reason']
        parts.append(state.loc[:, required])
        grids.append(frequency)
    result = pd.concat(parts, ignore_index=True)
    quality['order_count'] = len(result)
    quality['distinct_timestamps'] = int(result.ts.nunique())
    quality['repeated_timestamp_orders'] = int(result.ts.duplicated(keep=False).sum())
    times = np.sort(result.ts.to_numpy(dtype='datetime64[ns]').astype(np.int64))
    gaps = np.diff(times)
    positive = gaps[gaps > 0]
    quality['timestamp_gcd_ns'] = int(np.gcd.reduce(positive)) if len(positive) else None
    quality['minimum_timestamp_gap_ns'] = int(positive.min()) if len(positive) else None
    quality['worker_wall_seconds'] = time.monotonic() - started
    quality['worker_cpu_seconds'] = time.thread_time() - cpu
    return result, pd.concat(grids, ignore_index=True), quality


def _render(root, tables, config, day, table_sink=None):
    import html
    modules = {'Q': 'qty_pairs_exact', 'T': 'pair_recurrence', 'L': 'liquidity_response',
               'A': 'scale_pair_distances', 'W': 'repeated_scale_ratios', 'R': 'state_stratification'}
    data = {'schema': config.schema_version, 'date': day, 'contract_hash': config.fingerprint,
            'scope': 'single_day_complete_prescreen', 'full_history_executed': False, 'modules': {}}
    data['recurrence_profile_definition'] = {
        'anchor_amount_ratio': 'stock_a / stock_b amount of the first qualifying pair at each non-extending anchor; limit and prior-midpoint amounts are separate',
        'state_change': 'compare the first-pair state-bin relation with the preceding anchor of the same relation; missing bins remain explicit',
        'amount_coverage': 'valid anchor counts exclude missing or nonpositive endpoint amounts'}
    sections = []
    displays = table_sink.display_tables() if table_sink is not None else None
    for module, name in modules.items():
        table = tables[name] if displays is None else displays[module]
        selected = table.loc[table.mechanism.eq(module)] if 'mechanism' in table and module in ('A', 'L') else table
        numeric = selected.select_dtypes(include='number')
        row_count = len(selected) if displays is None or module in ('A', 'L') else table_sink.rows[name]
        summary = {'table': f'tables/{name}.parquet', 'rows': row_count,
                   'column_sums': {key: float(numeric[key].sum()) for key in numeric if key in ('pair_count', 'order_count')}}
        if module == 'Q':
            view = selected.groupby(['time_tolerance_ms', 'side_relation'], as_index=False).agg(pair_count=('pair_count', 'sum'))
            hundred = selected.loc[selected.qty.eq(100)].groupby(['time_tolerance_ms', 'side_relation'], as_index=False).agg(hundred_share_pairs=('pair_count', 'sum'))
            view = view.merge(hundred, how='left').fillna(0)
        elif module == 'T':
            view = selected if displays is not None else selected.groupby(['mechanism', 'scale_definition', 'scale_tolerance_bps', 'time_tolerance_ms', 'side_relation', 'occurrence_count'], as_index=False).agg(relation_count=('pair_count', 'size'), pair_count=('pair_count', 'sum'))
        elif module == 'W':
            view = selected if displays is not None else selected.groupby(['time_tolerance_ms', 'grid_offset_ms', 'scale_definition'], as_index=False).agg(
                observations=('observation_count', 'sum'), validated_observations=('prior_count', 'sum'),
                mean_relation_change=('relative_change_from_prior', 'mean'))
        elif module == 'R':
            view = selected
        else:
            view = selected
        summary['display_columns'] = list(view.columns)
        summary['display_records'] = json.loads(view.to_json(orient='records'))
        supporting = {'Q': ['quantity_inventory', 'order_pair_degree'],
                      'T': ['recurrence_gaps', 'recurrence_state_stratification', 'recurrence_state_changes'],
                      'L': ['order_frequency', 'state_coverage'],
                      'A': ['amount_support'], 'W': ['wave_sets', 'wave_aggregates'],
                      'R': ['wave_state_stratification', 'recurrence_state_stratification', 'recurrence_state_changes', 'state_coverage']}[module]
        summary['supporting_tables'] = [f'tables/{name}.parquet' for name in supporting]
        data['modules'][module] = summary
        sections.append(f'<section data-c33-module="{module}"><h2>{module}</h2><p>{html.escape(name)}：{row_count} 行。</p>'
                        + ('<p>金额比例取每次非延伸锚点的首个命中 pair，按 stock_a / stock_b 计算，限价金额与前态中间价金额分开；缺失金额单列有效次数。状态变化与同一关系的前一次锚点比较，缺失状态保留独立分箱。</p>' if module == 'T' else '')
                        + view.to_html(index=False, border=0) + '<p>补充结果：' + html.escape('、'.join(summary['supporting_tables']))
                        + '</p><p>统计单位和容差分别保留；跨容差行不可加总为去重后的 pair 数。</p></section>')
    write_json(root / 'report/c33-visual-data.json', data)
    (root / 'report/c33-prescreen.html').write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<title>C3.3 单日完整预检</title><style>body{font:16px system-ui;margin:40px;color:#17202a}'
        'section{overflow:auto;margin:32px 0}table{border-collapse:collapse;font-size:12px}td,th{padding:6px;border:1px solid #ddd}</style>'
        f'<h1>C3.3 · {day}</h1><p>六模块单日业务结果；性能与封存状态以 RESULT.json 为准。全历史尚未执行。</p>'
        + ''.join(sections) + '</html>', encoding='utf-8')
    return data


def business(args):
    import numpy as np
    import pandas as pd
    import psutil
    from algobench.c33_analysis import analyze_day, validate_reductions
    from algobench.c33_contract import load_c33_config
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.c33_table_sink import C33TableSink
    from algobench.prescreen_inputs import _load_day_universe, build_prescreen_query_plan
    from snapshot.query_plan import iter_raw_day_by_code
    config_path = args.config.resolve()
    config = load_c33_config(config_path)
    summary = config.schema_version == 'c33-full-market-summary-v2'
    runtime = None
    if summary:
        from algobench.c33_contract import load_c33_runtime_config
        from algobench.runtime_resources import resource_snapshot, StageAdmission, GIB
        runtime = load_c33_runtime_config(args.runtime_config)
        snapshot_reader = partial(resource_snapshot, task_cpu_limit=runtime.cpu_limit)
        resources = snapshot_reader()
        if resources['effective_cpu_cores'] < runtime.cpu_limit:
            raise ValueError('requested runtime exceeds verified effective CPU boundary')
        args.workers = runtime.replay_workers
        admission = StageAdmission(snapshot_reader, task_limit_bytes=runtime.admission_limit_bytes,
            reserve_bytes=8 * GIB, per_worker_bytes=runtime.worker_workspace_bytes,
            fixed_bytes=2 * runtime.publication_pending_bytes + runtime.parquet_part_bytes + runtime.input_queue_bytes)
        args.workers = admission(args.workers)
    if args.date != config.benchmark_date:
        raise ValueError('benchmark date must remain 2026-04-01; history requires reviewed authorization')
    if revision() != args.expected_revision:
        raise RuntimeError('business revision differs from expected revision')
    if subprocess.check_output(['git', 'status', '--porcelain=v1'], cwd=REPO, text=True).strip():
        raise RuntimeError('server checkout must be clean')
    durable, scratch = args.output_root.resolve(), args.scratch_root.resolve()
    hot = validate_hot_root(args.hot_root)
    root = hot / 'work'
    for directory in (root, scratch):
        directory.mkdir(parents=True, exist_ok=True)
    if any(p.name != 'numba-cache' for p in scratch.iterdir()):
        raise FileExistsError('single-day benchmark requires fresh scratch')
    for name in ('quality', 'tables', 'report', 'performance', 'evidence'):
        (root / name).mkdir(exist_ok=False)
    metrics = []
    def stage(name, started, rows=0):
        process = psutil.Process()
        io = process.io_counters()
        metrics.append({'stage': name, 'wall_seconds': time.monotonic() - started,
                        'completed_at_utc': datetime.now(timezone.utc).isoformat(),
                        'process_cpu_seconds': time.process_time(), 'rss_bytes': process.memory_info().rss,
                        'read_bytes': io.read_bytes, 'write_bytes': io.write_bytes, 'output_rows': rows})
        if summary:
            observed = snapshot_reader()
            write_json(root / f'performance/resource-{name}.json', observed)
        write_json(root / 'performance/stages.json', metrics)
        write_json(root / 'progress.json', {'stage': name, 'utc': datetime.now(timezone.utc).isoformat(), 'rows': rows})
    stage('startup_and_contract_checks', MODULE_ENTRY)
    started = time.monotonic()
    codes = _load_day_universe(args.date)
    specs = load_formal_evaluation_specs(REPO / '因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml')
    universe_hash = hashlib.sha256('\n'.join(codes).encode()).hexdigest()
    manifest = {'schema': config.schema_version, 'config': asdict(config), 'contract_hash': config.fingerprint,
                'config_file_sha256': sha256(config_path),
                'revision': args.expected_revision, 'date': args.date, 'universe_count': len(codes),
                'universe_hash': universe_hash, 'cpu_budget': args.workers, 'worker_internal_threads': 1,
                'l2_raw_disk_cache': False, 'labels_accessed': False, 'scratch': str(scratch),
                'hot_root': str(hot), 'working_root': str(root), 'publication_root': str(durable),
                'numba_cache': str(hot / 'numba-cache'), 'progress_path': str(root / 'progress.json'),
                'full_history_authorized': False, 'initialization': 'fresh process, no task business cache'}
    manifest.update(worker_model='forkserver', input_prefetch_stock_capacity=2 * args.workers,
                    publication_workers=min(8, args.workers), publication_pending_bytes=1024**3,
                    parquet_part_bytes=256 * 1024**2, flush_relation_tables_between_coordinates=True,
                    compilation_overlap='single-threaded forkserver compiles replay while parent streams inputs inside business timing')
    write_json(root / 'run_manifest.json', manifest)
    if summary:
        from algobench.c33_prepared import RelationUniverse
        universe_hash = RelationUniverse(tuple(codes)).fingerprint
        manifest.update(scope=config.scope, universe_hash=universe_hash, runtime_config=asdict(runtime),
                        runtime_config_hash=runtime.fingerprint, performance_target_seconds=config.performance_target_seconds,
                        resource_snapshot=resources, actual_replay_workers=args.workers,
                        cpu_budget=runtime.cpu_limit, input_prefetch_stock_capacity=runtime.input_queue_stocks,
                        publication_workers=runtime.publication_workers,
                        publication_pending_bytes=runtime.publication_pending_bytes,
                        parquet_part_bytes=runtime.parquet_part_bytes, flush_relation_tables_between_coordinates=False,
                        summary_preparation_cpu_workers=int(runtime.replay_workers + runtime.query_threads + 1 <= resources['effective_cpu_cores']),
                        summary_preparation='fixed four-order fixture, inside business timing; no research data preloaded')
        write_json(root / 'run_manifest.json', manifest)
        write_json(root / 'performance/resource-start.json', resources)
    stage('accepted_universe', started, len(codes))
    plan = build_prescreen_query_plan(day=args.date, codes=codes, table_parallelism=runtime.query_threads if summary else 3,
                                      stream_query_shards_by_table={'order': 2, 'trade': 2})
    telemetry, parts, grids, quality = [], [], [], []
    started = time.monotonic()
    prefetched = Queue(maxsize=runtime.input_queue_stocks if summary else 2 * args.workers)
    stopped = Event()
    def offer(item):
        while not stopped.is_set():
            try:
                prefetched.put(item, timeout=.2)
                return True
            except Full:
                pass
        return False
    def load_input():
        try:
            for index, raw in enumerate(iter_raw_day_by_code(plan, backend='pandas', arrow_threads=1, telemetry_sink=telemetry.append)):
                if index >= len(codes):
                    raise ValueError('input produced more stock tasks than the accepted universe')
                if summary:
                    raw_bytes = sum(int(v.memory_usage(deep=True).sum()) for v in (raw.order, raw.trade, raw.cancel))
                    if raw_bytes * runtime.input_queue_stocks > runtime.input_queue_bytes:
                        raise MemoryError('raw stock exceeds configured input queue budget')
                if not offer((index, raw)):
                    break
        except BaseException as error:
            offer(error)
        finally:
            offer(None)
    prepare_in_parallel = summary and runtime.replay_workers + runtime.query_threads + 1 <= resources['effective_cpu_cores']
    input_pool = ThreadPoolExecutor(max_workers=2 if prepare_in_parallel else 1)
    input_future = input_pool.submit(load_input)
    preparation_future = None
    if prepare_in_parallel:
        from algobench.c33_analysis import prepare_market_kernels
        preparation_future = input_pool.submit(prepare_market_kernels, config)
    import multiprocessing
    multiprocessing.set_forkserver_preload(['__main__', 'algobench.prescreen_worker_startup'])
    compile_started = time.monotonic()
    try:
        with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context('forkserver')) as pool:
            if pool.submit(prescreen_worker_ready).result() != 1:
                raise ValueError('forkserver did not inherit the prepared replay specialization')
            stage('shared_worker_startup', compile_started)
            pending = set()
            raw = None
            def collect(completed):
                for future in completed:
                    frame, frequency, q = future.result()
                    parts.append(frame)
                    grids.append(frequency)
                    quality.append(q)
            while True:
                item = prefetched.get()
                if item is None:
                    break
                if isinstance(item, BaseException):
                    raise item
                stock_index, raw = item
                if summary:
                    permitted = admission(args.workers)
                    while len(pending) >= permitted:
                        completed, pending = wait(pending, return_when=FIRST_COMPLETED)
                        collect(completed)
                pending.add(pool.submit(build_stock, (raw.order, raw.trade, raw.cancel), args.date,
                                        specs.factor_windows['open5m_v1'], stock_index == 0, config if summary else None))
                if len(pending) >= 2 * args.workers:
                    completed, pending = wait(pending, return_when=FIRST_COMPLETED)
                    collect(completed)
            collect(pending)
        input_future.result()
        if preparation_future is not None:
            write_json(root / 'performance/kernel-initialization.json', preparation_future.result())
    finally:
        stopped.set()
        input_pool.shutdown(wait=True)
    del prefetched, input_future, raw, item
    parts.sort(key=lambda part: str(part.code.iloc[0]) if len(part) else '')
    frame = pd.concat(parts, ignore_index=True)
    del parts
    query_counts = {item.table: item.query_count for item in telemetry}
    if query_counts != {'order': 2, 'trade': 2, 'cancel': 1}:
        raise ValueError(f'query inventory mismatch: {query_counts}')
    if any(item.query_pushdown_fallback or item.discarded_rows for item in telemetry):
        raise ValueError('query time pushdown did not retain the frozen input boundary')
    if frame.empty:
        raise ValueError('benchmark day has no valid orders')
    if not sum(q.get('reference_events_checked', 0) for q in quality):
        raise ValueError('real prefix state reference was not verified')
    actual = set(frame.code.unique())
    reported_codes = [q['code'] for q in quality if q.get('code')]
    if len(reported_codes) != len(set(reported_codes)):
        raise ValueError('a stock was delivered by multiple input tasks')
    if not actual.issubset(set(codes)):
        raise ValueError('query produced codes outside accepted universe')
    for code in sorted(set(codes) - {q.get('code') for q in quality}):
        quality.append({'date': args.date, 'code': code, 'empty_stock': True, 'order_count': 0})
    stage('query_normalize_shared_state', started, len(frame))
    write_json(root / 'quality/query.json', [asdict(t) if hasattr(t, '__dataclass_fields__') else str(t) for t in telemetry])
    pd.DataFrame(quality).to_parquet(root / 'quality/stocks.parquet', index=False)
    if summary:
        _complete_market_business(args, config, runtime, frame, grids, quality, codes, root, durable, hot,
                                  manifest, metrics, stage, admission)
        return
    expected_coordinates = {'amount_limit', 'amount_mid', 'q_volume_1000ms', 'q_volume_10000ms'}
    expected_coordinates |= {f'q_depth_{kind}_{lag}ms' for kind in ('opponent_best', 'opponent_top5', 'same_best') for lag in (0, 20, 100)}
    if not expected_coordinates.issubset(frame.columns):
        raise ValueError('incomplete thirteen-coordinate liquidity and amount scope')
    started = time.monotonic()
    last_module_time = [started]
    def module_progress(name):
        sink.flush_progress()
        stage(name, last_module_time[0])
        last_module_time[0] = time.monotonic()
        print(name, flush=True)
    def table_progress(rows):
        snapshot = {'stage': 'native_table_write', 'utc': datetime.now(timezone.utc).isoformat(), 'table_rows': rows,
                    'stream_timings': sink.timing_snapshot()}
        write_json(root / 'progress.json', snapshot)
        write_json(root / 'performance/table-progress.json', snapshot)
    with C33TableSink(durable / 'tables', on_progress=table_progress, workers=args.workers,
                      publication_workers=min(8, args.workers), max_pending_bytes=1024**3,
                      part_bytes=256 * 1024**2, spool_root=hot / 'spool') as sink:
        tables = analyze_day(frame, config, progress=module_progress, workers=args.workers, validated_input=True, table_sink=sink,
            reference_sink=lambda result: write_json(root / 'quality/real-reference.json', result))
        basic_quality = tables.pop('quality')
        sink('quality_daily', pd.DataFrame(quality))
        sink('order_frequency', pd.concat(grids, ignore_index=True))
        del grids
        sink.flush_progress()
        stage('six_modules', started, sum(sink.rows.values()))
        started = time.monotonic()
        receipts = sink.close_and_verify()
    write_json(root / 'performance/stream_metrics.json', {'timings': sink.timing_snapshot(),
        'interpretation': 'inclusive timers; nested stages and concurrent wall times must not be summed as business wall time'})
    write_json(root / 'quality/table-readback.json', receipts)
    units = {'qty': 'shares', 'qty_sum': 'shares', 'amount_yuan': 'CNY', 'amount_limit': 'CNY',
             'amount_mid': 'CNY', 'gap_ns': 'nanoseconds', 'mean_gap_ns': 'nanoseconds',
             'time_tolerance_ms': 'milliseconds', 'scale_tolerance_bps': 'basis points',
             'history_s': 'seconds', 'second': 'seconds since 09:30', 'minute': 'minutes since 09:30'}
    write_json(root / 'quality/table_contracts.json', {name: {'date': args.date,
        'contract_hash': config.fingerprint, 'columns': {column: {'dtype': str(schema.field(column).type),
            'unit': units.get(column, 'count' if column.endswith(('_count', '_pairs', '_orders')) else 'label_or_dimensionless')}
            for column in schema.names}, 'coverage': 'accepted universe; invalid state coordinates are reported separately'}
        for name, schema in sink.schemas.items()})
    write_json(root / 'quality/input.json', basic_quality)
    write_json(root / 'quality/query.json', [asdict(t) if hasattr(t, '__dataclass_fields__') else str(t) for t in telemetry])
    _render(root, tables, config, args.date, table_sink=sink)
    validate_reductions(tables)
    stage('write_render_readback', started, sum(sink.rows.values()))
    tables['performance_daily'] = pd.DataFrame(metrics)
    tables['performance_daily'].to_parquet(root / 'tables/performance_daily.parquet', index=False)
    pd.DataFrame(metrics).to_parquet(root / 'performance/stage_metrics.parquet', index=False)
    write_json(root / 'performance/run_summary.json', {'stages': metrics,
        'worker_cpu_seconds': sum(q.get('worker_cpu_seconds', 0) for q in quality),
        'worker_wall_seconds': sum(q.get('worker_wall_seconds', 0) for q in quality),
        'timing_boundary': 'business child startup to successful child exit measured by parent'})
    write_json(root / 'business_result.json', {'complete_business_run': True, 'correctness_passed': True,
        'modules': list(config.modules), 'revision': args.expected_revision, 'contract_hash': config.fingerprint,
        'date': args.date, 'universe_hash': universe_hash, 'tables': {**dict(sink.rows), 'performance_daily': len(metrics)}})
    evidence_files = sorted(p for name in ('tables', 'quality', 'report', 'performance') for p in (root / name).rglob('*') if p.is_file())
    evidence_files += [root / 'run_manifest.json', root / 'business_result.json']
    verified_tables = sink.verified_file_hashes
    hashes = {p.relative_to(root).as_posix(): sha256(p) for p in evidence_files}
    hashes.update({p.relative_to(durable).as_posix(): digest for p, digest in verified_tables.items()})
    write_json(root / 'evidence/business-sha256.json', hashes)
    if json.loads((root / 'evidence/business-sha256.json').read_text()) != hashes:
        raise ValueError('business hash inventory readback failed')
    if any(sha256(root / name) != value for name, value in hashes.items() if durable / name not in verified_tables):
        raise ValueError('business hash readback failed')
    publish_work_files(root, durable, workers=min(8, args.workers))


def _complete_market_business(args, config, runtime, frame, grids, quality, codes, root, durable, hot,
                              manifest, metrics, stage, input_admission):
    import pandas as pd
    import numpy as np
    from algobench.c33_analysis import analyze_market_day, verify_market_actual_subset
    from algobench.c33_table_sink import C33TableSink
    from algobench.runtime_resources import StageAdmission, resource_snapshot, GIB
    started = time.monotonic()
    write_json(root / 'quality/real-reference.json', verify_market_actual_subset(frame))
    stage('independent_actual_subset', started)
    admission = StageAdmission(partial(resource_snapshot, task_cpu_limit=runtime.cpu_limit),
        task_limit_bytes=runtime.admission_limit_bytes, reserve_bytes=8 * GIB,
        per_worker_bytes=runtime.worker_workspace_bytes,
        fixed_bytes=2 * runtime.publication_pending_bytes + runtime.parquet_part_bytes)
    display, relation_receipts = {}, []
    last_stage = [time.monotonic()]
    def progress(name):
        sink.flush_progress()
        stage(name, last_stage[0], sum(sink.rows.values()))
        last_stage[0] = time.monotonic()
        write_json(root / 'performance/admission.json', dict(input=input_admission.events, calculation=admission.events))
        print(name, flush=True)
    def table_progress(rows):
        write_json(root / 'progress.json', dict(stage='summary_table_write', table_rows=rows,
                   timings=sink.timing_snapshot(), utc=datetime.now(timezone.utc).isoformat()))
    with C33TableSink(durable / 'tables', on_progress=table_progress, workers=runtime.relation_workers,
        publication_workers=runtime.publication_workers, max_pending_bytes=runtime.publication_pending_bytes,
        part_bytes=runtime.parquet_part_bytes, row_group_size=runtime.row_group_size, spool_root=hot / 'spool') as sink:
        def emit(name, table):
            table['business_revision'] = args.expected_revision
            sink(name, table)
            if name == 'relation_coverage':
                relation_receipts.extend(json.loads(table.to_json(orient='records')))
            if name in ('quantity_summary', 'continuous_summary', 'cross_section_summary', 'state_summary',
                        'recurrence_summary', 'ratio_summary', 'wave_summary'):
                selected = table
                if name == 'quantity_summary':
                    selected = table.loc[table.quantity_group.isin(['100', 'non100'])]
                if 'code' in selected:
                    selected = selected.loc[selected.code.eq('__market__')]
                display.setdefault(name, []).extend(json.loads(selected.to_json(orient='records')))
        analyze_market_day(frame, config, codes=codes, workers=runtime.relation_workers,
            wave_workers=runtime.wave_workers, block_size=runtime.relation_block_size, table_sink=emit,
            progress=progress, validated_input=True, admission=admission, checkpoint_root=hot / 'checkpoints',
            market_workers=runtime.market_workers)
        dimensions = dict(date=args.date, schema=config.schema_version, config_hash=config.fingerprint,
                          scope='full_market', business_revision=args.expected_revision)
        input_quality = pd.DataFrame(quality)
        for key, value in dimensions.items():
            input_quality[key] = value
        emit('input_quality', input_quality)
        reasons = []
        for column in ('depth_invalid_reason', 'volume_invalid_reason'):
            for reason, count in frame[column].value_counts(dropna=False).items():
                reasons.append(dict(dimension=column, reason=str(reason), order_count=int(count), **dimensions))
        emit('state_validity', pd.DataFrame(reasons))
        frequency = pd.concat(grids, ignore_index=True)
        for key, value in dimensions.items():
            frequency[key] = value
        emit('liquidity_frequency', frequency)
        frequency['volume_bin'] = np.searchsorted([0, 1000, 10000, 100000], frequency.prior_volume, side='left')
        frequency.loc[frequency.history_s.lt(10), 'volume_bin'] = -1
        summaries = []
        for (side, bucket), group in frequency.groupby(['side', 'volume_bin'], sort=True):
            for variable in ('order_count', 'qty_sum', 'mean_qty'):
                observed = group[variable].dropna()
                summaries.append(dict(side=side, volume_bin=int(bucket), variable=variable,
                    valid_grid_count=len(observed), grid_count=len(group), mean=float(observed.mean()),
                    **{f'p{int(q * 100)}': float(observed.quantile(q)) for q in (.1, .25, .5, .75, .9)}, **dimensions))
        emit('liquidity_frequency_summary', pd.DataFrame(summaries))
        receipts = sink.close_and_verify()
    write_json(root / 'quality/table-readback.json', receipts)
    write_json(root / 'quality/relation-coverage.json', relation_receipts)
    manifest['input_hash'] = relation_receipts[0]['input_hash']
    write_json(root / 'run_manifest.json', manifest)
    write_json(root / 'performance/stream_metrics.json', sink.timing_snapshot())
    write_json(root / 'quality/table_contracts.json', {name: dict(dimensions,
        columns={column: str(schema.field(column).type) for column in schema.names},
        omitted_frequency_rows='zero', relation_distributions='market once and each stock endpoint once')
        for name, schema in sink.schemas.items()})
    total_bytes = sum(p.stat().st_size for p in sink.verified_file_hashes)
    write_json(root / 'performance/output.json', dict(compressed_table_bytes=total_bytes,
        target_bytes=1024**3, output_target_met=total_bytes <= 1024**3, table_rows=dict(sink.rows)))
    visual = dict(date=args.date, schema=config.schema_version, scope='full_market', contract_hash=config.fingerprint,
        universe_count=len(codes), input_order_count=len(frame),
        full_history_executed=False, modules={module: dict(table=table, rows=int(sink.rows[table]),
            display_records=[row for row in display.get(table, []) if module not in ('L', 'A') or row.get('mechanism') == module])
            for module, table in zip('QTLAWR', ('quantity_summary', 'recurrence_summary', 'continuous_summary', 'continuous_summary', 'ratio_summary', 'state_summary'))},
        relation_coverage=relation_receipts, runtime_config=asdict(runtime),
        cross_section_summary=display.get('cross_section_summary', []), wave_summary=display.get('wave_summary', []))
    write_json(root / 'report/visualization.json', visual)
    import html
    sections = []
    for module, value in visual['modules'].items():
        view = pd.DataFrame(value['display_records'])
        sections.append(f'<section data-c33-module="{module}"><h2>{module}</h2>' + view.head(100).to_html(index=False) + '</section>')
    (root / 'report/c33.html').write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>C3.3 单日全市场预检</title>'
        '<h1>2026-04-01 C3.3 全市场预检</h1><p>完整 accepted PIT 股票池，09:30—09:35。表中方向、坐标与分母分别保留；仅作真实分布描述。</p>'
        + ''.join(sections) + '</html>', encoding='utf-8')
    pd.DataFrame(metrics).to_parquet(root / 'performance/stage_metrics.parquet', index=False)
    coverage_pass = len(relation_receipts) == 6 and all(r['complete'] and r['covered_pair_count'] == r['theoretical_pair_count'] for r in relation_receipts)
    if not coverage_pass:
        raise ValueError('six-module full-market relation coverage is incomplete')
    write_json(root / 'business_result.json', dict(complete_business_run=True, correctness_passed=True,
        relation_coverage_passed=True, resource_limits_passed=None, resource_search_complete=False,
        output_target_met=total_bytes <= 1024**3, modules=list(config.modules), revision=args.expected_revision,
        contract_hash=config.fingerprint, runtime_config_hash=runtime.fingerprint, date=args.date,
        universe_hash=manifest['universe_hash'], input_hash=manifest['input_hash'], tables=dict(sink.rows)))
    files = sorted(p for name in ('quality', 'report', 'performance') for p in (root / name).rglob('*') if p.is_file())
    files += [root / 'run_manifest.json', root / 'business_result.json']
    hashes = {p.relative_to(root).as_posix(): sha256(p) for p in files}
    hashes.update({p.relative_to(durable).as_posix(): digest for p, digest in sink.verified_file_hashes.items()})
    write_json(root / 'evidence/business-sha256.json', hashes)
    publish_work_files(root, durable, workers=runtime.publication_workers)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--date', default='2026-04-01')
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--runtime-config', type=Path, required=True)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--output-root', type=Path, required=True)
    parser.add_argument('--scratch-root', type=Path, required=True)
    parser.add_argument('--hot-root', type=Path, required=True)
    parser.add_argument('--workers', type=int, default=16)
    parser.add_argument('--business', action='store_true')
    args = parser.parse_args()
    if args.workers < 1 or args.workers > 16:
        parser.error('worker budget must be between 1 and 16')
    if args.business:
        business(args)
        return 0
    root = args.output_root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    allowed = {'launcher.sh', 'launcher.log', 'launcher.pid', 'guard_manifest.json', 'formal.log', 'hot_root.txt'}
    if any(p.name not in allowed for p in root.iterdir()):
        raise FileExistsError('fresh output root required')
    scratch = args.scratch_root.resolve()
    scratch.mkdir(parents=True, exist_ok=True)
    if any(scratch.iterdir()):
        raise FileExistsError('fresh single-day scratch required')
    environment = os.environ.copy()
    from algobench.c33_contract import load_c33_config, load_c33_runtime_config
    config = load_c33_config(args.config)
    target_seconds = config.performance_target_seconds if hasattr(config, 'performance_target_seconds') else 30.
    if config.schema_version == 'c33-full-market-summary-v2':
        runtime = load_c33_runtime_config(args.runtime_config)
        for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMBA_NUM_THREADS'):
            environment[name] = str(runtime.internal_threads)
    hot = validate_hot_root(args.hot_root)
    if any((hot / name).exists() for name in ('work', 'numba-cache', 'spool')):
        raise FileExistsError('fresh local business scratch required')
    environment['NUMBA_CACHE_DIR'] = str(hot / 'numba-cache')
    environment['TMPDIR'] = str(hot / 'tmp')
    (hot / 'tmp').mkdir(exist_ok=True)
    started = time.monotonic()
    business_start_ns = time.monotonic_ns()
    completed = subprocess.run([sys.executable, str(Path(__file__).resolve()), *sys.argv[1:], '--business'], check=False, env=environment)
    elapsed = time.monotonic() - started
    if completed.returncode != 0:
        publish_work_files(hot / 'work', root)
    business_path = root / 'business_result.json'
    payload = json.loads(business_path.read_text(encoding='utf-8')) if business_path.is_file() else {}
    success = (completed.returncode == 0 and payload.get('complete_business_run') is True
               and payload.get('correctness_passed') is True and payload.get('revision') == args.expected_revision)
    manifest_path = root / 'run_manifest.json'
    identity = json.loads(manifest_path.read_text(encoding='utf-8')) if manifest_path.is_file() else {}
    status = {'business_revision': args.expected_revision, 'date': args.date, 'business_wall_seconds': elapsed,
              'business_exit_code': completed.returncode, 'complete_business_run': success,
              'contract_hash': payload.get('contract_hash', identity.get('contract_hash')), 'universe_hash': payload.get('universe_hash', identity.get('universe_hash')),
              'correctness_passed': success, 'performance_passed': success and elapsed <= target_seconds,
              'performance_target_seconds': target_seconds,
              'awaiting_human_approval': False, 'full_history_authorized': False, 'sealed': False}
    if config.schema_version == 'c33-full-market-summary-v2':
        status.update({key: bool(success and payload.get(key)) for key in ('relation_coverage_passed', 'resource_limits_passed', 'output_target_met')})
        status.update(runtime_config_hash=runtime.fingerprint, resource_search_complete=False,
                      input_hash=payload.get('input_hash'),
                      business_start_monotonic_ns=business_start_ns, compute_publish_wall_seconds=elapsed,
                      business_wall_seconds=None, performance_passed=None, resource_limits_passed=None,
                      timing_complete=False)
    write_json(root / 'RESULT.json', status)
    print(json.dumps(status), flush=True)
    return 0 if success else (completed.returncode or 1)


if __name__ == '__main__':
    raise SystemExit(main())
