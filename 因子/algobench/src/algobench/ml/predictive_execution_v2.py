"""File-backed executor for the fine predictive Development task DAG."""

from __future__ import annotations

import json
import os
from pathlib import Path
import time
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from .artifacts import atomic_write_json, sha256_file
from .autoencoders import (
    fit_autoencoder, fit_autoencoder_with_cuda_training_features,
)
from .backend_contract import family_backend
from .bootstrap import paired_one_se
from .contracts import ContractError, logical_hash
from .deterministic_reducer import DeterministicReducer, commit_task_shard, load_task_shard
from .development import (
    DevelopmentDataset, MODEL_SEEDS, STOCHASTIC_FAMILIES, _base_row,
    _candidate_groups, _candidate_rankic, _ensemble_seed_scores, _fold_payload,
    _parse_dates, _rankics_from_scores, render_predictive_candidates,
)
from .execution_contracts import TaskSpec
from .gam import PSplineFit, predict_pspline_path
from .metrics import (
    average_rank, daily_rankic, daily_rankic_against_ranked_returns,
    daily_rankic_columns_against_ranked_returns,
)
from .linear_models import (
    LinearFit, SparseGroupFit, WeightedSufficientStatistics,
    fit_weighted_ridge_from_statistics,
    prepare_weighted_sufficient_statistics,
)
from .model_adapters import (
    AEPredictor, BoosterPredictor, CandidateFailure, CheckpointGroupDiagnostics,
    PredictiveCandidate, fit_checkpoint_group_result,
    is_registered_adaboost_checkpoint_unreachable,
)
from .representations import (
    WeightedPLSFit, fit_pcr_ridge_path, fit_weighted_pls_path,
)
from .orchestration import materialize_task_inventory
from .resource_scheduler import ResourceScheduler, ScheduledResult, ScheduledTask
from .sparse_execution import SPARSE_FAMILIES, execute_sparse_candidates
from .splits import inner_walk_forward
from .task_graph import TaskGraph
from .tree_models import GPU_BOOSTER_HOST_THREADS


TASK_PHASES = (
    "assembly", "statistics", "solve", "predict", "evaluate", "serialize", "reduce",
)

_PREDICTIVE_WORKER_CONTEXT: dict[str, Any] | None = None


def _candidate_local_rankic_columns(
    scores: np.ndarray,
    return_rank: np.ndarray,
) -> np.ndarray:
    """Batch valid columns while leaving candidate-local failures as NaN.

    Missing, nonfinite, or constant candidate scores are registered later as
    explicit candidate failures. They must not abort their successfully fit
    siblings before the per-candidate audit records can be serialized.
    """

    matrix = np.asarray(scores, dtype=np.float64)
    if matrix.ndim != 2:
        raise ContractError("candidate score matrix is not two-dimensional")
    eligible = (
        np.isfinite(matrix).all(axis=0)
        & (np.ptp(matrix, axis=0) > 1.0e-12)
    )
    values = np.full(matrix.shape[1], np.nan, dtype=np.float64)
    if np.any(eligible):
        values[eligible] = daily_rankic_columns_against_ranked_returns(
            matrix[:, eligible], return_rank,
        )
    return values


def _initialize_predictive_worker(
    all_specs: Sequence[TaskSpec],
    indirect_dependencies: Mapping[str, Sequence[str]],
    dataset_manifest_path: Path,
    fold_manifest_path: Path,
    candidate_table: Mapping[str, Any],
    selected_families: Sequence[str],
    feature_root: Path,
    label_root: Path,
    shared_root: Path,
    shard_root: Path,
    pspline_row_block_size: int,
    business_revision: str,
) -> None:
    """Install immutable task-graph context once per CPU/GPU worker."""

    global _PREDICTIVE_WORKER_CONTEXT
    manifest = json.loads(Path(dataset_manifest_path).read_text(encoding="utf-8"))
    folds = json.loads(Path(fold_manifest_path).read_text(encoding="utf-8"))
    rendered = render_predictive_candidates(
        candidate_table, tuple(selected_families),
        feature_hash=manifest["feature_inventory_logical_hash"],
    )
    _PREDICTIVE_WORKER_CONTEXT = {
        "specs": {item.task_id: item for item in all_specs},
        "indirect_dependencies": {
            str(key): tuple(value)
            for key, value in indirect_dependencies.items()
        },
        "dataset_manifest_path": Path(dataset_manifest_path),
        "manifest": manifest,
        "folds": folds,
        "candidate_table": candidate_table,
        "candidate_map": {item.candidate_id: item for item in rendered},
        "feature_root": Path(feature_root),
        "label_root": Path(label_root),
        "shared_root": Path(shared_root),
        "shard_root": Path(shard_root),
        "pspline_row_block_size": int(pspline_row_block_size),
        "business_revision": str(business_revision),
    }


def _phase_record(values: Mapping[str, float] | None = None) -> dict[str, float]:
    source = {} if values is None else values
    unknown = set(source) - set(TASK_PHASES)
    if unknown:
        raise ContractError(f"unknown predictive task phase timings: {sorted(unknown)}")
    return {key: float(source.get(key, 0.0)) for key in TASK_PHASES}


def _candidate_record(candidate: PredictiveCandidate) -> dict[str, Any]:
    return {
        "candidate_id": candidate.candidate_id, "family": candidate.family,
        "base_id": candidate.base_id, "half_life_H": candidate.half_life,
        "hyperparameters": dict(candidate.hyperparameters),
        "checkpoint": candidate.checkpoint, "candidate_order": candidate.order,
    }


def _signature(candidate: PredictiveCandidate) -> str:
    return f"{candidate.base_id}|{candidate.checkpoint}"


def _execution_devices(candidates: Sequence[PredictiveCandidate]) -> tuple[str, str]:
    """Resolve the frozen AE and booster devices without permitting fallback."""

    families = {item.family for item in candidates}
    ae_families = families & {"ae_ridge", "raw_plus_ae_ridge"}
    booster_families = families & {"adaboost", "lightgbm", "xgboost"}
    ae_device = "cpu"
    booster_device = "cpu"
    if ae_families:
        backends = {family_backend(family) for family in ae_families}
        if len(backends) != 1:
            raise ContractError("shared autoencoder heads have different frozen backends")
        backend = backends.pop()
        ae_device = "cuda:0" if backend in {"cuda", "cuda:0"} else "cpu"
    if booster_families:
        backends = {family_backend(family) for family in booster_families}
        if len(backends) != 1:
            raise ContractError("one booster task has different frozen backends")
        backend = backends.pop()
        booster_device = (
            "cuda" if backend in {"cuda", "cuda:0"} else backend
        )
    return ae_device, booster_device


def _selector(value: Mapping[str, Sequence[float]], order: Sequence[str], *, multiplier: float) -> dict[str, Any]:
    result = paired_one_se(value, order, multiplier=multiplier)
    return {
        "observed_best": result["observed_best"],
        "acceptance_set": list(result["acceptance_set"]),
        "diagnostics": result["diagnostics"],
        "indices_sha256": result["indices_sha256"],
        "seed": {
            "payload": result["seed"].payload,
            "seed64": result["seed"].seed64,
            "seed32": result["seed"].seed32,
        },
    }


def _ranking(daily: Mapping[str, Sequence[float]], order: Sequence[str]) -> list[str]:
    index = {candidate_id: position for position, candidate_id in enumerate(order)}
    return sorted(daily, key=lambda key: (-float(np.mean(daily[key])), index[key]))


def _write_shard(root: Path, task: TaskSpec, payload: Mapping[str, Any], scores: Mapping[str, np.ndarray] | None = None) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    document = dict(payload)
    phases = _phase_record(document.get("phase_seconds"))
    document["phase_seconds"] = phases
    started = time.perf_counter()
    if scores:
        with (root / "SCORES.npz").open("wb") as handle:
            np.savez(handle, **{key: np.asarray(value, dtype=np.float64) for key, value in scores.items()})
            handle.flush()
            os.fsync(handle.fileno())
    phases["serialize"] += time.perf_counter() - started
    # Serialize the immutable JSON once.  Score serialization is timed; timing
    # the JSON by writing it twice doubled durable metadata I/O without adding
    # scientific information.
    atomic_write_json(root / "TASK_RESULT.json", document)
    shard = commit_task_shard(root, task, result={"payload": "TASK_RESULT.json"})
    return {"task_root": str(root.resolve()), "shard_sha256": shard.manifest_sha256}


def _dump_outer_refit_models(
    task_root: Path, predictors: Mapping[str, Any],
) -> Path:
    """Persist an outer-refit bundle after making its task shard directory."""
    import joblib

    task_root.mkdir(parents=True, exist_ok=True)
    model_path = task_root / "OUTER_REFIT_MODELS.joblib"
    joblib.dump(predictors, model_path, compress=0)
    return model_path


def _load_shard(
    shard_root: Path, task_id: str, specs: Mapping[str, TaskSpec],
    *, load_scores: bool = True,
) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    root = shard_root / task_id
    score_path = root / "SCORES.npz"
    required = ("TASK_RESULT.json", "SCORES.npz") if load_scores and score_path.is_file() else ("TASK_RESULT.json",)
    load_task_shard(root, specs[task_id], required_files=required)
    payload = json.loads((root / "TASK_RESULT.json").read_text(encoding="utf-8"))
    scores: dict[str, np.ndarray] = {}
    if load_scores and score_path.is_file():
        with np.load(score_path, allow_pickle=False) as stored:
            scores = {key: np.asarray(stored[key], dtype=np.float64).copy() for key in stored.files}
    return payload, scores


def _full_inner_folds(manifest: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    return tuple(_fold_payload(item) for item in inner_walk_forward(_parse_dates(manifest["development_dates"])))


def _fit_dates(task: TaskSpec, manifest: Mapping[str, Any], folds: Mapping[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...], str]:
    phase = str(task.selection_context["phase"])
    context_id = str(task.selection_context["context_fold"])
    explicit = task.selection_context.get("exact_fold_dates")
    if explicit is not None:
        if not isinstance(explicit, Mapping):
            raise ContractError("shared exact-fold date inventory is malformed")
        return (
            tuple(str(item) for item in explicit["train_dates"]),
            tuple(str(item) for item in explicit["validation_dates"]),
            (
                context_id
                if phase == "outer_refit"
                else str(explicit["fold_identity"])
            ),
        )
    if phase == "outer_refit":
        outer = next(item for item in folds["outer_folds"] if str(item["fold_id"]) == context_id)
        return tuple(outer["train_dates"]), tuple(outer["validation_dates"]), context_id
    inner_rows = (
        _full_inner_folds(manifest)
        if context_id in {"full_development_selection_context", "full_development_final_config"}
        else tuple(item for item in folds["inner_folds"] if str(item["outer_fold_id"]) == context_id)
    )
    inner = next(item for item in inner_rows if str(item["fold_id"]) == str(task.inner_fold))
    return tuple(inner["train_dates"]), tuple(inner["validation_dates"]), str(inner["fold_id"])


def _dataset(manifest: Mapping[str, Any], feature_root: Path, label_root: Path, shared_root: Path) -> DevelopmentDataset:
    return DevelopmentDataset(
        manifest, feature_root, label_root,
        shared_weight_cache_root=shared_root / "weights",
        shared_fit_cache_root=shared_root / "fit_arrays",
    )


def _prepare_ae_cuda_statistics(
    raw_x: np.ndarray,
    latent: Any,
    y: np.ndarray,
    weight: np.ndarray,
    *,
    device: str,
) -> dict[str, WeightedSufficientStatistics]:
    """Build both AE Ridge sufficient statistics in one deterministic FP64 GEMM."""

    import torch

    if device != "cuda:0" or str(latent.device) != device:
        raise ContractError("AE CUDA statistics require the frozen cuda:0 backend")
    rows = len(raw_x)
    raw = torch.tensor(
        np.asarray(raw_x), dtype=torch.float64, device=device,
    )
    encoded = latent.to(dtype=torch.float64)
    target = torch.tensor(
        np.asarray(y), dtype=torch.float64, device=device,
    )
    weights = torch.tensor(
        np.asarray(weight), dtype=torch.float64, device=device,
    )
    if (
        raw.ndim != 2 or raw.shape != (rows, 127)
        or encoded.ndim != 2 or encoded.shape[0] != rows
        or target.shape != (rows,) or weights.shape != (rows,)
    ):
        raise ContractError("AE CUDA sufficient-statistic arrays are unaligned")
    combined = torch.cat((raw, encoded), dim=1)
    total = weights.sum()
    x_mean = (weights[:, None] * combined).sum(dim=0) / total
    y_mean = (weights * target).sum() / total
    centered_x = combined - x_mean
    centered_y = target - y_mean
    gram = centered_x.T @ (weights[:, None] * centered_x) / total
    gram = 0.5 * (gram + gram.T)
    rhs = centered_x.T @ (weights * centered_y) / total
    y_quadratic = (weights * centered_y * centered_y).sum() / total
    torch.cuda.synchronize()
    combined_mean = x_mean.cpu().numpy()
    combined_gram = gram.cpu().numpy()
    combined_rhs = rhs.cpu().numpy()
    y_mean_value = float(y_mean.cpu())
    y_quadratic_value = max(0.0, float(y_quadratic.cpu()))
    total_value = float(total.cpu())
    latent_dimension = int(encoded.shape[1])
    raw_plus = WeightedSufficientStatistics(
        total_weight=total_value, row_count=rows,
        feature_count=127 + latent_dimension,
        x_mean=combined_mean, y_mean=y_mean_value,
        gram=combined_gram, rhs=combined_rhs,
        y_quadratic=y_quadratic_value,
    )
    latent_only = WeightedSufficientStatistics(
        total_weight=total_value, row_count=rows,
        feature_count=latent_dimension,
        x_mean=combined_mean[-latent_dimension:], y_mean=y_mean_value,
        gram=combined_gram[-latent_dimension:, -latent_dimension:],
        rhs=combined_rhs[-latent_dimension:],
        y_quadratic=y_quadratic_value,
    )
    if not all(
        np.isfinite(value).all()
        for value in (
            raw_plus.x_mean, raw_plus.gram, raw_plus.rhs,
            latent_only.x_mean, latent_only.gram, latent_only.rhs,
        )
    ):
        raise ContractError("AE CUDA sufficient statistics are nonfinite")
    return {
        "ae_ridge": latent_only,
        "raw_plus_ae_ridge": raw_plus,
    }


def _fit_shared_ae_candidates(
    candidates: Sequence[PredictiveCandidate],
    fit_data: Mapping[int, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
    *,
    seed: int,
    fit_context_id: str,
    device: str,
) -> tuple[dict[str, AEPredictor], list[dict[str, Any]], float, float]:
    """Fit each shared ``(H, K, seed)`` AE once and reuse two Ridge statistics.

    The immutable task inventory already groups all nine AE-only and all nine
    raw-plus-AE Ridge heads for one representation.  The old executor undid
    that grouping through the generic one-candidate checkpoint adapter: it
    encoded the complete training fold and rebuilt a weighted Gram once per
    head.  This path retains every registered candidate while making the
    execution boundary match the frozen task boundary.
    """

    if not fit_context_id:
        raise ContractError("shared AE fit context must be nonempty")
    if not candidates or any(
        item.family not in {"ae_ridge", "raw_plus_ae_ridge"}
        for item in candidates
    ):
        raise ContractError("shared AE fit requires only registered AE Ridge heads")
    grouped: dict[tuple[int, int], list[PredictiveCandidate]] = {}
    for candidate in candidates:
        grouped.setdefault(
            (candidate.half_life, int(candidate.hyperparameters["dimension"])),
            [],
        ).append(candidate)

    predictors: dict[str, AEPredictor] = {}
    diagnostics: list[dict[str, Any]] = []
    solve_seconds = 0.0
    statistics_seconds = 0.0
    for (half_life, dimension), group in grouped.items():
        x, y, weight, row_dates = fit_data[half_life]
        x_float32 = np.asarray(x, dtype=np.float32)
        started = time.perf_counter()
        cuda_training_features = None
        if device == "cuda:0":
            model, _, cuda_training_features = (
                fit_autoencoder_with_cuda_training_features(
                    x_float32, row_dates, weight, latent_dimension=dimension,
                    seed=seed, device=device,
                )
            )
        else:
            model, _ = fit_autoencoder(
                x_float32, row_dates, weight, latent_dimension=dimension,
                seed=seed, device=device,
            )
        solve_seconds += time.perf_counter() - started

        started = time.perf_counter()
        import torch

        model.eval()
        with torch.no_grad():
            latent_tensor = model.encoder(
                cuda_training_features
                if cuda_training_features is not None
                else torch.from_numpy(x_float32).to(device),
            )
        if device == "cuda:0":
            stats_by_family = _prepare_ae_cuda_statistics(
                x, latent_tensor, y, weight, device=device,
            )
        else:
            latent = latent_tensor.cpu().numpy().astype(np.float64)
            stats_by_family = {
                "ae_ridge": prepare_weighted_sufficient_statistics(
                    latent, y, weight,
                ),
                "raw_plus_ae_ridge": prepare_weighted_sufficient_statistics(
                    np.column_stack((x, latent)), y, weight,
                ),
            }
        statistics_seconds += time.perf_counter() - started

        started = time.perf_counter()
        for candidate in sorted(group, key=lambda item: (item.order, item.candidate_id)):
            ridge = fit_weighted_ridge_from_statistics(
                stats_by_family[candidate.family],
                normalized_lambda=float(
                    candidate.hyperparameters["normalized_lambda"]
                ),
            )
            predictors[candidate.candidate_id] = AEPredictor(
                model, ridge, candidate.family == "raw_plus_ae_ridge", device,
            )
            diagnostics.append(CheckpointGroupDiagnostics(
                candidate.family, (), None, (), (), "not_checkpointed",
            ).to_dict())
        solve_seconds += time.perf_counter() - started

    if set(predictors) != {item.candidate_id for item in candidates}:
        raise ContractError("shared AE fit lost a registered Ridge head")
    return predictors, diagnostics, solve_seconds, statistics_seconds


def _batched_ae_predictions(
    candidates: Sequence[PredictiveCandidate],
    predictors: Mapping[str, AEPredictor],
    validation_days: Mapping[str, Any],
    validation_dates: Sequence[str],
) -> dict[tuple[str, str], np.ndarray]:
    """Predict every Ridge head with one GEMM per representation/head family."""

    grouped: dict[int, list[PredictiveCandidate]] = {}
    for candidate in candidates:
        predictor = predictors.get(candidate.candidate_id)
        if not isinstance(predictor, AEPredictor):
            raise ContractError("batched AE prediction received a non-AE predictor")
        grouped.setdefault(id(predictor.autoencoder), []).append(candidate)
    raw_by_date = {
        date_value: np.asarray(
            validation_days[date_value].features[
                validation_days[date_value].prediction_mask
            ],
            dtype=np.float64,
        )
        for date_value in validation_dates
    }
    lengths = [len(raw_by_date[date_value]) for date_value in validation_dates]
    offsets = np.cumsum([0, *lengths])
    raw_all = np.concatenate(
        [raw_by_date[date_value] for date_value in validation_dates], axis=0,
    )
    output: dict[tuple[str, str], np.ndarray] = {}
    for model_candidates in grouped.values():
        representative = predictors[model_candidates[0].candidate_id]
        latent_all = representative.encode(raw_all)
        for raw_plus in (False, True):
            subset = [
                item for item in model_candidates
                if predictors[item.candidate_id].raw_plus is raw_plus
            ]
            if not subset:
                continue
            design = (
                np.column_stack((raw_all, latent_all))
                if raw_plus else latent_all
            )
            coefficients = np.column_stack([
                predictors[item.candidate_id].ridge.coefficient
                for item in subset
            ])
            intercepts = np.asarray([
                predictors[item.candidate_id].ridge.intercept
                for item in subset
            ], dtype=np.float64)
            matrix = np.asarray(
                design @ coefficients + intercepts[None, :],
                dtype=np.float64,
            )
            for date_index, date_value in enumerate(validation_dates):
                block = matrix[offsets[date_index]:offsets[date_index + 1]]
                for column, candidate in enumerate(subset):
                    output[(candidate.candidate_id, date_value)] = block[:, column]
    expected = {
        (candidate.candidate_id, date_value)
        for candidate in candidates for date_value in validation_dates
    }
    if set(output) != expected:
        raise ContractError("batched AE prediction lost a registered candidate/date")
    return output


def _execute_fit(
    task: TaskSpec, candidates: Sequence[PredictiveCandidate], manifest: Mapping[str, Any],
    folds: Mapping[str, Any], candidate_table: Mapping[str, Any], feature_root: Path,
    label_root: Path, shared_root: Path, shard_root: Path, specs: Mapping[str, TaskSpec],
    pspline_row_block_size: int,
) -> dict[str, Any]:
    phase = str(task.selection_context["phase"])
    active = list(candidates)
    if bool(task.selection_context.get("execute_if_coarse_promoted")):
        dependency = str(task.selection_context["coarse_screen_artifact_dependency"])
        screen, _ = _load_shard(shard_root, dependency, specs, load_scores=False)
        promoted = set(screen["promoted_signatures"])
        active = [item for item in active if _signature(item) in promoted]
    if phase == "promoted_seed_fit":
        dependencies = tuple(str(item) for item in task.selection_context.get(
            "promotion_artifact_dependencies", ()
        ))
        if not dependencies:
            raise ContractError(
                "promoted-seed fit lacks its frozen broad-selection dependencies"
            )
        promoted: set[str] = set()
        for dependency in dependencies:
            promotion, _ = _load_shard(
                shard_root, dependency, specs, load_scores=False,
            )
            promoted.update(
                candidate_id
                for values in promotion[
                    "promoted_candidate_ids_by_family"
                ].values()
                for candidate_id in values
            )
        active = [item for item in active if item.candidate_id in promoted]
    if not active:
        return _write_shard(shard_root / task.task_id, task, {
            "schema_version": "intraday_ml_fine_fit_task_v2", "status": "skipped",
            "phase": phase, "task_id": task.task_id, "candidate_results": [],
            "reason": "not_promoted_by_frozen_upstream_selector",
            "phase_seconds": {},
        })

    dataset = _dataset(manifest, feature_root, label_root, shared_root)
    train_dates, validation_dates, fold_id = _fit_dates(task, manifest, folds)
    predictors: dict[str, Any] = {}
    phase_seconds = _phase_record()
    pca_cache: dict[Any, Any] = {}
    ae_cache: dict[Any, Any] = {}
    pspline_cache: dict[Any, Any] = {}
    sparse_cache: dict[Any, Any] = {}
    booster_cache: dict[tuple[object, ...], object] = {}
    candidate_failures: list[dict[str, Any]] = []
    checkpoint_diagnostics: list[dict[str, Any]] = []
    ae_device, booster_device = _execution_devices(active)
    started_assembly = time.perf_counter()
    fit_data: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}
    for half_life in sorted({item.half_life for item in active}):
        fit_data[half_life] = dataset.fit_data(train_dates, half_life)
    validation_days = {value: dataset.day(value) for value in validation_dates}
    xgboost_validation_matrices: dict[str, Any] = {}
    if any(item.family == "xgboost" for item in active):
        import xgboost as xgb

        xgboost_validation_matrices = {
            value: xgb.DMatrix(
                day.features[day.prediction_mask],
                nthread=GPU_BOOSTER_HOST_THREADS,
            )
            for value, day in validation_days.items()
        }
    phase_seconds["assembly"] = time.perf_counter() - started_assembly
    if active and all(
        item.family in {"ae_ridge", "raw_plus_ae_ridge"} for item in active
    ):
        (
            ae_predictors,
            ae_diagnostics,
            ae_solve_seconds,
            ae_statistics_seconds,
        ) = _fit_shared_ae_candidates(
            active, fit_data, seed=task.seed,
            fit_context_id=(
                f"{task.selection_context['context_fold']}:{fold_id}"
            ),
            device=ae_device,
        )
        predictors.update(ae_predictors)
        checkpoint_diagnostics.extend(ae_diagnostics)
        phase_seconds["solve"] = ae_solve_seconds
        phase_seconds["statistics"] = ae_statistics_seconds
    else:
        started_fit = time.perf_counter()
        for half_life in sorted(fit_data):
            x, y, weight, row_dates = fit_data[half_life]
            subset = tuple(item for item in active if item.half_life == half_life)
            if subset and all(item.family == "pcr_ridge" for item in subset):
                path = fit_pcr_ridge_path(
                    x, y, weight,
                    dimensions=tuple(
                        int(item.hyperparameters["dimension"]) for item in subset
                    ),
                    normalized_lambdas=tuple(
                        float(item.hyperparameters["normalized_lambda"])
                        for item in subset
                    ),
                )
                predictors.update({
                    item.candidate_id: path[
                        int(item.hyperparameters["dimension"]),
                        float(item.hyperparameters["normalized_lambda"]),
                    ]
                    for item in subset
                })
                continue
            if subset and all(item.family == "weighted_pls" for item in subset):
                path = fit_weighted_pls_path(
                    x, y, weight,
                    dimensions=tuple(
                        int(item.hyperparameters["dimension"]) for item in subset
                    ),
                )
                predictors.update({
                    item.candidate_id: path[
                        int(item.hyperparameters["dimension"])
                    ]
                    for item in subset
                })
                continue
            if subset and all(item.family in SPARSE_FAMILIES for item in subset):
                groups = tuple(
                    np.asarray(item, dtype=np.int64)
                    for item in np.array_split(np.arange(x.shape[1]), [47, 51, 79, 91])
                )
                result = execute_sparse_candidates(
                    f"{fold_id}:H{half_life}", subset, x, y,
                    {half_life: weight}, groups=groups,
                    attempt_lambda_warm_start=True,
                )
                failures = tuple(
                    item for item in result.outcomes if not item.succeeded
                )
                if failures:
                    detail = failures[0]
                    raise ContractError(
                        "fine sparse path candidate failure is not silently "
                        f"removable: {detail.candidate_id}: "
                        f"{detail.error_type}: {detail.error}"
                    )
                predictors.update({
                    item.candidate_id: item.predictor for item in result.outcomes
                })
                checkpoint_diagnostics.append({
                    "family": subset[0].family,
                    "reason": "formal_strong_to_weak_sparse_paths",
                    "reuse_counts": dict(result.reuse_counts),
                    "warm_start_decisions": {
                        family: {
                            "attempted": decision.attempted,
                            "adopted": decision.adopted,
                            "result_and_failures_exact": (
                                decision.result_and_failures_exact
                            ),
                            "reason": decision.reason,
                        }
                        for family, decision in result.warm_start_decisions.items()
                    },
                })
                continue
            for group in _candidate_groups(subset):
                representative = group[0]
                result = fit_checkpoint_group_result(
                    group, x, y, weight, row_dates=row_dates, seed=task.seed,
                    frozen_base_row=_base_row(candidate_table, representative),
                    fit_context_id=f"{fold_id}:H{half_life}",
                    ae_representation_cache=ae_cache, pca_representation_cache=pca_cache,
                    pspline_design_cache=pspline_cache, sparse_precompute_cache=sparse_cache,
                    booster_matrix_cache=booster_cache,
                    booster_matrix_cache_root=shared_root / "booster_matrices",
                    pspline_gram_row_block_size=pspline_row_block_size,
                    ae_device=ae_device, booster_device=booster_device,
                    inputs_prevalidated=True,
                )
                fatal = tuple(
                    item for item in result.failures
                    if not is_registered_adaboost_checkpoint_unreachable(item)
                )
                if fatal or (result.failures and phase == "outer_refit"):
                    detail = (fatal or result.failures)[0]
                    raise ContractError(
                        f"fine task candidate failure is not silently removable: "
                        f"{detail.candidate_id}: {detail.reason}: {detail.error}"
                    )
                candidate_failures.extend(item.to_dict() for item in result.failures)
                checkpoint_diagnostics.append(result.diagnostics.to_dict())
                predictors.update(result.predictors)
        phase_seconds["solve"] = time.perf_counter() - started_fit
    score_arrays: dict[str, np.ndarray] = {}
    retain_scores = (
        phase in {"promoted_seed_fit", "outer_refit"}
        or (
            phase == "inner_broad_fit"
            and any(item.family in STOCHASTIC_FAMILIES for item in active)
        )
    )
    records = []
    predict_seconds = 0.0
    evaluate_seconds = 0.0
    ae_batched_predictions: dict[tuple[str, str], np.ndarray] = {}
    ae_candidates = tuple(
        item for item in active
        if isinstance(predictors[item.candidate_id], AEPredictor)
    )
    if ae_candidates:
        started_predict = time.perf_counter()
        ae_batched_predictions = _batched_ae_predictions(
            ae_candidates,
            {
                item.candidate_id: predictors[item.candidate_id]
                for item in ae_candidates
            },
            validation_days,
            validation_dates,
        )
        predict_seconds += time.perf_counter() - started_predict
    pspline_candidates = tuple(
        item for item in active
        if isinstance(predictors[item.candidate_id], PSplineFit)
    )
    pspline_batched_predictions: dict[tuple[str, str], np.ndarray] = {}
    if pspline_candidates:
        started_predict = time.perf_counter()
        fits = tuple(
            predictors[item.candidate_id] for item in pspline_candidates
        )
        for date_value in validation_dates:
            day = validation_days[date_value]
            matrix = predict_pspline_path(
                fits, day.features[day.prediction_mask],
            )
            for column, candidate in enumerate(pspline_candidates):
                pspline_batched_predictions[candidate.candidate_id, date_value] = (
                    matrix[:, column]
                )
        predict_seconds += time.perf_counter() - started_predict
    affine_candidates = tuple(
        item for item in active
        if isinstance(
            predictors[item.candidate_id],
            (LinearFit, SparseGroupFit, WeightedPLSFit),
        )
    )
    affine_prediction_matrices: dict[str, np.ndarray] = {}
    affine_candidate_columns = {
        candidate.candidate_id: column
        for column, candidate in enumerate(affine_candidates)
    }
    if affine_candidates:
        coefficients = []
        intercepts = []
        for candidate in affine_candidates:
            predictor = predictors[candidate.candidate_id]
            coefficients.append(np.asarray(predictor.coefficient, dtype=np.float64))
            if isinstance(predictor, WeightedPLSFit):
                intercepts.append(float(
                    predictor.y_mean - predictor.x_mean @ predictor.coefficient
                ))
            else:
                intercepts.append(float(predictor.intercept))
        coefficient_matrix = np.column_stack(coefficients)
        intercept_vector = np.asarray(intercepts, dtype=np.float64)
        started_predict = time.perf_counter()
        for date_value in validation_dates:
            day = validation_days[date_value]
            affine_prediction_matrices[date_value] = (
                day.features[day.prediction_mask] @ coefficient_matrix
                + intercept_vector
            )
        predict_seconds += time.perf_counter() - started_predict
    started_batched_evaluate = time.perf_counter()
    evaluation_return_ranks = {
        date_value: average_rank(
            validation_days[date_value].raw_return[
                validation_days[date_value].evaluation_mask
            ]
        )
        for date_value in validation_dates
        if validation_days[date_value].data_valid
    }
    ae_batched_rankics: dict[tuple[str, str], float] = {}
    if ae_candidates:
        for date_value in validation_dates:
            day = validation_days[date_value]
            if not day.data_valid:
                continue
            evaluation_within_prediction = day.evaluation_mask[day.prediction_mask]
            score_matrix = np.column_stack([
                ae_batched_predictions[candidate.candidate_id, date_value][
                    evaluation_within_prediction
                ]
                for candidate in ae_candidates
            ])
            values = _candidate_local_rankic_columns(
                score_matrix, evaluation_return_ranks[date_value],
            )
            ae_batched_rankics.update({
                (candidate.candidate_id, date_value): float(values[index])
                for index, candidate in enumerate(ae_candidates)
            })
    affine_batched_rankics: dict[tuple[str, str], float] = {}
    if affine_candidates:
        for date_value in validation_dates:
            day = validation_days[date_value]
            if not day.data_valid:
                continue
            evaluation_within_prediction = day.evaluation_mask[day.prediction_mask]
            score_matrix = affine_prediction_matrices[date_value][
                evaluation_within_prediction
            ]
            values = _candidate_local_rankic_columns(
                score_matrix, evaluation_return_ranks[date_value],
            )
            affine_batched_rankics.update({
                (candidate.candidate_id, date_value): float(values[index])
                for index, candidate in enumerate(affine_candidates)
            })
    evaluate_seconds += time.perf_counter() - started_batched_evaluate
    for candidate in active:
        daily_values = []
        candidate_scores: list[tuple[str, np.ndarray]] = []
        score_failure: CandidateFailure | None = None
        predictor = predictors[candidate.candidate_id]
        for date_value in validation_dates:
            day = validation_days[date_value]
            started_predict = time.perf_counter()
            score = np.full(day.features.shape[0], np.nan, dtype=np.float64)
            if isinstance(predictor, BoosterPredictor) and predictor.family == "xgboost":
                predicted = predictor.model.predict(
                    xgboost_validation_matrices[date_value],
                    iteration_range=(0, predictor.checkpoint),
                )
            elif isinstance(predictor, AEPredictor):
                predicted = ae_batched_predictions[
                    (candidate.candidate_id, date_value)
                ]
            elif isinstance(predictor, PSplineFit):
                predicted = pspline_batched_predictions[
                    (candidate.candidate_id, date_value)
                ]
            elif isinstance(predictor, (LinearFit, SparseGroupFit, WeightedPLSFit)):
                predicted = affine_prediction_matrices[date_value][
                    :, affine_candidate_columns[candidate.candidate_id]
                ]
            else:
                predicted = predictor.predict(day.features[day.prediction_mask])
            predicted = np.asarray(predicted, dtype=np.float64)
            if not np.isfinite(predicted).all():
                score_failure = CandidateFailure(
                    candidate.candidate_id, candidate.family,
                    candidate.checkpoint, "validation_score",
                    "NonfinitePrediction", "nonfinite_prediction",
                    f"candidate prediction is nonfinite on date {day.value}",
                )
                predict_seconds += time.perf_counter() - started_predict
                break
            score[day.prediction_mask] = predicted
            predict_seconds += time.perf_counter() - started_predict
            started_evaluate = time.perf_counter()
            if day.data_valid:
                evaluation = score[day.evaluation_mask]
                if not np.isfinite(evaluation).all():
                    score_failure = CandidateFailure(
                        candidate.candidate_id, candidate.family,
                        candidate.checkpoint, "validation_score",
                        "IncompleteEvaluationScore",
                        "missing_or_nonfinite_evaluation_score",
                        f"candidate score is incomplete/nonfinite on data-valid date {day.value}",
                    )
                    evaluate_seconds += time.perf_counter() - started_evaluate
                    break
                if np.ptp(evaluation) <= 1.0e-12:
                    score_failure = CandidateFailure(
                        candidate.candidate_id, candidate.family,
                        candidate.checkpoint, "validation_score",
                        "ConstantCandidateScore", "constant_candidate_score",
                        f"candidate score is constant on data-valid date {day.value}",
                    )
                    evaluate_seconds += time.perf_counter() - started_evaluate
                    break
                value = (
                    ae_batched_rankics[candidate.candidate_id, date_value]
                    if isinstance(predictor, AEPredictor)
                    else affine_batched_rankics[candidate.candidate_id, date_value]
                    if isinstance(
                        predictor, (LinearFit, SparseGroupFit, WeightedPLSFit)
                    )
                    else daily_rankic_against_ranked_returns(
                        evaluation, evaluation_return_ranks[date_value]
                    )
                )
            else:
                value = np.nan
            evaluate_seconds += time.perf_counter() - started_evaluate
            if retain_scores:
                candidate_scores.append((date_value, score))
            if day.data_valid:
                daily_values.append(value)
        if score_failure is not None:
            candidate_failures.append(score_failure.to_dict())
            continue
        keys: dict[str, str] = {}
        for date_value, score in candidate_scores:
            key = f"s{len(score_arrays):06d}"
            score_arrays[key] = score
            keys[date_value] = key
        records.append({
            **_candidate_record(candidate), "inner_fold_id": fold_id,
            "seed": task.seed, "daily_rankic": daily_values, "score_keys": keys,
        })
    phase_seconds["predict"] = predict_seconds
    phase_seconds["evaluate"] = evaluate_seconds
    task_root = shard_root / task.task_id
    payload = {
        "schema_version": "intraday_ml_fine_fit_task_v2", "status": "complete",
        "phase": phase, "task_id": task.task_id,
        "context_fold": task.selection_context["context_fold"],
        "inner_fold_id": fold_id, "seed": task.seed,
        "candidate_results": records,
        "candidate_failures": candidate_failures,
        "checkpoint_group_diagnostics": checkpoint_diagnostics,
        "phase_seconds": phase_seconds,
    }
    if phase == "outer_refit":
        started_model_serialize = time.perf_counter()
        model_path = _dump_outer_refit_models(task_root, predictors)
        phase_seconds["serialize"] += (
            time.perf_counter() - started_model_serialize
        )
        payload["outer_refit_models_file"] = model_path.name
        payload["outer_refit_models_sha256"] = sha256_file(model_path)
    return _write_shard(task_root, task, payload, score_arrays)


def _reduce_coarse(task: TaskSpec, shard_root: Path, specs: Mapping[str, TaskSpec]) -> dict[str, Any]:
    reduce_started = time.perf_counter()
    rows: dict[str, dict[str, Any]] = {}
    daily: dict[str, list[float]] = {}
    failures: list[dict[str, Any]] = []
    for dependency in task.dependencies:
        payload, _ = _load_shard(
            shard_root, dependency, specs, load_scores=False,
        )
        failures.extend(payload.get("candidate_failures", ()))
        for row in payload["candidate_results"]:
            rows[row["candidate_id"]] = row
            daily[row["candidate_id"]] = list(row["daily_rankic"])
    failed_ids = {str(item["candidate_id"]) for item in failures}
    rows = {key: value for key, value in rows.items() if key not in failed_ids}
    daily = {key: value for key, value in daily.items() if key not in failed_ids}
    if not daily:
        raise ContractError("boosting coarse screen has no reachable candidates")
    order = [key for key, _ in sorted(rows.items(), key=lambda item: item[1]["candidate_order"])]
    selector = _selector(daily, order, multiplier=1.0)
    accepted = set(selector["acceptance_set"])
    signatures = sorted({_signature(PredictiveCandidate(
        row["candidate_id"], row["family"], row["base_id"], row["half_life_H"],
        row["hyperparameters"], row["checkpoint"], row["candidate_order"],
    )) for candidate_id, row in rows.items() if candidate_id in accepted})
    ranking = _ranking(daily, order)
    return _write_shard(shard_root / task.task_id, task, {
        "schema_version": "intraday_ml_boosting_coarse_screen_v2", "status": "complete",
        "family": task.family, "daily_rankic": daily, "complete_ranking": ranking,
        "selector": selector, "promoted_candidate_ids": selector["acceptance_set"],
        "promoted_signatures": signatures,
        "eliminated_candidate_ids": [item for item in ranking if item not in accepted],
        "candidate_failures": failures,
        "algorithmically_unreachable_candidate_failures": [
            item for item in failures
            if item.get("stage") == "checkpoint_reachability"
        ],
        "audit_only_not_oof": True,
        "phase_seconds": {"reduce": time.perf_counter() - reduce_started},
    })


def _reduce_broad(task: TaskSpec, shard_root: Path, specs: Mapping[str, TaskSpec]) -> dict[str, Any]:
    reduce_started = time.perf_counter()
    rows: dict[str, dict[str, Any]] = {}
    daily: dict[str, list[float]] = {}
    failures: list[dict[str, Any]] = []
    for dependency in task.dependencies:
        payload, _ = _load_shard(
            shard_root, dependency, specs, load_scores=False,
        )
        if payload["status"] == "skipped":
            continue
        failures.extend(payload.get("candidate_failures", ()))
        for row in payload["candidate_results"]:
            rows[row["candidate_id"]] = row
            daily.setdefault(row["candidate_id"], []).extend(row["daily_rankic"])
    failed_ids = {str(item["candidate_id"]) for item in failures}
    rows = {key: value for key, value in rows.items() if key not in failed_ids}
    daily = {key: value for key, value in daily.items() if key not in failed_ids}
    by_family: dict[str, list[str]] = {}
    for candidate_id, row in rows.items():
        by_family.setdefault(row["family"], []).append(candidate_id)
    promoted: dict[str, list[str]] = {}
    selectors: dict[str, Any] = {}
    for family, ids in by_family.items():
        order = sorted(ids, key=lambda key: rows[key]["candidate_order"])
        selector = _selector({key: daily[key] for key in order}, order, multiplier=2.0)
        top_five = _ranking({key: daily[key] for key in order}, order)[:5]
        accepted = set(top_five) | set(selector["acceptance_set"])
        promoted[family] = [key for key in order if key in accepted]
        selectors[family] = selector
    if not promoted:
        raise ContractError("fine broad reducer has no eligible candidates")
    return _write_shard(shard_root / task.task_id, task, {
        "schema_version": "intraday_ml_fine_broad_selection_v2", "status": "complete",
        "promoted_candidate_ids_by_family": promoted,
        "selectors_by_family": selectors, "daily_rankic_by_candidate": daily,
        "candidate_failures": failures,
        "algorithmically_unreachable_candidate_failures": [
            item for item in failures
            if item.get("stage") == "checkpoint_reachability"
        ],
        "phase_seconds": {"reduce": time.perf_counter() - reduce_started},
    })


def _score_records(payload: Mapping[str, Any], scores: Mapping[str, np.ndarray]) -> dict[tuple[str, str, int], dict[str, np.ndarray]]:
    output = {}
    if payload["status"] == "skipped":
        return output
    for row in payload["candidate_results"]:
        output[(row["inner_fold_id"], row["candidate_id"], int(row["seed"]))] = {
            date_value: scores[key] for date_value, key in row["score_keys"].items()
        }
    return output


def _reduce_final(
    task: TaskSpec, manifest: Mapping[str, Any], feature_root: Path, label_root: Path,
    shared_root: Path, shard_root: Path, specs: Mapping[str, TaskSpec],
    indirect_dependencies: Mapping[str, Sequence[str]], candidates: Mapping[str, PredictiveCandidate],
) -> dict[str, Any]:
    reduce_started = time.perf_counter()
    broad_id = task.dependencies[0]
    broad, _ = _load_shard(shard_root, broad_id, specs)
    fit_ids = tuple(indirect_dependencies[broad_id]) + tuple(task.dependencies[1:])
    records: dict[tuple[str, str, int], dict[str, np.ndarray]] = {}
    failures: list[dict[str, Any]] = []
    for dependency in fit_ids:
        payload, scores = _load_shard(shard_root, dependency, specs)
        failures.extend(payload.get("candidate_failures", ()))
        records.update(_score_records(payload, scores))
    failed_ids = {str(item["candidate_id"]) for item in failures}
    dataset = _dataset(manifest, feature_root, label_root, shared_root)
    selected: dict[str, Any] = {}
    final_daily_all: dict[str, list[float]] = {}
    for family, promoted_ids in broad["promoted_candidate_ids_by_family"].items():
        eligible_ids = [
            candidate_id for candidate_id in promoted_ids
            if candidate_id not in failed_ids
        ]
        if not eligible_ids:
            raise ContractError(
                f"all promoted candidates failed explicit validation for {family}"
            )
        final_daily: dict[str, list[float]] = {}
        for candidate_id in eligible_ids:
            candidate = candidates[candidate_id]
            if family not in STOCHASTIC_FAMILIES:
                final_daily[candidate_id] = list(broad["daily_rankic_by_candidate"][candidate_id])
                continue
            fold_ids = sorted({key[0] for key in records if key[1] == candidate_id})
            values: list[float] = []
            for fold_id in fold_ids:
                seed_maps = [
                    records[(fold_id, candidate_id, seed)] for seed in MODEL_SEEDS
                    if (fold_id, candidate_id, seed) in records
                ]
                if len(seed_maps) != len(MODEL_SEEDS):
                    raise ContractError(f"promoted stochastic candidate lacks all seeds: {candidate_id}/{fold_id}")
                values.extend(_rankics_from_scores(dataset, _ensemble_seed_scores(seed_maps)))
            final_daily[candidate_id] = values
        order = sorted(eligible_ids, key=lambda key: candidates[key].order)
        selector = _selector(final_daily, order, multiplier=1.0)
        chosen = candidates[selector["acceptance_set"][0]]
        selected[family] = {**_candidate_record(chosen), "selector": selector}
        final_daily_all.update(final_daily)
    return _write_shard(shard_root / task.task_id, task, {
        "schema_version": "intraday_ml_fine_final_selection_v2", "status": "complete",
        "context_fold": task.selection_context["context_fold"],
        "selected_by_family": selected, "daily_rankic_by_candidate": final_daily_all,
        "candidate_failures": failures,
        "phase_seconds": {"reduce": time.perf_counter() - reduce_started},
    })


def _reduce_oof(
    task: TaskSpec, manifest_path: Path, manifest: Mapping[str, Any], feature_root: Path,
    label_root: Path, shared_root: Path, shard_root: Path, specs: Mapping[str, TaskSpec],
    business_revision: str,
) -> dict[str, Any]:
    reduce_started = time.perf_counter()
    payloads = []
    score_records: dict[tuple[str, str, int], dict[str, np.ndarray]] = {}
    for dependency in task.dependencies:
        payload, scores = _load_shard(shard_root, dependency, specs)
        payloads.append(payload)
        score_records.update(_score_records(payload, scores))
    dataset = _dataset(manifest, feature_root, label_root, shared_root)
    selected = payloads[0]["selected_by_family"]
    prediction_parts = []
    daily_rows = []
    seed_rows = []
    for family, candidate in selected.items():
        candidate_id = candidate["candidate_id"]
        fold_id = str(task.outer_fold)
        seed_maps = [
            score_records[(fold_id, candidate_id, seed)]
            for seed in sorted({key[2] for key in score_records if key[0] == fold_id and key[1] == candidate_id})
        ]
        ensemble = _ensemble_seed_scores(seed_maps)
        for date_value, score in ensemble.items():
            day = dataset.metadata(date_value)
            if day.data_valid:
                seed_rankics = [
                    daily_rankic(item[date_value][day.evaluation_mask], day.raw_return[day.evaluation_mask])
                    for item in seed_maps
                ]
                daily_rows.append({
                    "date": date_value, "fold_id": fold_id, "family": family,
                    "candidate_id": candidate_id,
                    "daily_rankic": daily_rankic(score[day.evaluation_mask], day.raw_return[day.evaluation_mask]),
                })
                seed_rows.append({
                    "date": date_value, "fold_id": fold_id, "family": family,
                    "candidate_id": candidate_id, "seed_count": len(seed_maps),
                    "seed_rankic_range": float(max(seed_rankics) - min(seed_rankics)),
                })
            mask = day.prediction_mask
            prediction_parts.append(pd.DataFrame({
                "date": date_value, "code": day.codes[mask], "fold_id": fold_id,
                "pipeline_id": family, "model_id": family,
                "representation_id": {"pcr_ridge": "pca", "weighted_pls": "pls", "ae_ridge": "ae", "raw_plus_ae_ridge": "raw_plus_ae"}.get(family, "raw"),
                "preprocessing_mode": "same_day_robust_z_clip10", "candidate_id": candidate_id,
                "seed_ensemble_id": "three_seed_mean" if len(seed_maps) == 3 else "deterministic",
                "continuous_score": score[mask],
                "alpha_feature_valid_count": day.alpha_feature_valid_count[mask],
                "prediction_valid": True, "business_revision": business_revision,
                "data_manifest_hash": sha256_file(manifest_path),
                "design_freeze_hash_nullable": None,
            }))
    root = shard_root / task.task_id
    root.mkdir(parents=True, exist_ok=True)
    started_serialize = time.perf_counter()
    pd.concat(prediction_parts, ignore_index=True).to_parquet(root / "OUTER_OOF.parquet", index=False)
    pd.DataFrame(daily_rows).to_parquet(root / "DAILY_RANKIC.parquet", index=False)
    pd.DataFrame(seed_rows).to_parquet(root / "SEED_DIAGNOSTICS.parquet", index=False)
    serialize_seconds = time.perf_counter() - started_serialize
    return _write_shard(root, task, {
        "schema_version": "intraday_ml_fine_outer_oof_v2", "status": "complete",
        "outer_fold": task.outer_fold, "selected_by_family": selected,
        "phase_seconds": {
            "reduce": time.perf_counter() - reduce_started - serialize_seconds,
            "serialize": serialize_seconds,
        },
    })


def _execute_task(
    task: TaskSpec,
) -> dict[str, Any]:
    if _PREDICTIVE_WORKER_CONTEXT is None:
        raise ContractError("predictive worker immutable context is absent")
    context = _PREDICTIVE_WORKER_CONTEXT
    specs = context["specs"]
    indirect_dependencies = context["indirect_dependencies"]
    dataset_manifest_path = context["dataset_manifest_path"]
    manifest = context["manifest"]
    folds = context["folds"]
    candidate_table = context["candidate_table"]
    candidate_map = context["candidate_map"]
    feature_root = context["feature_root"]
    label_root = context["label_root"]
    shared_root = context["shared_root"]
    shard_root = context["shard_root"]
    pspline_row_block_size = context["pspline_row_block_size"]
    business_revision = context["business_revision"]
    phase = str(task.selection_context["phase"])
    if phase in {"coarse_screen_fit", "inner_broad_fit", "promoted_seed_fit"}:
        ids = tuple(str(item) for item in task.selection_context["candidate_ids"])
        return _execute_fit(
            task, tuple(candidate_map[item] for item in ids), manifest, folds,
            candidate_table, feature_root, label_root, shared_root, shard_root,
            specs, pspline_row_block_size,
        )
    if phase == "coarse_screen_reducer":
        return _reduce_coarse(task, shard_root, specs)
    if phase == "broad_selection_reducer":
        return _reduce_broad(task, shard_root, specs)
    if phase == "final_selection_reducer":
        return _reduce_final(
            task, manifest, feature_root, label_root, shared_root, shard_root,
            specs, indirect_dependencies, candidate_map,
        )
    if phase == "outer_refit":
        selector, _ = _load_shard(
            shard_root, task.dependencies[0], specs, load_scores=False,
        )
        selected = tuple(
            candidate_map[row["candidate_id"]]
            for row in selector["selected_by_family"].values()
        )
        result = _execute_fit(
            task, selected, manifest, folds, candidate_table, feature_root,
            label_root, shared_root, shard_root, specs, pspline_row_block_size,
        )
        payload, _ = _load_shard(
            shard_root, task.task_id, specs, load_scores=False,
        )
        payload["selected_by_family"] = selector["selected_by_family"]
        # Republish after adding the selection identity; remove the first manifest.
        (shard_root / task.task_id / "SHARD_COMPLETE.json").unlink()
        return _write_shard(shard_root / task.task_id, task, payload)
    if phase == "outer_oof_reducer":
        return _reduce_oof(
            task, dataset_manifest_path, manifest, feature_root, label_root,
            shared_root, shard_root, specs, business_revision,
        )
    raise ContractError(f"unknown fine predictive task phase: {phase}")


def run_fine_predictive_batch_v2(
    *, batch: str, graph: TaskGraph, dataset_manifest_path: Path,
    fold_manifest_path: Path, candidate_table: Mapping[str, Any],
    selected_families: Sequence[str], feature_root: Path, label_root: Path,
    output_root: Path, scratch_root: Path, business_revision: str,
    runtime_compute: Mapping[str, Any], family_policy: Mapping[str, Any] | None,
    pspline_row_block_size: int, task_callback=None, retry_limit: int = 1,
    retry_backoff_seconds: float = 0.0,
) -> dict[str, Any]:
    """Execute every fit and reducer node in one immutable resource DAG."""

    inventory = materialize_task_inventory(graph, output_root)
    shard_root = Path(scratch_root) / "predictive_v2_shards"
    shared_root = Path(os.environ.get(
        "ALGOBENCH_ML_STUDY_SHARED_CACHE_ROOT",
        str(Path(scratch_root) / "predictive_v2_shared"),
    ))
    shard_root.mkdir(parents=True, exist_ok=True)
    shared_root.mkdir(parents=True, exist_ok=True)
    indirect = {
        task.task_id: tuple(task.dependencies) for task in graph.tasks
    }
    tasks = tuple(ScheduledTask(
        task.task_id, task.family, task.resource_request, _execute_task,
        (task,),
        estimated_cost=task.estimated_cost, dependencies=task.dependencies,
        max_concurrency=task.max_concurrency, task_spec=task,
    ) for task in graph.tasks)
    restored: dict[str, ScheduledResult] = {}
    for task in graph.tasks:
        root = shard_root / task.task_id
        if not (root / "SHARD_COMPLETE.json").is_file():
            continue
        shard = load_task_shard(root, task)
        restored[task.task_id] = ScheduledResult(
            task.task_id,
            task.family,
            {"task_root": str(root.resolve()), "shard_sha256": shard.manifest_sha256},
            0,
            0.0,
        )
    scheduler_contract: dict[str, Any] = {"runtime_compute": runtime_compute}
    if family_policy is not None:
        scheduler_contract["family_policy"] = family_policy
    scheduler = ResourceScheduler(
        scheduler_contract, retry_limit=retry_limit,
        retry_backoff_seconds=retry_backoff_seconds,
        worker_initializer=_initialize_predictive_worker,
        worker_initargs=(
            graph.tasks, indirect, dataset_manifest_path, fold_manifest_path,
            candidate_table, tuple(selected_families), feature_root, label_root,
            shared_root, shard_root, pspline_row_block_size, business_revision,
        ),
    )

    def progress(event, task, detail):
        if task_callback is None:
            return
        if event == "start":
            task_callback("start", {
                "task_id": task.task_id, "family": task.family,
                "fold": task.task_spec.selection_context.get("context_fold"),
                "candidate": task.task_spec.candidate, "seed": task.task_spec.seed,
                "pid": detail["pid"],
            })
        elif event == "complete":
            task_callback("finish", {"task_id": task.task_id})
        elif event == "restore":
            task_callback("restore", {"task_id": task.task_id})
        elif event in {"retry", "heartbeat"}:
            task_callback(event, {"task_id": task.task_id})

    scheduled = scheduler.run(
        tasks, event_callback=progress, initial_results=restored,
    )
    reduction: DeterministicReducer[dict[str, Any]] = DeterministicReducer(graph)
    for result in scheduled:
        root = Path(result.value["task_root"])
        shard = load_task_shard(root, graph.task(result.task_id))
        reduction.add(result.task_id, result.value, shard_sha256=shard.manifest_sha256)

    oof_tasks = [task for task in graph.tasks if task.selection_context["phase"] == "outer_oof_reducer"]
    prediction_frames = [pd.read_parquet(shard_root / task.task_id / "OUTER_OOF.parquet") for task in oof_tasks]
    daily_frames = [pd.read_parquet(shard_root / task.task_id / "DAILY_RANKIC.parquet") for task in oof_tasks]
    seed_frames = [pd.read_parquet(shard_root / task.task_id / "SEED_DIAGNOSTICS.parquet") for task in oof_tasks]
    predictions = pd.concat(prediction_frames, ignore_index=True)
    daily = pd.concat(daily_frames, ignore_index=True)
    seed = pd.concat(seed_frames, ignore_index=True)
    prefix = batch.upper()
    prediction_path = output_root / f"predictions/{prefix}_OUTER_OOF.parquet"
    daily_path = output_root / f"evaluation/{prefix}_DAILY_RANKIC.parquet"
    seed_path = output_root / f"evaluation/{prefix}_SEED_DIAGNOSTICS.parquet"
    prediction_path.parent.mkdir(parents=True, exist_ok=True)
    daily_path.parent.mkdir(parents=True, exist_ok=True)
    predictions.to_parquet(prediction_path, index=False)
    daily.to_parquet(daily_path, index=False)
    seed.to_parquet(seed_path, index=False)

    import joblib

    model_records: list[dict[str, Any]] = []
    model_values: dict[str, Any] = {}
    for task in graph.tasks:
        if task.selection_context["phase"] != "outer_refit":
            continue
        root = shard_root / task.task_id
        shard = load_task_shard(root, task)
        payload = json.loads((root / "TASK_RESULT.json").read_text(encoding="utf-8"))
        model_path = root / str(payload.get("outer_refit_models_file", ""))
        if (
            not model_path.is_file()
            or sha256_file(model_path) != payload.get("outer_refit_models_sha256")
            or model_path.name not in shard.files
        ):
            raise ContractError("outer-refit model shard identity differs")
        fitted = joblib.load(model_path)
        if not isinstance(fitted, Mapping):
            raise ContractError("outer-refit model shard is not a mapping")
        candidates_by_id = {
            str(row["candidate_id"]): row
            for row in payload["candidate_results"]
        }
        if set(fitted) != set(candidates_by_id):
            raise ContractError("outer-refit fitted candidate coverage differs")
        for candidate_id, model in fitted.items():
            row = candidates_by_id[candidate_id]
            key = f"{task.outer_fold}|{row['family']}|{task.seed}"
            if key in model_values:
                raise ContractError("outer-refit model bundle key is duplicated")
            model_values[key] = model
            model_records.append({
                "key": key, "outer_fold": task.outer_fold,
                "family": row["family"], "seed": task.seed,
                "candidate_id": candidate_id, "task_id": task.task_id,
                "task_shard_sha256": shard.manifest_sha256,
            })
    model_bundle_path = output_root / f"{prefix}_OUTER_REFIT_MODELS.joblib"
    joblib.dump({
        "schema_version": "intraday_ml_outer_refit_model_bundle_v1",
        "batch": batch, "records": model_records, "models": model_values,
        "business_revision": business_revision,
    }, model_bundle_path, compress=0)

    selector_tasks = [task for task in graph.tasks if task.selection_context["phase"] == "final_selection_reducer"]
    selections = []
    final_selections = []
    for task in selector_tasks:
        payload, _ = _load_shard(shard_root, task.task_id, {item.task_id: item for item in graph.tasks})
        for family, row in payload["selected_by_family"].items():
            record = {
                "outer_fold_id": None if task.outer_fold is None else task.outer_fold,
                "family": family, "status": "selected",
                "selected_candidate_id": row["candidate_id"],
                "final_observed_best": row["selector"]["observed_best"],
                "final_acceptance_set": row["selector"]["acceptance_set"],
                "selection_indices_sha256": row["selector"]["indices_sha256"],
            }
            if task.outer_fold is None:
                final_selections.append({**record, "candidate": {
                    **{key: value for key, value in row.items() if key != "selector"},
                    "base_config": dict(_base_row(candidate_table, PredictiveCandidate(
                        row["candidate_id"], row["family"], row["base_id"], row["half_life_H"],
                        row["hyperparameters"], row["checkpoint"], row["candidate_order"],
                    ))),
                }})
            else:
                selections.append(record)
    selections_path = output_root / f"{prefix}_INNER_SELECTIONS.json"
    final_path = output_root / f"{prefix}_FINAL_CONFIG_SELECTIONS.json"
    failures_path = output_root / f"{prefix}_FAILURES.json"
    candidate_failures = []
    for task in graph.tasks:
        if task.selection_context["phase"] not in {
            "coarse_screen_fit", "inner_broad_fit", "promoted_seed_fit",
        }:
            continue
        payload = json.loads(
            (shard_root / task.task_id / "TASK_RESULT.json").read_text(
                encoding="utf-8"
            )
        )
        candidate_failures.extend({
            **dict(item), "task_id": task.task_id,
            "task_phase": task.selection_context["phase"],
            "context_fold": task.selection_context.get("context_fold"),
            "inner_fold": task.inner_fold, "half_life_H": task.H,
            "seed": task.seed,
        } for item in payload.get("candidate_failures", ()))
    atomic_write_json(selections_path, {"schema_version": "intraday_ml_inner_selections_v2", "batch": batch, "selections": selections})
    atomic_write_json(final_path, {"schema_version": "intraday_ml_full_development_final_config_v2", "batch": batch, "selections": final_selections})
    atomic_write_json(failures_path, {
        "schema_version": "intraday_ml_candidate_failures_v2",
        "batch": batch, "failures": candidate_failures,
    })
    result = {
        "schema_version": "intraday_ml_development_result_v2", "status": "complete",
        "batch": batch, "development_complete": False, "completion_scope": "family_batch",
        "candidate_count": len(render_predictive_candidates(
            candidate_table, tuple(selected_families),
            feature_hash=json.loads(dataset_manifest_path.read_text(encoding="utf-8"))["feature_inventory_logical_hash"],
        )),
        "prediction_row_count": len(predictions), "daily_rankic_row_count": len(daily),
        "candidate_failure_count": len(candidate_failures),
        "predictions_path": str(prediction_path.resolve()), "predictions_sha256": sha256_file(prediction_path),
        "daily_rankic_path": str(daily_path.resolve()), "daily_rankic_sha256": sha256_file(daily_path),
        "seed_diagnostics_path": str(seed_path.resolve()), "seed_diagnostics_sha256": sha256_file(seed_path),
        "inner_selections_path": str(selections_path.resolve()), "inner_selections_sha256": sha256_file(selections_path),
        "final_config_selections_path": str(final_path.resolve()), "final_config_selections_sha256": sha256_file(final_path),
        "failures_path": str(failures_path.resolve()), "failures_sha256": sha256_file(failures_path),
        "outer_refit_models_path": str(model_bundle_path.resolve()),
        "outer_refit_models_sha256": sha256_file(model_bundle_path),
        "outer_refit_model_count": len(model_values),
        "candidate_table_logical_hash": logical_hash(candidate_table),
        "restricted_label_roles_opened": [], "task_inventory": inventory,
        "resource_scheduler": scheduler.contract_record(),
        "deterministic_reduction": reduction.provenance_record(),
    }
    atomic_write_json(output_root / "DEVELOPMENT_RESULT.json", result)
    return result
