from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.formal_aggregation import AggregationContext
from algobench.formal_contexts import (
    ORDER_CONTEXT_IDS,
    WINDOW_STATE_IDS,
    ContextMatrixResult,
    WindowStateResult,
)
from algobench.formal_preregister_loader import load_count_proxy_registry
from algobench.cancel_phase_registry import render_cancel_phase_column
from algobench.formal_proxy_bank import (
    build_formal_proxy_bank,
    build_mechanism_evidence,
    factor_blocks,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
REGISTRY = REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_count_proxy_v2.yaml"
CALIBRATED_REGISTRY = (
    REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_count_proxy_v3.yaml"
)
CANCEL_PHASE_REGISTRY = (
    REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_cancel_phase_v1.yaml"
)


def _aggregation_context(sides: tuple[str, ...] = ("B", "S", "B", "S")) -> AggregationContext:
    count = len(sides)
    lifecycle = pd.DataFrame(
        {
            "order_id": np.arange(1, count + 1),
            "side": sides,
            "submit_qty": np.full(count, 100),
            "amount_reference_price_tick_pre": np.full(count, 10000),
            "count_eligible_pre": np.ones(count, dtype=bool),
            "qty_eligible_pre": np.ones(count, dtype=bool),
            "amount_eligible_pre": np.ones(count, dtype=bool),
            "observable_for_lifecycle": np.ones(count, dtype=bool),
        }
    )
    return AggregationContext.from_lifecycle(lifecycle)


def _inputs():
    registry = load_count_proxy_registry(REGISTRY)
    context = _aggregation_context()
    scores = {
        alias: np.zeros(4, dtype=np.float64)
        for alias in (*registry.scorers, *registry.diagnostics)
    }
    scores["f04_fastcancel_1s_c"] = np.array([0.2, 0.4, 0.6, 0.8])
    scores["f02_cfrac_c"] = np.array([0.5, 0.1, 0.2, 0.3])
    scores["f10_repost_cf_c"] = np.array([0.1, 0.2, 0.3, 0.4])
    scores["f26_aggburst_c"] = np.array([0.3, 0.1, 0.5, 0.2])
    scores["f42_bq_own_c"] = np.array([0.4, 0.6, 0.1, 0.2])
    scores["f22_mktfill_c"] = np.array([1.0, 0.0, 1.0, 0.0])
    context_values = np.full((4, 28), 0.5, dtype=np.float64)
    contexts = ContextMatrixResult(
        order_ids=context.order_id.copy(),
        ids=ORDER_CONTEXT_IDS,
        values=context_values,
        coverage=np.ones_like(context_values, dtype=bool),
        telemetry={"event_history_scan_count": 1},
    )
    state_values = np.linspace(0.0, 1.0, 12, dtype=np.float64)
    state_values[0] = -0.5
    state_values[2] = 0.25
    state_values[6] = -0.25
    states = WindowStateResult(
        ids=WINDOW_STATE_IDS,
        values=state_values,
        coverage=np.ones(12, dtype=bool),
        telemetry={"time_bucket_column_count": 0},
    )
    purposes = {purpose_id: 0.125 for purpose_id in registry.purposes}
    return registry, context, scores, contexts, states, purposes


def test_mechanism_families_take_only_the_rowwise_maximum() -> None:
    registry, context, scores, _, _, _ = _inputs()
    del registry
    result = build_mechanism_evidence(context.order_id, scores)

    assert result.family("L").tolist() == pytest.approx([0.5, 0.4, 0.6, 0.8])
    assert result.union.tolist() == pytest.approx([0.5, 0.6, 0.6, 0.8])


def test_proxy_bank_builds_exact_490_plus_5_inventory_and_projection_identities() -> None:
    registry, context, scores, contexts, states, purposes = _inputs()
    result = build_formal_proxy_bank(
        registry=registry,
        aggregation_context=context,
        scorer_scores=scores,
        order_contexts=contexts,
        window_states=states,
        purpose_values=purposes,
    )

    assert tuple(result.factor_values) == registry.factor_ids
    assert len(result.formal_factor_ids) == 490
    assert len(result.diagnostic_factor_ids) == 5
    suffix = "__den_all_orders__win_0930_0935"
    buy = result.factor_values[f"f04_fastcancel_1s_c__side_buy{suffix}"]
    sell = result.factor_values[f"f04_fastcancel_1s_c__side_sell{suffix}"]
    assert buy == pytest.approx((0.2 + 0.6) / 4.0)
    assert sell == pytest.approx((0.4 + 0.8) / 4.0)
    assert result.factor_values[f"f04_fastcancel_1s_c__side_total{suffix}"] == pytest.approx(
        buy + sell
    )
    assert result.factor_values[f"f04_fastcancel_1s_c__side_absnet{suffix}"] == pytest.approx(
        abs(buy - sell)
    )
    assert result.factor_values[
        f"f22_mktfill_c__status_diagnostic{suffix}"
    ] == pytest.approx(0.5)
    assert result.factor_values[f"f54_algo_union_strength{suffix}"] == pytest.approx(
        (0.5 + 0.6 + 0.6 + 0.8) / 4.0
    )
    assert f"f58_algo_spread_wide__side_total{suffix}" in result.factor_values
    assert f"f86_algo_return_skew_signed__side_total{suffix}" in result.factor_values
    assert f"f98_maker_wide_spread{suffix}" in result.factor_values

    blocks = factor_blocks(result, block_columns=64, window_hash="w" * 64)
    assert len(blocks) == 8
    assert [len(block.factor_ids) for block in blocks] == [64] * 7 + [47]
    assert all(block.manifest["registry_hash"] == registry.registry_hash for block in blocks)


def test_proxy_bank_rejects_unknown_side_activity() -> None:
    registry, _, scores, contexts, states, purposes = _inputs()
    context = _aggregation_context(("B", "S", "", "S"))
    contexts = ContextMatrixResult(
        order_ids=context.order_id.copy(),
        ids=contexts.ids,
        values=contexts.values,
        coverage=contexts.coverage,
        telemetry=contexts.telemetry,
    )
    with pytest.raises(ValueError, match="unknown-side"):
        build_formal_proxy_bank(
            registry=registry,
            aggregation_context=context,
            scorer_scores=scores,
            order_contexts=contexts,
            window_states=states,
            purpose_values=purposes,
        )


def test_proxy_bank_publishes_phase_values_in_the_overlay_registry_order() -> None:
    _, context, scores, contexts, states, purposes = _inputs()
    registry = load_count_proxy_registry(CANCEL_PHASE_REGISTRY)
    phase_values = {
        render_cancel_phase_column(spec): (np.nan if index == 0 else float(index))
        for index, spec in enumerate(registry.cancel_phase_specs)
    }

    result = build_formal_proxy_bank(
        registry=registry,
        aggregation_context=context,
        scorer_scores=scores,
        order_contexts=contexts,
        window_states=states,
        purpose_values=purposes,
        phase_values=phase_values,
    )

    assert tuple(result.factor_values) == registry.factor_ids
    assert len(result.formal_factor_ids) == 515
    assert len(result.diagnostic_factor_ids) == 5
    assert np.isnan(result.factor_values[registry.formal_factor_ids[-24]])
    assert result.factor_values[registry.formal_factor_ids[-1]] == 23.0
    assert result.telemetry["formal_candidates"] == 515
    assert result.telemetry["total_columns"] == 520
    blocks = factor_blocks(result, block_columns=64)
    assert [len(block.factor_ids) for block in blocks] == [64] * 8 + [8]


@pytest.mark.parametrize("mode", ["missing", "extra", "non_scalar"])
def test_proxy_bank_rejects_invalid_phase_value_contract(mode: str) -> None:
    _, context, scores, contexts, states, purposes = _inputs()
    registry = load_count_proxy_registry(CANCEL_PHASE_REGISTRY)
    phase_values: dict[str, object] = {
        render_cancel_phase_column(spec): float(index)
        for index, spec in enumerate(registry.cancel_phase_specs)
    }
    if mode == "missing":
        phase_values.pop(next(iter(phase_values)))
    elif mode == "extra":
        phase_values["unexpected"] = 1.0
    else:
        phase_values[next(iter(phase_values))] = np.asarray([1.0])

    with pytest.raises(ValueError, match="phase values"):
        build_formal_proxy_bank(
            registry=registry,
            aggregation_context=context,
            scorer_scores=scores,
            order_contexts=contexts,
            window_states=states,
            purpose_values=purposes,
            phase_values=phase_values,
        )
