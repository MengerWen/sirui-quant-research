"""Historical, stock-local cancellation cadence from exchange-time messages."""

from __future__ import annotations

import numpy as np


SECOND = 1_000_000_000
MINUTE = 60 * SECOND
MILLISECOND = SECOND // 1000
SESSIONS = ((570, 690), (780, 897))
WINDOWS = (3, 5)
SNAPSHOT_GAP = 9 * SECOND
MIN_GAP = SECOND
MAX_GAP = 10 * SECOND
PERIOD = 500 * MILLISECOND
TOLERANCE = 20 * MILLISECOND


def window_grid(midnight: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return absolute left/right clocks and widths for complete session windows."""
    windows = sorted(
        (end, width)
        for start, stop in SESSIONS
        for width in WINDOWS
        for end in range(start + width, stop + 1)
    )
    end, width = np.asarray(windows, dtype=np.int64).T
    return midnight + (end - width) * MINUTE, midnight + end * MINUTE, width


def _prefix(flags: np.ndarray) -> np.ndarray:
    # The leading zero on flags puts each adjoining pair at its right event.
    return np.r_[0, 0, np.cumsum(flags, dtype=np.int64)]


class CancelGapScan:
    """Prepare once per stock-day, then serve point-in-time window queries."""

    def __init__(self, cancel_ns: np.ndarray, snapshot_ns: np.ndarray) -> None:
        self.cancel_ns = np.unique(cancel_ns)
        self.snapshot_ns = np.unique(snapshot_ns)
        gaps = np.diff(self.cancel_ns)
        eligible = (gaps >= MIN_GAP) & (gaps < MAX_GAP)
        phase = gaps % PERIOD
        matched = eligible & (np.minimum(phase, PERIOD - phase) <= TOLERANCE)
        self.eligible = _prefix(eligible)
        self.matched = _prefix(matched)
        self.snap_breaks = _prefix(np.diff(self.snapshot_ns) > SNAPSHOT_GAP)

    def measure(
        self, left: np.ndarray, right: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Return counts, heartbeat coverage and a ratio for each half-open window."""
        start, stop = np.searchsorted(self.cancel_ns, (left, right))
        first_pair = np.minimum(start + 1, stop)
        eligible = self.eligible[stop] - self.eligible[first_pair]
        matched = self.matched[stop] - self.matched[first_pair]

        covered = np.zeros(len(left), dtype=bool)
        first, end = np.searchsorted(self.snapshot_ns, (left, right))
        have = first < end
        begin, last = first[have], end[have] - 1
        covered[have] = (
            (self.snapshot_ns[begin] - left[have] <= SNAPSHOT_GAP)
            & (right[have] - self.snapshot_ns[last] <= SNAPSHOT_GAP)
            & (self.snap_breaks[end[have]] == self.snap_breaks[begin + 1])
        )
        ratio = np.full(len(left), np.nan)
        np.divide(matched, eligible, out=ratio, where=covered & (eligible > 0))
        return eligible, matched, covered, ratio
