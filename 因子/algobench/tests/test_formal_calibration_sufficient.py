from __future__ import annotations

import re

import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from algobench.formal_artifact_commit import begin_artifact_generation
from algobench.formal_calibration_sufficient import (
    CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
    OPEN5M_KERNEL_CALIBRATION_COLUMNS,
    REAL_COLUMNS,
    CalibrationSelectionState,
    CalibrationSufficientResult,
    CalibrationSufficientSink,
    calibration_sufficient_from_store,
    finish_calibration_selection,
    read_calibration_sufficient,
    update_calibration_selection,
    update_calibration_selection_view,
    write_calibration_sufficient,
)
from algobench.formal_derived_fragments import Open5mKernelCalibrationSink
from algobench.formal_pairing import (
    PAIR_CANDIDATE_ARROW_SCHEMA_V2,
    PAIR_CANDIDATE_ARROW_SCHEMA_V5,
    PAIR_CANDIDATE_BASE_COLUMNS,
    PAIR_CANDIDATE_DERIVED_COLUMNS,
    PAIR_CANDIDATE_SCHEMA_VERSION,
    PairCandidateBatchView,
    PairCandidateBatchConfig,
    CalibrationObservabilitySink,
    build_pair_candidate_store,
)


DAY = "2026-03-24"
PRICE_IDENTITY = {
    "price_unit_semantics": "normalized_quote_tick_v1",
    "quote_metadata_schema_version": "quote_tick_metadata_v1",
    "quote_metadata_hash": "a" * 64,
    "quote_rule_sha256": "b" * 64,
    "raw_units_per_tick": 100,
    "pair_candidate_fingerprint_version": "pair_candidate_fingerprint_v5",
    "candidate_policy_schema_version": "fixed_candidate_policy_v1",
    "candidate_policy_hash": "c" * 64,
    "price_semantics_version": "continuous_price_no_hard_gate_v1",
}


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
        "abs_log_qty_ratio_cancelled": _abs_log_ratio(replacement_qty, cancel_qty)
        if cancel_qty > 0 and replacement_qty > 0
        else np.nan,
        "abs_price_diff_ticks": 1.0,
        "price_distance_spread_units": 0.5,
    }


def _abs_log_ratio(numerator: float, denominator: float) -> float:
    with np.errstate(divide="ignore", invalid="ignore"):
        return float(abs(np.log((numerator + 1e-12) / (denominator + 1e-12))))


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


def _columnar_fixture() -> tuple[pd.DataFrame, pa.RecordBatch]:
    rows = [
        _candidate(replacement_order_id=9, replacement_submit_seq=14),
        _candidate(replacement_order_id=8, replacement_submit_seq=13),
        _candidate(replacement_order_id=7, replacement_submit_seq=13),
        _candidate(cancel_order_id=2, cancel_seq=20, replacement_order_id=30, replacement_submit_seq=23),
        _candidate(cancel_order_id=2, cancel_seq=20, replacement_order_id=29, replacement_submit_seq=23),
        _candidate(cancel_order_id=3, cancel_seq=30, replacement_order_id=40, replacement_submit_seq=31, cancel_qty=np.inf),
        _candidate(cancel_order_id=4, cancel_seq=40, replacement_order_id=50, replacement_submit_seq=41, replacement_qty=np.nan),
        _candidate(cancel_order_id=5, cancel_seq=50, replacement_order_id=60, replacement_submit_seq=51, date="2026-04-03"),
    ]
    frame = pd.DataFrame(rows)
    frame["channel_no"] = 2014
    frame["sequence_mode"] = "cancel_first"
    frame["cancel_remaining_before"] = frame["cancel_event_qty"]
    frame["old_price_tick"] = 100.0
    frame["directed_price_change_ticks"] = frame["abs_price_diff_ticks"]
    frame["cancel_ord_type"] = "L"
    frame["replacement_ord_type"] = "L"
    frame["replacement_best_opponent_tick_pre"] = 200.0
    frame["replacement_effective_price_tick_pre"] = (
        frame["old_price_tick"] + frame["directed_price_change_ticks"]
    )
    frame["qty_gate_distance_fraction"] = (
        frame["replacement_submit_qty"] / frame["cancel_event_qty"] - 1.0
    ).abs()
    frame["qty_log_distance_best"] = frame["abs_log_qty_ratio_cancelled"]
    frame["qty_reference_selected"] = "cancelled"
    frame["price_gate_lane"] = "limit_tick"
    frame["price_gate_distance_ticks"] = frame["abs_price_diff_ticks"]
    frame["replacement_marketability"] = 0.0
    frame["candidate_gate_config_hash"] = "a" * 64
    frame["candidate_policy_schema_version"] = "fixed_candidate_policy_v1"
    frame["candidate_policy_hash"] = "c" * 64
    frame["quantity_gate_fraction"] = 0.10
    frame["quantity_distance_fraction"] = frame["qty_gate_distance_fraction"]
    frame["quantity_selected_source"] = frame["qty_reference_selected"]
    frame["ordinary_price_distance_ticks"] = frame["price_gate_distance_ticks"]
    frame["bbo_distance_ticks"] = frame["price_gate_distance_ticks"]
    frame["special_marketability_tick_gap"] = np.nan
    frame["price_hard_gate_applied"] = False
    frame["quote_tick_rule_hash"] = "b" * 64
    frame["candidate_accepted_before_overlap"] = True
    frame["overlap_accepted"] = True
    base = frame.loc[:, list(PAIR_CANDIDATE_BASE_COLUMNS)]
    table = pa.Table.from_pandas(
        base,
        schema=PAIR_CANDIDATE_ARROW_SCHEMA_V5,
        preserve_index=False,
        safe=True,
    )
    batch = table.to_batches(max_chunksize=len(frame))[0]
    view = PairCandidateBatchView.create(
        batch,
        metadata={
            "schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
            "date": DAY,
            "code": "000001",
        },
    )
    canonical = pd.DataFrame(
        {
            column: view.array(column)
            for column in (
                *PAIR_CANDIDATE_BASE_COLUMNS,
                *PAIR_CANDIDATE_DERIVED_COLUMNS,
            )
        }
    )
    canonical["date"] = DAY
    canonical["code"] = "000001"
    canonical["schema_version"] = PAIR_CANDIDATE_SCHEMA_VERSION
    canonical.loc[len(canonical) - 1, "date"] = "2026-04-03"
    return canonical, batch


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


def test_columnar_reference_freezes_hash_ties_extremes_and_batch_boundaries():
    canonical, batch = _columnar_fixture()
    legacy_state = CalibrationSelectionState.create()
    update_calibration_selection(canonical, legacy_state)
    legacy = finish_calibration_selection(legacy_state)

    results = []
    for boundaries in ((len(canonical),), (1, 3, 5, 6, 8), (2, 4, 6, 8)):
        state = CalibrationSelectionState.create()
        start = 0
        for end in boundaries:
            metadata = {
                "schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
                "date": DAY if end <= 7 else "2026-04-03",
                "code": "000001",
            }
            # Keep the non-training row in its own batch, as production does
            # for a stock-day stream.
            if start < 7 < end:
                first = PairCandidateBatchView.create(
                    batch.slice(start, 7 - start), metadata={**metadata, "date": DAY}
                )
                update_calibration_selection_view(first, state)
                start = 7
            view = PairCandidateBatchView.create(
                batch.slice(start, end - start), metadata=metadata
            )
            update_calibration_selection_view(view, state)
            start = end
        results.append(
            (
                finish_calibration_selection(state),
                state.local_best.sort_values("cancel_order_id")[
                    "replacement_order_id"
                ].astype(int).tolist(),
            )
        )

    assert legacy.candidate_hash == (
        "pair_candidate_fingerprint_v5:"
        "912f4158f6ade0321ac770420115b5597b559f605156ebe77af29837e98b61cf"
    )
    assert legacy.training_rows_before_qty == 7
    assert legacy.training_rows_after_qty == 6
    assert legacy.dropped_nontraining_rows == 1
    assert legacy_state.local_best.sort_values("cancel_order_id")[
        "replacement_order_id"
    ].astype(int).tolist() == [7, 29, 40]
    for result, replacement_order_ids in results:
        assert replacement_order_ids == [7, 29, 40]
        assert result.candidate_hash == legacy.candidate_hash
        assert result.training_rows_before_qty == legacy.training_rows_before_qty
        assert result.training_rows_after_qty == legacy.training_rows_after_qty
        assert result.dropped_nontraining_rows == legacy.dropped_nontraining_rows
        assert_frame_equal(result.rows.to_pandas(), legacy.rows.to_pandas(), check_exact=True)


def test_training_and_positive_quantity_filters_and_forbidden_columns():
    frame = pd.DataFrame(
        [
            _candidate(replacement_order_id=2),
            _candidate(replacement_order_id=3, cancel_qty=0),
            _candidate(replacement_order_id=4, replacement_qty=-1),
            _candidate(replacement_order_id=5, replacement_qty=np.nan),
            _candidate(replacement_order_id=6, date="2026-04-03"),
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
    assert v2.candidate_hash.startswith("pair_candidate_fingerprint_v5:")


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
                "submit_price_tick": 10000.0,
                "submit_qty": 100.0,
                "pre_best_bid_tick": 9900.0,
                "pre_best_ask_tick": 100000.0,
                "effective_price_tick_pre": 10000.0,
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
                        "submit_price_tick": (100.0 + order_id) * 100.0,
                        "submit_qty": 80.0 + order_id,
                        "pre_best_bid_tick": 9900.0,
                        "pre_best_ask_tick": 100000.0,
                        "effective_price_tick_pre": (
                            100.0 + order_id
                        ) * 100.0,
                    "trade_events": [],
                    "cancel_events": [],
                }
                for order_id in range(2, 10)
            ],
        ]
    )
    prestate = pd.DataFrame(
        [{
            "seq": 10,
            "event_leg": "cancel",
            "action_order_id": 1,
            "spread_ticks_pre": 200.0,
        }]
    )
    sink = CalibrationSufficientSink()
    fragment_sink = Open5mKernelCalibrationSink(
        tmp_path / "fragments",
        run_id="open5m-calibration-test",
        date=DAY,
        code="000001",
    )
    unbiased_sink = CalibrationObservabilitySink(
        fragment_sink,
        evidence_start_ns=pd.Timestamp(f"{DAY} 09:30:00").value,
        evidence_end_exclusive_ns=pd.Timestamp(f"{DAY} 09:35:00").value,
        candidate_window_ns=3_110_000_000,
    )
    store = build_pair_candidate_store(
        lifecycle,
        prestate,
        staging_path=tmp_path / "pairs.parquet",
        batch_config=PairCandidateBatchConfig(
            cancel_batch_size=1,
            max_pairs_per_batch=2,
            parquet_row_group_rows=2,
        ),
        additional_sinks=(sink, unbiased_sink),
    )
    assert isinstance(sink.result, CalibrationSufficientResult)
    assert fragment_sink.result is not None
    unbiased = pq.ParquetFile(fragment_sink.result.path).read().to_pandas()
    assert len(unbiased) == store.stats.accepted_pair_count == 8
    assert len(unbiased) > sink.result.rows.num_rows
    assert tuple(unbiased.columns) == OPEN5M_KERNEL_CALIBRATION_COLUMNS
    assert not any(
        re.search(
            r"(?:return|label|target|forward|future|(^|_)ic($|_))",
            column,
            re.IGNORECASE,
        )
        for column in unbiased.columns
    )
    assert fragment_sink.result.metadata["matching_applied"] is False
    assert fragment_sink.result.metadata["candidate_stage"] == (
        "fixed_structure_and_overlap_before_scoring"
    )
    replay = calibration_sufficient_from_store(store, batch_size=3)

    assert sink.result.candidate_hash == replay.candidate_hash
    assert sink.result.training_rows_after_qty == replay.training_rows_after_qty
    assert_frame_equal(
        sink.result.rows.to_pandas(), replay.rows.to_pandas(), check_exact=True
    )
    phase_seconds = sink.telemetry_phase_seconds()
    assert set(phase_seconds) == {
        "pair_calibration_derive",
        "pair_calibration_hash",
        "pair_calibration_reduce",
    }
    assert all(value >= 0.0 for value in phase_seconds.values())
    assert sink.retained_bytes() > 0
    stream_telemetry = dict(store.stream_telemetry)
    assert stream_telemetry["enabled"] is True
    sink_metrics = dict(stream_telemetry["sinks"])
    assert set(sink_metrics) == {"calibration", "parquet"}
    for kind, metrics in sink_metrics.items():
        multiplier = 2 if kind == "calibration" else 1
        assert metrics["instance_count"] == multiplier
        assert metrics["consume_calls"] == store.stats.batch_count * multiplier
        assert metrics["consume_rows"] == store.stats.accepted_pair_count * multiplier
        assert metrics["consume_seconds"] >= 0.0
        assert metrics["finish_seconds"] >= 0.0
        assert metrics["retained_bytes"] >= 0


def test_sufficient_generation_round_trip_is_manifest_gated(tmp_path):
    state = CalibrationSelectionState.create()
    update_calibration_selection(
        pd.DataFrame([_candidate()]),
        state,
        schema_version=PAIR_CANDIDATE_SCHEMA_VERSION,
        metadata=PRICE_IDENTITY,
    )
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
    assert metadata["quote_metadata_hash"] == PRICE_IDENTITY[
        "quote_metadata_hash"
    ]
    assert metadata["tie_break_version"]
    assert metadata["training_interval_version"]
    assert_frame_equal(loaded.rows.to_pandas(), result.rows.to_pandas(), check_exact=True)


def test_v4_candidate_hash_binds_quote_metadata_and_semantics():
    frame = pd.DataFrame([_candidate()])
    hashes = []
    for metadata in (
        PRICE_IDENTITY,
        {**PRICE_IDENTITY, "quote_metadata_hash": "c" * 64},
        {**PRICE_IDENTITY, "price_unit_semantics": "diagnostic_other"},
    ):
        state = CalibrationSelectionState.create()
        update_calibration_selection(
            frame,
            state,
            schema_version=PAIR_CANDIDATE_SCHEMA_VERSION,
            metadata=metadata,
        )
        hashes.append(finish_calibration_selection(state).candidate_hash)
    assert len(set(hashes)) == 3


def test_empty_batch_selection_is_well_formed():
    empty = pd.DataFrame(columns=[*_candidate().keys()])
    state = CalibrationSelectionState.create()
    update_calibration_selection(empty, state, schema_version=PAIR_CANDIDATE_SCHEMA_VERSION)
    result = finish_calibration_selection(state)

    assert result.rows.num_rows == 0
    assert result.rows.column_names == list(REAL_COLUMNS)
    assert result.training_rows_before_qty == 0
