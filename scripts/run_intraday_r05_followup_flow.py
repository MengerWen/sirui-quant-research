"""Test event-time order flow on development dates frozen before reading trades."""
from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from time import monotonic, process_time

import _bootstrap
import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

from algobench.ml.baseline_fill_rules import BUY_FEE, MINUTE, SECOND, SELL_FEE
from baseline_fill_inputs import query
from intraday_execution_scenarios import COLUMNS, MAX_GAP, Target, normalize, reference_prices, tape_buckets
from probe_intraday_r05_flow import DAYS, TRADE_COLUMNS, quote_marks, trade_bins
from r05_followup_inputs import TransferredShanghai
from run_baseline_base_position import emit, seal_json
from run_baseline_fill_rules import verify_context
from run_intraday_r05_attribution import (
    HORIZONS, PHASES, interval, prior_controls, read_signed_checkpoint, signed_frame, sources, tail_members,
)
from run_intraday_r05_followup_prices import bands, positive
from snapshot.io import DataTimeInterval
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code


CLOCKS = ('09:34:00', '09:35:00', '09:36:00', '09:40:00', '09:45:00', '09:50:00', '10:30:00')
SHORT_EXITS = {'m10': 4, 'm15': 5, 'm55': 6}
PAGE_SIZE = 8


def sample_dates(dates, activity):
    left, right = PHASES['oof']
    population = activity.reindex([d for d in dates if left <= d <= right])
    selected = []
    for month, values in population.groupby(population.index.str[:7]):
        values = values.dropna().sort_values(kind='stable')
        if len(values) < 4:
            raise ValueError(f'Insufficient prior activity in {month}')
        low, high = values.iloc[:len(values)//2], values.iloc[len(values)//2:]
        for label, support in (('low', low), ('high', high)):
            day = min(support.index, key=lambda d: sha256(f'r05-followup-20261119/{d}'.encode()).digest())
            selected.append(dict(date=day, month=month, stratum=label, activity=float(support[day]),
                                 population_days=len(support)))
    if not 24 <= len(selected) <= 36:
        raise ValueError('The Development stratification does not cover the specified sample size')
    return sorted(selected, key=lambda row: row['date'])


def matched_tails(frozen, industry, size, liquidity):
    frame = frozen.assign(tail=tail_members(frozen), band=bands(frozen), industry=industry,
                          cap=size, liquidity=liquidity).sort_index()
    usable = positive(frame.cap) & positive(frame.liquidity)
    frame['match'] = None
    frame['distance'] = np.nan
    for _, group in frame.loc[usable].groupby('industry'):
        middle = group.loc[group.band.eq(5)]
        tails = group.loc[group['tail'].ne(0)]
        if middle.empty or tails.empty:
            continue
        fields = ['cap', 'liquidity']
        scale = np.log(middle[fields]).std(ddof=0).replace(0, 1)
        tree = cKDTree(np.log(middle[fields]) / scale)
        distance, index = tree.query(np.log(tails[fields]) / scale)
        frame.loc[tails.index, 'match'] = middle.index[index]
        frame.loc[tails.index, 'distance'] = distance
    return frame.loc[frame['tail'].ne(0), ['tail', 'industry', 'match', 'distance']]


def trades(day, codes, clocks, *, page_size=PAGE_SIZE):
    plan = QueryPlan.for_research(day, codes, tables=('trade',),
        columns_by_table={'trade': TRADE_COLUMNS},
        data_time_intervals_by_table={'trade': (DataTimeInterval(str(clocks[0]), str(clocks[5])),)},
        code_range_page_size=page_size, adaptive_page_size=False)
    audit = Counter()
    audit['side_values'] = Counter()
    observed, measurement = {}, {}
    started = monotonic()
    reduction = 0.

    def telemetry(row):
        raw = asdict(row)
        keys = ('query_count', 'read_rows', 'retained_rows', 'discarded_rows', 'bytes_read',
                'sql_lock_wait_seconds', 'drain_seconds', 'parse_seconds', 'grouping_seconds',
                'elapsed_seconds', 'max_completed_query_rows', 'max_completed_query_bytes')
        measurement.update({k: raw[k] for k in keys})

    for stock in iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=telemetry):
        tic = monotonic()
        if not stock.trade.empty:
            observed[stock.code] = trade_bins(stock.trade, clocks[:6], audit).to_dict(orient='index')
        reduction += monotonic() - tic
    if measurement['read_rows']:
        measurement['estimated_target_bytes'] = round(
            measurement['retained_rows'] / measurement['read_rows'] * measurement['bytes_read'])
        measurement['estimated_non_target_bytes'] = measurement['bytes_read'] - measurement['estimated_target_bytes']
    measurement.update(wall_seconds=monotonic()-started, reduction_seconds=reduction)
    return observed, dict(audit), measurement


def snapshots(day, codes, clocks):
    base = pd.Timestamp(day).value
    offsets = [clock.value-base for clock in clocks]
    spans = [(offsets[0]-MAX_GAP, offsets[5]+MINUTE+SECOND),
             (offsets[6]-MAX_GAP, offsets[6]+MINUTE+SECOND)]
    points, twap, vwap, stats = {}, {}, {}, Counter()
    for code, raw in query(day, codes, spans, stats, columns=COLUMNS, sparse=True):
        points[code] = quote_marks(day, code, raw, clocks)
        quotes = normalize(day, code, raw)
        if quotes.empty:
            continue
        buckets = tape_buckets(quotes)
        twap[code], vwap[code] = {}, {}
        for label, slot in {'entry': 1, 'decision': 3, **SHORT_EXITS}.items():
            start = offsets[slot]
            end = start + MINUTE
            for direction in (-1, 1):
                target = Target(code, direction, start, end, 1, 1., 1)
                _, _, coverage, price = reference_prices(quotes, target)
                twap[code][label, direction] = (coverage, price)
            # Use only consecutive nonnegative counter changes whose entire
            # observation buckets partition the precise window.
            times = quotes.clock.to_numpy(dtype='int64')
            cuts = times[(times >= start) & (times <= end)]
            if len(cuts) < 2 or cuts[0] != start or cuts[-1] != end:
                continue
            segments = [buckets.get(int(t)) for t in cuts[1:]]
            if all(segment is not None for segment in segments):
                _, volumes, prices = zip(*segments)
                if sum(volumes) > 0:
                    value = sum(size * price for size, price in zip(volumes, prices, strict=True) if size)
                    vwap[code][label] = float(value / sum(volumes))
    return points, twap, vwap, dict(stats)


def normalized_flow(rows, bins, sign):
    amount = {side: int(sum(rows.get(i, {}).get(('sum', side), 0) for i in bins))
              for side in ('B', 'S', 'unknown')}
    total = sum(amount.values())
    known = amount['B']+amount['S']
    difference = sign * (amount['B']-amount['S'])
    return dict(known=known, unknown=amount['unknown'], volume=total,
                signed_known=difference/known if known else None,
                signed_all=difference/total if total and known else None)


def describe(values):
    a = np.asarray(values, dtype=float)
    a = a[np.isfinite(a)]
    return dict(n=len(a), mean=float(a.mean()) if len(a) else None)


def mark_change(marks, first, last, sign):
    a, b = marks[first], marks[last]
    return sign * (b / a - 1) * 1e4 if a and b else None


def price_return(entry, exit_, sign):
    if not entry or not exit_:
        return None, None
    q = exit_/entry
    gross = sign*(q-1)
    fees = BUY_FEE+SELL_FEE*q if sign==1 else SELL_FEE+BUY_FEE*q
    return gross*1e4, (gross-fees)*1e4


def regress(observations, day):
    panel = pd.DataFrame(observations, columns=['flow', 'early', 'later', 'after', 'industry']).dropna()
    n = len(panel)
    if n < 8 or panel.flow.nunique() < 2:
        return dict(n=n, slope=None, placebo_slope=None, delta_r2=None, later_slope=None, after_slope=None)
    # Demean within industry in each day/group and condition on pre-09:40 mark change.
    cols = ['early', 'flow', 'later', 'after']
    centered = panel[cols] - panel.groupby('industry')[cols].transform('mean')
    standard = centered.flow.std(ddof=0)
    if standard == 0:
        return dict(n=n, slope=None, placebo_slope=None, delta_r2=None, later_slope=None, after_slope=None)
    x = centered[['early']].to_numpy()
    f = centered.flow.to_numpy() / standard
    rng = np.random.default_rng(int(day.replace('-', '')))
    f_shuffled = pd.Series(f, index=panel.index).groupby(panel.industry).transform(
        lambda values: rng.permutation(values))

    def fit(y, flow):
        design = np.column_stack([x, flow])
        coefficients = np.linalg.lstsq(design, y, rcond=None)[0]
        return float(coefficients[-1]), float(np.sum((y-design@coefficients)**2))

    y = centered.later.to_numpy()
    denominator = float(y@y)
    beta, rss = fit(y, f)
    placebo, _ = fit(y, f_shuffled.to_numpy())
    after, _ = fit(centered.after.to_numpy(), f)
    control_rss = float(np.sum((y-x@np.linalg.lstsq(x,y,rcond=None)[0])**2))
    return dict(n=n, slope=beta, placebo_slope=placebo, delta_r2=(control_rss-rss)/denominator if denominator else None,
                later_slope=beta, after_slope=after)


def run_day(day, frames, quotes, industries, size, liquidity, *, page_size=PAGE_SIZE):
    membership = {h: matched_tails(frames[h], industries, size, liquidity) for h in HORIZONS}
    codes = sorted(set().union(*(set(m.index) | set(m.match.dropna()) for m in membership.values())))
    clocks = [pd.Timestamp(f'{day} {time}') for time in CLOCKS]
    tape, audit, trade_sql = trades(day, codes, clocks, page_size=page_size)
    points, twap, vwap, quote_sql = snapshots(day, codes, clocks)
    missing_marks = [None] * len(clocks)
    output = []
    for horizon, tails in membership.items():
        for direction in (1, -1):
            names = tails.loc[tails['tail'].eq(direction)]
            panels = dict(tail=names, matched_tail=names.loc[names.match.notna()], middle=names.loc[names.match.notna()])
            groups = {}
            for label, panel in panels.items():
                bins = [[] for _ in range(4)]
                price_rows, reg, persistence = [], [], []
                for code, row in panel.iterrows():
                    name = row['match'] if label == 'middle' else code
                    marks = points.get(name, missing_marks)
                    stock = tape.get(name, {})
                    for i, dest in enumerate(bins, 1):
                        dest.append(normalized_flow(stock, (i,), direction))
                    balances = [normalized_flow(stock, (i,), direction)['signed_known'] for i in range(1, 5)]
                    minutes = 0
                    for value, width in zip(balances, (1, 4, 5, 5), strict=True):
                        if value is None or value <= 0:
                            break
                        minutes += width
                    persistence.append(minutes if balances[0] is not None else None)
                    first = normalized_flow(stock, (1, 2), direction)
                    later = mark_change(marks, 3, 5, direction)
                    after = mark_change(marks, 5, 6, direction)
                    early = mark_change(marks, 1, 3, direction)
                    if first['known'] and not first['unknown']:
                        reg.append((first['signed_known'], early, later, after, row['industry']))
                    price = {'pre_move': mark_change(marks, 0, 1, direction), 'post_0940': later, 'post_0950': after}
                    current = twap.get(name, {})
                    prices = vwap.get(name, {})
                    entry = current.get(('entry', direction), (0., None))[1]
                    for slot, at in SHORT_EXITS.items():
                        coverage, price_exit = current.get((slot, -direction), (0., None))
                        gross, net = price_return(entry, price_exit, direction)
                        price[f'{slot}_mid'] = mark_change(marks, 1, at, direction)
                        price[f'{slot}_gross'], price[f'{slot}_net'], price[f'{slot}_cover'] = gross, net, coverage
                        price[f'{slot}_vwap'], _ = price_return(prices.get('entry'), prices.get(slot), direction)
                    for exit_ in ('morning', 'close'):
                        end = quotes.xs(exit_, level='window').mid_mean.get(name)
                        price[f'{exit_}_mid'] = direction*(end/marks[1]-1)*1e4 if (
                            marks[1] and pd.notna(end) and end>0) else None
                        side = 'long' if direction == 1 else 'short'
                        execution = frames[exit_]
                        fraction = execution[f'{side}_exit_fraction'].get(name)
                        exit_price = execution[f'{side}_exit_price'].get(name)
                        gross, net = price_return(entry, exit_price, direction) if (
                            pd.notna(fraction) and fraction > 0 and pd.notna(exit_price) and exit_price > 0
                        ) else (None, None)
                        price[f'{exit_}_gross'], price[f'{exit_}_net'] = gross, net
                        price[f'{exit_}_cover'] = fraction if pd.notna(fraction) else None
                    decision = current.get(('decision', direction), (0., None))[1]
                    decision_exit = current.get(('m15', -direction), (0., None))[1]
                    _, price['post_0940_net'] = price_return(decision, decision_exit, direction)
                    price_rows.append(price)
                window_stats = []
                for window in bins:
                    window_stats.append(dict(n=len(window), known=sum(r['known'] for r in window),
                        unknown=sum(r['unknown'] for r in window), zero=sum(r['volume']==0 for r in window),
                        unclassified=sum(r['volume']>0 and r['known']==0 for r in window),
                        signed_known=describe([r['signed_known'] for r in window]),
                        signed_all=describe([r['signed_all'] for r in window])))
                path = {key: describe([r[key] for r in price_rows]) for key in price_rows[0]} if price_rows else {}
                if price_rows:
                    joint = pd.DataFrame(price_rows)
                    for before, after in (('m10', 'm15'), ('m15', 'm55'), ('m55', 'morning'), ('morning', 'close')):
                        for price in ('mid', 'net'):
                            pair = joint[[f'{before}_{price}', f'{after}_{price}']].to_numpy(float)
                            path[f'{after}_minus_{before}_{price}'] = describe(pair[:, 1] - pair[:, 0])
                groups[label] = dict(stocks=len(panel), windows=window_stats, path=path,
                                     duration=describe(persistence), regression=regress(reg, day))
            output.append(dict(horizon=horizon, direction=direction, panels=groups,
                               match_distance=describe(names.distance), distinct_controls=names.match.nunique()))
    return dict(date=day, codes=len(codes), audit=audit, trade_query=trade_sql, quote_query=quote_sql, cells=output)


def aggregate(results, calendar, weights):
    records = []
    for i, cell in enumerate(results[0]['cells']):
        day_keys = [r['date'] for r in results]

        def aligned(values, *, weighted=False):
            raw = pd.Series(values, index=day_keys, dtype=float).reindex(calendar)
            if weighted:
                weight = pd.Series(weights, dtype=float).reindex(calendar)
                if raw.notna().any():
                    raw = raw * weight / weight.loc[raw.notna()].mean()
            return raw.to_numpy()

        def stats(values):
            normal, weighted = (aligned(values, weighted=flag) for flag in (False, True))
            zero = np.zeros(len(calendar))
            return dict(observed=interval(zero, normal), population_weighted=interval(zero, weighted))

        for group in ('tail', 'matched_tail', 'middle'):
            panels = [row['cells'][i]['panels'][group] for row in results]
            windows = [stats([p['windows'][k]['signed_known']['mean'] for p in panels]) for k in range(4)]
            path = {key: stats([p['path'].get(key, {}).get('mean') for p in panels])
                    for key in sorted(set().union(*(p['path'] for p in panels)))}
            regression = {key: stats([p['regression'][key] for p in panels]) for key in
                          ('later_slope', 'after_slope', 'delta_r2', 'placebo_slope')}
            records.append(dict(horizon=cell['horizon'], direction=cell['direction'], panel=group,
                                windows=windows, path=path, regression=regression,
                                duration=stats([p['duration']['mean'] for p in panels])))
        pairs = [row['cells'][i]['panels'] for row in results]
        compare = []
        for k in range(4):
            differences = []
            for pair in pairs:
                a, b = (pair[g]['windows'][k]['signed_known']['mean'] for g in ('matched_tail', 'middle'))
                differences.append(a-b if a is not None and b is not None else None)
            compare.append(stats(differences))
        records.append(dict(horizon=cell['horizon'], direction=cell['direction'],
                            panel='matched_tail_minus_middle', windows=compare))
    return records


def wire_audit(day, frame):
    tails = set()
    for _, sample in frame.groupby('horizon'):
        selected = tail_members(sample.set_index('code', verify_integrity=True))
        tails.update(selected.index[selected.ne(0)])
    wanted = sorted(tails)[::max(1, len(tails)//16)][:16]
    clocks = [pd.Timestamp(f'{day} {time}') for time in CLOCKS]
    exact, exact_audit, point = trades(day, wanted, clocks, page_size=1)
    wide, wide_audit, ranges = trades(day, wanted, clocks)
    if (exact, exact_audit) != (wide, wide_audit) or point['read_rows'] != point['retained_rows']:
        raise ValueError('Wire comparison changed the requested-stock observations')
    if point['retained_rows'] != ranges['retained_rows'] or point['bytes_read'] > ranges['bytes_read']:
        raise ValueError('Wire comparison produced incompatible query totals')
    return dict(day=day, codes=len(wanted), exact_target_wire_bytes=point['bytes_read'],
                exact_non_target_wire_bytes=ranges['bytes_read'] - point['bytes_read'],
                single_code_pages=point, wider_code_pages=ranges)


def run(args):
    account, control, output, objects, scope = verify_context(
        args, run_name='intraday-r05-followup', output_limit=32 << 20)
    control.mkdir(exist_ok=True)
    if args.shanghai_transfer and account != 'wangly':
        raise ValueError('Transferred Shanghai inputs are admitted only on wangly')
    source_account = 'wenjie' if args.shanghai_transfer else account
    transferred = TransferredShanghai(control) if args.shanghai_transfer else None
    target = output / ('flow-shanghai' if transferred else 'flow')
    local_root = control / 'shanghai-flow' if transferred else control
    local_root.mkdir(exist_ok=True)

    def read_frame(record):
        return transferred.frame(record) if transferred else signed_frame(record, objects)

    with ThreadPoolExecutor(max_workers=8) as pool:
        dates, l1, industries, _, signals, windows, source = sources(
            source_account, objects, pool, transferred=transferred)
        size, _, liquidity, activity, _ = prior_controls(l1, sorted(l1.date.astype(str).str[:10].unique()))
    del l1
    lock = sample_dates(dates, activity)
    identity = dict(schema='intraday-r05-followup-flow-v1', revision=args.revision, inputs=source,
                    selected_dates=lock, trade_page_size=args.trade_page_size)
    if args.wire_audit_only:
        receipt_path = target/'wire-audit.json'
        previous = read_signed_checkpoint(receipt_path, identity)
        if previous is None:
            day = lock[0]['date']
            shard = read_frame(signals[day[:7]])
            result = wire_audit(day, shard.loc[shard.date.eq(day)])
            receipt = seal_json(local_root/'flow-wire-audit.json', receipt_path,
                                dict(identity=identity, result=result, scope=scope), objects)
        else:
            saved, receipt = previous
            result = saved['result']
        emit('wire_audit', source_account=source_account, receipt=receipt, result=result)
        return
    frozen = read_signed_checkpoint(target/'selection.json', identity)
    if frozen is None:
        seal_json(local_root/'flow-selection.json', target/'selection.json', dict(identity=identity), objects)
    development = [r['date'] for r in lock]
    if args.pilot:
        low, high = (next(r['date'] for r in lock if r['stratum']==side) for side in ('low','high'))
        selected = sorted({low, high})
    else:
        selected = development
    if args.diagnostics:
        selected = sorted(set(selected) | set(DAYS))
    monthly, results, records = {}, [], {}
    started = monotonic()
    for day in selected:
        target_day = target/f'{day}.json'
        old = read_signed_checkpoint(target_day, identity)
        if old is None:
            month = day[:7]
            if month not in monthly:
                monthly.clear()
                monthly[month] = read_frame(signals[month]).set_index(
                    ['date','horizon','code'], verify_integrity=True).sort_index()
            frames = {h: monthly[month].loc[(day,h)] for h in HORIZONS}
            quotes = read_frame(windows[day]).set_index(['window','code'], verify_integrity=True)
            tic, cpu = monotonic(), process_time()
            row = run_day(day, frames, quotes, industries[day], size.loc[day], liquidity.loc[day],
                          page_size=args.trade_page_size)
            payload = dict(identity=identity, row=row, wall_seconds=monotonic()-tic,
                           cpu_seconds=process_time()-cpu, signal=signals[month], window=windows[day])
            record = seal_json(local_root/f'flow-{day}.json', target_day, payload, objects)
        else:
            payload, record = old
        results.append(payload['row'])
        records[day] = record
        emit('flow_day', date=day, recorded_bytes=record['bytes'], reused=old is not None,
             seconds=payload['wall_seconds'], trade_query=payload['row']['trade_query'])
    development_rows = [r for r in results if r['date'] in development]
    groups = {label: [r for r in development_rows if r['date'] in {
        pick['date'] for pick in lock if pick['stratum']==label}] for label in ('low', 'high')}
    report = dict(identity=identity, scope=scope, receipts=records, wall_seconds=monotonic()-started,
                  summary={label: aggregate(rows, [d for d in dates if PHASES['oof'][0] <= d <= PHASES['oof'][1]],
                                            {p['date']: p['population_days'] for p in lock})
                           for label, rows in {'all': development_rows, **groups}.items() if rows})
    name = 'pilot-summary.json' if args.pilot else 'summary.json'
    previous = read_signed_checkpoint(target/name, identity)
    if previous is None:
        receipt = seal_json(local_root/f'flow-{name}', target/name, report, objects)
    else:
        index, receipt = previous
        if (index['receipts'], index['summary']) != (records, report['summary']):
            raise ValueError('Resumed flow differs from the signed index')
    emit('flow_complete', account=account, source_account=source_account, dates=len(records), receipt=receipt)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', required=True, type=Path)
    parser.add_argument('--pilot', action='store_true')
    parser.add_argument('--diagnostics', action='store_true')
    parser.add_argument('--shanghai-transfer', action='store_true')
    parser.add_argument('--wire-audit-only', action='store_true')
    parser.add_argument('--trade-page-size', type=int, choices=(1, PAGE_SIZE), default=PAGE_SIZE)
    run(parser.parse_args())
