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
from algobench.formal_proxy_bank import build_formal_proxy_bank, build_mechanism_evidence


REPO_ROOT = Path(__file__).resolve().parents[3]
REGISTRY = REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_count_proxy_v3.yaml"


def _scores(order_count: int = 1) -> tuple[object, dict[str, np.ndarray]]:
    registry = load_count_proxy_registry(REGISTRY)
    scores = {
        alias: np.zeros(order_count, dtype=np.float64)
        for alias in (*registry.scorers, *registry.diagnostics)
    }
    return registry, scores


def _mechanisms(scores: dict[str, np.ndarray]):
    registry = load_count_proxy_registry(REGISTRY)
    order_ids = np.arange(1, len(next(iter(scores.values()))) + 1, dtype=np.int64)
    observable = {
        alias: np.ones(len(order_ids), dtype=bool) for alias in scores
    }
    return build_mechanism_evidence(
        order_ids,
        scores,
        scorer_observable=observable,
        calibration=registry.consensus_calibration,
    )


def test_scheme_b_excludes_the_broad_cancel_fraction_from_consensus() -> None:
    _, scores = _scores()
    scores["f02_cfrac_c"][:] = 1.0

    result = _mechanisms(scores)

    assert result.family_values.tolist() == [[0.0, 0.0, 0.0, 0.0]]
    assert result.union.tolist() == [0.0]
    assert result.effective_family_count.tolist() == [0.0]


@pytest.mark.parametrize(
    ("active_aliases", "expected_active", "expected_effective"),
    [
        (("f03_curg_hybrid_c",), 1.0, 1.0),
        (("f03_curg_hybrid_c", "f11_urgentrep_c"), 2.0, 2.0),
        (
            (
                "f03_curg_hybrid_c",
                "f11_urgentrep_c",
                "f28_liqswitch_c",
                "f43_qdformal_c",
            ),
            4.0,
            4.0,
        ),
    ],
)
def test_scheme_b_effective_family_count_has_the_expected_equal_strength_values(
    active_aliases: tuple[str, ...],
    expected_active: float,
    expected_effective: float,
) -> None:
    _, scores = _scores()
    for alias in active_aliases:
        scores[alias][:] = 0.8

    result = _mechanisms(scores)

    assert result.active_family_count.tolist() == [expected_active]
    assert result.effective_family_count.tolist() == pytest.approx([expected_effective])
    assert result.union[0] >= 0.8
    if expected_active == 1.0:
        assert result.union[0] == pytest.approx(0.8)
    else:
        assert result.union[0] > 0.8


def test_scheme_b_dependency_group_duplicate_does_not_add_evidence() -> None:
    _, scores = _scores()
    scores["f10_repost_cf_c"][:] = 0.7
    baseline = _mechanisms(scores)

    scores["f10_repost_rf_c"][:] = 0.7
    duplicated = _mechanisms(scores)

    assert duplicated.family("P") == pytest.approx(baseline.family("P"))
    assert duplicated.union == pytest.approx(baseline.union)


def test_scheme_b_fails_closed_when_one_member_is_unobservable() -> None:
    registry, scores = _scores()
    order_ids = np.array([1], dtype=np.int64)
    observable = {alias: np.ones(1, dtype=bool) for alias in scores}
    observable["f03_curg_hybrid_c"][:] = False

    result = build_mechanism_evidence(
        order_ids,
        scores,
        scorer_observable=observable,
        calibration=registry.consensus_calibration,
    )

    assert result.family_observable.tolist() == [[False, True, True, True]]
    assert result.observable.tolist() == [False]
    assert result.union.tolist() == [0.0]


def test_v3_registry_adds_only_the_effective_family_count_column() -> None:
    registry = load_count_proxy_registry(REGISTRY)

    assert len(registry.formal_factor_ids) == 491
    assert len(registry.diagnostic_factor_ids) == 5
    assert len(registry.factor_ids) == 496
    assert registry.consensus_factor_ids[-1] == "f134_algo_effective_family_count"
    assert registry.manifest[254]["value_range"] == [0.0, 4.0]
    assert registry.consensus_calibration is not None
    assert registry.consensus_calibration.unapproved_default is True


def test_v3_proxy_bank_publishes_scheme_b_consensus_values() -> None:
    registry, scores = _scores(order_count=4)
    for alias in (
        "f03_curg_hybrid_c",
        "f11_urgentrep_c",
        "f28_liqswitch_c",
        "f43_qdformal_c",
    ):
        scores[alias][:] = 0.8
    lifecycle = pd.DataFrame(
        {
            "order_id": np.arange(1, 5),
            "side": ["B", "S", "B", "S"],
            "submit_qty": np.full(4, 100),
            "amount_reference_price_tick_pre": np.full(4, 10000),
            "count_eligible_pre": np.ones(4, dtype=bool),
            "qty_eligible_pre": np.ones(4, dtype=bool),
            "amount_eligible_pre": np.ones(4, dtype=bool),
            "observable_for_lifecycle": np.ones(4, dtype=bool),
        }
    )
    aggregation = AggregationContext.from_lifecycle(lifecycle)
    contexts = ContextMatrixResult(
        order_ids=aggregation.order_id.copy(),
        ids=ORDER_CONTEXT_IDS,
        values=np.zeros((4, len(ORDER_CONTEXT_IDS)), dtype=np.float64),
        coverage=np.ones((4, len(ORDER_CONTEXT_IDS)), dtype=bool),
        telemetry={},
    )
    states = WindowStateResult(
        ids=WINDOW_STATE_IDS,
        values=np.zeros(len(WINDOW_STATE_IDS), dtype=np.float64),
        coverage=np.ones(len(WINDOW_STATE_IDS), dtype=bool),
        telemetry={},
    )
    observable = {alias: np.ones(4, dtype=bool) for alias in scores}
    result = build_formal_proxy_bank(
        registry=registry,
        aggregation_context=aggregation,
        scorer_scores=scores,
        scorer_observable=observable,
        order_contexts=contexts,
        window_states=states,
        purpose_values={purpose_id: 0.0 for purpose_id in registry.purposes},
    )
    suffix = "__den_all_orders__win_0930_0935"

    assert len(result.factor_values) == 496
    assert result.factor_values[f"f54_algo_union_strength{suffix}"] > 0.8
    assert result.factor_values[f"f55_algo_family_breadth{suffix}"] == 1.0
    assert result.factor_values[f"f56_algo_second_strongest_family{suffix}"] == 0.8
    assert result.factor_values[f"f57_algo_third_strongest_family{suffix}"] == 0.8
    assert result.factor_values[f"f134_algo_effective_family_count{suffix}"] == 4.0
    assert result.telemetry["mechanism_consensus_observable_share"] == 1.0
