from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from algobench.ml.artifacts import (
    atomic_write_json, create_screened_study_manifest, create_study_manifest,
    seal_declared_artifact, sha256_file, verify_declared_artifact,
)
from algobench.ml.contracts import ContractError
from algobench.ml.freeze import CapabilityError
from algobench.ml.orchestration import (
    CUDA_WHEEL_LIBRARY_PATHS, STAGE_SPECS, render_launcher,
    render_stage_business_launcher, validate_stage_context,
)
from algobench.ml.runner import (
    evaluate_final_test,
    evaluate_sealed_prediction_parquets,
    final_primary_test,
    final_single_factor_by,
    freeze_design,
    new_run_identity,
    register_terminated_run,
    seal_prediction_files,
)


ROOT = Path(__file__).parents[3]


def _posix_host_path(path: Path) -> str:
    return path.as_posix().removeprefix(path.drive)


def freeze_payload(study_id: str = "study") -> dict[str, object]:
    return {
        "study_id": study_id, "feature_hash": "f", "data_hash": "d", "preprocessing": "clip10",
        "candidate_table_hash": "c", "selection_rules": {}, "weight_rules": {}, "cv_rules": {},
        "metric_rules": {}, "primary_pipeline": "ridge", "final_pipelines": ["ridge", "elastic"],
        "seeds": [20260804, 20260817, 20260831], "code_revision": "a" * 40, "environment_hash": "e",
        "design_contract_hash": "b" * 64, "protocol_contract_hash": "c" * 64,
        "screening_contract_hash": "1" * 64,
        "selection_universe_hash": "2" * 64, "study_identity": "3" * 64,
        "compatible_with_intraday_ml_exact_contract_v1": False,
    }


def test_screened_study_manifest_declares_legacy_incompatibility(tmp_path) -> None:
    study = tmp_path / "screened-study"
    identities = {
        "candidate_table_logical_hash": "c" * 64,
        "design_contract_logical_hash": "d" * 64,
        "protocol_contract_logical_hash": "b" * 64,
        "screening_contract_logical_hash": "1" * 64,
        "selection_universe_hash": "2" * 64,
        "study_identity": "3" * 64,
        "producer_revision": "a" * 40,
        "manifest_hash": "4" * 64,
    }
    digest = create_screened_study_manifest(
        study, study_id="screened", identities=identities,
    )
    manifest = json.loads((study / "STUDY_MANIFEST.json").read_text(encoding="utf-8"))
    assert digest == sha256_file(study / "STUDY_MANIFEST.json")
    assert manifest["schema_version"] == "intraday_ml_screened_study_manifest_v1"
    assert manifest["compatible_with_intraday_ml_exact_contract_v1"] is False
    assert manifest["legacy_parent_reuse"] == "forbidden"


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


def test_sealed_artifact_reuses_streamed_hash_until_stat_identity_changes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "large-result.parquet"
    path.write_bytes(b"real-stage-payload" * 4096)
    identity = seal_declared_artifact(
        path, role="development_oof:raw_linear", producer_run_id="run-1",
    )
    assert identity["sha256"] == sha256_file(path)
    assert int(identity["mode"]) & 0o222 == 0
    verify_declared_artifact(identity)

    observed = path.stat()
    os.utime(path, ns=(observed.st_atime_ns, observed.st_mtime_ns + 1_000_000))
    assert path.stat().st_mtime_ns != observed.st_mtime_ns
    with pytest.raises(ContractError, match="stat identity changed"):
        verify_declared_artifact(identity)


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


def test_signed_single_factor_final_family_uses_fixed_by() -> None:
    rng = np.random.default_rng(44)
    matrix = rng.normal(scale=0.01, size=(55, 127))
    matrix[:, 0] += 0.20
    names = [f"f{index:03d}" for index in range(127)]
    result = final_single_factor_by(matrix, names)
    assert result["method"] == "Benjamini-Yekutieli" and result["q"] == 0.05
    assert len(result["raw_one_sided_p"]) == len(result["q_values"]) == 127
    assert result["discoveries"] == [] and result["bh_sensitivity_only"] is True
    assert min(result["q_values"].values()) > 0.05


def test_sealed_parquet_evaluator_checks_hashes_before_first_label_access(tmp_path) -> None:
    freeze_path = tmp_path / "DESIGN_FREEZE.json"
    freeze = freeze_design(
        {**freeze_payload(), "final_pipelines": ["ridge"]},
        {"step_id": "design_freeze", "verdict": "advance"}, freeze_path,
    )
    prediction_root = tmp_path / "predictions"; prediction_root.mkdir()
    label_root = tmp_path / "labels"; label_root.mkdir()
    dates = [f"2026-04-{day:02d}" for day in range(1, 7)]
    prediction = pd.concat([
        pd.DataFrame({
            "date": value, "code": [f"{index:06d}" for index in range(1000)],
            "continuous_score": np.linspace(-1, 1, 1000), "prediction_valid": True,
        }) for value in dates
    ], ignore_index=True)
    prediction_path = prediction_root / "ridge.parquet"
    prediction.to_parquet(prediction_path, index=False)
    for value in dates:
        pd.DataFrame({
            "date": value, "code": [f"{index:06d}" for index in range(1001)],
            "raw_return": np.linspace(-0.1, 0.1, 1001),
        }).to_parquet(label_root / f"date={value}.parquet", index=False)
    sealed = seal_prediction_files(freeze, {"ridge": prediction_path}, tmp_path / "SEALED.json")
    review = {
        "step_id": "final_label_access", "verdict": "advance",
        "sealed_prediction_manifest_sha256": sealed["logical_sha256"],
    }
    access_log = tmp_path / "final_access_log.jsonl"
    bad = json.loads(json.dumps(sealed)); bad["pipelines"][0]["sha256"] = "0" * 64
    with pytest.raises(CapabilityError, match="hash differs"):
        evaluate_sealed_prediction_parquets(
            freeze, bad, review, prediction_root=prediction_root,
            final_label_root=tmp_path / "labels-do-not-touch", access_log=access_log,
            replicates=100,
        )
    assert not access_log.exists()
    result = evaluate_sealed_prediction_parquets(
        freeze, sealed, review, prediction_root=prediction_root,
        final_label_root=label_root, access_log=access_log, replicates=100,
    )
    assert result["primary_test"]["observed_mean"] == pytest.approx(1.0)
    assert len(result["joined_frame"]) == 6000


def stage_context(stage: str = "protocol_core") -> dict[str, object]:
    digest = "b" * 64
    source = None if stage == "source_preflight" else {
        "path": "/study/reviews/SOURCE_REVIEW.json", "sha256": digest,
        "sidecar_path": "/study/reviews/SOURCE_REVIEW.sha256", "sidecar_sha256": digest,
    }
    return {
        "schema_version": "intraday_ml_stage_context_v2", "stage": stage,
        "study_id": "study", "study_root": "/study", "run_id": f"{stage}_run",
        "run_root": f"/study/runs/{stage}_run", "output_root": f"/study/runs/{stage}_run/output",
        "scratch_root": f"/scratch/{stage}_run", "runtime_venv": "/srv/sirui-venv",
        "expected_revision": "a" * 40,
        "study_manifest": {"path": "/study/STUDY_MANIFEST.json", "sha256": digest},
        "environment_manifest": {"path": "/study/runtime/ENVIRONMENT_MANIFEST.json", "sha256": digest},
        "config_dir": "/repo/config",
        "config": {"path": "/repo/config/intraday_ml_open5m_total127_v1.yaml", "sha256": digest},
        "previous_step_review": {"path": "/study/reviews/PREVIOUS_STEP_REVIEW.json", "sha256": digest},
        "source_review": source, "parents": [], "capability_mounts": [],
        "stage_parameters": {},
        "execution_policy": {
            "schema_version": "intraday_ml_stage_execution_policy_v1",
            "transient_retry": {
                "max_retries_per_task": 2,
                "backoff_seconds": 30,
                "retryable_failures": "operational_only",
                "task_identity_preserved": True,
            },
        },
    }


def test_launcher_renderer_is_allowlisted_guarded_and_capability_isolated(tmp_path) -> None:
    context = tmp_path / "STAGE_CONTEXT.json"
    context.write_text(json.dumps(stage_context(), sort_keys=True) + "\n", encoding="utf-8")
    launcher = tmp_path / "launcher.sh"
    command = [sys.executable, str(ROOT / "scripts/render_intraday_ml_launcher.py"), "--stage", "protocol_core", "--stage-context", str(context), "--output", str(launcher)]
    subprocess.run(command, check=True)
    text = launcher.read_text(encoding="utf8")
    assert "--cpu-quota 1400%" in text and "--memory-high 92G" in text
    assert "--memory-max 100G" in text and "--memory-swap-max 0" in text
    assert "--lock-name heavy_task" in text
    assert "--watchdog-check-interval 30" in text
    assert "\n    --batch \\\n" in text and "\n    protocol_core \\\n" in text
    assert "/usr/bin/bwrap" in text and "--unshare-all" in text and "--die-with-parent" in text
    assert "--ro-bind-try \\\n    /bin \\\n    /bin" in text
    assert "--clearenv" in text
    for variable in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "BLIS_NUM_THREADS"):
        assert variable in text
    for variable, value in (("PYTHONHASHSEED", "0"), ("TZ", "UTC"), ("LC_ALL", "C.UTF-8")):
        assert variable in text and value in text
    assert "--ro-bind \\\n    /srv/sirui-venv \\\n    /app/runtime/venv" in text
    assert "RUNTIME_VENV=/srv/sirui-venv" in text
    assert 'SHARED_ENV_LOCK="$RUNTIME_VENV/.project-environment-install.lock"' in text
    assert "flock -s 8" in text
    assert "/app/repo/因子/algobench/src" in text
    for name in ("STUDY_MANIFEST_SHA256", "ENVIRONMENT_MANIFEST_SHA256", "SOURCE_REVIEW_SHA256", "PREVIOUS_STEP_REVIEW_SHA256"):
        assert name in text
    assert "validate_intraday_ml_stage_context.py" in text
    bad = subprocess.run([sys.executable, str(ROOT / "scripts/render_intraday_ml_launcher.py"), "--stage", "free_shell", "--stage-context", str(context), "--output", str(tmp_path / "bad")], capture_output=True, text=True)
    assert bad.returncode != 0


def test_gpu_launcher_exports_frozen_cuda_wheel_library_paths(tmp_path: Path) -> None:
    context_value = stage_context("nonlinear")
    context_path = tmp_path / "STAGE_CONTEXT.json"
    context_path.write_text(
        json.dumps(context_value, sort_keys=True) + "\n", encoding="utf-8",
    )

    text = render_launcher(
        context_value, context_path=context_path,
    )

    expected = ":".join(CUDA_WHEEL_LIBRARY_PATHS)
    assert "LD_LIBRARY_PATH" in text
    assert expected in text
    assert "/app/runtime/venv/site-packages/nvidia/nccl/lib" in text
    assert "ALGOBENCH_ML_STUDY_SHARED_CACHE_ROOT" in text
    assert "/work/study_shared_cache" in text
    assert "--bind" in text and "study_shared_cache" in text


def test_nonlinear_launcher_mounts_hash_bound_native_adaboost_library(
    tmp_path: Path,
) -> None:
    library = tmp_path / "libalgobench_adaboost_presort.so"
    library.write_bytes(b"frozen-native-library")
    library_sha256 = sha256_file(library)
    backend = tmp_path / "BACKEND_FREEZE.json"
    backend.write_text(json.dumps({
        "families": {"adaboost": {"native_library": {
            "path": _posix_host_path(library), "sha256": library_sha256,
        }}},
    }), encoding="utf-8")
    context_value = stage_context("nonlinear")
    context_value["capability_mounts"] = [
        {
            "role": "backend_freeze", "host_path": _posix_host_path(backend),
            "virtual_path": "/cap/contracts/BACKEND_FREEZE.json", "mode": "ro",
            "manifest_path": _posix_host_path(backend),
            "manifest_sha256": sha256_file(backend),
        },
        {
            "role": "adaboost_native_library", "host_path": _posix_host_path(library),
            "virtual_path": "/cap/native/libalgobench_adaboost_presort.so",
            "mode": "ro", "manifest_path": _posix_host_path(backend),
            "manifest_sha256": sha256_file(backend),
        },
    ]
    context_path = tmp_path / "STAGE_CONTEXT.json"
    context_path.write_text(
        json.dumps(context_value, sort_keys=True) + "\n", encoding="utf-8",
    )
    launcher = render_stage_business_launcher(
        context_value, context_path=context_path,
    )
    assert "ALGOBENCH_ADABOOST_NATIVE_LIBRARY" in launcher
    assert "ALGOBENCH_ADABOOST_NATIVE_LIBRARY_SHA256" in launcher
    assert "/cap/native/libalgobench_adaboost_presort.so" in launcher
    assert library_sha256 in launcher


def test_launcher_applies_hash_bound_downward_memory_capacity(
    tmp_path: Path,
) -> None:
    adaptation = tmp_path / "RUNTIME_RESOURCE_ADAPTATION.json"
    adaptation.write_text(json.dumps({
        "schema_version": "intraday_ml_runtime_resource_adaptation_v1",
        "status": "pass", "mode": "down_throttle",
        "frozen_capacity_bytes": 72 * 1024**3,
        "effective_capacity_bytes": 30 * 1024**3,
        "largest_task_memory_bytes": 14 * 1024**3,
        "memory_token_bytes": 64 * 1024**2,
        "upward_adaptation": False,
        "numerical_identity_change": False,
    }, sort_keys=True), encoding="utf-8")
    value = stage_context("raw_linear")
    value["capability_mounts"] = [{
        "role": "runtime_resource_adaptation",
        "host_path": _posix_host_path(adaptation),
        "virtual_path": "/cap/contracts/RUNTIME_RESOURCE_ADAPTATION.json",
        "mode": "ro", "manifest_path": _posix_host_path(adaptation),
        "manifest_sha256": sha256_file(adaptation),
    }]
    context_path = tmp_path / "STAGE_CONTEXT.json"
    context_path.write_text(
        json.dumps(value, sort_keys=True) + "\n", encoding="utf-8",
    )

    rendered = render_stage_business_launcher(
        value, context_path=context_path,
    )

    assert "ALGOBENCH_ML_GLOBAL_MEMORY_CAPACITY_BYTES" in rendered
    assert str(30 * 1024**3) in rendered
    assert "ALGOBENCH_ML_RUNTIME_RESOURCE_ADAPTATION" in rendered
    assert "/cap/contracts/RUNTIME_RESOURCE_ADAPTATION.json" in rendered


def test_all_22_stages_have_exact_non_freeform_argv() -> None:
    assert len(STAGE_SPECS) == 22
    assert STAGE_SPECS["freeze"].fixed_argv == ()
    assert STAGE_SPECS["pbo_inputs"].script == "scripts/build_intraday_ml_pbo_inputs.py"
    assert STAGE_SPECS["development_validate"].script == "scripts/validate_intraday_ml_development.py"
    assert STAGE_SPECS["protocol_core"].fixed_argv == ("--batch", "protocol_core")
    assert all(spec.script.startswith("scripts/") and spec.timeout > 0 for spec in STAGE_SPECS.values())
    for script in sorted({spec.script for spec in STAGE_SPECS.values()}):
        completed = subprocess.run([sys.executable, str(ROOT / script), "--help"], capture_output=True, text=True)
        assert completed.returncode == 0, (script, completed.stderr)


def test_stage_context_rejects_missing_source_identity_and_forbidden_final_label_mount() -> None:
    missing = stage_context("raw_linear")
    missing["source_review"] = None
    with pytest.raises(ContractError, match="source review"):
        validate_stage_context(missing)
    forbidden = stage_context("raw_linear")
    forbidden["capability_mounts"] = [{
        "role": "final_labels", "host_path": "/secret/final", "virtual_path": "/cap/y/final",
        "mode": "ro", "manifest_path": "/secret/final.manifest.json", "manifest_sha256": "b" * 64,
    }]
    with pytest.raises(ContractError, match="forbidden capability"):
        validate_stage_context(forbidden)
    for stage in (
        "attribution_inputs", "pbo_inputs", "pbo", "development_review",
        "development_result_build", "development_validate",
    ):
        forbidden = stage_context(stage)
        forbidden["capability_mounts"] = [{
            "role": "final_labels", "host_path": "/secret/final",
            "virtual_path": "/cap/y/final", "mode": "ro",
            "manifest_path": "/secret/final.manifest.json",
            "manifest_sha256": "b" * 64,
        }]
        with pytest.raises(ContractError, match="forbidden capability"):
            validate_stage_context(forbidden)
    bridge_forbidden = stage_context("final_prediction")
    bridge_forbidden["capability_mounts"] = [{
        "role": "bridge_labels", "host_path": "/secret/bridge",
        "virtual_path": "/cap/y/bridge", "mode": "ro",
        "manifest_path": "/secret/bridge.manifest.json",
        "manifest_sha256": "b" * 64,
    }]
    with pytest.raises(ContractError, match="forbidden capability"):
        validate_stage_context(bridge_forbidden)
    final_contract = stage_context("final_evaluation")
    final_contract["capability_mounts"] = [{
        "role": "performance_admission", "host_path": "/contracts/admission.json",
        "virtual_path": "/cap/contracts/PERFORMANCE_ADMISSION.json", "mode": "ro",
        "manifest_path": "/contracts/admission.json",
        "manifest_sha256": "b" * 64,
    }]
    validate_stage_context(final_contract)


def test_stage_context_requires_the_exact_typed_execution_policy() -> None:
    validated = validate_stage_context(stage_context("raw_linear"))
    assert validated["execution_policy"]["transient_retry"]["backoff_seconds"] == 30
    bad = stage_context("raw_linear")
    bad["execution_policy"]["transient_retry"]["backoff_seconds"] = 0
    with pytest.raises(ContractError, match="execution policy"):
        validate_stage_context(bad)


def test_development_validation_can_parent_freeze_but_not_final_directly() -> None:
    direct = stage_context("final_prediction")
    direct["parents"] = [{
        "role": "development_validation_result",
        "producer_run_id": "development_validate_run",
        "host_path": "/study/DEVELOPMENT_VALIDATION_RESULT.json",
        "virtual_path": "/app/parents/development_validation_result",
        "mode": "ro", "sha256": "b" * 64,
    }]
    with pytest.raises(ContractError, match="design freeze directly"):
        validate_stage_context(direct)
    freeze = stage_context("freeze")
    freeze["parents"] = direct["parents"]
    validate_stage_context(freeze)


def test_full_validator_mounts_the_read_only_study_tree(tmp_path: Path) -> None:
    context = stage_context("validate")
    context_path = tmp_path / "STAGE_CONTEXT.json"
    context_path.write_text(json.dumps(context), encoding="utf-8")
    rendered = render_stage_business_launcher(context, context_path=context_path)
    assert rendered.count("/app/study_tree") == 2
    assert "/study" in rendered


def test_source_preflight_is_the_only_stage_that_can_start_without_source_review() -> None:
    validate_stage_context(stage_context("source_preflight"))
    for stage in STAGE_SPECS:
        if stage != "source_preflight":
            context = stage_context(stage)
            context["source_review"] = None
            with pytest.raises(ContractError, match="source review"):
                validate_stage_context(context)


def test_stage_context_rejects_relative_shared_runtime() -> None:
    context = stage_context()
    context["runtime_venv"] = "runtime/venv"
    with pytest.raises(ContractError, match="runtime_venv"):
        validate_stage_context(context)
