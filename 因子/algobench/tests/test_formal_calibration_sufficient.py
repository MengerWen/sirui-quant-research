from __future__ import annotations

import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal
import pytest

from algobench.formal_artifact_commit import begin_artifact_generation
from algobench.formal_calibration_sufficient import (
    CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
    REAL_COLUMNS,
    CalibrationSelectionState,
    CalibrationSufficientResult,
    CalibrationSufficientSink,
    calibration_sufficient_from_store,
    finish_calibration_selection,
    read_calibration_sufficient,
    update_calibration_selection,
    write_calibration_sufficient,
)
from algobench.formal_pairing import (
    PAIR_CANDIDATE_SCHEMA_VERSION,
    PairCandidateBatchConfig,
    build_pair_candidate_store,
    pair_candidate_fingerprint,
)


DAY = "2021-01-04"


def _candidate(
    *,
    cancel_order_id: int = 1,
    cancel_seq: int = 10,
    replacement_order_id: int = 2,
    replacement_submit_seq: int = 12,
    wall: float = 0.1,
    events: float = 2.0,
    cancel_qty: float = 100.0,
    replacement_qty: float = 90.0,
    date: str = DAY,
) -> dict[str, object]:
    return {
        "date": date,
        "code": "000001",
        "side": "B",
        "cancel_order_id": cancel_order_id,
        "cancel_seq": cancel_seq,
        "cancel_ts": pd.Timestamp(f"{date} 09:30:00"),
        "replacement_order_id": replacement_order_id,
        "replacement_submit_seq": replacement_submit_seq,
        "replacement_submit_ts": pd.Timestamp(f"{date} 09:30:00.100"),
        "cancel_event_qty": cancel_qty,
        "replacement_submit_qty": replacement_qty,
        "cancel_spread_ticks_pre": 2.0,
        "abs_delta_t_seconds": wall,
        "abs_delta_event_count": events,
        "abs_log_qty_ratio_cancelled": abs(
            np.log((replacement_qty + 1e-12) / (cancel_qty + 1e-12))
        )
        if cancel_qty > 0 and replacement_qty > 0
        else np.nan,
        "abs_price_diff_ticks": 1.0,
        "price_distance_spread_units": 0.5,
    }


def _select_in_parts(frame: pd.DataFrame, boundaries: tuple[int, ...]):
    state = CalibrationSelectionState.create()
    start = 0
    for end in boundaries:
        update_calibration_selection(
            frame.iloc[start:end].copy(),
            state,
            schema_version=PAIR_CANDIDATE_SCHEMA_VERSION,
        )
        start = end
    return finish_calibration_selection(state)


def test_tie_break_and_candidate_hash_are_batch_boundary_invariant():
    frame = pd.DataFrame(
        [
            _candidate(replacement_order_id=9, replacement_submit_seq=30, wall=0.4, events=1),
            _candidate(replacement_order_id=8, replacement_submit_seq=25, wall=0.1, events=4),
            _candidate(replacement_order_id=7, replacement_submit_seq=24, wall=0.1, events=2),
            _candidate(replacement_order_id=6, replacement_submit_seq=24, wall=0.1, events=2),
            _candidate(cancel_order_id=3, cancel_seq=40, replacement_order_id=10),
        ]
    )
    frame["schema_version"] = PAIR_CANDIDATE_SCHEMA_VERSION

    one = _select_in_parts(frame, (len(frame),))
    split = _select_in_parts(frame, (1, 2, 4, 5))

    assert one.candidate_hash == split.candidate_hash
    assert_frame_equal(one.rows.to_pandas(), split.rows.to_pandas(), check_exact=True)
    selected = one.rows.to_pandas().set_index("cancel_order_id")
    assert int(selected.loc[1, "replacement_submit_qty"]) == 90
    # The final wall/event/submit-seq tie is won by replacement order id 6.
    state = CalibrationSelectionState.create()
    chosen = update_calibration_selection(frame, state)
    assert int(chosen.loc[chosen["cancel_order_id"].eq(1), "replacement_order_id"].iloc[0]) == 6


def test_calibration_retained_bytes_are_bounded_by_cancel_anchors_not_edges():
    def reduce_edges(count: int) -> CalibrationSufficientResult:
        state = CalibrationSelectionState.create()
        rows = pd.DataFrame(
            [
                _candidate(
                    replacement_order_id=1000 + number,
                    replacement_submit_seq=1000 + number,
                    wall=0.001 + number / 1_000_000,
                )
                for number in range(count)
            ]
        )
        update_calibration_selection(rows, state)
        return finish_calibration_selection(state)

    small = reduce_edges(4)
    large = reduce_edges(400)

    assert small.rows.num_rows == large.rows.num_rows == 1
    assert small.retained_bytes() == large.retained_bytes()


def test_training_and_positive_quantity_filters_and_forbidden_columns():
    frame = pd.DataFrame(
        [
            _candidate(replacement_order_id=2),
            _candidate(replacement_order_id=3, cancel_qty=0),
            _candidate(replacement_order_id=4, replacement_qty=-1),
            _candidate(replacement_order_id=5, replacement_qty=np.nan),
            _candidate(replacement_order_id=6, date="2023-01-03"),
        ]
    )
    state = CalibrationSelectionState.create()
    update_calibration_selection(frame, state)
    result = finish_calibration_selection(state)

    assert result.training_rows_before_qty == 4
    assert result.training_rows_after_qty == 1
    assert result.dropped_nontraining_rows == 1
    assert result.rows.num_rows == 1

    with pytest.raises(ValueError, match="forbidden"):
        update_calibration_selection(
            frame.assign(forward_return=0.1), CalibrationSelectionState.create()
        )
    with pytest.raises(KeyError, match="missing calibration columns"):
        update_calibration_selection(
            frame.drop(columns="cancel_ts"), CalibrationSelectionState.create()
        )


def test_v1_and_v2_inputs_select_identical_rows_but_keep_hash_contracts():
    frame = pd.DataFrame([_candidate(), _candidate(replacement_order_id=3, wall=0.2)])
    v1_state = CalibrationSelectionState.create()
    update_calibration_selection(frame, v1_state, schema_version="pair_candidates_v1")
    v1 = finish_calibration_selection(v1_state)
    v2_state = CalibrationSelectionState.create()
    update_calibration_selection(
        frame.assign(schema_version=PAIR_CANDIDATE_SCHEMA_VERSION), v2_state
    )
    v2 = finish_calibration_selection(v2_state)

    assert_frame_equal(v1.rows.to_pandas(), v2.rows.to_pandas(), check_exact=True)
    assert v1.candidate_hash != v2.candidate_hash
    assert v2.candidate_hash.startswith("pair_candidate_fingerprint_v2:")


def test_stream_sink_matches_full_store_for_arbitrary_parquet_batches(tmp_path):
    start = pd.Timestamp(f"{DAY} 09:30:00")
    lifecycle = pd.DataFrame(
        [
            {
                "date": DAY,
                "code": "000001",
                "channel_no": 2014,
                "order_id": 1,
                "submit_seq": 1,
                "submit_ts": start,
                "side": "B",
                "ord_type": "L",
                "submit_price_tick": 100.0,
                "submit_qty": 100.0,
                "trade_events": [],
                "cancel_events": [
                    {"seq": 10, "ts": start + pd.Timedelta(milliseconds=10), "qty": 100.0, "remaining_before": 100.0, "remaining_after": 0.0}
                ],
            },
            *[
                {
                    "date": DAY,
                    "code": "000001",
                    "channel_no": 2014,
                    "order_id": order_id,
                    "submit_seq": 10 + order_id,
                    "submit_ts": start + pd.Timedelta(milliseconds=10 + order_id),
                    "side": "B",
                    "ord_type": "L",
                    "submit_price_tick": 100.0 + order_id,
                    "submit_qty": 80.0 + order_id,
                    "trade_events": [],
                    "cancel_events": [],
                }
                for order_id in range(2, 10)
            ],
        ]
    )
    prestate = pd.DataFrame(
        [{"seq": 10, "event_leg": "cancel", "action_order_id": 1, "spread_ticks_pre": 2.0}]
    )
    sink = CalibrationSufficientSink(audit_stream=True)
    store = build_pair_candidate_store(
        lifecycle,
        prestate,
        staging_path=tmp_path / "pairs.parquet",
        batch_config=PairCandidateBatchConfig(
            cancel_batch_size=1,
            max_pairs_per_batch=2,
            parquet_row_group_rows=2,
        ),
        additional_sinks=(sink,),
    )
    assert isinstance(sink.result, CalibrationSufficientResult)
    assert sink.result.stream_fingerprint == pair_candidate_fingerprint(store)
    replay = calibration_sufficient_from_store(store, batch_size=3)

    assert sink.result.candidate_hash == replay.candidate_hash
    assert sink.retained_bytes() == sink.result.retained_bytes()
    assert sink.result.training_rows_after_qty == replay.training_rows_after_qty
    assert_frame_equal(
        sink.result.rows.to_pandas(), replay.rows.to_pandas(), check_exact=True
    )


def test_sufficient_generation_round_trip_is_manifest_gated(tmp_path):
    state = CalibrationSelectionState.create()
    update_calibration_selection(pd.DataFrame([_candidate()]), state)
    result = finish_calibration_selection(state)
    root = tmp_path / "calibration"
    generation = begin_artifact_generation(root)

    manifest = write_calibration_sufficient(
        generation, result, date=DAY, code="000001"
    )
    loaded, metadata = read_calibration_sufficient(root)

    assert manifest == root / "manifest.json"
    assert metadata["candidate_hash"] == result.candidate_hash
    assert metadata["source_pair_schema_version"] == PAIR_CANDIDATE_SCHEMA_VERSION
    assert metadata["tie_break_version"]
    assert metadata["training_interval_version"]
    assert_frame_equal(loaded.rows.to_pandas(), result.rows.to_pandas(), check_exact=True)


def test_empty_batch_selection_is_well_formed():
    empty = pd.DataFrame(columns=[*_candidate().keys()])
    state = CalibrationSelectionState.create()
    update_calibration_selection(empty, state, schema_version=PAIR_CANDIDATE_SCHEMA_VERSION)
    result = finish_calibration_selection(state)

    assert result.rows.num_rows == 0
    assert result.rows.column_names == list(REAL_COLUMNS)
    assert result.training_rows_before_qty == 0
