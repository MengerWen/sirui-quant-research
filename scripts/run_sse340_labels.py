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
from tempfile import TemporaryDirectory
import time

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


class LabelReview(ContractError):
    """任务书规定的报价或覆盖停止条件。"""


def initialize():
    global _SOURCES, _REVISION
    pa.set_cpu_count(1); pa.set_io_thread_count(1)
    _SOURCES = sources.Sources()
    _REVISION = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    HOT.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=2)
def reference_month(month):
    return sources.read_frame(_SOURCES.month_record(month))


def science():
    return dict(schema='sse340-quote-labels-v1', collection_sha256=sources.COLLECTION_SHA,
        base_sha256=sources.BASE_SHA, increment_sha256=sources.INCREMENT_SHA,
        calendar_sha256=sources.CALENDAR_SHA, prices_sha256=sources.PRICES_SHA,
        windows=WINDOWS, reference_policy='signed-universe-zero-pair-unlimited-v1',
        quote_implementation_sha256=hashlib.sha256(Path(production.build_quote_labels.__code__.co_filename).read_bytes()).hexdigest())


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
    if (row['date'] != day or row['science_hash'] != logical_hash(science())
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
    labels = build_quote_labels(windows, reference, codes, day=day)
    for frame in labels.values():
        frame['delisting'] = reference.set_index('code').delisting.reindex(frame.code).to_numpy(bool)
        frame['missing_reference'] = False
    active = set(reference.loc[~reference.halted, 'code'])
    review = windows.loc[windows.code.isin(active) & (
        windows.both_missing_seconds.gt(0) | windows.crossed_count.gt(0)
        | (windows.uncovered_seconds.gt(0) & ~windows.missing_quote))]
    review_cases = json.loads(review[['code', 'window', 'both_missing_seconds', 'crossed_count',
        'uncovered_seconds', 'missing_quote', 'no_limit_price', 'bid_mean', 'ask_mean',
        'mid_mean', 'start_quote_time']].to_json(orient='records'))
    # 容量市值只取 T-1；首日没有已签收前日来源时保留 missing 档。
    current = reference_month(day[:7])
    previous = [d for d in _SOURCES.calendar if d < day]
    prior = previous[-1] if previous else None
    cap = pd.Series(np.nan, index=codes, dtype=float)
    if prior and prior >= _SOURCES.dates[0]:
        left = reference_month(prior[:7])
        history = left if prior[:7] == day[:7] else pd.concat([left, current], ignore_index=True)
        cap = capitalization_for_day(day, codes, _SOURCES.calendar, history)
    audit = production.audit_day(day, codes, reference, windows, labels, cap)
    old = sources.read_frame(old_record)
    old = {h: pd.DataFrame(dict(code=old.code, raw_return=old[column], label_valid=old[column].notna()))
        for h, column in [('m10', 'ret_10m'), ('morning', 'ret_lunch'), ('close', 'ret_close')]}
    audit['comparison'] = production.comparisons(labels, old, windows)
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
        science_hash=logical_hash(science()), code_sha256=_SOURCES.identities[day]['code_sha256'],
        artifacts=artifacts, telemetry=telemetry, backfill=backfill, duplicate_audit=duplicates.result(),
        minute_sources=minute_sources, snapshot_wall_seconds=fetched,
        wall_seconds=active_monotonic()-started, cpu_seconds=time.process_time()-cpu,
        raw_snapshot_persisted=False, **audit,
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
                    for case in r['row'].get('review_cases', [])]
    return dict(passed=not review_cases and projection <= 3*3600, projected_683_seconds=projection,
        review_cases=review_cases,
        sampled_min_max_seconds=[min(walls)*683, max(walls)*683],
        boundary='账户共享SQL下的读取解析及按股归约，不重复除并发度',
        days=[r['receipt'] for r in rows])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase', choices=('l2', 'all'), default='all')
    args = parser.parse_args()
    admission(); initialize()
    rows = [produce_day(day) for day in DAYS]
    gate = l2_gate(rows); put_json('l2-gate.json', gate)
    if not gate['passed']:
        if gate['review_cases']:
            raise LabelReview('L2 出现未审定的报价情形：' + json.dumps(gate['review_cases'], ensure_ascii=False))
        raise LabelReview('L2 全期标签墙钟外推超过 3 小时：' + str(gate['projected_683_seconds']))
    if args.phase == 'l2':
        return
    selected = {r['row']['date']: r for r in rows}
    dev = [d for d in _SOURCES.dates if d <= '2025-10-08']
    if len(dev) != 425:
        raise ContractError('沪市 Development 不是 425 日')
    def batch(days, workers):
        admission()
        started = active_monotonic()
        with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context('spawn'), initializer=initialize) as pool:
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
                        durable_json(CONTROL/'label-progress.json', dict(completed=len(selected), expected=683))
                        if row['row'].get('review_cases'):
                            raise LabelReview('全期标签出现未审定报价：' + day)
                    fill()
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
        wall = active_monotonic()-started
        return dict(workers=workers, dates=days, wall_seconds=wall, throughput_days_per_second=len(days)/wall)
    pending = [d for d in dev if d not in selected]
    benchmarks = []
    for workers in (4, 8, 14):
        days, pending = pending[:workers], pending[workers:]
        benchmarks.append(batch(days, workers))
    chosen = max(benchmarks, key=lambda row: row['throughput_days_per_second'])['workers']
    put_json('parallelism.json', dict(selected_workers=chosen, measurements=benchmarks,
        boundary='不同的正式起始日期批次，含进程初始化与完整发布；不重复取已签收快照'))
    for days in (dev, [d for d in _SOURCES.dates if d not in dev]):
        pending = [d for d in days if d not in selected]
        if pending:
            batch(pending, chosen)
        if not all(d in selected for d in days):
            raise ContractError('沪市标签阶段日期缺口')
    with ThreadPoolExecutor(max_workers=8) as pool:
        verified = list(pool.map(recover, _SOURCES.dates))
    if any(r is None for r in verified):
        raise ContractError('沪市标签全期回读缺日')
    collection = dict(schema='sse340-label-collection-v1', complete=True, science=science(),
        science_hash=logical_hash(science()), dates=_SOURCES.dates, development=dev,
        days=[dict(date=r['row']['date'], receipt=r['receipt'], artifacts=r['row']['artifacts']) for r in verified])
    result = put_json('collection.json', collection)
    print(json.dumps(dict(complete=True, collection=result)), flush=True)


if __name__ == '__main__':
    main()
