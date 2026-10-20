from dataclasses import asdict, replace
import json
from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import run_open5m_real_data_calibration as runner
from algobench.formal_structural_calibration import GROUPED_SUPPORT_IDS, F40_STAGED_SUPPORT_IDS, StructuralCalibrationParameters
from algobench.formal_f40_stages import prepare_f40_source, collect_f40_stage
from algobench.formal_structural_binding import SELECTED_DATES_SHA256
from test_open5m_selected_date_calibration import _publish_day, _payload
from test_formal_f40_stages import write_source


def test_depth_reuse_preserves_exact_weights_and_rejects_changed_universe(tmp_path):
    root = tmp_path / "accepted"
    day = "2026-04-22"
    entry = _publish_day(root, day, .4, "u")
    manifest = root / "daily_supports/manifest.json"
    manifest.write_text(json.dumps({"files": [entry]}))
    (root / "calibration_bundle.json").write_text(json.dumps({"selected_dates_sha256": SELECTED_DATES_SHA256,
        "r29_numerical_kernel_revision": "f983496e0f60ae4045495ee386692ae54a0fae06", "daily_manifest_sha256": runner._sha256_file(manifest)}))
    (root / "final_acceptance.json").write_text(json.dumps({"passed": True, "bundle_sha256": runner._sha256_file(root / "calibration_bundle.json")}))
    old = runner._read_day_pack_arrow(Path(entry["path"]), materialize=True)
    payload = _payload(day, "000001", .7)
    reused_ids = ("z12.bid_top5_depth", "z12.ask_top5_depth")
    payload["supports"] = {name: value for name, value in payload["supports"].items() if name not in (*reused_ids, *F40_STAGED_SUPPORT_IDS)}
    payload["grouped_supports"] = {name: value for name, value in payload["grouped_supports"].items() if name not in reused_ids}
    new = runner.merge_worker_payloads([payload], day=day, identity={**{key: old[key] for key in runner.RESUME_IDENTITY_FIELDS}, "business_revision": "new"}, expected_stock_days=1, no_evidence_codes=[])
    runner.reuse_depth_day_supports(new, root)
    for name in reused_ids:
        np.testing.assert_array_equal(new["supports"][name].values, [.4])
        np.testing.assert_array_equal(new["supports"][name].weights, [1.])
    assert new["supports"]["lambda42.best_R"].values[0] == .7
    assert new["supports"]["f85.two_sided_best_depth"].values[0] == .7
    assert not set(new["supports"]) & set(F40_STAGED_SUPPORT_IDS)
    new["universe_hash"] = "changed"
    with pytest.raises(ValueError, match="universe_hash"):
        runner.reuse_depth_day_supports(new, root)


def test_prepared_episode_support_equals_raw_and_avoids_fact_decode(tmp_path, monkeypatch):
    import algobench.formal_f40_stages as module
    raw_path, source = write_source(tmp_path)
    params = StructuralCalibrationParameters(f40_episode_wall_seconds=.3, f40_search_wall_seconds=3.11)
    prepared_path = tmp_path / "episodes.parquet"
    receipt = prepare_f40_source((raw_path, source, params, prepared_path))
    raw = collect_f40_stage((raw_path, source, "cost", asdict(params), 1.))
    monkeypatch.setattr(module, "read_f40_source", lambda *a: pytest.fail("frozen episodes must not decode raw facts"))
    prepared = collect_f40_stage((prepared_path, receipt, "cost", asdict(params), 100.))
    np.testing.assert_array_equal(raw[2]["lambda40"].values, prepared[2]["lambda40"].values)
    np.testing.assert_array_equal(raw[2]["lambda40"].weights, prepared[2]["lambda40"].weights)
    with pytest.raises(ValueError, match="episode gates"):
        collect_f40_stage((prepared_path, receipt, "cost", asdict(replace(params, f40_episode_wall_seconds=.4)), 1.))


def test_f40_stage_dependency_identity_follows_actual_parameters():
    from calibrate_open5m_f40_stages import stage_parameters
    params = StructuralCalibrationParameters()
    changed = replace(params, lambda40=.5)
    assert stage_parameters("cost", params) == stage_parameters("cost", changed)
    assert stage_parameters("match_1", params) != stage_parameters("match_1", changed)
    changed = replace(params, theta_qty=.3, f40_search_wall_seconds=9.)
    assert stage_parameters("anchor", params) == stage_parameters("anchor", changed)
    assert stage_parameters("cost", params) != stage_parameters("cost", changed)


def test_f40_upstream_kernel_identity_invalidates_immutable_stage(tmp_path):
    from copy import deepcopy
    from concurrent.futures import ThreadPoolExecutor
    import calibrate_open5m_f40_stages as stages
    day = "2026-04-22"
    source_root = tmp_path / "source"
    _, receipt = write_source(source_root / "f40_sources")
    source_path = source_root / "f40_sources.json"
    source = dict(date=day, business_revision="source", universe_hash="u", no_evidence_codes=[],
                  sources=[receipt], calibration_identity=dict(kernel_source=dict(sha256="a" * 64)))
    source_path.write_text(json.dumps(source), encoding="utf-8")
    prior = tmp_path / "accepted"
    with ThreadPoolExecutor(max_workers=1) as pool:
        stages._day_stage(root=prior, day=day, source_path=source_path, source=source, stage="episode",
                          parameters=StructuralCalibrationParameters(), theta_length=1., pool=pool,
                          progress_path=tmp_path / "progress.json")
        changed = deepcopy(source)
        changed["calibration_identity"]["kernel_source"]["sha256"] = "b" * 64
        with pytest.raises(ValueError, match="immutable F40 stage"):
            stages._day_stage(root=tmp_path / "next", day=day, source_path=source_path, source=changed,
                stage="episode", parameters=StructuralCalibrationParameters(), theta_length=1., pool=pool,
                progress_path=tmp_path / "progress-next.json", reuse_root=prior)


def test_compatible_resume_keeps_source_revision_and_rejects_changed_contract(tmp_path):
    import run_open5m_selected_date_calibration as selected
    root = tmp_path / "source"
    day = "2026-04-22"
    row = _publish_day(root, day, .4, "u")
    receipt = json.loads(Path(row["receipt_path"]).read_text())
    day_root = Path(row["receipt_path"]).parent
    (day_root / "day_summary.json").write_text(json.dumps({"status": "complete", "business_revision": receipt["business_revision"]}))
    expected = {key: receipt[key] for key in runner.RESUME_IDENTITY_FIELDS}
    expected["business_revision"] = "new_execution_revision"
    result = selected._validate_completed_day(output_root=root, day=day, expected_identity=expected, selected_dates_sha256=receipt["selected_dates_sha256"])
    assert result["source_business_revision"] == receipt["business_revision"]
    assert result["compatible_for_business_revision"] == "new_execution_revision"
    expected["calculation_contract_hash"] = "different_mathematical_contract"
    assert selected._validate_completed_day(output_root=root, day=day, expected_identity=expected, selected_dates_sha256=receipt["selected_dates_sha256"]) is None
