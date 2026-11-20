"""Calibrate frozen 09:35 long scores against signed R05 same-window labels."""
from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic, process_time
import platform

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow

from algobench.artifact_io import ObjectPublication
from algobench.ml.baseline_fill_rules import BUY_FEE, SELL_FEE, select
from replay_baseline_d2e_fills import publish
from run_baseline_base_position import emit, seal_json, verified_payload
from run_baseline_fill_rules import verify_context
from run_intraday_r05_attribution import (
    HORIZONS, PHASES, interval, read_signed_checkpoint, signed_frame, signed_json,
)
from run_intraday_r05_close_vwap import BASE


VERSION = 'intraday-n09-p4-v1'
ROOTS = ('wangly-intraday-r05-followup-20261119-01a1f382',
         'wangly-intraday-r05-close-vwap-20261119-01a1f382')
CLOSE_SHA = '1ec388f834fa9659b56c15b4ca5f03698b35273e15c476d1f4defbdc0b1fb0a4'
INVENTORY_SHA = 'b2cedf05a49f95960ee737626a04701ccc7be870e24d69c3bc5224362ed0fabf'
MIN_HISTORY_DAYS = 20
GATES_BP = (0, 5, 10)
NEAR_BP = 5
BANDS = np.arange(11)
METRICS = ('gross_bp', 'spread_bp', 'fee_bp', 'cost_bp', 'net_bp')
FROZEN = ['date', 'code', 'horizon', 'score', 'band', 'tail', 'f2_prepared_candidate',
          'old_inventory_positive', 'mid', 'long_gross', 'long_net',
          'long_entry_fraction', 'long_exit_fraction']
OUTPUT_LIMIT = 48 << 20


def signed_value(receipt):
    return verified_payload(signed_json(Path(receipt['path']), receipt['sha256']))


def phase_of(day):
    return next(phase for phase, (start, stop) in PHASES.items()
                if phase != 'all' and start <= day <= stop)


def day_stats(panel, additions):
    scores = panel.score.to_numpy(float)
    band = panel.band.to_numpy(int)
    finite = np.isfinite(scores)
    if not panel.f2_prepared_candidate.eq(True).fillna(False).all():
        raise ValueError('R05 label contains a row outside F2 candidate scope')
    if (not np.array_equal(finite, np.isin(band, BANDS))
            or not np.isin(band, np.r_[-1, BANDS]).all()):
        raise ValueError('Unexpected signed rank bands')
    top = np.zeros(len(panel), bool)
    top[select(scores, finite, .05, side='long')] = True
    if not np.array_equal(top, panel['tail'].eq(1)) or not np.array_equal(top, np.isin(band, (0, 1, 2))):
        raise ValueError('R01 top 5% and signed R05 bands disagree')

    mid, quote, net = panel[['mid', 'long_gross', 'long_net']].to_numpy(float).T
    fraction = panel[['long_entry_fraction', 'long_exit_fraction']].to_numpy(float)
    quoted = np.isfinite(quote) & np.isfinite(net)
    if (not np.array_equal(np.isfinite(quote), np.isfinite(net))
            or not (fraction[quoted] > 0).all()
            or not np.allclose(quote[quoted] - net[quoted], BUY_FEE + SELL_FEE * (1 + quote[quoted]),
                               atol=1e-12, rtol=0)):
        raise ValueError('R05 long quote/fee contract differs')
    eligible = finite & quoted & np.isfinite(mid)
    inventory = panel.old_inventory_positive.mask(panel.code.isin(additions), False)
    old = inventory.eq(True).fillna(False).to_numpy(bool)
    unknown = inventory.isna().to_numpy(bool)

    def count(mask):
        return np.bincount(band[mask & finite], minlength=len(BANDS))

    gross, spread, fee, cost, net = np.array([mid, mid - quote, quote - net, mid - net, net]) * 1e4
    sums = np.stack([np.bincount(band[eligible], weights=x[eligible], minlength=len(BANDS))
                     for x in (gross, spread, fee, cost, net)], axis=1)
    low, high = np.full(len(BANDS), np.inf), np.full(len(BANDS), -np.inf)
    np.minimum.at(low, band[finite], scores[finite])
    np.maximum.at(high, band[finite], scores[finite])
    return dict(rows=len(panel), n=count(finite), valid=count(eligible), quote=count(quoted),
                vwap=count(np.isfinite(panel.vwap.to_numpy(float))), old=count(old),
                unknown=count(unknown), sums=sums, low=low, high=high)


def read_month(month, indices, additions, objects):
    receipts = {key: index['files'][month] for key, index in indices.items()}
    values = {key: signed_value(rec) for key, rec in receipts.items()}
    closed = values['close']
    days = [row['date'] for row in closed['rows']]
    if days != sorted(set(days)) or any(not day.startswith(month) for day in days):
        raise ValueError(f'Invalid signed calendar: {month}')
    close = signed_frame(closed['labels'], objects, FROZEN + ['market', 'vwap'])
    if set(close.market) != set(BASE) or set(close.horizon) != {'close'}:
        raise ValueError(f'Wrong strict closing source: {month}')
    result = {}
    for market in BASE:
        value = values[market]
        if (value['dates'] != days or closed['base'][market]['prices'] != receipts[market]
                or closed['base'][market]['labels'] != value['labels']):
            raise ValueError(f'Strict closing lineage differs from original: {market}/{month}')
        original = signed_frame(value['labels'], objects, FROZEN + ['vwap'])
        if len(original) != value['label_rows'] or set(original.horizon) != set(HORIZONS):
            raise ValueError(f'Original R05 label coverage differs: {market}/{month}')
        amended = close.loc[close.market.eq(market)].drop(columns='market')
        prior = original.loc[original.horizon.eq('close'), FROZEN].sort_values(['date', 'code'])
        pd.testing.assert_frame_equal(prior.reset_index(drop=True),
            amended[FROZEN].sort_values(['date', 'code']).reset_index(drop=True), check_exact=True)
        for horizon, panel in (('morning', original.loc[original.horizon.eq('morning')]), ('close', amended)):
            groups = panel.groupby('date', sort=True)
            if list(groups.groups) != days or panel.duplicated(['date', 'code']).any():
                raise ValueError(f'Invalid R05 stock/day keys: {market}/{horizon}/{month}')
            for day, part in groups:
                new = additions.get(day, ()) if market == 'szse' else ()
                result[market, horizon, day] = day_stats(part, new)
    byte_count = sum(rec['bytes'] for rec in receipts.values())
    byte_count += sum(value['labels']['bytes'] for value in values.values())
    return result, byte_count


def means(total, count):
    return np.divide(total, count, where=np.asarray(count) > 0,
                     out=np.full_like(total, np.nan, dtype=float))


def metric_columns(prefix, values):
    return dict(zip((prefix + metric for metric in METRICS), values, strict=True))


def evaluate_cell(panels, dates, market, horizon):
    history_total = np.zeros((len(BANDS), len(METRICS)))
    history_n = np.zeros(len(BANDS), int)
    history_opportunities = history_n.copy()
    history_days = history_n.copy()
    last_day = np.full(len(BANDS), '', dtype='U10')
    calibration, daily = [], []
    for day in dates:
        sample = panels[market, horizon, day]
        phase = phase_of(day)
        n, valid, sums = (sample[key] for key in ('n', 'valid', 'sums'))
        scored = n.sum()
        ready = history_days >= MIN_HISTORY_DAYS
        pred = means(history_total, history_n[:, None])
        pred[~ready] = np.nan
        actual = means(sums, valid[:, None])
        key = dict(date=day, phase=phase, market=market, horizon=horizon)
        for band in BANDS:
            calibration.append(dict(key, band=band, fit_last_label_date=last_day[band],
                fit_days=history_days[band], fit_labeled=history_n[band],
                fit_opportunities=history_opportunities[band], ready=ready[band],
                candidates=n[band], labeled=valid[band],
                score_min=sample['low'][band] if n[band] else np.nan,
                score_max=sample['high'][band] if n[band] else np.nan,
                **metric_columns('expected_', pred[band]), **metric_columns('actual_', actual[band])))

        policies = [('top5', BANDS <= 2, None)]
        policies += [(f'net_gt_{gate}bp', ready & (pred[:, -1] > gate), gate) for gate in GATES_BP]
        for policy, selected, gate in policies:
            near = (BANDS >= 2) & (BANDS <= 3) if gate is None else ready & (abs(pred[:, -1] - gate) <= NEAR_BP)
            picked = n[selected].sum()
            labeled = valid[selected].sum()
            paired = selected & ready
            paired_n = valid[paired].sum()
            complete = not n[~ready].any()
            daily.append(dict(key, policy=policy, threshold_bp=gate, f2_candidates=sample['rows'],
                scored=scored, quote_labeled=sample['quote'].sum(), common_labeled=valid.sum(),
                vwap_labeled=sample['vwap'].sum(), calibrated=n[ready].sum(),
                all_scores_calibrated=complete, selected=picked, selected_labeled=labeled,
                selected_old_inventory_positive=sample['old'][selected].sum(),
                selected_old_inventory_unknown=sample['unknown'][selected].sum(),
                selected_with_forecast=n[paired].sum(), paired_labeled=paired_n,
                near_opportunities=n[near].sum(), near_labeled=valid[near].sum(),
                near_selected=n[near & selected].sum(), near_fit_labeled=history_n[near].sum(),
                selected_bands=' '.join(map(str, BANDS[selected & (n > 0)])),
                top5_cutoff_score=sample['low'][selected & (n > 0)].min()
                    if gate is None and picked else np.nan,
                zero_opportunity=picked == 0 and (gate is None or complete),
                **metric_columns('expected_', means(np.nansum(pred[paired] * n[paired, None], axis=0), n[paired].sum())),
                **metric_columns('paired_expected_', means(np.nansum(pred[paired] * valid[paired, None], axis=0), paired_n)),
                **metric_columns('paired_actual_', means(sums[paired].sum(axis=0), paired_n)),
                **metric_columns('actual_', means(sums[selected].sum(axis=0), labeled))))

        if phase == 'oof':
            history_total += sums
            history_n += valid
            history_opportunities += n
            history_days += valid > 0
            last_day[valid > 0] = day
    return calibration, daily


def errors(group, paired):
    pred_prefix = 'paired_expected_' if paired else 'expected_'
    obs_prefix = 'paired_actual_' if paired else 'actual_'
    result = {}
    for metric in METRICS:
        pred, obs = group[pred_prefix + metric], group[obs_prefix + metric]
        delta = (pred - obs).dropna()
        usable = delta.index
        result.update({
            f'{metric}_paired_days': len(delta), f'{metric}_mean_forecast': pred.loc[usable].mean(),
            f'{metric}_mean_observed': obs.loc[usable].mean(), f'{metric}_bias': delta.mean(),
            f'{metric}_mae': delta.abs().mean(), f'{metric}_rmse': np.sqrt(delta.pow(2).mean()),
        })
    return result


def period_tables(calibration, opportunities):
    keys = ['phase', 'market', 'horizon']
    band_rows, policy_rows = [], []
    for key, group in calibration.groupby(keys + ['band'], sort=False):
        paired = group.ready & group.labeled.gt(0)
        band_rows.append(dict(zip(keys + ['band'], key, strict=True), days=len(group),
            candidates=group.candidates.sum(), labeled=group.labeled.sum(), forecast_days=group.ready.sum(),
            paired_labeled=group.loc[paired, 'labeled'].sum(), **errors(group, paired=False)))
    for key, group in opportunities.groupby(keys, sort=False):
        pivot = group.pivot(index='date', columns='policy', values='actual_net_bp')
        for policy, lane in group.groupby('policy', sort=False):
            ready = lane.all_scores_calibrated
            common_days = pivot.index.isin(lane.loc[ready, 'date'])
            retention_denominator = lane.loc[ready, 'scored'].sum()
            diff = interval(pivot.top5.where(common_days).tolist(), pivot[policy].where(common_days).tolist())
            bounds = diff['lags'].get('5', {}).get('ci95', [np.nan, np.nan])
            policy_rows.append(dict(zip(keys, key, strict=True), policy=policy, days=len(lane),
                eligible_evaluation_days=ready.sum(), no_selection_days=lane.zero_opportunity.sum(),
                f2_candidates=lane.f2_candidates.sum(), scored=lane.scored.sum(),
                selected=lane.selected.sum(), selected_labeled=lane.selected_labeled.sum(),
                paired_labeled=lane.paired_labeled.sum(), near_opportunities=lane.near_opportunities.sum(),
                selected_ready=lane.loc[ready, 'selected'].sum(), ready_scored=retention_denominator,
                selection_rate_ready=(lane.loc[ready, 'selected'].sum() / retention_denominator
                                      if retention_denominator else np.nan),
                mean_actual_net_bp=lane.actual_net_bp.mean(),
                mean_actual_net_bp_ready=lane.loc[ready, 'actual_net_bp'].mean(),
                paired_top5_days=diff['n'], vs_top5_net_bp=diff['mean'],
                vs_top5_hac5_low_bp=bounds[0], vs_top5_hac5_high_bp=bounds[1],
                **errors(lane, paired=True)))
    return pd.DataFrame(band_rows), pd.DataFrame(policy_rows)


def run(args):
    account, control, output, objects, scope = verify_context(
        args, run_name='intraday-n09-p4', output_limit=OUTPUT_LIMIT)
    if account != 'wangly' or not 1 <= args.workers <= scope['cores']:
        raise ValueError('Use wangly with bounded reader concurrency')
    control.mkdir(exist_ok=True)
    start, cpu = monotonic(), process_time()
    roots = {market: (output.parent / ROOTS[0] / lane / 'summary.json', digest)
             for market, (lane, digest) in BASE.items()}
    roots['close'] = output.parent / ROOTS[1] / 'summary.json', CLOSE_SHA
    sources = {key: dict(path=str(path), sha256=digest) for key, (path, digest) in roots.items()}
    indices = {key: signed_value(rec) for key, rec in sources.items()}
    inventory = indices['sse']['r09_inventory_sidecar']
    if inventory['sha256'] != INVENTORY_SHA or inventory != indices['close']['r09_inventory_sidecar']:
        raise ValueError('Inventory correction identity differs')
    months = sorted(indices['close']['files'])
    if len(months) != 28 or any(sorted(index['files']) != months for index in indices.values()):
        raise ValueError('Expected 28 common months')
    identity = dict(schema=VERSION, revision=args.revision, sources=sources, inventory=inventory,
        gates_bp=list(GATES_BP), near_bp=NEAR_BP, min_history_days=MIN_HISTORY_DAYS,
        fitted_phase='oof', reference_top_fraction=.05, benchmark_month=args.benchmark_month)
    emit('n09_start', identity=identity, scope=scope, workers=args.workers, python=platform.python_version(),
         numpy=np.__version__, pandas=pd.__version__, pyarrow=pyarrow.__version__)
    if not args.benchmark_month:
        saved = read_signed_checkpoint(output / 'summary.json', identity)
        if saved is not None:
            value, receipt = saved
            for rec in value['files'].values():
                target = Path(rec['path'])
                if ObjectPublication.for_path(target).readback_sha256(target) != rec['sha256']:
                    raise ValueError(f'Published calibration differs: {target}')
            emit('n09_reused', receipt=receipt, wall_seconds=monotonic() - start)
            return

    new = signed_frame(inventory, objects, ['date', 'code'])
    if len(new) != 2751 or new.duplicated().any():
        raise ValueError('Invalid R05 inventory sidecar')
    additions = new.groupby('date').code.agg(set).to_dict()
    selected = [args.benchmark_month] if args.benchmark_month else months
    if not set(selected) <= set(months):
        raise ValueError('Benchmark outside the signed calendar')
    events, bytes_in = {}, inventory['bytes']
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        batches = pool.map(lambda month: read_month(month, indices, additions, objects), selected)
        for month, (data, size) in zip(selected, batches, strict=True):
            events.update(data)
            bytes_in += size
            emit('n09_month', month=month, source_bytes=size, lane_days=len(data))
    read_seconds = monotonic() - start
    dates = sorted({day for _, _, day in events})
    if not args.benchmark_month:
        phase_counts = Counter(map(phase_of, dates))
        if phase_counts != dict(oof=308, seen=176, unseen=82) or sum(x['rows'] for x in events.values()) != 2225268:
            raise ValueError('R01 period or label counts differ')
    if len(events) != len(dates) * len(BASE) * len(HORIZONS):
        raise ValueError('Market/horizon calendars differ')
    rows, days = [], []
    for market in BASE:
        for horizon in HORIZONS:
            band_rows, policy_rows = evaluate_cell(events, dates, market, horizon)
            rows.extend(band_rows)
            days.extend(policy_rows)
    calibration, daily = pd.DataFrame(rows), pd.DataFrame(days)
    fitted = calibration.fit_last_label_date.ne('')
    if not calibration.loc[fitted, 'fit_last_label_date'].lt(calibration.loc[fitted, 'date']).all():
        raise ValueError('Calibration used a same-day or later label')
    if not calibration.loc[calibration.phase.ne('oof'), 'fit_last_label_date'].le(PHASES['oof'][1]).all():
        raise ValueError('Post-development forecasts used a held-out label')
    estimates = calibration.loc[calibration.ready]
    if not np.allclose(estimates.expected_gross_bp - estimates.expected_cost_bp, estimates.expected_net_bp,
                       atol=1e-10, rtol=0):
        raise ValueError('Forecast gross − cost does not reconcile to net')
    band_period, gate_period = period_tables(calibration, daily)
    tables = dict(calibration=calibration, period_errors=band_period,
                  daily_opportunities=daily, period_opportunities=gate_period)
    emit('n09_tables', dates=len(dates), candidates=sum(x['rows'] for x in events.values()),
         rows={name: len(table) for name, table in tables.items()}, source_bytes=bytes_in,
         read_seconds=read_seconds, wall_seconds=monotonic() - start, cpu_seconds=process_time() - cpu)
    if args.benchmark_month:
        return

    files, saved_bytes = {}, 0
    for name, table in tables.items():
        local = control / f'{name}.csv'
        table.to_csv(local, index=False, float_format='%.12g', encoding='utf-8', lineterminator='\n')
        saved_bytes += local.stat().st_size
        if saved_bytes > OUTPUT_LIMIT:
            raise ValueError('Calibrated tables exceed admitted output budget')
        files[name] = dict(publish(local, output / local.name, objects), rows=len(table))
        local.unlink()
    summary = control / 'summary.json'
    value = dict(identity=identity, files=files, source_bytes=bytes_in, dates=len(dates),
                 start=dates[0], end=dates[-1], phase_days=dict(phase_counts))
    receipt = seal_json(summary, output / summary.name, value, objects)
    summary.unlink()
    emit('n09_signed', receipt=receipt, files=files, wall_seconds=monotonic() - start,
         cpu_seconds=process_time() - cpu)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', required=True, type=Path)
    parser.add_argument('--workers', default=4, type=int)
    parser.add_argument('--benchmark-month')
    run(parser.parse_args())
