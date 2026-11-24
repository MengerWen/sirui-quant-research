from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path

import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal
import pytest

from algobench.formal_calibration_scope import FULL_DATES_SHA256, SELECTED_DATES_SHA256
from algobench.formal_grouped_kernel_parameters import TABLE_SCHEMA, table_from_reference
from algobench.formal_runtime_v2 import build_runtime_parameters_v2, validate_runtime_parameters_v2
from algobench.formal_structural_binding import build_runtime_parameters, structural_content_hash, KERNEL_FIELDS, KERNEL_SCHEMA
from algobench.formal_parameter_contracts import PARAMETER_CONTRACTS, PARAMETER_EXECUTION_CONTRACT
from algobench.grouped_kernel_calibration import file_sha256
from test_formal_structural_binding import _bundle
from test_formal_engine import _synthetic_events

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def runtime_fixture(tmp_path_factory):
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    root = tmp_path_factory.mktemp("runtime-v2")
    dates = (ROOT / "因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt").read_text(encoding="utf-8").splitlines()
    selected = (ROOT / "因子/algobench/configs/open5m_calibration_dates_l1_regime_2024_2026q2_v1.txt").read_text(encoding="utf-8").splitlines()
    window = load_formal_evaluation_specs(ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml").factor_windows["open5m_v1"]
    kernel = {"schema_version": KERNEL_SCHEMA, "dates": dates, "scales": {name: {"theta": 2.} for name in KERNEL_FIELDS},
              "estimator": {"p": 1}, "candidate_policy": {"pair_candidate_window_nanoseconds": 3_110_000_000}, "input_manifest_hash": "a" * 64}
    kernel["bundle_sha256"] = structural_content_hash(kernel)
    structural = _bundle()
    structural.update(dates=selected, selected_date_count=200, selected_dates_sha256=SELECTED_DATES_SHA256,
                      parameter_contracts=PARAMETER_CONTRACTS, execution_contract=PARAMETER_EXECUTION_CONTRACT,
                      factor_bank_parameter_conformance=True, kernel_source={"sha256": "a" * 64})
    r19 = build_runtime_parameters(kernel, structural, window_spec=window, source_files={"kernel": {"sha256": "a" * 64}})
    r19_path = root / "r19.json"
    r19_path.write_text(json.dumps(r19), encoding="utf-8")
    table_root = root / "table"
    table_root.mkdir()
    files = []
    for day in dates:
        path = table_root / f"date={day}.parquet"
        codes = ["000001", "300001"] if day == dates[0] else ["000001"]
        frame = pd.DataFrame({"date": [day] * len(codes), "code": codes, **{name: [2.] * len(codes) for name in KERNEL_FIELDS}})
        frame.to_parquet(path, index=False)
        files.append({"date": day, "path": path.name, "rows": len(frame), "sha256": file_sha256(path)})
    manifest = {"schema_version": TABLE_SCHEMA, "status": "complete", "source": "grouped_kernel_scales_szse_v1",
                "canary": False, "dates": dates, "date_count": 601, "stock_days": 602, "files": files,
                "dates_sha256": FULL_DATES_SHA256, "parameter_pack_sha256": "c" * 64,
                "theta_cell_equality": True, "fallback_usage_matches_pack": True}
    manifest_path = table_root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    reference = {"directory": str(table_root), "manifest_sha256": file_sha256(manifest_path), "parameter_pack_sha256": "c" * 64}
    structural = deepcopy(structural)
    structural.update(dates=dates, selected_date_count=601, selected_dates_sha256=FULL_DATES_SHA256)
    document = build_runtime_parameters_v2(reference, structural, r19_path, window_spec=window)
    return root, window, r19_path, r19, document


def engine_for(document, window, path):
    from algobench.formal_engine import FormalFactorEngine, EngineConfig, PreregisterCatalog
    from algobench.formal_scorers import build_formal_scorer_registry
    path.write_text(json.dumps(document), encoding="utf-8")
    catalog = PreregisterCatalog.from_path(ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml",
                                          frozen_parameters_path=path, window_spec=window)
    return FormalFactorEngine(catalog=catalog, scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(phase="score", window_spec=window, pair_scoring_mode="stream", event_replay_mode="fused",
                            response_execution_mode="optimized", pair_candidate_window_seconds=3.11, response_lookback_seconds=3.11))


def rehash(document):
    document["bundle_content_sha256"] = structural_content_hash({k: v for k, v in document.items() if k != "bundle_content_sha256"})
    return document


def test_constant_kernel_table_replay_equals_v1_entire_registered_bank(runtime_fixture, tmp_path):
    _, window, _, r19, document = runtime_fixture
    from algobench.formal_engine import load_frozen_gate_bundle
    old = engine_for(r19, window, tmp_path / "v1.json")
    new = engine_for(document, window, tmp_path / "v2.json")
    gate = load_frozen_gate_bundle(tmp_path / "v2.json", window_spec=window)
    assert gate.candidate_hash == document["kernel_parameter_table"]["manifest_sha256"]
    events = _synthetic_events()
    first = old.run_stock_day(events)
    second = new.run_stock_day(events)
    assert_frame_equal(first.row[list(old.formal_columns)], second.row[list(new.formal_columns)], check_exact=True)
    assert new._bound_stock_day is None
    assert new.specifications[0].parameters["theta_wall_seconds"] == 1.
    bound = new.bind_stock_day_kernels("2024-01-02", "000001")
    with pytest.raises(ValueError, match="another stock-day"):
        bound.bind_stock_day_kernels("2024-01-02", "300001")
    with pytest.raises(ValueError, match="identity differs"):
        bound.run_stock_day(_synthetic_events("300001"))


def test_contract_rejects_missing_groups_wrong_manifest_and_wrong_provenance(runtime_fixture):
    _, window, _, _, original = runtime_fixture
    document = deepcopy(original)
    document["group_sources"].pop("lambda42")
    with pytest.raises(ValueError, match="nine structural groups"):
        validate_runtime_parameters_v2(rehash(document), window_spec=window)
    document = deepcopy(original)
    document["kernel_parameter_table"]["manifest_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="manifest hash"):
        validate_runtime_parameters_v2(rehash(document))
    document = deepcopy(original)
    document["kernel_parameter_table"]["parameter_pack_sha256"] = "b" * 64
    with pytest.raises(ValueError, match="pack hash"):
        validate_runtime_parameters_v2(rehash(document))
    document = deepcopy(original)
    document["group_sources"]["lambda42"]["source"] = "r19"
    with pytest.raises(ValueError, match="group source"):
        validate_runtime_parameters_v2(rehash(document))
    document = deepcopy(original)
    document["structural_calibration"]["parameter_groups"]["lambda_RV"]["values"]["lambda_RV"] *= 2
    document["structural_calibration_content_sha256"] = structural_content_hash(document["structural_calibration"])
    with pytest.raises(ValueError, match="differs from R19"):
        validate_runtime_parameters_v2(rehash(document))


def test_different_stock_kernels_change_actual_weights_reducer_window_and_cache_identity(runtime_fixture, tmp_path):
    _, window, _, _, original = runtime_fixture
    reference = original["kernel_parameter_table"]
    source = Path(reference["directory"]) / "date=2024-01-02.parquet"
    frame = pd.read_parquet(source)
    frame.loc[frame.code == "300001", list(KERNEL_FIELDS)] = 4.
    path = tmp_path / source.name
    frame.to_parquet(path, index=False)
    m = {"schema_version": TABLE_SCHEMA, "status": "complete", "source": "test", "canary": True,
         "parameter_pack_sha256": reference["parameter_pack_sha256"], "date_count": 1, "dates": ["2024-01-02"],
         "stock_days": 2, "files": [{"date": "2024-01-02", "path": path.name, "rows": 2, "sha256": file_sha256(path)}]}
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(m), encoding="utf-8")
    ref = {**reference, "directory": str(tmp_path), "manifest_sha256": file_sha256(manifest_path)}
    engine = engine_for(original, window, tmp_path / "runtime.json")
    engine._kernel_table = table_from_reference(ref)
    base_parameters = engine._registered_parameters(engine.specifications[0])
    a, b = [engine.bind_stock_day_kernels("2024-01-02", code) for code in ("000001", "300001")]
    from algobench.formal_engine import ScoreParameters
    from algobench.formal_pair_reducers import PairScoreSignature, BurstReductionSpec, _BurstReducer, _ArrayBurstReducer
    from algobench.formal_pairing import score_candidate_components
    params = [ScoreParameters.from_mapping(item.specifications[0].parameters) for item in (a, b)]
    compiled = [item._registered_parameters(item.specifications[0]) for item in (a, b)]
    assert [item.theta_qty for item in compiled] == [item.theta_qty for item in params]
    assert compiled[0].theta_qty != compiled[1].theta_qty
    assert engine._registered_parameters(engine.specifications[0]) is base_parameters
    candidates = pd.DataFrame({"abs_delta_t_seconds": [15.], "abs_delta_event_count": [0.],
                               "qty_log_distance_best": [0.], "price_distance_spread_units": [0.],
                               "cancel_order_id": [1], "cancel_seq": [1], "replacement_order_id": [2],
                               "cancel_event_qty": [100.], "replacement_submit_qty": [100.],
                               "cancel_ts": [pd.Timestamp("2024-01-02 09:30:00")]})
    scored = [score_candidate_components(candidates, theta_wall_seconds=p.theta_wall_seconds, theta_events=p.theta_events,
                                        theta_qty=p.theta_qty, theta_price=p.theta_price) for p in params]
    assert scored[0].edge_score.iloc[0] < scored[1].edge_score.iloc[0]
    signatures = [PairScoreSignature.from_parameters(p) for p in params]
    assert signatures[0].cache_key != signatures[1].cache_key
    for reducer_type in (_BurstReducer, _ArrayBurstReducer):
        reducers = [reducer_type(BurstReductionSpec(signature)) for signature in signatures]
        for reducer, values in zip(reducers, scored):
            reducer.consume(values)
        assert len(reducers[0].cancel_nodes) == 0
        assert len(reducers[1].cancel_nodes) == 1
    with pytest.raises(ValueError, match="missing stock-day"):
        engine.bind_stock_day_kernels("2024-01-02", "000002")
    from algobench.formal_real_data_calibration import StructuralCalibrationConsumer
    from algobench.formal_structural_calibration import StructuralCalibrationParameters
    consumer = StructuralCalibrationConsumer(cfg=None, window_spec=window, metadata_by_code={}, kernel_parameter_table=ref)
    resolved = consumer.stock_day_parameters("2024-01-02", "300001")
    assert resolved.theta_wall_seconds == resolved.theta_events == resolved.theta_qty == resolved.theta_price_ticks == 4.
    assert consumer.parameters == StructuralCalibrationParameters()


def test_f40_stages_preserve_stock_day_kernels_through_prepared_sources(tmp_path):
    from test_formal_f40_stages import write_source
    from algobench.formal_f40_stages import collect_f40_stage, prepare_f40_source
    from algobench.formal_structural_calibration import StructuralCalibrationParameters
    path, receipt = write_source(tmp_path)
    parameters = StructuralCalibrationParameters(f40_episode_wall_seconds=.3, f40_episode_event_gap=10,
                                                f40_search_wall_seconds=3.11, f40_search_event_gap=100,
                                                f40_price_upper_ticks=4)
    kernels = {name: 2. for name in KERNEL_FIELDS}
    receipt.update(kernel_parameters=kernels, kernel_table_manifest_sha256="a" * 64)
    expected = {**asdict(parameters), **{name: kernels[name] for name in ("theta_wall_seconds", "theta_events", "theta_qty", "theta_price_ticks")}}
    reference = {k: v for k, v in receipt.items() if k not in ("kernel_parameters", "kernel_table_manifest_sha256")}
    _, _, expected_runs, _ = collect_f40_stage((path, reference, "cost", expected, 1.))
    prepared_path = tmp_path / "prepared.parquet"
    prepared = prepare_f40_source((path, receipt, parameters, prepared_path))
    assert prepared["kernel_parameters"] == kernels
    _, _, actual_runs, _ = collect_f40_stage((prepared_path, prepared, "cost", asdict(parameters), 1.))
    np.testing.assert_array_equal(actual_runs["lambda40"].values, expected_runs["lambda40"].values)
    np.testing.assert_array_equal(actual_runs["lambda40"].weights, expected_runs["lambda40"].weights)


def test_constant_r19_regression_builder_binds_source_identity_and_rejects_changed_theta(runtime_fixture, tmp_path):
    import importlib.util
    _, window, r19_path, r19, original = runtime_fixture
    spec = importlib.util.spec_from_file_location("runtime_v2_builder", ROOT / "scripts/build_open5m_runtime_parameters_v2.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    reference = module.constant_regression_table(original["kernel_parameter_table"], r19, r19_path, "2024-01-02", tmp_path / "constant", "revision")
    document = build_runtime_parameters_v2(reference, r19["structural_calibration"], r19_path, window_spec=window, binding_regression_only=True)
    assert validate_runtime_parameters_v2(document, window_spec=window)
    manifest_path = Path(reference["directory"]) / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    shard = manifest_path.parent / manifest["files"][0]["path"]
    frame = pd.read_parquet(shard)
    frame.loc[0, "theta_events"] *= 2
    frame.to_parquet(shard, index=False)
    manifest["files"][0]["sha256"] = file_sha256(shard)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    changed = deepcopy(document)
    changed["kernel_parameter_table"]["manifest_sha256"] = file_sha256(manifest_path)
    with pytest.raises(ValueError, match="differs from R19 constants"):
        validate_runtime_parameters_v2(rehash(changed))


def test_runtime_v2_cli_publishes_complete_registered_parameter_conformance(runtime_fixture, tmp_path, monkeypatch):
    import importlib.util
    _, _, r19_path, r19, original = runtime_fixture
    spec = importlib.util.spec_from_file_location("v2_delivery", ROOT / "scripts/build_open5m_runtime_parameters_v2.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.subprocess, "check_output", lambda *a, **k: "revision")
    ref = original["kernel_parameter_table"]
    output = tmp_path / "runtime_parameters_v2.json"
    args = module.parse_args(["--parameter-table", ref["directory"],
        "--parameter-table-manifest-sha256", ref["manifest_sha256"],
        "--parameter-pack-sha256", ref["parameter_pack_sha256"],
        "--r19-runtime", str(r19_path), "--expected-r19-content-sha256", r19["bundle_content_sha256"],
        "--expected-revision", "revision", "--regression-date", "2024-01-02", "--output", str(output)])
    assert module.run(args) == 0
    runtime = json.loads(output.read_text(encoding="utf-8"))
    conformance = json.loads((tmp_path / "parameter_conformance.json").read_text(encoding="utf-8"))
    assert conformance["passed"] and conformance["runtime_content_sha256"] == runtime["bundle_content_sha256"]
    assert conformance["registered_specifications"] > 0 and conformance["registered_output_columns"] == 288
    assert conformance["unseen_stock_fallback_checked"]
    assert not output.with_name(output.name + ".pending").exists()


def test_selected_calibration_publishes_v2_with_f85_estimated_and_two_r19_groups(runtime_fixture, tmp_path, monkeypatch):
    import importlib.util
    import sys
    from types import SimpleNamespace
    _, _, r19_path, r19, original = runtime_fixture
    builder_spec = importlib.util.spec_from_file_location("build_open5m_runtime_parameters_v2", ROOT / "scripts/build_open5m_runtime_parameters_v2.py")
    builder = importlib.util.module_from_spec(builder_spec)
    builder_spec.loader.exec_module(builder)
    monkeypatch.setitem(sys.modules, "build_open5m_runtime_parameters_v2", builder)
    monkeypatch.setattr(builder, "R19_CONTENT_SHA256", r19["bundle_content_sha256"])
    monkeypatch.setattr(builder.subprocess, "check_output", lambda *a, **k: "revision")
    from algobench.formal_grouped_kernel_parameters import TABLE_REFERENCE_SCHEMA
    ref = tmp_path / "reference.json"
    ref.write_text(json.dumps({"schema_version": TABLE_REFERENCE_SCHEMA, **original["kernel_parameter_table"]}), encoding="utf-8")
    output = tmp_path / "structural"
    output.mkdir()
    (output / "calibration_bundle.json").write_text(json.dumps(original["structural_calibration"]), encoding="utf-8")
    selected_spec = importlib.util.spec_from_file_location("v2_selected_delivery", ROOT / "scripts/run_open5m_selected_date_calibration.py")
    selected = importlib.util.module_from_spec(selected_spec)
    selected_spec.loader.exec_module(selected)
    path = selected.publish_runtime(SimpleNamespace(kernel_bundle=ref, r19_runtime=r19_path,
        output_root=output, expected_revision="revision"))
    document = json.loads(path.read_text(encoding="utf-8"))
    from collections import Counter
    assert path.name == "runtime_parameters_v2.json"
    assert Counter(v["source"] for v in document["group_sources"].values()) == {
        "grouped_v1_estimate": 6, "601d_kernel_independent_estimate": 1, "r19": 2}
    f85 = document["group_sources"]["f85_depth_scale"]
    assert len(f85["dates"]) == 601
    assert f85["description"] == "601 日重估、与核尺度无关"
    changed = deepcopy(document)
    changed["group_sources"]["f85_depth_scale"]["source"] = "grouped_v1_estimate"
    with pytest.raises(ValueError, match="group source"):
        validate_runtime_parameters_v2(rehash(changed))
    assert (output / "parameter_conformance.json").is_file()
