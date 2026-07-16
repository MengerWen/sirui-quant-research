from __future__ import annotations

import pandas as pd
import pytest

from algobench.event_windows import split_event_windows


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

