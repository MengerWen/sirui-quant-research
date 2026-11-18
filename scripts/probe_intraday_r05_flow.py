"""Bounded R05 trade-side and quote continuation diagnostics on frozen B0 tails."""

from argparse import ArgumentParser
from collections import Counter
from pathlib import Path
from time import monotonic, process_time

import _bootstrap
import numpy as np
import pandas as pd

from algobench.ml.szse344_quotes import SNAPSHOT_COLUMNS, normalize_quotes
from baseline_fill_inputs import query
from run_baseline_base_position import previous_checkpoint, seal_json, verified_payload
from run_baseline_fill_rules import verify_context
from run_intraday_execution_pilot import MANIFESTS
from run_intraday_r05_attribution import HORIZONS, read_signed_checkpoint, signed_frame, signed_json, tail_members
from snapshot.io import DataTimeInterval
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code


DAYS = ('2024-07-01', '2025-09-30', '2026-06-30', '2026-07-13')
CLOCKS = ('09:34:00', '09:35:00', '09:36:00', '09:40:00', '09:45:00', '09:50:00')
LATE_MARK = '10:30:00'
TRADE_COLUMNS = ('code', 'data_time', 'received_time', 'side', 'qty', 'channel_no', 'seq', 'bid_id', 'ask_id')


def trade_bins(raw, clocks, audit):
    data = raw.data_time
    if (data.isna().any() or not ((clocks[0] <= data) & (data < clocks[-1])).all()
            or raw.duplicated(['channel_no', 'seq']).any() or not raw.qty.gt(0).all()):
        raise ValueError('Invalid trade time, key or volume')
    side = raw.side.astype('string').str.strip().str.upper().fillna('<NULL>')
    lag = (raw.received_time - data).dt.total_seconds()
    audit['side_values'].update(side.value_counts().to_dict())
    audit['received_missing'] += int(lag.isna().sum())
    audit['received_before_event'] += int(lag.lt(0).sum())
    audit['received_equal_event'] += int(lag.eq(0).sum())
    audit['received_later_1s'] += int(lag.gt(1).sum())
    audit['received_later_60s'] += int(lag.gt(60).sum())
    audit['event_10ms_grid'] += int((data.astype('int64') % 10_000_000 == 0).sum())
    audit['ref_missing_or_equal'] += int((~raw.bid_id.gt(0) | ~raw.ask_id.gt(0)
                                          | raw.bid_id.eq(raw.ask_id)).sum())
    column = side.where(side.isin(['B', 'S']), 'unknown').rename('side_class')
    bin_ix = pd.cut(data, clocks, right=False, labels=False).rename('bin')
    return raw.qty.groupby([bin_ix, column]).agg(['size', 'sum']).unstack(fill_value=0)


def quote_marks(day, code, raw, clocks):
    if raw.empty:
        return [None] * len(clocks)
    quotes = normalize_quotes(raw, day=day, codes=[code])
    end = quotes.source_event_time.to_numpy(dtype='datetime64[ns]')
    marks = []
    for clock in clocks:
        i = end.searchsorted(clock.to_datetime64(), side='left') - 1
        if i < 0 or clock - quotes.source_event_time.iloc[i] > pd.Timedelta(seconds=9):
            marks.append(None)
            continue
        q = quotes.iloc[i]
        marks.append(float((q.bid_price_1 + q.ask_price_1) / 2)
                     if 0 < q.bid_price_1 <= q.ask_price_1 and min(q.bid_qty_1, q.ask_qty_1) > 0 else None)
    return marks


def sum_bin(codes, values, quotes, bin_ix, base=1):
    counts, balances, known_balances, moves, cumulative = Counter(), [], [], [], []
    for code, sign in codes.items():
        row = values.get(code, {}).get(bin_ix, {})
        quantities = {}
        for name, col in (('same', 'B' if sign == 1 else 'S'),
                          ('opposite', 'S' if sign == 1 else 'B'), ('unknown', 'unknown')):
            quantities[name] = int(row.get(('sum', col), 0))
            counts[f'{name}_prints'] += int(row.get(('size', col), 0))
            counts[f'{name}_shares'] += quantities[name]
        known = quantities['same'] + quantities['opposite']
        total = known + quantities['unknown']
        if total:
            difference = quantities['same'] - quantities['opposite']
            balances.append(difference / total)
            if known:
                known_balances.append(difference / known)
        marks = quotes[code]
        start, end, origin = marks[bin_ix], marks[bin_ix + 1], marks[base]
        if start is not None and end is not None:
            moves.append(sign * (end / start - 1) * 1e4)
        if bin_ix >= base and origin is not None and end is not None:
            cumulative.append(sign * (end / origin - 1) * 1e4)

    def mean(items):
        return float(np.mean(items)) if items else None

    return dict(stocks=len(codes), flow_stocks=len(balances), known_flow_stocks=len(known_balances),
                quote_stocks=len(moves), cumulative_stocks=len(cumulative), **counts,
                signed_share_all=mean(balances), signed_share_known=mean(known_balances),
                signed_mid_bp=mean(moves), cumulative_signed_mid_bp=mean(cumulative))


def early_flow_later_quote(tails, tape, quotes):
    observations = []
    for code, sign in tails.items():
        by_minute = tape.get(code, {})
        first, last = quotes[code][3], quotes[code][5]
        if first is None or last is None:
            continue
        totals = {side: sum(by_minute.get(b, {}).get(('sum', side), 0) for b in (1, 2))
                  for side in ('B', 'S', 'unknown')}
        known = totals['B'] + totals['S']
        if not known or totals['unknown']:
            continue
        observations.append((sign, sign*(totals['B'] - totals['S'])/known, sign*(last/first - 1)))
    sample = pd.DataFrame(observations, columns=['tail', 'early_flow', 'later_mid'])
    if len(sample) < 3:
        return dict(n=len(sample), within_tail_corr=None)
    values = sample[['early_flow', 'later_mid']] - sample.groupby('tail')[['early_flow', 'later_mid']].transform('mean')
    corr = values.early_flow.corr(values.later_mid) if values.nunique().gt(1).all() else np.nan
    return dict(n=len(sample), within_tail_corr=float(corr) if np.isfinite(corr) else None)


def run_day(day, frame):
    membership = {}
    for horizon in HORIZONS:
        group = frame.loc[frame.horizon.eq(horizon)].set_index('code', verify_integrity=True)
        tails = tail_members(group)
        membership[horizon] = tails[tails.ne(0)]
    codes = sorted(set().union(*(tail.index for tail in membership.values())))
    clocks = [pd.Timestamp(f'{day} {clock}') for clock in (*CLOCKS, LATE_MARK)]
    opening, ending = clocks[0], clocks[-2]
    stats, audit, tape = Counter(), Counter(), {}
    audit['side_values'] = Counter()
    plan = QueryPlan.for_research(day, codes, tables=('trade',),
        columns_by_table={'trade': TRADE_COLUMNS},
        data_time_intervals_by_table={'trade': (DataTimeInterval(str(opening), str(ending)),)},
        code_range_page_size=24, adaptive_page_size=False)

    def telemetry(read):
        stats.update(trade_sql=read.query_count, trade_rows=read.read_rows, trade_bytes=read.bytes_read)

    for stock in iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=telemetry):
        if not stock.trade.empty:
            tape[stock.code] = trade_bins(stock.trade, clocks[:-1], audit).to_dict(orient='index')
    base = pd.Timestamp(day)
    spans = [((opening - base).value - 9_000_000_000, (ending - base).value),
             ((clocks[-1] - base).value - 9_000_000_000, (clocks[-1] - base).value)]
    raw_quotes = dict(query(day, codes, spans, stats, columns=SNAPSHOT_COLUMNS))
    quotes = {code: quote_marks(day, code, raw_quotes.pop(code, pd.DataFrame()), clocks) for code in codes}
    result = []
    for horizon, tails in membership.items():
        # Hold the panel fixed across bins for the joint flow/quote comparison.
        post = range(1, len(CLOCKS) - 1)
        common = tails.loc[[c for c in tails.index if all(
            j in tape.get(c, {}) and quotes[c][j] is not None and quotes[c][j+1] is not None for j in post)]]
        for label, take in (('observed', tails), ('paired', common)):
            bins = [dict(start=CLOCKS[j], end=CLOCKS[j+1], **sum_bin(take, tape, quotes, j))
                    for j in range(len(CLOCKS)-1)]
            late = [int(sign) * (quotes[code][-1] / quotes[code][1] - 1) * 1e4 for code, sign in take.items()
                    if quotes[code][-1] is not None and quotes[code][1] is not None]
            result.append(dict(horizon=horizon, panel=label, bins=bins, late_n=len(late),
                               late_signed_mid_bp=float(np.mean(late)) if late else None,
                               lead_lag=early_flow_later_quote(take, tape, quotes)))
    return dict(audit=dict(audit), query=dict(stats), unique_targets=len(codes), trades_stocks=len(tape), rows=result)


def run(args):
    account, control, output, objects, scope = verify_context(
        args, run_name='intraday-r05', output_limit=32 << 20)
    root = Path.home() / 'hdd-store/outputs/sirui'
    prepare_path = root / f'{account}-csi2000-base-position-20261116-01a1e30d/prepare/manifest.json'
    prepared = verified_payload(signed_json(prepare_path, MANIFESTS[account]))
    identity = dict(schema='intraday-r05-flow-v1', revision=args.revision, prepare_sha256=MANIFESTS[account])
    results = []
    started, cpu = monotonic(), process_time()
    for day in DAYS:
        previous = previous_checkpoint(output, 'flow', day, identity)
        if previous is not None:
            results.append(previous)
            continue
        name = f'signals-{account}-{day[:7]}.parquet'
        record, = [r for r in prepared['artifacts'] if Path(r['path']).name == name]
        frozen = signed_frame(record, objects, ['code', 'date', 'horizon', 'score'])
        day_frame = frozen.loc[frozen.date.eq(day)]
        if set(day_frame.horizon) != set(HORIZONS):
            raise ValueError(f'Missing frozen signals: {day}')
        tic = monotonic()
        payload = dict(date=day, identity=identity, signal=record, **run_day(day, day_frame))
        payload['wall_seconds'] = monotonic() - tic
        seal_json(control / 'flow-day.json', output / 'flow' / f'{day}.json', payload, objects)
        print(f'{account} {day} {payload["wall_seconds"]:.2f}s', flush=True)
        results.append(payload)
    value = dict(identity=identity, scope=scope, wall_seconds=monotonic()-started,
                 cpu_seconds=process_time()-cpu, days=results)
    target = output / 'flow' / 'summary.json'
    old = read_signed_checkpoint(target, identity)
    if old is None:
        receipt = seal_json(control / 'flow-summary.json', target, value, objects)
    else:
        saved, receipt = old
        if saved['days'] != results:
            raise ValueError('Resumed flow differs from its signed index')
    print(receipt, flush=True)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', required=True, type=Path)
    run(parser.parse_args())
