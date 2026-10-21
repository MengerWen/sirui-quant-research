"""Leakage-safe logical views over one in-memory stock-day event slice.

The physical extraction remains a whole-day operation.  This module defines
the consumer boundary: pre-open rows are context only, the configured factor
window is the only evidence, and rows at or after its exclusive end are
forbidden input to factor builders.  The compatibility default is 09:30--10:30.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .formal_evaluation_specs import FactorWindowSpec, default_factor_window_spec
from .paths import ensure_reuse_paths


_DEFAULT_WINDOW_SPEC = default_factor_window_spec()
# Compatibility constants for older callers. Runtime logic uses the spec.
EVIDENCE_START = pd.Timedelta(hours=9, minutes=30)
EVIDENCE_END = pd.Timedelta(hours=10, minutes=30)
FORMAL_WINDOW_VERSION = _DEFAULT_WINDOW_SPEC.window_id


@dataclass(frozen=True)
class CanonicalEventArrays:
    """Compact replay columns prepared alongside a canonical event frame."""

    kind: np.ndarray
    evidence: np.ndarray
    seq: np.ndarray
    event_pos: np.ndarray
    ts_ns: np.ndarray
    qty: np.ndarray
    price_tick: np.ndarray
    order_id: np.ndarray
    bid_id: np.ndarray
    ask_id: np.ndarray
    side: np.ndarray
    ord_type: np.ndarray

    def __post_init__(self) -> None:
        arrays = tuple(getattr(self, field) for field in self.__dataclass_fields__)
        lengths = {len(values) for values in arrays}
        if len(lengths) != 1:
            raise ValueError("canonical event arrays must have equal lengths")
        expected = {
            "kind": np.dtype("int8"),
            "evidence": np.dtype("bool"),
            "seq": np.dtype("int64"),
            "event_pos": np.dtype("int64"),
            "ts_ns": np.dtype("int64"),
            "qty": np.dtype("int64"),
            "price_tick": np.dtype("int64"),
            "order_id": np.dtype("int64"),
            "bid_id": np.dtype("int64"),
            "ask_id": np.dtype("int64"),
            "side": np.dtype("int8"),
            "ord_type": np.dtype("int8"),
        }
        for field, dtype in expected.items():
            values = getattr(self, field)
            if values.dtype != dtype:
                raise TypeError(f"canonical event array {field} must be {dtype}")
            values.setflags(write=False)


@dataclass(frozen=True)
class CanonicalEventBlock:
    """One standardized and stably sorted stock-day event allocation."""

    frame: pd.DataFrame
    context_positions: np.ndarray
    evidence_positions: np.ndarray
    future_positions: np.ndarray
    window_spec: FactorWindowSpec = _DEFAULT_WINDOW_SPEC
    event_arrays: CanonicalEventArrays | None = None
    deferred_post_state: bool = False

    def __post_init__(self) -> None:
        if type(self.deferred_post_state) is not bool:
            raise TypeError('deferred_post_state must be a boolean')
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
        if self.event_arrays is not None and len(self.event_arrays.kind) != len(
            self.frame
        ):
            raise ValueError("canonical event arrays must align with the frame")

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


def attach_numeric_events(canonical):
    """通过值域检查后共享规范化数值列；不适用的输入走原有入口。"""
    from dataclasses import replace
    from .event_windows import CanonicalEventArrays
    f=canonical.frame
    if f.empty or canonical.event_arrays is not None:return canonical
    kind=f.etype.map({'order':0,'trade':1,'cancel':2})
    sides=f.side.map({'B':1,'S':-1})
    types=f.ord_type.replace('','L').map({'L':0,'M':1,'U':2})
    orders=f.etype.eq('order')
    if kind.isna().any() or sides[orders].isna().any() or types[orders].isna().any():return canonical
    arrays=CanonicalEventArrays(kind=kind.to_numpy(np.int8),evidence=f.formal_view.eq('evidence').to_numpy(bool),
        ts_ns=f.ts.to_numpy('datetime64[ns]').astype(np.int64,copy=False),
        side=sides.fillna(0).to_numpy(np.int8),ord_type=types.fillna(0).to_numpy(np.int8),
        **{k:f[k].to_numpy(np.int64,copy=False) for k in ('seq','event_pos','qty','price_tick','order_id','bid_id','ask_id')})
    return replace(canonical,event_arrays=arrays)



@dataclass(frozen=True)
class EventWindows:
    """Three exhaustive and mutually exclusive logical event views."""

    context_events: pd.DataFrame
    evidence_events: pd.DataFrame
    future_forbidden: pd.DataFrame
    canonical_block: CanonicalEventBlock | None = None
    window_spec: FactorWindowSpec = _DEFAULT_WINDOW_SPEC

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
    window_spec: FactorWindowSpec | None = None,
) -> CanonicalEventBlock:
    """Normalize types and stable order exactly once for a stock-day."""

    spec = _window_spec(window_spec)
    ensure_reuse_paths()
    from lowlat.events import standardize_events

    frame = standardize_events(
        events,
        passthrough_vendor_side=True,
    )
    context, evidence, future = _window_position_arrays(
        frame,
        timestamp_column=timestamp_column,
        window_spec=spec,
    )
    frame["formal_view"] = "future_forbidden"
    frame.loc[context, "formal_view"] = "context"
    frame.loc[evidence, "formal_view"] = "evidence"
    return CanonicalEventBlock(
        frame=frame,
        context_positions=context,
        evidence_positions=evidence,
        future_positions=future,
        window_spec=spec,
    )


def split_event_windows(
    events: pd.DataFrame | CanonicalEventBlock,
    *,
    timestamp_column: str = "ts",
    window_spec: FactorWindowSpec | None = None,
) -> EventWindows:
    """Partition one stock-day without sorting or changing the source frame.

    Boundaries are evaluated against the calendar date of each timestamp and
    the supplied ``window_spec``.  Under the compatibility default they are
    ``context < 09:30``, ``09:30 <= evidence < 10:30``, and
    ``future_forbidden >= 10:30``.
    """

    if isinstance(events, CanonicalEventBlock):
        spec = events.window_spec if window_spec is None else _window_spec(window_spec)
        block = (
            events
            if spec.spec_hash == events.window_spec.spec_hash
            else _retarget_canonical_block(
                events,
                timestamp_column=timestamp_column,
                window_spec=spec,
            )
        )
        return EventWindows(
            context_events=block.frame.iloc[block.context_positions],
            evidence_events=block.frame.iloc[block.evidence_positions],
            future_forbidden=block.frame.iloc[block.future_positions],
            canonical_block=block,
            window_spec=spec,
        )
    spec = _window_spec(window_spec)
    if timestamp_column not in events.columns:
        raise ValueError(f"events missing required timestamp column: {timestamp_column}")
    if events.empty:
        empty = events.copy()
        return EventWindows(
            empty.copy(),
            empty.copy(),
            empty.copy(),
            window_spec=spec,
        )

    context_positions, evidence_positions, future_positions = (
        _window_position_arrays(
            events,
            timestamp_column=timestamp_column,
            window_spec=spec,
        )
    )
    return EventWindows(
        context_events=events.iloc[context_positions].copy(),
        evidence_events=events.iloc[evidence_positions].copy(),
        future_forbidden=events.iloc[future_positions].copy(),
        window_spec=spec,
    )


def _window_position_arrays(
    events: pd.DataFrame,
    *,
    timestamp_column: str,
    window_spec: FactorWindowSpec,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if timestamp_column not in events.columns:
        raise ValueError(
            f"events missing required timestamp column: {timestamp_column}"
        )
    if events.empty:
        empty = np.empty(0, dtype=np.int64)
        return empty.copy(), empty.copy(), empty.copy()
    source = events[timestamp_column]
    timestamps = source if pd.api.types.is_datetime64_any_dtype(source.dtype) else pd.to_datetime(source, errors="coerce")
    if timestamps.isna().any():
        invalid = int(timestamps.isna().sum())
        raise ValueError(f"events contain {invalid} invalid {timestamp_column} timestamp(s)")
    try:
        day = timestamps.dt.normalize()
    except AttributeError as exc:
        raise ValueError(f"events contain incompatible {timestamp_column} timestamps") from exc
    if day.nunique(dropna=False) != 1:
        raise ValueError("event window splitting requires exactly one stock-day")

    start = day + _time_offset(window_spec.evidence_start)
    end = day + _time_offset(window_spec.evidence_end_exclusive)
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


def _retarget_canonical_block(
    block: CanonicalEventBlock,
    *,
    timestamp_column: str,
    window_spec: FactorWindowSpec,
) -> CanonicalEventBlock:
    context, evidence, future = _window_position_arrays(
        block.frame,
        timestamp_column=timestamp_column,
        window_spec=window_spec,
    )
    frame = block.frame.copy()
    frame["formal_view"] = "future_forbidden"
    frame.loc[context, "formal_view"] = "context"
    frame.loc[evidence, "formal_view"] = "evidence"
    return CanonicalEventBlock(
        frame=frame,
        context_positions=context,
        evidence_positions=evidence,
        future_positions=future,
        window_spec=window_spec,
        deferred_post_state=block.deferred_post_state,
    )


def _window_spec(value: FactorWindowSpec | None) -> FactorWindowSpec:
    if value is None:
        return _DEFAULT_WINDOW_SPEC
    if not isinstance(value, FactorWindowSpec):
        raise TypeError("window_spec must be a FactorWindowSpec")
    return value


def _time_offset(value) -> pd.Timedelta:
    return pd.Timedelta(
        hours=value.hour,
        minutes=value.minute,
        seconds=value.second,
        microseconds=value.microsecond,
    )
