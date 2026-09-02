from __future__ import annotations

from pathlib import Path
import hashlib
import json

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
from algobench.formal_preregister_loader import (
    FrozenConsensusCalibrationBinding,
    load_count_proxy_registry,
    require_approved_formal_registry,
)
from algobench.formal_proxy_bank import build_formal_proxy_bank, build_mechanism_evidence
from algobench.formal_consensus import (
    FORMAL_FAMILY_GROUPS,
    FORMAL_SCORER_MEMBER_ORDER,
    FrozenConsensusCalibration,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
REGISTRY = REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_count_proxy_v3.yaml"
REGISTRY_V4 = REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_count_proxy_v4.yaml"


def _cdf(method_id: str) -> dict[str, object]:
    return {
        "method_id": method_id,
        "support": [0.5, 1.0],
        "cumulative_weight": [0.75, 1.0],
        "zero_mass": 0.5,
        "positive_mass": 0.5,
        "coverage": {"date_count": 2, "stock_day_count": 4},
        "input_identity": {"statistics_sha256": "1" * 64},
    }


def _approved_bundle() -> dict[str, object]:
    return {
        "schema_version": "open5m-real-data-consensus-calibration-v2",
        "calibration_id": "open5m_2024_2026q2_v1",
        "calibration_status": "approved",
        "training_period": {"start": "2024-01-02", "end": "2026-06-30"},
        "return_labels_read": False,
        "unapproved_default": False,
        "weighting_contract": "equal_date_stock_day_order_v1",
        "business_revision": "a" * 40,
        "calculation_contract_hash": "b" * 64,
        "config_hash": "c" * 64,
        "kernel_bundle_hash": "d" * 64,
        "scorer_member_set_hash": "e" * 64,
        "estimator_id": "formal_calibration_statistics_v1",
        "input_hashes": {"statistics": "f" * 64},
        "scorer_member_order": list(FORMAL_SCORER_MEMBER_ORDER),
        "dependency_groups": {
            family: [
                {"id": group.group_id, "members": list(group.members)}
                for group in groups
            ]
            for family, groups in FORMAL_FAMILY_GROUPS.items()
        },
        "scorer_cdfs": {
            member: _cdf("weighted_positive_conditional_right_continuous_v1")
            for member in FORMAL_SCORER_MEMBER_ORDER
        },
        "within_family": {
            family: {"m_eff": 1.0, "beta": 0.5}
            for family in "LPCR"
        },
        "family_cdfs": {
            family: _cdf("weighted_full_distribution_right_continuous_v1")
            for family in "LPCR"
        },
        "cross_family": {"m_eff": 1.0, "alpha": 0.5},
        "family_threshold": {family: 0.0 for family in "LPCR"},
    }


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


def test_v2_bundle_freezes_complete_members_and_priority_group() -> None:
    calibration = FrozenConsensusCalibration.from_mapping(
        _approved_bundle(), available_scorers=FORMAL_SCORER_MEMBER_ORDER
    )

    assert len(calibration.family_members("R")) == 29
    priority = next(
        group
        for group in calibration.family_groups["P"]
        if group.group_id == "priority_components"
    )
    assert priority.members == (
        "f16_queueimp_same_c",
        "f16_priceprio_c",
        "f16_frontkeep_c",
        "f16_priorityworse_c",
    )


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (
            lambda bundle: bundle["scorer_cdfs"].pop(FORMAL_SCORER_MEMBER_ORDER[-1]),
            "scorer_cdfs",
        ),
        (lambda bundle: bundle["within_family"]["L"].pop("beta"), "beta"),
        (lambda bundle: bundle.pop("family_cdfs"), "family_cdfs"),
        (lambda bundle: bundle["cross_family"].pop("alpha"), "alpha"),
        (lambda bundle: bundle["family_threshold"].pop("R"), "family_threshold"),
    ],
)
def test_v2_bundle_fails_closed_when_any_calibrated_component_is_missing(
    mutation, message: str
) -> None:
    bundle = _approved_bundle()
    mutation(bundle)

    with pytest.raises((KeyError, ValueError), match=message):
        FrozenConsensusCalibration.from_mapping(
            bundle, available_scorers=FORMAL_SCORER_MEMBER_ORDER
        )


def test_v2_zero_evidence_is_not_active_when_tau_is_zero() -> None:
    calibration = FrozenConsensusCalibration.from_mapping(
        _approved_bundle(), available_scorers=FORMAL_SCORER_MEMBER_ORDER
    )
    scores = {
        member: np.zeros(2, dtype=np.float64)
        for member in FORMAL_SCORER_MEMBER_ORDER
    }

    result = build_mechanism_evidence(
        np.array([1, 2], dtype=np.int64),
        scores,
        scorer_observable={
            member: np.ones(2, dtype=bool) for member in FORMAL_SCORER_MEMBER_ORDER
        },
        calibration=calibration,
    )

    assert result.union.tolist() == [0.0, 0.0]
    assert result.active_family_count.tolist() == [0.0, 0.0]
    assert result.effective_family_count.tolist() == [0.0, 0.0]


def test_formal_registry_rejects_identity_canary_and_pending_v4_bundle() -> None:
    legacy = load_count_proxy_registry(REGISTRY)
    with pytest.raises(ValueError, match="unapproved"):
        require_approved_formal_registry(legacy)

    registry = load_count_proxy_registry(REGISTRY_V4)
    assert registry.consensus_calibration is None
    assert registry.consensus_calibration_binding is not None
    with pytest.raises(ValueError, match="hash is not frozen"):
        require_approved_formal_registry(registry)


def test_formal_bundle_binding_fails_when_approved_file_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = json.dumps(_approved_bundle(), sort_keys=True).encode("utf-8")
    binding = FrozenConsensusCalibrationBinding.from_mapping(
        {
            "schema_version": "open5m-real-data-consensus-calibration-binding-v1",
            "bundle_root_env": "SIRUI_TEST_OUTPUT_ROOT",
            "bundle_path": "formal-results/calibration_bundle.json",
            "bundle_sha256": hashlib.sha256(payload).hexdigest(),
        }
    )
    monkeypatch.setenv("SIRUI_TEST_OUTPUT_ROOT", str(tmp_path))

    with pytest.raises(ValueError, match="bundle is missing"):
        binding.resolve()
