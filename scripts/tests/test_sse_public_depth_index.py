"""公开深度的成交后撤余资格边界。"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_sse_visible_v3_acceptance as common


def test_public_depth_respects_both_trade_legs_cancel_exclusion_and_time_boundary(monkeypatch):
    import algobench.depth_match_factors as dm
    day = pd.Timestamp('2024-10-08 09:30:00')
    facts = pd.DataFrame([dict(order_id=i, quantity=150, first_time=day, initial_quantity=100,
        has_add=True, complete=True, execution_price=100, initial_end_seq=10,
        removed_cancel_seq=99 if i == 5 else np.nan, last_initial_time=day) for i in range(1, 9)]).set_index('order_id')
    book = pd.DataFrame(dict(order_key=[f'2024-10-08:300187:1:{i}' for i in facts.index],
        A=1, D1=100, D2=0, p1=100))
    rows = []
    for i in range(1, 9):
        rows.append(dict(etype='cancel', order_id=i, bid_id=0, ask_id=0,
            seq=99 if i == 5 else 12, qty=50 if i != 4 else 49,
            ts=day + pd.Timedelta(milliseconds={6:101, 7:-1}.get(i, 100))))
    rows.extend([
        dict(etype='trade', order_id=0, bid_id=2, ask_id=900, seq=11, qty=1, ts=day),
        dict(etype='trade', order_id=0, bid_id=900, ask_id=3, seq=11, qty=1, ts=day),
        dict(etype='trade', order_id=0, bid_id=8, ask_id=900, seq=10, qty=1, ts=day),
    ])
    events = pd.DataFrame(rows).sample(frac=1, random_state=41)
    captured = []
    def capture(frame, *, collect_diagnostics):
        assert collect_diagnostics
        captured.append(frame.copy())
        return {}, {}
    monkeypatch.setattr(dm, 'aggregate_depth_match', capture)
    common.public_depth_projection(book, events, facts)
    assert captured[0].excess_cancel.tolist() == [1, 0, 0, 0, 0, 0, 0, 1]
    assert events.index.tolist() != sorted(events.index)
