"""Leakage-safe logical views over one in-memory stock-day event slice.

The physical extraction remains a whole-day operation.  This module defines
the consumer boundary: pre-open rows are context only, the first trading hour
is the only factor evidence, and rows at or after 10:30 are forbidden input to
factor builders.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


EVIDENCE_START = pd.Timedelta(hours=9, minutes=30)
EVIDENCE_END = pd.Timedelta(hours=10, minutes=30)
FORMAL_WINDOW_VERSION = "open1h_v1"


@dataclass(frozen=True)
class EventWindows:
    """Three exhaustive and mutually exclusive logical event views."""

    context_events: pd.DataFrame
    evidence_events: pd.DataFrame
    future_forbidden: pd.DataFrame

    @property
    def row_counts(self) -> dict[str, int]:
        return {
            "context_events": len(self.context_events),
            "evidence_events": len(self.evidence_events),
            "future_forbidden": len(self.future_forbidden),
        }


def split_event_windows(events: pd.DataFrame, *, timestamp_column: str = "ts") -> EventWindows:
    """Partition one stock-day without sorting or changing the source frame.

    Boundaries are evaluated against the calendar date of each timestamp:
    ``context < 09:30``, ``09:30 <= evidence < 10:30``, and
    ``future_forbidden >= 10:30``.
    """

    if timestamp_column not in events.columns:
        raise ValueError(f"events missing required timestamp column: {timestamp_column}")
    if events.empty:
        empty = events.copy()
        return EventWindows(empty.copy(), empty.copy(), empty.copy())

    timestamps = pd.to_datetime(events[timestamp_column], errors="coerce")
    if timestamps.isna().any():
        invalid = int(timestamps.isna().sum())
        raise ValueError(f"events contain {invalid} invalid {timestamp_column} timestamp(s)")
    try:
        day = timestamps.dt.normalize()
    except AttributeError as exc:
        raise ValueError(f"events contain incompatible {timestamp_column} timestamps") from exc
    if day.nunique(dropna=False) != 1:
        raise ValueError("event window splitting requires exactly one stock-day")

    start = day + EVIDENCE_START
    end = day + EVIDENCE_END
    context_mask = timestamps.lt(start)
    evidence_mask = timestamps.ge(start) & timestamps.lt(end)
    future_mask = timestamps.ge(end)
    membership = (
        context_mask.astype("int8")
        + evidence_mask.astype("int8")
        + future_mask.astype("int8")
    )
    if not membership.eq(1).all():
        raise RuntimeError("event window masks must be exhaustive and mutually exclusive")

    return EventWindows(
        context_events=events.loc[context_mask].copy(),
        evidence_events=events.loc[evidence_mask].copy(),
        future_forbidden=events.loc[future_mask].copy(),
    )
