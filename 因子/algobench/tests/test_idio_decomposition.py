from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import MappingProxyType

import pandas as pd
import pytest

import algobench.idio_decomposition as idio
from algobench.formal_aggregation import CoverageThresholds
from algobench.formal_engine import PreregisterCatalog, RegisteredSpecification
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_pairing import (
    PAIR_CANDIDATE_CANONICAL_COLUMNS,
    PAIR_CANDIDATE_COLUMNS,
    PAIR_CANDIDATE_SCHEMA_VERSION,
    derive_pair_candidate_columns,
    write_pair_candidates,
)
from algobench.formal_placebo import (
    ANCHOR_COLUMNS,
    ORDER_COLUMNS,
    PLACEBO_SUFFICIENT_SCHEMA_VERSION,
    PlaceboSufficientArtifact,
    sufficient_fingerprint,
    write_placebo_sufficient,
)
from algobench.formal_preregister_loader import load_preregister_document
from algobench.idio_decomposition import (
    EVENT_COLUMNS,
    IdioDecompositionConfig,
    build_idio_panel,
    decompose_idiosyncratic_events,
    run_idio_decomposition_date,
)
from algobench.paths import (
    formal_pair_candidate_path,
    formal_panel_shard_path,
    formal_panel_telemetry_path,
    formal_placebo_sufficient_root,
)


DAY = "2024-01-02"
CONFIG = IdioDecompositionConfig(
    time_bucket_seconds=60,
    min_cross_section=4,
    residual_scale=1.0,
    scale_epsilon=0.05,
    coverage_thresholds=CoverageThresholds(0.0, 0.0, 0.0),
    price_tick_scale=10000.0,
)


def _events() -> pd.DataFrame:
    scenarios = {
        0: {"000001": 0.9, "000002": 0.9, "000003": 0.9, "000004": 0.9},
        1: {"000001": 0.9, "000002": 0.1, "000003": 0.1, "000004": 0.1},
        2: {"000001": 0.1, "000002": 0.1, "000003": 0.1, "000004": 0.1},
    }
    rows: list[dict[str, object]] = []
    for bucket, scores in scenarios.items():
        for offset, (code, score) in enumerate(scores.items(), start=1):
            for source in ("soft_repost", "cancel_urgency"):
                rows.append(
                    {
                        "date": DAY,
                        "code": code,
                        "channel_no": 1,
                        "cancel_order_id": bucket * 100 + offset,
                        "cancel_seq": bucket * 1000 + offset,
                        "event_ts": pd.Timestamp(DAY)
                        + pd.Timedelta(hours=9, minutes=30 + bucket),
                        "market_time_bucket": bucket,
                        "liquidity_group": "liquid",
                        "state_key": f"state_{bucket}",
                        "source_logic": source,
                        "raw_score": score,
                        "count_weight": 1.0,
                        "qty_weight": 100.0,
                        "amount_weight": 1.0,
                    }
                )
    return pd.DataFrame(rows, columns=EVENT_COLUMNS)


def _spec(
    specification_id: str,
    base_logic: str,
    columns: dict[str, str],
    *,
    parameters: dict[str, object] | None = None,
) -> RegisteredSpecification:
    return RegisteredSpecification(
        specification_id=specification_id,
        base_logic=base_logic,
        logic=base_logic,
        formal_columns=MappingProxyType(columns),
        params_set_id="params_test",
        parameters=MappingProxyType(
            parameters
            or {
                "theta_time": 1.0,
                "theta_events": 10.0,
                "theta_qty": 1.0,
                "theta_price": 1.0,
                "theta_other": 1.0,
            }
        ),
        status="preregistered",
        status_reason=None,
        clock="clock_hybrid",
        scale="scale_mid",
        sequence="seq_both",
        matching="match_local_best",
        calibration="calib_na",
        record_ids=(f"{specification_id}_count",),
    )


RAW_COLUMNS = {
    "count": "f53_raw_count",
    "qty": "f53_raw_qty",
    "amount": "f53_raw_amount",
}
IDIO_COLUMNS = {
    "count": "f53_idio_count",
    "qty": "f53_idio_qty",
    "amount": "f53_idio_amount",
}


def test_q2_idio_estimator_controls_are_frozen() -> None:
    config = idio.idio_config_from_document(
        load_preregister_document(
            Path(__file__).resolve().parents[3]
            / "PLAN"
            / "factor_preregister_2026q2_logic.yaml"
        )
    )

    assert config.time_bucket_seconds == 60
    assert config.min_cross_section == 30
    assert config.residual_scale == 1.0
    assert config.scale_epsilon == 0.05
    assert config.price_tick_scale == 10000.0
    assert config.coverage_thresholds == CoverageThresholds(0.8, 0.8, 0.8)


def test_idio_four_quadrants_and_reciprocal_three_weight_publication() -> None:
    decomposed = decompose_idiosyncratic_events(_events(), config=CONFIG)
    indexed = decomposed.set_index(
        ["market_time_bucket", "code", "source_logic"]
    )
    assert indexed.loc[(0, "000001", "soft_repost"), "raw_score"] == 0.9
    assert indexed.loc[(0, "000001", "soft_repost"), "idio_score"] == 0.0
    assert indexed.loc[(1, "000001", "soft_repost"), "idio_score"] > 0.9
    assert indexed.loc[(2, "000001", "soft_repost"), "raw_score"] == 0.1
    assert indexed.loc[(2, "000001", "soft_repost"), "idio_score"] == 0.0

    panel, manifest = build_idio_panel(
        decomposed,
        raw_specification=_spec("f53_raw_v1", "idiosyncratic_active", RAW_COLUMNS),
        idio_specification=_spec("f53_idio_v1", "idiosyncratic_active", IDIO_COLUMNS),
        config=CONFIG,
    )
    assert panel.columns.tolist() == [
        "date",
        "code",
        "stage2_schema_version",
        "config_hash",
        *RAW_COLUMNS.values(),
        *IDIO_COLUMNS.values(),
    ]
    assert set(RAW_COLUMNS) == set(IDIO_COLUMNS) == {"count", "qty", "amount"}
    assert panel[[*RAW_COLUMNS.values(), *IDIO_COLUMNS.values()]].apply(
        lambda column: column.dropna().between(0.0, 1.0).all()
    ).all()
    assert manifest["underlying_active_logics"] == ["soft_repost", "cancel_urgency"]


def test_idio_fails_closed_when_cross_section_is_too_small() -> None:
    small = _events().loc[lambda value: value["code"].isin(["000001", "000002"])]
    result = decompose_idiosyncratic_events(small, config=CONFIG)
    assert result["idio_score"].isna().all()
    assert set(result["failure_reason"]) == {"insufficient_cross_section"}
    assert result["raw_score"].notna().all()


def test_idio_common_benchmark_gives_each_peer_stock_equal_weight() -> None:
    events = _events().loc[
        lambda value: (value["market_time_bucket"] == 1)
        & (value["source_logic"] == "soft_repost")
    ].copy()
    duplicate = events.loc[events["code"].eq("000002")].copy()
    duplicate["cancel_order_id"] = 999
    duplicate["cancel_seq"] = 9999
    events = pd.concat([events, duplicate, duplicate], ignore_index=True)

    result = decompose_idiosyncratic_events(events, config=CONFIG)
    target = result.loc[result["code"].eq("000001")].iloc[0]
    assert target["common_benchmark"] == pytest.approx(0.1)
    assert target["cross_section_size"] == 4
    assert target["failure_reason"] == ""


def _sufficient(code: str) -> PlaceboSufficientArtifact:
    anchor = {column: None for column in ANCHOR_COLUMNS}
    anchor.update(
        {
            "schema_version": PLACEBO_SUFFICIENT_SCHEMA_VERSION,
            "date": DAY,
            "code": code,
            "channel_no": 1,
            "cancel_order_id": 1,
            "cancel_seq": 20,
            "cancel_ts": pd.Timestamp(f"{DAY} 09:30:01"),
            "old_submit_seq": 10,
            "old_submit_ts": pd.Timestamp(f"{DAY} 09:30:00"),
            "side": "B",
            "cancel_event_qty": 100.0,
            "state_key": "1|B|0|1|1|1|0",
            "observable_state": True,
        }
    )
    order = {column: None for column in ORDER_COLUMNS}
    order.update(
        {
            "schema_version": PLACEBO_SUFFICIENT_SCHEMA_VERSION,
            "date": DAY,
            "code": code,
            "channel_no": 1,
            "order_id": 1,
            "submit_seq": 10,
            "submit_ts": pd.Timestamp(f"{DAY} 09:30:00"),
            "terminal_ts": pd.Timestamp(f"{DAY} 09:30:01"),
            "side": "B",
            "submit_qty": 100.0,
            "amount_reference_price_tick_pre": 100.0,
            "count_eligible_pre": True,
            "qty_eligible_pre": True,
            "amount_eligible_pre": True,
            "observable_for_lifecycle": True,
            "state_key": "1|B|0|1|1|1|0",
            "observable_state": True,
        }
    )
    anchors = pd.DataFrame([anchor], columns=ANCHOR_COLUMNS)
    orders = pd.DataFrame([order], columns=ORDER_COLUMNS)
    return PlaceboSufficientArtifact(
        anchors=anchors,
        orders=orders,
        fingerprint=sufficient_fingerprint(anchors, orders),
    )


def _catalog() -> PreregisterCatalog:
    params = {
        "theta_time": 1.0,
        "theta_events": 10.0,
        "theta_qty": 1.0,
        "theta_price": 1.0,
        "theta_other": 1.0,
    }
    specifications = (
        _spec("f10_both_v1", "soft_repost", {"count": "unused_f10"}, parameters=params),
        _spec("f03_hybrid_v1", "cancel_urgency", {"count": "unused_f03"}, parameters=params),
        _spec("f53_raw_v1", "idiosyncratic_active", RAW_COLUMNS, parameters=params),
        _spec("f53_idio_v1", "idiosyncratic_active", IDIO_COLUMNS, parameters=params),
    )
    return PreregisterCatalog(document={"test": True}, specifications=specifications)


def test_idio_v2_batches_equal_canonical_frame(tmp_path) -> None:
    sufficient = _sufficient("000001")
    frame = pd.DataFrame(
        {
            "channel_no": [1],
            "cancel_order_id": [1],
            "cancel_seq": [20],
            "cancel_ts": [pd.Timestamp(f"{DAY} 09:30:01")],
            "replacement_order_id": [2],
            "replacement_submit_seq": [21],
            "replacement_submit_ts": [pd.Timestamp(f"{DAY} 09:30:01.100")],
            "side": ["B"],
            "sequence_mode": ["cancel_first"],
            "cancel_event_qty": [100.0],
            "cancel_remaining_before": [100.0],
            "replacement_submit_qty": [100.0],
            "old_price_tick": [100.0],
            "directed_price_change_ticks": [0.0],
            "cancel_spread_ticks_pre": [1.0],
            "schema_version": [PAIR_CANDIDATE_SCHEMA_VERSION],
            "date": [DAY],
            "code": ["000001"],
        }
    )
    for column, values in derive_pair_candidate_columns(frame).items():
        frame[column] = values
    frame = frame.loc[:, list(PAIR_CANDIDATE_CANONICAL_COLUMNS)]
    path = tmp_path / "components.parquet"
    write_pair_candidates(frame, path)
    store = idio.read_pair_candidate_store(path)
    store.batch_size = 1
    groups = pd.DataFrame(
        {"date": [DAY], "code": ["000001"], "liquidity_group": ["liquid"]}
    )
    catalog = _catalog()
    kwargs = {
        "soft_repost_parameters": idio._parameters(catalog, "f10_both_v1"),
        "cancel_urgency_parameters": idio._parameters(
            catalog, "f03_hybrid_v1"
        ),
        "config": CONFIG,
    }

    expected = idio.build_idio_events([(sufficient, frame)], groups, **kwargs)
    actual = idio.build_idio_events([(sufficient, store)], groups, **kwargs)

    pd.testing.assert_frame_equal(actual, expected)


def test_idio_stage2_resume_requires_matching_input_fingerprint(
    tmp_path, monkeypatch
) -> None:
    window = load_formal_evaluation_specs().factor_windows["open1h_v1"]
    raw_path = formal_panel_shard_path(
        tmp_path, DAY, window_token=window.output_token
    )
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw = pd.DataFrame(
        {"date": [DAY] * 4, "code": ["000001", "000002", "000003", "000004"]}
    )
    raw.to_parquet(raw_path, index=False)
    raw_sha256 = hashlib.sha256(raw_path.read_bytes()).hexdigest()
    telemetry_path = formal_panel_telemetry_path(
        tmp_path, DAY, window_token=window.output_token
    )
    telemetry_path.write_text(
        json.dumps(
            {
                "date": DAY,
                    "expected_codes": raw["code"].tolist(),
                    "output_rows": len(raw),
                    "panel_parquet_sha256": raw_sha256,
                    "factor_window_id": window.window_id,
                    "factor_window_token": window.output_token,
                    "factor_window_spec_hash": window.spec_hash,
            }
        ),
        encoding="utf-8",
    )
    for code in raw["code"]:
        write_placebo_sufficient(
            _sufficient(code),
            formal_placebo_sufficient_root(
                tmp_path, code, DAY, window_token=window.output_token
            ),
            artifact_metadata={
                "factor_window_id": window.window_id,
                "factor_window_token": window.output_token,
                "factor_window_spec_hash": window.spec_hash,
                "return_labels_read": False,
            },
        )
    liquidity_root = tmp_path / "calibration" / "liquidity"
    liquidity_root.mkdir(parents=True)
    group_path = liquidity_root / "liquidity_group_2026q2_dates_v1.parquet"
    groups = raw.assign(liquidity_group="liquid")
    groups.to_parquet(group_path, index=False)
    membership_hash = "a" * 64
    liquidity_manifest_path = liquidity_root / "MANIFEST.json"

    def write_liquidity_manifest() -> None:
        liquidity_manifest_path.write_text(
            json.dumps(
                {
                    "membership_hash": membership_hash,
                    "evaluation_mapping_file": group_path.name,
                    "evaluation_mapping_file_sha256": hashlib.sha256(
                        group_path.read_bytes()
                    ).hexdigest(),
                }
            ),
            encoding="utf-8",
        )

    write_liquidity_manifest()
    base_catalog = _catalog()
    catalog = PreregisterCatalog(
        document={"test": True},
        specifications=base_catalog.specifications,
        window_spec=window,
    )
    reads = {"sufficient": 0, "pairs": 0}
    original_sufficient = idio.read_placebo_sufficient

    def counted_sufficient(path, *args, **kwargs):
        reads["sufficient"] += 1
        return original_sufficient(path, *args, **kwargs)

    def forbidden_pairs(*args, **kwargs):
        del args, kwargs
        reads["pairs"] += 1
        raise AssertionError("Q2 f53 must not read a full pair candidate store")

    monkeypatch.setattr(idio, "read_placebo_sufficient", counted_sufficient)
    monkeypatch.setattr(idio, "read_pair_candidate_store", forbidden_pairs)

    shard_path, stage2_manifest_path, first_skipped = run_idio_decomposition_date(
        tmp_path,
        DAY,
        liquidity_group_path=group_path,
        catalog=catalog,
        config=CONFIG,
        resume=True,
        window_spec=window,
        liquidity_membership_hash=membership_hash,
    )
    first_manifest = json.loads(stage2_manifest_path.read_text(encoding="utf-8"))
    first_fingerprint = first_manifest["input_fingerprint"]
    assert first_manifest["schema_version"] == idio.IDIO_SCHEMA_VERSION
    assert first_manifest["full_pair_candidate_store_read"] is False
    assert first_manifest["factor_window_spec_hash"] == window.spec_hash
    assert first_manifest["liquidity_membership_hash"] == membership_hash
    assert first_manifest["raw_panel_sha256"] == raw_sha256
    assert reads == {"sufficient": 4, "pairs": 0}
    assert len(pd.read_parquet(shard_path)) == 4
    _, _, second_skipped = run_idio_decomposition_date(
        tmp_path,
        DAY,
        liquidity_group_path=group_path,
        catalog=catalog,
        config=CONFIG,
        resume=True,
        window_spec=window,
        liquidity_membership_hash=membership_hash,
    )
    assert reads == {"sufficient": 8, "pairs": 0}
    groups.loc[groups["code"].eq("000004"), "liquidity_group"] = "less_liquid"
    groups.to_parquet(group_path, index=False)
    write_liquidity_manifest()
    _, stage2_manifest_path, changed_skipped = run_idio_decomposition_date(
        tmp_path,
        DAY,
        liquidity_group_path=group_path,
        catalog=catalog,
        config=CONFIG,
        resume=True,
        window_spec=window,
        liquidity_membership_hash=membership_hash,
    )
    changed_fingerprint = json.loads(
        stage2_manifest_path.read_text(encoding="utf-8")
    )[
        "input_fingerprint"
    ]

    assert first_skipped is False
    assert second_skipped is True
    assert changed_skipped is False
    assert changed_fingerprint != first_fingerprint
    assert reads == {"sufficient": 12, "pairs": 0}

    with pytest.raises(ValueError, match="membership hash mismatch"):
        run_idio_decomposition_date(
            tmp_path,
            DAY,
            liquidity_group_path=group_path,
            catalog=catalog,
            config=CONFIG,
            resume=True,
            window_spec=window,
            liquidity_membership_hash="b" * 64,
        )

    raw.assign(extra=1).to_parquet(raw_path, index=False)
    with pytest.raises(ValueError, match="panel parquet hash mismatch"):
        run_idio_decomposition_date(
            tmp_path,
            DAY,
            liquidity_group_path=group_path,
            catalog=catalog,
            config=CONFIG,
            resume=True,
            window_spec=window,
            liquidity_membership_hash=membership_hash,
        )

    open3m = load_formal_evaluation_specs().factor_windows["open3m_v1"]
    wrong_catalog = PreregisterCatalog(
        document={"test": True},
        specifications=base_catalog.specifications,
        window_spec=open3m,
    )
    with pytest.raises(ValueError, match="catalog window_spec mismatch"):
        run_idio_decomposition_date(
            tmp_path,
            DAY,
            liquidity_group_path=group_path,
            catalog=wrong_catalog,
            config=CONFIG,
            resume=True,
            window_spec=window,
            liquidity_membership_hash=membership_hash,
        )
