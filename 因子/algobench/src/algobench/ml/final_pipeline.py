"""Freeze-bound Bridge refit and label-blind sealed Final prediction."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

import joblib
import numpy as np
import pandas as pd

from .artifacts import atomic_write_json, sha256_file
from .contracts import ContractError
from .data import atomic_write_parquet
from .freeze import authorize_label_role
from .model_adapters import PredictiveCandidate, fit_checkpoint_group
from .preprocessing import transform_target_day
from .runner import seal_prediction_files
from .weights import date_balanced_decay_weights


MODEL_SEEDS = (20260804, 20260817, 20260831)
STOCHASTIC_FAMILIES = {
    "random_forest", "adaboost", "lightgbm", "xgboost", "ae_ridge", "raw_plus_ae_ridge",
}


def _day_path(root: Path, value: str) -> Path:
    return root / f"date={value}.parquet"


def _read_feature_day(root: Path, value: str, feature_ids: Sequence[str]) -> pd.DataFrame:
    path = _day_path(root, value)
    if not path.is_file():
        raise ContractError(f"frozen fit/prediction feature shard missing: {value}")
    frame = pd.read_parquet(path, columns=[
        "date", "code", "all_alpha_features_missing", "alpha_feature_valid_count", *feature_ids,
    ])
    if frame.duplicated(["date", "code"]).any() or not np.isfinite(frame[list(feature_ids)]).all().all():
        raise ContractError(f"frozen feature shard schema/values invalid: {value}")
    return frame


def _read_fit_day(
    feature_root: Path,
    label_root: Path,
    value: str,
    feature_ids: Sequence[str],
    *,
    bridge: bool,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    features = _read_feature_day(feature_root, value, feature_ids)
    label_path = _day_path(label_root, value)
    if not label_path.is_file():
        raise ContractError(f"frozen fit label shard missing: {value}")
    labels = pd.read_parquet(label_path)
    if labels.duplicated(["date", "code"]).any() or "raw_return" not in labels:
        raise ContractError(f"frozen fit label schema invalid: {value}")
    joined = features.merge(labels, on=["date", "code"], how="outer", indicator=True, validate="one_to_one")
    if not joined["_merge"].eq("both").all():
        raise ContractError(f"frozen fit X/y keys differ: {value}")
    if bridge:
        target = transform_target_day(
            joined["raw_return"].to_numpy(dtype=np.float64), n_source_x_rows=len(joined),
        ).values
        label_valid = np.isfinite(joined["raw_return"].to_numpy(dtype=np.float64))
    else:
        if "target_mad_z" not in joined or "label_valid" not in joined:
            raise ContractError(f"Development fit label fields absent: {value}")
        target = joined["target_mad_z"].to_numpy(dtype=np.float64)
        label_valid = joined["label_valid"].astype(bool).to_numpy()
    eligible = (~joined["all_alpha_features_missing"].astype(bool).to_numpy()) & label_valid
    return (
        joined[list(feature_ids)].to_numpy(dtype=np.float64)[eligible],
        target[eligible],
        joined["code"].astype(str).to_numpy()[eligible],
        np.full(int(eligible.sum()), date.fromisoformat(value), dtype=object),
    )


def _candidate_from_spec(pipeline_id: str, spec: Mapping[str, Any]) -> PredictiveCandidate:
    required = {"candidate_id", "family", "base_id", "half_life_H", "hyperparameters", "checkpoint", "candidate_order"}
    if set(spec) != required:
        raise ContractError(f"frozen pipeline spec fields differ: {pipeline_id}")
    return PredictiveCandidate(
        str(spec["candidate_id"]), str(spec["family"]), str(spec["base_id"]),
        int(spec["half_life_H"]), dict(spec["hyperparameters"]),
        None if spec["checkpoint"] is None else int(spec["checkpoint"]),
        int(spec["candidate_order"]),
    )


def fit_bridge_and_generate_final_predictions(
    freeze: Mapping[str, Any],
    bridge_review: Mapping[str, Any],
    dataset_manifest_path: Path,
    *,
    development_feature_root: Path,
    development_label_root: Path,
    bridge_feature_root: Path,
    bridge_label_root: Path,
    final_feature_root: Path,
    output_root: Path,
    ae_device: str = "cpu",
    pspline_gram_row_block_size: int | None = None,
) -> dict[str, Any]:
    authorize_label_role("bridge", freeze=freeze, review=bridge_review)
    if bridge_review.get("freeze_sha256") not in {None, freeze.get("freeze_sha256")}:
        raise ContractError("Bridge review references a different design freeze")
    manifest = json.loads(dataset_manifest_path.read_text(encoding="utf-8"))
    feature_ids = tuple(manifest.get("feature_ids", []))
    if len(feature_ids) != 127:
        raise ContractError("Final fit feature inventory differs")
    specs = freeze.get("pipeline_specs")
    if not isinstance(specs, Mapping) or set(specs) != set(freeze["final_pipelines"]):
        raise ContractError("design freeze lacks exact specs for all Final pipelines")
    accepted = tuple(str(item) for item in manifest["accepted_dates"])
    development_dates = tuple(item for item in accepted if item <= "2026-03-20")
    bridge_dates = tuple(item for item in accepted if "2026-03-30" <= item <= "2026-03-31")
    final_dates = tuple(
        item for item in accepted if "2026-04-01" <= item <= "2026-06-30"
    )[:55]
    if len(development_dates) != 292 or len(bridge_dates) != 2 or len(final_dates) != 55:
        raise ContractError("Development/Bridge/Final accepted-date partition differs")

    fit_x: list[np.ndarray] = []
    fit_y: list[np.ndarray] = []
    row_dates: list[np.ndarray] = []
    for value in development_dates:
        x, y, _, dates = _read_fit_day(
            development_feature_root, development_label_root, value, feature_ids, bridge=False,
        )
        fit_x.append(x); fit_y.append(y); row_dates.append(dates)
    for value in bridge_dates:
        x, y, _, dates = _read_fit_day(
            bridge_feature_root, bridge_label_root, value, feature_ids, bridge=True,
        )
        fit_x.append(x); fit_y.append(y); row_dates.append(dates)
    x_train = np.vstack(fit_x)
    y_train = np.concatenate(fit_y)
    train_dates = np.concatenate(row_dates)
    base_rows = freeze.get("pipeline_base_configs")
    if not isinstance(base_rows, Mapping) or set(base_rows) != set(freeze["final_pipelines"]):
        raise ContractError("design freeze lacks exact base config rows")

    model_root = output_root / "bridge_fit/models"
    prediction_root = output_root / "predictions"
    model_root.mkdir(parents=True, exist_ok=True)
    prediction_root.mkdir(parents=True, exist_ok=True)
    prediction_files: dict[str, Path] = {}
    fit_records: list[dict[str, Any]] = []
    for pipeline_id in freeze["final_pipelines"]:
        candidate = _candidate_from_spec(str(pipeline_id), specs[pipeline_id])
        weights = date_balanced_decay_weights(
            train_dates.tolist(), np.ones(len(train_dates), dtype=bool), half_life=candidate.half_life,
        ).values
        seeds = MODEL_SEEDS if candidate.family in STOCHASTIC_FAMILIES else MODEL_SEEDS[:1]
        models = []
        for seed in seeds:
            fitted = fit_checkpoint_group(
                (candidate,), x_train, y_train, weights, row_dates=train_dates,
                seed=seed, frozen_base_row=base_rows[pipeline_id],
                ae_device=(ae_device if candidate.family in {"ae_ridge", "raw_plus_ae_ridge"} else "cpu"),
                pspline_gram_row_block_size=pspline_gram_row_block_size,
            )
            models.append(fitted[candidate.candidate_id])
        model_path = model_root / f"{pipeline_id}.joblib"
        joblib.dump(models, model_path, compress=3)
        rows: list[pd.DataFrame] = []
        for value in final_dates:
            day = _read_feature_day(final_feature_root, value, feature_ids)
            mask = ~day["all_alpha_features_missing"].astype(bool).to_numpy()
            matrix = day.loc[mask, list(feature_ids)].to_numpy(dtype=np.float64)
            scores = np.mean([model.predict(matrix) for model in models], axis=0)
            if not np.isfinite(scores).all() or np.ptp(scores) <= 1e-12:
                raise ContractError(f"Final score invalid/nonvarying: {pipeline_id}/{value}")
            rows.append(pd.DataFrame({
                "date": day.loc[mask, "date"].astype(str), "code": day.loc[mask, "code"].astype(str),
                "pipeline_id": str(pipeline_id), "candidate_id": candidate.candidate_id,
                "continuous_score": scores, "prediction_valid": True,
                "alpha_feature_valid_count": day.loc[mask, "alpha_feature_valid_count"].to_numpy(),
                "design_freeze_hash": freeze["freeze_sha256"],
            }))
        prediction_path = prediction_root / f"{pipeline_id}.parquet"
        atomic_write_parquet(pd.concat(rows, ignore_index=True), prediction_path)
        prediction_files[str(pipeline_id)] = prediction_path
        fit_records.append({
            "pipeline_id": pipeline_id, "candidate_id": candidate.candidate_id,
            "family": candidate.family, "half_life_H": candidate.half_life,
            "fit_cutoff": "2026-03-31", "fit_date_count": 294,
            "fit_row_count": len(x_train), "seeds": list(seeds),
            "single_joint_weight_normalization": True,
            "model_path": str(model_path.resolve()), "model_sha256": sha256_file(model_path),
            "prediction_path": str(prediction_path.resolve()), "prediction_sha256": sha256_file(prediction_path),
        })
    factor_signs = freeze.get("single_factor_signs")
    factor_order = freeze.get("single_factor_order")
    if not isinstance(factor_signs, Mapping) or list(factor_order or []) != list(feature_ids) or set(factor_signs) != set(feature_ids) or set(factor_signs.values()) - {-1, 1}:
        raise ContractError("design freeze single-factor signs/order differ")
    factor_parts: list[pd.DataFrame] = []
    sign_vector = np.asarray([factor_signs[name] for name in feature_ids], dtype=np.float64)
    for value in final_dates:
        day = _read_feature_day(final_feature_root, value, feature_ids)
        mask = ~day["all_alpha_features_missing"].astype(bool).to_numpy()
        score = day.loc[mask, list(feature_ids)].to_numpy(dtype=np.float64) * sign_vector
        factor_parts.append(pd.concat([
            day.loc[mask, ["date", "code"]].reset_index(drop=True),
            pd.DataFrame(score, columns=feature_ids),
        ], axis=1))
    factor_prediction_path = prediction_root / "SIGNED_SINGLE_FACTOR_SCORES.parquet"
    atomic_write_parquet(pd.concat(factor_parts, ignore_index=True), factor_prediction_path)
    bridge_manifest = {
        "schema_version": "intraday_ml_bridge_fit_manifest_v1", "status": "complete",
        "freeze_sha256": freeze["freeze_sha256"], "blackout_dates_used": [],
        "final_labels_opened": False, "pipelines": fit_records,
    }
    bridge_path = output_root / "BRIDGE_FIT_MANIFEST.json"
    atomic_write_json(bridge_path, bridge_manifest)
    sealed_path = output_root / "SEALED_PREDICTIONS.json"
    sealed = seal_prediction_files(
        freeze, prediction_files, sealed_path,
        auxiliary_files={"signed_single_factor_scores": factor_prediction_path},
    )
    result = {
        "schema_version": "intraday_ml_final_prediction_result_v1", "status": "complete",
        "bridge_fit_manifest_path": str(bridge_path.resolve()), "bridge_fit_manifest_sha256": sha256_file(bridge_path),
        "sealed_prediction_manifest_path": str(sealed_path.resolve()),
        "sealed_prediction_manifest_sha256": sha256_file(sealed_path),
        "sealed_prediction_logical_sha256": sealed["logical_sha256"],
        "pipeline_count": len(prediction_files), "final_label_values_opened": False,
        "single_factor_prediction_path": str(factor_prediction_path.resolve()),
        "single_factor_prediction_sha256": sha256_file(factor_prediction_path),
    }
    atomic_write_json(output_root / "FINAL_PREDICTION_RESULT.json", result)
    return result
