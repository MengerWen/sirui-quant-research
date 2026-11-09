"""Evaluate signed D24 Development comparison members with paired day-level evidence."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import gzip
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event

import numpy as np
import pandas as pd
import pyarrow as pa

import evaluate_szse344_d24 as evaluation
import prepare_szse344_d24 as preparation
import recompute_szse344_absolute_returns as d20
import report_szse344_d19 as report
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_comparison_metrics import apply_holm, market_strata
from algobench.ml.szse344_runtime import sha256
from run_szse344_d24 import GROUPS, OUTPUT, WORK
from sirui_trading_window import ActiveTimer
from verify_szse344_d24_development import emit, registered_inputs, w5


TASK = 'szse344-d24-p1-evaluate'
ADV = 'VAR-ACTIVITY-CAPACITY-001-01'


def read_adv(calendar, hot):
    directory = WORK/'input'
    audits = [json.loads((directory/f'native-{account}.json').read_text(encoding='utf-8'))
              for account in ('wangly', 'wenjie')]
    candidate = next(row for row in preparation.metadata()['candidates'] if row['variant_id'] == ADV)
    values, _, failures = preparation.load_candidates(audits, directory, [candidate], hot, set(calendar))
    if ADV not in values:
        raise ContractError(f'Signed ADV exposure is unavailable: {failures.get(ADV)}')
    return values[ADV]


def read_evaluation_inputs(collection, contract, days, signed, hot):
    calendar = collection['development']
    if len(calendar) != 425 or calendar[-1] > '2025-09-30':
        raise ContractError('Market-state calendar differs from Development')
    records = {row['date']: row['artifacts'] for row in collection['days'] if row['date'] in calendar}
    sample = {horizon: next(row['prediction'] for row in signed if row['horizon'] == horizon)
              for horizon in w5.HORIZONS}
    keys = {h: w5.v4.sources.read_frame(sample[h], columns=['date', 'code'])
            for h in w5.HORIZONS}
    for frame in keys.values():
        if frame.duplicated(['date', 'code']).any() or list(frame.date.drop_duplicates()) != days:
            raise ContractError('Signed Development prediction keys differ')
    by_horizon = {h: dict(tuple(frame.groupby('date', sort=False))) for h, frame in keys.items()}
    industry, caps, controls_receipt = report.industry_and_size(days)
    adv = read_adv(calendar, hot)
    adv_by_day = dict(tuple(adv.groupby(level=0, sort=False)))
    def read_day(day):
        close = w5.v4.sources.read_frame(records[day]['close'])
        if not close.date.eq(day).all():
            raise ContractError(f'Signed market-state label date differs: {day}')
        valid = close.loc[close.selection_eligible, 'mid_return'].to_numpy(float)
        mid = float(valid[np.isfinite(valid)].mean()) if np.isfinite(valid).any() else np.nan
        if day not in by_horizon['close']:
            return day, mid, None, None, None
        frames = dict(close=close, morning=w5.v4.sources.read_frame(records[day]['morning']))
        blocks = {h: d20.block_from_labels(frame, by_horizon[h][day], day, h) for h, frame in frames.items()}
        windows = records[day].get('windows')
        issue = None
        exposures = {}
        if windows is None:
            issue = 'missing signed windows binding'
        else:
            try:
                frame = w5.v4.sources.read_frame(windows, columns=evaluation.WINDOW_FIELDS)
                exposures = {h: evaluation.window_exposure(frame, day, h) for h in w5.HORIZONS}
            except (OSError, ValueError, RuntimeError) as error:
                issue = str(error)
        cap = caps.loc[day]
        volume = adv_by_day.get(day)
        if volume is not None:
            volume = volume.droplevel(0)
        for h, block in blocks.items():
            exposures[h] = exposures.get(h, pd.DataFrame(index=block.stock_codes)).assign(
                industry=industry[day], market_cap=cap, adv20=volume)
        return day, mid, blocks, exposures, issue

    with ThreadPoolExecutor(max_workers=8) as pool:
        values = list(pool.map(read_day, calendar))
    blocks = {h: [blocks[h] for _, _, blocks, _, _ in values if blocks is not None] for h in w5.HORIZONS}
    exposures = {h: {day: exposed[h] for day, _, _, exposed, _ in values if exposed is not None}
                 for h in w5.HORIZONS}
    missing = {day: issue for day, _, _, _, issue in values if issue is not None}
    mid = pd.Series({day: value for day, value, _, _, _ in values})
    strata, cutoff = market_strata(mid, contract.folds(calendar))
    states = ('nonnegative_high', 'nonnegative_low', 'negative_high', 'negative_low', 'unknown')
    return blocks, exposures, (industry, caps), strata, dict(
        market_cutoff=cutoff, market_days={key: int(strata.market_state.eq(key).sum()) for key in states},
        window_issues=missing, controls=controls_receipt)


def executions(profiles):
    fields = ('selected', 'admitted', 'priced', 'blocked', 'missing_exit', 'wins', 'losses', 'gain_sum', 'loss_sum')
    totals = {field: sum(row[field] for row in profiles.values()) for field in fields}
    wins, losses = totals['wins'], totals['losses']
    totals['winning_trades'] = wins/totals['priced'] if totals['priced'] else None
    totals['payoff'] = (totals['gain_sum']/wins)/(-totals['loss_sum']/losses) if wins and losses else None
    totals['blocked_share'] = totals['blocked']/totals['selected'] if totals['selected'] else None
    totals['missing_exit_share'] = totals['missing_exit']/totals['admitted'] if totals['admitted'] else None
    for field in ('counterparty_minus_mid', 'trade_p05'):
        values = [row[field] for row in profiles.values() if row[field] is not None]
        totals['mean_daily_'+field] = float(np.mean(values)) if values else None
    return totals


def short_summary(result):
    lanes = {
        key: {
            side: {name: item for name, item in values[side].items() if name != 'wealth'}
            for side in ('old', 'new', 'delta')
        } | {name: values[name] for name in ('daily', 'hac', 'paired_blocks', 'strata') if name in values}
        for key, values in result['lanes'].items()
    }
    profiles = {}
    for side, profile in result['profiles'].items():
        ranks = [row['rank_ic'] for row in profile['rank'].values() if row['rank_ic'] is not None]
        deciles = [[row['decile_returns'][i] for row in profile['rank'].values()
                    if row['decile_returns'][i] is not None] for i in range(10)]
        profiles[side] = dict(rank_ic=float(np.mean(ranks)) if ranks else None,
            decile_returns=[float(np.mean(values)) if values else None for values in deciles],
            execution=executions(profile['execution']),
            execution_A5={leg: executions({d: row[leg] for d, row in profile['execution_A5'].items()})
                          for leg in ('long', 'short')},
            L5_stock_concentration=profile['L5_stock_concentration'],
            mean_pick_replacement=float(np.mean(profile['replacement'][1:])))
    overlap = [row['jaccard'] for row in result['selection_changes'].values()]
    return dict(member_count=result['member_count'], lanes=lanes, profiles=profiles,
                mean_L5_pick_jaccard=float(np.mean(overlap)), prediction_delta=result['prediction_delta'],
                extra_cost_L5=result['extra_cost_L5'], extra_cost_A5=result['extra_cost_A5'],
                neutralized=result['neutralized'], trees=result['trees'], seeds=result['seeds'],
                members=result['members'])


def evaluate(hot, *, oof_sha, frozen_sha, timer):
    baseline, members, signed, contract, collection, days = registered_inputs()
    frozen = w5.v4.read_json(OUTPUT/'frozen-dedup.json', frozen_sha)
    oof = w5.v4.read_json(OUTPUT/'oof.json', oof_sha)
    if oof['status'] != 'complete' or oof['input_hash'] != baseline['identity']['input_hash']:
        raise ContractError('The signed P1 OOF inventory differs')
    main = set(oof['main_members'])
    active = [row for row in oof['receipts'] if row['id'] in main]
    if len(active) != len(main) or oof['seed_choice']['seeds'] not in (2, 5):
        raise ContractError('The signed P1 OOF inventory has incomplete main coverage')
    store = w5.first.Store(root=OUTPUT, control=WORK/'evaluation-receipts', hot=hot)
    w5.v4.sources.HOT = hot
    phases = []
    with d20.phase('comparison-inputs', phases):
        blocks, extras, controls, strata, exposure = read_evaluation_inputs(collection, contract, days, signed, hot)

    def run(horizon, pool):
        old = evaluation.load_ensemble_members(signed, blocks[horizon], members, horizon)
        futures = {}
        for scheme in ('joint', *GROUPS):
            if timer.is_set():
                raise w5.W5TimeLimit()
            rows = [row for row in active if row['comparison']['scheme'] == scheme]
            seeds = members['seeds'] if scheme == 'joint' else members['seeds'][:oof['seed_choice']['seeds']]
            left = {key: values for key, values in old.items() if key[1] in seeds}
            right = evaluation.load_ensemble_members(rows, blocks[horizon], members, horizon,
                        input_hash=frozen['schemes'][scheme]['input_hash'], seeds=seeds)
            futures[scheme] = pool.submit(evaluation.compare_member_sets, blocks[horizon], left, right,
                strata=strata, extra=extras[horizon], controls=controls)
        results = {}
        for scheme, future in futures.items():
            if timer.is_set():
                raise w5.W5TimeLimit()
            result = future.result()
            bound = dict(scheme=scheme, horizon=horizon, dates=days, strata=strata.to_dict(orient='list'),
                         oof_sha=oof_sha, frozen_sha=frozen_sha, result=result)
            local = hot/f'comparison-{scheme}-{horizon}.json.gz'
            local.write_bytes(gzip.compress(json.dumps(bound, ensure_ascii=False, allow_nan=False).encode('utf-8'),
                                             compresslevel=3, mtime=0))
            receipt = store.publish(local, OUTPUT/local.name)
            local.unlink()
            results[scheme] = dict(artifact=receipt, **short_summary(result))
            emit('comparison_signed', scheme=scheme, horizon=horizon, artifact=receipt)
        return results

    with d20.phase('paired-comparisons', phases):
        with ProcessPoolExecutor(max_workers=8, mp_context=multiprocessing.get_context('spawn')) as pool:
            with ThreadPoolExecutor(max_workers=2) as read_pool:
                jobs = {horizon: read_pool.submit(run, horizon, pool) for horizon in w5.HORIZONS}
                comparisons = {horizon: job.result() for horizon, job in jobs.items()}
    adjusted = apply_holm({(scheme,horizon): item for horizon, schemes in comparisons.items()
                           for scheme, item in schemes.items()})
    result = dict(status='complete', days=days, comparisons=comparisons, holm=adjusted, exposure=exposure,
                  oof_sha=oof_sha, frozen_sha=frozen_sha, phases=phases, seed_choice=oof['seed_choice'],
                  test_payloads_read=0, sql_queries=0, training_calls=0)
    receipt = store.put('comparison-result.json', result)
    emit('complete', artifact=receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--oof-sha', required=True)
    parser.add_argument('--frozen-sha', required=True)
    parser.add_argument('--remaining-seconds', type=float, required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    scope = w5.queue.scope_path()
    quota, period = map(int, (scope/'cpu.max').read_text().split())
    if (os.getuid() != 1007 or revision != args.revision or quota != 16*period
            or int((scope/'memory.max').read_text()) > 100 << 30 or int((scope/'memory.swap.max').read_text())
            or subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all']).strip()):
        raise ContractError('P1 comparison runtime identity differs')
    if not 0 < args.remaining_seconds <= 30*3600:
        parser.error('invalid active P1 budget')
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    expired = Event()
    timer = ActiveTimer(args.remaining_seconds, expired.set)
    timer.start()
    try:
        emit('admission', revision=revision, **w5.first.admission(task=TASK))
        with TemporaryDirectory(dir=WORK, prefix='evaluation-') as folder:
            evaluate(Path(folder), oof_sha=args.oof_sha, frozen_sha=args.frozen_sha, timer=expired)
    finally:
        timer.cancel()


if __name__ == '__main__':
    main()
