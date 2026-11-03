"""Check exact trade prefixes against the signed 20 stock-day minute samples."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time

import run_factor_candidates_batch1a as base
import factor_candidates_round10_support as admission
from prepare_szse344_model_inputs import SealedImport
from run_factor_candidates_round8 import native_readback
from algobench.anchors.rqdata_fetch import _sha256_file
from algobench.durable_control import durable_json
from sirui_trading_window import BEIJING
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq


class SignedMinutes(SealedImport):
    """Reuse sealed identities while keeping reads within this task's hot root."""

    def __init__(self, name, hot):
        super().__init__(name)
        self.hot = Path(hot)
        self.hot.mkdir(parents=True, exist_ok=True)

    def frame(self, relative, *, columns=None, codes=None):
        row = self.record(relative)
        with TemporaryDirectory(prefix='read-', dir=self.hot) as directory:
            local = Path(directory) / 'part.parquet'
            self.publication.stage_verified(Path(row['path']), local,
                expected_sha256=row['sha256'], maximum_bytes=64 * 1024**2)
            filters = [('rq_code', 'in', list(codes))] if codes is not None else None
            frame = pq.read_table(local, columns=columns, filters=filters,
                                  use_threads=False).to_pandas()
            frame.attrs['source_columns'] = pq.ParquetFile(local).schema_arrow.names
            return frame


def sample_days():
    prior = json.loads((base.REPO / 'research/factor-candidates/reviews/2026-11-02-round6-checks.json').read_text(encoding='utf-8'))
    samples = {(r['date'], r['code']) for r in prior['minute_read']['records']}
    assert len(samples) == 8
    calendar = json.loads((base.REPO / 'research/factor-candidates/reviews/2026-11-02-round7-checks.json').read_text(encoding='utf-8'))['B3']['calendar']
    for lower in ('2024-03-15', '2025-03-15', '2026-09-15'):
        day = next(d for d in calendar if d >= lower)
        samples.update((day, code) for code in ('000001', '300750', '600519', '688981'))
    assert len(samples) == 20
    return sorted(samples)


def ordered_trades(frame):
    f = frame.copy()
    f['data_time'] = pd.to_datetime(f.data_time, format='ISO8601')
    for column in ('seq', 'channel_no', 'qty'):
        values = pd.to_numeric(f[column], errors='raise')
        if values.isna().any() or not np.equal(values, np.floor(values)).all():
            raise ValueError('trade integer contract differs: ' + column)
        f[column] = values.astype('int64')
    f['price'] = pd.to_numeric(f.price, errors='raise').astype(float)
    if (f.qty.le(0).any() or f.price.le(0).any() or f.price.isna().any()
            or f.duplicated(['channel_no', 'seq']).any() or f.channel_no.nunique() != 1):
        raise ValueError('invalid trade quantity, price, or native sequence')
    return f.sort_values(['data_time', 'seq'], kind='stable').reset_index(drop=True)


def boundary_detail(f, boundary):
    columns = ['data_time', 'seq', 'channel_no', 'price', 'qty']
    before = f.loc[f.data_time.lt(boundary), columns].tail(5)
    after = f.loc[f.data_time.ge(boundary), columns].head(5)
    return json.loads(pd.concat([before, after]).to_json(orient='records', date_format='iso'))


def prefix_check(trades, minutes, day, *, price_check=False):
    f = ordered_trades(trades)
    m = minutes.sort_values('timestamp').reset_index(drop=True).copy()
    m['timestamp'] = pd.to_datetime(m.timestamp, format='ISO8601')
    expected = list(pd.date_range(day+' 09:31', day+' 11:30', freq='min')) + list(pd.date_range(day+' 13:01', day+' 15:00', freq='min'))
    if m.timestamp.tolist() != expected or m.volume.isna().any() or m.volume.lt(0).any():
        raise ValueError('signed minute 240-bar or volume contract differs')
    if not np.equal(m.volume, np.floor(m.volume)).all():
        raise ValueError('minute volume must be exact integer shares')
    cumulative = f.qty.cumsum().to_numpy()
    total = 0
    checks = []
    for r in m.itertuples(index=False):
        total += int(r.volume)
        position = int(np.searchsorted(cumulative, total, side='left'))
        matched = total == 0 or (position < len(f) and cumulative[position] == total)
        last = f.iloc[position] if matched and total else None
        before = last is None or last.data_time < r.timestamp
        same_price = not r.volume or (last is not None and float(r.close) == last.price)
        result = dict(boundary=r.timestamp.strftime('%H:%M'), volume=int(r.volume), close=float(r.close),
                      cumulative_volume=total, prefix_match=bool(matched), before_boundary=bool(before),
                      close_match=bool(same_price), passed=bool(matched and before and same_price))
        if last is not None:
            result['last_trade'] = dict(time=str(last.data_time), seq=int(last.seq), price=float(last.price))
        if not result['passed']:
            result['boundary_trades'] = boundary_detail(f, r.timestamp)
        checks.append(result)
    lookup = {r['boundary']: r for r in checks}
    prices = None
    if price_check:
        selected = lookup['14:58'] if lookup['14:58']['volume'] else lookup['14:57']
        continuous = f.loc[f.data_time.ge(pd.Timestamp(day+' 13:00')) & f.data_time.lt(pd.Timestamp(day+' 14:57'))]
        if continuous.empty:
            raise ValueError('authorized sample lacks final continuous-auction trade')
        last = continuous.iloc[-1]
        prices = dict(minute='14:58' if lookup['14:58']['volume'] else '14:57',
                      actual=selected['close'], expected=float(last.price), passed=bool(selected['close'] == last.price),
                      final_trade=dict(time=str(last.data_time), seq=int(last.seq), price=float(last.price)))
        if not prices['passed']:
            prices['boundary_trades'] = boundary_detail(f, pd.Timestamp(day+' 14:57'))
    return dict(checks=checks, price_check=prices, trade_rows=len(f),
                all_day_passed=sum(r['passed'] for r in checks), all_day_total=240)


def decision(results):
    early = [c for r in results for c in r['decisive'] if c['boundary'] <= '09:35']
    late = [c for r in results for c in r['decisive'] if c['boundary'] > '09:35']
    price = [r['price_check'] for r in results if r['price_check'] is not None]
    return dict(early_passed=all(c['passed'] for c in early),
                late_passed=all(c['passed'] for c in late), price_passed=all(c['passed'] for c in price),
                defer_current_day_minutes=not all(c['passed'] for c in early),
                defer_previous_close=not all(c['passed'] for c in late) or not all(c['passed'] for c in price))


def run(args):
    from snapshot.query_plan import QueryPlan
    from snapshot.io import StreamMetrics, load_table_code_range
    from snapshot.account_sql import account_sql_limit
    proof = admission.require_admission(args.root, args.revision, 4)
    started = datetime.now(BEIJING).isoformat()
    wall, cpu = time.perf_counter(), time.process_time()
    full, prior = SignedMinutes('full', args.hot), SignedMinutes('prior', args.hot)
    index = full.json('coverage_index.json')
    coverage = {Path(r['path']).stem: r for r in index['files']}
    base_eight = {(d, c) for d in ('2026-06-29', '2026-06-30') for c in ('000001', '000002', '600000', '600519')}
    mismatch_four = {('2026-06-29', '000001'), ('2026-06-29', '600519'), ('2026-06-30', '000001'), ('2026-06-30', '000002')}
    results, telemetry, sources = [], [], {}
    for day, code in sample_days():
        admission.identity(args.revision)
        rq = code + ('.XSHG' if code.startswith('6') else '.XSHE')
        if coverage[day]['sha256'] != full.record(coverage[day]['path'])['sha256']:
            raise ValueError('coverage-index content identity differs')
        cov = full.frame(coverage[day]['path'], codes=[rq])
        if len(cov) != 1 or cov.iloc[0].status not in ('prior', 'returned'):
            raise ValueError('sample has no unique signed coverage')
        row = cov.iloc[0]
        source = prior if row.run_id == prior.root.name else full
        if row.run_id != source.root.name:
            raise ValueError('unsupported coverage source')
        minutes = source.frame(row.path, columns=['rq_code', 'timestamp', 'volume', 'close'], codes=[rq])
        sources[str(source.root / row.path)] = source.record(row.path)
        metrics = StreamMetrics()
        plan = QueryPlan.for_research(day, [code], tables=('trade',),
            columns_by_table={'trade': ('code', 'data_time', 'qty', 'price', 'seq', 'channel_no')})
        parts = load_table_code_range(plan.code_range_spec('trade', [code]), arrow_threads=4, metrics=metrics)
        trades = pd.concat(parts.values(), ignore_index=True)
        checked = prefix_check(trades, minutes, day, price_check=(day, code) in base_eight)
        decisive = {'09:31', '09:32', '09:33', '09:34', '09:35', '14:58', '14:59'}
        if (day, code) in mismatch_four:
            decisive.update(['14:56', '14:57'])
        all_checks = checked.pop('checks')
        selected = [dict(c, passed=c['passed'] and (c['volume'] == 0 if c['boundary'] == '14:59' else True))
                    for c in all_checks if c['boundary'] in decisive]
        # Diagnostic failures retain only the bounded neighboring trades.
        checked.update(date=day, code=code, decisive=selected,
                       diagnostic_failures=[c for c in all_checks if not c['passed']])
        results.append(checked)
        telemetry.append(dict(date=day, code=code, **asdict(metrics)))
        print(json.dumps(dict(stage='prefix', date=day, code=code, passed=all(c['passed'] for c in selected))), flush=True)
    result = dict(samples=results, decision=decision(results), telemetry=telemetry,
                  queries=sum(r['query_count'] for r in telemetry), sources=list(sources.values()),
                  full_import=full.identity, prior_import=prior.identity, account_shared_sql_limit=account_sql_limit(),
                  raw_rows_persisted=0, new_rq_downloads=0)
    receipt = dict(account='wangly', revision=args.revision, start=started, end=datetime.now(BEIJING).isoformat(),
                   wall_seconds=time.perf_counter()-wall, cpu_seconds=time.process_time()-cpu,
                   admission=proof, result=result)
    path = args.root / 'result.json'
    durable_json(path, receipt)
    native_readback(args.root, [dict(path=str(path), sha256=_sha256_file(path))])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage', choices=['preflight', 'run'])
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--hot', type=Path, required=True)
    p.add_argument('--revision', required=True)
    args = p.parse_args()
    pa.set_cpu_count(4)
    pa.set_io_thread_count(1)
    if args.stage == 'preflight':
        admission.preflight(args.root, args.revision, 4)
    else:
        run(args)


if __name__ == '__main__':
    main()
