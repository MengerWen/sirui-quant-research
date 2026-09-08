from pathlib import Path

import numpy as np
import pytest

from algobench.formal_consensus import FORMAL_SCORER_MEMBER_ORDER
from algobench.formal_proxy_bank import build_mechanism_evidence
from algobench.formal_preregister_loader import load_count_proxy_registry


def test_raw_max_uses_any_observable_member_and_keeps_missing_separate_from_zero():
    scores = {name: np.array([np.nan, np.nan, 0.]) for name in FORMAL_SCORER_MEMBER_ORDER}
    scores["f03_curg_hybrid_c"][0] = .2
    scores["f02_cfrac_c"] = np.ones(3)
    result = build_mechanism_evidence(np.arange(3), scores, raw_member_contract=True)
    np.testing.assert_array_equal(result.union, [.2, 0., 0.])
    np.testing.assert_array_equal(result.observable, [True, False, True])
    np.testing.assert_array_equal(result.family_observable[0], [True, False, False, False])
    assert result.audit["member_count"] == 63


def test_raw_max_respects_explicit_member_observability():
    scores = {name: np.array([0.]) for name in FORMAL_SCORER_MEMBER_ORDER}
    scores["f03_curg_hybrid_c"] = np.array([1.])
    result = build_mechanism_evidence(np.array([1]), scores, scorer_observable={"f03_curg_hybrid_c": np.array([False])}, raw_member_contract=True)
    assert result.union[0] == 0.


def test_final_registry_derives_only_two_formal_directions():
    root = Path(__file__).resolve().parents[3]
    registry = load_count_proxy_registry(root / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml")
    assert registry.projections == ("buy", "sell")
    assert len(registry.scorers) == 65 and len(registry.formal_factor_ids) == 284
    assert len(registry.diagnostic_factor_ids) == 4
    assert all("__side_buy__" in column or "__side_sell__" in column for column in registry.formal_factor_ids)
    assert not any(column.startswith(("f86_", "f102_", "f116_", "f117_", "f134_", "ctrl")) for column in registry.factor_ids)
    assert registry.consensus_calibration is None and registry.consensus_calibration_binding is None


def test_directional_bank_factorizes_signed_states_and_preserves_missing():
    from test_formal_proxy_bank import _aggregation_context
    from algobench.formal_contexts import ContextMatrixResult, WindowStateResult, ORDER_CONTEXT_IDS_V2
    from algobench.formal_window_states_v2 import WINDOW_STATE_IDS_V2
    from algobench.formal_proxy_bank import build_formal_proxy_bank
    root = Path(__file__).resolve().parents[3]
    registry = load_count_proxy_registry(root / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml")
    aggregation = _aggregation_context()
    scores = {name: np.zeros(4) for name in (*registry.scorers, *registry.diagnostics)}
    scores["f03_curg_hybrid_c"] = np.array([.2, .4, .6, .8])
    contexts = ContextMatrixResult(aggregation.order_id, ORDER_CONTEXT_IDS_V2, np.full((4, 28), .5), np.ones((4, 28), bool), {})
    state_values, state_coverage = np.zeros(12), np.ones(12, bool)
    state_values[0] = -.5
    state_coverage[1] = False
    states = WindowStateResult(WINDOW_STATE_IDS_V2, state_values, state_coverage, {})
    purposes = {f"{name}__side_{side}": .1 for name in registry.purposes for side in registry.projections}
    purposes[f"{registry.purposes[-2]}__side_buy"] = np.nan
    result = build_formal_proxy_bank(registry=registry, aggregation_context=aggregation, scorer_scores=scores,
        order_contexts=contexts, window_states=states, purpose_values=purposes)
    suffix = f"__den_all_orders__{registry.factor_window_token}"
    assert len(result.factor_values) == 288
    assert result.factor_values[f"{registry.consensus_factor_ids[0]}__side_buy{suffix}"] == pytest.approx(.2)
    assert result.factor_values[f"{registry.window_state_factor_ids[0]}__side_buy{suffix}"] == pytest.approx(-.1)
    assert np.isnan(result.factor_values[f"{registry.window_state_factor_ids[1]}__side_sell{suffix}"])
    assert np.isnan(result.factor_values[f"{registry.purpose_factor_ids[-2]}__side_buy{suffix}"])
