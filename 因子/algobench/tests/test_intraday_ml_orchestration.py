from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from algobench.ml.artifacts import atomic_write_json, create_study_manifest, sha256_file
from algobench.ml.contracts import ContractError
from algobench.ml.freeze import CapabilityError
from algobench.ml.runner import (
    evaluate_final_test,
    final_primary_test,
    freeze_design,
    new_run_identity,
    register_terminated_run,
    seal_prediction_files,
)


ROOT = Path(__file__).parents[3]


def freeze_payload(study_id: str = "study") -> dict[str, object]:
    return {
        "study_id": study_id, "feature_hash": "f", "data_hash": "d", "preprocessing": "clip10",
        "candidate_table_hash": "c", "selection_rules": {}, "weight_rules": {}, "cv_rules": {},
        "metric_rules": {}, "primary_pipeline": "ridge", "final_pipelines": ["ridge", "elastic"],
        "seeds": [20260804, 20260817, 20260831], "code_revision": "a" * 40, "environment_hash": "e",
    }


def test_unique_study_run_topology_and_atomic_cas_registration(tmp_path) -> None:
    study = tmp_path / "study"
    manifest_hash = create_study_manifest(study, study_id="s1", identities={"source": "x", "config": "y"})
    with pytest.raises(ContractError, match="must not exist"):
        create_study_manifest(study, study_id="s2", identities={})
    run_id, run_root = new_run_identity(study, stage="raw_linear", revision="a" * 40, now=datetime(2026, 8, 11, tzinfo=timezone.utc))
    run_root.mkdir(parents=True)
    artifact_path = run_root / "artifact.json"; atomic_write_json(artifact_path, {"ok": True})
    result_path = run_root / "result.json"; atomic_write_json(result_path, {"status": "complete"})
    artifact = {"role": "development_oof:raw_linear", "producer_run_id": run_id, "path": str(artifact_path), "sha256": sha256_file(artifact_path)}
    updated = register_terminated_run(study, expected_manifest_sha256=manifest_hash, run_id=run_id, stage="raw_linear", status="complete", result_path=result_path, parent_artifacts=[], artifacts=[artifact], validator_passed=True)
    manifest = json.loads((study / "STUDY_MANIFEST.json").read_text(encoding="utf8"))
    assert manifest["runs"][0]["eligible_as_parent"] is True
    with pytest.raises(ContractError, match="compare-and-swap"):
        register_terminated_run(study, expected_manifest_sha256=manifest_hash, run_id="other", stage="raw_linear", status="failed", result_path=result_path, parent_artifacts=[], artifacts=[], validator_passed=False)
    assert updated == sha256_file(study / "STUDY_MANIFEST.json")


def test_freeze_precedes_prediction_seal_and_first_final_access(tmp_path) -> None:
    freeze_path = tmp_path / "DESIGN_FREEZE.json"
    freeze = freeze_design(freeze_payload(), {"step_id": "design_freeze", "verdict": "advance"}, freeze_path)
    prediction_files = {}
    for pipeline in freeze["final_pipelines"]:
        path = tmp_path / f"{pipeline}.json"; atomic_write_json(path, {"scores": [1, 2, 3]}); prediction_files[pipeline] = path
    sealed_path = tmp_path / "SEALED.json"
    sealed = seal_prediction_files(freeze, prediction_files, sealed_path)
    with pytest.raises(CapabilityError, match="all and only"):
        seal_prediction_files(freeze, {"ridge": prediction_files["ridge"]}, tmp_path / "bad.json")
    review = {"step_id": "final_label_access", "verdict": "advance", "sealed_prediction_manifest_sha256": sealed["logical_sha256"]}
    access_log = tmp_path / "final_access_log.jsonl"
    result = evaluate_final_test(freeze, sealed, review, np.linspace(0.01, 0.08, 60), access_log, replicates=500)
    assert result["observed_mean"] > 0 and access_log.read_text(encoding="utf8").count("\n") == 1
    with pytest.raises(CapabilityError, match="already accessed"):
        evaluate_final_test(freeze, sealed, review, np.linspace(0.01, 0.08, 60), access_log, replicates=100)


def test_centered_one_sided_final_mbb_and_basic_ci_are_deterministic() -> None:
    values = 0.03 + 0.01 * np.sin(np.arange(80))
    first = final_primary_test(values, replicates=500)
    second = final_primary_test(values, replicates=500)
    assert first == second
    assert first["one_sided_p"] == pytest.approx(1 / 501)
    assert len(first["basic_95_ci"]) == 2


def test_launcher_renderer_is_allowlisted_and_guarded(tmp_path) -> None:
    launcher = tmp_path / "launcher.sh"
    command = [sys.executable, str(ROOT / "scripts/render_intraday_ml_launcher.py"), "--stage", "protocol_core", "--expected-revision", "a" * 40, "--study-root", "/study/s", "--run-root", "/study/s/runs/r", "--config", "/app/config/frozen.yaml", "--output", str(launcher)]
    subprocess.run(command, check=True)
    text = launcher.read_text(encoding="utf8")
    assert "--memory-max 100G" in text and "--lock-name heavy_task" in text
    assert "--watchdog-check-interval 30" in text and "--batch protocol_core" in text
    bad = subprocess.run([sys.executable, str(ROOT / "scripts/render_intraday_ml_launcher.py"), "--stage", "free_shell", "--expected-revision", "a" * 40, "--study-root", "/s", "--run-root", "/s/r", "--config", "/c", "--output", str(tmp_path / "bad")], capture_output=True, text=True)
    assert bad.returncode != 0
