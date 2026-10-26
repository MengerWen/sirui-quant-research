import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import yaml

from algobench import formal_structural_calibration as collector
from algobench.formal_calibration_scope import (
    T1_STRUCTURAL_GROUPS, T1_STRUCTURAL_RUN_SCHEMA, configured_parameter_groups, corrected344_scope_identity,
)
from algobench.formal_real_data_calibration import StructuralCalibrationConsumer

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))


def config(version=8):
    return yaml.safe_load((ROOT / f"因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v{version}.yaml").read_text(encoding="utf-8"))


def test_v8_changes_only_the_authorized_groups_scope_schema_and_t1_binding():
    old, new = config(7), config()
    before, after = old.pop("structural_calibration"), new.pop("structural_calibration")
    assert old == new
    assert {name for name in set(before) | set(after) if before.get(name) != after.get(name)} == {
        "schema_version", "parameter_groups", "feature_scope_identity", "special_lane_similarity_contract"}
    assert after["schema_version"] == T1_STRUCTURAL_RUN_SCHEMA
    assert configured_parameter_groups(config()) == T1_STRUCTURAL_GROUPS
    assert corrected344_scope_identity(config())["content_sha256"] == "6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784"
    import run_open5m_real_data_calibration as runner
    assert runner.uses_f40_sources(config(7))
    assert not runner.uses_f40_sources(config())
    assert runner.uses_f40_sources({"structural_calibration": {"f40_staged_calibration": True}})


@pytest.mark.parametrize("fault", ["groups", "schema", "scope", "contract"])
def test_t1_configuration_rejects_inconsistent_scientific_identity(fault):
    cfg = config()
    section = cfg["structural_calibration"]
    if fault == "groups":
        section["parameter_groups"].append("lambda_RV")
    elif fault == "schema":
        section["schema_version"] = "open5m-structural-calibration-corrected-344-run-v1"
    elif fault == "scope":
        section["feature_scope_identity"] = config(7)["structural_calibration"]["feature_scope_identity"]
    else:
        section.pop("special_lane_similarity_contract")
    with pytest.raises(ValueError):
        configured_parameter_groups(cfg)
        corrected344_scope_identity(cfg)


def test_two_group_collection_preserves_supports_and_skips_inactive_computation(monkeypatch):
    replay = SimpleNamespace(lifecycle=pd.DataFrame(), event_prestate=pd.DataFrame({"event_leg": ["cancel"]}),
        order_prestate=pd.DataFrame(), pair_candidates=SimpleNamespace(_pair_reduction_result=SimpleNamespace(
            bbo_results={"own": SimpleNamespace(best_positive=np.array([.2, .4]))})))
    def edges(*args, **kwargs):
        assert not kwargs.get("residual_no_price"), "inactive f16 edge reduction executed"
        return pd.DataFrame()
    monkeypatch.setattr(collector, "_scored_local_best_edges", edges)
    monkeypatch.setattr(collector, "simple_path_bottlenecks", lambda *args: np.array([.3, .6]))
    def inactive(*args, **kwargs):
        raise AssertionError("inactive structural collector executed")
    for name in ("f16_priority_raw_observations", "p03_depletions", "two_sided_best_depth", "complete_v32",
                 "build_f40_trade_episodes", "build_f40_candidates"):
        monkeypatch.setattr(collector, name, inactive)
    result = collector.collect_structural_calibration_observations(pd.DataFrame(), replay,
        collector.StockMetadata("XSHE", "Main", "global"), active_groups=T1_STRUCTURAL_GROUPS)
    assert set(result.supports) == {"f31.bottleneck_quality", "lambda42.best_R"}
    np.testing.assert_array_equal(result.supports["f31.bottleneck_quality"].values, [.3, .6])
    np.testing.assert_array_equal(result.supports["lambda42.best_R"].values, [.2, .4])
    assert not result.grouped_supports


def test_t1_consumer_requires_v8_config_and_binds_actual_scope():
    with pytest.raises(ValueError, match="explicit v8"):
        StructuralCalibrationConsumer(cfg=None, window_spec=None, metadata_by_code={}, active_groups=T1_STRUCTURAL_GROUPS)
    cfg = config()
    consumer = StructuralCalibrationConsumer(cfg=SimpleNamespace(raw=cfg), window_spec=None,
        metadata_by_code={}, active_groups=T1_STRUCTURAL_GROUPS)
    assert dict(consumer.scope_identity_items) == corrected344_scope_identity(cfg)


@pytest.mark.parametrize("version", [None, 7, 8])
def test_stock_consumer_builds_market_impacts_for_active_p03(version, monkeypatch):
    from dataclasses import dataclass, field
    from algobench import data, event_windows, formal_engine, formal_impacts, formal_panel
    from algobench import formal_real_data_calibration as worker
    from snapshot.replay import inputs

    @dataclass
    class Artifacts:
        event_prestate: pd.DataFrame = field(default_factory=pd.DataFrame)
        market_impacts: pd.DataFrame = field(default_factory=pd.DataFrame)

    class Collected(Exception):
        pass

    calls = []
    impacts = pd.DataFrame({"depletion": [3.]})
    monkeypatch.setattr(data, "build_event_stream_from_tables", lambda *a: pd.DataFrame())
    monkeypatch.setattr(event_windows, "canonicalize_event_block", lambda *a, **k: None)
    monkeypatch.setattr(event_windows, "attach_numeric_events", lambda *a: None)
    monkeypatch.setattr(inputs, "replay_plan_for_input", lambda *a, **k: object())
    monkeypatch.setattr(formal_panel, "assert_szse_codes", lambda *a, **k: None)
    monkeypatch.setattr(formal_panel, "assert_szse_extracted_frame", lambda *a, **k: None)
    monkeypatch.setattr(worker, "_structural_pair_reducer_sink", lambda *a, **k: None)
    monkeypatch.setattr(formal_engine, "build_shared_artifacts", lambda *a, **k: Artifacts())
    def build_impacts(*args, **kwargs):
        calls.append(kwargs)
        return impacts
    def collect(events, artifacts, *args, **kwargs):
        assert artifacts.market_impacts.empty == (version == 8)
        if version != 8:
            pd.testing.assert_frame_equal(artifacts.market_impacts, impacts)
        raise Collected
    monkeypatch.setattr(formal_impacts, "build_market_impacts", build_impacts)
    monkeypatch.setattr(worker, "collect_structural_calibration_observations", collect)
    cfg = config(version or 7)
    groups = configured_parameter_groups(cfg) if version is not None else None
    consumer = StructuralCalibrationConsumer(cfg=SimpleNamespace(raw=cfg), window_spec=None,
        metadata_by_code={}, active_groups=groups)
    item = SimpleNamespace(date="2026-03-19", code="000001", order=pd.DataFrame(),
        trade=pd.DataFrame(), cancel=pd.DataFrame())
    if version is None:
        from algobench.szse_replay import ReplayPlan
        monkeypatch.setattr(ReplayPlan, "from_events", lambda *a, **k: object())
        monkeypatch.setattr(event_windows, "attach_numeric_events", lambda *a: SimpleNamespace(frame=pd.DataFrame()))
    with pytest.raises(Collected):
        consumer._consume(item)
    assert len(calls) == (0 if version == 8 else 1)
    assert all(call["liquidity_only"] for call in calls)


def test_two_group_bundle_reuses_exact_quantile_factories(tmp_path):
    from test_open5m_selected_date_calibration import _publish_day, _load, BUILDER_PATH
    import run_open5m_real_data_calibration as runner
    from algobench.formal_calibration_lineage import scientific_code_identity
    from algobench.replay_options import DEFAULT_REPLAY_OPTIONS as options
    root, day = tmp_path / "output", "2024-10-08"
    row = _publish_day(root, day, .4, "e" * 64)
    pack = runner._read_day_pack_arrow(Path(row["path"]), materialize=True)
    names = {"f31.bottleneck_quality", "lambda42.best_R"}
    for name in ("supports", "coverage"):
        pack[name] = {key: value for key, value in pack[name].items() if key in names}
    pack.update(parameter_groups=list(T1_STRUCTURAL_GROUPS), active_parameter_groups=list(T1_STRUCTURAL_GROUPS),
        grouped_supports={}, stock_supports={}, kernel_source={"sha256": "a" * 64},
        calibration_lineage=dict(schema_version="corrected-344-worker-lineage-v1",
            feature_scope_identity=corrected344_scope_identity(config()), replay_options=options.metadata(),
            resolved_replay_options=options.resolve(is_sse=False).metadata(), trade_price_source="execution-v1",
            evidence_window="[09:30:00,09:35:00)", scientific_code_sha256=scientific_code_identity()["content_sha256"],
            worker_count=1, observed_worker_count=1, no_evidence_codes=[], worker_lineage_sha256="a" * 64,
            worker_codes_sha256="b" * 64, active_groups=list(T1_STRUCTURAL_GROUPS)))
    paths = runner.commit_day_pack(pack, output_root=root, scratch_root=tmp_path / "scratch-two")
    row.update(sha256=hashlib.sha256(paths.pack_path.read_bytes()).hexdigest())
    (root / "daily_supports/manifest.json").write_text(json.dumps({"dates": [day], "files": [row]}), encoding="utf-8")
    summary = json.loads(Path(row["input_receipt_path"]).read_text())
    summary["dates"] = [day]
    (root / "run_summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (root / "business_correctness.json").write_text(json.dumps({"passed": True}), encoding="utf-8")
    builder = _load(BUILDER_PATH, "two_group_result")
    bundle, acceptance = builder.build_selected_date_bundle(output_root=root, expected_dates=[day],
        expected_revision="a" * 40, expected_dates_sha256="single_day_benchmark_not_formal_200_date_calibration",
        benchmark_only=True, active_groups=T1_STRUCTURAL_GROUPS, structural_only=True)
    assert acceptance["passed"]
    assert bundle["schema_version"] == "open5m-structural-calibration-t1-bundle-v1"
    assert tuple(bundle["parameter_groups"]) == T1_STRUCTURAL_GROUPS
    assert bundle["parameter_groups"]["f31_bottleneck_threshold"]["values"]["tau_hc"] == .4
    assert bundle["parameter_groups"]["lambda42"]["values"]["lambda42"] == .4
