from __future__ import annotations

import json
from types import MappingProxyType

import pandas as pd

import algobench.formal_stage2 as stage2
from algobench.formal_aggregation import CoverageThresholds
from algobench.formal_chains import CHAIN_COLUMNS, CHAIN_SCHEMA_VERSION, ChainArtifact
from algobench.formal_engine import PreregisterCatalog, RegisteredSpecification
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_pairing import (
    PAIR_CANDIDATE_CANONICAL_COLUMNS,
    PAIR_CANDIDATE_COLUMNS,
    PAIR_CANDIDATE_SCHEMA_VERSION,
    PAIR_CANDIDATE_SCHEMA_VERSION_V1,
    write_pair_candidates,
)
from algobench.formal_placebo import (
    ANCHOR_COLUMNS,
    ORDER_COLUMNS,
    PLACEBO_SUFFICIENT_SCHEMA_VERSION,
    PlaceboConfig,
    PlaceboSufficientArtifact,
    sufficient_fingerprint,
    write_placebo_sufficient,
)
from algobench.formal_stage2 import (
    NONRANDOM_STAGE2_SCHEMA_VERSION,
    NonrandomStage2Config,
    build_nonrandom_stock_day,
    build_stage2_processor_registry,
    calibrate_nonrandom_run,
    run_nonrandom_stage2_date,
)
from algobench.paths import (
    formal_pair_candidate_path,
    formal_panel_shard_path,
    formal_panel_telemetry_path,
    formal_placebo_sufficient_root,
    formal_stage2_shard_path,
)


DAY = "2024-01-02"
PLACEBO = PlaceboConfig(
    seed=20260716,
    permutations=96,
    min_stratum_size=4,
    min_effective_permutations=32,
    permutation_batch_size=13,
)
CONFIG = NonrandomStage2Config(
    placebo=PLACEBO,
    coverage_thresholds=CoverageThresholds(0.0, 0.0, 0.0),
    price_tick_scale=10000.0,
    kernel_floor=0.01,
)


def _spec(specification_id: str, logic: str, prefix: str) -> RegisteredSpecification:
    return RegisteredSpecification(
        specification_id=specification_id,
        base_logic=logic,
        logic=logic,
        formal_columns=MappingProxyType(
            {name: f"{prefix}_{name}" for name in ("count", "qty", "amount")}
        ),
        params_set_id="params_test",
        parameters=MappingProxyType(
            {
                "theta_wall_seconds": 0.25,
                "theta_events": 5.0,
                "theta_qty": 1.0,
                "theta_price": 1.0,
                "theta_other": 1.0,
                "theta_chain_length": 1.0,
                "c_price": 1.0,
            }
        ),
        status="preregistered",
        status_reason=None,
        clock="clock_hybrid",
        scale="scale_mid",
        sequence="seq_both",
        matching="match_local_best",
        calibration="calib_placebo",
        record_ids=(f"{specification_id}_count",),
    )


def _sufficient(count: int = 12) -> tuple[PlaceboSufficientArtifact, pd.DataFrame]:
    anchors: list[dict[str, object]] = []
    orders: list[dict[str, object]] = []
    pairs: list[dict[str, object]] = []
    state_key = "7|B|0|1|1|3|0"
    for index in range(count):
        base = index * 100
        cancel_ts = pd.Timestamp(DAY) + pd.Timedelta(hours=9, minutes=35, seconds=index * 5)
        old_id = 10_000 + index
        replacement_id = 20_000 + index
        anchors.append(
            {
                **{column: None for column in ANCHOR_COLUMNS},
                "schema_version": PLACEBO_SUFFICIENT_SCHEMA_VERSION,
                "date": DAY,
                "code": "000001",
                "channel_no": 7,
                "cancel_order_id": old_id,
                "cancel_seq": base + 20,
                "cancel_ts": cancel_ts,
                "old_submit_seq": base + 10,
                "old_submit_ts": cancel_ts - pd.Timedelta(milliseconds=200),
                "side": "B",
                "cancel_event_qty": 100.0,
                "cancel_remaining_before": 100.0,
                "old_price_tick": 100.0,
                "spread_ticks_pre": 1.0,
                "state_key": state_key,
                "observable_state": True,
            }
        )
        for order_id, seq, ts, qty, price, observed, terminal in (
            (
                old_id,
                base + 10,
                cancel_ts - pd.Timedelta(milliseconds=200),
                100.0,
                100.0,
                False,
                cancel_ts,
            ),
            (
                replacement_id,
                base + 21,
                cancel_ts + pd.Timedelta(milliseconds=10),
                100.0,
                100.0,
                True,
                cancel_ts + pd.Timedelta(milliseconds=20),
            ),
            (
                30_000 + index,
                base + 70,
                cancel_ts + pd.Timedelta(seconds=2),
                25.0 + index,
                104.0,
                False,
                cancel_ts + pd.Timedelta(seconds=2),
            ),
        ):
            orders.append(
                {
                    **{column: None for column in ORDER_COLUMNS},
                    "schema_version": PLACEBO_SUFFICIENT_SCHEMA_VERSION,
                    "date": DAY,
                    "code": "000001",
                    "channel_no": 7,
                    "order_id": order_id,
                    "submit_seq": seq,
                    "submit_ts": ts,
                    "terminal_seq": seq + 1,
                    "terminal_ts": terminal,
                    "first_trade_seq": -1,
                    "traded_qty": 0.0,
                    "side": "B",
                    "submit_qty": qty,
                    "submit_price_tick": price,
                    "amount_reference_price_tick_pre": 100.0,
                    "count_eligible_pre": True,
                    "qty_eligible_pre": True,
                    "amount_eligible_pre": True,
                    "observable_for_lifecycle": True,
                    "is_observed_replacement": observed,
                    "best_bid_tick_pre": 100.0,
                    "best_ask_tick_pre": 101.0,
                    "state_key": state_key,
                    "observable_state": True,
                }
            )
        pair = {column: None for column in PAIR_CANDIDATE_COLUMNS}
        pair.update(
            {
                "schema_version": PAIR_CANDIDATE_SCHEMA_VERSION_V1,
                "date": DAY,
                "code": "000001",
                "channel_no": 7,
                "cancel_order_id": old_id,
                "cancel_seq": base + 20,
                "cancel_ts": cancel_ts,
                "replacement_order_id": replacement_id,
                "replacement_submit_seq": base + 21,
                "replacement_submit_ts": cancel_ts + pd.Timedelta(milliseconds=10),
                "side": "B",
                "sequence_mode": "cancel_first",
                "cancel_segment_id": "A",
                "replacement_segment_id": "A",
                "delta_t_seconds": 0.01,
                "delta_event_count": 0.0,
                "abs_delta_t_seconds": 0.01,
                "abs_delta_event_count": 0.0,
                "cancel_event_qty": 100.0,
                "cancel_remaining_before": 100.0,
                "cancel_remaining_after": 0.0,
                "replacement_submit_qty": 100.0,
                "abs_log_qty_ratio_cancelled": 0.0,
                "abs_log_qty_ratio_residual": 0.0,
                "old_price_tick": 100.0,
                "new_price_tick": 100.0,
                "price_change_ticks": 0.0,
                "directed_price_change_ticks": 0.0,
                "abs_price_diff_ticks": 0.0,
                "cancel_spread_ticks_pre": 1.0,
                "price_distance_spread_units": 0.0,
                "replace_live_at_cancel": False,
                "replace_traded_before_cancel": False,
            }
        )
        pairs.append(pair)
    anchor_frame = pd.DataFrame(anchors, columns=ANCHOR_COLUMNS)
    order_frame = pd.DataFrame(orders, columns=ORDER_COLUMNS)
    artifact = PlaceboSufficientArtifact(
        anchors=anchor_frame,
        orders=order_frame,
        fingerprint=sufficient_fingerprint(anchor_frame, order_frame),
    )
    return artifact, pd.DataFrame(pairs, columns=PAIR_CANDIDATE_COLUMNS)


def test_nonrandom_stock_day_publishes_f48_f49_three_weight_pairs() -> None:
    artifact, pairs = _sufficient()
    frame, manifest = build_nonrandom_stock_day(
        artifact,
        pairs,
        repost_specification=_spec("f48_default_v1", "nonrandom_repost", "f48"),
        run_specification=_spec("f49_default_v1", "nonrandom_run", "f49"),
        config=CONFIG,
    )
    assert frame.columns.tolist()[-6:] == [
        "f48_count",
        "f48_qty",
        "f48_amount",
        "f49_count",
        "f49_qty",
        "f49_amount",
    ]
    assert frame[[f"f48_{name}" for name in ("count", "qty", "amount")]].min(axis=1).iloc[0] > 0.5
    assert frame[[f"f49_{name}" for name in ("count", "qty", "amount")]].max(axis=1).iloc[0] == 0.0
    assert manifest["l2_replay_count"] == 0


def test_nonrandom_stock_day_v2_batches_equal_legacy_v1(tmp_path) -> None:
    artifact, pairs = _sufficient()
    repost = _spec("f48_default_v1", "nonrandom_repost", "f48")
    run = _spec("f49_default_v1", "nonrandom_run", "f49")
    expected_frame, expected_manifest = build_nonrandom_stock_day(
        artifact,
        pairs,
        repost_specification=repost,
        run_specification=run,
        config=CONFIG,
    )
    compact = pairs.copy()
    compact["schema_version"] = PAIR_CANDIDATE_SCHEMA_VERSION
    path = tmp_path / "components.parquet"
    write_pair_candidates(
        compact.loc[:, list(PAIR_CANDIDATE_CANONICAL_COLUMNS)],
        path,
    )
    store = stage2.read_pair_candidate_store(path)
    store.batch_size = 2
    actual_frame, actual_manifest = build_nonrandom_stock_day(
        artifact,
        store,
        repost_specification=repost,
        run_specification=run,
        config=CONFIG,
    )

    pd.testing.assert_frame_equal(actual_frame, expected_frame)
    assert actual_manifest == expected_manifest


def _chain_calibration_fixture() -> tuple[ChainArtifact, PlaceboSufficientArtifact]:
    artifact, _ = _sufficient(count=16)
    chain_rows: list[dict[str, object]] = []
    edge_rows: list[dict[str, object]] = []
    for index, anchor in artifact.anchors.reset_index(drop=True).iterrows():
        high = index == 0
        selector = index % 4
        edge_quality = 0.99 if high or selector == 0 else 0.2
        quantity = 0.99 if high or selector == 1 else 0.2
        path_high = high or selector == 2
        completion = 0.99 if high or selector == 3 else 0.2
        chain_id = f"chain_{index:06d}"
        values = {column: None for column in CHAIN_COLUMNS}
        values.update(
            {
                "schema_version": CHAIN_SCHEMA_VERSION,
                "chain_id": chain_id,
                "date": DAY,
                "code": "000001",
                "side": "B",
                "order_ids": (index * 3 + 1, index * 3 + 2, index * 3 + 3),
                "root_order_ids": (index * 3 + 1,),
                "tail_order_ids": (index * 3 + 3,),
                "node_count": 3,
                "edge_count": 2,
                "edge_quality_mean": edge_quality,
                "edge_quality_q20": edge_quality,
                "edge_quality_geomean": edge_quality,
                "quantity_log_error_mean": 0.0,
                "quantity_conservation": quantity,
                "directed_price_change_total": 0.0,
                "aggressive_price_change_total": 0.0,
                "saving_price_change_total": 0.0,
                "absolute_price_change_mean": 0.01 if path_high else 3.0,
                "repricing_edge_fraction": 1.0,
                "price_direction_consistency": 1.0,
                "bbo_follow_residual_mean": 0.0,
                "bbo_follow_similarity": 0.99 if path_high else 0.2,
                "target_qty": 100.0,
                "traded_qty": 99.0 if high else completion * 100.0,
                "completion_ratio": completion,
                "chain_start_ts": anchor["old_submit_ts"],
                "chain_end_ts": anchor["cancel_ts"],
            }
        )
        chain_rows.append(values)
        edge_rows.append(
            {
                "chain_id": chain_id,
                "channel_no": int(anchor["channel_no"]),
                "cancel_order_id": int(anchor["cancel_order_id"]),
                "cancel_seq": int(anchor["cancel_seq"]),
            }
        )
    chains = pd.DataFrame(chain_rows, columns=CHAIN_COLUMNS)
    return ChainArtifact(edges=pd.DataFrame(edge_rows), chains=chains), artifact


def test_nonrandom_run_rewards_joint_high_quality_chain_and_is_reproducible() -> None:
    chains, sufficient = _chain_calibration_fixture()
    first = calibrate_nonrandom_run(
        chains,
        sufficient,
        placebo=PLACEBO,
        theta_chain_length=1.0,
        c_price=1.0,
    )
    second = calibrate_nonrandom_run(
        chains,
        sufficient,
        placebo=PLACEBO,
        theta_chain_length=1.0,
        c_price=1.0,
    )
    pd.testing.assert_frame_equal(first.results, second.results)
    assert first.manifest == second.manifest
    assert first.results.set_index("chain_id").loc["chain_000000", "nonrandom_score"] > 0.75

    single = chains.chains.iloc[[0]].copy()
    single.loc[:, "node_count"] = 2
    single.loc[:, "edge_count"] = 1
    single_artifact = ChainArtifact(edges=chains.edges.iloc[[0]].copy(), chains=single)
    rejected = calibrate_nonrandom_run(
        single_artifact,
        sufficient,
        placebo=PLACEBO,
        theta_chain_length=1.0,
        c_price=1.0,
    ).results.iloc[0]
    assert rejected["nonrandom_score"] == 0.0
    assert rejected["failure_reason"] == "observed_no_multiedge_chain"


def test_stage2_registry_has_real_processors_not_fake_stock_day_scorers() -> None:
    registry = build_stage2_processor_registry()
    assert set(registry) == {"nonrandom_placebo_v1", "idiosyncratic_active_v1"}
    assert registry["nonrandom_placebo_v1"].specification_ids == (
        "f48_default_v1",
        "f49_default_v1",
    )
    assert registry["idiosyncratic_active_v1"].specification_ids == (
        "f53_raw_v1",
        "f53_idio_v1",
    )
    assert registry["idiosyncratic_active_v1"].source_specification_ids == (
        "f10_both_v1",
        "f03_hybrid_v1",
    )
    assert "pair_candidates_v2" in registry[
        "nonrandom_placebo_v1"
    ].required_artifacts
    assert "pair_candidates_v2" in registry[
        "idiosyncratic_active_v1"
    ].required_artifacts
    assert all(
        "pair_candidates_v1" not in registration.required_artifacts
        for registration in registry.values()
    )


def test_nonrandom_stage2_resume_invalidates_changed_input_fingerprint(
    tmp_path, monkeypatch
) -> None:
    raw_path = formal_panel_shard_path(tmp_path, DAY)
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": [DAY], "code": ["000001"]}).to_parquet(
        raw_path, index=False
    )
    telemetry_path = formal_panel_telemetry_path(tmp_path, DAY)
    telemetry = {
        "date": DAY,
        "expected_codes": ["000001"],
        "output_rows": 1,
        "source_revision": 1,
    }
    telemetry_path.write_text(json.dumps(telemetry), encoding="utf-8")
    sufficient, pairs = _sufficient()
    write_placebo_sufficient(
        sufficient, formal_placebo_sufficient_root(tmp_path, "000001", DAY)
    )
    write_pair_candidates(pairs, formal_pair_candidate_path(tmp_path, "000001", DAY))
    catalog = PreregisterCatalog(
        document={"test": True},
        specifications=(
            _spec("f48_default_v1", "nonrandom_repost", "f48"),
            _spec("f49_default_v1", "nonrandom_run", "f49"),
        ),
    )
    persisted_sufficient = stage2.read_placebo_sufficient(
        formal_placebo_sufficient_root(tmp_path, "000001", DAY)
    )
    persisted_pairs = stage2.read_pair_candidate_store(
        formal_pair_candidate_path(tmp_path, "000001", DAY)
    )
    legacy_fingerprint = stage2._input_fingerprint(
        raw_path,
        telemetry_path,
        [("000001", persisted_sufficient, persisted_pairs)],
        CONFIG.config_hash,
    )
    expected_panel, _ = build_nonrandom_stock_day(
        persisted_sufficient,
        persisted_pairs,
        repost_specification=catalog.specifications[0],
        run_specification=catalog.specifications[1],
        config=CONFIG,
        date=DAY,
        code="000001",
    )
    reads = {"sufficient": 0, "pairs": 0}
    original_sufficient = stage2.read_placebo_sufficient
    original_pairs = stage2.read_pair_candidate_store

    def counted_sufficient(path):
        reads["sufficient"] += 1
        return original_sufficient(path)

    def counted_pairs(path):
        reads["pairs"] += 1
        return original_pairs(path)

    monkeypatch.setattr(stage2, "read_placebo_sufficient", counted_sufficient)
    monkeypatch.setattr(stage2, "read_pair_candidate_store", counted_pairs)

    shard_path, manifest_path, first_skipped = run_nonrandom_stage2_date(
        tmp_path, DAY, catalog=catalog, config=CONFIG, resume=True
    )
    first_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    first_fingerprint = first_manifest["input_fingerprint"]
    assert reads == {"sufficient": 2, "pairs": 3}
    assert first_fingerprint == legacy_fingerprint
    assert first_manifest["schema_version"] == NONRANDOM_STAGE2_SCHEMA_VERSION
    assert first_manifest["pair_candidate_schema_version"] == "pair_candidates_v1"
    assert first_manifest["pair_candidate_fingerprint_version"] == "legacy_full_frame_v1"
    pd.testing.assert_frame_equal(pd.read_parquet(shard_path), expected_panel)
    _, _, second_skipped = run_nonrandom_stage2_date(
        tmp_path, DAY, catalog=catalog, config=CONFIG, resume=True
    )
    assert reads == {"sufficient": 3, "pairs": 5}
    telemetry["source_revision"] = 2
    telemetry_path.write_text(json.dumps(telemetry), encoding="utf-8")
    _, manifest_path, changed_skipped = run_nonrandom_stage2_date(
        tmp_path, DAY, catalog=catalog, config=CONFIG, resume=True
    )
    changed_fingerprint = json.loads(manifest_path.read_text(encoding="utf-8"))[
        "input_fingerprint"
    ]

    assert first_skipped is False
    assert second_skipped is True
    assert changed_skipped is False
    assert changed_fingerprint != first_fingerprint
    assert reads == {"sufficient": 5, "pairs": 8}


def test_nonrandom_stage2_isolated_by_explicit_window(tmp_path) -> None:
    specs = load_formal_evaluation_specs()
    open1h = specs.factor_windows["open1h_v1"]
    open3m = specs.factor_windows["open3m_v1"]
    raw_path = formal_panel_shard_path(
        tmp_path, DAY, window_token=open1h.output_token
    )
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": [DAY], "code": ["000001"]}).to_parquet(
        raw_path, index=False
    )
    formal_panel_telemetry_path(
        tmp_path, DAY, window_token=open1h.output_token
    ).write_text(
        json.dumps(
            {
                "date": DAY,
                "expected_codes": ["000001"],
                "output_rows": 1,
                "factor_window_id": open1h.window_id,
                "factor_window_token": open1h.output_token,
                "factor_window_spec_hash": open1h.spec_hash,
            }
        ),
        encoding="utf-8",
    )
    sufficient, pairs = _sufficient()
    write_placebo_sufficient(
        sufficient,
        formal_placebo_sufficient_root(
            tmp_path, "000001", DAY, window_token=open1h.output_token
        ),
        artifact_metadata={
            "factor_window_id": open1h.window_id,
            "factor_window_token": open1h.output_token,
            "factor_window_spec_hash": open1h.spec_hash,
            "return_labels_read": False,
        },
    )
    compact = pairs.copy()
    compact["schema_version"] = PAIR_CANDIDATE_SCHEMA_VERSION
    compact["sequence_mode"] = "cancel_first"
    pair_path = formal_pair_candidate_path(
        tmp_path, "000001", DAY, window_token=open1h.output_token
    )
    from algobench.formal_artifact_commit import (
        ArtifactComponent,
        begin_artifact_generation,
    )

    generation = begin_artifact_generation(pair_path.parent)
    component_path = generation.component_path("components.parquet")
    write_pair_candidates(
        compact.loc[:, list(PAIR_CANDIDATE_CANONICAL_COLUMNS)],
        component_path,
        artifact_metadata={
            "factor_window_id": open1h.window_id,
            "factor_window_token": open1h.output_token,
            "factor_window_spec_hash": open1h.spec_hash,
            "return_labels_read": False,
        },
    )
    generation.commit(
        artifact_schema_version=PAIR_CANDIDATE_SCHEMA_VERSION,
        components=[
            ArtifactComponent(
                name="components",
                relative_path="components.parquet",
                row_count=len(compact),
                byte_size=component_path.stat().st_size,
                logical_fingerprint="windowed-stage2-test",
            )
        ],
        metadata={
            "factor_window_id": open1h.window_id,
            "factor_window_token": open1h.output_token,
            "factor_window_spec_hash": open1h.spec_hash,
            "return_labels_read": False,
        },
    )
    catalog = PreregisterCatalog(
        document={"test": True},
        specifications=(
            _spec("f48_default_v1", "nonrandom_repost", "f48"),
            _spec("f49_default_v1", "nonrandom_run", "f49"),
        ),
        window_spec=open1h,
    )

    shard, manifest_path, skipped = run_nonrandom_stage2_date(
        tmp_path,
        DAY,
        catalog=catalog,
        config=CONFIG,
        resume=False,
        window_spec=open1h,
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert skipped is False
    assert shard == formal_stage2_shard_path(
        tmp_path,
        "nonrandom_placebo_v1",
        DAY,
        window_token=open1h.output_token,
    )
    assert manifest["factor_window_spec_hash"] == open1h.spec_hash
    with __import__("pytest").raises(ValueError, match="window identity mismatch"):
        stage2._validate_artifact_window(pair_path.parent, open3m)
