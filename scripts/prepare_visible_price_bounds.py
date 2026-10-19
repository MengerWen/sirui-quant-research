"""复用已认证参考表，或执行一次获授权的深市单日限价查询。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import time

import numpy as np
import pandas as pd

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import ROOT, OLD, cfg, load_raw, sha, write
from algobench.formal_reference import load_formal_dates
from algobench.sse_original_order_rules import half_up_ratio

DAY = '2026-06-30'
SQL = """SELECT i.code, i.board_type, i.special_type, i.listed_date,
       b.prev_close, b.limit_up, b.limit_down
FROM l1.instrument_daily i
LEFT JOIN l1.daily_bar b ON b.code = i.code
  AND b.date = '2026-06-30' AND b.exchange = 'XSHE'
WHERE i.date = '2026-06-30' AND i.exchange = 'XSHE'
"""


def qualify_reference(frame, calendar):
    frame = frame.copy()
    frame['code'] = frame.code.astype(str).str.strip()
    frame = frame.loc[frame.code.str.fullmatch(r'[03]\d{5}')].copy()
    if frame.code.duplicated().any():
        raise ValueError('duplicate stock reference identity')
    for field in ('prev_close', 'limit_down', 'limit_up'):
        frame[field] = pd.to_numeric(frame[field], errors='coerce')
    sessions = np.asarray(calendar, dtype='datetime64[D]')
    listed = pd.to_datetime(frame.listed_date, errors='coerce').to_numpy(dtype='datetime64[D]')
    frame['listing_session'] = np.searchsorted(sessions, np.datetime64(DAY), side='right') - np.searchsorted(sessions, listed)
    frame['band_status'] = np.where(frame.limit_down.gt(0) & frame.limit_up.gt(0), 'known',
        np.where(frame.listing_session.between(1, 5), 'no_daily_band', 'unknown'))
    if (frame.loc[frame.band_status.eq('known'), 'limit_up'] < frame.loc[frame.band_status.eq('known'), 'limit_down']).any():
        raise ValueError('reversed daily price band')
    records = []
    for row in frame.itertuples(index=False):
        risk = str(row.special_type).upper() in ('ST', '*ST', 'STARST')
        percent = 20 if row.code.startswith('3') else 5 if risk else 10
        if row.band_status != 'known' or not np.isfinite(row.prev_close) or row.prev_close <= 0:
            continue
        previous = int(round(row.prev_close * 100))
        down, up = half_up_ratio(previous, 100-percent), half_up_ratio(previous, 100+percent)
        actual = (int(round(row.limit_down*100)), int(round(row.limit_up*100)))
        if actual != (down, up):
            records.append(dict(code=row.code, board_type=str(row.board_type), special_type=str(row.special_type),
                listing_session=int(row.listing_session), expected_percent=percent,
                expected_down_tick=down, expected_up_tick=up, actual_down_tick=actual[0], actual_up_tick=actual[1],
                reason='requires_reference_explanation'))
    return frame, records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root', type=Path, required=True)
    parser.add_argument('--allow-single-query', action='store_true')
    args = parser.parse_args()
    if os.environ.get('USER') != 'wenjie':
        parser.error('execution requires wenjie')
    root = args.output_root
    root.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    receipt_path, reference_path = root / 'price-reference.json', root / 'price-reference.parquet'
    checkpoint = None
    if receipt_path.exists():
        prior = json.loads(receipt_path.read_text())
        if prior['date'] != DAY or not reference_path.exists() or sha(reference_path) != prior['reference']['sha256']:
            raise ValueError('existing price reference identity differs')
        if prior['status'] != 'queried':
            print(json.dumps(dict(reused=True, status=prior['status'], reference=prior['reference'])), flush=True)
            return 0 if prior['status'] == 'passed' else 2
        checkpoint = prior
    if checkpoint is None and not args.allow_single_query:
        parser.error('no certified reference exists; explicit one-query authorization is required')
    from algobench.anchors.l1_io import run_l1_query
    from snapshot.bounded_page_io import query_slot, seconds_until_page_allowed
    calendar = load_formal_dates(cfg(), start_date='2020-01-01', end_date=DAY)
    if checkpoint is None:
        query_started = time.perf_counter()
        # The durable dispatch marker prevents an interrupted query from being
        # silently sent twice under a one-query authorization.
        write(receipt_path, dict(date=DAY, status='query_dispatched', query_count=1, sql=SQL))
        with query_slot():
            while (remaining := seconds_until_page_allowed(120.)) > 0:
                time.sleep(min(60., remaining))
            raw = run_l1_query(SQL, database='l1', timeout_s=120)
        query_seconds = time.perf_counter()-query_started
        query_bytes = int(raw.memory_usage(index=True, deep=True).sum())
        if len(raw) > 50000 or query_bytes > 8*(1<<20):
            raise ValueError('single reference query exceeds 50,000 rows / 8 MiB bound')
        frame, ratio_exceptions = qualify_reference(raw, calendar)
        frame.to_parquet(reference_path, index=False, compression='zstd')
        pd.testing.assert_frame_equal(frame.reset_index(drop=True), pd.read_parquet(reference_path))
        checkpoint = dict(date=DAY, status='queried', query_count=1, query_rows=len(raw),
            query_seconds=query_seconds, query_memory_bytes=query_bytes, ratio_exceptions=ratio_exceptions,
            reference=dict(path=str(reference_path), sha256=sha(reference_path), rows=len(frame), bytes=reference_path.stat().st_size))
        write(receipt_path, checkpoint)
    else:
        frame = pd.read_parquet(reference_path)
        ratio_exceptions = checkpoint['ratio_exceptions']
    known = frame.loc[frame.band_status.eq('known')].set_index('code')
    sources, violations, checks = {}, [], {}
    for table in ('order', 'trade'):
        manifest = OLD / 'szse-input' / f'{table}-complete.json'
        sources[table] = dict(path=str(manifest), sha256=sha(manifest))
        columns = ['code', 'price'] + (['ord_type'] if table == 'order' else [])
        source = load_raw(manifest.parent, table, columns=columns)
        if table == 'order':
            types = source.ord_type.map(lambda v: v.decode() if isinstance(v, bytes) else str(v))
            source = source.loc[types.eq('L')]
        source['code'] = source.code.astype(str)
        limits = known.reindex(source.code)
        ticks = np.rint(source.price.to_numpy(float)*100).astype(np.int64)
        lo, hi = limits.limit_down.to_numpy(float), limits.limit_up.to_numpy(float)
        has_band = np.isfinite(lo) & np.isfinite(hi)
        outside = has_band & ((ticks < np.rint(lo*100)) | (ticks > np.rint(hi*100)))
        checks[table] = dict(rows=len(source), checked_rows=int(has_band.sum()), outside_rows=int(outside.sum()),
            no_certified_band_rows=int((~has_band).sum()))
        counts = source.loc[outside].groupby('code').size()
        violations.extend(dict(table=table, code=code, rows=int(count)) for code, count in counts.items())
    status = 'passed' if len(known) and not violations else 'price_band_violation' if violations else 'missing_daily_bands'
    receipt = dict(schema='visible-P-price-reference-v1', date=DAY, status=status, query_count=1,
        cache_check=dict(path='/home/wenjie/hdd-store/outputs/sirui/open5m-330-lightgbm', status='absent'),
        sql=SQL, sql_sha256=__import__('hashlib').sha256(SQL.encode()).hexdigest(),
        query_rows=checkpoint['query_rows'], query_memory_bytes=checkpoint['query_memory_bytes'], query_seconds=checkpoint['query_seconds'],
        reference=dict(path=str(reference_path), sha256=sha(reference_path), rows=len(frame), bytes=reference_path.stat().st_size),
        source_manifests=sources, price_checks=checks, violations=violations, ratio_exceptions=ratio_exceptions,
        band_status_counts=frame.band_status.value_counts().to_dict(),
        growth_risk_rule='ChiNext risk-warning stocks retain the 20 percent board band',
        code_revision=subprocess.check_output(['git','rev-parse','HEAD'], text=True).strip(),
        script_sha256=sha(__file__), wall_seconds=time.perf_counter()-started)
    write(receipt_path, receipt)
    print(json.dumps(receipt), flush=True)
    return 0 if status == 'passed' else 2


if __name__ == '__main__':
    raise SystemExit(main())
