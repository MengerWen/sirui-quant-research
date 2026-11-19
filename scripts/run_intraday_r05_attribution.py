"""Decompose price spreads for the fixed R01 B0 signal on its signed windows."""

from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from time import monotonic, process_time
from types import SimpleNamespace

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from algobench.artifact_io import ObjectPublication
from algobench.factor_candidates_batch1c import lagged_float_a_market_cap
from algobench.ml.baseline_fill_rules import BUY_FEE, SELL_FEE, select
from algobench.ml.open5m_330_evaluation import daily_rankic
from algobench.ml.szse344_comparison_metrics import paired_hac
from baseline_base_sources import schedule_inputs
from report_szse344_d19 import INDUSTRY_SHA, REFERENCE as SZ_INDUSTRY, industry_for_days, w5
from run_baseline_base_position import seal_json, verified_payload
from run_baseline_fill_rules import verify_context
from run_intraday_execution_pilot import MANIFESTS
from sse340_evaluation import bind
from sse340_model_inputs import REFERENCE as SH_INDUSTRY
import sse340_sources as sh


HORIZONS = ('morning', 'close')
WINDOWS = ('m10', 'morning', 'close')
PERCENTILES = (
    ('activity', (.8, 1.2)),
    ('volatility', (.01, .015)),
    ('liquidity', (1 / 3, 2 / 3)),
)
# Calendar boundaries come from R01. Test segments have both been inspected.
PHASES = {'all': ('2024-07-01', '2026-10-30'),
          'oof': ('2024-07-01', '2025-09-30'),
          'seen': ('2025-10-09', '2026-06-30'),
          'unseen': ('2026-07-01', '2026-10-30')}
STEPS = ('raw', 'market', 'industry', 'size')
COST_COLUMNS = tuple(f'{side}_{leg}_{field}' for side in ('long', 'short')
                     for leg in ('entry', 'exit') for field in ('price', 'fraction'))


def signed_json(path, expected):
    data, digest = ObjectPublication.for_path(path).read_json(path, with_sha256=True)
    if digest != expected:
        raise ValueError(f'SHA mismatch: {path}')
    return data


def signed_frame(record, objects, columns=None):
    path = Path(record['path'])
    length = record.get('bytes')
    maximum = 64 << 20
    if length is not None and not 0 < length <= maximum:
        raise ValueError(f'Unexpected object size: {path}, {length}')
    key = path.relative_to(Path.home() / 'hdd-store').as_posix()
    with objects.request('GET', f'/{Path.home().name}/{key}') as response:
        raw = response.read((length if length is not None else maximum) + 1)
    if (len(raw) > maximum or (length is not None and len(raw) != length)
            or sha256(raw).hexdigest() != record['sha256']):
        raise ValueError(f'Signed object differs: {path}')
    return decode_parquet(raw, columns)


def decode_parquet(raw, columns=None):
    return pq.ParquetFile(BytesIO(raw)).read(columns=columns, use_threads=False).to_pandas(
        ignore_metadata=True)


def sources(account, objects, pool, *, transferred=None, include_limits=False):
    home = Path.home() if transferred is None else Path('/home') / account
    root = home / 'hdd-store/outputs/sirui'
    read_json = signed_json if transferred is None else transferred.json

    def read_frame(record, columns=None):
        if transferred is not None:
            return transferred.frame(record, columns)
        return signed_frame(record, objects, columns)
    registry_date, model = ('2026-11-09', 'sse340') if account == 'wenjie' else ('2026-11-08', 'szse344')
    registry_raw = Path(f'reports/2026-11/{registry_date}-model-{model}-baseline-registration.json').read_bytes()
    registry = json.loads(registry_raw)
    window_path = (root / 'sse340-20261108-01a1bb92/labels/collection.json' if account == 'wenjie'
                   else root / 'szse344-quotes-v3-20261104-01a1a0ce/collection.json')
    if account == 'wenjie':
        window_sha, = [r['sha256'] for r in registry['objects'] if r['kind'] == 'label_collection']
    else:
        window_sha = registry['identity']['input_hash']
    window_data = read_json(window_path, window_sha)
    if not window_data['complete'] or len(window_data['dates']) != 683:
        raise ValueError('Incomplete B0 window collection')
    windows = {r['date']: r['artifacts']['windows'] for r in window_data['days']}
    if list(windows) != window_data['dates']:
        raise ValueError('B0 window calendar differs')
    path = root / f'{account}-csi2000-base-position-20261116-01a1e30d/prepare/manifest.json'
    prep = verified_payload(read_json(path, MANIFESTS[account]))
    signals = {Path(r['path']).stem[-7:]: r for r in prep['artifacts']
               if Path(r['path']).name.startswith(f'signals-{account}-')}
    identity = dict(model=f'{model}-baseline-v1',
                    registration_sha256=sha256(registry_raw).hexdigest(), windows_sha256=window_sha,
                    prepare_sha256=MANIFESTS[account])
    if account == 'wenjie':
        base = read_json(sh.BASE / 'manifest.json', sh.BASE_SHA)
        inc = read_json(sh.INCREMENT, sh.INCREMENT_SHA)
        records = [dict(r, path=str(sh.BASE / r['path'])) for month in base['months'].values()
                   for r in month['files'] if r['dataset'] == 'universe']
        records.extend(r for month in inc['months'].values() for r in month['artifacts']
                       if '/reference/universe/' in r['path'])
        industry_root = SH_INDUSTRY
        identity.update(l1_base=sh.BASE_SHA, l1_increment=sh.INCREMENT_SHA)
    else:
        l1 = w5.v4.sources
        records = read_json(l1.L1_ROOT / 'manifest.json', l1.L1_MANIFEST_SHA)['files']
        industry_root = SZ_INDUSTRY
        identity['l1_base'] = l1.L1_MANIFEST_SHA

    def read_l1(record):
        cols = ['date', 'code', 'close', 'prev_close', 'volume', 'circulation_a']
        if include_limits:
            cols.extend(['limit_up', 'limit_down'])
        extra = ['market'] if account == 'wangly' else []
        frame = read_frame(record, cols + extra)
        return frame.loc[frame.market.eq('szse'), cols] if extra else frame

    l1 = pd.concat(pool.map(read_l1, records), ignore_index=True)
    # Use the existing strictly lagged Shenwan snapshot contract with the native reader.
    reader = SimpleNamespace(read_json=read_json, sources=SimpleNamespace(read_frame=read_frame))
    dates, *_ = schedule_inputs()
    industry, stamps = bind(industry_for_days, REFERENCE=industry_root,
                            w5=SimpleNamespace(v4=reader))(dates)
    identity.update(industry_sha256=INDUSTRY_SHA)
    if len(dates) != 566 or list(signals) != sorted({d[:7] for d in dates}):
        raise ValueError('R01 date/month coverage differs')
    return dates, l1, industry, stamps, signals, windows, identity


def prior_controls(l1, calendar):
    l1['date'] = l1.date.astype(str).str[:10]
    for column in ('close', 'prev_close', 'volume', 'circulation_a'):
        l1[column] = pd.to_numeric(l1[column], errors='coerce')
    wide = l1.set_index(['date', 'code'], verify_integrity=True).unstack('code').reindex(calendar)
    close, previous, volume = (wide[c] for c in ('close', 'prev_close', 'volume'))
    size = lagged_float_a_market_cap(wide)
    returns = (close / previous - 1).where(close.gt(0) & previous.gt(0) & volume.gt(0))
    market = returns.mean(axis=1)
    market_broadcast = pd.DataFrame(np.broadcast_to(market.to_numpy()[:, None], returns.shape),
                                    index=returns.index, columns=returns.columns)
    paired_market = market_broadcast.where(returns.notna())
    covariance = returns.rolling(60, min_periods=40).cov(paired_market)
    variance = paired_market.rolling(60, min_periods=40).var()
    beta = (covariance / variance.where(variance.gt(0))).shift(1)
    turnover = (close * volume).where(close.gt(0) & volume.ge(0))
    activity = turnover.sum(axis=1, min_count=1)
    activity = activity.shift(1) / activity.shift(2).rolling(20, min_periods=15).median()
    volatility = market.shift(1).rolling(20, min_periods=15).std()
    liquidity = turnover.shift(1).rolling(20, min_periods=15).median()
    return size, beta, liquidity, activity, volatility


def tail_members(frame):
    frame = frame.sort_index()
    score = frame.score.to_numpy()
    if not np.isfinite(score).all():
        raise ValueError('Missing frozen B0 score')
    tail = np.zeros(len(score), dtype=np.int8)
    eligible = np.ones(len(score), dtype=bool)
    tail[select(score, eligible, .05, side='long')] = 1
    tail[select(score, eligible, .05, side='short')] = -1
    return pd.Series(tail, index=frame.index, name='tail')


def spread(values, tail):
    return float(values[tail.eq(1)].mean() - values[tail.eq(-1)].mean())


def adjusted(panel, reference):
    market = panel['raw'] - panel.beta * reference
    industry = market - market.groupby(panel.industry).transform('mean')
    size = np.log(panel.cap)
    size -= size.groupby(panel.industry).transform('mean')
    norm = float(size @ size)
    residual = industry - size * (float(size @ industry) / norm if norm > 0 else 0.)
    return panel.assign(market=market, industry_adjusted=industry, size=residual)


def bucket(value, limits):
    if not np.isfinite(value):
        return 'missing'
    return ('low', 'mid', 'high')[int(np.searchsorted(limits, value, side='right'))]


def price_columns(frame, entry, exit_, native):
    if not native:
        frame = frame.assign(long_entry_price=entry.ask_mean, short_entry_price=entry.bid_mean,
                             long_exit_price=exit_.bid_mean, short_exit_price=exit_.ask_mean)
        for side in ('long', 'short'):
            for leg, quotes, book in (('entry', entry, 'ask' if side == 'long' else 'bid'),
                                      ('exit', exit_, 'bid' if side == 'long' else 'ask')):
                seconds = quotes.window_seconds
                frame[f'{side}_{leg}_fraction'] = (
                    1 - (quotes[f'no_{book}_seconds'] + quotes.uncovered_seconds) / seconds).clip(0, 1)
    cost_inputs = frame[list(COST_COLUMNS)]
    valid = (cost_inputs.gt(0) & np.isfinite(cost_inputs)).all(axis=1)
    long_ratio = frame.long_exit_price / frame.long_entry_price
    short_ratio = frame.short_exit_price / frame.short_entry_price
    gross = pd.Series(np.where(frame['tail'].eq(1), long_ratio - 1, 1 - short_ratio), index=frame.index)
    fee = np.where(frame['tail'].eq(1), BUY_FEE + SELL_FEE * long_ratio, SELL_FEE + BUY_FEE * short_ratio)
    return frame.assign(quoted=valid, gross=gross.where(valid), net=(gross - fee).where(valid))


def metrics(panel, eligible):
    n = len(panel)
    counts = panel['tail'].value_counts()
    result = dict(candidates=eligible, common=n, top=int(counts.get(1, 0)), bottom=int(counts.get(-1, 0)))
    cols = ('raw', 'market', 'industry_adjusted', 'size')
    if not result['top'] or not result['bottom']:
        return result
    for name, col in zip(STEPS, cols, strict=True):
        result[name] = 10_000 * spread(panel[col], panel['tail'])
        if n >= 3 and panel[col].nunique() > 1 and panel.score.nunique() > 1:
            ic, _ = daily_rankic(panel.score, panel[col])
            if np.isfinite(ic):
                result[f'ic_{name}'] = ic
    tails = panel.loc[panel['tail'].ne(0)]
    result['volume_pairs'] = int(tails.volume.notna().sum())
    if result['volume_pairs']:
        result['exit_volume_shares'] = float(tails.volume.sum())
    traded = tails.loc[tails.quoted]
    result['quoted_top'] = int(traded['tail'].eq(1).sum())
    result['quoted_bottom'] = int(traded['tail'].eq(-1).sum())
    if result['quoted_top'] and result['quoted_bottom']:
        for col in ('gross', 'net'):
            result[col] = 10_000 * sum(traded.groupby('tail')[col].mean())
        result['raw_quoted'] = 10_000 * spread(traded.raw, traded['tail'])
    return result


def evaluate_window(day, horizon, window, frame, quotes, controls, industry):
    size, beta, liquidity, activity, volatility = controls
    entry, exit_ = (quotes.xs(win, level='window') for win in ('entry', window))
    market_return = (exit_.mid_mean / entry.mid_mean - 1).where(
        exit_.mid_mean.gt(0) & entry.mid_mean.gt(0)).replace([np.inf, -np.inf], np.nan).dropna()
    frame = frame.assign(tail=tail_members(frame), raw=market_return, volume=exit_.window_volume,
                         cap=size.loc[day], beta=beta.loc[day], industry=industry)
    pct = liquidity.loc[day].reindex(frame.index).rank(pct=True)
    frame['liquidity'] = pct.map(lambda x: bucket(x, PERCENTILES[2][1]))
    frame = price_columns(frame, entry, exit_, native=window == horizon)
    available = frame[['raw', 'cap', 'beta', 'industry']].notna()
    common = frame.loc[available.all(axis=1)]
    result = dict(date=day, horizon=horizon, window=window, benchmark_stocks=len(market_return),
                  missing={c: int((~available[c]).sum()) for c in available},
                  frozen_top=int(frame['tail'].eq(1).sum()), frozen_bottom=int(frame['tail'].eq(-1).sum()),
                  activity=bucket(activity[day], PERCENTILES[0][1]),
                  volatility=bucket(volatility[day], PERCENTILES[1][1]))
    common = adjusted(common, market_return.mean())
    result['all'] = metrics(common, len(frame))
    result['liquidity'] = {state: metrics(common.loc[common.liquidity.eq(state)], int(frame.liquidity.eq(state).sum()))
                           for state in ('low', 'mid', 'high', 'missing')}
    return result


def summarize(rows, dates):
    result = []
    for horizon in HORIZONS:
        for window in WINDOWS:
            data = {r['date']: r for r in rows if (r['horizon'], r['window']) == (horizon, window)}
            for phase, (start, end) in PHASES.items():
                keys = [day for day in dates if start <= day <= end]
                groups = [('all', 'all')] + [(axis, state) for axis, _ in PERCENTILES
                          for state in ('low', 'mid', 'high', 'missing')] if phase == 'all' else [('all', 'all')]
                for axis, state in groups:
                    days = [data[day] for day in keys]
                    figures = [r['liquidity'][state] if axis == 'liquidity' else
                               r['all'] if axis == 'all' or r[axis] == state else {} for r in days]
                    totals = {c: sum(r.get(c, 0) for r in figures)
                              for c in ('candidates', 'common', 'top', 'bottom', 'volume_pairs',
                                        'exit_volume_shares', 'quoted_top', 'quoted_bottom')}
                    if not totals['candidates'] and axis != 'all':
                        continue
                    fields = (*STEPS, *(f'ic_{s}' for s in STEPS), 'raw_quoted', 'gross', 'net')
                    arrays = {c: np.array([r.get(c, np.nan) for r in figures]) for c in fields}
                    pairs = [('raw', 'market'), ('market', 'industry'), ('industry', 'size'), ('raw', 'size'),
                             ('raw_quoted', 'gross'), ('gross', 'net')]
                    comparisons = {f'{b}-{a}': interval(arrays[a], arrays[b]) for a, b in pairs}
                    means = {c: interval(np.zeros(len(keys)), values) for c, values in arrays.items()}
                    result.append(dict(horizon=horizon, window=window, phase=phase, axis=axis, state=state,
                                       totals=totals, means=means, differences=comparisons))
    return result


def interval(left, right):
    receipt = paired_hac(left, right)
    for row in receipt['lags'].values():
        margin = 1.96 * row['se']
        row['ci95'] = [receipt['mean'] - margin, receipt['mean'] + margin]
    return receipt


def read_signed_checkpoint(path, identity):
    objects = ObjectPublication.for_path(path)
    item = objects.read_json(path, optional=True, with_sha256=True)
    if item is None:
        return None
    document, checksum = item
    value = verified_payload(document)
    if value['identity'] != identity:
        raise ValueError(f'Checkpoint identity differs: {path}')
    return value, dict(path=str(path), sha256=checksum, bytes=objects.object_size(path))


def run(args):
    account, control, output, objects, scope = verify_context(
        args, run_name='intraday-r05', output_limit=32 << 20)
    control.mkdir(exist_ok=True)
    started, cpu = monotonic(), process_time()
    with ThreadPoolExecutor(max_workers=8) as pool:
        dates, l1, industry, stamps, signals, windows, source = sources(account, objects, pool)
        identity = dict(revision=args.revision, source=source, schema='intraday-r05-attribution-v1')
        calendar = sorted(l1.date.astype(str).str[:10].unique())
        controls = prior_controls(l1, calendar)
        rows, receipts, reused = [], [], []
        for month, record in signals.items():
            keys = [d for d in dates if d.startswith(month)]
            month_path = output / 'attribution' / f'{month}.json'
            old = read_signed_checkpoint(month_path, identity)
            if old is not None:
                checkpoint, receipt = old
                if checkpoint['dates'] != keys or len(checkpoint['rows']) != len(keys) * 6:
                    raise ValueError(f'Checkpoint coverage differs: {month}')
                rows.extend(checkpoint['rows'])
                receipts.append(receipt)
                reused.append(month)
                print(f'{account} {month} reused', flush=True)
                continue
            frozen = signed_frame(record, objects).set_index(
                ['date', 'horizon', 'code'], verify_integrity=True).sort_index()
            if set(frozen.index.unique('date')) != set(keys):
                raise ValueError(f'Frozen signal dates differ: {month}')

            def day_rows(day):
                quotes = signed_frame(windows[day], objects).set_index(['window', 'code'], verify_integrity=True)
                if set(quotes.index.unique('window')) != {'entry', *WINDOWS}:
                    raise ValueError(f'Signed quote windows differ: {day}')
                return [evaluate_window(day, h, w, frozen.loc[(day, h)], quotes, controls, industry[day])
                        for h in HORIZONS for w in WINDOWS]

            tic, cpu0 = monotonic(), process_time()
            part = [row for day in pool.map(day_rows, keys) for row in day]
            payload = dict(identity=identity, dates=keys, rows=part, signal=record,
                           windows={d: windows[d]['sha256'] for d in keys},
                           industry_snapshots={d: stamps[d] for d in keys})
            receipts.append(seal_json(control / 'month.json', month_path, payload, objects))
            rows.extend(part)
            print(f'{account} {month} {len(keys)} days {monotonic()-tic:.2f}s / {process_time()-cpu0:.2f} CPU-s',
                  flush=True)
        if len(rows) != 566 * 6:
            raise ValueError('Expected two scores on three holding windows for each R01 day')
        report = dict(identity=identity, scope=scope, rows=len(rows), month_artifacts=receipts,
                      reused_months=reused,
                      wall_seconds=monotonic()-started, cpu_seconds=process_time()-cpu,
                      summary=summarize(rows, dates))
        target = output / 'attribution' / 'summary.json'
        old = read_signed_checkpoint(target, identity)
        if old is None:
            summary = seal_json(control / 'summary.json', target, report, objects)
        else:
            saved, summary = old
            if (saved.get('month_artifacts', saved.get('new_months')) != receipts
                    or saved['summary'] != report['summary'] or saved['rows'] != len(rows)):
                raise ValueError('Resumed attribution differs from its signed index')
        print(summary, flush=True)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', required=True, type=Path)
    run(parser.parse_args())
