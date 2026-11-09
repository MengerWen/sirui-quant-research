"""D20 absolute execution returns and the signed excess compatibility contract."""
import hashlib
import json
from types import SimpleNamespace

import numpy as np
import pytest

from algobench.ml.szse344_evaluation import (
    checkpoint_summary, evaluate_checkpoint, portfolio_day,
)


def blocks_and_scores():
    blocks, scores = [], []
    for i in range(3):
        x = np.arange(400, dtype=float)
        score = x.copy()
        score[-3:] = 400
        returns = (x-200)/10000 + i*.00013
        returns[-2] = np.nan
        blocks.append(SimpleNamespace(trade_date=f'2025-01-0{i+6}', size=400,
            stock_codes=np.array([f'{j:06}' for j in range(400)]), raw_return=returns,
            short_return=-returns-.0002, mid_return=(x-190)/11000,
            no_long=x % 11 == 0, no_short=x % 17 == 0,
            security_flags={'new_listing': x % 41 == 0, 'delisting': x % 53 == 0}))
        scores.append(score)
    return blocks, scores


def test_excess_accumulators_match_8cc53ec2_bytes():
    blocks, scores = blocks_and_scores()
    rows, daily = evaluate_checkpoint({'family': 'regression'}, scores, blocks,
        subsets={'sample': {str(b.trade_date): b.stock_codes[::3] for b in blocks}},
        return_basis='excess')
    body = json.dumps([rows, daily, checkpoint_summary(rows)], sort_keys=True,
                      allow_nan=False, separators=(',', ':')).encode()
    assert hashlib.sha256(body).hexdigest() == '33e52975b3a7bb3d11ce09ad2f4df8693a862936fd3d07522d339e79af47fce4'


@pytest.mark.parametrize('q', [.01, .05, .1, .2])
def test_absolute_known_answers_and_half_quantile_a(q):
    x = np.arange(400, dtype=float)
    longs, shorts, mids = x/10000, (400-x)/20000, x/8000
    flags = np.zeros(400, bool)
    result = portfolio_day(x, longs, flags, flags, q=q, short_return=shorts, mid_return=mids)
    k, half = int(400*q), int(200*q)
    assert result['L'] == longs[-k:].mean()
    assert result['S'] == shorts[:k].mean()
    assert result['A'] == (longs[-half:].mean()+shorts[:half].mean())/2
    assert result['mid_L'] == mids[-k:].mean()
    assert result['excess_L'] == result['L']-mids.mean()
    assert result['A_L_trades'] == result['A_S_trades'] == half
    assert not result['A_pending']


def test_unequal_a_is_pending_for_entire_accumulation_and_ties_are_preserved():
    blocks, scores = blocks_and_scores()
    rows, daily = evaluate_checkpoint({'family': 'regression'}, scores, blocks)
    a = next(r for r in checkpoint_summary(rows) if r['strategy'] == 'A' and r['q'] == .01)
    assert a['A_pending'] and a['unequal_days'] == 3
    assert a['days'] == 0 and a['mean_bp'] is None and a['sharpe'] is None
    assert all(np.isnan(r['value']) for r in daily if r['strategy'] == 'A' and r['q'] == .01)
    assert next(r for r in daily if r['strategy'] == 'L' and r['q'] == .01)['L_trades'] == 2
    assert next(r for r in rows if r['strategy'] == 'L' and r['q'] == .01)['total']['n'] == 3


def test_subsets_use_full_market_posthoc_benchmark():
    blocks, scores = blocks_and_scores()
    _, daily = evaluate_checkpoint({'family': 'regression'}, scores, blocks,
        subsets={'sample': {str(b.trade_date): b.stock_codes[:200] for b in blocks}})
    for row in daily:
        assert row['benchmark'] == blocks[0].mid_return.mean()
    sample = next(r for r in daily if r['subset'] == 'sample' and r['strategy'] == 'L' and r['q'] == .05)
    assert sample['excess_L'] == sample['L']-sample['benchmark']


def test_d23_allocates_half_to_each_leg_on_unequal_days():
    blocks, scores = blocks_and_scores()
    rows, daily = evaluate_checkpoint({'family': 'regression'}, scores, blocks, a_allocation='d23')
    a = next(r for r in rows if r['strategy'] == 'A' and r['q'] == .01)
    legs = [r for r in daily if r['strategy'] == 'A' and r['q'] == .01]
    assert not a['A_pending'] and a['unequal_days'] == 3
    assert a['total']['n'] == len(legs) == 3
    assert all(r['value'] == (r['L'] + r['S']) / 2 for r in legs)


def test_pending_fold_cannot_be_silently_dropped_when_merging():
    blocks, scores = blocks_and_scores()
    original = evaluate_checkpoint({'family': 'regression'}, scores[:1], blocks[:1])[0]
    safe = [dict(r, A_pending=False, unequal_days=0) for r in original]
    merged = checkpoint_summary(original+safe)
    row = next(r for r in merged if r['strategy'] == 'A' and r['q'] == .01)
    assert row['A_pending'] and row['total']['n'] == 0 and row['mean_bp'] is None
