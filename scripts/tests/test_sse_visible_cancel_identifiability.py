"""相同可见字段不能唯一确定撤余原因；合成情形不表示真实发生率。"""
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / '因子/algobench/src'))
from algobench.sse_truth_mask import szse_to_sse_publication


def source_tables():
    common = dict(channel_no=1, code='000001', side='B',
                  data_time=pd.Timestamp('2026-06-30 09:30:00.000'))
    order = pd.DataFrame([dict(common, seq=1, order_id=1, side='S', qty=100, price=10., ord_type='L'),
                          dict(common, seq=2, order_id=10, qty=200, price=0., ord_type='M')])
    trade = pd.DataFrame([dict(common, seq=3, bid_id=10, ask_id=1, qty=100, price=10.)])
    cancel = pd.DataFrame([dict(common, seq=4, order_id=10, qty=100)])
    return order, trade, cancel


def test_same_public_fields_allow_distinct_visible_contract_outputs():
    evidence = json.loads((ROOT / 'reports/2026-10/2026-10-16-sse-visible-factor-evidence/R-identifiability.json').read_text())
    a, b = evidence['ioc'], evidence['opponent_best']
    assert a['visible_quantity'] == 100 and b['visible_quantity'] == 200
    assert a['visible_cancel_messages'] == 0 and b['visible_cancel_messages'] == 1
    assert a['visible_type'] is None and b['visible_type'] == 'L'
    order, trade, cancel = source_tables()
    assert int(order.iloc[1].qty) == int(trade.qty.sum() + cancel.qty.sum())
    seq = np.concatenate([f.seq.to_numpy() for f in (order, trade, cancel)])
    assert sorted(seq) == [1, 2, 3, 4]
    assert pd.concat([f.data_time for f in (order, trade, cancel)]).nunique() == 1


def test_sequence_and_quantity_rules_do_not_identify_cancellation_cause():
    # The existing research mask classifies this public stream as R. The same
    # stream is also consistent with an opponent-best remainder and manual C.
    masked_order, _, masked_cancel, stats = szse_to_sse_publication(*source_tables())
    assert stats['hidden_remainders'] == 1
    assert masked_cancel.empty
    assert not masked_order.order_id.eq(10).any()
