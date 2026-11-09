"""L2 三日放行及 L3 日级恢复生产；快照仅在内存中归约。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import asdict
from functools import lru_cache
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
from types import FunctionType, SimpleNamespace
from tempfile import TemporaryDirectory
import time
import uuid

import numpy as np
import pandas as pd
import pyarrow as pa

import sse340_sources as sources
import produce_szse344_quotes as production
import measure_szse344_quotes as measurement
from audit_sse340_reference import TASK, CONTROL, OUTPUT, admission
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.factor_candidates_batch1c import lagged_float_a_market_cap
from algobench.formal_factor_resources import observe_scope_resources
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_contract import immutable_json
from algobench.ml.szse344_quotes import (WINDOWS, SNAPSHOT_COLUMNS, QuoteDuplicateAudit,
    build_quote_labels, iter_snapshot_summaries, minute_capacity, summarize_stock_quotes)
from cleanup_s3_retired_trials import client
from sirui_trading_window import active_monotonic

HOT = Path('/tmp/wenjie-' + TASK)
LABELS = OUTPUT / 'labels'
DAYS = ['2024-10-08', '2025-07-01', '2026-06-30']
_SOURCES = None
_REVISION = None
_CAPS = None
_CLOCK = None
APPROVAL = '7922939bec1b9431d71fb6bfc9e2a629d71f89cd'
H13_APPROVAL = '6e36b508c3623c139e71ba736833f66a75cb9a60'
H13_DAY = '2026-01-09'
H13_PARTIAL = dict(path=str(LABELS/'partial-collection-ff814f89636f.json'),
                   sha256='ee319ef260845cee9992b5b919c28cff247e89c3a9c8cb9c980b97f7de3b69cc')


class LabelReview(ContractError):
    """任务书规定的报价或覆盖停止条件。"""


def initialize(cap_sha=None):
    global _SOURCES, _REVISION, _CAPS
    pa.set_cpu_count(1); pa.set_io_thread_count(1)
    _SOURCES = sources.Sources()
    _REVISION = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    HOT.mkdir(parents=True, exist_ok=True)
    if cap_sha is not None:
        path = HOT / 'capitalization.parquet'
        if hashlib.sha256(path.read_bytes()).hexdigest() != cap_sha:
            raise ContractError('共享容量市值缓存 SHA 不同')
        _CAPS = pd.read_parquet(path)


@lru_cache(maxsize=2)
def reference_month(month):
    return sources.read_frame(_SOURCES.month_record(month))


def science(day=None):
    value = dict(schema='sse340-quote-labels-v1', collection_sha256=sources.COLLECTION_SHA,
        base_sha256=sources.BASE_SHA, increment_sha256=sources.INCREMENT_SHA,
        calendar_sha256=sources.CALENDAR_SHA, prices_sha256=sources.PRICES_SHA,
        windows=WINDOWS, reference_policy='signed-universe-zero-pair-unlimited-v1',
        quote_implementation_sha256=hashlib.sha256(Path(production.build_quote_labels.__code__.co_filename).read_bytes()).hexdigest())
    if day == H13_DAY:
        import sse340_quote_policy
        value.update(h13_approval=H13_APPROVAL,
                     policy_sha256=hashlib.sha256(Path(sse340_quote_policy.__file__).read_bytes()).hexdigest())
    return value


def publish(local, relative):
    target = LABELS / relative
    pub = ObjectPublication.for_path(target)
    digest = hashlib.sha256(local.read_bytes()).hexdigest()
    if client('wenjie').absent(target.relative_to(sources.MOUNT).as_posix()):
        pub.upload(local, target)
    if pub.readback_sha256(target) != digest:
        raise ContractError('沪市不可变对象内容不同：' + str(target))
    return dict(path=str(target), sha256=digest, bytes=local.stat().st_size)


def put_json(name, value):
    local = CONTROL / 'labels' / name
    immutable_json(local, value)
    return publish(local, name)


def recover(day):
    path = LABELS / 'receipts' / (day + '.json')
    pub = ObjectPublication.for_path(path)
    pair = pub.read_json(path, optional=True, with_sha256=True)
    if pair is None:
        return None
    row, digest = pair
    if (row['date'] != day or row['science_hash'] != logical_hash(science(day))
            or set(row['artifacts']) != {'windows', 'm10', 'morning', 'close'}):
        raise ContractError('沪市日级恢复身份不同')
    for record in row['artifacts'].values():
        p = Path(record['path'])
        if not p.is_relative_to(LABELS / 'days' / day) or pub.readback_sha256(p) != record['sha256']:
            raise ContractError('沪市已签收载荷损坏或越界')
    return dict(row=row, receipt=dict(path=str(path), sha256=digest, bytes=pub.object_size(path)))


def minutes(day, codes):
    row, = [r for r in _SOURCES.prices['days'] if r['date'] == day]
    pieces = []
    for record in row['sources']:
        frame = sources.read_frame(record)
        frame = frame.loc[frame.rq_code.str[:6].isin(codes)]
        pieces.append(frame)
    bars = pd.concat(pieces, ignore_index=True)
    if not bars.date.eq(day).all() or bars.duplicated(['rq_code', 'timestamp']).any():
        raise ContractError('沪市封存分钟股票日键异常')
    return bars, row['sources'], row


def capitalization_for_day(day, codes, calendar, history):
    cap = pd.Series(np.nan, index=codes, dtype=float)
    history = history.loc[history.code.isin(codes) & history.date.le(day)].copy()
    for column in ('close', 'circulation_a'):
        history[column] = pd.to_numeric(history[column], errors='raise')
    grid = [d for d in calendar if history.date.min() <= d <= day]
    for code, group in history.groupby('code', sort=False):
        group = group.set_index('date').reindex(grid)
        cap.loc[code] = lagged_float_a_market_cap(group).iloc[-1]
    return cap


def prepare_capitalization():
    records = [_SOURCES.month_record(m) for m in sorted({d[:7] for d in _SOURCES.dates})]
    def read(record, *, columns):
        frame = sources.read_frame(record, columns=columns)
        for column in ('close', 'circulation_a'):
            frame[column] = pd.to_numeric(frame[column], errors='raise')
        return frame
    reader = SimpleNamespace(read_frame=read, L1_MANIFEST_SHA=logical_hash(records))
    original = production.capitalization
    reused = FunctionType(original.__code__, {**original.__globals__, 'sources': reader},
                          original.__name__, original.__defaults__, original.__closure__)
    wide, info = reused(dict(l1_manifest=dict(files=records, days=_SOURCES.dates),
                              features=dict(dates=_SOURCES.dates)))
    path = HOT / 'capitalization.parquet'; wide.to_parquet(path, compression='zstd')
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return wide, digest, info


def produce_day(day):
    existing = recover(day)
    if existing:
        return existing
    started, cpu = active_monotonic(), time.process_time()
    codes = _SOURCES.identities[day]['codes']
    reference, gaps = sources.reference_frame(day, reference_month(day[:7]), codes, _SOURCES.calendar)
    if gaps:
        raise LabelReview('L1 参考覆盖不足：' + json.dumps(gaps[:10]))
    telemetry, backfill, duplicates = [], [], QuoteDuplicateAudit()
    diagnostic = measurement.QuoteAudit(day)
    fetch = active_monotonic()
    pieces = list(iter_snapshot_summaries(day, codes, reference,
        parser_threads=4 if day in DAYS else 1,
        telemetry_sink=lambda row: telemetry.append(asdict(row)),
        diagnostic_sink=diagnostic.consume if day in DAYS else None,
        backfill_sink=backfill.append, duplicate_sink=duplicates.consume))
    fetched = active_monotonic() - fetch
    seen = {str(c) for piece in pieces for c in piece.code}
    empty = pd.DataFrame({k: pd.Series(dtype='datetime64[ns]' if k == 'source_event_time'
        else 'object' if k == 'code' else 'float64') for k in SNAPSHOT_COLUMNS})
    for code in sorted(set(codes) - seen):
        pieces.append(summarize_stock_quotes(empty, reference.set_index('code').loc[code],
            day=day, code=code, search_complete={w: False for w in WINDOWS},
            queried_spans={w: 3. for w in WINDOWS}))
    windows = pd.concat(pieces, ignore_index=True)
    bars, minute_sources, old_record = minutes(day, codes)
    windows = windows.merge(minute_capacity(bars, codes, day=day),
        on=['date', 'code', 'window'], validate='one_to_one').sort_values(['code', 'window']).reset_index(drop=True)
    del bars, pieces
    h13_windows = []
    if day == H13_DAY:
        from sse340_quote_policy import build_h13_labels
        labels, h13_windows = build_h13_labels(windows, reference, codes, day=day)
    else:
        labels = build_quote_labels(windows, reference, codes, day=day)
    for frame in labels.values():
        frame['delisting'] = reference.set_index('code').delisting.reindex(frame.code).to_numpy(bool)
        frame['missing_reference'] = False
    active = set(reference.loc[~reference.halted, 'code'])
    review = windows.loc[windows.code.isin(active) & (
        windows.crossed_count.gt(0)
        | (windows.uncovered_seconds.gt(0) & ~windows.missing_quote))]
    review_cases = json.loads(review[['code', 'window', 'both_missing_seconds', 'crossed_count',
        'uncovered_seconds', 'missing_quote', 'no_limit_price', 'bid_mean', 'ask_mean',
        'mid_mean', 'start_quote_time']].to_json(orient='records'))
    if day == H13_DAY and review_cases:
        raise LabelReview('补日出现未审定报价：' + json.dumps(review_cases))
    # 容量市值只取 T-1；首日没有已签收前日来源时保留 missing 档。
    current = reference_month(day[:7])
    previous = [d for d in _SOURCES.calendar if d < day]
    prior = previous[-1] if previous else None
    cap = pd.Series(np.nan, index=codes, dtype=float)
    if _CAPS is not None:
        cap = _CAPS.loc[day].reindex(codes)
    elif prior and prior >= _SOURCES.dates[0]:
        left = reference_month(prior[:7])
        history = left if prior[:7] == day[:7] else pd.concat([left, current], ignore_index=True)
        cap = capitalization_for_day(day, codes, _SOURCES.calendar, history)
    audit = production.audit_day(day, codes, reference, windows, labels, cap)
    old = sources.read_frame(old_record)
    old = {h: pd.DataFrame(dict(code=old.code, raw_return=old[column], label_valid=old[column].notna()))
        for h, column in [('m10', 'ret_10m'), ('morning', 'ret_lunch'), ('close', 'ret_close')]}
    audit['comparison'] = production.comparisons(labels, old, windows)
    from summarize_szse344_quotes import paired_moments
    audit['comparison_moments'] = []
    for horizon, frame in labels.items():
        previous = old[horizon].set_index('code').reindex(frame.code)
        keep = frame.label_valid.to_numpy(bool) & previous.label_valid.fillna(False).to_numpy(bool)
        audit['comparison_moments'].append(dict(horizon=horizon,
            **paired_moments(frame.mid_return.to_numpy()[keep], previous.raw_return.to_numpy()[keep])))
    artifacts = {}
    with TemporaryDirectory(prefix=day+'-', dir=HOT) as tmp:
        for name, frame in dict(windows=windows, **labels).items():
            path = Path(tmp) / (name+'.parquet')
            frame.to_parquet(path, index=False, compression='zstd')
            pd.testing.assert_frame_equal(pd.read_parquet(path), frame, check_exact=True)
            artifacts[name] = publish(path, 'days/'+day+'/'+path.name)
    row = dict(schema='sse340-quote-day-v1', complete=True, accepted=not review_cases, date=day,
        revision=_REVISION,
        review_cases=review_cases,
        science_hash=logical_hash(science(day)), code_sha256=_SOURCES.identities[day]['code_sha256'],
        artifacts=artifacts, telemetry=telemetry, backfill=backfill, duplicate_audit=duplicates.result(),
        minute_sources=minute_sources, snapshot_wall_seconds=fetched,
        wall_seconds=active_monotonic()-started, cpu_seconds=time.process_time()-cpu,
        raw_snapshot_persisted=False, **audit,
        **({'h13_windows': h13_windows} if day == H13_DAY else {}),
        **({'quote_audit': diagnostic.result()} if day in DAYS else {}))
    receipt = put_json('receipts/'+day+'.json', row)
    print(json.dumps(dict(date=day, wall_seconds=row['wall_seconds'], snapshot_wall_seconds=fetched)), flush=True)
    return dict(row=row, receipt=receipt)


def l2_gate(rows):
    if [r['row']['date'] for r in rows] != DAYS:
        raise ContractError('L2 三日覆盖不同')
    walls = [r['row']['snapshot_wall_seconds'] for r in rows]
    projection = float(np.mean(walls)*683)
    review_cases = [dict(date=r['row']['date'], **case) for r in rows
                    for case in r['row'].get('review_cases', [])
                    if case.get('crossed_count', 0) or (case.get('uncovered_seconds', 0) and not case.get('missing_quote'))]
    return dict(passed=not review_cases, approval_revision=APPROVAL, projected_683_seconds=projection,
        review_cases=review_cases,
        sampled_min_max_seconds=[min(walls)*683, max(walls)*683],
        boundary='账户共享SQL下的读取解析及按股归约，不重复除并发度',
        days=[r['receipt'] for r in rows])


def label_speed_gate(elapsed, completed, throughput, *, optimized=False):
    if not 0 < completed <= 683 or throughput <= 0 or elapsed < 0:
        raise ContractError('标签速度门输入无效')
    projected = elapsed + (683-completed) / throughput
    status = ('stop' if optimized and projected > 6*3600 else
              'optimize' if not optimized and projected > 3*3600 else 'continue')
    return dict(elapsed_seconds=elapsed, completed=completed, throughput=throughput,
        projected_683_seconds=projected, optimized=optimized, status=status)


def scope_sample():
    sample = observe_scope_resources(); scope = Path(sample['scope'])
    cpu = dict(line.split() for line in (scope/'cpu.stat').read_text().splitlines())
    sample.update(cpu_seconds=int(cpu['usage_usec'])/1e6,
        memory_current_bytes=int((scope/'memory.current').read_text()))
    if sample['memory_current_bytes'] >= 80 << 30:
        raise ContractError('标签派发线 80 GiB 内存准入未通过')
    return sample


def collection_manifest(verified, dates, development, gate, deferred=(), reason=None):
    deferred = sorted(set(deferred))
    actual = [r['row']['date'] for r in verified]
    if actual != [d for d in dates if d not in deferred] or not set(deferred) <= set(dates):
        raise ContractError('签收集合与已声明缺口不符')
    if deferred and not reason:
        raise ContractError('未签收日期必须记录原因')
    return dict(schema='sse340-label-partial-collection-v1' if deferred else 'sse340-label-collection-v1',
        complete=not deferred, science=science(), science_hash=logical_hash(science()),
        approval_revision=APPROVAL, l2_acceptance=gate, dates=actual, development=development,
        **(dict(expected_dates=dates, deferred_days=deferred, deferred_reason=reason) if deferred else {}),
        days=[dict(date=r['row']['date'], receipt=r['receipt'], artifacts=r['row']['artifacts']) for r in verified])


def complete_h13(started):
    global _CLOCK
    partial = sources.read_json(**dict(path=H13_PARTIAL['path'], expected=H13_PARTIAL['sha256']))
    dates = _SOURCES.dates
    expected_prior = [d for d in dates if d != H13_DAY]
    if (partial['complete'] or partial['deferred_days'] != [H13_DAY]
            or partial['expected_dates'] != dates or partial['dates'] != expected_prior
            or [r['date'] for r in partial['days']] != expected_prior):
        raise ContractError('H13 补签要求原集合仅缺 2026-01-09')
    state_path = CONTROL/'l3-state.json'
    state = json.loads(state_path.read_text())
    prior_seconds = state['elapsed_seconds']
    elapsed = lambda: prior_seconds + active_monotonic()-started
    _CLOCK = (state_path, state, elapsed)
    with ThreadPoolExecutor(max_workers=8) as pool:
        prior = list(pool.map(recover, expected_prior))
    if any(row is None or row['receipt'] != signed['receipt']
           or row['row']['artifacts'] != signed['artifacts']
           for row, signed in zip(prior, partial['days'], strict=True)):
        raise ContractError('原 682 日签收身份与保留源不同')
    supplement = produce_day(H13_DAY)
    verified = sorted([*prior, recover(H13_DAY)], key=lambda r: r['row']['date'])
    collection = collection_manifest(verified, dates, partial['development'], partial['l2_acceptance'])
    collection['h13'] = dict(approval=H13_APPROVAL, partial_collection=H13_PARTIAL,
                             day=H13_DAY, science=science(H13_DAY),
                             windows=supplement['row']['h13_windows'])
    ref = put_json('collection.json', collection)
    if sources.read_json(ref['path'], ref['sha256']) != json.loads(json.dumps(collection)):
        raise ContractError('H13 完整集合读回内容不同')
    state.update(collection=ref, completed=683, deferred_days=[], elapsed_seconds=elapsed(),
                 revision=_REVISION)
    durable_json(state_path, state)
    print(json.dumps(dict(collection=ref, reused=682, supplement=supplement['receipt'],
                          h13_windows=collection['h13']['windows'], resources=scope_sample())), flush=True)


def main():
    global _CAPS, _CLOCK
    current_start = active_monotonic()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase', choices=('l2', 'all', 'h13'), default='all')
    parser.add_argument('--optimized', action='store_true')
    parser.add_argument('--workers', type=int, choices=(4,8,12))
    parser.add_argument('--defer-date', action='append', default=[])
    parser.add_argument('--defer-reason')
    args = parser.parse_args()
    admission(); initialize()
    if args.phase == 'h13':
        if args.defer_date:
            parser.error('H13 补签不接受延后日期')
        complete_h13(current_start)
        return
    deferred = sorted(set(args.defer_date))
    if deferred and (not args.defer_reason or not set(deferred) <= set(_SOURCES.dates)):
        raise ContractError('延后日期须在签收日历中并记录未审定原因')
    if deferred:
        put_json('deferred-days-'+logical_hash(deferred)[:12]+'.json', dict(
            dates=deferred, reason=args.defer_reason, science_hash=logical_hash(science()),
            acceptance=False, authorization='Finish unaffected dates under user instruction'))
    rows = [produce_day(day) for day in DAYS]
    gate = l2_gate(rows); put_json('l2-approved-7922939b.json', gate)
    if not gate['passed']:
        if gate['review_cases']:
            raise LabelReview('L2 出现未审定的报价情形：' + json.dumps(gate['review_cases'], ensure_ascii=False))
        raise LabelReview('L2 放行未通过')
    if args.phase == 'l2':
        return
    selected = {r['row']['date']: r for r in rows}
    dev = [d for d in _SOURCES.dates if d <= '2025-10-08']
    if len(dev) != 425:
        raise ContractError('沪市 Development 不是 425 日')
    state_path = CONTROL/'l3-state.json'
    state = json.loads(state_path.read_text()) if state_path.exists() else dict(
        science_hash=logical_hash(science()), elapsed_seconds=0., batches=[])
    if state['science_hash'] != logical_hash(science()):
        raise ContractError('L3 累计时钟科学身份不同')
    previous_elapsed = state['elapsed_seconds']; run_id = uuid.uuid4().hex[:12]
    elapsed = lambda: previous_elapsed + active_monotonic()-current_start
    _CLOCK = (state_path, state, elapsed)
    _CAPS, cap_sha, cap_info = prepare_capitalization()
    with ThreadPoolExecutor(max_workers=8) as pool:
        for row in pool.map(recover, _SOURCES.dates):
            if row is not None:
                selected[row['row']['date']] = row
    def batch(days, workers):
        admission()
        started = active_monotonic()
        before = scope_sample()
        with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context('spawn'), initializer=initialize,
                                 initargs=(cap_sha,)) as pool:
            queue = iter(days)
            futures = {}
            def fill():
                while len(futures) < workers:
                    day = next(queue, None)
                    if day is None:
                        break
                    futures[pool.submit(produce_day, day)] = day
            fill()
            try:
                while futures:
                    done, _ = wait(futures, return_when=FIRST_COMPLETED)
                    for future in done:
                        day = futures.pop(future)
                        row = future.result()
                        selected[day] = row
                        state.update(elapsed_seconds=elapsed(), completed=len(selected))
                        durable_json(state_path, state)
                        durable_json(CONTROL/'label-progress.json', dict(completed=len(selected), expected=683,
                            elapsed_seconds=elapsed(), resources=scope_sample()))
                        if row['row'].get('review_cases'):
                            raise LabelReview('全期标签出现未审定报价：' + day)
                    fill()
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
        wall = active_monotonic()-started
        after = scope_sample(); cpu = after['cpu_seconds']-before['cpu_seconds']
        value = dict(workers=workers, dates=days, wall_seconds=wall, cpu_seconds=cpu,
            effective_cores=cpu/wall, memory_peak_bytes=after['memory_peak_bytes'],
            throughput_days_per_second=len(days)/wall)
        state['batches'].append(value); state.update(elapsed_seconds=elapsed(), completed=len(selected))
        durable_json(state_path, state)
        return value
    pending = [d for d in dev if d not in selected and d not in deferred]
    benchmarks = state.get('benchmarks', [])
    if len(benchmarks) < 3:
        for workers in (4, 8, 12):
            if any(r['workers']==workers for r in benchmarks):
                continue
            days, pending = pending[:workers], pending[workers:]
            if not days:
                continue
            benchmarks.append(batch(days, workers)); state['benchmarks']=benchmarks
            durable_json(state_path, state)
    fastest = max(benchmarks, key=lambda row: row['throughput_days_per_second'])
    chosen = args.workers or fastest['workers']
    speed = label_speed_gate(elapsed(), len(selected), fastest['throughput_days_per_second'], optimized=args.optimized)
    put_json('l3-runs/'+run_id+'-speed.json', dict(**speed, selected_workers=chosen, measurements=benchmarks))
    if speed['status'] != 'continue':
        raise LabelReview('L3 速度门：'+json.dumps(speed))
    for days in (dev, [d for d in _SOURCES.dates if d not in dev]):
        pending = [d for d in days if d not in selected and d not in deferred]
        if pending:
            batch(pending, chosen)
        if not all(d in selected or d in deferred for d in days):
            raise ContractError('沪市标签阶段日期缺口')
    with ThreadPoolExecutor(max_workers=8) as pool:
        verified = list(pool.map(recover, [d for d in _SOURCES.dates if d not in deferred]))
    if any(r is None for r in verified):
        raise ContractError('沪市标签全期回读缺日')
    collection = collection_manifest(verified, _SOURCES.dates, dev, gate, deferred, args.defer_reason)
    result = put_json('partial-collection-'+logical_hash(deferred)[:12]+'.json' if deferred else 'collection.json', collection)
    state.update(elapsed_seconds=elapsed(), completed=len(verified),
                 **({'partial_collection': result, 'deferred_days': deferred} if deferred else {'collection': result}), speed_gate=speed,
                 capitalization=cap_info, revision=_REVISION)
    durable_json(state_path, state); put_json('l3-runs/'+run_id+('-partial.json' if deferred else '-complete.json'), state)
    print(json.dumps(dict(complete=not deferred, collection=result)), flush=True)


if __name__ == '__main__':
    try:
        main()
    finally:
        if _CLOCK is not None:
            clock_path, clock_state, clock_elapsed = _CLOCK
            clock_state['elapsed_seconds'] = clock_elapsed()
            durable_json(clock_path, clock_state)
