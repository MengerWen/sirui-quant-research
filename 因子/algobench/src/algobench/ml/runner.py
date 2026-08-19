"""Four-stage capability orchestration, prediction sealing, and Final evaluation."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from .artifacts import atomic_write_json, sha256_file, verify_declared_artifact
from .bootstrap import derive_seed, mbb_indices
from .contracts import ContractError
from .deterministic_reducer import load_task_shard
from .freeze import CapabilityError, authorize_label_role, build_design_freeze, require_advance_review
from .registry import _append_registry_event_unlocked, _exclusive_lock, write_registry_snapshots
from .metrics import daily_rankic
from .preprocessing import minimum_cross_section_count
from .task_graph import TaskGraph
from .development_dag import NO_RF_MODEL_STAGE_FAMILIES


def execute_unified_development(*args: Any, **kwargs: Any):
    """Shared-runner entrypoint for the single-scheduler family framework."""

    from .family_execution import run_unified_family_execution

    return run_unified_family_execution(*args, **kwargs)


DEVELOPMENT_BATCHES = (
    "protocol_core", "raw_linear", "structural_predictive", "nonlinear", "advanced_sparse",
    "autoencoder", "structural_diagnosis", "combinations_portfolios", "attribution", "pbo",
)
NO_RF_STAGE_FAMILIES = NO_RF_MODEL_STAGE_FAMILIES
STAGES = ("development", "freeze", "final_prediction", "final_evaluation")
DEVELOPMENT_INFRASTRUCTURE_STAGES = (
    "source_preflight", "dataset_build", "attribution_inputs", "pbo_inputs", "development_review",
    "development_result_build", "development_validate", "result_build", "validate",
)


def verified_task_shard_parents(
    graph: TaskGraph,
    shard_roots: Mapping[str, Path],
    *,
    producer_run_id: str,
) -> tuple[dict[str, Any], ...]:
    """Promote only fully committed, hash-verified task shards to parent records."""

    if set(shard_roots) != set(graph.task_ids):
        raise ContractError("task shard parent inventory is incomplete")
    parents = []
    for task_id in graph.task_ids:
        shard = load_task_shard(Path(shard_roots[task_id]), graph.task(task_id))
        parents.append({
            "role": f"task_shard:{task_id}",
            "producer_run_id": producer_run_id,
            "path": str(shard.manifest_path.resolve()),
            "sha256": shard.manifest_sha256,
        })
    return tuple(parents)


def new_run_identity(study_root: Path, *, stage: str, revision: str, now: datetime | None = None) -> tuple[str, Path]:
    if (
        stage not in STAGES
        and stage not in DEVELOPMENT_BATCHES
        and stage not in DEVELOPMENT_INFRASTRUCTURE_STAGES
    ):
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
    supersedes_run_id: str | None = None,
    supersede_reason: str | None = None,
) -> str:
    if status not in {"complete", "failed", "oom", "terminated"}:
        raise ContractError("run status is not terminal")
    for item in (*parent_artifacts, *artifacts):
        verify_declared_artifact(item)
    if not result_path.is_file():
        raise ContractError("terminated run result/failure evidence is missing")
    result_artifacts = [
        item for item in artifacts
        if Path(str(item.get("path", ""))).resolve() == result_path.resolve()
    ]
    result_sha256 = (
        str(result_artifacts[0]["sha256"])
        if len(result_artifacts) == 1 else sha256_file(result_path)
    )
    record = {
        "run_id": run_id, "stage": stage, "status": status, "result_path": str(result_path.resolve()),
        "result_sha256": result_sha256, "parent_artifacts": list(parent_artifacts),
        "artifacts": list(artifacts), "validator_passed": bool(validator_passed),
        "eligible_as_parent": status == "complete" and validator_passed,
        "parent_eligibility_scope": (
            "design_freeze_only" if stage == "development_validate"
            else "development_internal_only" if stage in {
                "source_preflight", "dataset_build", *DEVELOPMENT_BATCHES,
                "attribution_inputs", "pbo_inputs",
                "development_review", "development_result_build",
            }
            else "full_lifecycle_only"
        ),
        "registered_at_utc": datetime.now(timezone.utc).isoformat(),
        "supersedes_run_id": supersedes_run_id, "supersede_reason": supersede_reason,
    }
    if (supersedes_run_id is None) != (supersede_reason is None):
        raise ContractError("superseding correction requires both run id and reason")
    manifest_path = study_root / "STUDY_MANIFEST.json"
    registry_path = study_root / "registry.jsonl"
    with _exclusive_lock(study_root / ".study.lock"):
        if sha256_file(manifest_path) != expected_manifest_sha256:
            raise ContractError("study manifest compare-and-swap hash mismatch")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("schema_version") == "intraday_ml_no_rf_study_manifest_v1":
            from .no_rf_contract import contains_adaboost, contains_random_forest

            if contains_random_forest((*parent_artifacts, *artifacts)):
                raise ContractError("random_forest artifact/parent is forbidden in no-RF study")
            result_payload = json.loads(result_path.read_text(encoding="utf-8"))
            if contains_random_forest(result_payload):
                raise ContractError("random_forest result is forbidden in no-RF study")
            required_families = set(manifest["required_family_inventory"])
            if (
                "adaboost" not in required_families
                and contains_adaboost((*parent_artifacts, *artifacts, result_payload))
            ):
                raise ContractError("adaboost artifact/parent/result is forbidden in this study")
            family_inventory = tuple(
                family for family in NO_RF_STAGE_FAMILIES.get(stage, ())
                if family in required_families
            )
            record["family_inventory"] = list(family_inventory)
            record["study_identity"] = manifest["identities"]["study_identity"]
            record["random_forest_artifact_count"] = 0
        if any(item["run_id"] == run_id for item in manifest["runs"]):
            raise ContractError("run_id is already registered; corrections must supersede")
        if supersedes_run_id is not None:
            old = [item for item in manifest["runs"] if item["run_id"] == supersedes_run_id]
            if len(old) != 1:
                raise ContractError("superseded run does not exist exactly once")
            old[0]["superseded_by_run_id"] = run_id
        manifest["runs"].append(record)
        if record["eligible_as_parent"]:
            for artifact in artifacts:
                role = artifact["role"]
                if role in manifest["active_artifacts"]:
                    current = manifest["active_artifacts"][role]
                    if supersedes_run_id is None or current["producer_run_id"] != supersedes_run_id:
                        raise ContractError(f"active artifact role has an unsuperseded producer: {role}")
                manifest["active_artifacts"][role] = artifact
        updated = atomic_write_json(manifest_path, manifest)
        _append_registry_event_unlocked(registry_path, {
            "study_id": manifest["study_id"], "run_id": run_id, "stage": stage,
            "status": status, "result_sha256": record["result_sha256"],
            "validator_passed": bool(validator_passed), "supersedes_run_id": supersedes_run_id,
        })
    write_registry_snapshots(registry_path)
    return updated


def freeze_design(payload: Mapping[str, Any], automatic_review: Mapping[str, Any], output_path: Path) -> dict[str, Any]:
    require_advance_review(automatic_review, expected_step="design_freeze")
    frozen = build_design_freeze(payload)
    atomic_write_json(output_path, frozen)
    return frozen


def seal_prediction_files(
    freeze: Mapping[str, Any], prediction_files: Mapping[str, Path], output_path: Path,
    *, auxiliary_files: Mapping[str, Path] | None = None,
) -> dict[str, Any]:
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
        "auxiliary_artifacts": [
            {"role": role, "path": str(path.resolve()), "sha256": sha256_file(path)}
            for role, path in sorted((auxiliary_files or {}).items())
        ],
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


def final_single_factor_by(
    daily_rankic_matrix: np.ndarray, factor_names: Sequence[str], *, replicates: int = 10000,
) -> dict[str, Any]:
    matrix = np.asarray(daily_rankic_matrix, dtype=np.float64)
    if matrix.ndim != 2 or matrix.shape[1] != 127 or len(factor_names) != 127 or matrix.shape[0] < 5 or not np.isfinite(matrix).all():
        raise ContractError("Final signed single-factor RankIC matrix differs")
    if replicates != 10000:
        raise ContractError("formal signed single-factor MBB requires 10000 replicates")
    seed = derive_seed("final_single_factor_mbb", fold="final", candidate="signed_127", replicate="all")
    indices = mbb_indices(matrix.shape[0], block_length=5, replicates=replicates, seed=seed)
    observed = matrix.mean(axis=0)
    raw_p: dict[str, float] = {}
    for column, name in enumerate(factor_names):
        centered = matrix[:, column] - observed[column]
        null_means = centered[indices].mean(axis=1)
        raw_p[str(name)] = float((1 + np.count_nonzero(null_means >= observed[column])) / (replicates + 1))
    ordered = sorted(raw_p, key=lambda name: (raw_p[name], name))
    harmonic = sum(1.0 / value for value in range(1, 128))
    q_values: dict[str, float] = {}
    running = 1.0
    for offset in range(126, -1, -1):
        name = ordered[offset]
        running = min(running, 127 * harmonic * raw_p[name] / (offset + 1))
        q_values[name] = float(min(1.0, running))
    q_values = {name: q_values[name] for name in factor_names}
    return {
        "method": "Benjamini-Yekutieli", "q": 0.05, "block_length": 5,
        "replicates": replicates, "raw_one_sided_p": raw_p, "q_values": q_values,
        "discoveries": [name for name in factor_names if q_values[name] <= 0.05],
        "bh_sensitivity_only": True,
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
        os.fsync(handle.fileno())
    return final_primary_test(daily_rankic, replicates=replicates)


def evaluate_sealed_prediction_parquets(
    freeze: Mapping[str, Any],
    sealed_manifest: Mapping[str, Any],
    access_review: Mapping[str, Any],
    *,
    prediction_root: Path,
    final_label_root: Path,
    access_log: Path,
    replicates: int = 10000,
) -> dict[str, Any]:
    """Verify sealed predictions, first-open Final labels, then evaluate.

    No label file is resolved or opened until all freeze/review/prediction hashes
    have passed and the pristine access event has been durably appended.
    """
    authorize_label_role("final", freeze=freeze, review=access_review)
    if sealed_manifest.get("freeze_sha256") != freeze.get("freeze_sha256"):
        raise CapabilityError("sealed predictions do not reference the frozen design")
    if (
        not sealed_manifest.get("sealed")
        or access_review.get("sealed_prediction_manifest_sha256") != sealed_manifest.get("logical_sha256")
    ):
        raise CapabilityError("sealed prediction manifest identity mismatch")
    expected = tuple(freeze["final_pipelines"])
    entries = sealed_manifest.get("pipelines", [])
    if tuple(item.get("pipeline_id") for item in entries) != expected:
        raise CapabilityError("sealed pipeline order/completeness differs from design freeze")
    prediction_paths: dict[str, Path] = {}
    for item in entries:
        declared = Path(str(item["path"]))
        path = declared if declared.is_file() else prediction_root / declared.name
        if not path.is_file() or sha256_file(path) != item.get("sha256"):
            raise CapabilityError(f"sealed prediction hash differs: {item.get('pipeline_id')}")
        prediction_paths[str(item["pipeline_id"])] = path
    factor_names = tuple(freeze.get("single_factor_order", ()))
    factor_prediction_path = None
    if factor_names:
        if len(factor_names) != 127 or set(factor_names) != set(freeze["single_factor_signs"]) or set(freeze["single_factor_signs"].values()) - {-1, 1}:
            raise CapabilityError("frozen single-factor signs differ")
        auxiliary = [
            item for item in sealed_manifest.get("auxiliary_artifacts", [])
            if item.get("role") == "signed_single_factor_scores"
        ]
        if len(auxiliary) != 1:
            raise CapabilityError("sealed signed single-factor score artifact is absent/duplicated")
        declared = Path(str(auxiliary[0]["path"]))
        factor_prediction_path = declared if declared.is_file() else prediction_root / declared.name
        if not factor_prediction_path.is_file() or sha256_file(factor_prediction_path) != auxiliary[0].get("sha256"):
            raise CapabilityError("sealed signed single-factor score hash differs")

    access_log.parent.mkdir(parents=True, exist_ok=True)
    if access_log.exists() and access_log.stat().st_size:
        raise CapabilityError("pristine Final labels were already accessed")
    with access_log.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "accessed_at_utc": datetime.now(timezone.utc).isoformat(),
            "reason": "evaluate_all_frozen_final_pipelines",
            "freeze_sha256": freeze["freeze_sha256"],
            "sealed_prediction_logical_sha256": sealed_manifest["logical_sha256"],
        }, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())

    daily_by_pipeline: dict[str, list[float]] = {}
    coverage: dict[str, dict[str, int]] = {}
    joined_outputs: list[pd.DataFrame] = []
    common_dates: tuple[str, ...] | None = None
    for pipeline in expected:
        prediction = pd.read_parquet(prediction_paths[pipeline])
        required = {"date", "code", "continuous_score", "prediction_valid"}
        if not required.issubset(prediction) or prediction.duplicated(["date", "code"]).any():
            raise ContractError(f"Final prediction schema/keys invalid: {pipeline}")
        dates = tuple(sorted(prediction["date"].astype(str).unique()))
        if common_dates is None:
            common_dates = dates
        elif dates != common_dates:
            raise ContractError("Final pipeline date coverage is not aligned")
        daily: list[float] = []
        rows = 0
        for value in dates:
            pred_day = prediction.loc[prediction["date"].astype(str) == value].copy()
            # This is the first point at which a Final label path is touched.
            label_path = final_label_root / f"date={value}.parquet"
            if not label_path.is_file():
                raise ContractError(f"Final label shard is absent: {value}")
            label = pd.read_parquet(label_path, columns=["date", "code", "raw_return"])
            if label.duplicated(["date", "code"]).any():
                raise ContractError(f"Final label keys are duplicated: {value}")
            # Sealed predictions contain exactly the pre-label eligible feature
            # rows.  The Final label shard contains the full daily universe, so
            # label-only rows are expected and must not force prediction changes.
            joined = pred_day.merge(label, on=["date", "code"], how="left", indicator=True, validate="one_to_one")
            if not joined["_merge"].eq("both").all():
                raise ContractError(f"sealed Final prediction key lacks a label: {pipeline}/{value}")
            valid = joined["prediction_valid"].astype(bool) & np.isfinite(joined["raw_return"])
            if int(valid.sum()) < minimum_cross_section_count(len(joined)):
                raise ContractError(f"Final data-valid coverage failed: {pipeline}/{value}")
            score = joined.loc[valid, "continuous_score"].to_numpy(dtype=np.float64)
            target = joined.loc[valid, "raw_return"].to_numpy(dtype=np.float64)
            if not np.isfinite(score).all() or np.ptp(score) <= 1e-12:
                raise ContractError(f"Final score invalid/nonvarying: {pipeline}/{value}")
            daily.append(daily_rankic(score, target))
            rows += len(joined)
            joined_outputs.append(joined.assign(pipeline_id=pipeline).drop(columns="_merge"))
        daily_by_pipeline[pipeline] = daily
        coverage[pipeline] = {"dates": len(dates), "rows": rows}
    primary = str(freeze["primary_pipeline"])
    if primary not in daily_by_pipeline:
        raise ContractError("frozen primary pipeline is absent from sealed predictions")
    single_factor = None
    if factor_prediction_path is not None:
        factor_scores = pd.read_parquet(factor_prediction_path)
        if not {"date", "code", *factor_names}.issubset(factor_scores) or factor_scores.duplicated(["date", "code"]).any():
            raise ContractError("signed single-factor prediction schema/keys differ")
        factor_daily: list[list[float]] = []
        for value in common_dates or ():
            score_day = factor_scores.loc[factor_scores["date"].astype(str) == value]
            labels = pd.read_parquet(final_label_root / f"date={value}.parquet", columns=["date", "code", "raw_return"])
            joined = score_day.merge(labels, on=["date", "code"], how="inner", validate="one_to_one")
            if len(joined) != len(score_day):
                raise ContractError(f"signed single-factor Final key coverage differs: {value}")
            valid = np.isfinite(joined["raw_return"].to_numpy(dtype=np.float64))
            factor_daily.append([
                daily_rankic(
                    joined.loc[valid, name].to_numpy(dtype=np.float64),
                    joined.loc[valid, "raw_return"].to_numpy(dtype=np.float64),
                ) for name in factor_names
            ])
        single_factor = final_single_factor_by(np.asarray(factor_daily), factor_names)
    result = {
        "schema_version": "intraday_ml_final_evaluation_v1",
        "status": "complete",
        "primary_pipeline": primary,
        "primary_test": final_primary_test(daily_by_pipeline[primary], replicates=replicates),
        "daily_rankic": daily_by_pipeline,
        "coverage": coverage,
        "secondary_benchmarks_are_descriptive": True,
        "final_labels_first_opened_after_seal_validation": True,
        "signed_single_factor_by": single_factor,
    }
    result["joined_frame"] = pd.concat(joined_outputs, ignore_index=True)
    return result
