"""从公开入口核对全天盘口、默认合同与源身份。"""
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_visible_tables import frames
from test_szse_replay_book import normalized, sweeping_limit
from test_szse_replay_production import numeric_kernel
from algobench.event_prestate import build_event_prestate
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_engine import EngineConfig
from algobench.replay_options import ReplayOptions
from algobench.szse_replay import ReplayPlan, SZSEReplayBook
from snapshot.events import build_event_stream
from snapshot.sessions import iter_time_grid
from snapshot.snapshot import build_snapshots


DAY = '2026-06-30'


def afternoon_market():
    return frames([(1, 1, 'B', 1000, 10., 'L', '09:24:00'),
        (2, 2, 'S', 500, 10.01, 'L', '09:24:00'),
        (3, 10, 'B', 800, 0., 'M', '13:30:00'),
        (5, 20, 'B', 200, 0., 'U', '13:30:01')],
        [(4, 10, 2, 500, 10.01, 'N', '13:30:00')])


def test_public_snapshot_keeps_afternoon_market_remainder_and_following_own_best(monkeypatch):
    times = pd.to_datetime([DAY+' 13:30:00', DAY+' 13:30:01'])
    monkeypatch.setattr('snapshot.snapshot.trading_grid', lambda *args, **kw: times)
    result = build_snapshots(build_event_stream(*afternoon_market()), code='000001', date=DAY)
    assert result.b1.tolist() == [100100, 100100]
    assert result.b1_v.tolist() == [300, 500]
    assert result.attrs['snapshot_replay_contract'] == 'native-corrected-v1'


def test_full_day_plan_does_not_classify_closing_auction_as_initial_aggression():
    source = frames([(1, 1, 'B', 100, 12., 'L', '14:58:00'),
        (2, 2, 'S', 100, 11., 'L', '14:58:00')],
        [(3, 1, 2, 100, 11.5, 'N', '15:00:00.050')])
    plan = ReplayPlan.from_tables(*source, day=DAY, cutoff=pd.Timestamp(DAY)+pd.Timedelta(days=1))
    assert all(row.initial_quantity == 0 for row in plan.orders.values())
    book = SZSEReplayBook(plan)
    for e in normalized(source).itertuples(index=False):
        book.begin_event(e)
        if e.etype == 'order':
            book.apply_order(e.order_id, e.side, e.price_tick, e.qty, e.ord_type)
        else:
            book.apply_trade(e.bid_id, e.ask_id, e.qty)
        book.finish_event()
    assert not book.counts
    assert book.totals() == (0, 0)


def test_snapshot_default_includes_observed_closing_match_without_retiming_it(monkeypatch):
    source = frames([(1, 1, 'B', 100, 12., 'L', '14:58:00'),
        (2, 2, 'S', 100, 11., 'L', '14:58:00')],
        [(3, 1, 2, 100, 11.5, 'N', '15:00:00.050')])
    monkeypatch.setattr('snapshot.snapshot.trading_grid',
        lambda *args, **kw: pd.DatetimeIndex([DAY+' 15:00:00']))
    result = build_snapshots(build_event_stream(*source), code='000001', date=DAY)
    assert result.iloc[0].cum_vol == 0
    assert result.iloc[-1]['dt'] == pd.Timestamp(DAY+' 15:00:00.050')
    assert result.iloc[-1].cum_vol == 100


@pytest.mark.parametrize('grid_ms', [0, -100])
def test_nonpositive_grid_is_rejected_before_first_yield(grid_ms):
    with pytest.raises(ValueError, match='positive'):
        next(iter_time_grid(DAY, grid_ms=grid_ms))


@pytest.mark.parametrize('field', ['code', 'date'])
def test_snapshot_rejects_mislabelled_source_identity(monkeypatch, field):
    events = build_event_stream(*sweeping_limit())
    monkeypatch.setattr('snapshot.snapshot.trading_grid',
        lambda *args, **kw: pd.DatetimeIndex([DAY+' 09:30:01']))
    args = dict(code='000001', date=DAY)
    args[field] = '000002' if field == 'code' else '2026-06-29'
    with pytest.raises(ValueError, match='identity|date|security'):
        build_snapshots(events, **args)






def test_explicit_original_retains_its_historical_identity():
    windows = split_event_windows(canonicalize_event_block(normalized(sweeping_limit())))
    result = build_event_prestate(windows, replay_options=ReplayOptions(), accelerated=False)
    assert result.loc[result.seq.eq(5), 'best_bid_tick_pre'].eq(100100).all()
    assert 'trade_price_tick' not in result
