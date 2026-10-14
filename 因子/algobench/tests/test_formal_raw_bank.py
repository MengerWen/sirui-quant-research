from pathlib import Path

import numpy as np
import pytest

from algobench.formal_consensus import FORMAL_SCORER_MEMBER_ORDER
from algobench.formal_proxy_bank import build_mechanism_evidence
from algobench.formal_preregister_loader import load_count_proxy_registry


def test_registry_parse_reuses_content_without_mutating_cached_documents(tmp_path, monkeypatch):
    import yaml
    import algobench.formal_preregister_loader as loader
    root = Path(__file__).resolve().parents[3]
    registry = root / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"
    expected = loader.load_preregister_document(registry)
    loader._parsed_yaml.cache_clear()
    with monkeypatch.context() as context:
        context.setattr(loader, "_parsed_yaml", yaml.safe_load)
        reference = loader.load_preregister_document(registry)
    assert expected == reference
    first = loader.load_preregister_document(registry)
    first["records"].clear()
    assert loader.load_preregister_document(registry) == reference
    assert loader._parsed_yaml.cache_info().hits > 0
    changed = tmp_path / "registry.yaml"
    changed.write_text("value: 1\n", encoding="utf-8")
    assert loader.load_preregister_document(changed) == {"value": 1}
    changed.write_text("value: 2\n", encoding="utf-8")
    assert loader.load_preregister_document(changed) == {"value": 2}
    changed.write_text("value: !!python/object/apply:os.system ['invalid']\n", encoding="utf-8")
    with pytest.raises(yaml.constructor.ConstructorError):
        loader.load_preregister_document(changed)


def test_parameter_document_preserves_safe_yaml_types_aliases_and_fresh_content(tmp_path):
    import yaml
    from algobench.formal_preregister_loader import load_yaml_document
    source = tmp_path / "parameters.yaml"
    content = """scales: &scales
  time: 0.12345678901234567
  tiny: 1.0e-100
  order_id: 9007199254740993
  date: 2025-11-18
  missing: null
copy: *scales
base_registry: untouched.yaml
"""
    source.write_text(content, encoding="utf-8")
    expected = yaml.safe_load(content)
    actual = load_yaml_document(source)
    assert actual == expected
    assert actual["copy"] is actual["scales"]
    assert type(actual["scales"]["order_id"]) is int
    assert actual["scales"]["tiny"].hex() == expected["scales"]["tiny"].hex()
    actual["scales"]["time"] = 7.
    assert load_yaml_document(source) == expected
    source.write_text("scale: 2.0\n", encoding="utf-8")
    assert load_yaml_document(source) == {"scale": 2.}
    source.write_text("!!python/object/apply:os.system ['invalid']\n", encoding="utf-8")
    with pytest.raises(yaml.constructor.ConstructorError):
        load_yaml_document(source)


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


def test_retreat_profile_reuses_materialized_matching_workspace(monkeypatch):
    from types import SimpleNamespace
    import pandas as pd
    from algobench.formal_engine import FormalFactorEngine, ScoreParameters
    from algobench.formal_scoring_workspace import ScoringWorkspace, pair_score_key, matching_cache_key
    from algobench import formal_scorers
    parameters = ScoreParameters(theta_wall_seconds=1., theta_events=1.,
        matching="match_local_best", c_price=1., c_quantity_reduction=1.)
    specification = SimpleNamespace(specification_id="f10", parameters={}, scale=None,
        sequence=None, matching=None, calibration=None, logic=None)
    engine = SimpleNamespace(specifications=[specification], _count_proxy_alias_by_specification={"f10":"f10_repost_both_c"})
    monkeypatch.setattr(ScoreParameters, "from_mapping", lambda *args, **kwargs: parameters)
    timestamp = pd.Timestamp("2026-04-22 09:30:01")
    artifacts = SimpleNamespace(pair_candidates=SimpleNamespace(_pair_scoring_mode="store"),
        lifecycle=pd.DataFrame(dict(order_id=[1], first_cancel_ts=[timestamp])))
    matched = pd.DataFrame(dict(cancel_order_id=[1], cancel_seq=[10], cancel_ts=[timestamp],
        replacement_order_id=[2], replacement_submit_seq=[9],
        replacement_submit_ts=[timestamp-pd.Timedelta(milliseconds=100)],
        directed_price_change_ticks=[-2.], cancel_remaining_before=[100.], replacement_submit_qty=[100.]))
    key = matching_cache_key(pair_score_key(parameters, quantity_component="best_of_cancelled_or_residual", include_price=True),
        matching="match_local_best", transform_identity=("identity",))
    workspace = ScoringWorkspace()
    workspace.store("matching", key, matched)
    def forbidden(*args, **kwargs):
        raise AssertionError("shared matching must not enumerate candidates again")
    monkeypatch.setattr(formal_scorers, "_iter_scored_pair_edges", forbidden)
    with workspace.activate():
        profile = FormalFactorEngine._count_proxy_retreat_profile(engine, artifacts)
    assert profile.scores.loc[1] == pytest.approx(1-np.exp(-2))
    assert profile.action_timestamps.loc[1] == timestamp-pd.Timedelta(milliseconds=100)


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
