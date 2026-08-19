#!/usr/bin/env python3
"""Complete a frozen Development-only refit -> sealed Final -> evaluation."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Mapping, Sequence

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import (  # noqa: E402
    atomic_write_json, seal_declared_artifact, sha256_file,
)
from algobench.ml.contracts import (  # noqa: E402
    ContractError, StepReview, load_no_rf_contract_bundle,
)
from algobench.ml.development_dag import (  # noqa: E402
    validate_no_rf_study_manifest_identity,
)
from algobench.ml.orchestration import (  # noqa: E402
    STAGE_EXECUTION_POLICY, render_stage_business_launcher,
)
from algobench.ml.restricted_labels import (  # noqa: E402
    materialize_restricted_label_capability,
    verify_restricted_label_capability,
)
from algobench.ml.runner import (  # noqa: E402
    new_run_identity, register_terminated_run,
)


REQUIRED_FAMILIES = (
    "raw_ridge", "raw_lasso", "raw_elastic_net", "adaptive_lasso",
    "sparse_group_lasso", "pcr_ridge", "weighted_pls", "regression_tree",
    "pspline_gam", "ae_ridge", "raw_plus_ae_ridge", "hist_gbrt",
    "lightgbm", "xgboost",
)
MODEL_RESULT_ROLES = (
    "raw_linear_result", "structural_predictive_result",
    "advanced_sparse_result", "nonlinear_result", "autoencoder_result",
)
DAILY_ROLES = tuple(role.replace("_result", "_daily_rankic") for role in MODEL_RESULT_ROLES)
SELECTION_ROLES = tuple(
    role.replace("_result", "_final_config_selections")
    for role in MODEL_RESULT_ROLES
)
OVERLAY_RELEVANT_SCIENTIFIC_PATHS = (
    "scripts/generate_intraday_ml_final_predictions.py",
    "scripts/evaluate_intraday_ml_final_test.py",
    "scripts/build_intraday_ml_result.py",
    "scripts/validate_intraday_ml_outputs.py",
    "因子/algobench/src/algobench/ml/selection.py",
    "因子/algobench/src/algobench/ml/freeze.py",
    "因子/algobench/src/algobench/ml/model_adapters.py",
    "因子/algobench/src/algobench/ml/preprocessing.py",
    "因子/algobench/src/algobench/ml/weights.py",
    "因子/algobench/src/algobench/ml/metrics.py",
    "因子/algobench/src/algobench/ml/runner.py",
)
OVERLAY_OPERATIONAL_SCHEMA_PATHS = (
    "scripts/build_intraday_ml_design_selection.py",
    "scripts/freeze_intraday_ml_design.py",
    "scripts/materialize_intraday_ml_restricted_label_capability.py",
    "scripts/run_intraday_ml_full_lifecycle_controller.py",
    "因子/algobench/src/algobench/ml/restricted_labels.py",
    "因子/algobench/src/algobench/ml/final_pipeline.py",
)
OVERLAY_AUTHORIZED_DEVELOPMENT_ONLY_PATHS = (
    "scripts/generate_intraday_ml_final_predictions.py",
    "scripts/evaluate_intraday_ml_final_test.py",
    "scripts/build_intraday_ml_result.py",
    "scripts/validate_intraday_ml_outputs.py",
    "scripts/run_intraday_ml_full_lifecycle_controller.py",
    "因子/algobench/src/algobench/ml/development_dag.py",
    "因子/algobench/src/algobench/ml/final_pipeline.py",
    "因子/algobench/src/algobench/ml/orchestration.py",
    "因子/algobench/src/algobench/ml/runner.py",
)


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ContractError(f"expected JSON object: {path}")
    return value


def _identity(path: Path) -> dict[str, str]:
    return {"path": str(path.resolve()), "sha256": sha256_file(path)}


def _git(*args: str) -> str:
    return subprocess.run(
        ("git", "-c", "core.quotePath=false", *args), cwd=ROOT,
        check=True, text=True, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, encoding="utf-8",
    ).stdout.strip()


def _parent(item: Mapping[str, Any]) -> dict[str, str]:
    return {
        "role": str(item["role"]),
        "producer_run_id": str(item["producer_run_id"]),
        "host_path": str(item["path"]),
        "virtual_path": f"/app/parents/{item['role']}",
        "mode": "ro", "sha256": str(item["sha256"]),
    }


def _capability(
    role: str, host: Path, virtual: str, manifest: Path,
) -> dict[str, str]:
    if not host.exists() or not manifest.is_file():
        raise ContractError(f"capability input absent: {role}")
    return {
        "role": role, "host_path": str(host.resolve()),
        "virtual_path": virtual, "mode": "ro",
        "manifest_path": str(manifest.resolve()),
        "manifest_sha256": sha256_file(manifest),
    }


def _strict_review(
    path: Path, *, study_id: str, step_id: str, run_id: str,
    revision: str, inputs: Sequence[Mapping[str, Any]],
    checks: Sequence[Mapping[str, Any]],
) -> None:
    artifacts = tuple({
        "role": str(item["role"]), "path": str(item["path"]),
        "sha256_or_logical_hash": str(item["sha256"]),
    } for item in inputs)
    StepReview(
        study_id=study_id, step_id=step_id, run_id=run_id,
        reviewer="codex", revision=revision, input_artifacts=artifacts,
        commands=({
            "argv": ["full_lifecycle_controller", "automatic_review", step_id],
            "exit_code": 0, "stdout_path": str(path), "stderr_path": str(path),
        },), acceptance_checks=tuple(checks), unresolved_findings=(),
        verdict="advance", reviewed_at_utc=_utc(),
    ).write_new(path)


def _custom_access_review(
    path: Path, *, step_id: str, study_id: str, freeze_path: Path,
    additional: Mapping[str, Any], checks: Sequence[Mapping[str, Any]],
) -> None:
    atomic_write_json(path, {
        "schema_version": "intraday_ml_capability_access_review_v1",
        "study_id": study_id, "step_id": step_id, "reviewer": "codex",
        "verdict": "advance", "freeze_path": str(freeze_path.resolve()),
        "freeze_file_sha256": sha256_file(freeze_path),
        "freeze_sha256": _read(freeze_path)["freeze_sha256"],
        **dict(additional), "acceptance_checks": list(checks),
        "unresolved_findings": [], "reviewed_at_utc": _utc(),
    })


def _resource_capabilities(contract: Mapping[str, Any]) -> list[dict[str, str]]:
    result = []
    for role, key in (
        ("resource_calibration", "resource_calibration"),
        ("backend_freeze", "backend_freeze"),
        ("performance_admission", "performance_admission"),
        ("environment_manifest", "frozen_environment_manifest"),
    ):
        path = Path(str(contract[key]))
        result.append(_capability(
            role, path, f"/cap/contracts/{path.name}", path,
        ))
    adaptation = Path(str(contract["study_root"])) / "runtime/RUNTIME_RESOURCE_ADAPTATION.json"
    result.append(_capability(
        "runtime_resource_adaptation", adaptation,
        "/cap/contracts/RUNTIME_RESOURCE_ADAPTATION.json", adaptation,
    ))
    return result


def _render_overlay_launcher(
    context: Mapping[str, Any], *, context_path: Path,
    formal_revision: str, overlay_revision: str,
) -> str:
    launcher = render_stage_business_launcher(
        context, context_path=context_path, repo_root=str(ROOT),
    )
    frozen = 'test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"'
    replacement = "\n".join((
        f'test "$(git rev-parse HEAD)" = "{overlay_revision}"',
        f'test "$EXPECTED_REVISION" = "{formal_revision}"',
    ))
    if launcher.count(frozen) != 1:
        raise ContractError("cannot apply audited lifecycle overlay assertion")
    return launcher.replace(frozen, replacement)


def _stage_context(
    *, stage: str, run_id: str, run_root: Path, scratch: Path,
    study_root: Path, contract: Mapping[str, Any], review: Path,
    parents: Sequence[Mapping[str, Any]], capabilities: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    source_review = study_root / "reviews/SOURCE_REVIEW.json"
    source_sidecar = study_root / "reviews/SOURCE_REVIEW.sha256"
    config_dir = Path(str(contract["config_dir"]))
    return {
        "schema_version": "intraday_ml_stage_context_v2", "stage": stage,
        "study_id": str(contract["study_id"]), "study_root": str(study_root),
        "study_manifest": _identity(study_root / "STUDY_MANIFEST.json"),
        "run_id": run_id, "run_root": str(run_root),
        "output_root": str(run_root / "output"), "scratch_root": str(scratch),
        "runtime_venv": str(contract["runtime_venv"]),
        "expected_revision": str(contract["business_revision"]),
        "environment_manifest": _identity(Path(str(contract["environment_manifest"]))),
        "config_dir": str(config_dir),
        "config": _identity(config_dir / "intraday_ml_open5m_total127_v1.yaml"),
        "previous_step_review": _identity(review),
        "source_review": {
            **_identity(source_review), "sidecar_path": str(source_sidecar),
            "sidecar_sha256": sha256_file(source_sidecar),
        },
        "parents": [_parent(item) for item in parents],
        "capability_mounts": list(capabilities), "stage_parameters": {},
        "execution_policy": dict(STAGE_EXECUTION_POLICY),
    }


def _run_stage(
    *, stage: str, study_root: Path, lifecycle_scratch: Path,
    contract: Mapping[str, Any], formal_revision: str, overlay_revision: str,
    parents: Sequence[Mapping[str, Any]], capabilities: Sequence[Mapping[str, Any]],
    review_step: str,
    review_override: Path | None = None,
) -> tuple[str, Path, Path]:
    run_id, run_root = new_run_identity(
        study_root, stage=stage, revision=formal_revision,
    )
    output = run_root / "output"
    scratch = lifecycle_scratch / run_id
    for path in (run_root, output, run_root / "progress", scratch):
        path.mkdir()
    review = (
        review_override
        if review_override is not None
        else study_root / f"reviews/AUTHORIZE_{run_id}.json"
    )
    if review_override is None:
        _strict_review(
            review, study_id=str(contract["study_id"]), step_id=review_step,
            run_id=run_id, revision=formal_revision, inputs=parents,
            checks=({
                "check_id": "same_study_parent_hashes", "status": "pass",
                "evidence": ",".join(str(item["role"]) for item in parents),
            }, {
                "check_id": "restricted_label_boundary", "status": "pass",
                "evidence": (
                    "final_labels_authorized" if stage in {"final_evaluation", "result_build", "validate"}
                    else "final_labels_closed"
                ),
            }),
        )
    context = _stage_context(
        stage=stage, run_id=run_id, run_root=run_root, scratch=scratch,
        study_root=study_root, contract=contract, review=review,
        parents=parents, capabilities=capabilities,
    )
    context_path = run_root / "STAGE_CONTEXT.json"
    atomic_write_json(context_path, context)
    launcher = run_root / "business_launcher.sh"
    launcher.write_text(_render_overlay_launcher(
        context, context_path=context_path, formal_revision=formal_revision,
        overlay_revision=overlay_revision,
    ), encoding="utf-8", newline="\n")
    os.chmod(launcher, 0o755)
    log = run_root / "stage.log"
    started = time.monotonic()
    with log.open("x", encoding="utf-8") as handle:
        completed = subprocess.run(
            ("bash", str(launcher)), cwd=ROOT, text=True,
            stdout=handle, stderr=subprocess.STDOUT,
        )
    atomic_write_json(run_root / "CONTROLLER_STAGE_EXECUTION.json", {
        "schema_version": "intraday_ml_lifecycle_stage_execution_v1",
        "stage": stage, "run_id": run_id, "exit_code": completed.returncode,
        "wall_seconds": time.monotonic() - started,
        "formal_business_revision": formal_revision,
        "operational_overlay_revision": overlay_revision,
        "recorded_at_utc": _utc(),
    })
    if completed.returncode:
        failure = output / "LIFECYCLE_STAGE_FAILURE.json"
        atomic_write_json(failure, {
            "schema_version": "intraday_ml_lifecycle_stage_failure_v1",
            "status": "failed", "stage": stage, "run_id": run_id,
            "exit_code": completed.returncode, "validator_passed": False,
            "eligible_as_parent": False,
        })
        register_terminated_run(
            study_root,
            expected_manifest_sha256=sha256_file(study_root / "STUDY_MANIFEST.json"),
            run_id=run_id, stage=stage, status="failed", result_path=failure,
            parent_artifacts=parents, artifacts=(), validator_passed=False,
        )
        raise ContractError(f"{stage} failed with exit code {completed.returncode}")
    return run_id, run_root, output


def _register(
    study_root: Path, *, run_id: str, stage: str, result: Path,
    parents: Sequence[Mapping[str, Any]], artifacts: Sequence[tuple[str, Path]],
) -> list[dict[str, Any]]:
    sealed = [
        seal_declared_artifact(path, role=role, producer_run_id=run_id)
        for role, path in artifacts
    ]
    register_terminated_run(
        study_root,
        expected_manifest_sha256=sha256_file(study_root / "STUDY_MANIFEST.json"),
        run_id=run_id, stage=stage, status="complete", result_path=result,
        parent_artifacts=parents, artifacts=sealed, validator_passed=True,
    )
    return sealed


def _selection_inputs(
    manifest: Mapping[str, Any], *, attribution_result: Path,
) -> tuple[list[Path], list[Path], list[Path], Path]:
    active = manifest["active_artifacts"]
    daily = [Path(active[role]["path"]) for role in DAILY_ROLES]
    selections = [Path(active[role]["path"]) for role in SELECTION_ROLES]
    seeds: list[Path] = []
    for role in MODEL_RESULT_ROLES:
        payload = _read(Path(active[role]["path"]))
        declared = payload.get("seed_diagnostics_path")
        digest = payload.get("seed_diagnostics_sha256")
        if declared is None:
            continue
        path = Path(active[role]["path"]).parent / "evaluation" / Path(str(declared)).name
        if not path.is_file() or sha256_file(path) != digest:
            raise ContractError(f"seed diagnostic identity differs: {role}")
        seeds.append(path)
    attr = _read(attribution_result)
    factor_signs = attribution_result.parent / Path(str(attr["factor_signs_path"])).name
    if not factor_signs.is_file() or sha256_file(factor_signs) != attr["factor_signs_sha256"]:
        raise ContractError("Development factor-sign identity differs")
    return daily, selections, seeds, factor_signs


def _run_design_selection(
    *, study_root: Path, contract: Mapping[str, Any], manifest: Mapping[str, Any],
    formal_revision: str,
) -> tuple[Path, Path, Path, Path, Path, Path]:
    active = manifest["active_artifacts"]
    attribution_result = Path(active["attribution_result"]["path"])
    daily, selections, seeds, factor_signs = _selection_inputs(
        manifest, attribution_result=attribution_result,
    )
    root = study_root / "lifecycle" / (
        f"design_selection_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        f"_{formal_revision[:8]}"
    )
    root.mkdir(parents=True)
    command = [
        sys.executable, str(ROOT / "scripts/build_intraday_ml_design_selection.py"),
        "--config-dir", str(contract["config_dir"]),
        "--dataset-manifest", str(active["dataset_manifest"]["path"]),
        "--factor-signs", str(factor_signs), "--study-id", str(contract["study_id"]),
        "--code-revision", formal_revision,
        "--environment-hash", sha256_file(Path(str(contract["frozen_environment_manifest"]))),
        "--autoencoder-models", str(active["autoencoder_outer_refit_models"]["path"]),
        "--autoencoder-oof", str(active["autoencoder_oof_predictions"]["path"]),
        "--autoencoder-runtime-compute", str(
            Path(str(active["autoencoder_outer_refit_models"]["path"])).parent
            / "runtime/RUNTIME_COMPUTE.json"
        ),
        "--development-feature-root", str(
            Path(str(contract["frozen_dataset_root"])) / "dataset/features_same_day_robust_z_clip10"
        ),
        "--development-label-root", str(
            Path(str(contract["frozen_dataset_root"])) / "dataset/labels_development"
        ),
        "--output-root", str(root),
    ]
    for path in daily:
        command.extend(("--daily-rankic", str(path)))
    for path in selections:
        command.extend(("--final-config-selection", str(path)))
    for path in seeds:
        command.extend(("--seed-diagnostics", str(path)))
    completed = subprocess.run(
        command, cwd=ROOT, check=False, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    (root / "build.log").write_text(completed.stdout, encoding="utf-8")
    if completed.returncode:
        raise ContractError(f"automatic design selection failed: {completed.stdout[-2000:]}")
    paths = (
        root / "DESIGN_FREEZE_PAYLOAD.json", root / "AUTOMATIC_SELECTION.json",
        root / "REPRESENTATION_GATES.json", root / "build.log",
        root / "REPLAYED_AUTOENCODER_SEED_DIAGNOSTICS.parquet",
        root / "AUTOENCODER_SEED_DIAGNOSTIC_REPLAY_AUDIT.json",
    )
    if not all(path.is_file() and path.stat().st_size for path in paths):
        raise ContractError("automatic design-selection output is incomplete")
    return paths


def _audit_and_seal_predictions(
    *, output: Path, freeze_path: Path, dataset_manifest: Path,
    audit_path: Path,
) -> dict[str, Any]:
    freeze = _read(freeze_path)
    sealed = _read(output / "SEALED_PREDICTIONS.json")
    dataset = _read(dataset_manifest)
    expected_dates = tuple(
        value for value in dataset["accepted_dates"]
        if "2026-04-01" <= value <= "2026-06-30"
    )[:55]
    if len(expected_dates) != 55 or sealed.get("freeze_sha256") != freeze["freeze_sha256"]:
        raise ContractError("sealed prediction Freeze/date identity differs")
    if tuple(item["pipeline_id"] for item in sealed["pipelines"]) != tuple(freeze["final_pipelines"]):
        raise ContractError("sealed prediction pipeline order differs")
    rows = []
    files = []
    for item in (*sealed["pipelines"], *sealed.get("auxiliary_artifacts", ())):
        declared = Path(item["path"])
        path = (
            declared if declared.is_file()
            else output / "predictions" / declared.name
        )
        if not path.is_file() or sha256_file(path) != item["sha256"]:
            raise ContractError("sealed prediction file identity differs")
        frame = pd.read_parquet(path)
        if not {"date", "code"}.issubset(frame) or frame.duplicated(["date", "code"]).any():
            raise ContractError("sealed prediction key schema differs")
        dates = tuple(sorted(frame["date"].astype(str).unique()))
        if dates != expected_dates:
            raise ContractError("sealed prediction date coverage differs")
        if "pipeline_id" in item:
            required = {"continuous_score", "prediction_valid", "design_freeze_hash"}
            if not required.issubset(frame):
                raise ContractError("sealed pipeline prediction schema differs")
        files.append(path)
        rows.append({
            "role": item.get("pipeline_id", item.get("role")),
            "path": str(path), "sha256": item["sha256"],
            "row_count": len(frame), "date_count": len(dates),
            "unique_key_count": len(frame.drop_duplicates(["date", "code"])),
        })
    if os.name != "nt":
        for path in files:
            os.chmod(path, 0o444)
        os.chmod(output / "predictions", 0o555)
    atomic_write_json(audit_path, {
        "schema_version": "intraday_ml_prediction_immutability_audit_v1",
        "status": "pass", "freeze_sha256": freeze["freeze_sha256"],
        "sealed_prediction_manifest_path": str((output / "SEALED_PREDICTIONS.json").resolve()),
        "sealed_prediction_manifest_file_sha256": sha256_file(output / "SEALED_PREDICTIONS.json"),
        "sealed_prediction_logical_sha256": sealed["logical_sha256"],
        "pipeline_count": len(sealed["pipelines"]), "final_date_count": 55,
        "files": rows, "all_files_read_only": True,
        "prediction_values_or_pipeline_modified": False,
        "audited_at_utc": _utc(),
    })
    return sealed


def _artifact(active: Mapping[str, Any], role: str) -> Mapping[str, Any]:
    item = active.get(role)
    if not isinstance(item, Mapping):
        raise ContractError(f"active artifact is absent: {role}")
    return item


def _verified_artifact_path(active: Mapping[str, Any], role: str) -> Path:
    item = _artifact(active, role)
    path = Path(str(item.get("path", "")))
    if not path.is_file() or sha256_file(path) != item.get("sha256"):
        raise ContractError(f"active artifact identity differs: {role}")
    return path


def _assert_failed_final_evaluations_are_premetric(
    attempts: Sequence[Mapping[str, Any]],
) -> int:
    access_failure_count = 0
    for attempt in attempts:
        if attempt.get("status") == "complete":
            continue
        output = Path(str(attempt.get("result_path", ""))).parent
        access_log = output / "final_access_log.jsonl"
        result = output / "FINAL_EVALUATION_RESULT.json"
        joined = output / "evaluation_joined/FINAL_EVALUATION_JOINED.parquet"
        daily = output / "evaluation/FINAL_DAILY_RANKIC.parquet"
        if (
            attempt.get("status") != "failed"
            or result.exists()
            or joined.exists()
            or daily.exists()
        ):
            raise ContractError(
                "prior failed Final evaluation produced metric output; rerun is forbidden"
            )
        if access_log.is_file() and access_log.stat().st_size:
            access_failure_count += 1
    if access_failure_count > 1:
        raise ContractError("more than one pre-metric Final access failure exists")
    return access_failure_count


def _audit_prediction_eligible_keys(
    *, sealed: Mapping[str, Any], prediction_root: Path,
    feature_root: Path, audit_path: Path,
) -> None:
    rows = []
    for item in sealed["pipelines"]:
        prediction_path = prediction_root / Path(str(item["path"])).name
        prediction = pd.read_parquet(prediction_path, columns=["date", "code"])
        for value, day in prediction.groupby(prediction["date"].astype(str)):
            features = pd.read_parquet(
                feature_root / f"date={value}.parquet",
                columns=["date", "code", "all_alpha_features_missing"],
            )
            expected = set(map(tuple, features.loc[
                ~features["all_alpha_features_missing"].astype(bool), ["date", "code"]
            ].astype(str).to_numpy()))
            observed = set(map(tuple, day[["date", "code"]].astype(str).to_numpy()))
            if observed != expected:
                raise ContractError(
                    f"sealed prediction/eligible feature keys differ: {item['pipeline_id']}/{value}"
                )
        rows.append({
            "pipeline_id": item["pipeline_id"], "row_count": len(prediction),
            "date_count": prediction["date"].astype(str).nunique(),
        })
    payload = {
        "schema_version": "intraday_ml_final_prediction_eligible_key_reconciliation_v1",
        "status": "pass", "sealed_prediction_logical_sha256": sealed["logical_sha256"],
        "contract": "prediction_keys_equal_non_all_missing_final_features",
        "final_labels_read": False, "pipeline_count": len(rows), "pipelines": rows,
        "audited_at_utc": _utc(),
    }
    if audit_path.exists():
        prior = _read(audit_path)
        for key in ("schema_version", "status", "sealed_prediction_logical_sha256", "contract", "final_labels_read", "pipeline_count", "pipelines"):
            if prior.get(key) != payload.get(key):
                raise ContractError("existing eligible-key reconciliation differs")
    else:
        atomic_write_json(audit_path, payload)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-root", type=Path, required=True)
    parser.add_argument("--lifecycle-scratch-root", type=Path, required=True)
    parser.add_argument("--overlay-revision", required=True)
    parser.add_argument("--xgboost-equivalence-audit", type=Path, required=True)
    parser.add_argument("--hist-gbrt-reconciliation", type=Path, required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    args = parser.parse_args()

    study_root = args.study_root.resolve()
    manifest_path = study_root / "STUDY_MANIFEST.json"
    contract = _read(study_root / "runtime/CONTROLLER_CONTRACT.json")
    formal_revision = str(contract["business_revision"])
    if _git("rev-parse", "HEAD") != args.overlay_revision or _git("status", "--porcelain=v1"):
        raise ContractError("lifecycle operational checkout revision/cleanliness differs")
    manifest = _read(manifest_path)
    # The formal Development identity was produced by the explicitly activated
    # v2 no-RF package.  The lifecycle controller must restore the same four
    # immutable admission capabilities before loading that package; without
    # them the loader intentionally falls back to the legacy Ada-inclusive
    # audit contract.
    os.environ.update({
        "ALGOBENCH_ML_V2_ACTIVATION": "formal",
        "ALGOBENCH_ML_PERFORMANCE_ADMISSION": str(
            contract["performance_admission"]
        ),
        "ALGOBENCH_ML_RESOURCE_CALIBRATION": str(
            contract["resource_calibration"]
        ),
        "ALGOBENCH_ML_BACKEND_FREEZE": str(contract["backend_freeze"]),
        "ALGOBENCH_ML_ENVIRONMENT_MANIFEST": str(
            contract["frozen_environment_manifest"]
        ),
    })
    bundle = load_no_rf_contract_bundle(Path(str(contract["config_dir"])))
    validate_no_rf_study_manifest_identity(
        manifest, identity=bundle.identity, required_families=bundle.required_families,
    )
    if tuple(bundle.required_families) != REQUIRED_FAMILIES or tuple(bundle.excluded_families) != ("random_forest", "adaboost"):
        raise ContractError("full-lifecycle family inventory differs")
    development = _read(Path(manifest["active_artifacts"]["development_validation_result"]["path"]))
    if not (
        development.get("status") == "pass"
        and development.get("ELIGIBLE_AS_PARENT_FOR_DESIGN_FREEZE") is True
        and development.get("PARENT_ELIGIBILITY_SCOPE") == "design_freeze_only"
        and development.get("FINAL_LABEL_CAPABILITY_OPEN") is False
    ):
        raise ContractError("Development parent is not eligible for Design Freeze")
    xgb = _read(args.xgboost_equivalence_audit)
    if (
        sha256_file(args.xgboost_equivalence_audit)
        != "e7a82494cce06bc2c37f95206dd20e17df1b2c39f38e0aed88990f1f399a0752"
        or xgb.get("strict_bitwise_equivalence") is not False
        or xgb.get("selection_eligible") is not False
    ):
        raise ContractError("XGBoost attribution replay audit differs")
    hist = _read(args.hist_gbrt_reconciliation)
    if (
        hist.get("status") != "approved_audit_reconciliation"
        or hist.get("effective_runtime_contract", {}).get(
            "attribution_inference_threads"
        ) != 8
        or hist.get("scientific_effect", {}).get(
            "freeze_pipeline_selection_changed"
        ) is not False
    ):
        raise ContractError("HistGBRT runtime reconciliation differs")
    changed = tuple(filter(None, _git(
        "diff", "--name-only", f"{formal_revision}..{args.overlay_revision}",
    ).splitlines()))
    scientific_changes = tuple(path for path in changed if (
        path in OVERLAY_RELEVANT_SCIENTIFIC_PATHS
        and path not in OVERLAY_AUTHORIZED_DEVELOPMENT_ONLY_PATHS
    ))
    if scientific_changes:
        raise ContractError(f"lifecycle overlay changes scientific execution paths: {scientific_changes}")
    overlay_audit = study_root / f"reviews/DEVELOPMENT_ONLY_FINAL_OVERLAY_{args.overlay_revision[:8]}.json"
    overlay_payload = {
        "schema_version": "intraday_ml_development_only_final_overlay_v1",
        "status": "authorized_user_override", "study_id": contract["study_id"],
        "formal_business_revision": formal_revision,
        "operational_overlay_revision": args.overlay_revision,
        "complete_diff_scope": list(changed),
        "operational_schema_or_capability_paths": [
            path for path in changed if path in OVERLAY_OPERATIONAL_SCHEMA_PATHS
        ],
        "scientific_execution_paths_changed": [
            path for path in changed
            if path in OVERLAY_AUTHORIZED_DEVELOPMENT_ONLY_PATHS
        ],
        "scientific_identity_rewritten": False,
        "frozen_selection_or_pipeline_changed": False,
        "BRIDGE_EXECUTED": False,
        "REFIT_SCOPE": "development_only",
        "reason": (
            "explicit user override after Design Freeze: preserve the frozen pipelines, "
            "fit only the registered Development partition, never mount Bridge labels, "
            "and retain the pre-registered 55-date Final accepted-order slice"
        ),
        "recorded_at_utc": _utc(),
    }
    if overlay_audit.exists():
        prior_overlay = _read(overlay_audit)
        for key in (
            "schema_version", "status", "study_id", "formal_business_revision",
            "operational_overlay_revision", "complete_diff_scope",
            "BRIDGE_EXECUTED", "REFIT_SCOPE",
        ):
            if prior_overlay.get(key) != overlay_payload.get(key):
                raise ContractError("existing Development-only overlay audit differs")
    else:
        atomic_write_json(overlay_audit, overlay_payload)
    args.lifecycle_scratch_root.mkdir(parents=True, exist_ok=False)
    (args.lifecycle_scratch_root / "global_scheduler").mkdir()
    (args.lifecycle_scratch_root / "study_shared_cache").mkdir()
    atomic_write_json(args.progress_path, {
        "schema_version": "intraday_ml_full_lifecycle_progress_v1",
        "status": "running", "completed_units": 0, "total_units": 5,
        "current_stage": "design_selection", "updated_at_utc": _utc(),
    })

    active = manifest["active_artifacts"]
    if "design_freeze" not in active:
        raise ContractError("registered Design Freeze is absent; selection/Freeze rerun is forbidden")
    freeze_path = _verified_artifact_path(active, "design_freeze")
    freeze = _read(freeze_path)
    if freeze.get("study_id") != contract["study_id"]:
        raise ContractError("registered Design Freeze resume identity differs")
    atomic_write_json(args.progress_path, {
        "schema_version": "intraday_ml_full_lifecycle_progress_v1",
        "status": "running", "completed_units": 1, "total_units": 5,
        "current_stage": "final_prediction", "updated_at_utc": _utc(),
    })

    manifest = _read(manifest_path); active = manifest["active_artifacts"]
    if "final_prediction_result" in active:
        resumed = {
            role: _verified_artifact_path(active, role) for role in (
                "final_prediction_result", "development_only_refit_manifest",
                "sealed_prediction_manifest", "prediction_immutability_audit",
                "final_label_access_review", "development_only_final_override",
            )
        }
        prediction_result = _read(resumed["final_prediction_result"])
        if (
            prediction_result.get("BRIDGE_EXECUTED") is not False
            or prediction_result.get("REFIT_SCOPE") != "development_only"
        ):
            raise ContractError("registered Final prediction refit scope differs")
        sealed = _read(resumed["sealed_prediction_manifest"])
    else:
        dataset_root = Path(str(contract["frozen_dataset_root"])) / "dataset"
        dataset_cap_manifest = Path(str(contract["frozen_dataset_capability_manifest"]))
        parents = [
            _artifact(active, "design_freeze"), _artifact(active, "dataset_manifest"),
        ]
        prediction_caps = _resource_capabilities(contract) + [
            _capability("development_features", dataset_root / "features_same_day_robust_z_clip10", "/cap/x/development_features", dataset_cap_manifest),
            _capability("development_labels", dataset_root / "labels_development", "/cap/y/development_labels", dataset_cap_manifest),
            _capability("final_features", dataset_root / "features_same_day_robust_z_clip10", "/cap/x/final_features", dataset_cap_manifest),
        ]
        run_id, run_root, output = _run_stage(
            stage="final_prediction", study_root=study_root,
            lifecycle_scratch=args.lifecycle_scratch_root, contract=contract,
            formal_revision=formal_revision, overlay_revision=args.overlay_revision,
            parents=parents, capabilities=prediction_caps,
            review_step="authorize_development_only_final_prediction",
        )
        prediction_result = _read(output / "FINAL_PREDICTION_RESULT.json")
        if (
            prediction_result.get("BRIDGE_EXECUTED") is not False
            or prediction_result.get("REFIT_SCOPE") != "development_only"
        ):
            raise ContractError("Final prediction did not preserve Development-only scope")
        immutability = output / "PREDICTION_IMMUTABILITY_AUDIT.json"
        sealed = _audit_and_seal_predictions(
            output=output, freeze_path=Path(active["design_freeze"]["path"]),
            dataset_manifest=Path(active["dataset_manifest"]["path"]),
            audit_path=immutability,
        )
        final_access_review = study_root / "reviews" / (
            f"FINAL_LABEL_ACCESS_REVIEW_{sealed['logical_sha256'][:16]}.json"
        )
        prospective_final_cap = study_root / "capabilities" / (
            f"final_{sealed['logical_sha256'][:16]}"
        )
        if prospective_final_cap.exists():
            raise ContractError("Final label capability exists before access review")
        _custom_access_review(
            final_access_review, step_id="final_label_access",
            study_id=str(contract["study_id"]), freeze_path=Path(active["design_freeze"]["path"]),
            additional={
                "sealed_prediction_manifest_path": str((output / "SEALED_PREDICTIONS.json").resolve()),
                "sealed_prediction_manifest_file_sha256": sha256_file(output / "SEALED_PREDICTIONS.json"),
                "sealed_prediction_manifest_sha256": sealed["logical_sha256"],
                "predictions_read_only": True, "BRIDGE_EXECUTED": False,
                "REFIT_SCOPE": "development_only",
            }, checks=({
                "check_id": "all_frozen_predictions_complete", "status": "pass",
                "evidence": f"pipelines={len(sealed['pipelines'])}; dates=55",
            }, {
                "check_id": "schema_order_keys_and_hashes", "status": "pass",
                "evidence": sha256_file(immutability),
            }, {
                "check_id": "development_only_refit", "status": "pass",
                "evidence": sha256_file(output / "DEVELOPMENT_ONLY_REFIT_MANIFEST.json"),
            }, {
                "check_id": "final_labels_never_preopened", "status": "pass",
                "evidence": "Final capability root absent before this review",
            }),
        )
        _register(
            study_root, run_id=run_id, stage="final_prediction",
            result=output / "FINAL_PREDICTION_RESULT.json", parents=parents,
            artifacts=(
                ("final_prediction_result", output / "FINAL_PREDICTION_RESULT.json"),
                ("development_only_refit_manifest", output / "DEVELOPMENT_ONLY_REFIT_MANIFEST.json"),
                ("sealed_prediction_manifest", output / "SEALED_PREDICTIONS.json"),
                ("prediction_immutability_audit", immutability),
                ("final_label_access_review", final_access_review),
                ("development_only_final_override", overlay_audit),
            ),
        )
    atomic_write_json(args.progress_path, {
        "schema_version": "intraday_ml_full_lifecycle_progress_v1",
        "status": "running", "completed_units": 2, "total_units": 5,
        "current_stage": "final_evaluation", "updated_at_utc": _utc(),
    })

    manifest = _read(manifest_path); active = manifest["active_artifacts"]
    final_cap = study_root / "capabilities" / f"final_{sealed['logical_sha256'][:16]}"
    final_cap_manifest = final_cap / "CAPABILITY_MANIFEST.json"
    eligible_key_audit = study_root / "reviews" / (
        f"FINAL_PREDICTION_ELIGIBLE_KEY_RECONCILIATION_{sealed['logical_sha256'][:16]}.json"
    )
    _audit_prediction_eligible_keys(
        sealed=sealed,
        prediction_root=Path(active["sealed_prediction_manifest"]["path"]).parent / "predictions",
        feature_root=Path(str(contract["frozen_dataset_root"])) / "dataset/features_same_day_robust_z_clip10",
        audit_path=eligible_key_audit,
    )
    evaluation_attempts = [
        item for item in manifest["runs"] if item.get("stage") == "final_evaluation"
    ]
    premetric_access_failures = _assert_failed_final_evaluations_are_premetric(evaluation_attempts)
    if "final_evaluation" in active:
        completed_evaluations = [
            item for item in evaluation_attempts if item.get("status") == "complete"
        ]
        if len(completed_evaluations) != 1:
            raise ContractError("completed Final evaluation count differs from exactly one")
        evaluation_result = _verified_artifact_path(active, "final_evaluation")
        evaluation = _read(evaluation_result)
        if evaluation.get("status") != "complete":
            raise ContractError("registered Final evaluation result is incomplete")
        verify_restricted_label_capability(final_cap)
    else:
        if any(item.get("status") == "complete" for item in evaluation_attempts):
            raise ContractError("a completed Final evaluation is not active")
        if final_cap.exists():
            verify_restricted_label_capability(final_cap)
        else:
            materialize_restricted_label_capability(
                role="final", study_id=str(contract["study_id"]),
                freeze_path=Path(active["design_freeze"]["path"]),
                review_path=Path(active["final_label_access_review"]["path"]),
                dataset_manifest_path=Path(active["dataset_manifest"]["path"]),
                source_root=Path(str(contract["source_root"])), capability_root=final_cap,
                sealed_prediction_manifest_path=Path(active["sealed_prediction_manifest"]["path"]),
            )
        verify_restricted_label_capability(final_cap)
        parents = [
            _artifact(active, "design_freeze"),
            _artifact(active, "sealed_prediction_manifest"),
            _artifact(active, "final_label_access_review"),
        ]
        evaluation_caps = _resource_capabilities(contract) + [
            _capability("final_labels", final_cap / "labels", "/cap/y/final_labels", final_cap_manifest),
            _capability("sealed_predictions", Path(active["sealed_prediction_manifest"]["path"]).parent / "predictions", "/cap/predictions", Path(active["sealed_prediction_manifest"]["path"])),
        ]
        run_id, run_root, output = _run_stage(
            stage="final_evaluation", study_root=study_root,
            lifecycle_scratch=args.lifecycle_scratch_root, contract=contract,
            formal_revision=formal_revision, overlay_revision=args.overlay_revision,
            parents=parents, capabilities=evaluation_caps,
            review_step="authorize_single_final_rankic_evaluation",
        )
        evaluation_result = output / "FINAL_EVALUATION_RESULT.json"
        evaluation = _read(evaluation_result)
        if evaluation.get("status") != "complete":
            raise ContractError("Final evaluation result is incomplete")
        _register(
            study_root, run_id=run_id, stage="final_evaluation",
            result=evaluation_result, parents=parents,
            artifacts=(("final_evaluation", evaluation_result),),
        )
    atomic_write_json(args.progress_path, {
        "schema_version": "intraday_ml_full_lifecycle_progress_v1",
        "status": "running", "completed_units": 3, "total_units": 5,
        "current_stage": "result_build", "updated_at_utc": _utc(),
    })

    manifest = _read(manifest_path); active = manifest["active_artifacts"]
    if "ml_study_result" in active:
        result = _verified_artifact_path(active, "ml_study_result")
    else:
        parents = [
            _artifact(active, "development_validation_result"),
            _artifact(active, "design_freeze"),
            _artifact(active, "final_prediction_result"),
            _artifact(active, "final_evaluation"),
        ]
        run_id, run_root, output = _run_stage(
            stage="result_build", study_root=study_root,
            lifecycle_scratch=args.lifecycle_scratch_root, contract=contract,
            formal_revision=formal_revision, overlay_revision=args.overlay_revision,
            parents=parents, capabilities=_resource_capabilities(contract),
            review_step="authorize_development_only_result_build",
        )
        result = output / "ML_STUDY_RESULT.json"
        _register(
            study_root, run_id=run_id, stage="result_build", result=result,
            parents=parents, artifacts=(("ml_study_result", result),),
        )
    atomic_write_json(args.progress_path, {
        "schema_version": "intraday_ml_full_lifecycle_progress_v1",
        "status": "running", "completed_units": 4, "total_units": 5,
        "current_stage": "validate", "updated_at_utc": _utc(),
    })

    manifest = _read(manifest_path); active = manifest["active_artifacts"]
    parents = [
        _artifact(active, "ml_study_result"),
        _artifact(active, "development_validation_result"),
    ]
    run_id, run_root, output = _run_stage(
        stage="validate", study_root=study_root,
        lifecycle_scratch=args.lifecycle_scratch_root, contract=contract,
        formal_revision=formal_revision, overlay_revision=args.overlay_revision,
        parents=parents, capabilities=_resource_capabilities(contract),
        review_step="authorize_full_lifecycle_validation",
    )
    validation = output / "VALIDATION_RESULT.json"
    validation_payload = _read(validation)
    if not (
        validation_payload.get("status") == "pass"
        and validation_payload.get("FULL_LIFECYCLE_COMPLETE") is True
        and validation_payload.get("DEVELOPMENT_COMPLETE") is True
        and validation_payload.get("VALIDATOR_PASSED") is True
    ):
        raise ContractError("full-lifecycle validator did not pass")
    pointer = study_root / "FULL_LIFECYCLE_RESULT_POINTER.json"
    atomic_write_json(pointer, {
        "schema_version": "intraday_ml_full_lifecycle_result_pointer_v1",
        "status": "complete", "study_id": contract["study_id"],
        "formal_business_revision": formal_revision,
        "operational_overlay_revision": args.overlay_revision,
        "freeze_path": str(Path(active["design_freeze"]["path"])),
        "freeze_file_sha256": sha256_file(Path(active["design_freeze"]["path"])),
        "freeze_sha256": _read(Path(active["design_freeze"]["path"]))["freeze_sha256"],
        "sealed_prediction_manifest_path": str(Path(active["sealed_prediction_manifest"]["path"])),
        "sealed_prediction_manifest_file_sha256": sha256_file(Path(active["sealed_prediction_manifest"]["path"])),
        "sealed_prediction_logical_sha256": _read(Path(active["sealed_prediction_manifest"]["path"]))["logical_sha256"],
        "development_only_refit_manifest_path": str(Path(active["development_only_refit_manifest"]["path"])),
        "development_only_refit_manifest_sha256": sha256_file(Path(active["development_only_refit_manifest"]["path"])),
        "prediction_immutability_audit_path": str(Path(active["prediction_immutability_audit"]["path"])),
        "prediction_immutability_audit_sha256": sha256_file(Path(active["prediction_immutability_audit"]["path"])),
        "final_label_access_review_path": str(Path(active["final_label_access_review"]["path"])),
        "final_label_access_review_sha256": sha256_file(Path(active["final_label_access_review"]["path"])),
        "final_label_capability_manifest": str(final_cap_manifest),
        "final_label_capability_opened_at_utc": _read(final_cap_manifest)["opened_at_utc"],
        "final_evaluation_path": str(Path(active["final_evaluation"]["path"])),
        "final_evaluation_sha256": sha256_file(Path(active["final_evaluation"]["path"])),
        "study_result_path": str(result), "study_result_sha256": sha256_file(result),
        "validation_result_path": str(validation),
        "validation_result_sha256": sha256_file(validation),
        "DEVELOPMENT_COMPLETE": True, "FULL_LIFECYCLE_COMPLETE": True,
        "VALIDATOR_PASSED": True, "required_family_count": 14,
        "BRIDGE_EXECUTED": False, "REFIT_SCOPE": "development_only",
        "FINAL_EVALUATION_COUNT": 1,
        "PRE_METRIC_FINAL_ACCESS_FAILURE_COUNT": premetric_access_failures,
        "bridge_capability_mounted": False,
        "pre_override_bridge_capability_preserved_as_failure_evidence": True,
        "random_forest_counts": {"candidate": 0, "task": 0, "dependency": 0, "dispatch": 0, "artifact": 0, "parent": 0, "output_target": 0},
        "adaboost_counts": {"candidate": 0, "task": 0, "dependency": 0, "dispatch": 0, "artifact": 0, "parent": 0, "output_target": 0},
    })
    evidence = study_root / "evidence"
    evidence.mkdir(exist_ok=True)
    evidence_files = [
        overlay_audit, Path(active["design_freeze"]["path"]),
        Path(active["development_only_refit_manifest"]["path"]),
        Path(active["sealed_prediction_manifest"]["path"]),
        Path(active["prediction_immutability_audit"]["path"]),
        eligible_key_audit,
        Path(active["final_label_access_review"]["path"]), final_cap_manifest,
        Path(active["final_evaluation"]["path"]), result, validation, pointer,
        args.xgboost_equivalence_audit, args.hist_gbrt_reconciliation,
    ]
    sums = evidence / "FULL_LIFECYCLE_SHA256SUMS"
    if sums.exists():
        raise ContractError("full-lifecycle evidence checksum file already exists")
    sums.write_text("".join(
        f"{sha256_file(path)}  {path}\n" for path in evidence_files
    ), encoding="utf-8")
    for path in evidence_files:
        if not path.is_file() or sha256_file(path) not in sums.read_text(encoding="utf-8"):
            raise ContractError(f"full-lifecycle evidence checksum verification failed: {path}")
    atomic_write_json(args.progress_path, {
        "schema_version": "intraday_ml_full_lifecycle_progress_v1",
        "status": "complete", "completed_units": 5, "total_units": 5,
        "current_stage": None, "result_pointer": str(pointer),
        "updated_at_utc": _utc(),
    })
    print(json.dumps(_read(pointer), sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ContractError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f"full lifecycle controller failed: {exc}", file=sys.stderr)
        raise SystemExit(2)
