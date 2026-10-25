from __future__ import annotations

import pandas as pd
import pytest


@pytest.mark.parametrize('values',[[None,pd.NA,float('nan')],[' b ','',None,b's'],[1,True,None,'B']])
def test_vendor_dictionary_normalization_preserves_scalar_values_and_masks(values):
    import numpy as np
    from lowlat.events import _normalize_vendor_side_columns,_normalize_vendor_side_value,VENDOR_SIDE_COLUMNS
    size=3073
    frame=pd.DataFrame(dict(etype=np.resize(['order','trade','cancel'],size)),index=np.arange(size)*2)
    for name in VENDOR_SIDE_COLUMNS:
        frame[name]=pd.Series([values[i%len(values)] for i in range(size)],index=frame.index,dtype=object)
    expected=frame.copy()
    for name,kind in zip(VENDOR_SIDE_COLUMNS,('trade','cancel')):
        expected[name]=expected[name].map(_normalize_vendor_side_value).where(expected.etype.eq(kind),pd.NA)
    _normalize_vendor_side_columns(frame)
    pd.testing.assert_frame_equal(frame,expected,check_exact=True)

from algobench.event_windows import (
    canonicalize_event_block,
    split_event_windows,
)
from algobench.formal_evaluation_specs import load_formal_evaluation_specs


BOUNDARY_TIMES = (
    "2024-01-02 09:29:59.999",
    "2024-01-02 09:30:00.000",
    "2024-01-02 10:29:59.999",
    "2024-01-02 10:30:00.000",
)


def test_split_event_windows_uses_exact_left_closed_right_open_boundaries():
    events = pd.DataFrame(
        {
            "seq": [1, 2, 3, 4],
            "ts": pd.to_datetime(BOUNDARY_TIMES),
            "etype": ["order"] * 4,
        }
    )

    views = split_event_windows(events)

    assert views.context_events["seq"].tolist() == [1]
    assert views.evidence_events["seq"].tolist() == [2, 3]
    assert views.future_forbidden["seq"].tolist() == [4]
    assert views.row_counts == {
        "context_events": 1,
        "evidence_events": 2,
        "future_forbidden": 1,
    }
    combined = pd.concat(
        [
            views.context_events,
            views.evidence_events,
            views.future_forbidden,
        ]
    ).sort_index()
    pd.testing.assert_frame_equal(combined, events)


def test_split_event_windows_rejects_missing_or_invalid_timestamps():
    with pytest.raises(ValueError, match="ts"):
        split_event_windows(pd.DataFrame({"seq": [1]}))

    with pytest.raises(ValueError, match="invalid"):
        split_event_windows(pd.DataFrame({"ts": [pd.NaT]}))


def test_canonical_event_block_stably_sorts_once_and_exposes_positions():
    events = pd.DataFrame(
        {
            "channel_no": [2014] * 4,
            "seq": [4, 2, 1, 3],
            "ts": pd.to_datetime(
                [
                    BOUNDARY_TIMES[3],
                    BOUNDARY_TIMES[1],
                    BOUNDARY_TIMES[0],
                    BOUNDARY_TIMES[2],
                ],
                format="mixed",
            ),
            "etype": ["order"] * 4,
            "code": ["000001"] * 4,
            "side": ["B"] * 4,
            "price_tick": [100] * 4,
            "qty": [10] * 4,
            "order_id": [4, 2, 1, 3],
            "bid_id": [0] * 4,
            "ask_id": [0] * 4,
            "ord_type": ["L"] * 4,
        }
    )

    block = canonicalize_event_block(events)
    views = split_event_windows(block)

    assert block.frame["seq"].tolist() == [1, 2, 3, 4]
    assert block.context_positions.tolist() == [0]
    assert block.evidence_positions.tolist() == [1, 2]
    assert block.future_positions.tolist() == [3]
    assert not block.context_positions.flags.writeable
    assert views.canonical_block is block
    assert views.context_events["seq"].tolist() == [1]
    assert views.evidence_events["seq"].tolist() == [2, 3]
    assert views.future_forbidden["seq"].tolist() == [4]


def test_open3m_window_uses_exact_0933_boundary_and_can_repartition_block():
    specs = load_formal_evaluation_specs()
    open1h = specs.factor_windows["open1h_v1"]
    open3m = specs.factor_windows["open3m_v1"]
    events = pd.DataFrame(
        {
            "seq": list(range(1, 10)),
            "ts": pd.to_datetime(
                [
                    "2024-01-02 09:29:59.999",
                    "2024-01-02 09:30:00",
                    "2024-01-02 09:32:59.999",
                    "2024-01-02 09:33:00",
                    "2024-01-02 09:44:00",
                    "2024-01-02 09:44:59.999",
                    "2024-01-02 09:45:00",
                    "2024-01-02 10:29:59.999",
                    "2024-01-02 10:30:00",
                ],
                format="mixed",
            ),
            "etype": ["order"] * 9,
            "channel_no": [2014] * 9,
            "code": ["000001"] * 9,
            "side": ["B"] * 9,
            "price_tick": [100] * 9,
            "qty": [10] * 9,
            "order_id": list(range(1, 10)),
            "bid_id": [0] * 9,
            "ask_id": [0] * 9,
            "ord_type": ["L"] * 9,
        }
    )

    direct = split_event_windows(events, window_spec=open3m)
    assert direct.window_spec is open3m
    assert direct.context_events["seq"].tolist() == [1]
    assert direct.evidence_events["seq"].tolist() == [2, 3]
    assert direct.future_forbidden["seq"].tolist() == [4, 5, 6, 7, 8, 9]

    # A standardized allocation may be repartitioned without re-reading raw input.
    block = canonicalize_event_block(events, window_spec=open1h)
    repartitioned = split_event_windows(block, window_spec=open3m)
    assert repartitioned.evidence_events["seq"].tolist() == [2, 3]
    assert repartitioned.canonical_block.window_spec is open3m
