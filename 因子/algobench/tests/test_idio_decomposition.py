from __future__ import annotations

from types import MappingProxyType

import pandas as pd
import pytest

import algobench.idio_decomposition as idio
from algobench.formal_aggregation import CoverageThresholds
from algobench.formal_engine import RegisteredSpecification
from algobench.idio_decomposition import (
    EVENT_COLUMNS,
    IdioDecompositionConfig,
    build_idio_panel,
    decompose_idiosyncratic_events,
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
    columns: dict[str, str],
) -> RegisteredSpecification:
    return RegisteredSpecification(
        specification_id=specification_id,
        base_logic="idiosyncratic_active",
        logic="idiosyncratic_active",
        formal_columns=MappingProxyType(columns),
        params_set_id="params_test",
        parameters=MappingProxyType({}),
        status="unsupported",
        status_reason="retired stage-2 producer",
        clock="clock_hybrid",
        scale="scale_mid",
        sequence="seq_both",
        matching="match_local_best",
        calibration="calib_na",
        record_ids=(f"{specification_id}_count",),
    )


def test_retired_stage2_entrypoints_fail_closed() -> None:
    with pytest.raises(RuntimeError, match="removed"):
        idio.idio_config_from_document({})
    with pytest.raises(RuntimeError, match="producer contract"):
        idio.build_idio_events()
    with pytest.raises(RuntimeError, match="not an active stage-2"):
        idio.run_idio_decomposition_date()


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
        raw_specification=_spec("f53_raw_v1", RAW_COLUMNS),
        idio_specification=_spec("f53_idio_v1", IDIO_COLUMNS),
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
    assert panel[[*RAW_COLUMNS.values(), *IDIO_COLUMNS.values()]].apply(
        lambda column: column.dropna().between(0.0, 1.0).all()
    ).all()
    assert manifest["underlying_active_logics"] == [
        "soft_repost",
        "cancel_urgency",
    ]


def test_idio_fails_closed_when_cross_section_is_too_small() -> None:
    small = _events().loc[
        lambda value: value["code"].isin(["000001", "000002"])
    ]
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
