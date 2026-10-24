import numpy as np
import pandas as pd
import pytest

from algobench.formal_contexts import build_window_state_vector, build_order_context_matrix
from algobench.formal_window_state_comparison import build_state_version_evidence, state_version_rows
from test_formal_window_contexts import _window_inputs
from test_formal_window_states_v2 import full_path, calculate
from test_formal_contexts import _order_inputs


def test_selected_historical_states_reuse_exact_formulas_and_skip_unrequested_moment(monkeypatch):
    import algobench.formal_contexts as module
    lifecycle, events, impacts, contexts = _window_inputs()
    expected = build_window_state_vector(lifecycle, events, contexts, market_impacts=impacts)
    def unexpected(*args, **kwargs):
        raise AssertionError("unrequested skew was computed")
    monkeypatch.setattr(module, "skew", unexpected)
    actual = build_window_state_vector(lifecycle, events, contexts, market_impacts=impacts, state_ids=expected.ids[1:])
    np.testing.assert_array_equal(actual.values, expected.values[1:])
    np.testing.assert_array_equal(actual.coverage, expected.coverage[1:])
    assert set(actual.telemetry["coverage_by_state"]) == set(expected.ids[1:])


def test_reference_spread_and_thinness_contexts_are_identical_under_frozen_v2_scales():
    lifecycle, prestate, events, _ = _order_inputs()
    old = build_order_context_matrix(lifecycle, prestate, events)
    new = build_order_context_matrix(lifecycle, prestate, events, depth_scale=900.,
        marketability_scale_ticks=2.8853900817779268, book_decay_ticks=4.328085122666891)
    for token in ("x01", "x03"):
        a = next(i for i, name in enumerate(old.ids) if name.startswith(token))
        b = next(i for i, name in enumerate(new.ids) if name.startswith(token))
        np.testing.assert_array_equal(old.values[:, a], new.values[:, b])
        np.testing.assert_array_equal(old.coverage[:, a], new.coverage[:, b])


def test_state_version_evidence_preserves_missingness_and_shared_side_attention():
    lifecycle, _, _, contexts = _window_inputs()
    events = full_path()
    events["microprice_tick_pre"] = events.best_bid_tick_pre + 1.
    events["spread_ticks_pre"] = 2.
    lifecycle["submit_ts"] = events.ts.iloc[0]
    evidence = build_state_version_evidence(lifecycle, events, contexts, calculate(events), dict(buy=.2, sell=.3))
    rows = pd.DataFrame(state_version_rows(evidence, date="2026-04-22", code="000001"))
    assert len(rows) == 69 and not rows.token.eq("z01").any()
    assert not rows.loc[rows.token.eq("z05b"), "version"].eq("reference").any()
    assert rows.loc[~rows.observed, "value"].isna().all()
    for (_, _), group in rows.loc[rows.observed].groupby(["version", "token"]):
        values = group.set_index("projection").value
        assert values.buy == values.raw * .2
        assert values.sell == values.raw * .3
    evidence["states"][0]["value"] = .9
    with pytest.raises(ValueError, match="identity"):
        state_version_rows(evidence, date="2026-04-22", code="000001")


def test_current_state_comparison_requires_exact_formal_projections():
    from pathlib import Path
    from algobench.formal_preregister_loader import load_count_proxy_registry
    from algobench.formal_window_state_comparison import verify_current_state_projections
    from test_formal_raw_bank_diagnostics import example
    source = example()
    stock = source["stock_proxy_bank_telemetry"][0]
    registry = load_count_proxy_registry(Path(__file__).resolve().parents[3]/"PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml")
    row = dict(date=source["date"], code=stock["code"])
    for factor in registry.window_state_factor_ids:
        for side, attention in (("buy", .2), ("sell", .3)):
            row[f"{factor}__side_{side}__den_all_orders__win_0930_0935"] = .5 * attention
    panel = pd.DataFrame([row])
    assert verify_current_state_projections(panel, [stock], registry)["compared_projections"] == 24
    panel.iloc[0, 2] = np.nextafter(panel.iloc[0, 2], 1.)
    with pytest.raises(ValueError, match="differs"):
        verify_current_state_projections(panel, [stock], registry)


def test_corrected344_state_evidence_requires_complete_frozen_scope():
    from pathlib import Path
    from algobench.formal_preregister_loader import load_count_proxy_registry
    from algobench.formal_feature_scope import scoped_registry
    from algobench.formal_model328_manifest import load_feature_manifest
    from algobench.formal_window_state_comparison import verify_current_state_projections
    from algobench.formal_exactness import identities_sha256
    from test_formal_raw_bank_diagnostics import example
    root = Path(__file__).resolve().parents[3]
    registry = scoped_registry(load_count_proxy_registry(
        root / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml", historical_registration=True),
        load_feature_manifest(root / "因子/algobench/configs/open5m_corrected_344_scope_v1.json"))
    source = example()
    stock = source["stock_proxy_bank_telemetry"][0]
    evidence = stock["window_state_comparison"]
    tokens = {name.partition('_')[0] for name in registry.window_states}
    evidence["states"] = [row for row in evidence["states"] if row["token"] in tokens]
    evidence["state_ids"] = list(registry.window_states)
    def seal():
        evidence["content_sha256"] = identities_sha256({k: v for k, v in evidence.items() if k != "content_sha256"})
    seal()
    row = dict(date=source["date"], code=stock["code"])
    for factor in registry.window_state_factor_ids:
        for side, attention in (("buy", .2), ("sell", .3)):
            row[f"{factor}__side_{side}__den_all_orders__win_0930_0935"] = .5 * attention
    panel = pd.DataFrame([row])
    assert verify_current_state_projections(panel, [stock], registry)["compared_projections"] == 2 * len(registry.window_states)
    evidence["state_ids"].pop()
    seal()
    with pytest.raises(ValueError, match="inventory"):
        verify_current_state_projections(panel, [stock], registry)
