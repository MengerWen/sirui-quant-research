from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from algobench.formal_structural_binding import validate_structural_binding, overlay_structural_scales, resolve_stock_structural_scales
from algobench.formal_structural_calibration import PARAMETER_GROUP_IDS


ROOT = Path(__file__).resolve().parents[3]


def _bundle():
    values = {
        "f16_priority_scales": {"c_queue": .2, "c_priceprio": 2},
        "f31_bottleneck_threshold": {"tau_hc": .2},
        "f40_matching_gates": {"episode_wall_seconds": 4, "episode_event_gate": 100, "search_wall_seconds": 3.11,
            "search_event_gate": 100, "price_upper_ticks": 4, "theta40_L": 2, "merge_rounds": 2},
        "lambda40": {"lambda40": .01}, "lambda42": {"lambda42": .01}, "lambda_RV": {"lambda_RV": .1},
        "p03_depletion_scale": {"theta_D_p03": 100},
        "f85_depth_scale": {"theta_D_f85_by_exchange_board_liquidity": {}, "stock_metadata": {},
            "group_depth_scales": {"global": {"global": 200}}},
        "z12_depth_scales": {"depth_scale_by_stock": {}, "group_depth_scales": {side: {"global": {"global": 100}} for side in ("bid", "ask")}},
    }
    bundle = {"calibration_status": "complete", "f40_staged_content_sha256": "a" * 64, "input_policy": {"labels_or_returns_read": False},
        "dates": ["2024-01-02"], "selected_date_count": 1, "parameter_groups": {key: {"values": value} for key, value in values.items()}}
    quality = {"global": {"global": {"eligible_stock_days": 10}}}
    bundle["parameter_groups"]["f85_depth_scale"]["sample_quality"] = {"groups": quality}
    bundle["parameter_groups"]["z12_depth_scales"]["sample_quality"] = {side: {"groups": quality} for side in ("bid", "ask")}
    assert set(values) == set(PARAMETER_GROUP_IDS)
    return bundle


def test_benchmark_binding_is_explicit_and_resolves_unseen_stocks():
    bundle = _bundle()
    with pytest.raises(ValueError, match="200"):
        validate_structural_binding(bundle)
    binding = validate_structural_binding(bundle, benchmark_only=True)
    values = resolve_stock_structural_scales(binding, "300999")
    assert values == {"depth_scale": 200., "bid_depth_scale": 100., "ask_depth_scale": 100., "lambda_rv": .1, "theta_p03": 100}
    changed = deepcopy(bundle)
    changed["parameter_groups"]["f40_matching_gates"]["values"]["merge_rounds"] = 0
    with pytest.raises(ValueError, match="completed matching"):
        validate_structural_binding(changed, benchmark_only=True)


def test_batch_stock_scales_preserve_dates_exchange_and_fallback_thresholds():
    from algobench.formal_structural_binding import (
        SSEStructuralCalibrationRequired, resolve_stock_scales_batch, validate_stock_scale_days)
    binding = {"bundle": _bundle()}
    depth = binding["bundle"]["parameter_groups"]["f85_depth_scale"]
    info = {"exchange": "XSHE", "board": "Main", "liquidity": "liquid"}
    depth["sample_quality"] = deepcopy(depth["sample_quality"])
    depth["values"]["stock_metadata_history"] = {"000001": [dict(date="2024-02-01", **info)]}
    depth["values"]["group_depth_scales"]["exchange_board"] = {"XSHE|Main": 111.25}
    depth["sample_quality"]["groups"]["exchange_board"] = {"XSHE|Main": {"eligible_stock_days": 49}}
    depth["values"]["theta_D_f85_by_exchange_board_liquidity"]["XSHE|Main|liquid"] = {"theta_D_f85": 12.5}
    binding["additional_stock_metadata"] = {"000002": [dict(date="2024-03-01", **info)]}
    requests = [(1, "2024-01-31"), (1, "2024-02-01"), (2, "2024-03-01"), ("300000", None)]
    for n in (49, 50):
        depth["sample_quality"]["groups"]["exchange_board"]["XSHE|Main"]["eligible_stock_days"] = n
        expected = [resolve_stock_structural_scales(binding, code, date=day) for code, day in requests]
        assert resolve_stock_scales_batch(binding, requests) == expected
        assert validate_stock_scale_days(binding, {"2024-02-01": [1, 2, "300000"]}) == 3
    with pytest.raises(SSEStructuralCalibrationRequired):
        resolve_stock_scales_batch(binding, [("600000", "2024-02-01")])
    binding["additional_stock_metadata"]["000001"] = []
    with pytest.raises(ValueError):
        resolve_stock_scales_batch(binding, [(1, "2024-02-01")])


def test_runtime_file_binds_both_calibrations_and_execution_gate(tmp_path):
    import json
    import pandas as pd
    from algobench.formal_structural_binding import build_runtime_parameters, validate_runtime_parameters, structural_content_hash, KERNEL_FIELDS, KERNEL_SCHEMA
    from algobench.formal_engine import PreregisterCatalog, load_frozen_gate_bundle
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    window = load_formal_evaluation_specs(ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml").factor_windows["open5m_v1"]
    kernel = {"schema_version": KERNEL_SCHEMA, "dates": [*pd.bdate_range("2024-01-02", periods=600).strftime("%Y-%m-%d"), "2026-06-30"],
        "scales": {name: {"theta": 2.} for name in KERNEL_FIELDS}, "estimator": {"p": 1},
        "candidate_policy": {"pair_candidate_window_nanoseconds": 3_110_000_000}, "input_manifest_hash": "a" * 64}
    kernel["bundle_sha256"] = structural_content_hash(kernel)
    document = build_runtime_parameters(kernel, _bundle(), window_spec=window, source_files={}, benchmark_only=True)
    path = tmp_path / "runtime_parameters.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    gate = load_frozen_gate_bundle(path, window_spec=window).gate
    assert gate.pair_horizon_seconds == gate.response_lookback_seconds == 3.11
    catalog = PreregisterCatalog.from_path(ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml", frozen_parameters_path=path, window_spec=window)
    assert catalog._document["open5m_structural_parameters"]["benchmark_only"] is True
    altered = deepcopy(document)
    altered["parameters"]["theta_wall_seconds"] = 3.
    altered["bundle_content_sha256"] = structural_content_hash({k: v for k, v in altered.items() if k != "bundle_content_sha256"})
    with pytest.raises(ValueError, match="scales differ"):
        validate_runtime_parameters(altered, window_spec=window)
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    from build_open5m_runtime_parameters import main as build_runtime
    kernel_path = tmp_path / "kernel.json"
    kernel_path.write_text(json.dumps(kernel), encoding="utf-8")
    (tmp_path / "benchmark_calibration_bundle.json").write_text(json.dumps(_bundle()), encoding="utf-8")
    output = tmp_path / "ready_parameters.json"
    assert build_runtime(["--kernel-bundle", str(kernel_path), "--structural-root", str(tmp_path), "--output", str(output), "--benchmark-only"]) == 0
    assert output.is_file() and not output.with_name(output.name + ".pending").exists()
    assert json.loads((tmp_path / "parameter_conformance.json").read_text())["passed"] is True


def test_full_raw_bank_runs_with_frozen_structural_binding(tmp_path, monkeypatch):
    from test_formal_engine import _synthetic_events
    from algobench.formal_engine import FormalFactorEngine, EngineConfig, PreregisterCatalog
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_preregister_loader import load_count_proxy_registry
    from algobench.formal_scorers import build_formal_scorer_registry

    path = ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    for values in doc["parameter_sets"].values():
        for key, value in list(values.items()):
            if value == "pending_calibration":
                values[key] = 1.0
        values.update({"theta_wall_seconds": 2., "theta_events": 100., "theta_qty": 1., "theta_price": 1.,
            "theta_bbo_ticks": 1., "theta_marketability_ticks": 1., "c_depth_consumption": 1., "c_quantity_reduction": 1.,
            "c_level_span": 1., "c_queue_improvement": 1., "theta_incident_strength": 1., "theta_chain_length": 1.,
            "c_marketability_gain": 1., "c_state_response_ratio": 1., "c_z": 1.})
    doc = overlay_structural_scales(doc, validate_structural_binding(_bundle(), benchmark_only=True))
    registry = load_count_proxy_registry(path)
    window = load_formal_evaluation_specs(ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml").factor_windows["open5m_v1"]
    engine = FormalFactorEngine(catalog=PreregisterCatalog.from_document(doc, count_proxy_registry=registry),
        scorer_registry=build_formal_scorer_registry(), config=EngineConfig(phase="score", window_spec=window,
            pair_scoring_mode="stream", event_replay_mode="fused", response_execution_mode="optimized", pair_candidate_window_seconds=3.11, response_lookback_seconds=3.11))
    from algobench.historical_baselines import load_hist_baseline_bundle
    from algobench.formal_panel import _engine_historical_baseline_kinds
    assert _engine_historical_baseline_kinds(engine) == ()
    baselines = load_hist_baseline_bundle(tmp_path, date="2024-01-02", code="000001",
        window_spec=window, required_kinds=_engine_historical_baseline_kinds(engine))
    assert baselines == {}
    import algobench.formal_structural_calibration as structural
    original = structural.build_f16_priority_primitives
    calls = []
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(structural, "build_f16_priority_primitives", counted)
    result = engine.run_stock_day(_synthetic_events(), historical_baselines=baselines)
    assert len(calls) == 1
    assert len(engine.formal_columns) == 288
    assert set(engine.formal_columns).issubset(result.row)
    assert result.telemetry
    durations = result.proxy_bank_telemetry["scorer_execution_seconds"]
    assert set(durations) == {item.specification_id for item in result.telemetry}
    assert all(value >= 0 for value in durations.values())
    assert sum(durations.values()) == pytest.approx(result.phase_seconds["scorer_total"])
    f40_phases = result.proxy_bank_telemetry["f40_matching"][0]["phase_seconds"]
    assert all(value >= 0 for value in f40_phases.values())
    assert sum(f40_phases.values()) <= durations["f40_default_v2"]
    audit_phases = result.proxy_bank_telemetry["audit_phase_seconds"]
    assert "response_winner_audit" in audit_phases
    assert all(value >= 0 for value in audit_phases.values())
    assert sum(audit_phases.values()) <= result.phase_seconds["aggregation_total"]
    assert all(item.status == "computed" for item in result.telemetry), [(item.base_logic, item.status, item.reason) for item in result.telemetry if item.status != "computed"]
    from algobench.formal_panel import _write_count_proxy_factor_blocks
    manifest = _write_count_proxy_factor_blocks(root=tmp_path, day=str(result.row["date"].iloc[0]), engine=engine,
        window_spec=window, panel=result.row, formal_columns=engine.formal_columns,
        stock_telemetry=[result.proxy_bank_telemetry])
    assert manifest.is_file()
