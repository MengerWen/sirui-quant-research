"""Measure R03 opening inventory and equal-cash long selection from signed B0 inputs."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa

from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.ml.baseline_base_position import market_value
from algobench.ml.baseline_fill_rules import BUY_FEE
from algobench.ml.contracts import ContractError
from baseline_base_evaluation import HORIZONS, SORTING, WEIGHTS, base_path, select_market
from baseline_base_sources import build_price_days, read_price_sources, schedule_inputs
from baseline_fill_inputs import FillInputs
from replay_baseline_d2e_fills import ROOT, publish, scope_sample
from run_baseline_base_position import digest, verified_payload, emit
from run_baseline_fill_rules import verify_context


SCHEMA = 'r03-stock-coverage-v1'
QS = (5, 10, 15)
CAPITAL = 200_000_000
ANCHOR = CAPITAL / 2
MAX_OUTPUT = 200 << 20
SCOPES = ('all', 'SSE', 'SZSE')
ACTUAL_FIELDS = ('actual_buy_shares', 'actual_cash_spent_yuan', 'actual_round_trip_shares')
RECEIPT = ROOT / 'reports/2026-11/2026-11-16-csi2000-baseline-implementation-evidence/run-receipt.json'


def require(condition, message):
    if not condition:
        raise ContractError(message)


def read_sources(east_import, control, pilot):
    receipt = json.loads(RECEIPT.read_bytes())
    for name, expected in receipt['science']['sources'].items():
        if name.startswith('decisions/'):
            historical = subprocess.check_output(['git', 'show', f"{receipt['science']['revision']}:{name}"])
            actual = sha256(historical).hexdigest()
        else:
            actual = digest(ROOT / name)
        require(actual == expected, f'Signed baseline source differs: {name}')
    source = Path(receipt['path'])
    publication = ObjectPublication.for_path(source)
    aggregate, identity = publication.read_json(source, with_sha256=True)
    require(identity == receipt['sha256'] and aggregate['identity']['science'] == receipt['science'],
            'Signed base path identity differs')
    dates, members, snapshots, plan, pending = schedule_inputs()
    pilot_dates = {dates[0], dates[1], dates[2]}
    if pilot:
        adjust = dates.index(plan[1]['execution_date'])
        pilot_dates.update(dates[adjust - 1:adjust + 2])
        dates = dates[:adjust + 2]
        plan = [step for step in plan if step['execution_date'] <= dates[-1]]
    selected_dates = sorted(pilot_dates) if pilot else dates
    months = sorted({d[:7] for d in selected_dates})
    west_path = source.parent / 'prepare/manifest.json'
    west, west_sha = publication.read_json(west_path, with_sha256=True)
    east_path = east_import / 'manifest-wenjie.json'
    east_sha = digest(east_path)
    require({'wangly': west_sha, 'wenjie': east_sha} == receipt['manifest_sha256'],
            'Signed market manifest digest differs')
    west, east = verified_payload(west), verified_payload(json.loads(east_path.read_bytes()))
    require(west['stages'] == east['stages'] and len(west['stages']) == 566,
            'Signed market calendars differ')
    for account, manifest in (('wangly', west), ('wenjie', east)):
        require(manifest['identity']['account'] == account
                and manifest['identity']['science'] == receipt['science'], 'Market science differs')
    signal_records = {}
    for account, document in (('wangly', west), ('wenjie', east)):
        records = {Path(r['path']).stem[-7:]: r for r in document['artifacts']
                   if Path(r['path']).name.startswith('signals-' + account)}
        require(set(records) == {d[:7] for d in west['stages']}, f'Incomplete signal shards: {account}')
        signal_records[account] = {month: records[month] for month in months}
    inputs = FillInputs('wangly', control)
    require(west['identity']['signed'] == inputs.identity, 'Market preparation and price inputs differ')
    price_dates = sorted(set(dates) | {row['snapshot_date'] for row in plan})
    full_codes = sorted(set().union(*members.values()))
    codes = [s[:6] for s in full_codes]
    require(len(set(codes)) == len(codes), 'Market identifiers overlap')
    prices, reference = read_price_sources(inputs, price_dates, codes)
    stage = {d: west['stages'][d] for d in dates}
    days = build_price_days(prices, codes, dates, members, snapshots, plan, stage)
    books = {w: base_path(days, w, 1.) for w in WEIGHTS}
    for weight in WEIGHTS:
        expected = {r['date']: r['base'] for r in aggregate['daily']
                    if r['config'] == f'{weight}-combined-morning-L-5'}
        np.testing.assert_allclose([b.value for b in books[weight]], [expected[d] for d in dates],
                                   rtol=1e-10, atol=1e-12)
    emit('sources', price_rows=len(prices), dates=len(dates), evaluated=len(selected_dates),
         pending_weight_events=pending, stage_counts=dict(Counter(stage[d] for d in selected_dates)),
         scope=scope_sample())
    return (days, books, codes, np.array([s.endswith('.XSHG') for s in full_codes]), selected_dates,
            signal_records, {'baseline': receipt, 'price_records': reference})


def read_signal(record, east_import, control):
    source = Path(record['path'])
    if 'signals-wenjie-' in source.name:
        local = east_import / source.name
        require(not local.is_symlink() and local.stat().st_size == record['bytes']
                and digest(local) == record['sha256'], f'Shanghai input failed readback: {local}')
        return pd.read_parquet(local, columns=['date', 'code', 'horizon', 'score'])
    with TemporaryDirectory(prefix='signal-read-', dir=control) as directory:
        local = Path(directory) / source.name
        ObjectPublication.for_path(source).stage_verified(
            source, local, expected_sha256=record['sha256'], maximum_bytes=record['bytes'])
        return pd.read_parquet(local, columns=['date', 'code', 'horizon', 'score'])


def opening_inventory(day, previous, current):
    """Economic units stay continuous through corporate actions. Sellable shares do not grow on buys."""
    held = np.minimum(previous, current)
    return np.where(day.executable, held, 0.)


def stock_rows(day, books, at, codes, shanghai, horizon, sorting, scores):
    admitted = day.members & np.isfinite(scores)
    groups = {q: select_market(scores, admitted, shanghai, q / 100, side='long', sorting=sorting)
              for q in QS}
    top = groups[QS[-1]]
    require(len(top) and all(np.isin(indices, top).all() for indices in groups.values()),
            f'Non-nested selection on {day.date}/{horizon}/{sorting}')
    price = day.opening[top] / day.factors[top]
    can_price = day.executable[top] & np.isfinite(price) & (price > 0)
    frame = pd.DataFrame(dict(date=day.date, stage=day.stage, horizon=horizon, sorting=sorting,
                              code=codes[top], market=np.where(shanghai[top], 'SSE', 'SZSE'),
                              score=scores[top], opening_price_yuan=price, opening_executable=can_price))
    totals = {}
    for weight, path in books.items():
        current = path[at].units
        previous = path[at - 1].units if at else np.zeros_like(current)
        old = opening_inventory(day, previous, current)
        frame[f'{weight}_held_shares'] = current[top] * day.factors[top] * ANCHOR
        frame[f'{weight}_old_shares'] = old[top] * day.factors[top] * ANCHOR
        frame[f'{weight}_holding_yuan'] = np.where(current[top] > 0, current[top] * day.opening[top], 0.) * ANCHOR
        frame[f'{weight}_old_yuan'] = np.where(old[top] > 0, old[top] * day.opening[top], 0.) * ANCHOR
        totals[weight] = {'all': market_value(current, day.opening) * ANCHOR,
                          'SSE': market_value(current[shanghai], day.opening[shanghai]) * ANCHOR,
                          'SZSE': market_value(current[~shanghai], day.opening[~shanghai]) * ANCHOR}
    for q, indices in groups.items():
        selected = np.isin(top, indices)
        frame[f'selected_q{q}'] = selected
        cash = np.where(selected, ANCHOR / len(indices), np.nan)
        notional = cash / (1 + BUY_FEE)
        frame[f'cash_budget_q{q}_yuan'] = cash
        frame[f'buy_plan_q{q}_yuan'] = notional
        frame[f'buy_plan_q{q}_shares'] = notional / np.where(can_price, price, np.nan)
        for weight in WEIGHTS:
            frame[f'{weight}_round_trip_q{q}_shares'] = np.minimum(
                frame[f'buy_plan_q{q}_shares'].fillna(0), frame[f'{weight}_old_shares']).where(selected)
            frame[f'{weight}_round_trip_q{q}_yuan'] = np.minimum(notional, frame[f'{weight}_old_yuan'])
    for field in ACTUAL_FIELDS:
        frame[field] = pd.Series(pd.NA, index=frame.index, dtype='Float64')
    return frame, totals, {'all': int(admitted.sum()), 'SSE': int((admitted & shanghai).sum()),
                           'SZSE': int((admitted & ~shanghai).sum())}


def concentration(values):
    total = values.sum()
    if not total:
        return np.nan, np.nan, np.nan
    weight = np.sort(values)[::-1] / total
    return float(weight[:5].sum()), float(weight[:10].sum()), float(weight @ weight)


def aggregate_stock(frame, totals, pools):
    keys = frame.iloc[0][['date', 'stage', 'horizon', 'sorting']].to_dict()
    rows = []
    for q in QS:
        selected = frame.loc[frame[f'selected_q{q}']]
        for scope in SCOPES:
            part = selected if scope == 'all' else selected.loc[selected.market.eq(scope)]
            cash = part[f'cash_budget_q{q}_yuan'].sum()
            buy = part[f'buy_plan_q{q}_yuan'].sum()
            for weight in WEIGHTS:
                old = part[f'{weight}_old_yuan'].to_numpy()
                matched = part[f'{weight}_round_trip_q{q}_yuan'].to_numpy()
                amount = matched.sum()
                shares = part[f'{weight}_round_trip_q{q}_shares'].sum()
                top5, top10, hhi = concentration(old)
                rt_top5, _, rt_hhi = concentration(matched)
                base = totals[weight]['all']
                rows.append(dict(**keys, scope=scope, weight=weight, q=q, pool_count=pools[scope],
                                 selected_count=len(part), held_count=int(part[f'{weight}_held_shares'].gt(0).sum()),
                                 old_stock_count=int((old > 0).sum()), old_shares=part[f'{weight}_old_shares'].sum(),
                                 unpriced_count=int((~part.opening_executable).sum()),
                                 base_stock_open_yuan=base, market_base_stock_open_yuan=totals[weight][scope],
                                 selected_holding_yuan=part[f'{weight}_holding_yuan'].sum(),
                                 selected_holding_weight_of_portfolio_stocks=part[f'{weight}_holding_yuan'].sum() / base,
                                 selected_old_yuan=old.sum(), old_weight_of_portfolio_stocks=old.sum() / base,
                                 selected_plan_budget_weight=len(part) / len(selected),
                                 initial_cash_ratio=.5, cash_ratio_at_open_excluding_base_cash=ANCHOR / (base + ANCHOR),
                                 cash_use_rate=1., old_use_rate=1.,
                                 cash_available_yuan=ANCHOR if scope == 'all' else np.nan,
                                 planned_cash_budget_yuan=cash, planned_buy_notional_yuan=buy,
                                 actual_buy_shares=np.nan, actual_cash_spent_yuan=np.nan, actual_round_trip_shares=np.nan,
                                 round_trip_upper_shares=shares, round_trip_upper_yuan=amount,
                                 unmatched_buy_plan_yuan=buy - amount, match_fraction_of_buy_plan=amount / buy if buy else np.nan,
                                 no_old_buy_plan_yuan=part.loc[old == 0, f'buy_plan_q{q}_yuan'].sum(),
                                 old_top5_share=top5, old_top10_share=top10, old_hhi=hhi,
                                 matched_top5_share=rt_top5, matched_hhi=rt_hhi,
                                 score_median=part.score.median() if len(part) else np.nan))
    return rows


def quantiles(series):
    values = series.dropna()
    return {name: float(values.quantile(p)) if len(values) else None
            for name, p in [('min', 0), ('p10', .1), ('p50', .5), ('p90', .9), ('max', 1)]}


def summarize(daily):
    keys = ['horizon', 'sorting', 'q', 'scope', 'weight']
    metrics = ['selected_count', 'old_stock_count', 'selected_old_yuan', 'old_weight_of_portfolio_stocks',
               'round_trip_upper_yuan', 'match_fraction_of_buy_plan', 'unmatched_buy_plan_yuan',
               'no_old_buy_plan_yuan', 'old_top5_share', 'old_top10_share', 'old_hhi', 'matched_top5_share']
    daily['strong_signal_day'] = False
    daily['tight_inventory_day'] = False
    daily['pool_equivalent_initial_cash_ratio'] = np.nan
    eligible = daily.selected_count.gt(0) & daily.date.ne(daily.date.min())
    all_selected = daily.scope.eq('all')
    equivalent = daily.loc[all_selected, 'selected_old_yuan'] / ANCHOR
    daily.loc[all_selected, 'pool_equivalent_initial_cash_ratio'] = (
        equivalent * (1 + BUY_FEE) / (1 + equivalent * (1 + BUY_FEE)))
    distributions, examples = [], []
    for group_key, part in daily.loc[eligible].groupby(['stage', *keys], sort=True):
        strong = part.score_median.ge(part.score_median.quantile(.9))
        tight = part.match_fraction_of_buy_plan.le(part.match_fraction_of_buy_plan.quantile(.1))
        daily.loc[part.index, 'strong_signal_day'] = strong
        daily.loc[part.index, 'tight_inventory_day'] = tight
        group = dict(zip(['stage', *keys], group_key, strict=True))
        group['q'] = int(group['q'])
        distributions.append(dict(**group, days=len(part), strong_days=int(strong.sum()),
                                  tight_days=int(tight.sum()), both_days=int((strong & tight).sum()),
                                  old_top5_over_half_days=int(part.old_top5_share.gt(.5).sum()),
                                  quantiles={k: quantiles(part[k]) for k in metrics},
                                  strong_quantiles={k: quantiles(part.loc[strong, k]) for k in metrics}))
        if group['scope'] == 'all':
            diagnostics = part.loc[:, ['date', 'selected_count', 'old_stock_count', 'round_trip_upper_yuan',
                                       'match_fraction_of_buy_plan', 'old_top5_share', 'score_median']]
            examples.append(dict(**group, tight=diagnostics.nsmallest(3, 'match_fraction_of_buy_plan').replace({np.nan: None}).to_dict('records'),
                                 strong=diagnostics.nlargest(3, 'score_median').replace({np.nan: None}).to_dict('records')))
    calibration = daily.loc[eligible & all_selected & daily.stage.eq('oof') & daily.sorting.eq('separate')]
    ratios = {int(q): quantiles(part.pool_equivalent_initial_cash_ratio) for q, part in calibration.groupby('q')}
    suggested = {round(r[k] * 100) for q, r in ratios.items() for k in ('p10', 'p50', 'p90')}
    return dict(distributions=distributions, examples=examples, oof_cash_equivalent=ratios,
                candidate_cash_pct=sorted({max(1, n) for n in suggested} | {50}))


def replay_cash_grid(path, scenarios, stock_file):
    frame = pd.read_parquet(stock_file)
    for (date, horizon, sorting), part in frame.groupby(['date', 'horizon', 'sorting'], sort=False):
        for q, weight in product(QS, WEIGHTS):
            chosen = part.loc[part[f'selected_q{q}']]
            day = path.loc[(date, horizon, sorting, q, weight)]
            cash = CAPITAL * np.array(scenarios) / 100
            cap = chosen[f'{weight}_old_yuan'].to_numpy()
            planned = cash / (len(chosen) * (1 + BUY_FEE))
            inventory = cap[:, None] * (CAPITAL - cash) / ANCHOR
            matched = np.minimum(inventory, planned).sum(axis=0)
            if 50 in scenarios:
                expected = day.round_trip_upper_yuan
                np.testing.assert_allclose(matched[scenarios.index(50)], expected, rtol=1e-10, atol=1e-6)
                actual = chosen[f'{weight}_round_trip_q{q}_yuan'].sum()
                np.testing.assert_allclose(actual, expected, rtol=1e-10, atol=1e-6)
                require(len(chosen) == day.selected_count and int((cap > 0).sum()) == day.old_stock_count,
                        'Stock-day and daily counts differ after readback')
                np.testing.assert_allclose(chosen[f'cash_budget_q{q}_yuan'].sum(), day.planned_cash_budget_yuan)
            for pct, amount, max_value, per_stock in zip(scenarios, matched, cash, planned, strict=True):
                buy = per_stock * len(chosen)
                yield dict(date=date, stage=day.stage, horizon=horizon, sorting=sorting, weight=weight, q=q,
                           initial_cash_pct=pct, initial_stock_pct=100 - pct, cash_use_rate=1., old_use_rate=1.,
                           selected_count=len(chosen), old_stock_count=int((cap > 0).sum()),
                           planned_cash_budget_yuan=max_value, planned_buy_notional_yuan=buy,
                           round_trip_upper_yuan=amount, unmatched_buy_plan_yuan=buy - amount,
                           match_fraction_of_buy_plan=amount / buy)


def write_frame(frame, path):
    temporary = path.with_suffix('.partial')
    frame.to_parquet(temporary, index=False, compression='zstd')
    temporary.replace(path)


def run(args, control, output, objects, admission):
    started = time.monotonic()
    target = output / 'manifest.json'
    publication = ObjectPublication.for_path(target)
    previous = None if args.pilot else publication.read_json(target, optional=True)
    if previous is not None:
        require(previous['revision'] == args.revision and previous['schema'] == SCHEMA, 'Result identity differs')
        for record in previous['artifacts']:
            require(publication.readback_sha256(record['path']) == record['sha256'], 'Result shard hash differs')
        emit('complete_resume', artifacts=len(previous['artifacts']), seconds=time.monotonic() - started)
        return
    days, books, codes, shanghai, dates, records, source = read_sources(args.east_import, control, args.pilot)
    code_index = pd.Index(codes)
    day_index = {d.date: (i, d) for i, d in enumerate(days)}
    local = control / 'results'
    local.mkdir(exist_ok=True)
    artifacts, daily = [], []
    with ThreadPoolExecutor(max_workers=2) as readers:
        for month, west in records['wangly'].items():
            signals = pd.concat(readers.map(lambda r: read_signal(r, args.east_import, control),
                                           [west, records['wenjie'][month]]), ignore_index=True)
            require(signals.date.str.startswith(month).all() and np.isfinite(signals.score).all()
                    and not signals.duplicated(['date', 'horizon', 'code']).any(), f'Invalid B0 shard: {month}')
            frames = []
            for (date, horizon), part in signals.loc[signals.date.isin(dates)].groupby(['date', 'horizon'], sort=True):
                at, day = day_index[date]
                scores = part.set_index('code').score.reindex(code_index).to_numpy(float)
                require(np.isfinite(scores).sum() == len(part) and day.members[np.isfinite(scores)].all(),
                        f'B0 rows outside signed stock pool: {date}/{horizon}')
                for sorting in SORTING:
                    frame, totals, pools = stock_rows(day, books, at, code_index.to_numpy(), shanghai,
                                                      horizon, sorting, scores)
                    daily.extend(aggregate_stock(frame, totals, pools))
                    frames.append(frame)
            file = local / f'stock-days-{month}.parquet'
            month_frame = pd.concat(frames, ignore_index=True)
            write_frame(month_frame, file)
            artifacts.append(file)
            emit('month', month=month, stock_rows=len(month_frame), bytes=file.stat().st_size,
                 seconds=time.monotonic() - started)
    daily = pd.DataFrame(daily)
    require(len(daily) == len(dates) * len(HORIZONS) * len(SORTING) * len(QS) * len(WEIGHTS) * len(SCOPES)
            and sorted(daily.date.unique()) == dates
            and not daily.duplicated(['date', 'horizon', 'sorting', 'q', 'weight', 'scope']).any(),
            'Incomplete daily output grid')
    summary = summarize(daily)
    day_path = daily.loc[daily.scope.eq('all')].set_index(['date', 'horizon', 'sorting', 'q', 'weight'])
    scenario_rows = (row for file in artifacts for row in replay_cash_grid(day_path, summary['candidate_cash_pct'], file))
    scenarios = pd.DataFrame.from_records(scenario_rows)
    assert len(scenarios) == len(day_path) * len(summary['candidate_cash_pct'])
    file_data = {'daily.parquet': daily, 'cash-grid.parquet': scenarios}
    for name, frame in file_data.items():
        file = local / name
        write_frame(frame, file)
        artifacts.append(file)
    grouping = ['sorting', 'horizon', 'q', 'weight', 'initial_cash_pct', 'stage']
    summary['cash_grid_distributions'] = []
    for (sorting, horizon, q, weight, pct, stage), group in scenarios.loc[scenarios.date.ne(dates[0])].groupby(grouping):
        summary['cash_grid_distributions'].append(dict(
            sorting=sorting, horizon=horizon, q=int(q), weight=weight, cash_pct=int(pct), stage=stage,
            round_trip_upper_yuan=quantiles(group.round_trip_upper_yuan),
            match_fraction_of_buy_plan=quantiles(group.match_fraction_of_buy_plan)))
    summary_file = local / 'summary.json'
    durable_json(summary_file, summary)
    artifacts.append(summary_file)
    total_bytes = sum(f.stat().st_size for f in artifacts)
    require(total_bytes <= MAX_OUTPUT, 'R03 output exceeds admitted storage envelope')
    if not args.pilot:
        results = [publish(file, output / file.name, objects) for file in artifacts]
    else:
        results = [dict(path=str(file), bytes=file.stat().st_size, sha256=digest(file)) for file in artifacts]
    manifest = dict(schema=SCHEMA, revision=args.revision, pilot=args.pilot, python=sys.version,
                    dependency_versions={'numpy': np.__version__, 'pandas': pd.__version__, 'pyarrow': pa.__version__},
                    sources=source, signal_records=records, dates=dates, days=len(dates),
                    daily_rows=len(daily), cash_grid_rows=len(scenarios), admission=admission,
                    candidate_cash_pct=summary['candidate_cash_pct'], artifacts=results,
                    stage_counts=dict(Counter(day_index[d][1].stage for d in dates)),
                    seconds=time.monotonic() - started, scope=scope_sample())
    manifest_file = local / 'manifest.json'
    durable_json(manifest_file, manifest)
    result = publish(manifest_file, target, objects) if not args.pilot else {'path': str(manifest_file)}
    emit('complete', result=result, daily_rows=len(daily), cash_grid_rows=len(scenarios), bytes=total_bytes,
         seconds=time.monotonic() - started, scope=scope_sample())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', type=Path, required=True)
    parser.add_argument('--east-import', type=Path, required=True)
    parser.add_argument('--pilot', action='store_true')
    args = parser.parse_args()
    account, control, output, objects, admission = verify_context(args, run_name='r03', output_limit=MAX_OUTPUT)
    require(account == 'wangly', 'R03 needs the signed cross-market price source on wangly')
    control.mkdir(mode=0o700, exist_ok=True)
    pa.set_cpu_count(2)
    pa.set_io_thread_count(1)
    emit('admission', **admission)
    run(args, control, output, objects, admission)


if __name__ == '__main__':
    main()
