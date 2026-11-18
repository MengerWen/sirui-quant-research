"""Replay R02 on signed Development signals and bounded official snapshots."""
from argparse import ArgumentParser
import ast
from collections import Counter
from hashlib import file_digest
from itertools import combinations
from pathlib import Path
import subprocess
from time import monotonic

import _bootstrap
import numpy as np
import pandas as pd

from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.ml.baseline_fill_rules import SECOND, select
from algobench.ml.contracts import ContractError
from baseline_fill_inputs import FillInputs, query
from baseline_fill_replay import WINDOW_CLOCKS
from intraday_execution_scenarios import COLUMNS, SCENARIOS, SLICE, Target, normalize, replay
from replay_baseline_d2e_fills import publish, scope_sample
from run_baseline_base_position import logical_digest, previous_checkpoint, seal_json, verified_payload
from run_baseline_fill_rules import verify_context


MANIFESTS = {
    'wangly': '382d21ee31e94cedc61b0f12be12733ce9f0150accff359d9c88c12bf17e21bc',
    'wenjie': 'fa64e1089c5b3ca5aa2aabbe7aa65e0bb7c35a64379cbeb98a03aa63f38a35a6',
}
SOURCE_REVISION = 'd793c15fd1911f546e734dda2052c78cc07bf708'
DAYS = ('2024-07-01', '2025-02-10', '2025-09-30')
SIZES = (50_000, 250_000, 500_000)
DELAY = SECOND
PARTICIPATION = .10


def signed_shard(record, control):
    source = Path(record['path'])
    destination = control / source.name
    if not destination.exists():
        ObjectPublication.for_path(source).stage_verified(
            source, destination, expected_sha256=record['sha256'], maximum_bytes=record['bytes'])
    with destination.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != record['sha256']:
            raise ContractError(f'Signed shard differs: {source}')
    return pd.read_parquet(destination)


def freeze(signals, reference, day):
    """Freeze each horizon's market L5 list and fixed stock/side sizing grid."""
    frozen = {}
    for horizon, frame in signals.loc[signals.date.eq(day)].groupby('horizon', sort=True):
        frame = frame.sort_values('code', kind='stable').set_index('code', verify_integrity=True)
        take = select(frame.score.to_numpy(), np.isfinite(frame.score), .05, side='long')
        for code, signed in frame.iloc[take].iterrows():
            ref = reference.loc[code]
            previous = float(ref.prev_close)
            if not np.isfinite(previous) or previous <= 0:
                raise ContractError(f'Missing prior close for selected target: {day}/{code}')
            for notional in SIZES:
                shares = int(notional / previous)
                # The pilot assigns pre-existing shares to this basket. Its exits
                # consume that inventory independently of the pilot's buy fills.
                inventory = int(max(SIZES) / previous)
                meta = dict(date=day, code=code, horizon=horizon, size_yuan=notional,
                            sizing_price=previous, frozen_score=float(signed.score))
                for leg, side, window in (('entry', 1, 'entry'), ('exit', -1, horizon)):
                    key = f'{day}/{code}/{horizon}/{notional}/{leg}'
                    target = Target(key, side, *WINDOW_CLOCKS[window], shares, previous, inventory)
                    frozen.setdefault((code, horizon, notional), []).append((
                        target, dict(meta, leg=leg,
                                     signed_fraction=float(signed[f'long_{leg}_fraction']),
                                     signed_twap=float(signed[f'long_{leg}_price']))))
    if not frozen or {horizon for _, horizon, _ in frozen} != {'morning', 'close'}:
        raise ContractError(f'Signed signal shard lacks both horizons: {day}')
    for horizon in ('morning', 'close'):
        basket = [legs[0][0] for (code, h, size), legs in frozen.items() if h == horizon and size == max(SIZES)]
        funds = sum(o.shares * o.reference for o in basket)
        if funds > 50_000_000:
            raise ContractError(f'Pilot stock or cash capacity per market exceeded: {day}/{horizon}')
    return frozen


def execute(day, frozen):
    costs = Counter()
    codes = sorted({key[0] for key in frozen})
    intervals = [(start - SLICE, end) for start, end in WINDOW_CLOCKS.values()]
    capture = monotonic()
    raw = dict(query(day, codes, intervals, costs, columns=COLUMNS))
    quotes = {code: normalize(day, code, raw.pop(code, pd.DataFrame())) for code in codes}
    capture = monotonic() - capture
    start = monotonic()
    rows, events = [], []
    for (code, _, _), legs in frozen.items():
        part, fills = replay(quotes[code], [o for o, _ in legs], participation=PARTICIPATION, delay=DELAY)
        meta = {o.order_id: fields for o, fields in legs}
        rows.extend(dict(row, **meta[row['order_id']]) for row in part)
        events.extend(fills)
    parents = pd.DataFrame(rows)
    fills = pd.DataFrame(events, columns=('order_id', 'scenario', 'clock_ns', 'shares', 'price',
                                        'amount', 'fee', 'quoted_spread_cost', 'bucket_volume', 'visible_shares'))
    audit(parents, fills)
    return parents, fills, dict(query=costs, quote_stocks=sum(not x.empty for x in quotes.values()), capture_seconds=capture,
                                execution_seconds=monotonic() - start)


def audit(parents, fills):
    key = ['order_id', 'scenario']
    assert ((parents.filled_shares + parents.remaining_shares == parents.target_shares)
            & parents.remaining_shares.eq(parents.cancelled_shares)).all()
    assert parents.groupby('order_id').scenario.nunique().eq(len(SCENARIOS)).all()
    actual = fills.groupby(key)[['shares', 'amount', 'fee']].sum()
    actual = actual.reindex(pd.MultiIndex.from_frame(parents[key]), fill_value=0)
    np.testing.assert_allclose(parents[['filled_shares', 'fill_amount', 'fee']],
                               actual.to_numpy(dtype=float), rtol=1e-12, atol=1e-8)
    np.testing.assert_allclose(fills.amount.to_numpy(dtype=float),
                               (fills.price * fills.shares).to_numpy(dtype=float), rtol=1e-12, atol=1e-8)
    assert not parents.duplicated(key).any()
    assert (parents.loc[parents.side.lt(0), 'filled_shares']
            <= parents.loc[parents.side.lt(0), 'opening_sellable']).all()


def summary(parents):
    groups = ['horizon', 'leg', 'size_yuan']
    keys = groups + ['scenario']
    filled = parents.filled_shares.gt(0)
    with_end = parents.end_mark.notna() & parents.arrival_mid.notna()
    comparable = parents.signed_twap.gt(0) & parents.signed_fraction.gt(0) & parents.f3_f4_twap.gt(0)
    difference = (parents.f3_f4_twap / parents.signed_twap - 1).abs() * 10_000
    distance = (parents.f3_f4_fraction - parents.signed_fraction).abs()
    rows = parents.assign(filled_order=filled, eligible_mark_amount=parents.target_amount.where(with_end, 0),
                          price_cost=(parents.side * (parents.fill_amount
                                      - parents.filled_shares * parents.arrival_mid)).where(with_end, 0),
                          opportunity_cost=(parents.side * parents.remaining_shares
                                            * (parents.end_mark - parents.arrival_mid)).where(with_end, 0),
                          eligible_fees=parents.fee.where(with_end, 0),
                          observed_tape=parents.market_observed_shares.gt(0),
                          comparable=comparable, match_f3_f4=comparable & difference.le(.01) & distance.le(.001))
    columns = ['target_shares', 'target_amount', 'filled_shares', 'fill_amount', 'fee', 'filled_order',
               'quoted_spread_cost', 'eligible_mark_amount', 'price_cost', 'opportunity_cost', 'eligible_fees',
               'observed_tape', 'tape_covered_ns', 'comparable', 'match_f3_f4']
    counts = rows.groupby(keys).size().rename('orders')
    aggregate = rows.groupby(keys)[columns].sum().join(counts).reset_index()
    reasons = (rows.loc[rows.unfilled_reason.notna()].groupby([*keys, 'unfilled_reason'])
               .remaining_shares.agg(['size', 'sum']).reset_index())
    pairs = []
    for left, right in combinations(SCENARIOS, 2):
        baseline = parents.loc[parents.scenario.eq(left)].set_index('order_id')
        alternative = parents.loc[parents.scenario.eq(right)].set_index('order_id').reindex(baseline.index)
        good = baseline.end_mark.notna()
        a, b = baseline.loc[good], alternative.loc[good]
        matched = np.minimum(a.filled_shares, b.filled_shares)
        ap, bp = a.fill_price.fillna(0), b.fill_price.fillna(0)
        delta = a.assign(matched_shares=matched,
                         price_effect=a.side * matched * (bp - ap),
                         selection_effect=a.side * ((b.filled_shares - matched) * (bp - a.end_mark)
                                                    - (a.filled_shares - matched) * (ap - a.end_mark)),
                         fee_effect=b.fee - a.fee)
        value = a.side * ((b.fill_amount + b.remaining_shares * a.end_mark)
                          - (a.fill_amount + a.remaining_shares * a.end_mark))
        np.testing.assert_allclose(delta.price_effect + delta.selection_effect, value, atol=1e-8)
        fields = ['matched_shares', 'price_effect', 'selection_effect', 'fee_effect', 'target_amount']
        pairs.extend(delta.groupby(groups)[fields].sum().reset_index().assign(
            baseline=left, alternative=right).to_dict('records'))
    largest = parents.loc[comparable].assign(price_difference_bp=difference, fraction_difference=distance)
    return dict(groups=aggregate.to_dict('records'), unfilled=reasons.to_dict('records'), pairs=pairs,
                legacy_max_price_difference_bp=float(difference[comparable].max()) if comparable.any() else None,
                legacy_max_fraction_difference=float(distance[comparable].max()) if comparable.any() else None,
                legacy_diff_examples=largest.loc[~(difference.le(.01) & distance.le(.001)),
                                                ['order_id', 'price_difference_bp', 'fraction_difference']]
                .drop_duplicates('order_id').nlargest(8, 'price_difference_bp').to_dict('records'))


def pilot_revision(current, resume):
    if resume is None:
        return current
    subprocess.run(['git', 'merge-base', '--is-ancestor', resume, current], check=True)
    subprocess.run(['git', 'diff', '--exit-code', resume, current, '--',
                    'scripts/_bootstrap.py', 'scripts/baseline_fill_inputs.py',
                    'scripts/baseline_fill_replay.py', 'scripts/intraday_execution_scenarios.py',
                    'scripts/replay_baseline_d2e_fills.py', 'scripts/run_baseline_base_position.py',
                    'scripts/run_baseline_fill_rules.py', 'scripts/measure_szse344_quotes.py',
                    'scripts/sse340_sources.py', 'reports/2026-11/*-baseline-registration.json',
                    '因子', 'lv2_snapshot_workspace', 'requirements'], check=True)
    name = 'scripts/run_intraday_execution_pilot.py'
    old = subprocess.check_output(['git', 'show', f'{resume}:{name}'], encoding='utf-8')
    new = Path(name).read_text(encoding='utf-8')

    def science(source):
        # Compare configuration and the functions used to produce result rows.
        return [ast.dump(node, include_attributes=False) for node in ast.parse(source).body
                if isinstance(node, ast.Assign) or (isinstance(node, ast.FunctionDef)
                and node.name in {'signed_shard', 'freeze', 'execute', 'audit', 'summary'})]

    if science(old) != science(new):
        raise ContractError('Pilot matching or aggregation differs from the accepted revision')
    return resume


def run(args):
    account, control, output, objects, capacity = verify_context(
        args, run_name='intraday-r02', output_limit=64 << 20)
    control.mkdir(exist_ok=True)
    source = (Path.home() / 'hdd-store/outputs/sirui' /
              f'{account}-csi2000-base-position-20261116-01a1e30d/prepare/manifest.json')
    payload, sha = ObjectPublication.for_path(source).read_json(source, with_sha256=True)
    manifest = verified_payload(payload)
    if (sha != MANIFESTS[account] or manifest['identity']['science']['revision'] != SOURCE_REVISION
            or any(manifest['stages'].get(day) != 'oof' for day in DAYS)):
        raise ContractError('The signed Development input differs')
    revision = pilot_revision(args.revision, args.resume_from_revision)
    identity = dict(schema='intraday-r02-pilot-v1', revision=revision, account=account,
                    source=str(source), source_sha256=sha, days=list(DAYS), sizes=list(SIZES),
                    participation=PARTICIPATION, delay_ns=DELAY)
    inputs = FillInputs(account, control)
    days = []
    for day in DAYS[:1] if args.first_day_only else DAYS:
        started = monotonic()
        old = previous_checkpoint(output, 'days', day, identity)
        if old is None:
            name = f'signals-{account}-{day[:7]}.parquet'
            record, = [r for r in manifest['artifacts'] if Path(r['path']).name == name]
            frozen = freeze(signed_shard(record, control), inputs.reference(day), day)
            prep = monotonic() - started
            parents, fills, timing = execute(day, frozen)
            artifacts = []
            for suffix, frame in (('orders', parents), ('fills', fills)):
                path = control / f'{day}-{suffix}.parquet'
                frame.to_parquet(path, index=False, compression='zstd')
                artifacts.append(publish(path, output / 'days' / path.name, objects))
            value = dict(identity=identity, execution_revision=args.revision, day=day, input=record, artifacts=artifacts,
                         orders=len(parents), fills=len(fills), **timing, prepare_seconds=prep,
                         active_seconds=monotonic() - started, stats=summary(parents))
            seal_json(control / f'{day}.json', output / 'days' / f'{day}.json', value, objects)
        else:
            value = old
            for record in value['artifacts']:
                path = Path(record['path'])
                if ObjectPublication.for_path(path).readback_sha256(path) != record['sha256']:
                    raise ContractError(f'Resumed artifact differs: {path}')
        days.append(value)
        print(f'{day}: {value["orders"]} order rows, {value["fills"]} fills, reuse={old is not None}; '
              f'query={value["query"]}, capture={value["capture_seconds"]:.2f}s, '
              f'replay={value["execution_seconds"]:.2f}s', flush=True)
    if args.first_day_only:
        return
    result = dict(identity=identity, days=days, capacity=capacity, scope=scope_sample())
    old = previous_checkpoint(output, 'summary', 'result', identity)
    if old is None:
        receipt = seal_json(control / 'result.json', output / 'summary/result.json', result, objects)
    else:
        if [logical_digest(day) for day in days] != [logical_digest(day) for day in old['days']]:
            raise ContractError('Resumed day receipts differ')
        path = output / 'summary/result.json'
        receipt = dict(path=str(path), sha256=ObjectPublication.for_path(path).readback_sha256(path))
    print(receipt, flush=True)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', type=Path, required=True)
    parser.add_argument('--first-day-only', action='store_true')
    parser.add_argument('--resume-from-revision')
    run(parser.parse_args())
