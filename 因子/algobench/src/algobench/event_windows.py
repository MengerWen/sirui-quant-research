"""Leakage-safe logical views over one in-memory stock-day event slice.

The physical extraction remains a whole-day operation.  This module defines
the consumer boundary: pre-open rows are context only, the first trading hour
is the only factor evidence, and rows at or after 10:30 are forbidden input to
factor builders.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .paths import ensure_reuse_paths


EVIDENCE_START = pd.Timedelta(hours=9, minutes=30)
EVIDENCE_END = pd.Timedelta(hours=10, minutes=30)
FORMAL_WINDOW_VERSION = "open1h_v1"


@dataclass(frozen=True)
class CanonicalEventBlock:
    """One standardized and stably sorted stock-day event allocation."""

    frame: pd.DataFrame
    context_positions: np.ndarray
    evidence_positions: np.ndarray
    future_positions: np.ndarray

    def __post_init__(self) -> None:
        if not isinstance(self.frame, pd.DataFrame):
            raise TypeError("canonical event frame must be a DataFrame")
        positions = (
            self.context_positions,
            self.evidence_positions,
            self.future_positions,
        )
        combined = np.concatenate(positions)
        if (
            len(combined) != len(self.frame)
            or not np.array_equal(
                np.sort(combined),
                np.arange(len(self.frame), dtype=np.int64),
            )
        ):
            raise ValueError(
                "canonical event positions must partition the frame"
            )
        for values in positions:
            if values.dtype != np.dtype("int64"):
                raise TypeError("canonical event positions must be int64")
            values.setflags(write=False)

    @property
    def replay_positions(self) -> np.ndarray:
        positions = np.sort(
            np.concatenate(
                (self.context_positions, self.evidence_positions)
            ),
            kind="stable",
        )
        positions.setflags(write=False)
        return positions


@dataclass(frozen=True)
class EventWindows:
    """Three exhaustive and mutually exclusive logical event views."""

    context_events: pd.DataFrame
    evidence_events: pd.DataFrame
    future_forbidden: pd.DataFrame
    canonical_block: CanonicalEventBlock | None = None

    @property
    def row_counts(self) -> dict[str, int]:
        return {
            "context_events": len(self.context_events),
            "evidence_events": len(self.evidence_events),
            "future_forbidden": len(self.future_forbidden),
        }


def canonicalize_event_block(
    events: pd.DataFrame,
    *,
    timestamp_column: str = "ts",
) -> CanonicalEventBlock:
    """Normalize types and stable order exactly once for a stock-day."""

    ensure_reuse_paths()
    from lowlat.events import standardize_events

    frame = standardize_events(
        events,
        passthrough_vendor_side=True,
    )
    context, evidence, future = _window_position_arrays(
        frame,
        timestamp_column=timestamp_column,
    )
    frame["formal_view"] = "future_forbidden"
    frame.loc[context, "formal_view"] = "context"
    frame.loc[evidence, "formal_view"] = "evidence"
    return CanonicalEventBlock(
        frame=frame,
        context_positions=context,
        evidence_positions=evidence,
        future_positions=future,
    )


def split_event_windows(
    events: pd.DataFrame | CanonicalEventBlock,
    *,
    timestamp_column: str = "ts",
) -> EventWindows:
    """Partition one stock-day without sorting or changing the source frame.

    Boundaries are evaluated against the calendar date of each timestamp:
    ``context < 09:30``, ``09:30 <= evidence < 10:30``, and
    ``future_forbidden >= 10:30``.
    """

    if isinstance(events, CanonicalEventBlock):
        block = events
        return EventWindows(
            context_events=block.frame.iloc[block.context_positions],
            evidence_events=block.frame.iloc[block.evidence_positions],
            future_forbidden=block.frame.iloc[block.future_positions],
            canonical_block=block,
        )
    if timestamp_column not in events.columns:
        raise ValueError(f"events missing required timestamp column: {timestamp_column}")
    if events.empty:
        empty = events.copy()
        return EventWindows(empty.copy(), empty.copy(), empty.copy())

    context_positions, evidence_positions, future_positions = (
        _window_position_arrays(events, timestamp_column=timestamp_column)
    )
    return EventWindows(
        context_events=events.iloc[context_positions].copy(),
        evidence_events=events.iloc[evidence_positions].copy(),
        future_forbidden=events.iloc[future_positions].copy(),
    )


def _window_position_arrays(
    events: pd.DataFrame,
    *,
    timestamp_column: str,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if timestamp_column not in events.columns:
        raise ValueError(
            f"events missing required timestamp column: {timestamp_column}"
        )
    if events.empty:
        empty = np.empty(0, dtype=np.int64)
        return empty.copy(), empty.copy(), empty.copy()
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

    return (
        np.flatnonzero(context_mask.to_numpy()).astype(
            np.int64, copy=False
        ),
        np.flatnonzero(evidence_mask.to_numpy()).astype(
            np.int64, copy=False
        ),
        np.flatnonzero(future_mask.to_numpy()).astype(
            np.int64, copy=False
        ),
    )
