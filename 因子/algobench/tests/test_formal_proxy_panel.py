from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import pytest

from algobench.formal_engine import EngineConfig, FormalFactorEngine, PreregisterCatalog
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_panel import _write_count_proxy_factor_blocks
from algobench.formal_preregister_loader import (
    apply_study_exclusions,
    load_count_proxy_registry,
    load_preregister_document,
)
from algobench.formal_scorers import build_formal_scorer_registry


REPO_ROOT = Path(__file__).resolve().parents[3]
REGISTRY = REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_cancel_phase_v1.yaml"
EVALUATION = next(
    REPO_ROOT.rglob("formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
)
DAY = "2024-01-02"


def _event(seq: int, clock: str, kind: str, **values: object) -> dict[str, object]:
    return {
        "channel_no": 2014,
        "seq": seq,
        "ts": pd.Timestamp(f"{DAY} {clock}"),
        "etype": kind,
        "code": "000001",
        "side": values.get("side", ""),
        "price_tick": int(values.get("price_tick", 0)) * 100,
        "qty": int(values.get("qty", 0)),
        "order_id": int(values.get("order_id", 0)),
        "bid_id": int(values.get("bid_id", 0)),
        "ask_id": int(values.get("ask_id", 0)),
        "ord_type": values.get("ord_type", ""),
    }


def _events() -> pd.DataFrame:
    return pd.DataFrame(
        [
            _event(1, "09:29:59.980", "order", order_id=901, qty=500, price_tick=100, side="B", ord_type="L"),
            _event(2, "09:29:59.990", "order", order_id=902, qty=300, price_tick=101, side="S", ord_type="L"),
            _event(10, "09:30:01.000", "order", order_id=1, qty=100, price_tick=101, side="B", ord_type="L"),
            _event(11, "09:30:01.010", "trade", bid_id=1, ask_id=902, qty=40, price_tick=101),
            _event(12, "09:30:01.030", "cancel", order_id=1, qty=60),
            _event(20, "09:31:00.000", "order", order_id=2, qty=200, price_tick=100, side="B", ord_type="L"),
            _event(21, "09:31:00.010", "cancel", order_id=2, qty=200),
            _event(30, "09:32:00.000", "cancel", order_id=902, qty=260),
            _event(32, "09:32:01.000", "order", order_id=3, qty=300, side="B", ord_type="M"),
            _event(33, "09:32:01.000", "cancel", order_id=3, qty=300),
            _event(40, "09:33:00.000", "order", order_id=4, qty=100, price_tick=99, side="B", ord_type="L"),
            _event(41, "09:33:01.000", "cancel", order_id=4, qty=100),
            _event(50, "09:33:10.000", "order", order_id=5, qty=100, price_tick=102, side="S", ord_type="L"),
            _event(51, "09:33:11.500", "cancel", order_id=5, qty=100),
        ]
    )


def _engine(tmp_path: Path) -> FormalFactorEngine:
    document = apply_study_exclusions(load_preregister_document(REGISTRY))
    for values in document["parameter_sets"].values():
        for key, value in tuple(values.items()):
            if value == "pending_calibration":
                values[key] = 1.0
        values.update(
            {
                "theta_wall_seconds": 1.0,
                "theta_events": 1.0,
                "p": 1.0,
                "theta_bbo_ticks": 1.0,
                "theta_marketability_ticks": 1.0,
                "c_depth_consumption": 1.0,
                "c_quantity_reduction": 1.0,
                "c_level_span": 1.0,
                "c_queue_improvement": 1.0,
                "theta_incident_strength": 1.0,
                "theta_chain_length": 1.0,
                "c_marketability_gain": 1.0,
                "c_state_response_ratio": 1.0,
                "c_z": 1.0,
            }
        )
    window = load_formal_evaluation_specs(EVALUATION).factor_windows["open5m_v1"]
    catalog = PreregisterCatalog.from_document(
        document,
        count_proxy_registry=load_count_proxy_registry(REGISTRY),
    ).for_window(window)
    return FormalFactorEngine(
        catalog=catalog,
        scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(
            output_root=tmp_path,
            phase="score",
            pair_scoring_mode="stream",
            event_replay_mode="fused",
            response_execution_mode="optimized",
            window_spec=window,
        ),
    )


def test_proxy_bank_publishes_520_columns_in_64_column_blocks(
    tmp_path: Path,
) -> None:
    engine = _engine(tmp_path)
    from types import SimpleNamespace
    from algobench.formal_proxy_bank import build_formal_proxy_bank
    from algobench.cancel_phase_registry import render_cancel_phase_column
    from test_formal_proxy_bank import _inputs
    registry = engine.count_proxy_registry
    _, context, scores, contexts, states, purposes = _inputs()
    bank = build_formal_proxy_bank(registry=registry, aggregation_context=context,
        scorer_scores=scores, order_contexts=contexts, window_states=states,
        purpose_values=purposes, phase_values={render_cancel_phase_column(spec): float(index)
            for index, spec in enumerate(registry.cancel_phase_specs)})
    result = SimpleNamespace(row=pd.DataFrame([dict(code="000001", date=DAY, **bank.factor_values)]),
        proxy_bank_telemetry=dict(bank.telemetry, purposes={
            "retreat_source": "shared_local_best_response_action_profile"}), pair_candidates=None)
    assert registry is not None
    assert len(engine.formal_columns) == 520
    assert list(result.row.loc[:, engine.formal_columns].columns) == list(
        registry.factor_ids
    )
    assert result.row.loc[:, registry.formal_factor_ids[:491]].notna().all(axis=None)
    assert result.row.loc[:, registry.diagnostic_factor_ids].notna().all(axis=None)
    phase_frame = result.row.loc[:, registry.formal_factor_ids[-24:]]
    assert all(dtype == "float64" for dtype in phase_frame.dtypes.astype(str))
    assert phase_frame.notna().any(axis=None)
    invalid_telemetry = dict(result.proxy_bank_telemetry)
    invalid_telemetry["purposes"] = {"retreat_source": "cancel_component_only"}
    with pytest.raises(ValueError, match="shared local-best retreat profile"):
        _write_count_proxy_factor_blocks(
            root=tmp_path,
            day=DAY,
            engine=engine,
            window_spec=engine.config.window_spec,
            panel=result.row,
            formal_columns=engine.formal_columns,
            stock_telemetry=(invalid_telemetry,),
        )

    manifest_path = _write_count_proxy_factor_blocks(
        root=tmp_path,
        day=DAY,
        engine=engine,
        window_spec=engine.config.window_spec,
        panel=result.row,
        formal_columns=engine.formal_columns,
        stock_telemetry=(result.proxy_bank_telemetry,),
    )
    assert manifest_path is not None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["metadata"]["registry_hash"] == registry.registry_hash
    assert manifest["metadata"]["factor_count"] == 520
    assert manifest["metadata"]["block_count"] == 9
    assert [row["factor_count"] for row in manifest["metadata"]["blocks"]] == [
        64,
        64,
        64,
        64,
        64,
        64,
        64,
        64,
        8,
    ]
    first = (
        manifest_path.parent
        / "generations"
        / manifest["generation_id"]
        / manifest["components"][0]["relative_path"]
    )
    metadata = pq.read_schema(first).metadata
    assert metadata is not None
    assert metadata[b"registry_hash"].decode() == registry.registry_hash
    assert metadata[b"denominator_schema_hash"]
    assert metadata[b"context_schema_hash"]
    if result.pair_candidates is not None:
        result.pair_candidates.close(remove_owned_staging=True)


def test_proxy_engine_rejects_a_registry_with_unavailable_control_scores(tmp_path):
    engine = _engine(tmp_path)
    with pytest.raises(ValueError, match="scorer matrix is incomplete: missing=.*c01_periodic_c"):
        engine.run_stock_day(_events(), code="000001", date=DAY)
    assert not list(tmp_path.rglob("manifest.json"))
