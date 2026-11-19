"""Evaluate fixed B0 ranks, side-specific quote bridges and holding windows."""
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
from time import monotonic, process_time

import _bootstrap
import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

from algobench.ml.baseline_fill_rules import BUY_FEE, SELL_FEE, select
from algobench.ml.open5m_330_evaluation import daily_rankic
from algobench.ml.szse344_fill_correction import window_side_fill
from baseline_base_evaluation import base_path
from baseline_base_sources import build_price_days, read_price_sources, schedule_inputs
from baseline_fill_inputs import FillInputs
from r05_followup_inputs import SHANGHAI_ROOT, TransferredShanghai
from replay_baseline_d2e_fills import publish
from run_baseline_base_position import emit, seal_json, verified_payload
from run_baseline_fill_rules import verify_context
from run_intraday_r05_attribution import (
    HORIZONS, PHASES, PERCENTILES, adjusted, bucket, evaluate_window, interval,
    price_columns, prior_controls, read_signed_checkpoint, signed_frame, signed_json,
    sources, tail_members,
)


OLD = {'wenjie': '91edf477d69cb64d9b0037d7e2d52e51bed79f44927759caf64db90827197338',
       'wangly': '978125fcab2ae5bf7e646dda02105e23133e2e3760d73af52dc12cb2e0cdbfa5'}
TAIL_LIMITS = (.01, .025, .05, .1, .2)
SIDES = ('long', 'short')
STATES = ('low', 'mid', 'high', 'missing')
LABELS = ('mid', 'vwap', 'residual', 'f1f9_gross')
PRICE_FIELDS = ('mid', 'vwap', 'relative_mid', 'ex_tail_mid', 'beta_adjusted', 'industry_adjusted',
                'residual', 'matched_mid', 'f1f9_gross', 'long_gross', 'long_net', 'short_gross', 'short_net')


def bands(frame):
    score = frame.score.to_numpy()
    finite = np.isfinite(score)
    result = np.full(len(score), 5, dtype=np.int8)
    result[~finite] = -1
    top = np.zeros(len(score), bool)
    bottom = np.zeros(len(score), bool)
    for i, q in reversed(list(enumerate(TAIL_LIMITS))):
        left = select(score, finite, q, side='long')
        right = select(score, finite, q, side='short')
        result[left] = i
        result[right] = 10 - i
        if q == TAIL_LIMITS[-1]:
            top[left], bottom[right] = True, True
    result[top & bottom] = -2
    return result


def positive(values):
    return values.gt(0) & np.isfinite(values)


def window_vwap(frame, window):
    if 'window_turnover' not in frame or 'minute_rows' not in frame or window == 'close':
        return pd.Series(np.nan, index=frame.index)
    volume, turnover = frame.window_volume, frame.window_turnover
    exact = frame.minute_rows.eq(frame.window_seconds / 60)
    return (turnover / volume).where(exact & positive(volume) & positive(turnover))


def carry_long(frame, delayed):
    entry, exit_ = frame.long_entry_fraction, frame.long_exit_fraction
    fraction = entry * exit_
    gross = fraction * (frame.long_exit_price / frame.long_entry_price - 1)
    gross = gross.where(fraction.gt(0), 0.).where(entry.notna() & (entry.eq(0) | exit_.eq(1)))
    gross.update(delayed)
    return gross


def match_middle(frame):
    result = pd.Series(np.nan, index=frame.index)
    valid = frame[['industry', 'mid', 'cap', 'liquidity_raw']].notna().all(axis=1)
    valid &= positive(frame.cap) & positive(frame.liquidity_raw)
    for _, group in frame.loc[valid].groupby('industry'):
        middle = group.loc[group.band.eq(5)]
        tails = group.loc[group['tail'].ne(0)]
        if middle.empty or tails.empty:
            continue
        factors = ['cap', 'liquidity_raw']
        scaling = np.log(middle[factors]).std(ddof=0).replace(0., 1.)
        lookup = cKDTree(np.log(middle[factors]) / scaling)
        _, matches = lookup.query(np.log(tails[factors]) / scaling)
        result.loc[tails.index] = tails.mid.to_numpy() - middle.mid.to_numpy()[matches]
    return result


def quote_steps(panel, end, side):
    direction = 1 if side == 'long' else -1
    entry, exit_ = (panel[f'{side}_{leg}_price'] for leg in ('entry', 'exit'))
    valid = positive(entry) & positive(exit_)
    valid &= (panel[[f'{side}_{leg}_fraction' for leg in ('entry', 'exit')]] > 0).all(axis=1)
    gross = direction * (exit_ / entry - 1)
    fee = BUY_FEE + SELL_FEE * exit_ / entry if side == 'long' else SELL_FEE + BUY_FEE * exit_ / entry
    mid = panel.mid * direction
    steps = {}
    for name, mask in (('side', valid), ('four', panel.quoted)):
        same = mask & mid.notna()
        replaced = direction * (end / entry - 1)
        pairs = dict(mid=mid.where(same), entry=replaced.where(same), gross=gross.where(same),
                     net=(gross - fee).where(same))
        for field, value in pairs.items():
            steps[f'{name}_{field}'] = value
    return panel.assign(**{f'{side}_quoted': valid, f'{side}_gross': gross.where(valid),
                           f'{side}_net': (gross - fee).where(valid)}), pd.DataFrame(steps, index=panel.index)


def summarize_frame(frame, fields, *, return_scale=1e4):
    values = frame[list(fields)].to_numpy(float)
    count = np.isfinite(values).sum(axis=0)
    totals = np.where(np.isfinite(values), values, 0.).sum(axis=0)
    return {key: [int(n), float(total / n * (1 if key.endswith('_fraction') else return_scale)) if n else None]
            for key, n, total in zip(fields, count, totals, strict=True)}


def rankics(frame):
    result = {}

    def save(key, panel, label):
        valid = panel.loc[panel[label].notna(), ['score', label]]
        value = None
        if len(valid) > 2 and valid.score.nunique() > 1 and valid[label].nunique() > 1:
            ic, _ = daily_rankic(valid.score, valid[label])
            value = float(ic) if np.isfinite(ic) else None
        result[key] = [len(valid), value]

    all_labels = frame.dropna(subset=list(LABELS))
    for label in LABELS:
        save(f'own_{label}', frame, label)
        save(f'common_{label}', all_labels, label)
        if label != 'mid':
            paired = frame.dropna(subset=['mid', label])
            save(f'paired_{label}', paired, label)
            save(f'paired_mid_for_{label}', paired, 'mid')
    return result


def day_window(day, horizon, window, frame, quotes, controls, industry, delayed, reference, old_units):
    size, beta, liquidity, activity, volatility = controls
    entry, exit_ = (quotes.xs(w, level='window') for w in ('entry', window))
    market = (exit_.mid_mean / entry.mid_mean - 1).where(
        positive(exit_.mid_mean) & positive(entry.mid_mean))
    vwap = window_vwap(exit_, window) / window_vwap(entry, 'entry') - 1
    panel = frame.assign(tail=tail_members(frame), band=bands(frame), mid=market, vwap=vwap,
                         cap=size.loc[day], beta=beta.loc[day], industry=industry,
                         liquidity_raw=liquidity.loc[day])
    panel['relative_mid'] = panel.mid - market.mean()
    outside = market.index.difference(panel.index[panel['tail'].ne(0)])
    panel['ex_tail_mid'] = panel.mid - market.reindex(outside).mean()
    common = panel.loc[panel[['mid', 'cap', 'beta', 'industry']].notna().all(axis=1) & positive(panel.cap)]
    risk = adjusted(common.assign(raw=common.mid), market.mean())
    panel = panel.assign(beta_adjusted=risk.market, industry_adjusted=risk.industry_adjusted, residual=risk['size'])
    panel = price_columns(panel, entry, exit_, native=window == horizon)
    if window != horizon:
        for side, book in (('long', 'bid'), ('short', 'ask')):
            limit = reference['limit_down' if book == 'bid' else 'limit_up']
            usable = panel.index.intersection(exit_.index)
            window_rows = exit_.loc[usable]
            available = (window_rows[f'no_{book}_seconds'].eq(0)
                         | window_rows[f'no_{book}_seconds'].eq(window_rows.window_seconds)
                         | positive(limit.reindex(usable)))
            usable = usable[available.to_numpy()]
            fill = window_side_fill(exit_.loc[usable], limit.reindex(usable), book)
            panel[f'{side}_exit_price'] = pd.Series(fill.price, index=usable)
            panel[f'{side}_exit_fraction'] = pd.Series(fill.fraction, index=usable)
        # The entry window is identical to the signed main-window preparation.
        for side in SIDES:
            for field in ('price', 'fraction'):
                panel[f'{side}_entry_{field}'] = frame[f'{side}_entry_{field}']
        panel = price_columns(panel, entry, exit_, native=True)
    panel['f1f9_gross'] = carry_long(panel, delayed) if window == horizon else np.nan
    panel['matched_mid'] = match_middle(panel) if window == horizon else np.nan
    rank = panel.liquidity_raw.rank(pct=True)
    panel['liquidity'] = rank.map(lambda x: bucket(x, PERCENTILES[2][1]))
    step_tables = {}
    for side in SIDES:
        panel, step_tables[side] = quote_steps(panel, exit_.mid_mean.reindex(panel.index), side)
    legs = {}
    for side, sign in zip(SIDES, (1, -1), strict=True):
        tail = panel['tail'].eq(sign)
        leg = panel.loc[tail]
        leaps = step_tables[side].loc[tail].copy()
        for name in ('side', 'four'):
            shift = leaps[f'{name}_mid'].mean() - sign * leg.mid.mean()
            leaps[f'{name}_mid_coverage'] = shift
            for before, after in (('mid', 'entry'), ('entry', 'gross'), ('gross', 'net')):
                leaps[f'{name}_{after}_minus_{before}'] = leaps[f'{name}_{after}'] - leaps[f'{name}_{before}']
            total = leaps[f'{name}_net'] - leaps[f'{name}_mid']
            pieces = [leaps[f'{name}_{after}_minus_{before}'] for before, after in
                      (('mid', 'entry'), ('entry', 'gross'), ('gross', 'net'))]
            np.testing.assert_allclose(total, sum(pieces), atol=1e-14, rtol=1e-12)
        legs[side] = dict(n=int(tail.sum()), quoted=int(leg[f'{side}_quoted'].sum()),
                         both=int(leg.quoted.sum()), steps=summarize_frame(leaps, list(leaps)),
                         values=summarize_frame(leg, (*PRICE_FIELDS, f'{side}_entry_fraction',
                                                      f'{side}_exit_fraction')),
                         liquidity={state: summarize_frame(leg.loc[leg.liquidity.eq(state)], PRICE_FIELDS)
                                    for state in STATES})
    groups = []
    for group, part in panel.groupby('band'):
        groups.append(dict(band=int(group), n=len(part), long_quoted=int(part.long_quoted.sum()),
                           short_quoted=int(part.short_quoted.sum()),
                           values=summarize_frame(part, PRICE_FIELDS)))
    result = dict(date=day, horizon=horizon, window=window, activity=bucket(activity[day], PERCENTILES[0][1]),
                  volatility=bucket(volatility[day], PERCENTILES[1][1]),
                  benchmark=[int(market.notna().sum()), float(market.mean() * 1e4)],
                  legs=legs, curve=groups, rankic=rankics(panel))
    if window != horizon:
        return result, None
    handoff = panel[['score', 'band', 'tail', 'mid', 'vwap', 'residual', 'f1f9_gross', 'long_gross',
                     'long_net', 'long_entry_fraction', 'long_exit_fraction']].reset_index()
    handoff['percentile_from_top'] = (panel.score.rank(ascending=False, method='average').to_numpy() - .5) / len(panel)
    handoff['date'], handoff['horizon'], handoff['f2_prepared_candidate'] = day, horizon, True
    handoff['old_inventory_positive'] = (pd.array([pd.NA] * len(handoff), dtype='boolean')
        if old_units is None else handoff.code.isin(old_units))
    return result, handoff


def state_comparisons(rows, side):
    net = f'{side}_net'
    result = {}
    for axis in ('activity', 'volatility', 'liquidity'):
        split = {}
        for phase, (start, end) in PHASES.items():
            if phase == 'all':
                continue
            days = [r for r in rows if start <= r['date'] <= end]
            state = {}
            for group in STATES:
                observations = [
                    r['legs'][side]['liquidity'][group][net] if axis == 'liquidity'
                    else r['legs'][side]['values'][net] if r[axis] == group else [0, None]
                    for r in days]
                state[group] = dict(rows=sum(n for n, _ in observations),
                                    stats=interval(np.zeros(len(days)), piece(observations)))
            split[phase] = state
        standard = {}
        for early in ('oof', 'seen'):
            common = [key for key in STATES[:-1] if all(split[p][key]['stats']['n'] >= 2
                                                       for p in (early, 'unseen'))]
            if not common:
                continue
            before, after = [
                np.array([split[p][g]['stats']['n'] if axis != 'liquidity' else split[p][g]['rows']
                          for g in common], dtype=float) for p in (early, 'unseen')]
            before /= before.sum()
            after /= after.sum()
            old, new = [np.array([split[p][g]['stats']['mean'] for g in common]) for p in (early, 'unseen')]
            composition = float((after - before) @ new)
            within = float(before @ (new - old))
            np.testing.assert_allclose(after @ new - before @ old, composition + within, atol=1e-12)
            standard[early] = dict(groups=common, reference_weights=before.tolist(),
                                   late_weights=after.tolist(), within_bp=within, composition_bp=composition)
        result[axis] = dict(phases=split, decomposition=standard)
    return result


def piece(rows):
    return np.array([row[1] for row in rows], dtype=float)


def summarize(rows):
    out = []
    for horizon in HORIZONS:
        for window in ('m10', horizon):
            cell = [r for r in rows if r['horizon'] == horizon and r['window'] == window]
            for phase, (lo, hi) in PHASES.items():
                part = [r for r in cell if lo <= r['date'] <= hi]
                if not part:
                    continue
                record = dict(horizon=horizon, window=window, phase=phase, days=len(part))
                zero = np.zeros(len(part))
                stats = lambda values: dict(observations=sum(x[0] for x in values),
                                            **interval(zero, piece(values)))
                record['bench'] = stats([r['benchmark'] for r in part])
                record['rankic'] = {key: stats([r['rankic'][key] for r in part]) for key in part[0]['rankic']}
                record['rankic_pairs'] = {f'{label}-mid': interval(
                    piece([r['rankic'][f'paired_mid_for_{label}'] for r in part]),
                    piece([r['rankic'][f'paired_{label}'] for r in part])) for label in LABELS[1:]}
                for side in SIDES:
                    legs = [r['legs'][side] for r in part]
                    values = {f: stats([r['values'][f] for r in legs]) for f in legs[0]['values']}
                    bridges = {f: stats([r['steps'][f] for r in legs]) for f in legs[0]['steps']}
                    record[side] = dict(n=sum(r['n'] for r in legs), quoted=sum(r['quoted'] for r in legs),
                                        both=sum(r['both'] for r in legs), values=values, steps=bridges)
                by_band = [{g['band']: g for g in r['curve']} for r in part]
                record['curve'] = {str(g): {f: stats([
                    r[g]['values'][f] if g in r else [0, None] for r in by_band]) for f in PRICE_FIELDS}
                    for g in sorted(set().union(*by_band))}
                if phase == 'all':
                    record['state'] = {side: state_comparisons(part, side) for side in SIDES}
                out.append(record)
    return out


def inventory_days(inputs, dates):
    calendar, members, snapshots, plan, _ = schedule_inputs()
    if calendar != dates:
        raise ValueError('Price and inventory calendars differ')
    codes = np.asarray(sorted({code[:6] for members_on_day in members.values() for code in members_on_day}))
    l1, _ = read_price_sources(inputs, sorted(set(dates) | {r['snapshot_date'] for r in plan}), codes)
    stages = {day: phase for phase, (start, end) in PHASES.items() if phase != 'all'
              for day in dates if start <= day <= end}
    days = build_price_days(l1, codes, dates, members, snapshots, plan, stages)
    base = base_path(days, 'equal', 1., fee_rates=(BUY_FEE, SELL_FEE))
    previous = np.zeros(len(codes), dtype=bool)
    ready, additions = {}, []
    for day, book in zip(dates, base, strict=True):
        current = book.units > 0
        ready[day] = set(codes[previous & current])
        additions.extend((day, code) for code in codes[current & ~previous])
        previous = current
    return ready, pd.DataFrame(additions, columns=['date', 'code'])


def compatible_month_revision(previous, current):
    if not previous:
        return current
    if subprocess.run(['git', 'merge-base', '--is-ancestor', previous, current], check=False).returncode:
        raise ValueError('The price checkpoint revision is outside current main history')
    script = 'scripts/run_intraday_r05_followup_prices.py'
    changes = subprocess.check_output(['git', 'diff', '--name-only', previous, current], text=True).splitlines()
    unrelated = ('scripts/tests/', 'scripts/intraday_r06_', 'scripts/probe_intraday_r06_')
    r06_config = 'PLAN/2026-11-19-r06-rolling-factor-sources.json'
    if any(path not in (script, r06_config) and not path.startswith(unrelated) and not path.endswith('.md')
           for path in changes):
        raise ValueError('Other scientific dependencies changed since the price pilot')
    marker, new_import = '\ndef state_comparisons(', 'import subprocess\n'
    old, new = (subprocess.check_output(['git', 'show', f'{rev}:{script}'], text=True)
                .split(marker)[0].replace(new_import, '') for rev in (previous, current))
    if old != new:
        raise ValueError('Daily computation changed since the price pilot')
    return previous


def run(args):
    account, control, output, objects, scope = verify_context(
        args, run_name='intraday-r05-followup', output_limit=192 << 20)
    control.mkdir(exist_ok=True)
    root = Path.home() / 'hdd-store/outputs/sirui'
    started = monotonic()
    inputs = FillInputs(account, control)
    if args.shanghai_transfer and account != 'wangly':
        raise ValueError('Transferred Shanghai inputs are admitted only on wangly')
    source_account = 'wenjie' if args.shanghai_transfer else account
    transferred = TransferredShanghai(control) if args.shanghai_transfer else None
    read_json = transferred.json if transferred else signed_json
    input_root = SHANGHAI_ROOT if transferred else root
    local_root = control / 'shanghai-prices' if transferred else control
    local_root.mkdir(exist_ok=True)

    def read_frame(record, columns=None):
        return transferred.frame(record, columns) if transferred else signed_frame(record, objects, columns)

    month_revision = compatible_month_revision(args.reuse_months_from, args.revision)
    with ThreadPoolExecutor(max_workers=8) as pool:
        dates, l1, industry, _, signals, windows, source = sources(
            source_account, objects, pool, transferred=transferred, include_limits=bool(transferred))
        controls = prior_controls(l1, sorted(l1.date.astype(str).str[:10].unique()))
        imported_limits = None
        if transferred:
            imported_limits = l1.set_index(['date', 'code'], verify_integrity=True)[['limit_up', 'limit_down']]
            imported_limits = imported_limits.apply(pd.to_numeric, errors='coerce').sort_index()
        del l1
        inventory, additions = inventory_days(inputs, dates) if account == 'wangly' else ({}, None)
        old_root = input_root / f'{source_account}-intraday-r05-20261118-01a1edd5/attribution'
        old = verified_payload(read_json(old_root / 'summary.json', OLD[source_account]))
        old_months = {Path(r['path']).stem: r for r in old['new_months']}
        carry_source = json.loads(Path('reports/2026-11/2026-11-11-baseline-fill-rules-rerun.json').read_bytes())
        carry_record = carry_source['markets'][source_account]['artifacts']['carry-results']
        carry = read_frame(carry_record, ['date', 'horizon', 'code', 'mode', 'side', 'return_'])
        carry = carry.loc[carry['mode'].eq('main') & carry.side.eq('long')]
        delayed = {(day, h): group.set_index('code', verify_integrity=True).return_
                   for (day, h), group in carry.groupby(['date', 'horizon'])}
        empty = pd.Series(dtype=float)
        selected = args.month or list(signals)
        reuse_months = set(args.reuse_month)
        if (len(selected) != len(set(selected)) or not set(selected) <= signals.keys()
                or not reuse_months <= set(selected) or bool(reuse_months) != bool(args.reuse_months_from)):
            raise ValueError('Invalid month or pilot checkpoint scope')
        identity = dict(schema='intraday-r05-followup-prices-v1', revision=args.revision, source=source,
                        old_r05=OLD[source_account], carry=carry_record['sha256'])
        prior_identity = dict(identity, revision=month_revision)
        target = output / ('prices-shanghai' if transferred else 'prices')
        results, files = [], {}
        for month in selected:
            days = [day for day in dates if day[:7] == month]
            path = target / f'{month}.json'
            previous = read_signed_checkpoint(path, prior_identity if month in reuse_months else identity)
            if previous is None and month in reuse_months:
                raise ValueError(f'Expected signed pilot checkpoint is missing: {month}')
            if previous is not None:
                payload, receipt = previous
                verified = signed_frame(payload['labels'], objects, ['date', 'horizon'])
                if set(verified.date) != set(days) or len(verified) != payload['label_rows']:
                    raise ValueError(f'Resumed label coverage differs: {month}')
                expected_windows = {day: windows[day]['sha256'] for day in days}
                if payload['dates'] != days or payload['windows'] != expected_windows or payload['signal'] != signals[month]:
                    raise ValueError(f'Resumed input objects differ: {month}')
                files[month] = receipt
                results.extend(payload['rows'])
                continue
            tick, cpu = monotonic(), process_time()
            frozen = read_frame(signals[month]).set_index(
                ['date', 'horizon', 'code'], verify_integrity=True).sort_index()
            reference = verified_payload(read_json(old_months[month]['path'], old_months[month]['sha256']))
            expected = {(r['date'], r['horizon'], r['window']): r for r in reference['rows']}
            limits = inputs.reference_month(month) if imported_limits is None else imported_limits

            def one_day(day):
                win = read_frame(windows[day]).set_index(['window', 'code'], verify_integrity=True)
                day_limits = limits.xs(day, level='date')
                for h in HORIZONS:
                    frame = frozen.loc[(day, h)]
                    for w in ('m10', h):
                        if w == h:
                            result = evaluate_window(day, h, w, frame, win, controls, industry[day])
                            old_row = expected[day, h, w]
                            for key in ('frozen_top', 'frozen_bottom', 'benchmark_stocks', 'missing'):
                                if result[key] != old_row[key]:
                                    raise ValueError(f'Replayed candidate coverage differs: {day}/{h}/{key}')
                            for key, value in result['all'].items():
                                if key in ('candidates', 'common', 'top', 'bottom', 'quoted_top', 'quoted_bottom'):
                                    if value != old_row['all'][key]:
                                        raise ValueError(f'Replayed quotation count differs: {day}/{h}/{key}')
                                else:
                                    np.testing.assert_allclose(value, old_row['all'][key], rtol=1e-9, atol=1e-10)
                        yield day_window(day, h, w, frame, win, controls, industry[day],
                                         delayed.get((day, h), empty), day_limits, inventory.get(day))

            outputs = [item for items in pool.map(lambda day: list(one_day(day)), days) for item in items]
            rows = [item[0] for item in outputs]
            labels = pd.concat([item[1] for item in outputs if item[1] is not None], ignore_index=True)
            local = local_root / f'labels-{month}.parquet'
            labels.to_parquet(local, compression='zstd', index=False)
            artifact = publish(local, target / local.name, objects)
            payload = dict(identity=identity, dates=days, rows=rows, label_rows=len(labels), labels=artifact,
                           signal=signals[month], windows={day: windows[day]['sha256'] for day in days},
                           wall_seconds=monotonic() - tick, cpu_seconds=process_time() - cpu)
            files[month] = seal_json(local_root / f'prices-{month}.json', path, payload, objects)
            results.extend(rows)
            emit('prices_month', account=account, source_account=source_account, month=month,
                 labels=len(labels), bytes=artifact['bytes'],
                 wall_seconds=payload['wall_seconds'], cpu_seconds=payload['cpu_seconds'], receipt=files[month])
        index = target / ('summary.json' if selected == list(signals) else 'pilot-summary.json')
        statistics = summarize(results)
        inventory_receipt = None
        if transferred and selected == list(signals):
            local = local_root / 'r09-base-new-holdings.parquet'
            additions.to_parquet(local, compression='zstd', index=False)
            inventory_receipt = publish(local, output/'inventory'/local.name, objects)
        previous = read_signed_checkpoint(index, identity)
        if previous is None:
            receipt = seal_json(local_root / 'prices-summary.json', index,
                dict(identity=identity, files=files, scope=scope, wall_seconds=monotonic() - started,
                     summary=statistics, r09_inventory_sidecar=inventory_receipt), objects)
        else:
            checkpoint, receipt = previous
            if (checkpoint['files'], checkpoint['summary'], checkpoint.get('r09_inventory_sidecar')) != (
                    files, statistics, inventory_receipt):
                raise ValueError('Resumed prices differ from the signed index')
        emit('prices_complete', account=account, source_account=source_account, months=len(files), receipt=receipt)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', required=True, type=Path)
    parser.add_argument('--month', action='append')
    parser.add_argument('--reuse-months-from')
    parser.add_argument('--reuse-month', action='append', default=[])
    parser.add_argument('--shanghai-transfer', action='store_true')
    run(parser.parse_args())
