"""仅 wenjie 的沪市 v5 适配器回环、单日非生产冒烟与深市回归。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import nullcontext
from dataclasses import replace
import gzip
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import runpy
import subprocess
import time
import traceback

for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'ARROW_NUM_THREADS', 'NUMBA_NUM_THREADS'):
    os.environ[name] = '1'
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import numpy as np
import pandas as pd
import pyarrow as pa
from algobench.audits.server_inputs import sha, write
from algobench.audits.visible_factors import read_receipt, save_receipt
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_event_replay import build_formal_event_replay
from algobench.formal_factor_input import FactorInput
from algobench.formal_worker_memory import reclaim_worker_memory
from algobench.formal_sse_inputs import normalized_native_codes
from algobench.sse_channel_sequence import build_channel_index, ChannelSequenceIndex, EQUITY_CLOCK
from algobench.sse_public_adapter import build_public_input, public_order_facts as sse_facts
from algobench.sse_reconstruction import depth_projection
from algobench.sse_phase import phase_statuses, PhaseStatus, SSEDayExcluded, reconstruct_eligible
from algobench.sse_truth_mask import szse_to_sse_publication
from algobench.sse_visible_input import substitute_public_input
from snapshot.events import build_event_stream
from sirui_trading_window import active_monotonic
from verify_sse_production_efficiency import frame_digest, digest
import run_sse_visible_substitution as source

common = source.common
REPO = Path(__file__).resolve().parents[1]
ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-adapter-20261023')
HOT = Path('/tmp/wenjie-sse-adapter-20261023')
DAY = '2026-06-30'
SSE_TABLES, SSE_INDICES, Q, PHASES = {}, {}, {}, {}
CLOCK_TABLES, CLOCK_INPUT_SHA = {}, None
SSE_BASELINE_ROOT = None
FAKE, SAMPLE = {}, set()
SEQ_COLUMNS = {'seq', 'submit_seq', 'event_pos', 'first_trade_seq', 'last_trade_seq',
    'first_cancel_seq', 'last_cancel_seq', 'terminal_seq'}


def scope_sample():
    scope = next(r.split(':', 2)[2] for r in Path('/proc/self/cgroup').read_text().splitlines() if r.startswith('0:'))
    root = Path('/sys/fs/cgroup')/scope.lstrip('/')
    cpu = dict(line.split() for line in (root/'cpu.stat').read_text().splitlines())
    return dict(wall=active_monotonic(), cpu_seconds=int(cpu['usage_usec'])/1e6,
        memory_bytes=int((root/'memory.current').read_text()), memory_peak_bytes=int((root/'memory.peak').read_text()))


def measure(function, *args, **kwargs):
    wall, cpu = active_monotonic(), time.process_time()
    value = function(*args, **kwargs)
    end = active_monotonic()
    return value, dict(wall_seconds=end-wall, cpu_seconds=time.process_time()-cpu,
        started_monotonic=wall, ended_monotonic=end)


def pool_run(function, tasks, *, budget, consume=None, max_workers=16, executor=None):
    """沿用 v5 验收的 16 worker、64GiB 预留和 76GiB scope 准入。"""
    start, before = active_monotonic(), scope_sample()
    tasks, records, cursor, reserved = list(tasks), [], 0, 0
    if type(max_workers) is not int or not 1 <= max_workers <= 16:
        raise ValueError('worker limit must be within the sixteen-core budget')
    reclaim_worker_memory()
    if not tasks:
        return [], dict(wall_seconds=0., cpu_seconds=0., average_effective_cores=0., tasks=0, throughput=0.)
    pending_at_budget = []
    memory_wait_seconds = 0.
    if executor is None:
        manager = ProcessPoolExecutor(max_workers=min(max_workers,len(tasks)),
            mp_context=multiprocessing.get_context('fork'))
    else:
        manager = executor.borrow_pool() if hasattr(executor,'borrow_pool') else nullcontext(executor)
    with manager as pool:
        futures = {}
        future_tasks = {}
        while futures or cursor < len(tasks):
            if active_monotonic()-start > budget:
                for future in list(futures):
                    if future.done():
                        row = future.result()
                        records.append(row) if consume is None else consume(row)
                        futures.pop(future)
                        future_tasks.pop(future)
                pending_at_budget = list(future_tasks.values())+tasks[cursor:]
                pool.terminate_workers()
                if consume is not None:
                    raise TimeoutError('registered stage compute budget exceeded')
                for task in pending_at_budget:
                    row = dict(code=task[0] if isinstance(task,tuple) else task,
                        status='error',error='registered stage compute budget exceeded')
                    if isinstance(task,tuple):
                        row['variant'] = task[1]
                    records.append(row)
                break
            while cursor < len(tasks) and len(futures) < max_workers:
                task = tasks[cursor]
                code = task[0] if isinstance(task, tuple) else task
                reservation = (8 if code == '000725' else 4)*1024**3
                if reserved+reservation > 64*1024**3 or scope_sample()['memory_bytes'] >= 76*1024**3:
                    break
                future = pool.submit(function, task)
                futures[future] = reservation
                future_tasks[future] = task
                reserved += reservation
                cursor += 1
            if not futures:
                shared = getattr(pool, 'shared', None)
                ledger = getattr(shared, 'resource_ledger', None)
                if ledger is not None:
                    memory_wait_started = active_monotonic()
                    if not ledger.snapshot()['active_slots']:
                        recycle = getattr(pool,'recycle_idle_workers',None)
                        if recycle is not None:
                            recycle()
                    time.sleep(.05)
                    memory_wait_seconds += active_monotonic()-memory_wait_started
                    continue
                raise MemoryError('scope exceeds admission after reclaim')
            done, _ = wait(futures, timeout=min(10,max(.001,budget-(active_monotonic()-start))), return_when=FIRST_COMPLETED)
            for future in done:
                reserved -= futures.pop(future)
                future_tasks.pop(future)
                row = future.result()
                if consume is None:
                    records.append(row)
                else:
                    consume(row)
                count = cursor-len(futures)
                if count % 128 == 0 or row.get('status') == 'error':
                    print(json.dumps(dict(completed=count, total=len(tasks), code=row.get('code'),
                        status=row.get('status'), error=row.get('error')), ensure_ascii=False), flush=True)
    after = scope_sample()
    wall, cpu = after['wall']-before['wall'], after['cpu_seconds']-before['cpu_seconds']
    return records, dict(wall_seconds=wall, cpu_seconds=cpu, average_effective_cores=cpu/wall,
        memory_peak_bytes=after['memory_peak_bytes'], tasks=len(tasks),
        memory_admission_wait_seconds=memory_wait_seconds,
        memory_pool_recycles=getattr(executor,'memory_pool_recycles',0),
        completed_tasks=len(tasks)-len(pending_at_budget), budget_incomplete=len(pending_at_budget),
        throughput=(len(tasks)-len(pending_at_budget))/wall)


def checked_path(path, expected):
    if not Path(path).exists() or sha(path) != expected:
        from audit_sse_native_certification_inputs import CacheIntegrityError
        raise CacheIntegrityError('STOP_CACHE_SHA256: '+str(path))


def require_cache_integrity(error):
    message = str(error).lower()
    if ('hash' in message or 'checksum' in message) and any(word in message for word in
            ('historical baseline', 'source cache', 'reference shard', 'acceptance audit', 'quote source')):
        from audit_sse_native_certification_inputs import CacheIntegrityError
        raise CacheIntegrityError('STOP_CACHE_SHA256: '+str(error)) from error


def read_certified_pages(paths):
    with ThreadPoolExecutor(max_workers=16) as pool:
        return pd.concat(list(pool.map(pd.read_parquet,paths)),ignore_index=True)


def read_sse_tables():
    global SOURCE_TIMINGS
    SOURCE_TIMINGS={}
    from certify_sse_native_replay_r2 import stage_day
    audit_path = REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json'
    checked_path(audit_path, '1504ea32f14444066c7c06ad3af1079c5877fb19b24fd0b3fc95af0cc982ee6a')
    audit = json.loads(audit_path.read_text())
    audit['pages'] = [p for p in audit['pages'] if p['date'] == DAY and p['table'] in ('order', 'trade', 'cancel')]
    HOT.mkdir(exist_ok=True)
    started=time.perf_counter()
    paths = stage_day(DAY, audit, HOT,verify_workers=16)
    SOURCE_TIMINGS['stage_verified_hot_pages_seconds']=time.perf_counter()-started
    SOURCE_TIMINGS['hot_page_verification_workers']=16
    tables = {}
    for name in ('order', 'trade', 'cancel'):
        started=time.perf_counter()
        tables[name] = read_certified_pages(paths[name])
        tables[name]['code'] = normalized_native_codes(tables[name].code)
        SOURCE_TIMINGS[name+'_decode_and_codes_seconds']=time.perf_counter()-started
    return tables, paths, dict(audit_sha256=sha(audit_path), pages=len(audit['pages']),
        bytes=sum(p['bytes'] for p in audit['pages']), shards=[dict(path=p['path'], sha256=p['sha256']) for p in audit['pages']])


def cleanup_hot(paths, label):
    from certify_sse_native_replay_r2 import remove_day
    receipt_root = ROOT/'cleanup-evidence'/label
    remove_day(HOT/DAY, paths, receipt_root)
    if not any(HOT.iterdir()):
        HOT.rmdir()
    write(receipt_root/'hot-root.json', dict(path=str(HOT), absent=not HOT.exists()))


def channel_worker(channel):
    index = build_channel_index(CLOCK_TABLES['trade'], CLOCK_TABLES['order'], CLOCK_TABLES['cancel'],
        day=DAY, channel_no=int(channel), clock=EQUITY_CLOCK, input_sha256=CLOCK_INPUT_SHA)
    return dict(code=str(channel), status='completed', index=index,worker_pid=os.getpid())


def channel_indices(tables, *, input_sha256=None, directory=None):
    global CLOCK_TABLES, CLOCK_INPUT_SHA
    CLOCK_TABLES, CLOCK_INPUT_SHA = tables, input_sha256
    result = {}
    worker_pids=set()
    channels = sorted(set().union(*(set(f.channel_no) for f in tables.values())))
    def consume(row):
        if 'worker_pid' in row:
            worker_pids.add(row['worker_pid'])
        index = row['index']
        result[index.channel_no] = index
        if directory is not None:
            index.save(directory/f'equity-{DAY}-channel-{index.channel_no}.npz')
    _, timing = pool_run(channel_worker, channels, budget=600, consume=consume)
    timing['worker_pids']=sorted(worker_pids)
    CLOCK_TABLES = {}
    return result, timing


def prepare():
    from snapshot.external_snapshot import load_sse_phase_codes
    from certify_sse_native_replay_r3 import read_projection
    from fetch_sse_certification_r3_snapshots import members
    before = scope_sample()
    tables, paths, identity = read_sse_tables()
    codes = members(DAY)
    (phases, audit), timing = measure(load_sse_phase_codes, DAY, codes)
    old, errors = read_projection(Path('/home/wenjie/hdd-store/outputs/sirui/sse-native-certification-r3-20261022'), 'q1', DAY)
    if errors:
        raise ValueError('r3 Q1 source identity differs: '+str(errors))
    old = old.loc[pd.to_numeric(old.mdtime).ge(93000000) & pd.to_numeric(old.mdtime).lt(93500000), ['code', 'mdtime', 'tradingphasecode']].copy()
    current = phases.rename(columns={'nescsecurityid': 'code'}).copy()
    def normalized(frame):
        frame = frame.copy()
        frame['code'] = frame.code.astype('string').str.slice(0, 6)
        for name in ('mdtime', 'tradingphasecode'):
            frame[name] = pd.to_numeric(frame[name], errors='raise').astype('int64')
        return frame.sort_values(['code', 'mdtime', 'tradingphasecode'], kind='stable').reset_index(drop=True)
    a, b = normalized(old), normalized(current)
    same = frame_digest(a) == frame_digest(b)
    phases.to_parquet(ROOT/'phases.parquet', index=False, compression='zstd')
    indices = ROOT/'equity-indices'
    indices.mkdir(exist_ok=True)
    _, clock_timing = channel_indices(tables, input_sha256=digest(identity['shards']), directory=indices)
    result = dict(revision=revision(), source=identity, phase_query=audit, phase_timing=timing,
        phase_comparison=dict(rows_new=len(b), rows_r3=len(a), exact=same, new_hash=frame_digest(b), r3_hash=frame_digest(a)),
        phases_sha256=sha(ROOT/'phases.parquet'), index_root=str(indices),
        indices=[dict(path=str(p), sha256=sha(p)) for p in sorted(indices.glob('*.npz'))],
        clock_timing=clock_timing,
        start=before, end=scope_sample())
    write(ROOT/'prepare.json', result)
    cleanup_hot(paths, 'prepare')
    print(json.dumps(dict(phase_comparison=result['phase_comparison'], indices=len(result['indices']))), flush=True)


def szse_raw(code):
    return [common.TABLES[n].iloc[common.INDICES[n].get(code, [])] for n in ('order', 'trade', 'cancel')]


def publication(code):
    raw = szse_raw(code)
    from algobench.szse_replay import ReplayPlan
    plan = ReplayPlan.from_tables(*raw, day=DAY,
        cancel_classification=source.REPLAY.cancel_classification,
        terminal_closure=source.REPLAY.terminal_closure).with_channel_closures(common.CLOSURES)
    masked = szse_to_sse_publication(*raw, replay_plan=plan)
    frames = [f.assign(code=FAKE[code]) for f in masked[:3]]
    return dict(code=code, status='completed', frames=frames, statistics=masked[3])


class TruthClock:
    clock = EQUITY_CLOCK
    def __init__(self, raw, frames):
        self.day, self.channel_no = DAY, int(raw[0].channel_no.iloc[0])
        self.completeness = dict(cutoff_exclusive=DAY+' 09:35:00')
        # 变换保留双倍原通道位置；余量 A 是最后一笔执行后的奇数槽。
        self.identity = dict(clock='szse-original-sequence-truth-v1', day=DAY, channel_no=self.channel_no)
    def map_sequence(self, values):
        return np.asarray(values, np.int64)//2


def replace_code(value, code):
    from algobench.event_prestate import _PostStateFrame
    frames = [f.copy() for f in (value.events, value.lifecycle, value.event_prestate)]
    for f in frames:
        f['code'] = code
    post = value.event_prestate.attrs['szse_post_state_frame'].frame.copy()
    post['code'] = code
    frames[2].attrs['szse_post_state_frame'] = _PostStateFrame(post)
    return FactorInput(*frames, value.options)


def remap_input(value, mapping):
    from algobench.event_prestate import _PostStateFrame
    frames = [f.copy() for f in (value.events, value.lifecycle, value.event_prestate)]
    post = value.event_prestate.attrs['szse_post_state_frame'].frame.copy()
    for f in [*frames, post]:
        for name in SEQ_COLUMNS-{'event_pos'}:
            if name in f:
                missing = f[name].isna()
                mapped = f[name].map(mapping)
                if (~missing & mapped.isna()).any():
                    raise ValueError('unmapped clock endpoint '+name)
                f[name] = pd.array(mapped, dtype='Int64') if str(f[name].dtype) == 'Int64' else mapped.astype(f[name].dtype)
        for name in ('trade_events', 'cancel_events'):
            if name in f:
                f[name] = f[name].map(lambda rows: [dict(r, seq=mapping[int(r['seq'])]) for r in rows])
    frames[2].attrs['szse_post_state_frame'] = _PostStateFrame(post)
    return FactorInput(*frames, value.options)


def public_sequence_mapping(reconstruction, truth, index):
    native = reconstruction.events.seq.to_numpy(np.int64)
    original = truth.map_sequence(native)
    equity = index.map_sequence(native)
    mapping = dict(zip(original, equity))
    by_native = dict(zip(native, equity))
    original_by_native = dict(zip(native, original))
    for order in reconstruction.orders.values():
        if order.initial_trades:
            first = order.initial_trades[0][0]
            mapping[int(original_by_native[first])-1] = int(by_native[first])-1
    return mapping


def input_frame_identity(frame, cache):
    """公共精确哈希在同一列扫描中产出整表和逐列身份，另签 attrs 与索引。"""
    from algobench.formal_exactness import frame_exactness_identities
    key = id(frame)
    if key in cache:
        return cache[key]
    projections = {'__frame__':tuple(frame.columns), **{c:(c,) for c in frame.columns}}
    values = frame_exactness_identities(frame, projections)
    attrs = {k:v for k,v in frame.attrs.items() if k != 'szse_post_state_frame'}
    holder = frame.attrs.get('szse_post_state_frame')
    index = digest((type(frame.index).__name__, frame.index.names, frame.index.tolist()))
    post = input_frame_identity(holder.frame, cache)['hash'] if holder is not None else None
    result = dict(hash=digest((values['__frame__'], attrs, index, post)), values=values, index=index, attrs=attrs)
    cache[key] = result
    return result


def compare_input(left, right, cache=None):
    cache = {} if cache is None else cache
    result = {}
    pairs = [(name, getattr(left, name), getattr(right, name)) for name in ('events', 'lifecycle', 'event_prestate')]
    pairs.append(('poststate', left.event_prestate.attrs['szse_post_state_frame'].frame,
        right.event_prestate.attrs['szse_post_state_frame'].frame))
    for name, a, b in pairs:
        id_a, id_b = input_frame_identity(a, cache), input_frame_identity(b, cache)
        full_a, full_b = id_a['hash'], id_b['hash']
        differences = []
        if full_a != full_b:
            differences = [c for c in a.columns if c not in b or id_a['values'][c] != id_b['values'][c]]
        attrs_a, attrs_b = id_a['attrs'], id_b['attrs']
        result[name] = dict(equal=full_a == full_b, hashes=[full_a, full_b], rows=[len(a), len(b)],
            index_equal=id_a['index'] == id_b['index'],
            column_order=list(a.columns) == list(b.columns), extra_columns=sorted(set(b)-set(a)),
            changed_columns=differences, dtype_differences={c:[str(a[c].dtype), str(b[c].dtype)] for c in a if c in b and a[c].dtype != b[c].dtype},
            attrs_changed=[k for k in set(attrs_a)|set(attrs_b) if digest(attrs_a.get(k)) != digest(attrs_b.get(k))])
    return result


def loop_inputs(code):
    raw, events, plan, facts, baselines = source.stock_inputs(code)
    s = substitute_public_input(events, build_formal_event_replay(
        split_event_windows(canonicalize_event_block(events, window_spec=common.WINDOW)), mode='fused',
        replay_options=source.REPLAY, replay_plan=plan), facts, variant='px')
    masked = publication(code)
    public_order, public_trade, public_cancel = masked['frames']
    if set(public_order.order_id) != set(facts.index[facts.has_add]):
        raise ValueError('publication shape: visible A identities differ from v6 facts')
    removed = set(facts.removed_cancel_seq.dropna().astype(int))
    if set((public_cancel.seq//2).astype(int)) & removed:
        raise ValueError('publication shape: automatic cancellation survived')
    incoming = public_trade.assign(_active=np.where(public_trade.side.eq('B'), public_trade.bid_id, public_trade.ask_id))
    incoming = incoming.loc[public_trade.side.isin(('B','S'))].groupby('_active').seq.max()
    residual = public_order.loc[public_order.order_id.isin(incoming.index)]
    if not np.array_equal(residual.seq.to_numpy(), residual.order_id.map(incoming).to_numpy()+1):
        raise ValueError('publication shape: residual A is not immediately after last execution')
    native = common.events_from_tables(*masked['frames'], common.CONFIG,
        continuous_only=False, passthrough_vendor_side=True)
    truth = TruthClock(raw, masked['frames'])
    reconstruction = reconstruct_eligible(native, window_spec=common.WINDOW, status=PhaseStatus(True))
    h, diagnostic = build_public_input(native, window_spec=common.WINDOW, channel_index=truth,
        reconstruction=reconstruction)
    h = replace_code(h, code)
    index = Q[int(native.channel_no.iloc[0])]
    q = remap_input(h, public_sequence_mapping(reconstruction, truth, index))
    return s, h, q, events, plan, facts, baselines, reconstruction, masked['statistics'], diagnostic


def _loop_task(code):
    start, cpu = active_monotonic(), time.process_time()
    try:
        s, h, q, _, _, _, _, reconstruction, stats, diag = loop_inputs(code)
        pure = h.lifecycle.loc[~h.lifecycle.visible_has_add, ['order_id', 'submit_seq']].set_index('order_id')
        original = s.lifecycle.set_index('order_id').submit_seq.reindex(pure.index)
        birth_differences = int((pure.submit_seq != original).sum())
        cache = {}
        result = dict(code=code, status='completed', truth=compare_input(s, h, cache), equity=compare_input(s, q, cache),
            publication=stats, pure_birth_sequence_differences=birth_differences,
            adapter_phases=diag['phases'], orders=len(h.lifecycle), events=len(h.events))
    except Exception as error:
        require_cache_integrity(error)
        result = dict(code=code, status='error', error=str(error), traceback=traceback.format_exc())
    result.update(cpu_seconds=time.process_time()-cpu, wall_seconds=active_monotonic()-start)
    return result


def loop_worker(code):
    result = _loop_task(code)
    reclaim_worker_memory()
    return result


def engine_values(value, baselines, *, native_depth=None, facts=None):
    started, cpu = active_monotonic(), time.process_time()
    result = common.ENGINE.run_stock_day(value.events, date=DAY, code=str(value.events.code.iloc[0]),
        historical_baselines=baselines, factor_input=value)
    values = result.row.iloc[0].to_dict()
    from algobench.cancel_phase_panel import compute_phase_from_lifecycle
    for side in ('buy', 'sell'):
        part, _, _ = compute_phase_from_lifecycle(value.lifecycle, value.events, direction=side)
        values.update({k+'__side_'+side:v for k,v in part.items()})
    if native_depth is not None:
        part, _ = common.public_depth_projection(native_depth, value.events, facts)
        values.update(part)
    if result.pair_candidates is not None:
        result.pair_candidates.close()
    missing = set(common.COLUMNS)-set(values)
    if missing:
        raise ValueError('registered public output columns missing: '+str(sorted(missing)))
    return np.array([values.get(c, np.nan) for c in common.COLUMNS], float), dict(
        wall_seconds=active_monotonic()-started, cpu_seconds=time.process_time()-cpu,
        started_monotonic=started, ended_monotonic=active_monotonic(),
        phases=dict(result.phase_seconds), scorers=dict(result.scorer_phase_seconds))


def smoke_baselines(code, required_kinds=None):
    """只接纳目标股票已有的沪市日级基线，不把深市池化历史改名为沪市。"""
    kinds = common.ENGINE.historical_baseline_kinds if required_kinds is None else tuple(required_kinds)
    try:
        candidate = common.load_hist_baseline_bundle(SSE_BASELINE_ROOT, date=DAY, code=code,
            window_spec=common.WINDOW, required_kinds=kinds)
    except (FileNotFoundError, ValueError) as error:
        require_cache_integrity(error)
        return {}, {k:str(error) for k in kinds}
    result, reasons = {}, {}
    for kind in kinds:
        frame = candidate.get(kind)
        if frame is None or frame.empty:
            reasons[kind] = '缺少目标沪市股票的历史基线'
        elif frame.attrs.get('lookup_mode') == 'calibration_frozen_lookup_v1':
            reasons[kind] = '冻结池化基线没有本轮可验证的 XSHG 来源身份'
        elif 'code' not in frame or not frame.code.astype(str).eq(code).all():
            reasons[kind] = '基线目标股票身份不符'
        else:
            result[kind] = frame
    return result, reasons


def _smoke_task(task):
    from unittest.mock import patch
    from algobench import formal_structural_binding as structural
    code, variant = task
    wall, cpu = active_monotonic(), time.process_time()
    try:
        raw = [SSE_TABLES[n].iloc[SSE_INDICES[n].get(code, [])] for n in ('order', 'trade', 'cancel')]
        events = common.events_from_tables(*raw, common.CONFIG,
            continuous_only=False, passthrough_vendor_side=True)
        reconstruction, replay_timing = measure(reconstruct_eligible, events,
            window_spec=common.WINDOW, status=PHASES[code])
        value, diagnostics = build_public_input(events, window_spec=common.WINDOW,
            channel_index=Q[int(events.channel_no.iloc[0])], variant=variant,
            reconstruction=reconstruction, phase=PHASES[code])
        diagnostics['phases']['reconstruction'] = replay_timing
        baseline, baseline_reasons = smoke_baselines(code)
        original = structural.resolve_stock_metadata
        def frozen_szse_metadata(binding, stock, date=None):
            if str(stock).startswith('6'):
                return dict(exchange='XSHE', board='ChiNext' if str(stock).startswith('688') else 'Main', liquidity='global')
            return original(binding, stock, date=date)
        # 此入口只有 --mode smoke --nonproduction-szse-parameters 能启动。
        # 不改参数束，沿冻结深市板块与全市场回退值取尺度。
        projection = depth_projection(reconstruction)
        projection['Q_observable'] = True
        projection['origin_observable'] = True
        facts = sse_facts(reconstruction)
        ends = np.array([o.initial_trades[-1][0] if o.initial_trades else o.native_add_seq
            for o in reconstruction.orders.values() if o.observed_qty > 0], np.int64)
        facts['initial_end_seq'] = Q[int(events.channel_no.iloc[0])].map_sequence(ends)
        with patch.object(structural, 'resolve_stock_metadata', frozen_szse_metadata):
            vector, timing = engine_values(value, baseline, native_depth=projection, facts=facts)
        result = dict(code=code, variant=variant, status='success', values=vector.tolist(),
            phases=diagnostics['phases'], engine={k:v for k,v in timing.items() if k not in ('phases','scorers')},
            missing_baselines=sorted(set(common.ENGINE.historical_baseline_kinds)-set(baseline)),
            missing_baseline_reasons=baseline_reasons,
            source_rows=len(events), input_hashes={n:frame_digest(getattr(value, n)) for n in ('events','lifecycle','event_prestate')})
    except SSEDayExcluded as error:
        result = dict(code=code, variant=variant, status='excluded', reason=error.reason)
    except Exception as error:
        require_cache_integrity(error)
        result = dict(code=code, variant=variant, status='error', error=str(error), traceback=traceback.format_exc(),
            reproduction=f'--mode smoke --nonproduction-szse-parameters --codes {code}')
    result.update(wall_seconds=active_monotonic()-wall, cpu_seconds=time.process_time()-cpu)
    return result


def smoke_worker(task):
    result = _smoke_task(task)
    reclaim_worker_memory()
    return result


def distribution(rows, columns):
    result = []
    for variant in ('px', 'act'):
        selected = [r for r in rows if r.get('variant') == variant and 'values' in r]
        if not selected:
            continue
        matrix = np.asarray([r['values'] for r in selected], float)
        for pos, column in enumerate(columns):
            values = matrix[:, pos]
            finite = values[np.isfinite(values)]
            result.append(dict(variant=variant, column=column, stocks=len(values), missing=int(np.isnan(values).sum()),
                missing_rate=float(np.isnan(values).mean()), finite=len(finite),
                **{name:float(np.quantile(finite, q)) if len(finite) else None for name,q in
                    (('min',0), ('p01',.01), ('p25',.25), ('p50',.5), ('p75',.75), ('p99',.99), ('max',1))}))
    return result


def smoke(args):
    global SSE_TABLES, SSE_INDICES, Q, PHASES, SSE_BASELINE_ROOT
    from algobench.audits.server_inputs import cfg
    from algobench.formal_reference import load_formal_universe
    from algobench.formal_quote_tick_cache import load_cached_quote_tick_validations
    from run_sse_visible_substitution_acceptance import read_acceptance_receipt
    retirement = ROOT/'storage-closeout.json'
    if retirement.exists() and json.loads(retirement.read_text()).get('state') == 'retired_inputs':
        raise ValueError('验收输入已退役；请按 prepare.json 的认证来源重新构建')
    started = active_monotonic()
    identity = common.prepare(codes=['000001'])
    common.ENGINE.config = replace(common.ENGINE.config, replay_options=source.REPLAY)
    SSE_BASELINE_ROOT = cfg().output_root
    admission = json.loads((ROOT/'prepare.json').read_text())
    checked_path(ROOT/'phases.parquet', admission['phases_sha256'])
    phases = pd.read_parquet(ROOT/'phases.parquet')
    for item in admission['indices']:
        checked_path(item['path'], item['sha256'])
        index = ChannelSequenceIndex.load(item['path'], expected_clock=EQUITY_CLOCK)
        Q[index.channel_no] = index
    SSE_TABLES, paths, raw_identity = read_sse_tables()
    SSE_INDICES = {n:f.groupby('code', sort=False).indices for n,f in SSE_TABLES.items()}
    available = sorted(c for c in set().union(*(set(d) for d in SSE_INDICES.values())) if c.startswith(('600','601','603','605','688','689')))
    inventory = dict(parameters=dict(path=str(source.common.PARAMETERS), sha256=sha(source.common.PARAMETERS),
        policy='非生产冒烟；冻结深市核参数，深市 Main/ChiNext global 分组结构回退，不修改参数束'),
        clock=dict(status='present', indices=admission['indices']), baseline_kinds=list(common.ENGINE.historical_baseline_kinds),
        baseline_root=str(SSE_BASELINE_ROOT), baseline_policy='仅验证目标股票日级 XSHG 基线；未经认证的冻结深市池化历史视为缺失')
    from algobench.historical_baselines import BASELINE_KINDS
    _, baseline_reasons = smoke_baselines('600000', BASELINE_KINDS)
    inventory['baseline_inventory'] = {k:dict(status='missing' if k in baseline_reasons else 'present',
        required_by_supported_engine=k in common.ENGINE.historical_baseline_kinds,
        reason=baseline_reasons.get(k)) for k in BASELINE_KINDS}
    try:
        universe = load_formal_universe(cfg(), [DAY], exchanges=('XSHG',))
        codes = sorted(universe.code.astype(str).unique())
        inventory['XSHG_L1'] = dict(status='present', stocks=len(codes), attrs=universe.attrs)
        try:
            quotes = load_cached_quote_tick_validations(universe, [DAY], root=cfg().output_root, window_token=common.WINDOW.output_token)
            inventory['quote_tick'] = dict(status='present', evidence=quotes)
        except (ValueError, FileNotFoundError) as error:
            require_cache_integrity(error)
            inventory['quote_tick'] = dict(status='missing', reason=str(error), required_work='单日官方股票与价格元数据核验；本轮不额外取数')
    except (ValueError, FileNotFoundError) as error:
        require_cache_integrity(error)
        codes = available
        inventory['XSHG_L1'] = dict(status='blocked', reason=str(error), fallback='仅核验已有沪市 A 股逐笔缓存可见股票日，不声称完整 L1 资格')
        inventory['quote_tick'] = dict(status='not_validated', reason='缺少正式 XSHG L1 母集')
    PHASES = phase_statuses(phases, codes)
    inventory['phase_coverage'] = dict(stocks=len(codes), present=sum(s.present for s in PHASES.values()),
        excluded=sum(s.excluded for s in PHASES.values()), missing=sum(not s.present for s in PHASES.values()))
    counts = {c:sum(len(SSE_INDICES[n].get(c, [])) for n in SSE_INDICES) for c in codes}
    ranked = sorted(codes, key=lambda c:(counts[c], c))
    # 深市代码与真实沪市代码不重合，沿 A6 活跃度分层原则映射到沪市。
    sample = sorted(set(ranked[int(i)] for i in np.linspace(0, len(ranked)-1, min(30,len(ranked)), dtype=int)))
    inventory['act_sample'] = dict(policy='沪市事件数排序的 30 个等距分位；与 A6 同为活跃度分层', codes=sample)
    missing = [c for c in codes if c not in available]
    inventory['without_l2'] = missing
    if args.codes:
        codes = args.codes
        sample = codes
        missing = [c for c in codes if c not in available]
    excluded = [dict(code=c, variant=v, status='excluded', reason='停牌（阶段码）') for c in codes if PHASES[c].excluded
        for v in ('px', 'act') if v == 'px' or c in sample]
    tasks = [(c,v) for c in sorted(codes, key=lambda c:(-counts.get(c,0), c)) if c in available and not PHASES[c].excluded
        for v in ('px','act') if v == 'px' or c in sample]
    baseline_columns = {}
    for spec in common.ENGINE.catalog.specifications:
        if spec.base_logic not in common.ENGINE.scorer_registry:
            continue
        kinds = common.ENGINE.scorer_registry[spec.base_logic].baseline_kinds
        if kinds:
            columns = [c for c in spec.formal_columns.values() if c in common.COLUMNS]
            if columns:
                baseline_columns[spec.specification_id] = dict(kinds=list(kinds), columns=columns,
                    supported=common.ENGINE.scorer_registry[spec.base_logic].supports(spec))
    inventory['baseline_columns'] = baseline_columns
    write(ROOT/'smoke-inventory.json', inventory)
    rows, timing = pool_run(smoke_worker, tasks, budget=max(60,args.budget-(active_monotonic()-started)))
    rows.extend(excluded)
    rows.extend(dict(code=c, variant=v, status='error', error='正式 L1 股票缺少授权缓存逐笔', reproduction='缺输入，禁止新增三表取数')
        for c in missing if not PHASES[c].excluded for v in ('px','act') if v == 'px' or c in sample)
    summary = distribution(rows, common.COLUMNS)
    reference_path = Path('/home/wenjie/hdd-store/outputs/sirui/sse-priorityworse-union-attribution-20261022/market-final/full.json.gz')
    reference = read_acceptance_receipt(reference_path)
    if tuple(reference['identity']['columns']) != common.COLUMNS:
        raise ValueError('same-day SZSE reference column identity differs')
    reference_rows = []
    for row in reference['records']:
        if row.get('variant') in ('px','act') and row.get('status') == 'completed' and 'values' in row:
            values = row['values']
            if isinstance(values, dict):
                values = [values.get(c, np.nan) for c in common.COLUMNS]
            reference_rows.append(dict(variant=row['variant'], values=values))
    reference_summary = distribution(reference_rows, common.COLUMNS)
    direct_baseline_columns = {c for item in baseline_columns.values() for c in item['columns']}
    for row in summary:
        row['input_status'] = '基线缺失' if row['column'] in direct_baseline_columns and row['missing_rate'] == 1. else '已计算'
    pd.DataFrame(summary).to_csv(ROOT/'smoke-column-summary.csv', index=False)
    pd.DataFrame(reference_summary).to_csv(ROOT/'szse-column-summary.csv', index=False)
    failures = [r for r in rows if r['status'] == 'error']
    records = []
    for row in rows:
        record = dict(row)
        if 'values' in record:
            record['values_sha256'] = digest(np.asarray(record.pop('values'), float))
        if 'traceback' in record and len([r for r in records if 'traceback' in r]) >= 30:
            record.pop('traceback')
        records.append(record)
    save_receipt(ROOT/'smoke.json.gz', dict(revision=revision(), label='非生产冒烟', identity=identity,
        source=raw_identity, inventory=inventory, columns=list(common.COLUMNS), timing=timing, records=records,
        status_counts={v:{s:sum(r.get('variant')==v and r['status']==s for r in rows) for s in ('success','excluded','error')} for v in ('px','act')},
        full_vectors_persisted=False, reference=dict(path=str(reference_path), sha256=sha(reference_path))))
    cleanup_hot(paths, 'smoke-probe' if args.codes else 'smoke')


def _engine_task(task):
    code, variant = task
    start, cpu = active_monotonic(), time.process_time()
    try:
        s, h, q, events, plan, facts, baseline, reconstruction, _, _ = loop_inputs(code)
        from algobench.depth_match_panel import project_depth_match_events
        deep = project_depth_match_events(events, replay_plan=plan)
        shallow = depth_projection(reconstruction)
        shallow['Q_observable'] = True
        shallow['origin_observable'] = True
        public_facts = sse_facts(reconstruction)
        public_facts['initial_end_seq'] = [int(o.initial_trades[-1][0]//2 if o.initial_trades else o.native_add_seq//2)
            for o in reconstruction.orders.values() if o.observed_qty > 0]
        vectors, timings = {}, {}
        for label, value in (('S', s), ('H_truth', h), ('H_equity', q)):
            value = replace(value, options=replace(value.options, response_variant=variant))
            h_facts = public_facts
            if label == 'H_equity':
                h_facts = public_facts.copy()
                ends = np.array([o.initial_trades[-1][0] if o.initial_trades else o.native_add_seq
                    for o in reconstruction.orders.values() if o.observed_qty > 0], np.int64)
                h_facts['initial_end_seq'] = Q[reconstruction.channel_no].map_sequence(ends)
            vector, timing = engine_values(value, baseline, native_depth=deep if label == 'S' else shallow,
                facts=facts if label == 'S' else h_facts)
            vectors[label], timings[label] = vector.tolist(), timing
        result = dict(code=code, variant=variant, status='completed', vectors=vectors, timings=timings)
    except Exception as error:
        require_cache_integrity(error)
        result = dict(code=code, variant=variant, status='error', error=str(error), traceback=traceback.format_exc())
    result.update(cpu_seconds=time.process_time()-cpu, wall_seconds=active_monotonic()-start)
    return result


def engine_worker(task):
    result = _engine_task(task)
    reclaim_worker_memory()
    return result


def initialize_szse():
    global FAKE, SAMPLE
    identity = common.prepare()
    common.ENGINE.config = replace(common.ENGINE.config, replay_options=source.REPLAY)
    codes = sorted(c for c in common.INDICES['order'] if c.startswith(('00', '30')) and c != '302132')
    bases = (600000, 601000, 603000, 605000)
    FAKE = {c:str(bases[i//1000]+i%1000) for i,c in enumerate(codes)}
    SAMPLE = set(common.sample_codes(set(codes)))
    return codes, identity


def loop(args):
    global Q
    started = active_monotonic()
    codes, identity = initialize_szse()
    if args.codes:
        codes = args.codes
    elif args.engine_only:
        codes = sorted(SAMPLE)
    parts = [[], [], []]
    statistics = []
    def consume(row):
        for target, frame in zip(parts, row.pop('frames')):
            target.append(frame)
        statistics.append(row)
    _, publication_timing = pool_run(publication, sorted(FAKE), budget=600, consume=consume)
    frames = [pd.concat(p, ignore_index=True) for p in parts]
    Q, clock_timing = channel_indices(dict(zip(('order','trade','cancel'), frames)))
    del frames, parts
    ranked = source.population(set(codes)).set_index('code').N
    codes = sorted(codes, key=lambda c:(-int(ranked[c]), c))
    rows, timing = ([], {}) if args.engine_only else pool_run(loop_worker, codes, budget=max(60, args.budget-(active_monotonic()-started)))
    bounded = 0
    for row in rows:
        if 'traceback' in row:
            bounded += 1
            if bounded > 30:
                row.pop('traceback')
    if not args.engine_only:
        save_receipt(ROOT/('loop-probe-inputs.json.gz' if args.codes else 'loop-inputs.json.gz'), dict(revision=revision(), identity=identity,
        fingerprint_contract='formal-exactness-identity-v1+attrs-index-post-sha256-v1', records=rows,
        sample=sorted(SAMPLE), publication_timing=publication_timing, input_timing=timing,
        clock_timing=clock_timing,
            publication_totals={k:sum(r['statistics'].get(k, 0) for r in statistics) for k in statistics[0]['statistics']}))
    if not args.skip_engine:
        tasks = [(c,v) for c in codes if c in SAMPLE and c not in args.exclude_engine_codes for v in ('px','act')]
        engines, engine_timing = pool_run(engine_worker, tasks, budget=max(60, args.budget-(active_monotonic()-started)))
        engines.extend(dict(code=c,variant=v,status='error',error='A6 compute budget: heavy stock engine incomplete')
            for c in codes if c in args.exclude_engine_codes for v in ('px','act'))
        summarize_engines(engines, engine_timing)


def summarize_engines(rows, timing):
    stats, failures, hashes = [], [], []
    for variant in ('px', 'act'):
        completed = [r for r in rows if r['variant'] == variant and r['status'] == 'completed']
        for label in ('H_truth', 'H_equity'):
            if not completed:
                continue
            a = np.array([r['vectors']['S'] for r in completed], float)
            b = np.array([r['vectors'][label] for r in completed], float)
            equal = (a.view(np.uint64) == b.view(np.uint64)) | (np.isnan(a) & np.isnan(b))
            relative = np.abs(a-b)/np.maximum(np.abs(a), 1e-12)
            for i,c in enumerate(common.COLUMNS):
                valid = relative[:, i][np.isfinite(relative[:, i])]
                stats.append(dict(variant=variant, clock=label, column=c, stocks=len(a),
                    changed=int((~equal[:, i]).sum()), affected_fraction=float((~equal[:, i]).mean()),
                    median_relative=float(np.median(valid)) if len(valid) else None,
                    p99_relative=float(np.quantile(valid, .99)) if len(valid) else None))
    for row in rows:
        row = dict(row)
        if 'vectors' in row:
            row['vector_hashes'] = {k:digest(np.asarray(v, float)) for k,v in row.pop('vectors').items()}
        if row['status'] == 'error':
            failures.append(row)
        hashes.append(row)
    pd.DataFrame(stats).to_csv(ROOT/'loop-engine-columns.csv', index=False)
    save_receipt(ROOT/'loop-engines.json.gz', dict(revision=revision(), records=hashes, failures=failures, timing=timing))


def revision():
    return subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()


def regression_worker(code):
    from run_sse_visible_substitution_acceptance import native_worker
    result = native_worker(code)
    reclaim_worker_memory()
    return result


def regression(args):
    import run_sse_visible_substitution_acceptance as prior
    identity = common.prepare()
    reference = read_receipt(prior.REFERENCE)
    if tuple(reference['identity']['columns']) != common.COLUMNS:
        raise ValueError('saved native reference columns differ')
    golden = {r['code']:r['values']['native'] for r in reference['records'] if 'native' in r.get('values', {})}
    depth_path = REPO/'reports/2026-10/2026-10-21-sse-visible-v3-substitution-acceptance-evidence/historical-depth-trace.json.gz'
    extra = read_receipt(depth_path)
    if extra['identity']['code_revision'] != reference['identity']['code_revision']:
        raise ValueError('supplemental depth reference revision differs')
    scope = json.loads((REPO/'因子/algobench/configs/open5m_corrected_344_scope_v1.json').read_text())
    columns = [r['original_column']+('__side_'+r['source'][7:] if r['source'].startswith('cancel_') else '') for r in scope['features']]
    if len(columns) != 344 or set(golden) != set(source.NATIVE_CODES):
        raise ValueError('native regression must cover five stocks and 344 columns')
    rows, timing = pool_run(regression_worker, source.NATIVE_CODES, budget=args.budget)
    for row in rows:
        if row['status'] != 'completed':
            continue
        reference_values = dict(zip(common.COLUMNS, golden[row['code']]))
        reference_values.update(extra['depth'][row['code']])
        values = row.pop('values')
        a = np.asarray([reference_values[c] for c in columns], float)
        b = np.asarray([values[c] for c in columns], float)
        equal = (a.view(np.uint64) == b.view(np.uint64)) | (np.isnan(a) & np.isnan(b))
        row.update(status='passed' if equal.all() else 'different', compared_columns=len(columns),
            changed_columns=[c for c, ok in zip(columns, equal) if not ok],
            reference_sha256=digest(a), current_sha256=digest(b))
    save_receipt(ROOT/'regression.json.gz', dict(revision=revision(), identity=identity,
        default_replay=common.ENGINE.config.replay_options.metadata(), reference=dict(path=str(prior.REFERENCE), sha256=sha(prior.REFERENCE)),
        depth_reference=dict(path=str(depth_path), sha256=sha(depth_path)), records=rows, timing=timing))
    print(json.dumps(dict(regression=[{k:r.get(k) for k in ('code','status','compared_columns','changed_columns','error')} for r in rows])), flush=True)


def diagnose(args):
    global FAKE, Q
    codes = args.codes or ['000001', '000333']
    common.prepare(codes=codes)
    common.ENGINE.config = replace(common.ENGINE.config, replay_options=source.REPLAY)
    FAKE = {c:str(600000+i) for i,c in enumerate(codes)}
    rows, examples = [], []
    for code in codes:
        raw = szse_raw(code)
        frames = publication(code)['frames']
        Q[int(raw[0].channel_no.iloc[0])] = TruthClock(raw, frames)
        s,h,*_ = loop_inputs(code)
        comparison = compare_input(s,h)
        for name in ('events','lifecycle','event_prestate','poststate'):
            a = getattr(s,name) if name != 'poststate' else s.event_prestate.attrs['szse_post_state_frame'].frame
            b = getattr(h,name) if name != 'poststate' else h.event_prestate.attrs['szse_post_state_frame'].frame
            a,b = a.reset_index(drop=True),b.reset_index(drop=True)
            for column in comparison[name]['changed_columns']:
                if len(examples) >= 30:
                    break
                for i,(x,y) in enumerate(zip(a[column],b[column])):
                    if digest(x) != digest(y):
                        if isinstance(x,list) and x and isinstance(x[0],dict) and isinstance(y,list) and y:
                            keys = sorted(k for k in set(x[0])|set(y[0]) if digest(x[0].get(k)) != digest(y[0].get(k)))
                            left,right = {k:x[0].get(k) for k in keys},{k:y[0].get(k) for k in keys}
                        else:
                            left,right = str(x)[:256],str(y)[:256]
                        examples.append(dict(code=code,table=name,column=column,row=i,left=left,right=right))
                        break
        rows.append(dict(code=code,comparison=comparison))
    write(ROOT/'diagnose.json',dict(revision=revision(),records=rows,examples=examples))
    print(json.dumps(dict(records=rows,examples=examples),ensure_ascii=False,default=str),flush=True)


def publication_diagnose(args):
    global FAKE
    codes = args.codes or ['002491']
    common.prepare(codes=codes)
    FAKE = {c:str(600000+i) for i,c in enumerate(codes)}
    records = []
    for code in codes:
        raw, _, plan, facts, _ = source.stock_inputs(code)
        published = publication(code)
        actual = set(published['frames'][0].order_id)
        expected = set(facts.index[facts.has_add])
        differences = actual ^ expected
        samples = []
        for oid in sorted(differences)[:max(0,30-sum(len(r['samples']) for r in records))]:
            samples.append(dict(order_id=oid, in_publication=oid in actual, in_v6=oid in expected,
                source_order=raw[0].loc[raw[0].order_id.eq(oid)].to_dict('records'),
                public_order=published['frames'][0].loc[published['frames'][0].order_id.eq(oid)].to_dict('records'),
                classification=plan.classifications[oid]._asdict(), fact=facts.loc[oid].to_dict() if oid in facts.index else None))
        records.append(dict(code=code, extra_adds=len(actual-expected), missing_adds=len(expected-actual), samples=samples))
    write(ROOT/'publication-diagnose.json',dict(revision=revision(),records=records))
    print(json.dumps(records,ensure_ascii=False,default=str),flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('prepare', 'loop', 'smoke', 'regression', 'diagnose', 'publication-diagnose'), required=True)
    parser.add_argument('--codes', nargs='+')
    parser.add_argument('--skip-engine', action='store_true')
    parser.add_argument('--engine-only', action='store_true')
    parser.add_argument('--exclude-engine-codes', nargs='*', default=[])
    parser.add_argument('--budget', type=float, default=2700)
    parser.add_argument('--nonproduction-szse-parameters', action='store_true')
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('只能在 wenjie 执行')
    pa.set_cpu_count(1)
    ROOT.mkdir(exist_ok=True)
    if args.mode == 'smoke' and not args.nonproduction_szse_parameters:
        parser.error('smoke 必须显式指定 --nonproduction-szse-parameters')
    if args.mode == 'prepare':
        prepare()
    elif args.mode == 'smoke':
        smoke(args)
    elif args.mode == 'regression':
        regression(args)
    elif args.mode == 'diagnose':
        diagnose(args)
    elif args.mode == 'publication-diagnose':
        publication_diagnose(args)
    else:
        loop(args)


if __name__ == '__main__':
    main()
