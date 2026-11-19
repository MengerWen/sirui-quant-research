"""Reconcile fixed and dynamically selected R05 tails against the signed fee ledger."""
from argparse import ArgumentParser
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import asdict
from multiprocessing import get_context
from pathlib import Path
from time import monotonic, process_time

import _bootstrap
import numpy as np
import pandas as pd

from algobench.ml.baseline_fill_rules import BUY_FEE, SELL_FEE
from baseline_base_evaluation import Configuration, HORIZONS, TOLERANCE, base_path, evaluate, verify_rows
from baseline_base_sources import build_price_days, model_days, read_price_sources, schedule_inputs
from baseline_fill_inputs import FillInputs
from run_baseline_base_position import emit, read_artifact, seal_json, verified_payload
from run_baseline_fill_rules import verify_context
from run_intraday_execution_pilot import MANIFESTS
from run_intraday_r05_attribution import interval, read_signed_checkpoint, signed_frame, signed_json


BASELINE_SHA = '22ae75d9a44901deed1784deb9c301b88be1f0dd92bf844d4a759ceabe8c3035'
BASELINE_ROOT = 'wangly-csi2000-base-position-20261116-fees-01a1e361'
FEES = (BUY_FEE, SELL_FEE)
SUM_FIELDS = ('planned', 'entered', 'closed_entry', 'delayed_entry', 'closed_gross',
              'terminal_gross', 'retired_gross', 'buy_fees', 'sell_fees')
WORK = None


def prepared(root, market, dates, objects, imported):
    path = root / f'{market}-csi2000-base-position-20261116-01a1e30d/prepare/manifest.json'
    if imported is None:
        data = signed_json(path, MANIFESTS[market])
        load = lambda record: signed_frame(record, objects)
    else:
        import json
        from hashlib import sha256

        raw = (imported / f'manifest-{market}.json').read_bytes()
        if sha256(raw).hexdigest() != MANIFESTS[market]:
            raise ValueError('Transferred prepare manifest differs')
        data = json.loads(raw)
        load = lambda record: read_artifact(record, imported)
    prep = verified_payload(data)
    if prep['identity']['account'] != market or prep['identity']['dates'] != dates:
        raise ValueError('Frozen prepare calendar or market differs')
    by_name = {Path(item['path']).name: item for item in prep['artifacts']}
    names = [f'signals-{market}-{month}.parquet' for month in sorted({day[:7] for day in dates})]
    carry = f'carry-{market}.parquet'
    if len(by_name) != len(prep['artifacts']) or by_name.keys() != set(names + [carry]):
        raise ValueError('Frozen prepare partition set differs')
    with ThreadPoolExecutor(4) as pool:
        frames = list(pool.map(load, (by_name[name] for name in names + [carry])))
    return pd.concat(frames[:-1], ignore_index=True), frames[-1]


def reduce_ledger(config, fixed):
    days, base, models, shanghai, nominal, codes, active, baseline = WORK
    started = process_time()
    audit = []
    rows = evaluate(config, days, base, models[config.horizon], shanghai, nominal, fee_rates=FEES,
                    entry_audit=audit, fixed_membership=fixed)
    verify_rows(rows, baseline['dates'], config, nominal)
    lookup = {row['date']: i for i, row in enumerate(rows)}
    aggregates = [[{side: dict.fromkeys((*SUM_FIELDS, 'selected', 'filled'), 0)
                    for side in ('long', 'short')} for _ in range(2)] for _ in rows]
    members = []
    for order in audit:
        market = int(not shanghai[order.index])
        detail = aggregates[lookup[order.date]][market][order.side]
        detail['selected'] += 1
        detail['filled'] += int(order.entered > 0)
        for name in SUM_FIELDS:
            detail[name] += getattr(order, name)
        member = {k: v for k, v in asdict(order).items() if k not in ('index', 'window_end')}
        members.append(dict(member, code=codes[order.index], market=market))
    results = []
    for i, row in enumerate(rows):
        b, a, fills = row['markets']
        selected = [row['selected_sh'], row['selected_sz']]
        for m in active:
            legs = aggregates[i][m]
            combined = {k: sum(leg[k] for leg in legs.values()) for k in legs['long']}
            if (combined['selected'], combined['filled']) != (selected[m], fills[m]):
                raise ValueError(f'Leg counts differ on {config.key}, {row["date"]}, {m}')
            gross = combined['closed_gross'] + combined['retired_gross'] + combined['terminal_gross']
            fees = combined['buy_fees'] + combined['sell_fees']
            np.testing.assert_allclose((combined['entered'], gross, fees), row['trading'][m], **TOLERANCE)
            np.testing.assert_allclose(b[m], baseline['base']['equal'][i][m], **TOLERANCE)
            if not fixed and config.strategy in ('L', 'A'):
                signed = baseline['series'][config.key][i]
                if (selected[m], fills[m]) != (signed[2 + m], signed[4 + m]):
                    raise ValueError(f'Signed selection or fill count differs on {config.key}, {row["date"]}, {m}')
                np.testing.assert_allclose(row['trading'][m], baseline['trading'][config.key][i][m], **TOLERANCE)
                np.testing.assert_allclose(a[m], signed[m], **TOLERANCE)
            results.append(dict(date=row['date'], market=m, stage=row['stage'], config=config.key,
                                base=b[m], addition=a[m], legs=legs))
    return results, members, process_time() - started


def summarize_ledger(results):
    def amount(values):
        return values['closed_gross'] + values['terminal_gross'] + values['retired_gross']

    def measures(values):
        net = amount(values) - values['buy_fees'] - values['sell_fees']
        return dict(**values, gross=amount(values), net=net,
                    entered_net_bp=np.divide(net, values['entered'].where(values['entered'] > 0)) * 1e4,
                    planned_net_bp=np.divide(net, values['planned'].where(values['planned'] > 0)) * 1e4)

    records = []
    frame = pd.DataFrame(results)
    for market, group in frame.groupby('market'):
        long, short = (pd.DataFrame(group.legs.map(lambda x: x[side]).tolist(), index=group.index)
                       for side in ('long', 'short'))
        parts = {'long': measures(long), 'short': measures(short), 'total': measures(long + short)}
        for phase in ('all', 'oof', 'test_seen', 'test_unseen'):
            keep = np.ones(len(group), dtype=bool) if phase == 'all' else group.stage.eq(phase)
            for side, values in parts.items():
                records.append(dict(market=int(market), phase=phase, side=side, dates=int(sum(keep)),
                    totals={k: float(v[keep].sum()) for k, v in values.items() if not k.endswith('_bp')},
                    stats={k: interval(np.zeros(int(sum(keep))), v[keep].to_numpy())
                           for k, v in values.items() if k.endswith('_bp')}))
    return records


def membership_changes(fixed, actual):
    keys = ('date', 'market', 'code', 'side')
    rows = [{tuple(row[k] for k in keys): row for row in source} for source in (fixed, actual)]
    return [dict(zip(keys, key), fixed=rows[0].get(key), actual=rows[1].get(key))
            for key in sorted(rows[0].keys() ^ rows[1].keys())]


def run(args):
    account, control, output, objects, scope = verify_context(
        args, run_name='intraday-r05-followup', output_limit=48 << 20)
    if account != 'wangly':
        raise ValueError('The signed joint benchmark and cross-market L1 belong to wangly')
    control.mkdir(exist_ok=True)
    root = Path.home() / 'hdd-store/outputs/sirui'
    start = monotonic()
    baseline = signed_json(root / BASELINE_ROOT / 'market-comparison.json', BASELINE_SHA)
    dates, members, snapshots, plan, _ = schedule_inputs()
    if dates != baseline['dates'] or baseline['fees'] != dict(zip(('buy', 'sell'), FEES)):
        raise ValueError('Calendar or fee rates differ from the signed replay')
    full_codes = sorted(set().union(*members.values()))
    codes = [c[:6] for c in full_codes]
    shanghai = np.asarray([c.endswith('.XSHG') for c in full_codes])
    active = (0, 1) if args.shanghai_import else (1,)
    stages = dict(zip(dates, baseline['stages'], strict=True))
    active_manifests = {key: MANIFESTS[key] for key in
                        (('wenjie', 'wangly') if args.shanghai_import else ('wangly',))}
    identity = dict(schema='intraday-r05-followup-ledger-v1', revision=args.revision,
                    baseline=BASELINE_SHA, prepares=active_manifests)
    target = output / 'ledger'
    jobs = [(Configuration('equal', 'separate', h, s, q), fixed)
            for h in HORIZONS for s, q in (('L', 5), ('S', 5), ('A', 10)) for fixed in (False, True)]
    keys = {f'{cfg.key}-{("fixed" if fixed else "account")}': (cfg, fixed) for cfg, fixed in jobs}
    ready = {name: read_signed_checkpoint(target / f'{name}.json', identity) for name in keys}
    if all(ready.values()):
        old_index = read_signed_checkpoint(target / 'summary.json', identity)
        if old_index is not None:
            index, receipt = old_index
            if index['files'] != {name: item[1] for name, item in ready.items()}:
                raise ValueError('Ledger index does not match the verified objects')
            emit('ledger_reused', files=len(ready), receipt=receipt, seconds=monotonic() - start)
            return
    frames = [prepared(root, account, dates, objects, None)]
    if args.shanghai_import:
        frames.append(prepared(root, 'wenjie', dates, objects, args.shanghai_import))
    prices, l1 = read_price_sources(FillInputs(account, control), sorted(
        set(dates) | {row['snapshot_date'] for row in plan}), codes)
    days = build_price_days(prices, codes, dates, members, snapshots, plan, stages)
    del prices
    nominal = baseline['nominal']
    base = base_path(days, 'equal', nominal, market=(~shanghai).astype(np.int8), fee_rates=FEES)
    models = model_days(*(pd.concat(group, ignore_index=True) for group in zip(*frames, strict=True)), days, codes)
    del frames
    global WORK
    WORK = days, base, models, shanghai, nominal, codes, active, baseline
    files, summaries = {}, {}
    pairs = [(f'{config.key}-account', f'{config.key}-fixed') for config, _ in jobs[::2]]
    todo = {name for pair in pairs if not all(ready[name] for name in pair) for name in pair}
    with ProcessPoolExecutor(max_workers=max(1, len(todo)), mp_context=get_context('fork')) as pool:
        future = {name: pool.submit(reduce_ledger, *keys[name]) for name in sorted(todo)}
        for account_key, fixed_key in pairs:
            if account_key not in todo:
                for name in (account_key, fixed_key):
                    data, files[name] = ready[name]
                    summaries[name] = summarize_ledger(data['rows'])
                continue
            account_result, account_members, account_cpu = future.pop(account_key).result()
            fixed_result, frozen_members, fixed_cpu = future.pop(fixed_key).result()
            changes = membership_changes(frozen_members, account_members)
            for name, result, cpu in ((account_key, account_result, account_cpu),
                                      (fixed_key, fixed_result, fixed_cpu)):
                data = dict(identity=identity, rows=result, cpu_seconds=cpu)
                if name == account_key:
                    data['selection_differences'] = changes
                summaries[name] = summarize_ledger(result)
                if ready[name] is None:
                    files[name] = seal_json(control / f'{name}.json', target / f'{name}.json', data, objects)
                else:
                    saved, files[name] = ready[name]
                    if saved['rows'] != result or saved.get('selection_differences') != data.get('selection_differences'):
                        raise ValueError(f'Resumed ledger differs: {name}')
                emit('ledger_configuration', config=name, rows=len(result), receipt=files[name])
    result = dict(identity=identity, files=files, summary=summaries, dates=dates, scope=scope,
                  nominal=nominal, reference=l1, wall_seconds=monotonic() - start)
    receipt = seal_json(control / 'ledger-summary.json', target / 'summary.json', result, objects)
    emit('ledger_complete', receipt=receipt, seconds=monotonic() - start)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', type=Path, required=True)
    parser.add_argument('--shanghai-import', type=Path)
    run(parser.parse_args())
