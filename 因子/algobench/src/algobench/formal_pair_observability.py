"""Observation-completeness rules used only by kernel calibration."""

from __future__ import annotations

from numbers import Integral

import numpy as np


CALIBRATION_SEQUENCES = frozenset({"cancel_first", "replace_first"})


def calibration_anchor_is_observable(
    *,
    cancel_ts_ns: object,
    sequence_mode: object,
    evidence_start_ns: object,
    evidence_end_exclusive_ns: object,
    candidate_window_ns: object,
) -> bool:
    """Return whether an anchor has the full sequence-specific opportunity."""

    cancel = _integer_ns(cancel_ts_ns, "cancel_ts_ns")
    start = _integer_ns(evidence_start_ns, "evidence_start_ns")
    end = _integer_ns(evidence_end_exclusive_ns, "evidence_end_exclusive_ns")
    window = _integer_ns(candidate_window_ns, "candidate_window_ns")
    if start >= end:
        raise ValueError("evidence window must be non-empty")
    if window <= 0:
        raise ValueError("candidate_window_ns must be positive")
    if not start <= cancel < end:
        raise ValueError("cancel anchor must be inside the evidence window")
    sequence = str(sequence_mode).strip().lower()
    if sequence not in CALIBRATION_SEQUENCES:
        raise ValueError(f"unsupported calibration sequence: {sequence_mode!r}")
    if sequence == "cancel_first":
        return cancel + window < end
    return cancel - window >= start


def calibration_observability_mask(
    cancel_ts_ns: object,
    sequence_mode: object,
    *,
    evidence_start_ns: object,
    evidence_end_exclusive_ns: object,
    candidate_window_ns: object,
) -> np.ndarray:
    """Vectorized form of :func:`calibration_anchor_is_observable`."""

    cancel = np.asarray(cancel_ts_ns, dtype=np.int64)
    sequence = np.asarray(sequence_mode, dtype=object)
    if cancel.ndim != 1 or sequence.ndim != 1 or cancel.shape != sequence.shape:
        raise ValueError("calibration observability arrays must be aligned vectors")
    start = _integer_ns(evidence_start_ns, "evidence_start_ns")
    end = _integer_ns(evidence_end_exclusive_ns, "evidence_end_exclusive_ns")
    window = _integer_ns(candidate_window_ns, "candidate_window_ns")
    if start >= end:
        raise ValueError("evidence window must be non-empty")
    if window <= 0:
        raise ValueError("candidate_window_ns must be positive")
    if np.any((cancel < start) | (cancel >= end)):
        raise ValueError("cancel anchor must be inside the evidence window")
    normalized = np.asarray(
        [str(value).strip().lower() for value in sequence], dtype=object
    )
    cancel_first = normalized == "cancel_first"
    replace_first = normalized == "replace_first"
    if np.any(~(cancel_first | replace_first)):
        unknown = sorted(set(normalized[~(cancel_first | replace_first)].tolist()))
        raise ValueError(f"unsupported calibration sequence values: {unknown}")
    return (cancel_first & ((cancel + window) < end)) | (
        replace_first & ((cancel - window) >= start)
    )


def _integer_ns(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, Integral):
        raise TypeError(f"{name} must be integer nanoseconds")
    return int(value)
