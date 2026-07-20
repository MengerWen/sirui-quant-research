from __future__ import annotations

import pandas as pd
import pytest

from algobench.event_windows import (
    canonicalize_event_block,
    split_event_windows,
)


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
                ]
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
