"""Four-stage capability orchestration, prediction sealing, and Final evaluation."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from .artifacts import atomic_write_json, sha256_file, update_study_manifest, verify_declared_artifact
from .bootstrap import derive_seed, mbb_indices
from .contracts import ContractError
from .freeze import CapabilityError, authorize_label_role, build_design_freeze, require_advance_review


DEVELOPMENT_BATCHES = (
    "protocol_core", "raw_linear", "structural_predictive", "nonlinear", "advanced_sparse",
    "autoencoder", "structural_diagnosis", "combinations_portfolios", "attribution", "pbo",
)
STAGES = ("development", "freeze", "final_prediction", "final_evaluation")


def new_run_identity(study_root: Path, *, stage: str, revision: str, now: datetime | None = None) -> tuple[str, Path]:
    if stage not in STAGES and stage not in DEVELOPMENT_BATCHES:
        raise ContractError(f"unknown frozen stage/batch: {stage}")
    instant = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    run_id = f"{stage}_{instant}_{revision[:8]}"
    run_root = study_root / "runs" / run_id
    if run_root.exists():
        raise ContractError("RUN_ROOT must be unique and absent")
    return run_id, run_root


def register_terminated_run(
    study_root: Path,
    *,
    expected_manifest_sha256: str,
    run_id: str,
    stage: str,
    status: str,
    result_path: Path,
    parent_artifacts: Sequence[Mapping[str, Any]],
    artifacts: Sequence[Mapping[str, Any]],
    validator_passed: bool,
) -> str:
    if status not in {"complete", "failed", "oom", "terminated"}:
        raise ContractError("run status is not terminal")
    for item in (*parent_artifacts, *artifacts):
        verify_declared_artifact(item)
    if not result_path.is_file():
        raise ContractError("terminated run result/failure evidence is missing")
    record = {
        "run_id": run_id, "stage": stage, "status": status, "result_path": str(result_path.resolve()),
        "result_sha256": sha256_file(result_path), "parent_artifacts": list(parent_artifacts),
        "artifacts": list(artifacts), "validator_passed": bool(validator_passed),
        "eligible_as_parent": status == "complete" and validator_passed,
        "registered_at_utc": datetime.now(timezone.utc).isoformat(),
    }

    def mutate(manifest: dict[str, Any]) -> None:
        if any(item["run_id"] == run_id for item in manifest["runs"]):
            raise ContractError("run_id is already registered; corrections must supersede")
        manifest["runs"].append(record)
        if record["eligible_as_parent"]:
            for artifact in artifacts:
                role = artifact["role"]
                if role in manifest["active_artifacts"]:
                    raise ContractError(f"active artifact role has an unsuperseded producer: {role}")
                manifest["active_artifacts"][role] = artifact

    return update_study_manifest(study_root, expected_sha256=expected_manifest_sha256, mutate=mutate)


def freeze_design(payload: Mapping[str, Any], automatic_review: Mapping[str, Any], output_path: Path) -> dict[str, Any]:
    require_advance_review(automatic_review, expected_step="design_freeze")
    frozen = build_design_freeze(payload)
    atomic_write_json(output_path, frozen)
    return frozen


def seal_prediction_files(freeze: Mapping[str, Any], prediction_files: Mapping[str, Path], output_path: Path) -> dict[str, Any]:
    expected = tuple(freeze["final_pipelines"])
    if set(prediction_files) != set(expected):
        raise CapabilityError("all and only frozen Final pipelines must be generated before label access")
    items = []
    for pipeline in expected:
        path = prediction_files[pipeline]
        if not path.is_file():
            raise CapabilityError(f"Final prediction is absent: {pipeline}")
        items.append({"pipeline_id": pipeline, "path": str(path.resolve()), "sha256": sha256_file(path)})
    manifest = {
        "schema_version": "intraday_ml_sealed_predictions_v1", "freeze_sha256": freeze["freeze_sha256"],
        "pipelines": items, "sealed_at_utc": datetime.now(timezone.utc).isoformat(), "sealed": True,
    }
    manifest["logical_sha256"] = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    atomic_write_json(output_path, manifest)
    return manifest


def final_primary_test(daily_rankic: Sequence[float], *, replicates: int = 10000) -> dict[str, Any]:
    values = np.asarray(daily_rankic, dtype=np.float64)
    if values.ndim != 1 or values.size < 5 or not np.isfinite(values).all():
        raise ContractError("Final primary RankIC series is invalid")
    observed = float(values.mean())
    seed = derive_seed("final_primary_mbb", fold="final", candidate="primary", replicate="all")
    indices = mbb_indices(values.size, block_length=5, replicates=replicates, seed=seed)
    centered_means = (values - observed)[indices].mean(axis=1)
    p_value = float((1 + np.count_nonzero(centered_means >= observed)) / (replicates + 1))
    distribution = values[indices].mean(axis=1)
    q025, q975 = np.quantile(distribution, (0.025, 0.975), method="linear")
    return {
        "hypothesis": "H0_mean_daily_rankic_le_0", "observed_mean": observed, "one_sided_p": p_value,
        "basic_95_ci": [float(2 * observed - q975), float(2 * observed - q025)],
        "success": observed > 0 and p_value < 0.05, "block_length": 5, "replicates": replicates,
        "indices_sha256": hashlib.sha256(indices.astype("<i8").tobytes()).hexdigest(),
    }


def evaluate_final_test(
    freeze: Mapping[str, Any], sealed_manifest: Mapping[str, Any], access_review: Mapping[str, Any],
    daily_rankic: Sequence[float], access_log: Path, *, replicates: int = 10000,
) -> dict[str, Any]:
    authorize_label_role("final", freeze=freeze, review=access_review)
    if not sealed_manifest.get("sealed") or access_review["sealed_prediction_manifest_sha256"] != sealed_manifest.get("logical_sha256"):
        raise CapabilityError("sealed prediction manifest identity mismatch")
    access_log.parent.mkdir(parents=True, exist_ok=True)
    if access_log.exists() and access_log.stat().st_size:
        raise CapabilityError("pristine Final labels were already accessed")
    with access_log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"accessed_at_utc": datetime.now(timezone.utc).isoformat(), "reason": "evaluate_frozen_final_primary", "freeze_sha256": freeze["freeze_sha256"]}) + "\n")
        handle.flush()
    return final_primary_test(daily_rankic, replicates=replicates)
