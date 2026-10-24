import json
from pathlib import Path

import numpy as np
import pytest
import yaml

from algobench.formal_feature_scope import dependency_inventory, scoped_registry
from algobench.formal_model328_manifest import OLD_REGISTRY, load_feature_manifest, source_columns
from algobench.formal_preregister_loader import load_count_proxy_registry

ROOT = OLD_REGISTRY.parent.parent
MANIFEST = ROOT / "因子/algobench/configs/szse_model328_feature_manifest_v1.json"


def test_stock_scope_transfer_preserves_full_definition_without_repeated_payload():
    import pickle
    from algobench.formal_exactness import identities_sha256
    from algobench.formal_feature_scope import feature_scope_for_transfer, restore_feature_scope_transfer
    scope = dependency_inventory(load_count_proxy_registry(OLD_REGISTRY, historical_registration=True), load_feature_manifest(MANIFEST))
    digest = identities_sha256(scope)
    original = dict(feature_scope=scope, accepted_orders=31)
    compact = feature_scope_for_transfer(original, scope=scope, scope_sha256=digest)
    assert len(pickle.dumps(compact)) < len(pickle.dumps(original)) / 100
    restored = restore_feature_scope_transfer(pickle.loads(pickle.dumps(compact)), scope=scope, scope_sha256=digest)
    assert identities_sha256(restored) == identities_sha256(original)
    assert original["feature_scope"] is scope and "feature_scope_reference" not in original
    for broken in ({**compact, "feature_scope_reference": "wrong"}, {**compact, "feature_scope": scope}):
        with pytest.raises(ValueError, match="reference differs"):
            restore_feature_scope_transfer(broken, scope=scope, scope_sha256=digest)
    with pytest.raises(ValueError, match="reference differs"):
        restore_feature_scope_transfer(compact, scope=None, scope_sha256=None)
    with pytest.raises(ValueError, match="frozen engine"):
        feature_scope_for_transfer(original, scope=dict(scope), scope_sha256=digest)
    legacy = dict(accepted_orders=3)
    assert feature_scope_for_transfer(legacy, scope=None, scope_sha256=None) == legacy
    assert restore_feature_scope_transfer(legacy, scope=None, scope_sha256=None) == legacy


def test_output_dependencies_preserve_shared_scientific_contract():
    registry = load_count_proxy_registry(OLD_REGISTRY, historical_registration=True)
    manifest = load_feature_manifest(MANIFEST)
    dependency = dependency_inventory(registry, manifest)
    selected = scoped_registry(registry, manifest)
    assert selected.factor_ids == source_columns(manifest, "old")
    assert selected.scorers == registry.scorers
    assert selected.source_records == registry.source_records
    assert selected.diagnostic_source_records == registry.diagnostic_source_records
    assert selected.contexts == registry.contexts
    assert selected.consensus == registry.consensus
    assert selected.registry_hash != registry.registry_hash
    assert len(dependency["skipped_window_states"]) == 9
    assert dependency["skipped_purposes"] == ["p32_high_algo_illiquid", "p33_low_algo_illiquid"]
    assert selected.window_states == ("z06_trade_price_concentration", "z07_trade_direction_price_change_alignment", "z11_time_weighted_spread_wide")


def test_catalog_entry_applies_manifest_to_actual_registry():
    from algobench.formal_engine import PreregisterCatalog
    catalog = PreregisterCatalog.from_path(OLD_REGISTRY, frozen_parameters_path=None, feature_manifest_path=MANIFEST)
    assert catalog.count_proxy_registry.factor_ids == source_columns(load_feature_manifest(MANIFEST), "old")
    assert catalog._document["feature_scope"]["structural_parameter_group_count"] == 9


@pytest.mark.parametrize("sparse", [False, True])
def test_selected_states_equal_reference_and_skip_unused_work(monkeypatch, sparse):
    from test_formal_window_states_v2 import full_path
    from algobench import formal_window_states_v2 as states
    frame = full_path(100 + np.cumsum(np.tile([-1., 1.], 150)))
    if sparse:
        frame = frame.iloc[:20]
    options = dict(lambda_rv=.1, bid_depth_scale=1000., ask_depth_scale=1000., raw_units_per_tick=1.)
    reference = states.build_window_states_v2(frame, **options)
    registry = scoped_registry(load_count_proxy_registry(OLD_REGISTRY, historical_registration=True), load_feature_manifest(MANIFEST))
    def forbidden(*args, **kwargs):
        raise AssertionError("excluded window-state computation was called")
    monkeypatch.setattr(states, "kurtosis", forbidden)
    monkeypatch.setattr(states.np.lib.stride_tricks, "sliding_window_view", forbidden)
    selected = states.build_window_states_v2(frame, state_ids=registry.window_states, **options)
    positions = [reference.ids.index(name) for name in selected.ids]
    np.testing.assert_array_equal(selected.values, reference.values[positions])
    np.testing.assert_array_equal(selected.coverage, reference.coverage[positions])
    assert len(selected.telemetry["skipped_state_ids"]) == 9


def test_actual_engine_retained_values_and_order_audits_equal_reference(tmp_path):
    from test_formal_engine import _synthetic_events
    from test_formal_structural_binding import _bundle
    from algobench.formal_structural_binding import overlay_structural_scales, validate_structural_binding
    from algobench.formal_engine import FormalFactorEngine, EngineConfig, PreregisterCatalog
    from algobench.formal_scorers import build_formal_scorer_registry
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_exactness import identities_sha256
    from algobench.formal_window_state_comparison import state_version_rows
    document = yaml.safe_load(OLD_REGISTRY.read_text(encoding="utf-8"))
    for values in document["parameter_sets"].values():
        for key, value in list(values.items()):
            if value == "pending_calibration":
                values[key] = 1.0
        values.update(theta_wall_seconds=2., theta_events=100., theta_qty=1., theta_price=1.,
            theta_bbo_ticks=1., theta_marketability_ticks=1., c_depth_consumption=1.,
            c_quantity_reduction=1., c_level_span=1., c_queue_improvement=1.,
            theta_incident_strength=1., theta_chain_length=1., c_marketability_gain=1.,
            c_state_response_ratio=1., c_z=1.)
    document = overlay_structural_scales(document, validate_structural_binding(_bundle(), benchmark_only=True))
    registry = load_count_proxy_registry(OLD_REGISTRY, historical_registration=True)
    manifest = load_feature_manifest(MANIFEST)
    window = load_formal_evaluation_specs(ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml").factor_windows["open5m_v1"]
    config = EngineConfig(phase="score", window_spec=window, pair_scoring_mode="stream",
        event_replay_mode="fused", response_execution_mode="optimized", pair_candidate_window_seconds=3.11,
        response_lookback_seconds=3.11)
    def engine(reg):
        return FormalFactorEngine(catalog=PreregisterCatalog.from_document(document, count_proxy_registry=reg),
            scorer_registry=build_formal_scorer_registry(), config=config)
    reference = engine(registry).run_stock_day(_synthetic_events(), historical_baselines={})
    selected_engine = engine(scoped_registry(registry, manifest))
    selected = selected_engine.run_stock_day(_synthetic_events(), historical_baselines={})
    columns = list(source_columns(manifest, "old"))
    assert selected_engine.formal_columns == tuple(columns)
    np.testing.assert_array_equal(selected.row[columns].to_numpy(float), reference.row[columns].to_numpy(float))
    assert identities_sha256(selected.proxy_bank_telemetry["mechanism_audit"]) == identities_sha256(reference.proxy_bank_telemetry["mechanism_audit"])
    assert [x.base_logic for x in selected.telemetry] == [x.base_logic for x in reference.telemetry]
    assert all(x.status == "computed" for x in selected.telemetry)
    assert len(state_version_rows(selected.proxy_bank_telemetry["window_state_comparison"], date="2024-01-02", code="000001")) == 18
    from algobench.formal_panel import _write_count_proxy_factor_blocks
    block = _write_count_proxy_factor_blocks(root=tmp_path, day="2024-01-02", engine=selected_engine,
        window_spec=window, panel=selected.row, formal_columns=selected_engine.formal_columns,
        stock_telemetry=[selected.proxy_bank_telemetry])
    assert block.is_file()
