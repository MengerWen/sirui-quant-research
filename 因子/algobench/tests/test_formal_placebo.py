from __future__ import annotations

import json
import time

import numpy as np
import pandas as pd
import pytest

import algobench.formal_placebo as formal_placebo

from algobench.formal_placebo import (
    ANCHOR_COLUMNS,
    ORDER_COLUMNS,
    PLACEBO_MECHANISMS,
    PLACEBO_SUFFICIENT_SCHEMA_VERSION,
    LinkScoringConfig,
    PlaceboConfig,
    PlaceboSufficientArtifact,
    calibrate_nonrandom_repost,
    draw_placebo_index_batch,
    read_placebo_sufficient,
    sufficient_fingerprint,
    write_placebo_sufficient,
)


DAY = "2024-01-02"


def _artifact(*, count: int = 12, channels: tuple[int, ...] = (7,)) -> PlaceboSufficientArtifact:
    anchors: list[dict[str, object]] = []
    orders: list[dict[str, object]] = []
    for channel in channels:
        state_key = f"{channel}|B|0|1|1|3|0"
        for index in range(count):
            base = index * 100
            cancel_ts = pd.Timestamp(DAY) + pd.Timedelta(hours=9, minutes=35, seconds=index * 5)
            anchors.append(
                {
                    "schema_version": PLACEBO_SUFFICIENT_SCHEMA_VERSION,
                    "date": DAY,
                    "code": "000001",
                    "channel_no": channel,
                    "cancel_order_id": 10_000 * channel + index,
                    "cancel_seq": base + 20,
                    "cancel_ts": cancel_ts,
                    "old_submit_seq": base + 10,
                    "old_submit_ts": cancel_ts - pd.Timedelta(milliseconds=200),
                    "side": "B",
                    "cancel_event_qty": 100.0,
                    "cancel_remaining_before": 100.0,
                    "old_price_tick": 100.0,
                    "spread_ticks_pre": 1.0,
                    "time_bucket": 0,
                    "spread_bucket": 1,
                    "imbalance_bucket": 1,
                    "intensity_bucket": 3,
                    "price_bucket": 0,
                    "state_key": state_key,
                    "observable_state": True,
                }
            )
            orders.append(
                {
                    "schema_version": PLACEBO_SUFFICIENT_SCHEMA_VERSION,
                    "date": DAY,
                    "code": "000001",
                    "channel_no": channel,
                    "order_id": 20_000 * channel + index,
                    "submit_seq": base + 21,
                    "submit_ts": cancel_ts + pd.Timedelta(milliseconds=10),
                    "terminal_seq": -1,
                    "first_trade_seq": -1,
                    "side": "B",
                    "submit_qty": 100.0,
                    "submit_price_tick": 100.0,
                    "amount_reference_price_tick_pre": 100.0,
                    "count_eligible_pre": True,
                    "qty_eligible_pre": True,
                    "amount_eligible_pre": True,
                    "observable_for_lifecycle": True,
                    "is_observed_replacement": True,
                    "time_bucket": 0,
                    "spread_bucket": 1,
                    "imbalance_bucket": 1,
                    "intensity_bucket": 3,
                    "price_bucket": 0,
                    "state_key": state_key,
                    "observable_state": True,
                }
            )
            # A legal same-state non-cancellation-time order with deliberately
            # different quantity/price and a distant sequence.
            orders.append(
                {
                    **orders[-1],
                    "order_id": 30_000 * channel + index,
                    "submit_seq": base + 70,
                    "submit_ts": cancel_ts + pd.Timedelta(seconds=2),
                    "submit_qty": 25.0 + index,
                    "submit_price_tick": 104.0,
                    "is_observed_replacement": False,
                }
            )
    anchor_frame = pd.DataFrame(anchors, columns=ANCHOR_COLUMNS)
    order_frame = pd.DataFrame(orders, columns=ORDER_COLUMNS)
    return PlaceboSufficientArtifact(
        anchors=anchor_frame,
        orders=order_frame,
        fingerprint=sufficient_fingerprint(anchor_frame, order_frame),
    )


def _edges(artifact: PlaceboSufficientArtifact, *, randomize: bool = False) -> pd.DataFrame:
    rows = []
    for position, anchor in artifact.anchors.reset_index(drop=True).iterrows():
        candidates = artifact.orders.loc[
            artifact.orders["channel_no"].eq(anchor["channel_no"])
            & artifact.orders["is_observed_replacement"].astype(bool)
        ].reset_index(drop=True)
        replacement = candidates.iloc[
            (position * 5 + 3) % len(candidates) if randomize else position % len(candidates)
        ]
        wall = abs((replacement["submit_ts"] - anchor["cancel_ts"]).total_seconds())
        events = max(abs(int(replacement["submit_seq"]) - int(anchor["cancel_seq"])) - 1, 0)
        score = np.sqrt(np.exp(-wall / 0.25) * np.exp(-events / 5.0))
        score *= np.exp(-abs(np.log(replacement["submit_qty"] / anchor["cancel_event_qty"])))
        score *= np.exp(-abs(replacement["submit_price_tick"] - anchor["old_price_tick"]))
        rows.append(
            {
                "channel_no": int(anchor["channel_no"]),
                "cancel_order_id": int(anchor["cancel_order_id"]),
                "cancel_seq": int(anchor["cancel_seq"]),
                "replacement_order_id": int(replacement["order_id"]),
                "side": str(anchor["side"]),
                "edge_score": float(score),
            }
        )
    return pd.DataFrame(rows)


CONFIG = PlaceboConfig(
    seed=20260716,
    permutations=64,
    min_stratum_size=4,
    min_effective_permutations=32,
    permutation_batch_size=11,
)
LINK = LinkScoringConfig(
    theta_wall_seconds=0.25,
    theta_events=5.0,
    theta_qty=1.0,
    theta_price=1.0,
    p=1.0,
    w_t=1.0,
    w_q=1.0,
    w_p=1.0,
    sequence="seq_both",
    include_price=True,
)


def test_placebo_fixed_seed_is_bit_reproducible_and_versioned(tmp_path):
    artifact = _artifact()
    assert artifact.retained_bytes() >= (
        artifact.anchors.memory_usage(index=True, deep=True).sum()
        + artifact.orders.memory_usage(index=True, deep=True).sum()
    )
    first = calibrate_nonrandom_repost(artifact, _edges(artifact), placebo=CONFIG, link=LINK)
    second = calibrate_nonrandom_repost(artifact, _edges(artifact), placebo=CONFIG, link=LINK)

    pd.testing.assert_frame_equal(first.results, second.results)
    assert first.manifest == second.manifest
    assert first.manifest["seed"] == 20260716
    assert first.manifest["mechanisms"] == list(PLACEBO_MECHANISMS)
    assert set(first.results["schema_version"]) == {"conditional_placebo_v1"}
    counts = json.loads(first.results.iloc[0]["mechanism_valid_counts_json"])
    assert set(counts) == set(PLACEBO_MECHANISMS)

    write_telemetry: dict[str, float] = {}
    write_placebo_sufficient(artifact, tmp_path, telemetry=write_telemetry)
    assert set(write_telemetry) == {
        "placebo_anchor_encode",
        "placebo_anchor_write",
        "placebo_order_encode",
        "placebo_order_write",
        "placebo_manifest_write",
        "placebo_data_finalize",
        "placebo_component_close",
        "placebo_control",
        "placebo_post_write_cleanup",
        "placebo_generation_prepare",
        "placebo_commit_generation_begin_seconds",
        "placebo_commit_component_path_prepare_seconds",
        "placebo_commit_parent_prepare_seconds",
        "placebo_commit_component_stat_seconds",
        "placebo_commit_manifest_json_encode_seconds",
        "placebo_commit_manifest_temp_write_seconds",
        "placebo_commit_manifest_publish_seconds",
        "placebo_commit_committed_marker_write_seconds",
        "placebo_commit_resolve_after_commit_seconds",
        "placebo_commit_footer_validation_seconds",
        "placebo_manifest_commit_generation_begin_seconds",
        "placebo_manifest_commit_component_path_prepare_seconds",
        "placebo_manifest_commit_parent_prepare_seconds",
        "placebo_manifest_commit_component_stat_seconds",
        "placebo_manifest_commit_manifest_json_encode_seconds",
        "placebo_manifest_commit_manifest_temp_write_seconds",
        "placebo_manifest_commit_manifest_publish_seconds",
        "placebo_manifest_commit_committed_marker_write_seconds",
        "placebo_manifest_commit_resolve_after_commit_seconds",
        "placebo_manifest_commit_footer_validation_seconds",
    }
    assert all(value >= 0.0 for value in write_telemetry.values())
    restored = read_placebo_sufficient(tmp_path)
    pd.testing.assert_frame_equal(restored.anchors, artifact.anchors)
    expected_orders = artifact.orders.copy()
    expected_orders["terminal_ts"] = pd.to_datetime(
        expected_orders["terminal_ts"], errors="coerce"
    )
    pd.testing.assert_frame_equal(restored.orders, expected_orders)
    assert restored.fingerprint == artifact.fingerprint
    assert (restored.date, restored.code, restored.channel_nos) == (
        artifact.date,
        artifact.code,
        artifact.channel_nos,
    )


def test_writer_uses_precomputed_identity_without_concat_or_dedup(
    tmp_path,
    monkeypatch,
):
    artifact = _artifact(count=1_000, channels=(7, 8))

    def reject(*args, **kwargs):
        del args, kwargs
        raise AssertionError("writer must not rescan identity rows")

    monkeypatch.setattr(pd, "concat", reject)
    monkeypatch.setattr(pd.DataFrame, "drop_duplicates", reject)
    telemetry: dict[str, float] = {}
    started = time.perf_counter()
    write_placebo_sufficient(artifact, tmp_path, telemetry=telemetry)
    wall = time.perf_counter() - started
    exclusive = (
        "placebo_generation_prepare",
        "placebo_anchor_encode",
        "placebo_anchor_write",
        "placebo_order_encode",
        "placebo_order_write",
        "placebo_data_finalize",
        "placebo_component_close",
        "placebo_manifest_write",
        "placebo_post_write_cleanup",
        "placebo_control",
    )
    residual = max(0.0, wall - sum(telemetry[name] for name in exclusive))

    assert "placebo_identity_build" not in telemetry
    assert residual <= wall * 0.02


def test_placebo_generation_failure_keeps_previous_commit_visible(
    tmp_path,
    monkeypatch,
):
    first = _artifact(count=2)
    paths = write_placebo_sufficient(first, tmp_path)
    previous_manifest = (tmp_path / "manifest.json").read_bytes()
    assert all("generations" in path.parts for path in paths[:2])
    assert not (tmp_path / "anchors.parquet").exists()
    real_write = formal_placebo._atomic_write_arrow_table

    def fail_orders(table, path):
        if path.name == "orders.parquet":
            raise OSError("injected order component failure")
        return real_write(table, path)

    monkeypatch.setattr(formal_placebo, "_atomic_write_arrow_table", fail_orders)
    with pytest.raises(OSError, match="injected"):
        write_placebo_sufficient(_artifact(count=3), tmp_path)

    assert (tmp_path / "manifest.json").read_bytes() == previous_manifest
    assert read_placebo_sufficient(tmp_path).fingerprint == first.fingerprint


def test_placebo_randomized_assignments_are_locally_uniform() -> None:
    stratum_size = 8
    width = 4096
    batch = draw_placebo_index_batch(
        np.random.default_rng(20260716),
        stratum_size=stratum_size,
        width=width,
        noncancel_size=stratum_size,
    )
    expected = width / stratum_size
    tolerance = expected * 0.2
    for mechanism in (
        "shift_cancel_time",
        "shuffle_replacement_quantity",
        "randomize_cancel_replacement_relation",
    ):
        indices = batch[mechanism]
        np.testing.assert_array_equal(
            np.sort(indices, axis=0),
            np.broadcast_to(np.arange(stratum_size)[:, None], indices.shape),
        )
        for anchor_position in range(stratum_size):
            counts = np.bincount(indices[anchor_position], minlength=stratum_size)
            assert np.max(np.abs(counts - expected)) < tolerance
    noncancel_counts = np.bincount(
        batch["sample_non_cancel_order"].ravel(), minlength=stratum_size
    )
    noncancel_expected = stratum_size * expected
    assert np.max(np.abs(noncancel_counts - noncancel_expected)) < noncancel_expected * 0.1


def test_placebo_never_crosses_channel_side_or_evidence_boundary():
    artifact = _artifact(channels=(7, 8))
    result = calibrate_nonrandom_repost(artifact, _edges(artifact), placebo=CONFIG, link=LINK)

    assert result.results.groupby("channel_no")["nonrandom_score"].apply(
        lambda value: value.notna().any()
    ).all()
    assert result.results.groupby("channel_no")["null_sample_count"].max().gt(0).all()
    assert set(result.results["failure_reason"]) <= {
        "",
        "insufficient_effective_permutations",
    }
    # Channel is part of every state key; changing one side makes that row an
    # insufficient single-member stratum instead of borrowing the other side.
    changed = artifact.anchors.copy()
    changed.loc[0, "side"] = "S"
    changed.loc[0, "state_key"] = changed.loc[0, "state_key"].replace("|B|", "|S|")
    isolated = PlaceboSufficientArtifact(
        anchors=changed,
        orders=artifact.orders,
        fingerprint=sufficient_fingerprint(changed, artifact.orders),
    )
    isolated_result = calibrate_nonrandom_repost(
        isolated, _edges(isolated), placebo=CONFIG, link=LINK
    ).results
    assert isolated_result.iloc[0]["failure_reason"] == "insufficient_conditional_stratum"
    assert pd.isna(isolated_result.iloc[0]["nonrandom_score"])

    future_orders = artifact.orders.copy()
    mask = future_orders["is_observed_replacement"].astype(bool)
    future_orders.loc[mask, "submit_ts"] = pd.Timestamp(f"{DAY} 10:30:00")
    future = PlaceboSufficientArtifact(
        anchors=artifact.anchors,
        orders=future_orders,
        fingerprint=sufficient_fingerprint(artifact.anchors, future_orders),
    )
    # Keep the originally claimed positive real edge: the calibration must
    # still reject its now out-of-window sufficient-statistic candidate.
    blocked = calibrate_nonrandom_repost(
        future, _edges(artifact), placebo=CONFIG, link=LINK
    ).results
    assert blocked["nonrandom_score"].isna().all()
    assert set(blocked["failure_reason"]) == {"insufficient_conditional_stratum"}


def test_strong_real_links_score_high_and_randomized_relations_are_not_all_high():
    artifact = _artifact(count=24)
    strong = calibrate_nonrandom_repost(
        artifact, _edges(artifact), placebo=CONFIG, link=LINK
    ).results
    randomized = calibrate_nonrandom_repost(
        artifact, _edges(artifact, randomize=True), placebo=CONFIG, link=LINK
    ).results

    assert strong["nonrandom_score"].median() > 0.65
    assert randomized["nonrandom_score"].fillna(0.0).median() < strong[
        "nonrandom_score"
    ].median()
    assert randomized["nonrandom_score"].dropna().between(0.0, 1.0).all()


def test_placebo_fails_closed_and_rejects_outcome_columns():
    artifact = _artifact(count=3)
    result = calibrate_nonrandom_repost(
        artifact, _edges(artifact), placebo=CONFIG, link=LINK
    ).results
    assert result["nonrandom_score"].isna().all()
    assert set(result["failure_reason"]) == {"insufficient_conditional_stratum"}

    contaminated = _edges(artifact)
    contaminated["future_return"] = 1.0
    with pytest.raises(ValueError, match="forbidden"):
        calibrate_nonrandom_repost(
            artifact, contaminated, placebo=CONFIG, link=LINK
        )
