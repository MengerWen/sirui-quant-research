from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algobench.formal_pair_observability import (
    calibration_anchor_is_observable,
    calibration_observability_mask,
)


DAY = "2024-01-02"
START_NS = pd.Timestamp(f"{DAY} 09:30:00").value
END_NS = pd.Timestamp(f"{DAY} 09:35:00").value
WINDOW_NS = 3_110_000_000


def test_cancel_first_requires_room_before_exclusive_evidence_end():
    assert calibration_anchor_is_observable(
        cancel_ts_ns=END_NS - WINDOW_NS - 1,
        sequence_mode="cancel_first",
        evidence_start_ns=START_NS,
        evidence_end_exclusive_ns=END_NS,
        candidate_window_ns=WINDOW_NS,
    )
    assert not calibration_anchor_is_observable(
        cancel_ts_ns=END_NS - WINDOW_NS,
        sequence_mode="cancel_first",
        evidence_start_ns=START_NS,
        evidence_end_exclusive_ns=END_NS,
        candidate_window_ns=WINDOW_NS,
    )


def test_replace_first_keeps_exact_complete_left_observation_window():
    assert calibration_anchor_is_observable(
        cancel_ts_ns=START_NS + WINDOW_NS,
        sequence_mode="replace_first",
        evidence_start_ns=START_NS,
        evidence_end_exclusive_ns=END_NS,
        candidate_window_ns=WINDOW_NS,
    )
    assert not calibration_anchor_is_observable(
        cancel_ts_ns=START_NS + WINDOW_NS - 1,
        sequence_mode="replace_first",
        evidence_start_ns=START_NS,
        evidence_end_exclusive_ns=END_NS,
        candidate_window_ns=WINDOW_NS,
    )


def test_observability_mask_is_sequence_specific_and_never_extends_evidence():
    cancel_ts = np.asarray(
        [
            END_NS - WINDOW_NS - 1,
            END_NS - WINDOW_NS,
            START_NS + WINDOW_NS,
            START_NS + WINDOW_NS - 1,
        ],
        dtype=np.int64,
    )
    sequences = np.asarray(
        ["cancel_first", "cancel_first", "replace_first", "replace_first"],
        dtype=object,
    )

    mask = calibration_observability_mask(
        cancel_ts,
        sequences,
        evidence_start_ns=START_NS,
        evidence_end_exclusive_ns=END_NS,
        candidate_window_ns=WINDOW_NS,
    )

    assert mask.tolist() == [True, False, True, False]
    with pytest.raises(ValueError, match="inside the evidence window"):
        calibration_anchor_is_observable(
            cancel_ts_ns=END_NS,
            sequence_mode="cancel_first",
            evidence_start_ns=START_NS,
            evidence_end_exclusive_ns=END_NS,
            candidate_window_ns=WINDOW_NS,
        )
