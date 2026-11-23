from types import SimpleNamespace
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.formal_calibration_scope import CORRECTED344_GROUPS, PARAMETER_SUPPORTS
from algobench import formal_structural_calibration as collector


def test_structural_support_collection_uses_production_float64_scoring(monkeypatch):
    from algobench.formal_pair_native import current_pair_native_execution
    from algobench.formal_real_data_calibration import StructuralCalibrationConsumer
    consumer = StructuralCalibrationConsumer(cfg=None, window_spec=None, metadata_by_code={},
                                              pair_native_build="manifest.json")
    monkeypatch.setattr(StructuralCalibrationConsumer, "_consume", lambda self, item: current_pair_native_execution())
    before = current_pair_native_execution()
    active = consumer(object())
    assert active.production_algorithms and active.enabled
    assert not active.fused_stock and active.build_manifest == "manifest.json"
    assert current_pair_native_execution() == before


def test_fixed_interval_references_bind_the_601_day_kernel_and_each_f40_stage(tmp_path, monkeypatch):
    from algobench import formal_runtime_corrected344 as runtime
    refs = runtime.fixed_v7_stage_sources(tmp_path)
    dates = pd.bdate_range("2023-01-02", periods=601).strftime("%Y-%m-%d").tolist()
    documents = {runtime.FIXED_V7_KERNEL_SHA: {"dates": dates}, runtime.FIXED_V7_STAGES_SHA:
                 {"dates": dates, "content_sha256": runtime.FIXED_V7_STAGE_CONTENT}}
    monkeypatch.setattr(runtime, "validate_kernel_bundle", lambda _: None)
    monkeypatch.setattr(runtime, "validate_full_dates", lambda calendar: None)
    monkeypatch.setattr(runtime, "read_verified_parameter_source", lambda ref: documents[ref["sha256"]])
    assert runtime.read_fixed_v7_stages(refs, dates[:1]) is documents[runtime.FIXED_V7_STAGES_SHA]
    assert runtime.read_fixed_v7_stages(refs, dates[:3]) is documents[runtime.FIXED_V7_STAGES_SHA]
    for invalid in ([], dates[::2][:3], dates[:6], ["2099-01-01"]):
        with pytest.raises(ValueError, match="consecutive formal dates"):
            runtime.read_fixed_v7_stages(refs, invalid)
    with pytest.raises(ValueError, match="signed v7"):
        runtime.read_fixed_v7_stages({**refs, "stages": refs["kernel"]}, dates[:1])
    documents[runtime.FIXED_V7_STAGES_SHA]["content_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="F40 identity"):
        runtime.read_fixed_v7_stages(refs, dates[:1])


def test_eight_group_collection_retains_rv_without_calling_z12(monkeypatch):
    replay = SimpleNamespace(lifecycle=pd.DataFrame(),
        event_prestate=pd.DataFrame({"event_leg": ["cancel"]}), order_prestate=pd.DataFrame(),
        pair_candidates=SimpleNamespace(_pair_reduction_result=SimpleNamespace(
            bbo_results={"own": SimpleNamespace(best_positive=np.array([.2]))})))
    monkeypatch.setattr(collector, "_scored_local_best_edges", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(collector, "f16_priority_raw_observations", lambda *a: (np.array([.4]), np.array([2.]), None))
    monkeypatch.setattr(collector, "simple_path_bottlenecks", lambda *a: np.array([.5]))
    monkeypatch.setattr(collector, "p03_depletions", lambda *a, **k: np.array([20.]))
    monkeypatch.setattr(collector, "two_sided_best_depth", lambda *a: np.array([100.]))
    calls = []
    def rv(*a, **k):
        calls.append("rv")
        return np.array([.01, .02])
    def z12(*a, **k):
        raise AssertionError("inactive Z12 collector executed")
    monkeypatch.setattr(collector, "complete_v32", rv)
    monkeypatch.setattr(collector, "_causal_event_rows", z12)
    result = collector.collect_structural_calibration_observations(pd.DataFrame(), replay,
        collector.StockMetadata("XSHE", "Main", "global"), staged_f40=True, active_groups=CORRECTED344_GROUPS)
    assert calls == ["rv"]
    expected = {support for group in CORRECTED344_GROUPS for support in PARAMETER_SUPPORTS[group]}
    expected -= set(collector.F40_STAGED_SUPPORT_IDS)
    assert set(result.supports) == expected
    np.testing.assert_array_equal(result.supports["lambda_RV.v32"].values, [.01, .02])
    assert set(result.grouped_supports) == {"f85.two_sided_best_depth"}


def test_eight_group_selection_rejects_legacy_reuse_flags_before_collection():
    with pytest.raises(ValueError, match="active groups"):
        collector.collect_structural_calibration_observations(pd.DataFrame(), None,
            collector.StockMetadata("XSHE", "Main", "global"), active_groups=CORRECTED344_GROUPS,
            skip_r19_only_supports=True)


@pytest.fixture
def corrected_runtime(tmp_path):
    from test_formal_structural_binding import _bundle, ROOT
    from algobench.formal_calibration_scope import FULL_DATES_SHA256
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_runtime_corrected344 import build_runtime_parameters_corrected344, scope_identity, STRUCTURAL_SCHEMA
    from algobench.formal_structural_binding import KERNEL_SCHEMA, KERNEL_FIELDS, structural_content_hash
    from algobench.formal_parameter_contracts import PARAMETER_CONTRACTS, PARAMETER_EXECUTION_CONTRACT
    from algobench.replay_options import DEFAULT_REPLAY_OPTIONS
    from algobench.formal_calibration_lineage import scientific_code_identity
    science = scientific_code_identity()
    dates = (ROOT / "因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt").read_text(encoding="utf-8").splitlines()
    receipts = {day: dict(worker_lineage_sha256="a" * 64, evidence_stock_days=1, expected_stock_days=1,
                         no_evidence_codes=[], replay_options=DEFAULT_REPLAY_OPTIONS.metadata(),
                         resolved_replay_options=DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False).metadata(),
                         scientific_code_sha256=science["content_sha256"]) for day in dates}
    kernel = dict(schema_version=KERNEL_SCHEMA, dates=dates, scales={name: dict(theta=2.) for name in KERNEL_FIELDS},
        estimator=dict(levels=["stock_day", "date", "full_period"], positive_distance_only=True,
                       kernel="exp(-d/theta)", p=1, anchor_weight=.5),
        candidate_policy=dict(sequence="seq_both", sequence_pooling="shared", pair_candidate_window_nanoseconds=3_110_000_000,
                              pair_candidate_window_events=None, wall_boundary="inclusive", quantity_gate_fraction=.1, ordinary_price_hard_gate=False),
        input_manifest_hash="a" * 64, replay_options=DEFAULT_REPLAY_OPTIONS.metadata(),
        feature_scope_identity=scope_identity(), daily_replay_receipts=receipts, scientific_code=science,
        evaluation_kind="full_period_observational", input_policy=dict(labels_or_returns_read=False))
    kernel["bundle_sha256"] = structural_content_hash(kernel)
    kernel_path = tmp_path / "kernel.json"
    kernel_path.write_text(json.dumps(kernel), encoding="utf-8")
    structural = _bundle()
    structural["parameter_groups"].pop("z12_depth_scales")
    structural["parameter_groups"]["f40_matching_gates"]["values"]["merge_rounds"] = 1
    for group in structural["parameter_groups"].values():
        group.setdefault("sample_quality", {"eligible_observations": 2})
    structural.update(schema_version=STRUCTURAL_SCHEMA, dates=dates, selected_date_count=601,
        selected_dates_sha256=FULL_DATES_SHA256, active_parameter_groups=list(CORRECTED344_GROUPS),
        feature_scope_identity=scope_identity(), replay_options=DEFAULT_REPLAY_OPTIONS.metadata(),
        daily_replay_receipts=deepcopy(receipts), evaluation_kind="full_period_observational",
        scientific_code=science,
        parameter_contracts={name: PARAMETER_CONTRACTS[name] for name in CORRECTED344_GROUPS},
        execution_contract=PARAMETER_EXECUTION_CONTRACT, factor_bank_parameter_conformance=True,
        kernel_source=dict(sha256=hashlib.sha256(kernel_path.read_bytes()).hexdigest()),
        group_sources={name: dict(source="corrected_replay_full_period_estimate", dates=dates, dates_sha256=FULL_DATES_SHA256)
                       for name in CORRECTED344_GROUPS})
    structural_path = tmp_path / "structural.json"
    structural_path.write_text(json.dumps(structural), encoding="utf-8")
    sources = {name: dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())
               for name, path in (("kernel", kernel_path), ("structural", structural_path))}
    window = load_formal_evaluation_specs(ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml").factor_windows["open5m_v1"]
    return build_runtime_parameters_corrected344(kernel, structural, window_spec=window, source_files=sources), window


def test_interval_kernel_binds_only_its_verified_days(corrected_runtime, tmp_path):
    import run_open5m_real_data_calibration as daily
    from algobench.formal_runtime_corrected344 import BOUNDED_KERNEL_SCHEMA, validate_trial_dates
    from algobench.formal_structural_binding import structural_content_hash, validate_kernel_bundle

    kernel = deepcopy(corrected_runtime[0]["kernel_calibration"])
    calendar = kernel["dates"]
    days = calendar[4:7]
    kernel.update(schema_version=BOUNDED_KERNEL_SCHEMA, timing_only=True, evaluation_kind="bounded_interval_observational",
                  dates=days, full_calendar=calendar, daily_replay_receipts={day:kernel["daily_replay_receipts"][day] for day in days})
    kernel["bundle_sha256"] = structural_content_hash({key:value for key,value in kernel.items() if key != "bundle_sha256"})
    with pytest.raises(ValueError, match="full-period"):
        validate_kernel_bundle(kernel)
    path = tmp_path / "bounded.json"
    path.write_text(json.dumps(kernel), encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    params, identity = daily.load_calibration_kernels(path, bounded_sha256=digest, day=days[1])
    assert params.theta_events == kernel["scales"]["theta_events"]["theta"] and identity["timing_only"]
    for sha, day in ((digest, calendar[0]), ("0"*64, days[0])):
        with pytest.raises(ValueError, match="file hash or requested date"):
            daily.load_calibration_kernels(path, bounded_sha256=sha, day=day)
    with pytest.raises(ValueError, match="consecutive"):
        validate_trial_dates([days[0], days[2]], calendar)


def test_bounded_eight_group_delivery_verifies_sources_and_full_runtime_rejects_it(corrected_runtime, tmp_path):
    from algobench import formal_runtime_corrected344 as runtime
    from algobench.formal_structural_binding import structural_content_hash
    from algobench.formal_runtime_v2 import validate_runtime_document

    full, window = corrected_runtime
    kernel = deepcopy(full["kernel_calibration"])
    calendar = kernel["dates"]
    dates = calendar[:3]
    digest = hashlib.sha256(("\n".join(dates) + "\n").encode()).hexdigest()
    def source(name, value):
        path = tmp_path / name
        data = json.dumps(value).encode()
        path.write_bytes(data)
        return dict(path=str(path), sha256=hashlib.sha256(data).hexdigest())
    def subset(bundle):
        return {day: bundle["daily_replay_receipts"][day] for day in dates}

    kernel.update(schema_version=runtime.BOUNDED_KERNEL_SCHEMA, timing_only=True, dates=dates,
                  full_calendar=calendar, evaluation_kind=runtime.BOUNDED_EVALUATION,
                  daily_replay_receipts=subset(kernel))
    kernel["bundle_sha256"] = structural_content_hash({k:v for k,v in kernel.items() if k != "bundle_sha256"})
    kernel_source = source("trial_kernel.json", kernel)
    structural = deepcopy(full["structural_calibration"])
    structural.update(schema_version=runtime.BOUNDED_STRUCTURAL_SCHEMA, timing_only=True, dates=dates,
                      selected_dates_sha256=digest, selected_date_count=len(dates),
                      evaluation_kind=runtime.BOUNDED_EVALUATION, daily_replay_receipts=subset(structural),
                      kernel_source={**kernel_source, "timing_only": True})
    for group in structural["group_sources"].values():
        group.update(source="corrected_replay_interval_estimate", dates=dates, dates_sha256=digest)
    sources = dict(kernel=kernel_source, structural=source("trial_structural.json", structural))
    result = runtime.build_runtime_parameters_corrected344(kernel, structural, window_spec=window,
                                                          source_files=sources, bounded=True)
    assert result["calibration"]["structural_date_count"] == len(dates)
    assert runtime.validate_bounded_runtime(result, window_spec=window).config_hash == result["candidate_gate_config_hash"]
    with pytest.raises(ValueError):
        validate_runtime_document(result)
    with pytest.raises(ValueError):
        runtime.bounded_structural_binding(full["structural_calibration"], kernel)
    with pytest.raises(ValueError):
        runtime.validate_trial_cohort(kernel, dates[::-1], digest)
    from algobench.formal_corrected344_manifest import DEFAULT_SCOPE
    from algobench.formal_engine import EngineConfig, FormalFactorEngine, PreregisterCatalog
    from algobench.formal_scorers import build_formal_scorer_registry
    from test_formal_structural_binding import ROOT
    from test_formal_engine import _synthetic_events

    trial = source("trial_runtime.json", result)
    reference = source("full_runtime.json", full)
    preregister = ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"
    catalog_options = dict(window_spec=window, feature_manifest_path=DEFAULT_SCOPE)
    def score(runtime_source, **options):
        catalog = PreregisterCatalog.from_path(preregister, frozen_parameters_path=runtime_source["path"],
                                               **catalog_options, **options)
        return FormalFactorEngine(catalog=catalog, scorer_registry=build_formal_scorer_registry(),
            config=EngineConfig(phase="score", window_spec=window, pair_scoring_mode="stream",
                                event_replay_mode="fused", response_execution_mode="optimized",
                                pair_candidate_window_seconds=3.11, response_lookback_seconds=3.11))

    from algobench.config import load_config
    from algobench.formal_engine import load_frozen_gate_bundle
    from algobench.formal_panel import FormalPanelConsumer
    gate = load_frozen_gate_bundle(trial["path"], window_spec=window, bounded_runtime_sha256=trial["sha256"])
    assert gate.gate.config_hash == result["candidate_gate_config_hash"]
    stock_consumer = FormalPanelConsumer(cfg=load_config(), output_root=tmp_path / 'factor',
        phase='evaluation', derived_scratch_root=tmp_path / 'scratch', derived_run_id='bounded-factor',
        preregister_path=preregister, feature_manifest_path=DEFAULT_SCOPE,
        frozen_parameters_path=Path(trial["path"]), window_spec=window, candidate_gate_config=gate.gate,
        bounded_runtime_sha256=trial["sha256"], frozen_gate_bundle_hash=gate.bundle_sha256)
    assert stock_consumer._load_engine().catalog._document["bounded_runtime_sha256"] == trial["sha256"]
    with pytest.raises(ValueError, match="file SHA-256 differs"):
        load_frozen_gate_bundle(trial["path"], window_spec=window, bounded_runtime_sha256="0"*64)
    bounded_engine = score(trial, bounded_runtime_sha256=trial["sha256"])
    with pytest.raises(ValueError, match="outside the frozen"):
        bounded_engine.run_stock_day(_synthetic_events(), date=calendar[10], historical_baselines={})
    with pytest.raises(ValueError):
        score(trial)
    with pytest.raises(ValueError, match="file SHA-256 differs"):
        score(trial, bounded_runtime_sha256="0" * 64)
    left = score(reference).run_stock_day(_synthetic_events(), historical_baselines={})
    right = bounded_engine.run_stock_day(_synthetic_events(), historical_baselines={})
    assert len(left.formal_columns) == len(right.formal_columns) == 272
    pd.testing.assert_frame_equal(left.row[list(left.formal_columns)], right.row[list(left.formal_columns)],
                                  check_exact=True)
    Path(kernel_source["path"]).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="source file content differs"):
        runtime.validate_bounded_runtime(result, window_spec=window)


def test_current_eight_group_runtime_resolves_only_consumed_scales(corrected_runtime, tmp_path):
    from algobench.formal_runtime_v2 import validate_runtime_document, current_replay_parameter_binding
    from algobench.formal_structural_binding import validate_structural_binding, resolve_stock_structural_scales, validate_runtime_parameters
    from algobench.formal_engine import PreregisterCatalog, load_frozen_gate_bundle
    from algobench.formal_corrected344_manifest import DEFAULT_SCOPE
    from test_formal_structural_binding import ROOT
    runtime, window = corrected_runtime
    assert validate_runtime_document(runtime, window_spec=window).pair_horizon_seconds == 3.11
    binding = validate_structural_binding(runtime["structural_calibration"])
    scales = resolve_stock_structural_scales(binding, "300999")
    assert scales["bid_depth_scale"] is scales["ask_depth_scale"] is None
    assert scales["lambda_rv"] == .1
    assert len(current_replay_parameter_binding(runtime)["structural_group_date_counts"]) == 8
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(runtime), encoding="utf-8")
    catalog = PreregisterCatalog.from_path(ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml",
        frozen_parameters_path=path, feature_manifest_path=DEFAULT_SCOPE, window_spec=window)
    assert len(catalog.count_proxy_registry.factor_ids) == 272
    assert load_frozen_gate_bundle(path, window_spec=window).gate.pair_horizon_seconds == 3.11
    with pytest.raises(ValueError, match="exact feature manifest"):
        PreregisterCatalog.from_path(ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml",
            frozen_parameters_path=path, window_spec=window)
    with pytest.raises(ValueError):
        validate_runtime_parameters(runtime)


def test_corrected_engine_binds_frozen_replay_before_stock_work(corrected_runtime, tmp_path):
    from algobench.formal_engine import PreregisterCatalog, FormalFactorEngine, EngineConfig
    from algobench.formal_corrected344_manifest import DEFAULT_SCOPE
    from algobench.formal_scorers import build_formal_scorer_registry
    from algobench.replay_options import ReplayOptions, CUTOFF_REPLAY, PRICE_CLOSED_REPLAY
    from test_formal_structural_binding import ROOT
    runtime, window = corrected_runtime
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(runtime), encoding="utf-8")
    catalog = PreregisterCatalog.from_path(ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml",
        frozen_parameters_path=path, feature_manifest_path=DEFAULT_SCOPE, window_spec=window)
    assert catalog._document["frozen_replay_options"] == runtime["structural_calibration"]["replay_options"]
    options = ReplayOptions(CUTOFF_REPLAY, True)
    catalog._document = dict(catalog._document, frozen_replay_options=options.metadata())
    engine = FormalFactorEngine(catalog=catalog, scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(window_spec=window, output_root=tmp_path))
    assert engine.config.replay_options == options
    with pytest.raises(ValueError, match="frozen parameter contract"):
        FormalFactorEngine(catalog=catalog, scorer_registry=build_formal_scorer_registry(),
            config=EngineConfig(window_spec=window, output_root=tmp_path,
                replay_options=ReplayOptions(PRICE_CLOSED_REPLAY, True)))


def test_full_receipt_compatibility_checks_reuse_one_scope_identity(corrected_runtime, monkeypatch):
    from algobench import formal_runtime_corrected344 as runtime_module
    from algobench import formal_calibration_compatibility as compatibility
    runtime, _ = corrected_runtime
    kernel = deepcopy(runtime["kernel_calibration"])
    scope = runtime_module.scope_identity()
    source, target, declaration_sha = "b" * 64, kernel["scientific_code"]["content_sha256"], "c" * 64
    kernel["compatibility_declaration_sha256"] = declaration_sha
    for receipt in kernel["daily_replay_receipts"].values():
        receipt.update(scientific_code_sha256=source, target_scientific_code_sha256=target,
            compatibility_declaration_sha256=declaration_sha)
    declaration = dict(sha256=declaration_sha, document=dict(pairs=[dict(
        source_scientific_code_sha256=source, target_scientific_code_sha256=target,
        feature_scope_identity=scope, source_replay_options=kernel["replay_options"],
        target_replay_options=kernel["replay_options"])]))
    monkeypatch.setattr(compatibility, "load_compatibility_declaration", lambda *a: declaration)
    calls = []
    monkeypatch.setattr(runtime_module, "scope_identity", lambda: calls.append(1) or scope)
    runtime_module.validate_replay_receipts(kernel)
    assert calls == [1]
    last = kernel["daily_replay_receipts"][kernel["dates"][-1]]
    last["worker_lineage_sha256"] = "invalid"
    with pytest.raises(ValueError, match="worker coverage"):
        runtime_module.validate_replay_receipts(kernel)


def test_raw_bank_cli_accepts_exact_corrected344_scope_before_queries(corrected_runtime, tmp_path, monkeypatch):
    import run_open5m_raw_bank as runner
    from algobench.formal_corrected344_manifest import DEFAULT_SCOPE
    from test_formal_structural_binding import ROOT
    runtime, _ = corrected_runtime
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(runtime), encoding="utf-8")
    monkeypatch.setattr(runner.subprocess, "check_output", lambda *a, **k: "test-revision\n")
    class StartupReached(Exception):
        pass
    def startup(cfg, args, runtime, registry, *rest):
        assert len(registry.formal_factor_ids) == 272
        assert "z12_time_weighted_two_sided_depth_thinness" not in registry.window_states
        raise StartupReached
    monkeypatch.setattr(runner, "startup_record", startup)
    with pytest.raises(StartupReached):
        runner.main(["--config", str(ROOT / "因子/algobench/configs/formal_scoring_open5m_model328_v1.yaml"),
            "--runtime-parameters", str(path), "--feature-manifest", str(DEFAULT_SCOPE),
            "--expected-revision", "test-revision", "--date", "2026-03-19", "--preflight-only",
            "--output-root", str(tmp_path / "output"), "--scratch-root", str(tmp_path / "scratch")])


@pytest.mark.parametrize("fault", ["missing", "z12", "200_dates", "date_set", "old_replay", "fake_outer_replay", "worker_receipt", "default_value", "grouped_kernels", "r19"])
def test_corrected_runtime_rejects_resigned_invalid_sources(corrected_runtime, fault):
    from algobench.formal_runtime_v2 import validate_runtime_document
    from algobench.formal_structural_binding import structural_content_hash
    from algobench.formal_runtime_corrected344 import corrected344_structural_binding
    runtime, _ = corrected_runtime
    changed = deepcopy(runtime)
    structural = changed["structural_calibration"]
    if fault == "missing": structural["parameter_groups"].pop("lambda_RV")
    elif fault == "z12": structural["parameter_groups"]["z12_depth_scales"] = {"values": {}}
    elif fault == "200_dates": structural["dates"] = structural["dates"][:200]
    elif fault == "date_set": structural["dates"][0] = "2024-01-01"
    elif fault == "old_replay": structural["replay_options"] = {}
    elif fault == "fake_outer_replay": structural["daily_replay_receipts"][structural["dates"][0]]["replay_options"] = {}
    elif fault == "worker_receipt": structural.pop("daily_replay_receipts")
    elif fault == "default_value": structural["parameter_groups"]["lambda_RV"]["values"]["lambda_RV"] = 1.
    elif fault == "grouped_kernels": changed["kernel_parameter_table"] = {"directory": "somewhere"}
    else: structural["group_sources"]["lambda_RV"]["source"] = "r19"
    if fault not in {"default_value", "grouped_kernels"}:
        with pytest.raises(ValueError):
            corrected344_structural_binding(structural)
    changed["structural_calibration_content_sha256"] = structural_content_hash(structural)
    changed["bundle_content_sha256"] = structural_content_hash({k: v for k, v in changed.items() if k != "bundle_content_sha256"})
    with pytest.raises(ValueError):
        validate_runtime_document(changed)


def test_selected_window_states_accept_absent_unused_scales():
    from test_formal_window_states_v2 import full_path
    from algobench.formal_window_states_v2 import build_window_states_v2
    from algobench.formal_corrected344_manifest import load_corrected344_manifest
    ids = load_corrected344_manifest()["dependency_inventory"]["retained_window_states"]
    frame = full_path(100 + np.cumsum(np.tile([-1., 1.], 150)))
    result = build_window_states_v2(frame, lambda_rv=.1, bid_depth_scale=None, ask_depth_scale=None,
                                   raw_units_per_tick=1., state_ids=ids)
    assert tuple(result.ids) == tuple(ids)
    with pytest.raises(ValueError, match="bid_depth_scale"):
        build_window_states_v2(frame, lambda_rv=.1, bid_depth_scale=None, ask_depth_scale=None, raw_units_per_tick=1.)


def test_eight_group_reducer_keeps_rv_and_original_estimators(tmp_path, monkeypatch):
    from test_open5m_selected_date_calibration import _publish_day
    import build_open5m_selected_date_calibration_result as builder
    import run_open5m_real_data_calibration as runner
    from algobench.formal_runtime_corrected344 import scope_identity
    from algobench.replay_options import DEFAULT_REPLAY_OPTIONS
    from algobench.formal_calibration_lineage import scientific_code_identity
    root = tmp_path / "calibration"
    day = "2026-04-22"
    row = _publish_day(root, day, .4, "u")
    pack = runner._read_day_pack_arrow(Path(row["path"]), materialize=True)
    for key in ("supports", "grouped_supports", "stock_supports", "coverage"):
        pack[key] = {name: value for name, value in pack[key].items() if not name.startswith("z12.")}
    pack.update(active_parameter_groups=list(CORRECTED344_GROUPS), parameter_groups=list(CORRECTED344_GROUPS),
                kernel_source=dict(sha256="a" * 64), calibration_lineage=dict(
                    schema_version="corrected-344-worker-lineage-v1", worker_count=1, observed_worker_count=1, no_evidence_codes=[],
                    scientific_code_sha256=scientific_code_identity()["content_sha256"],
                    worker_codes_sha256="b" * 64, worker_lineage_sha256="c" * 64,
                    feature_scope_identity=scope_identity(), replay_options=DEFAULT_REPLAY_OPTIONS.metadata(),
                    resolved_replay_options=DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False).metadata(),
                    trade_price_source="execution-v1", active_groups=list(CORRECTED344_GROUPS),
                    evidence_window="[09:30:00,09:35:00)"))
    runner.commit_day_pack(pack, output_root=root, scratch_root=tmp_path / "scratch")
    row.update(sha256=runner._sha256_file(Path(row["path"])))
    (root / "daily_supports/manifest.json").write_text(json.dumps(dict(dates=[day], files=[row])), encoding="utf-8")
    summary = json.loads(Path(row["input_receipt_path"]).read_text(encoding="utf-8"))
    (root / "run_summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (root / "business_correctness.json").write_text(json.dumps(dict(passed=True)), encoding="utf-8")
    original = builder._depth_statistics
    def depth(rows, support, **kwargs):
        assert support == "f85.two_sided_best_depth", "inactive Z12 reducer executed"
        return original(rows, support, **kwargs)
    monkeypatch.setattr(builder, "_depth_statistics", depth)
    bundle, acceptance = builder.build_selected_date_bundle(output_root=root, expected_dates=[day],
        expected_revision="a" * 40, expected_dates_sha256="single_day_benchmark_not_formal_200_date_calibration",
        benchmark_only=True, active_groups=CORRECTED344_GROUPS)
    groups = bundle["parameter_groups"]
    assert tuple(groups) == CORRECTED344_GROUPS
    assert groups["lambda_RV"]["values"]["lambda_RV"] == .4
    assert groups["f16_priority_scales"]["values"]["c_queue"] == .4 / math.log(2)
    assert groups["f85_depth_scale"]["values"]["group_depth_scales"]["global"]["global"] == .4
    assert acceptance["checks"]["all_required_supports_nonempty"]


def test_actual_engine_computes_restored_columns_with_selected_states(corrected_runtime, tmp_path, monkeypatch):
    from algobench import formal_engine as engine_module
    from algobench import formal_window_states_v2 as states
    from algobench.formal_corrected344_manifest import DEFAULT_SCOPE, load_corrected344_manifest
    from algobench.formal_scorers import build_formal_scorer_registry
    from test_formal_engine import _synthetic_events
    from test_formal_structural_binding import ROOT
    runtime, window = corrected_runtime
    path = tmp_path / "current.json"
    path.write_text(json.dumps(runtime), encoding="utf-8")
    catalog = engine_module.PreregisterCatalog.from_path(ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml",
        frozen_parameters_path=path, feature_manifest_path=DEFAULT_SCOPE, window_spec=window)
    called = []
    original_states, original_purposes = states.build_window_states_v2, engine_module.build_algorithm_purpose_factors
    def selected_states(*args, **kwargs):
        assert "z12_time_weighted_two_sided_depth_thinness" not in kwargs["state_ids"]
        assert kwargs["bid_depth_scale"] is kwargs["ask_depth_scale"] is None
        called.append("states")
        return original_states(*args, **kwargs)
    def selected_purposes(*args, **kwargs):
        assert kwargs["compute_illiquidity"] is False
        called.append("purposes")
        return original_purposes(*args, **kwargs)
    monkeypatch.setattr(states, "build_window_states_v2", selected_states)
    monkeypatch.setattr(engine_module, "build_algorithm_purpose_factors", selected_purposes)
    engine = engine_module.FormalFactorEngine(catalog=catalog, scorer_registry=build_formal_scorer_registry(),
        config=engine_module.EngineConfig(phase="score", window_spec=window, pair_scoring_mode="stream",
            event_replay_mode="fused", response_execution_mode="optimized", pair_candidate_window_seconds=3.11,
            response_lookback_seconds=3.11))
    result = engine.run_stock_day(_synthetic_events(), historical_baselines={})
    assert len(result.formal_columns) == 272
    restored = [row["original_column"] for row in load_corrected344_manifest()["features"][328:]]
    assert len(restored) == 16 and set(restored) <= set(result.row.columns)
    assert called == ["states", "purposes"]


def test_corrected_configuration_freezes_scope_and_unified_resource_budget():
    import yaml
    import run_open5m_real_data_calibration as runner
    import run_open5m_selected_date_calibration as selected
    from algobench.formal_corrected344_manifest import DEFAULT_SCOPE
    from algobench.formal_calibration_scope import configured_parameter_groups, corrected344_scope_identity
    config = yaml.safe_load(DEFAULT_SCOPE.with_name("formal_real_data_calibration_open5m_corrected_344_v1.yaml").read_text(encoding="utf-8"))
    assert configured_parameter_groups(config) == CORRECTED344_GROUPS
    assert corrected344_scope_identity(config)
    selected.validate_collection_resources(config, 1)
    wrong = deepcopy(config)
    wrong["structural_calibration"]["resource"]["compute_workers"] = 16
    with pytest.raises(ValueError, match="sixteen-core budget"):
        selected.validate_collection_resources(wrong, 1)
    wrong = deepcopy(config)
    wrong["structural_calibration"]["feature_scope_identity"]["content_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="scope identity"):
        runner.calibration_contract_hash(wrong)


def test_daily_pack_checks_actual_worker_provenance_and_stable_completion_order():
    from test_open5m_selected_date_calibration import _payload
    import run_open5m_real_data_calibration as runner
    from algobench.formal_runtime_corrected344 import scope_identity
    from algobench.replay_options import DEFAULT_REPLAY_OPTIONS
    from algobench.formal_calibration_lineage import scientific_code_identity
    rows = [_payload("2026-04-22", code, value) for code, value in (("000001", .4), ("000002", .7))]
    for row in rows:
        for name in ("supports", "grouped_supports"):
            row[name] = {key: value for key, value in row[name].items() if not key.startswith("z12.")}
        row["calibration_lineage"] = dict(replay_options=DEFAULT_REPLAY_OPTIONS.metadata(),
            resolved_replay_options=DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False).metadata(),
            scientific_code_sha256=scientific_code_identity()["content_sha256"], feature_scope_identity=scope_identity(),
            trade_price_source="execution-v1", active_groups=list(CORRECTED344_GROUPS),
            evidence_window="[09:30:00,09:35:00)")
    kwargs = dict(day="2026-04-22", identity=dict(business_revision="a" * 40), expected_stock_days=2,
                  no_evidence_codes=[], active_groups=CORRECTED344_GROUPS, feature_scope_identity=scope_identity())
    first = runner.merge_worker_payloads(rows, **kwargs)
    second = runner.merge_worker_payloads(list(reversed(rows)), **kwargs)
    assert first["calibration_lineage"] == second["calibration_lineage"]
    assert first["parameter_groups"] == list(CORRECTED344_GROUPS)
    assert first["calibration_lineage"]["worker_count"] == 2
    assert "workers" not in first["calibration_lineage"]
    invalid = deepcopy(rows)
    invalid[0]["calibration_lineage"]["replay_options"] = {}
    with pytest.raises(ValueError, match="worker current replay"):
        runner.merge_worker_payloads(invalid, **kwargs)
