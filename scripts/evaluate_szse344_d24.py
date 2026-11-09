"""Read saved member predictions and signed execution evidence for D24."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

import report_szse344_d19 as report
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_comparison_metrics import compare_scores
from algobench.ml.szse344_evaluation import accumulator, evaluate_checkpoint, metrics


w5 = report.w5
WINDOW_FIELDS = ('date', 'code', 'window', 'window_turnover', 'bid_qty_mean', 'ask_qty_mean',
                 'bid_notional_mean', 'ask_notional_mean', 'window_seconds', 'no_bid_seconds',
                 'no_ask_seconds', 'uncovered_seconds', 'missing_quote')


def read_window_exposure(record, day, horizon):
    frame = w5.v4.sources.read_frame(record, columns=WINDOW_FIELDS)
    return window_exposure(frame, day, horizon)


def window_exposure(frame, day, horizon):
    if not frame.date.eq(day).all() or frame.duplicated(['code','window']).any():
        raise ContractError(f'Invalid signed quote window keys for {day}')
    entry = frame.loc[frame.window.eq('entry')].set_index('code')
    exit_ = frame.loc[frame.window.eq(horizon)].set_index('code')
    if entry.empty or set(entry.index) != set(exit_.index):
        raise ContractError(f'Entry and exit window coverage differs for {day}')
    limit_proxy = np.select([
        entry.missing_quote | entry.uncovered_seconds.gt(0),
        entry.no_ask_seconds.eq(entry.window_seconds) & entry.no_bid_seconds.eq(entry.window_seconds),
        entry.no_ask_seconds.gt(0),
        entry.no_bid_seconds.gt(0),
    ], ['unavailable','both_sides_missing','ask_absent','bid_absent'], default='two_sided')
    return pd.DataFrame(dict(
        window_turnover=entry.window_turnover, bid_depth=entry.bid_qty_mean, ask_depth=entry.ask_qty_mean,
        bid_notional=entry.bid_notional_mean, ask_notional=entry.ask_notional_mean,
        exit_window_turnover=exit_.window_turnover, exit_bid_depth=exit_.bid_qty_mean,
        exit_ask_depth=exit_.ask_qty_mean, exit_bid_notional=exit_.bid_notional_mean,
        exit_ask_notional=exit_.ask_notional_mean, limit_state=limit_proxy))


def load_ensemble_members(receipts, blocks, members, horizon, *, input_hash=None, seeds=None):
    seeds = tuple(members['seeds']) if seeds is None else tuple(seeds)
    if seeds not in (tuple(members['seeds']), tuple(members['seeds'][:2])):
        raise ContractError('D24 seed subset is outside the frozen comparisons')
    expected = {(m['tree_id'], seed) for m in members['members'][horizon] for seed in seeds}
    horizon_rows = [r for r in receipts if r['horizon'] == horizon and r['seed'] in seeds]
    found = {(r['tree_id'], r['seed']): r for r in horizon_rows}
    if len(horizon_rows) != len(expected) or set(found) != expected:
        raise ContractError(f'{horizon} member coverage differs from the 5 by {len(seeds)} contract')
    keys = report.keys_for_blocks(blocks)
    result = {}
    for key in sorted(expected):
        row = found[key]
        member = next(m for m in members['members'][horizon] if m['tree_id'] == key[0])
        if (row['iteration'] != member['iteration']
                or row.get('comparison', {}).get('input_hash') != input_hash):
            raise ContractError(f'{horizon}/{key}: input or round identity differs')
        result[key] = report.read_oof(row, keys)
    return result


def compare_member_sets(blocks, old, new, *, strata, extra=None, controls=None, bootstrap=True):
    if set(old) != set(new):
        raise ContractError('D24 requires the same frozen prediction members on both sides')
    trees = sorted({tree for tree, _ in old})
    seeds = sorted({seed for _, seed in old})
    if set(old) != {(tree, seed) for tree in trees for seed in seeds} or len(trees) != 5 or len(seeds) not in (2, 5):
        raise ContractError('D24 member set is not a complete five-tree grid')

    def mean(vectors, keys):
        return report.split_scores(np.mean([vectors[key] for key in keys], axis=0, dtype=np.float64), blocks)

    def core(blocks, vectors):
        _, daily = evaluate_checkpoint({'family':'regression'}, vectors, blocks, a_allocation='d23')
        return {lane: np.array([r['value'] for r in daily if r['strategy'] == lane and r['q'] == .05])
                for lane in ('L','A')}

    def pair(left, right):
        return {k: dict(old=metrics(accumulator(left[k])), new=metrics(accumulator(right[k])),
                        delta=metrics(accumulator(right[k]-left[k]))) for k in left}

    def paired_lanes(keys):
        return pair(core(blocks, mean(old, keys)), core(blocks, mean(new, keys)))

    keys = sorted(old)
    old_mean, new_mean = mean(old, keys), mean(new, keys)
    out = compare_scores(blocks, old_mean, new_mean, strata=strata, extra=extra, bootstrap=bootstrap)
    out['member_count'] = dict(old=len(old), new=len(new), trees=len(trees), seeds=seeds)
    out['trees'] = {tree: paired_lanes([(tree,seed) for seed in seeds]) for tree in trees}
    out['seeds'] = {seed: paired_lanes([(tree,seed) for tree in trees]) for seed in seeds}
    out['members'] = {f'{tree}/{seed}': paired_lanes([(tree,seed)]) for tree, seed in keys}
    out['prediction_delta'] = dict(rmse=float(np.sqrt(np.mean(
        np.square(np.concatenate(new_mean) - np.concatenate(old_mean))))))
    if controls is not None:
        industry, cap = controls
        sequences, count = [], 0
        for scores in (old_mean, new_mean):
            adjusted = [report.neutralized_scores(b, x, industry[str(b.trade_date)], cap.loc[str(b.trade_date)])
                        for b, x in zip(blocks, scores, strict=True)]
            neutral, vectors = zip(*adjusted, strict=True)
            count = sum(b.size for b in neutral)
            sequences.append(core(neutral, vectors))
        out['neutralized'] = dict(coverage_rows=count, original_rows=sum(b.size for b in blocks),
                                  paired=pair(*sequences))
    return out


def compare_signed_oof(blocks, old_receipts, new_receipts, members, horizon, scheme, *, strata,
                       extra=None, controls=None, bootstrap=True, seeds=None):
    old = load_ensemble_members(old_receipts, blocks, members, horizon, seeds=seeds)
    new = load_ensemble_members(new_receipts, blocks, members, horizon, input_hash=scheme['input_hash'], seeds=seeds)
    return compare_member_sets(blocks, old, new, strata=strata, extra=extra, controls=controls,
                               bootstrap=bootstrap)


def probe_windows():
    """Read-only inventory for the signed OOF window objects and three schema samples."""
    if os.getuid() != 1007:
        raise ContractError('Run the signed quote-window probe on wangly')
    contract = report.run.load_contract(report.run.V2_CONFIG)
    collection = w5.v4.read_json(w5.v4.V3/'collection.json', w5.v4.COLLECTION_SHA)
    days = [str(d) for f in contract.folds(collection['development']) for d in f.validation_dates]
    all_rows = {r['date']: r['artifacts'].get('windows') for r in collection['days'] if r['date'] in days}

    def head(day):
        row = all_rows.get(day)
        if row is None:
            return day, None, 'missing binding'
        try:
            size = w5.ObjectPublication.for_path(row['path']).object_size(row['path'])
            return day, size, None if size == row['bytes'] else 'size differs'
        except (OSError, ValueError, RuntimeError) as error:
            return day, None, str(error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        status = list(pool.map(head, days))
    with TemporaryDirectory(prefix='wangly-szse344-d24-windows-') as temp:
        w5.v4.sources.HOT = Path(temp)
        (Path(temp)/'reads').mkdir()
        samples = {}
        for day in (days[0], days[len(days)//2], days[-1]):
            if all_rows.get(day) is not None:
                frame = read_window_exposure(all_rows[day], day, 'close')
                samples[day] = dict(rows=len(frame), columns=list(frame),
                                    covered={name: int(frame[name].notna().sum()) for name in frame})
    return dict(days=len(days), bytes=sum(size or 0 for _,size,_ in status),
                missing={day: error for day,_,error in status if error}, schema_samples=samples)


if __name__ == '__main__':
    print(json.dumps(probe_windows(), ensure_ascii=False, allow_nan=False))
