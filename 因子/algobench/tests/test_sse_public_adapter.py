from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algobench.cancel_phase_panel import WINDOW
from algobench.sse_reconstruction import reconstruct_sse_orders
from algobench.sse_public_adapter import FACT_COLUMNS, public_order_facts
from test_sse_reconstruction import residual, partial_level, event


@pytest.mark.parametrize('source', [residual, partial_level])
def test_public_facts_follow_certified_logical_orders(source):
    replay = reconstruct_sse_orders(source(), window_spec=WINDOW)
    facts = public_order_facts(replay)
    assert tuple(facts.columns) == FACT_COLUMNS
    for oid, order in replay.orders.items():
        fact = facts.loc[oid]
        assert fact.quantity == order.observed_qty
        assert fact.has_add == (order.native_add_seq is not None)
        assert fact.initial_quantity == sum(t[2] for t in order.initial_trades)
        assert fact.first_time == order.first_ts
        assert fact.initial_end_seq == order.episode_closed_seq
        assert fact.complete == (order.episode_closed_seq is not None)
        assert fact.removed_cancel_seq is None
    assert facts.loc[10, 'execution_price'] == 100000.


def test_pure_execution_and_cutoff_have_visible_price_quantity_and_time():
    source = residual().loc[lambda f: f.seq.le(5)]
    replay = reconstruct_sse_orders(source, window_spec=WINDOW)
    fact = public_order_facts(replay).loc[10]
    assert fact.quantity == fact.initial_quantity == 600
    assert not fact.has_add and np.isnan(fact.display_price)
    assert fact.execution_price == 100000.
    assert fact.first_time == pd.Timestamp('2026-06-30 09:30:00')
    assert fact.complete and fact.initial_end_seq == 5


def test_preopen_executions_do_not_supply_public_execution_price_or_time():
    source = pd.DataFrame([
        event(1, 'order', '09:20:00', order_id=1, side='B', ord_type='L', qty=100, price_tick=100000),
        event(2, 'order', '09:21:00', order_id=2, side='S', ord_type='L', qty=100, price_tick=100000),
        event(3, 'trade', '09:25:00', bid_id=1, ask_id=2, side='N', qty=100, price_tick=100000),
    ])
    facts = public_order_facts(reconstruct_sse_orders(source, window_spec=WINDOW))
    assert facts.execution_price.isna().all()
    assert facts.first_time.tolist() == [pd.Timestamp('2026-06-30 09:20:00'), pd.Timestamp('2026-06-30 09:21:00')]
    assert facts.quantity.tolist() == [100, 100]


def test_public_facts_require_v2():
    from algobench.replay_options import ReplayOptions, NATIVE_SSE_REPLAY
    replay = reconstruct_sse_orders(residual(), window_spec=WINDOW,
        replay_options=ReplayOptions(NATIVE_SSE_REPLAY, True))
    with pytest.raises(ValueError, match='requires'):
        public_order_facts(replay)
