"""包 2 的日历、适配器与配对评估回归。"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_p1_sse_degradation_ablation as p1


NATIVE = sorted(p1.native_columns())
DEPTH = next(name for name in NATIVE if name.startswith('depth__'))
COMMON = next(name for name in NATIVE if name.startswith('old__'))


def panels(day):
    n = 100
    codes = [f'00{i:04}' for i in range(n)]
    trend = np.arange(n, dtype=float)
    control = trend % 7
    frame = pd.DataFrame(dict(date=day, code=codes, horizon='close', gross_bp=trend+control,
                              fee_bp=6.8, log_float_cap=control, beta=2*control))
    signals = {}
    for arm, score in zip(p1.ARMS, (trend, -trend, np.roll(trend, 5), np.roll(trend, 1)), strict=True):
        base = pd.DataFrame(dict(date=day, code=codes, horizon='close', score=score,
                                 **{DEPTH: np.nan if arm == 'b' else score, COMMON: trend}))
        if arm == 'a':
            bank = pd.DataFrame({name: np.zeros(n) for name in NATIVE if name not in (DEPTH, COMMON)})
            base = pd.concat([base, bank], axis=1)
        signals[arm] = base
    return frame, signals


def test_calendar_reproducible_from_sources():
    doc, selected = p1.load_schedule(p1.DEFAULT_CONFIG)
    assert doc == p1.build_schedule()
    assert len(selected) == 72
    assert len(doc['calendar']) == 566
    assert sum(doc['population_by_stratum'].values()) == 566
    assert sum(row['cohort'] == 'historical_82' for row in selected) == 18
    assert any(row['date'] == '2024-12-30' for row in selected)
    assert any(row['date'] == '2026-01-14' for row in selected)
    assert max(doc['calendar']) == '2026-10-30'
    with pytest.raises(ValueError, match='清单'):
        p1.load_schedule(p1.DEFAULT_CONFIG, ['2026-11-02'])


def test_cli_four_arms_and_real_fee_inputs(tmp_path):
    _, selected = p1.load_schedule(p1.DEFAULT_CONFIG)
    day = selected[0]['date']
    base, signals = panels(day)
    for name, frame in {'base': base, **signals}.items():
        directory = tmp_path / name
        directory.mkdir()
        frame.to_parquet(directory / f'{day}.parquet', index=False)
    benchmark = tmp_path / 'sse.csv'
    pd.DataFrame([dict(date=day, horizon='close', top_pct=1, net_bp=5)]).to_csv(benchmark, index=False)
    output = tmp_path / 'result.json'
    p1.main(['--input', str(tmp_path), '--output', str(output), '--day', day,
             '--sse-benchmark', str(benchmark), '--daily-factors'])
    doc = json.loads(output.read_text(encoding='utf-8'))
    assert sum(row['scheduled_days'] for row in doc['coverage']) == 1
    top = {(r['arm'], r['top_pct']): r for r in doc['portfolio_summary'] if r['comparison'] == 'abcd'}
    assert top[('a', 1)]['selected'] == 1
    assert top[('a', 2.5)]['selected'] == 3
    assert top[('a', 5)]['selected'] == 5
    assert top[('a', 1)]['net_bp'] == pytest.approx(93.2)
    assert top[('b', 1)]['net_bp'] == pytest.approx(-6.8)
    split = next(row for row in doc['decomposition'] if row['top_pct'] == 1)
    assert split['visibility_bp'] == pytest.approx(100)
    assert split['cross_market_gap_bp'] == pytest.approx(88.2)
    assert split['visibility_bp'] + split['unexplained_cross_market_bp'] == pytest.approx(88.2)
    assert split['visibility_bp'] == pytest.approx(
        split['p0_recovery_bp']+split['p3a_recovery_bp']+split['residual_mask_bp'])
    factor = {(r['comparison'], r['arm'], r['factor']): r for r in doc['factor_summary']}
    assert factor[('ab', 'b', DEPTH)]['ic'] is None
    assert factor[('cd', 'd', DEPTH)]['pic_days'] == 1
    assert factor[('ab', 'a', COMMON)]['rankic'] > 0.99
    assert factor[('ab', 'a', COMMON)]['pic'] == pytest.approx(1)


def test_pair_mask_and_outcome_missing_do_not_backfill():
    day = '2026-10-30'
    base, candidates = panels(day)
    base.loc[99, 'gross_bp'] = np.nan
    frame = p1.indexed(base, day)
    candidates['d'].loc[0, 'score'] = np.nan
    parts = {arm: p1.indexed(part, day, expected=frame.index) for arm, part in candidates.items()}
    rows = list(p1.portfolio_rows(frame, parts))
    best = next(r for r in rows if (r['comparison'], r['arm'], r['top_pct']) == ('abcd', 'a', 1))
    assert (best['paired_rows'], best['selected'], best['valued']) == (99, 1, 0)
    assert best['net_bp'] is None
    with pytest.raises(ValueError, match='四组'):
        p1.indexed(candidates['b'].iloc[:-1], day, expected=frame.index)


def test_constant_and_near_constant_factor_leave_rankic_unknown():
    frame = pd.DataFrame(dict(gross_bp=np.arange(40, dtype=float), size=np.arange(40) % 5))
    part = pd.DataFrame(dict(constant=np.full(40, .1), near=np.linspace(.1, .1 + 1e-13, 40)))
    metrics = {r['factor']: r for r in p1.signal_rows(frame, {'a': part}, ['size'], 30)}
    assert metrics['constant']['ic'] is None
    assert metrics['constant']['rankic'] is None
    assert metrics['constant']['pic'] is None
    assert metrics['near']['ic'] > .99
    assert metrics['near']['rankic'] is None


def test_legacy_mask_truncates_before_reducing_private_evidence():
    day = '2026-10-30'
    stamp = pd.Timestamp(f'{day} 09:30:10')
    future = pd.Timestamp(f'{day} 09:36:00')
    order = pd.DataFrame(dict(order_id=[1, 2, 3], seq=[1, 2, 3], qty=[100, 200, 100],
                              price=[10, 12, 0], ord_type=['L', 'M', 'M'], side=['S', 'B', 'B'],
                              data_time=[stamp]*3))
    trade = pd.DataFrame(dict(bid_id=[2, 2], ask_id=[1, 1], qty=[100, 100], price=[10, 11],
                              data_time=[stamp, future]))
    cancel = pd.DataFrame(dict(order_id=[2, 3], seq=[5, 6], qty=[100, 100],
                               data_time=[stamp, stamp]))
    orders, trades, cancels, stats = p1.legacy_mask_stock_day(
        order, trade, cancel, cutoff=pd.Timestamp(f'{day} 09:35'))
    assert orders.set_index('order_id').loc[2, 'qty'] == 100
    assert orders.set_index('order_id').loc[2, 'price'] == 10
    assert orders.order_id.tolist() == [1, 2]
    assert len(trades) == 1 and cancels.empty
    assert stats['hidden_remainder'] == stats['unpublished_zero_fill'] == 1
    assert order.loc[1, 'qty'] == 200



def test_public_adapter_gets_identical_masked_prefix():
    day = '2026-06-30'
    now = pd.Timestamp(f'{day} 09:30')
    cutoff = pd.Timestamp(f'{day} 09:35')
    common = dict(channel_no=1, code='000001', side='B', data_time=now, received_time=now)
    orders = pd.DataFrame([
        dict(common, seq=1, order_id=1, side='S', qty=100, price=10., ord_type='L'),
        dict(common, seq=2, order_id=10, qty=200, price=0., ord_type='M'),
        dict(common, seq=5, order_id=11, qty=100, price=9., ord_type='L', received_time=cutoff),
    ])
    trades = pd.DataFrame([dict(common, seq=3, bid_id=10, ask_id=1, qty=100, price=10.)])
    cancels = pd.DataFrame([dict(common, seq=4, order_id=10, qty=100)])
    modes = []

    class Adapter:
        def raw(self, date, code):
            assert (date, code) == (day, '000001')
            return orders, trades, cancels

        def public_features(self, date, code, tables, *, depth_mode, aggression):
            public_order, public_trade, public_cancel = tables
            assert public_order.order_id.tolist() == [1]
            assert public_trade.bid_id.tolist() == [10]
            assert public_trade.seq.tolist() == [6]
            assert public_cancel.empty
            modes.append((depth_mode, aggression))
            return {'depth': np.nan if depth_mode == 'strict' else 1,
                    'pure_t': 1 if aggression == 'pure_t' else np.nan}

        def score(self, day, arm, frame):
            return pd.Series({'b': 1, 'c': 2, 'd': 3}[arm], index=frame.index)

    index = pd.MultiIndex.from_tuples([('000001', 'morning'), ('000001', 'close')], names=p1.KEYS)
    provider = p1.MaskedProvider(Path('.'), Adapter())
    outputs = provider.public_arms(day, index)
    assert modes == [p1.ARMS[arm] for arm in 'bcd']
    assert outputs['b']['depth'].isna().all() and outputs['c']['depth'].eq(1).all()
    assert outputs['c']['pure_t'].isna().all() and outputs['d']['pure_t'].eq(1).all()
    assert outputs['d']['score'].eq(3).all()
