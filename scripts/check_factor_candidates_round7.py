#!/usr/bin/env python3
"""第7轮有界核对：已签收分钟线、Doris L1缓存及两项股本事件。"""
from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / '因子/algobench/src'), str(REPO / 'lv2_snapshot_workspace/src')]

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from algobench.anchors.rqdata_fetch import _sha256_file
from algobench.anchors.rqdata_minute_dataset import canonical_hash
from algobench.anchors.rqdata_network import (
    SocketBudget, assert_download_window, load_paced_client, session_rate_applies,
)
from fetch_factor_candidates_references import active_rqdata_peers, moment
from sirui_trading_window import BEIJING, is_trading_day, seconds_until_allowed

DAYS = ('2026-07-02', '2026-07-03', '2026-07-06', '2026-07-07')
STOCKS = {'000001': ('XSHE', '主板'), '600000': ('XSHG', '主板'),
          '300059': ('XSHE', '创业板'), '300750': ('XSHE', '创业板'),
          '688041': ('XSHG', '科创板'), '688256': ('XSHG', '科创板')}
EVENTS = (
    dict(code='300308.XSHE', start='2024-05-29', end='2024-06-11',
         announcement='2024-05-30', effective='2024-06-06'),
    dict(code='002594.XSHE', start='2025-07-21', end='2025-07-31',
         announcement='2025-07-22', effective='2025-07-29'),
)


def verify_signature(path):
    value = json.loads(Path(path).read_text())
    if canonical_hash(value['value']) != value['sha256']:
        raise ValueError('minute receipt signature differs')
    return value


def minute_sample(root, day, code, exchange, verified):
    receipt_path = root / 'checks' / exchange / day / 'summary.json'
    receipt = verify_signature(receipt_path)
    value = receipt['value']
    if not value['passed'] or value['date'] != day or value['market'] != exchange:
        raise ValueError('minute sample has no accepted stock-day receipt')
    rq_code = code + '.' + exchange
    pieces = []
    for part in value['parts']:
        path = Path(part['path'])
        meta = pq.ParquetFile(path)
        index = meta.schema_arrow.names.index('rq_code')
        if not any((s := meta.metadata.row_group(i).column(index).statistics) is None
                   or not s.has_min_max or s.min <= rq_code <= s.max
                   for i in range(meta.metadata.num_row_groups)):
            continue
        if path.stat().st_size > 64 * 1024**2:
            raise ValueError('minute source exceeds bounded file budget')
        observed = verified.get(str(path))
        if observed is None:
            observed = dict(sha256=_sha256_file(path), bytes=path.stat().st_size)
            verified[str(path)] = observed
        if observed['sha256'] != part['sha256']:
            raise ValueError('minute payload content differs')
        pieces.append(pq.read_table(path, columns=['rq_code', 'timestamp', 'volume', 'total_turnover', 'close'],
                                   filters=[('rq_code', '=', rq_code)], use_threads=False).to_pandas())
    if not pieces:
        raise ValueError('no signed minute shard for sample')
    frame = pd.concat(pieces, ignore_index=True).sort_values('timestamp')
    clocks = pd.to_datetime(frame.timestamp)
    if (len(frame) != 240 or clocks.duplicated().any() or not frame.rq_code.eq(rq_code).all()
            or not clocks.dt.strftime('%Y-%m-%d').eq(day).all()
            or clocks.iloc[0].strftime('%H:%M') != '09:31'
            or clocks.iloc[-1].strftime('%H:%M') != '15:00'):
        raise ValueError('minute sample keys/240-bar contract differs')
    if frame[['volume', 'total_turnover']].isna().any().any():
        raise ValueError('minute sample contains unknown volume/turnover')
    return dict(date=day, code=code, exchange=exchange, rows=240,
                volume=int(frame.volume.sum()), turnover=float(frame.total_turnover.sum()),
                close=float(frame.close.iloc[-1]), receipt=str(receipt_path),
                receipt_sha256=receipt['sha256'])


def minutes(args):
    verified, rows = {}, []
    identity = json.loads((args.root / 'identity.json').read_text())
    for day in DAYS:
        for code, (exchange, board) in STOCKS.items():
            try:
                row = minute_sample(args.root, day, code, exchange, verified)
                row.update(board=board, status='verified_sample')
            except (OSError, ValueError, KeyError) as exc:
                row = dict(date=day, code=code, exchange=exchange, board=board,
                           status='to_check', error_type=type(exc).__name__, reason=str(exc)[:500])
            rows.append(row)
    return dict(rows=rows, files=verified, root_identity_sha256=_sha256_file(args.root / 'identity.json'),
                adjustment=identity.get('adjust_type'), download_calls=0, database_queries=0)


def daily(args):
    manifest_path = args.root / 'inputs/manifest.json'
    manifest = json.loads(manifest_path.read_text())
    if not manifest['complete'] or manifest['provider'] != 'DorisL1':
        raise ValueError('L1 input receipt is not complete DorisL1')
    rows, files = [], []
    for month in sorted({day[:7] for day in DAYS}):
        entry = next(row for row in manifest['files'] if row['month'] == month)
        path = Path(entry['path'])
        if _sha256_file(path) != entry['sha256']:
            raise ValueError('L1 input payload differs')
        files.append(entry)
        for day in (d for d in DAYS if d.startswith(month)):
            for code, (exchange, board) in STOCKS.items():
                frame = pd.read_parquet(path, columns=['date', 'code', 'volume', 'total_turnover', 'close'],
                                        filters=[('date', '=', day), ('code', '=', code)])
                if len(frame) != 1:
                    rows.append(dict(date=day, code=code, status='to_check', reason='L1 sample key absent/nonunique'))
                    continue
                source = frame.iloc[0]
                rows.append(dict(date=day, code=code, exchange=exchange, board=board,
                                 volume=int(source.volume), turnover=float(source.total_turnover),
                                 close=float(source.close), status='verified_sample'))
    return dict(rows=rows, files=files, source_manifest=str(manifest_path),
                source_manifest_sha256=_sha256_file(manifest_path), database_queries=0,
                source='existing signed single-day Doris L1 fetch, no new SQL')


def shares(args):
    def window():
        assert_download_window(moment(), is_trading_day=is_trading_day)
        peers = [p for p in active_rqdata_peers() if p['established_tcp'] > 0]
        if peers:
            raise RuntimeError('RQData connection is occupied: ' + json.dumps(peers))

    peers = [p for p in active_rqdata_peers() if p['established_tcp'] > 0]
    if peers:
        return dict(status='deferred', peers=peers, opened_connection=False, requests=0)
    window()
    budget = SocketBudget(window=window,
                          throttle=lambda: session_rate_applies(moment(), is_trading_day=is_trading_day))
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        rq = load_paced_client(budget)
    quota_before = dict(rq.user.get_quota())
    if int(quota_before['bytes_limit']) - int(quota_before['bytes_used']) < 1024**2:
        return dict(status='deferred', reason='less than 1MiB quota available', opened_connection=True,
                    quota_before=quota_before, requests=0)
    rows = []
    for event in EVENTS:
        window()
        try:
            frame = rq.get_shares(event['code'], start_date=event['start'], end_date=event['end'],
                                  fields=['free_circulation', 'circulation_a', 'total_a'])
            result = frame.reset_index()
            result.columns = [str(c) for c in result.columns]
            rows.append(dict(**event, status='returned', rows=json.loads(result.to_json(orient='records', date_format='iso'))))
        except Exception as exc:
            rows.append(dict(**event, status='to_check', error_type=type(exc).__name__, reason=str(exc)[:500]))
    # 上市交易所交易日龄需要上市日起的日历；1a的2023年起日历不足。
    # 此公共参考只取一次，供本轮C预注册/D使用，不下载行情或股本全期。
    window()
    calendar = [str(d) for d in rq.get_trading_dates('1990-12-19', '2026-10-30')]
    return dict(status='complete', opened_connection=True, requests=3, samples=rows,
                calendar=calendar, calendar_sha256=canonical_hash(calendar),
                quota_before=quota_before, quota_after=dict(rq.user.get_quota()), network=budget.snapshot())


def suspensions(args):
    manifest_path=args.root/'manifest.json'
    m=json.loads(manifest_path.read_text())
    row=next(x for x in m['files'] if x['path']=='reference/suspension_reference/000.parquet')
    path=args.root/row['path']
    if path.stat().st_size>64<<20 or _sha256_file(path)!=row['sha256']:
        raise ValueError('existing suspension reference identity differs')
    f=pd.read_parquet(path,columns=['rq_code','date','is_suspended','source','provider'])
    f=f.loc[f.is_suspended.eq(True)].sort_values(['date','rq_code']).head(10)
    return dict(status='verified_source_sample',source_manifest=str(manifest_path),
                source_manifest_sha256=_sha256_file(manifest_path),file=row,
                rows=json.loads(f.to_json(orient='records')),database_queries=0,rq_requests=0)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['minutes', 'daily', 'shares', 'suspensions'])
    parser.add_argument('--root', type=Path)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args(argv)
    observed = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip()
    if observed != args.revision:
        raise ValueError('execution checkout differs from published revision')
    if seconds_until_allowed(datetime.now(BEIJING)):
        raise RuntimeError('research window closed')
    expected_account = 'wangly' if args.mode == 'daily' else 'wenjie'
    if os.environ.get('USER') != expected_account:
        raise ValueError('unexpected account for bounded check')
    if hasattr(os, 'sched_getaffinity'):
        cpu = min(os.sched_getaffinity(0))
        for task in Path('/proc/self/task').iterdir():
            os.sched_setaffinity(int(task.name), {cpu})
        os.nice(19)
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    started, cpu = time.perf_counter(), time.process_time()
    result = globals()[args.mode](args)
    result.update(mode=args.mode, revision=observed, account=expected_account,
                  at=moment().isoformat(), wall_seconds=time.perf_counter() - started,
                  cpu_seconds=time.process_time() - cpu)
    print(json.dumps(result, ensure_ascii=False, default=str, allow_nan=False))
    return 75 if result.get('status') == 'deferred' else 0


if __name__ == '__main__':
    raise SystemExit(main())
