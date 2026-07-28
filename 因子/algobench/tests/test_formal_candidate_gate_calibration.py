from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from algobench.formal_candidate_gate_calibration import (
    CANDIDATE_GATE_CALIBRATION_SCHEMA_VERSION,
    DEFAULT_PRICE_GRID,
    DEFAULT_QUANTITY_GRID,
    GateCalibrationConfig,
    _CalibrationState,
    _finish,
    _update_state,
    calibrate_candidate_gate_batches,
    calibrate_candidate_gate_parquet,
    discover_candidate_parquet_files,
)


DATES = (
    "2026-03-23",
    "2026-03-24",
    "2026-03-25",
    "2026-03-26",
    "2026-03-27",
)


def candidate_fixture(*, unstable: bool = False) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for day_index, day in enumerate(DATES):
        stability = day_index >= 3
        templates = [
            (1, 101, 10, "limit_tick", 0.04, 0.0, "cancelled"),
            (1, 102, 11, "limit_tick", 0.08, 1.0, "residual"),
            (2, 201, 12, "limit_tick", 0.15, 2.0, "cancelled"),
            (3, 301, 13, "special_or_marketable", 0.04, 999.0, "residual"),
            (4, 401, 14, "special_or_marketable", 0.40, 999.0, "cancelled"),
        ]
        for cancel_id, replacement_id, replacement_seq, lane, qty, price, reference in templates:
            rows.append(
                _row(
                    day,
                    cancel_id,
                    replacement_id,
                    replacement_seq,
                    lane,
                    2.0 if unstable and stability else qty,
                    price,
                    reference,
                )
            )
        for offset in range(20):
            rows.append(
                _row(
                    day,
                    5,
                    500 + offset,
                    100 + offset,
                    "limit_tick",
                    2.0 if unstable and stability else 0.01 + offset / 1_000,
                    0.0,
                    "cancelled" if offset % 2 == 0 else "residual",
                )
            )
    return pd.DataFrame(rows)


def _row(
    day: str,
    cancel_id: int,
    replacement_id: int,
    replacement_seq: int,
    lane: str,
    quantity_distance: float,
    price_distance: float,
    reference: str,
) -> dict[str, object]:
    return {
        "date": day,
        "code": "000001" if cancel_id % 2 else "000002",
        "cancel_order_id": cancel_id,
        "cancel_seq": cancel_id * 10,
        "replacement_order_id": replacement_id,
        "replacement_submit_seq": replacement_seq,
        "sequence_mode": "cancel_first" if replacement_id % 2 else "replace_first",
        "qty_gate_distance_fraction": quantity_distance,
        "qty_reference_selected": reference,
        "price_gate_lane": lane,
        "price_gate_distance_ticks": price_distance,
        "abs_delta_t_seconds": 0.01 * (replacement_seq % 10 + 1),
        "abs_delta_event_count": float(replacement_seq % 7),
        "liquidity_group": "liquid" if cancel_id % 2 else "illiquid",
    }


def test_streaming_grid_outputs_all_cells_and_fixed_three_plus_two_split():
    result = calibrate_candidate_gate_batches(
        [candidate_fixture().iloc[:60], candidate_fixture().iloc[60:]]
    )

    assert result.summary["schema_version"] == (
        CANDIDATE_GATE_CALIBRATION_SCHEMA_VERSION
    )
    assert result.summary["selection_dates"] == list(DATES[:3])
    assert result.summary["stability_dates"] == list(DATES[3:])
    assert len(result.matrix) == 36
    assert set(result.matrix["quantity_gate_fraction"]) == set(DEFAULT_QUANTITY_GRID)
    assert set(result.matrix["limit_price_gate_ticks"]) == set(DEFAULT_PRICE_GRID)
    assert result.matrix["knee_recommended"].sum() == 1
    assert result.summary["parameters_frozen"] is False
    assert result.summary["return_labels_read"] is False
    assert result.summary["placebo_read"] is False
    assert "NOT FROZEN" in result.report_markdown


def test_price_cage_stratification_is_tick_normalized_and_conserved():
    frame = candidate_fixture()
    frame["side"] = np.where(
        frame["replacement_order_id"].mod(2).eq(0), "S", "B"
    )
    frame["replacement_best_opponent_tick_pre"] = np.where(
        frame["code"].eq("000001"), 40_000.0, 100_000.0
    )
    directed_gap = np.where(frame["code"].eq("000001"), 1_000.0, 2_000.0)
    frame["replacement_effective_price_tick_pre"] = np.where(
        frame["side"].eq("B"),
        frame["replacement_best_opponent_tick_pre"] + directed_gap,
        frame["replacement_best_opponent_tick_pre"] - directed_gap,
    )
    ordinary = frame["price_gate_lane"].eq("limit_tick")
    frame.loc[ordinary, "price_gate_distance_ticks"] = 1.0

    state = _CalibrationState(GateCalibrationConfig())
    _update_state(state, frame, raw_units_per_tick=100)
    result = _finish(state)
    cage = result.summary["price_cage_stratification"]

    assert cage["status"] == "complete"
    assert cage["replacement_old_tick_distance_histogram"]["1"] == int(
        ordinary.sum()
    )
    assert cage["replacement_base_adverse_gap_tick_histogram"]["6-10"] > 0
    assert cage["replacement_base_adverse_gap_tick_histogram"]["11+"] > 0
    assert cage["evidence_missing_count"] == 0
    assert cage["all_strata_conserved"] is True
    assert cage["interpretation_status"] == "interpretation_unresolved"
    assert {
        (row["base_price_layer"], row["price_cage_branch"])
        for row in cage["strata"]
    } == {("lt_5", "ten_tick"), ("10_to_20", "two_percent")}
    assert "Exchange price-cage stratification" in result.report_markdown


def test_special_lane_ignores_tick_grid_but_quantity_gate_still_applies():
    matrix = calibrate_candidate_gate_batches([candidate_fixture()]).matrix
    narrow = matrix.loc[matrix["quantity_gate_fraction"].eq(0.05)]

    assert narrow["special_lane_edge_count"].nunique() == 1
    assert narrow["special_lane_edge_count"].iloc[0] == 3
    assert narrow.sort_values("limit_price_gate_ticks")[
        "limit_lane_edge_count"
    ].is_monotonic_increasing
    wide_quantity = matrix.loc[
        matrix["quantity_gate_fraction"].eq(0.50),
        "special_lane_edge_count",
    ]
    assert wide_quantity.iloc[0] > narrow["special_lane_edge_count"].iloc[0]


def test_result_and_knee_are_independent_of_input_row_order():
    frame = candidate_fixture()
    first = calibrate_candidate_gate_batches([frame])
    second = calibrate_candidate_gate_batches(
        [frame.sample(frac=1.0, random_state=20260727).reset_index(drop=True)]
    )
    volatile = {
        "pair_enumeration_seconds",
        "gate_filter_seconds",
        "score_seconds",
        "peak_rss_bytes",
        "stability_pair_enumeration_seconds",
        "stability_gate_filter_seconds",
        "stability_score_seconds",
        "stability_peak_rss_bytes",
    }
    stable_columns = [
        column for column in first.matrix.columns if column not in volatile
    ]

    pd.testing.assert_frame_equal(
        first.matrix.loc[:, stable_columns],
        second.matrix.loc[:, stable_columns],
        check_exact=True,
    )
    assert first.summary["candidate_hash"] == second.summary["candidate_hash"]
    assert first.summary["recommended_quantity_gate_fraction"] == second.summary[
        "recommended_quantity_gate_fraction"
    ]
    assert first.summary["recommended_limit_price_gate_ticks"] == second.summary[
        "recommended_limit_price_gate_ticks"
    ]


def test_unstable_knee_is_not_freezable_and_never_falls_back_to_widest():
    result = calibrate_candidate_gate_batches([candidate_fixture(unstable=True)])

    assert result.summary["recommendation_status"] == "not_freezable"
    assert result.summary["stability_checks"][
        "each_stability_day_has_nonzero_coverage"
    ] is False
    assert result.matrix["knee_recommended"].sum() == 1
    assert (
        result.matrix.loc[
            result.matrix["knee_recommended"], "recommendation_status"
        ].iloc[0]
        == "not_freezable"
    )


def test_discovery_prefers_projected_gate_fragments_in_mixed_day_bucket_root(
    tmp_path,
):
    projected = (
        tmp_path
        / "date=2026-03-23"
        / "generations"
        / "gen-a"
        / "gate_calibration_candidates"
        / "bucket=000.parquet"
    )
    projected.parent.mkdir(parents=True)
    candidate_fixture().to_parquet(projected, index=False)
    unrelated = (
        tmp_path
        / "date=2026-03-23"
        / "generations"
        / "gen-a"
        / "calibration_sufficient"
        / "bucket=000.parquet"
    )
    unrelated.parent.mkdir(parents=True)
    pd.DataFrame({"not_a_gate_column": [1]}).to_parquet(
        unrelated,
        index=False,
    )

    assert discover_candidate_parquet_files(tmp_path) == (
        projected.resolve(),
    )


def test_partition_compact_parquet_calibration_matches_in_memory_contract(tmp_path):
    frame = candidate_fixture()
    root = tmp_path / "gate_calibration_candidates"
    for day in DATES:
        day_frame = frame.loc[frame["date"].eq(day)]
        for code, code_frame in day_frame.groupby("code", sort=True):
            path = root / f"date={day}" / f"bucket={code}.parquet"
            path.parent.mkdir(parents=True, exist_ok=True)
            code_frame.to_parquet(path, index=False)

    progress: list[dict[str, object]] = []
    expected = calibrate_candidate_gate_batches([frame])
    actual = calibrate_candidate_gate_parquet(
        root,
        process_workers=2,
        progress_callback=lambda value: progress.append(dict(value)),
    )
    volatile = {
        "pair_enumeration_seconds",
        "gate_filter_seconds",
        "score_seconds",
        "peak_rss_bytes",
        "stability_pair_enumeration_seconds",
        "stability_gate_filter_seconds",
        "stability_score_seconds",
        "stability_peak_rss_bytes",
    }
    stable_columns = [
        column for column in expected.matrix.columns if column not in volatile
    ]

    pd.testing.assert_frame_equal(
        actual.matrix.loc[:, stable_columns],
        expected.matrix.loc[:, stable_columns],
        check_exact=True,
    )
    assert actual.summary["candidate_hash"] == expected.summary["candidate_hash"]
    assert actual.summary["aggregation_mode"] == "partition_compact"
    assert actual.summary["candidate_files_processed"] == 10
    assert actual.summary["process_workers"] == 2
    assert actual.summary["candidate_partitions_processed"] == 10
    assert actual.summary["peak_partition_rows"] == 23
    assert actual.summary["retained_global_winner_anchor_count"] == 0
    assert len(progress) == 10
    assert progress[-1]["files_completed"] == 10
    assert progress[-1]["files_total"] == 10
    assert progress[-1]["candidate_rows_seen"] == len(frame)


def test_partition_compact_parquet_calibration_rejects_split_stock_partition(
    tmp_path,
):
    frame = candidate_fixture().loc[
        lambda value: value["date"].eq(DATES[0]) & value["code"].eq("000001")
    ]
    root = tmp_path / "gate_calibration_candidates"
    root.mkdir()
    frame.iloc[::2].to_parquet(root / "bucket=000.parquet", index=False)
    frame.iloc[1::2].to_parquet(root / "bucket=001.parquet", index=False)

    with pytest.raises(ValueError, match="split across parquet files"):
        calibrate_candidate_gate_parquet(root)


def test_calibration_rejects_label_bearing_candidate_schema():
    frame = candidate_fixture()
    frame["forward_return"] = 0.01

    with pytest.raises(ValueError, match="forbidden label"):
        calibrate_candidate_gate_batches([frame])


def test_breakdown_covers_date_liquidity_sequence_and_lane():
    row = calibrate_candidate_gate_batches([candidate_fixture()]).matrix.iloc[-1]
    breakdown = json.loads(row["breakdowns_json"])

    assert {item["date"] for item in breakdown} == set(DATES[:3])
    assert {item["liquidity_group"] for item in breakdown} == {
        "liquid",
        "illiquid",
    }
    assert {item["sequence_mode"] for item in breakdown} == {
        "cancel_first",
        "replace_first",
    }
    assert {item["price_lane"] for item in breakdown} == {
        "limit_tick",
        "special_or_marketable",
    }


def test_calibrator_does_not_call_random_or_permutation(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("randomness is forbidden")

    monkeypatch.setattr(np.random, "default_rng", forbidden)
    monkeypatch.setattr(np.random, "permutation", forbidden)
    result = calibrate_candidate_gate_batches([candidate_fixture()])

    assert result.summary["randomness_used"] is False


def test_config_rejects_non_three_plus_two_split():
    with pytest.raises(ValueError, match="3\\+2"):
        GateCalibrationConfig(
            selection_dates=DATES[:2],
            stability_dates=DATES[2:],
        )
