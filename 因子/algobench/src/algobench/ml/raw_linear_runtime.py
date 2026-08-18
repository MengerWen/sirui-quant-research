"""Production wiring for the frozen raw-linear process scheduler."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np
import pandas as pd

from .artifacts import atomic_write_json, sha256_file
from .contracts import ContractError, logical_hash
from .development import (
    HALF_LIVES,
    MODEL_SEEDS,
    DevelopmentDataset,
    RawLinearCandidate,
    _candidate_rankic,
    _fold_payload,
    _parse_dates,
    _select_family,
    inner_walk_forward,
    render_raw_linear_candidates,
)
from .raw_linear_execution import (
    RawLinearExecutionAdapter,
    RawLinearRefitInput,
    build_raw_linear_refit_plan,
    build_raw_linear_selection_plan,
    reduce_raw_linear_outputs,
    reduce_raw_linear_refits,
    select_raw_linear_scores,
)
from .raw_linear_tasks import (
    RAW_LINEAR_FAMILIES,
    RawLinearContextInput,
    RawLinearFoldInput,
    RawLinearValidationDay,
)
from .resource_scheduler import ScheduledTask
from .stage_runtime import resolve_runtime_compute


SchedulerCallback = Callable[[str, ScheduledTask, Mapping[str, Any]], None]


def _candidate_path_count(candidates: Sequence[RawLinearCandidate]) -> int:
    paths = {
        (
            item.family,
            item.half_life,
            (
                float(item.hyperparameters["l1_ratio"])
                if item.family == "raw_elastic_net" else None
            ),
        )
        for item in candidates
    }
    if {item[0] for item in paths} != set(RAW_LINEAR_FAMILIES):
        raise ContractError("raw-linear path inventory differs from the frozen families")
    return len(paths)


def raw_linear_execution_unit_count(
    dataset_manifest_path: Path,
    fold_manifest_path: Path,
    candidate_table: Mapping[str, Any],
) -> int:
    """Return the immutable selection-path plus outer-refit unit count."""

    manifest = json.loads(Path(dataset_manifest_path).read_text(encoding="utf-8"))
    folds = json.loads(Path(fold_manifest_path).read_text(encoding="utf-8"))
    candidates = render_raw_linear_candidates(
        candidate_table, manifest["feature_inventory_logical_hash"],
    )
    final_inner_count = len(inner_walk_forward(_parse_dates(manifest["development_dates"])))
    selection_fold_count = len(folds["inner_folds"]) + final_inner_count
    return selection_fold_count * _candidate_path_count(candidates) + 3 * len(folds["outer_folds"])


def _validation_days(
    dataset: DevelopmentDataset, values: Sequence[str],
) -> tuple[RawLinearValidationDay, ...]:
    return tuple(
        RawLinearValidationDay(
            value=day.value,
            features=day.features,
            raw_return=day.raw_return,
            evaluation_mask=day.evaluation_mask,
            data_valid=day.data_valid,
        )
        for day in (dataset.day(str(value)) for value in values)
    )


def _fold_input(
    dataset: DevelopmentDataset, fold: Mapping[str, Any],
) -> RawLinearFoldInput:
    x = y = None
    weights: dict[int, np.ndarray] = {}
    for half_life in HALF_LIVES:
        current_x, current_y, weight, _ = dataset.fit_data(
            fold["train_dates"], half_life,
        )
        if x is None:
            x, y = current_x, current_y
        elif not (
            current_x.shape == x.shape
            and current_y.shape == y.shape
            and np.shares_memory(current_x, x)
            and np.shares_memory(current_y, y)
        ):
            raise ContractError("raw-linear H paths did not reuse the exact fit arrays")
        weights[half_life] = weight
    assert x is not None and y is not None
    return RawLinearFoldInput(
        inner_fold=str(fold["fold_id"]), x=x, y=y, weights=weights,
        validation_days=_validation_days(dataset, fold["validation_dates"]),
    )


def _selection_contexts(
    dataset: DevelopmentDataset,
    manifest: Mapping[str, Any],
    folds: Mapping[str, Any],
) -> tuple[RawLinearContextInput, ...]:
    contexts: list[RawLinearContextInput] = []
    for outer in folds["outer_folds"]:
        outer_id = str(outer["fold_id"])
        inner = [
            item for item in folds["inner_folds"]
            if item["outer_fold_id"] == outer_id
        ]
        contexts.append(RawLinearContextInput(
            context_id=outer_id,
            kind="outer_oof",
            outer_fold=outer_id,
            folds=tuple(_fold_input(dataset, item) for item in inner),
        ))
    final_inner = tuple(
        _fold_payload(item)
        for item in inner_walk_forward(_parse_dates(manifest["development_dates"]))
    )
    contexts.append(RawLinearContextInput(
        context_id="full_development",
        kind="full_development",
        outer_fold=None,
        folds=tuple(_fold_input(dataset, item) for item in final_inner),
    ))
    return tuple(contexts)


def _failure_records(scores) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for context in scores.contexts:
        stage = "inner" if context.kind == "outer_oof" else "full_development_final_config"
        for failure in context.failures:
            item = {
                "stage": stage,
                "inner_fold_id": failure.inner_fold,
                "candidate_id": failure.candidate_id,
                "error_type": failure.error_type,
                "error": failure.error,
            }
            if context.outer_fold is not None:
                item = {"outer_fold_id": context.outer_fold, **item}
            records.append(item)
    return records


def _base_config(
    candidate_table: Mapping[str, Any], candidate,
) -> Mapping[str, Any]:
    matches = [
        dict(item)
        for family in candidate_table["families"]
        if family["family_slug"] == candidate.family
        for item in family["base_configs"]
        if item["id"] == candidate.base_id
    ]
    if len(matches) != 1:
        raise ContractError("selected raw-linear base config is not unique")
    return matches[0]


def run_raw_linear_scheduled(
    dataset_manifest_path: Path,
    fold_manifest_path: Path,
    candidate_table: Mapping[str, Any],
    *,
    feature_root: Path,
    label_root: Path,
    output_root: Path,
    scratch_root: Path,
    business_revision: str,
    stage_contract: Mapping[str, Any],
    numerical_contract: Mapping[str, Any],
    retry_limit: int,
    retry_backoff_seconds: float = 0.0,
    task_callback: SchedulerCallback | None = None,
) -> dict[str, Any]:
    """Run the unchanged raw-linear math through the approved process scheduler."""

    dataset_manifest_path = Path(dataset_manifest_path)
    fold_manifest_path = Path(fold_manifest_path)
    output_root = Path(output_root)
    scratch_root = Path(scratch_root)
    manifest = json.loads(dataset_manifest_path.read_text(encoding="utf-8"))
    folds = json.loads(fold_manifest_path.read_text(encoding="utf-8"))
    candidates = render_raw_linear_candidates(
        candidate_table, manifest["feature_inventory_logical_hash"],
    )
    normalized_runtime = resolve_runtime_compute(stage_contract)
    worker_count = int(normalized_runtime["dispatch_slots"])
    if retry_limit != 2:
        raise ContractError("formal raw-linear transient retry limit must equal two")
    if retry_backoff_seconds < 0:
        raise ContractError("raw-linear retry backoff must be nonnegative")
    shared_cache_root = Path(os.environ.get(
        "ALGOBENCH_ML_STUDY_SHARED_CACHE_ROOT",
        str(scratch_root / "assembly"),
    ))
    dataset = DevelopmentDataset(
        manifest, feature_root, label_root,
        shared_weight_cache_root=shared_cache_root / "weights",
        shared_fit_cache_root=shared_cache_root / "fit_arrays",
    )
    contexts = _selection_contexts(dataset, manifest, folds)
    expected_context_ids = {item.context_id for item in contexts}
    input_hashes = {
        "dataset_manifest": sha256_file(dataset_manifest_path),
        "nested_fold_manifest": sha256_file(fold_manifest_path),
        "candidate_table": logical_hash(candidate_table),
        "numerical_contract": logical_hash(numerical_contract),
    }
    selection_plan = build_raw_linear_selection_plan(
        contexts,
        candidates,
        array_root=scratch_root / "selection",
        producer_revision=business_revision,
        input_hashes=input_hashes,
    )
    # The immutable plan owns content-addressed array references.  Release the
    # parent-side assembly views before workers begin so they do not inflate RSS.
    del contexts
    selection_cache_release = dataset.release_cached_arrays(
        clear_days=True, drop_file_cache=False,
    )
    expected_total = raw_linear_execution_unit_count(
        dataset_manifest_path, fold_manifest_path, candidate_table,
    )
    expected_refit_units = 3 * len(folds["outer_folds"])
    if selection_plan.graph.total_units + expected_refit_units != expected_total:
        raise ContractError("raw-linear static unit count differs from the frozen plan")
    atomic_write_json(output_root / "RAW_LINEAR_SELECTION_TASK_INVENTORY.json", {
        **selection_plan.inventory_record(),
        "business_revision": business_revision,
        "input_hashes": input_hashes,
        "expected_outer_refit_units": expected_refit_units,
        "expected_total_units": expected_total,
        "worker_count": worker_count,
        "retry_limit": retry_limit,
        "retry_backoff_seconds": retry_backoff_seconds,
        "pre_dispatch_cache_release": selection_cache_release,
    })
    adapter = RawLinearExecutionAdapter(
        stage_contract, worker_count=worker_count, retry_limit=retry_limit,
        retry_backoff_seconds=retry_backoff_seconds,
    )
    selection_run = adapter.execute(
        selection_plan, event_callback=task_callback,
    )
    scores = reduce_raw_linear_outputs(selection_plan, selection_run.outputs)
    selections = select_raw_linear_scores(scores, candidates, _select_family)
    selected_by_context = {item.context_id: item for item in selections.contexts}
    if set(selected_by_context) != expected_context_ids:
        raise ContractError("raw-linear selection reducer lost a context")

    refit_inputs: list[RawLinearRefitInput] = []
    for outer in folds["outer_folds"]:
        outer_id = str(outer["fold_id"])
        weights: dict[int, np.ndarray] = {}
        x = y = None
        for half_life in HALF_LIVES:
            current_x, current_y, weight, _ = dataset.fit_data(
                outer["train_dates"], half_life,
            )
            if x is None:
                x, y = current_x, current_y
            weights[half_life] = weight
        assert x is not None and y is not None
        refit_inputs.append(RawLinearRefitInput(
            context_id=f"{outer_id}_refit",
            outer_fold=outer_id,
            x=x,
            y=y,
            weights=weights,
            selection=selected_by_context[outer_id],
        ))
    refit_plan = build_raw_linear_refit_plan(
        tuple(refit_inputs),
        array_root=scratch_root / "refit",
        producer_revision=business_revision,
        input_hashes=input_hashes,
    )
    if refit_plan.graph.total_units != expected_refit_units:
        raise ContractError("raw-linear refit unit count differs")
    del refit_inputs
    del current_x, current_y, weight, weights, x, y
    refit_cache_release = dataset.release_cached_arrays(
        clear_days=True, drop_file_cache=True,
    )
    atomic_write_json(output_root / "RAW_LINEAR_REFIT_TASK_INVENTORY.json", {
        **refit_plan.inventory_record(),
        "business_revision": business_revision,
        "input_hashes": input_hashes,
        "selection_hashes": {
            context_id: item.selection_logical_hash
            for context_id, item in selected_by_context.items()
            if item.kind == "outer_oof"
        },
        "pre_dispatch_cache_release": refit_cache_release,
    })
    refit_run = adapter.execute(refit_plan, event_callback=task_callback)
    refits = reduce_raw_linear_refits(refit_plan, refit_run.outputs)

    import joblib

    refit_model_values: dict[str, Any] = {}
    refit_model_records: list[dict[str, Any]] = []
    for outer in folds["outer_folds"]:
        outer_id = str(outer["fold_id"])
        selected = selected_by_context[outer_id]
        selected_candidates = {item.family: item for item in selected.selected}
        for family, fit in refits.fits[f"{outer_id}_refit"].items():
            candidate = selected_candidates[family]
            key = f"{outer_id}|{family}|{MODEL_SEEDS[0]}"
            refit_model_values[key] = fit
            refit_model_records.append({
                "key": key, "outer_fold": outer_id, "family": family,
                "seed": MODEL_SEEDS[0], "candidate_id": candidate.candidate_id,
                "selection_logical_hash": selected.selection_logical_hash,
            })
    refit_model_path = output_root / "RAW_LINEAR_OUTER_REFIT_MODELS.joblib"
    joblib.dump({
        "schema_version": "intraday_ml_outer_refit_model_bundle_v1",
        "batch": "raw_linear", "records": refit_model_records,
        "models": refit_model_values, "business_revision": business_revision,
    }, refit_model_path, compress=0)

    prediction_parts: list[pd.DataFrame] = []
    daily_records: list[dict[str, Any]] = []
    inner_selections: list[dict[str, Any]] = []
    for outer in folds["outer_folds"]:
        outer_id = str(outer["fold_id"])
        selected = selected_by_context[outer_id]
        inner_selections.extend(
            {"outer_fold_id": outer_id, **dict(record)}
            for record in selected.records
        )
        validation_days = [dataset.day(value) for value in outer["validation_dates"]]
        fits = refits.fits[f"{outer_id}_refit"]
        selected_candidates = {item.family: item for item in selected.selected}
        for family in RAW_LINEAR_FAMILIES:
            chosen = selected_candidates[family]
            fit = fits[family]
            for day in validation_days:
                rankic, score = _candidate_rankic(day, fit)
                prediction_mask = day.prediction_mask
                prediction_parts.append(pd.DataFrame({
                    "date": day.value,
                    "code": day.codes[prediction_mask],
                    "fold_id": outer_id,
                    "pipeline_id": family,
                    "model_id": family,
                    "representation_id": "raw",
                    "preprocessing_mode": "same_day_robust_z_clip10",
                    "candidate_id": chosen.candidate_id,
                    "seed_ensemble_id": "deterministic",
                    "continuous_score": score[prediction_mask],
                    "alpha_feature_valid_count": day.alpha_feature_valid_count[prediction_mask],
                    "prediction_valid": True,
                    "business_revision": business_revision,
                    "data_manifest_hash": input_hashes["dataset_manifest"],
                    "design_freeze_hash_nullable": None,
                }))
                if day.data_valid:
                    daily_records.append({
                        "date": day.value,
                        "fold_id": outer_id,
                        "family": family,
                        "candidate_id": chosen.candidate_id,
                        "daily_rankic": rankic,
                        "n_prediction": int(day.prediction_mask.sum()),
                        "n_evaluation": int(day.evaluation_mask.sum()),
                    })

    predictions = pd.concat(prediction_parts, ignore_index=True)
    prediction_path = output_root / "predictions/RAW_LINEAR_OUTER_OOF.parquet"
    prediction_path.parent.mkdir(parents=True, exist_ok=True)
    predictions.to_parquet(prediction_path, index=False)
    daily_path = output_root / "evaluation/RAW_LINEAR_DAILY_RANKIC.parquet"
    daily_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(daily_records, columns=(None if daily_records else [
        "date", "fold_id", "family", "candidate_id", "daily_rankic",
    ])).to_parquet(daily_path, index=False)
    selection_path = output_root / "RAW_LINEAR_INNER_SELECTIONS.json"
    atomic_write_json(selection_path, {
        "schema_version": "intraday_ml_raw_linear_inner_selections_v1",
        "selections": inner_selections,
    })
    final_selection = selected_by_context["full_development"]
    final_selected = {item.family: item for item in final_selection.selected}
    exact_path = output_root / "RAW_LINEAR_FINAL_CONFIG_SELECTIONS.json"
    atomic_write_json(exact_path, {
        "schema_version": "intraday_ml_full_development_final_config_v1",
        "selection_universe_end": "2026-03-20",
        "validation_dates": manifest["development_dates"][-60:],
        "selections": [
            {
                **dict(record),
                "candidate": {
                    "candidate_id": final_selected[record["family"]].candidate_id,
                    "family": record["family"],
                    "base_id": final_selected[record["family"]].base_id,
                    "half_life_H": final_selected[record["family"]].half_life,
                    "hyperparameters": dict(final_selected[record["family"]].hyperparameters),
                    "checkpoint": None,
                    "candidate_order": final_selected[record["family"]].order,
                    "base_config": _base_config(
                        candidate_table, final_selected[record["family"]],
                    ),
                },
            }
            for record in final_selection.records
        ],
    })
    failures = _failure_records(scores)
    failure_path = output_root / "RAW_LINEAR_FAILURES.json"
    atomic_write_json(failure_path, {
        "schema_version": "intraday_ml_candidate_failures_v1",
        "failures": failures,
    })
    scheduler_path = output_root / "RAW_LINEAR_SCHEDULER_RECORD.json"
    atomic_write_json(scheduler_path, {
        "schema_version": "intraday_ml_raw_linear_scheduler_record_v1",
        "worker_count": worker_count,
        "library_threads": selection_run.library_threads,
        "retry_limit": retry_limit,
        "retry_backoff_seconds": retry_backoff_seconds,
        "selection_attempts": dict(selection_run.attempts),
        "refit_attempts": dict(refit_run.attempts),
        "selection_events": [dict(item) for item in selection_run.scheduler_events],
        "refit_events": [dict(item) for item in refit_run.scheduler_events],
        "rf_dispatched_count": 0,
    })
    result = {
        "schema_version": "intraday_ml_development_result_v1",
        "status": "complete",
        "batch": "raw_linear",
        "development_complete": False,
        "completion_scope": "family_batch",
        "candidate_count": len(candidates),
        "outer_fold_count": len(folds["outer_folds"]),
        "prediction_row_count": len(predictions),
        "daily_rankic_row_count": len(daily_records),
        "candidate_failure_count": len({item["candidate_id"] for item in failures}),
        "predictions_path": str(prediction_path.resolve()),
        "predictions_sha256": sha256_file(prediction_path),
        "daily_rankic_path": str(daily_path.resolve()),
        "daily_rankic_sha256": sha256_file(daily_path),
        "inner_selections_path": str(selection_path.resolve()),
        "inner_selections_sha256": sha256_file(selection_path),
        "final_config_selections_path": str(exact_path.resolve()),
        "final_config_selections_sha256": sha256_file(exact_path),
        "failures_path": str(failure_path.resolve()),
        "failures_sha256": sha256_file(failure_path),
        "scheduler_record_path": str(scheduler_path.resolve()),
        "scheduler_record_sha256": sha256_file(scheduler_path),
        "candidate_table_logical_hash": logical_hash(candidate_table),
        "restricted_label_roles_opened": [],
        "outer_refit_models_path": str(refit_model_path.resolve()),
        "outer_refit_models_sha256": sha256_file(refit_model_path),
        "outer_refit_model_count": len(refit_model_values),
    }
    atomic_write_json(output_root / "DEVELOPMENT_RESULT.json", result)
    return result
