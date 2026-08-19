"""Deterministic attribution sampling, LOFO coverage, and BY multiplicity."""

from __future__ import annotations

import gc
import hashlib
import json
import multiprocessing as mp
import os
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from .artifacts import atomic_write_json, sha256_file
from .contracts import ContractError, logical_hash
from .data import atomic_write_parquet
from .metrics import (
    average_rank, daily_rankic, daily_rankic_against_ranked_returns,
    daily_rankic_columns_against_ranked_returns,
)
from .model_adapters import PredictiveCandidate, fit_checkpoint_group
from .development import DevelopmentDataset
from .linear_models import (
    WeightedSufficientStatistics, fit_coordinate_descent_path,
    fit_weighted_ridge_from_statistics, prepare_coordinate_descent,
    prepare_weighted_sufficient_statistics,
)


TREE_SHAP_FEATURE_PERTURBATION = "tree_path_dependent"
FACTOR_SIGN_WORKERS = 4
ATTRIBUTION_CPU_PREDICTION_WORKERS_ENV = (
    "ALGOBENCH_ML_GLOBAL_CPU_CAPACITY"
)
GPU_ATTRIBUTION_FAMILIES = frozenset({
    "ae_ridge", "raw_plus_ae_ridge", "xgboost",
})
ATTRIBUTION_CPU_LANE_CAPACITY = 8
ATTRIBUTION_CPU_FAMILY_PROCESSES = 4


def shared_hash_sample(keys: Sequence[tuple[str, str]], *, salt: str, sample_size: int) -> np.ndarray:
    if sample_size < 1:
        raise ContractError("attribution sample size must be positive")
    scored = []
    for index, (day, code) in enumerate(keys):
        digest = hashlib.sha256(f"{salt}|{day}|{code}".encode("utf-8")).digest()
        scored.append((digest, index))
    return np.asarray([index for _, index in sorted(scored)[: min(sample_size, len(scored))]], dtype=np.int64)


def date_balanced_attribution_sample(
    keys: Sequence[tuple[str, str]], *, salt: str = "oof_attribution_v1",
    per_date_cap: int = 128, total_cap: int = 20000,
) -> np.ndarray:
    if per_date_cap < 1 or total_cap < 1:
        raise ContractError("date-balanced hash sample caps must be positive")
    by_date: dict[str, list[tuple[bytes, int]]] = {}
    for index, (value, code) in enumerate(keys):
        digest = hashlib.sha256(f"{salt}|{value}|{code}".encode()).digest()
        by_date.setdefault(str(value), []).append((digest, index))
    selected = {value: sorted(rows)[:per_date_cap] for value, rows in by_date.items()}
    total = sum(len(rows) for rows in selected.values())
    if total > total_cap:
        dates = sorted(selected)
        base, remainder = divmod(total_cap, len(dates))
        rotated = sorted(dates, key=lambda value: hashlib.sha256(f"{salt}|date|{value}".encode()).digest())
        allowance = {value: base + (position < remainder) for position, value in enumerate(rotated)}
        selected = {value: rows[:allowance[value]] for value, rows in selected.items()}
    return np.asarray(sorted(index for rows in selected.values() for _, index in rows), dtype=np.int64)


def _mean_daily_rankic(score: np.ndarray, target: np.ndarray, dates: np.ndarray) -> float:
    # Attribution intentionally uses at most 128 stocks/date.  Its sampling
    # contract is distinct from the >=1000-row data-valid gate already applied
    # before OOF candidates become eligible.
    values = [
        daily_rankic(score[dates == value], target[dates == value], minimum_count=2)
        for value in np.unique(dates)
    ]
    return float(np.mean(values))


def _mean_daily_rankic_lofo(
    score: np.ndarray, target: np.ndarray, dates: np.ndarray,
) -> tuple[float, int]:
    """Score LOFO refits, assigning metric-defined constants zero skill."""

    values: list[float] = []
    constant_days = 0
    for value in np.unique(dates):
        mask = dates == value
        daily_score = score[mask]
        # Match daily_rankic's frozen constant-score boundary exactly.  A
        # numerically flat LOFO refit (range <= 1e-12) is not a failed model
        # candidate: the registered attribution convention records zero skill
        # and the affected date count.  Candidate selection remains strict.
        if len(daily_score) >= 2 and np.ptp(daily_score) <= 1.0e-12:
            values.append(0.0)
            constant_days += 1
        else:
            values.append(daily_rankic(
                daily_score, target[mask], minimum_count=2,
            ))
    return float(np.mean(values)), constant_days


def _date_row_indices(dates: np.ndarray) -> tuple[np.ndarray, ...]:
    return tuple(np.flatnonzero(dates == value) for value in np.unique(dates))


def _mean_daily_rankic_rows(
    score: np.ndarray, target: np.ndarray, rows_by_date: Sequence[np.ndarray],
) -> float:
    return float(np.mean([
        daily_rankic(score[rows], target[rows], minimum_count=2)
        for rows in rows_by_date
    ]))


def _mean_daily_rankic_columns(
    scores: np.ndarray,
    ranked_targets_by_date: Sequence[tuple[np.ndarray, np.ndarray]],
) -> np.ndarray:
    """Evaluate every repeat column while reusing immutable daily target ranks."""

    matrix = np.asarray(scores, dtype=np.float64)
    if matrix.ndim != 2 or matrix.shape[0] < 1:
        raise ContractError("permutation score batch is invalid")
    daily = []
    for rows, return_rank in ranked_targets_by_date:
        daily.append(daily_rankic_columns_against_ranked_returns(
            matrix[:, rows].T, return_rank, minimum_count=2,
        ))
    return np.mean(np.stack(daily), axis=0)


def _mean_daily_rankic_rows_attribution(
    score: np.ndarray, target: np.ndarray,
    rows_by_date: Sequence[np.ndarray],
) -> tuple[float, int]:
    """Evaluate an attribution intervention with explicit zero-skill flats."""

    values: list[float] = []
    constant_days = 0
    for rows in rows_by_date:
        daily_score = np.asarray(score[rows], dtype=np.float64)
        if np.ptp(daily_score) <= 1.0e-12:
            values.append(0.0)
            constant_days += 1
        else:
            values.append(daily_rankic(
                daily_score, target[rows], minimum_count=2,
            ))
    return float(np.mean(values)), constant_days


def _mean_daily_rankic_columns_attribution(
    scores: np.ndarray,
    ranked_targets_by_date: Sequence[tuple[np.ndarray, np.ndarray]],
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized intervention RankIC plus per-repeat constant-day counts."""

    matrix = np.asarray(scores, dtype=np.float64)
    if matrix.ndim != 2 or matrix.shape[0] < 1:
        raise ContractError("permutation score batch is invalid")
    daily: list[np.ndarray] = []
    constant_counts = np.zeros(matrix.shape[0], dtype=np.int64)
    for rows, return_rank in ranked_targets_by_date:
        same_day = matrix[:, rows]
        constant = np.ptp(same_day, axis=1) <= 1.0e-12
        constant_counts += constant.astype(np.int64)
        values = np.zeros(matrix.shape[0], dtype=np.float64)
        active = np.flatnonzero(~constant)
        if active.size:
            values[active] = daily_rankic_columns_against_ranked_returns(
                same_day[active].T, return_rank, minimum_count=2,
            )
        daily.append(values)
    return np.mean(np.stack(daily), axis=0), constant_counts


def within_date_permutation(
    predict: Callable[[np.ndarray], np.ndarray],
    x: np.ndarray,
    raw_return: np.ndarray,
    dates: Sequence[str],
    groups: Mapping[str, Sequence[int]],
    *,
    repeats: int,
    seed: int = 20260804,
    affine_coefficient: np.ndarray | None = None,
    additive_component_scores: np.ndarray | None = None,
    prediction_batch_repeats: int | None = None,
    prediction_workers: int = 1,
) -> pd.DataFrame:
    return within_date_permutation_reuse(
        predict, x, raw_return, dates,
        requests={"result": (groups, repeats)}, seed=seed,
        affine_coefficient=affine_coefficient,
        additive_component_scores=additive_component_scores,
        prediction_batch_repeats=prediction_batch_repeats,
        prediction_workers=prediction_workers,
    )["result"]


def _canonical_permutation_seed(seed: int, columns: tuple[int, ...]) -> int:
    payload = f"{int(seed)}|{','.join(str(value) for value in columns)}"
    return int.from_bytes(
        hashlib.sha256(payload.encode("ascii")).digest()[:16], "little",
    )


def _permutation_record(
    group_id: str, indices: tuple[int, ...], repeats: int,
    deltas: np.ndarray, constant_days: np.ndarray, *,
    baseline_constant_days: int,
) -> dict[str, Any]:
    values = np.asarray(deltas[:repeats], dtype=np.float64)
    constants = np.asarray(constant_days[:repeats], dtype=np.int64)
    if (
        values.shape != (repeats,) or not np.isfinite(values).all()
        or constants.shape != (repeats,) or (constants < 0).any()
    ):
        raise ContractError("permutation repeat statistics are incomplete")
    return {
        "group_id": str(group_id), "column_count": len(indices),
        "repeats": repeats,
        "delta_mean_daily_rankic": float(np.mean(values)),
        "delta_p025": float(np.quantile(values, 0.025, method="linear")),
        "delta_p975": float(np.quantile(values, 0.975, method="linear")),
        "sign_stability": float(np.mean(values > 0)),
        "baseline_constant_prediction_day_count": int(
            baseline_constant_days
        ),
        "intervention_constant_prediction_day_count": int(constants.sum()),
    }


def within_date_permutation_reuse(
    predict: Callable[[np.ndarray], np.ndarray],
    x: np.ndarray,
    raw_return: np.ndarray,
    dates: Sequence[str],
    *,
    requests: Mapping[
        str, tuple[Mapping[str, Sequence[int]], int]
    ],
    seed: int = 20260804,
    affine_coefficient: np.ndarray | None = None,
    additive_component_scores: np.ndarray | None = None,
    prediction_batch_repeats: int | None = None,
    prediction_workers: int = 1,
) -> dict[str, pd.DataFrame]:
    """Evaluate canonical column interventions once and retain every alias."""

    features = np.asarray(x, dtype=np.float64)
    target = np.asarray(raw_return, dtype=np.float64)
    day = np.asarray(dates, dtype=str)
    if features.ndim != 2 or target.shape != (len(features),) or day.shape != target.shape:
        raise ContractError("permutation attribution arrays do not align")
    baseline = np.asarray(predict(features), dtype=np.float64)
    if baseline.shape != target.shape or not np.isfinite(baseline).all():
        raise ContractError("permutation baseline prediction is invalid")
    coefficient = None
    if affine_coefficient is not None:
        coefficient = np.asarray(affine_coefficient, dtype=np.float64)
        if (
            coefficient.shape != (features.shape[1],)
            or not np.isfinite(coefficient).all()
        ):
            raise ContractError("affine permutation coefficient is invalid")
    components = None
    if additive_component_scores is not None:
        components = np.asarray(additive_component_scores, dtype=np.float64)
        if (
            components.shape != features.shape
            or not np.isfinite(components).all()
            or coefficient is not None
        ):
            raise ContractError("additive permutation component scores are invalid")
    rows_by_date = _date_row_indices(day)
    baseline_rankic, baseline_constant_days = (
        _mean_daily_rankic_rows_attribution(
            baseline, target, rows_by_date,
        )
    )
    ranked_targets_by_date = tuple(
        (rows, average_rank(target[rows])) for rows in rows_by_date
    )
    if not requests:
        raise ContractError("permutation request inventory is empty")
    if (
        not isinstance(prediction_workers, int)
        or isinstance(prediction_workers, bool)
        or prediction_workers < 1
    ):
        raise ContractError("permutation prediction workers are invalid")
    canonical_repeats: dict[tuple[int, ...], int] = {}
    request_rows: dict[str, list[tuple[str, tuple[int, ...], int]]] = {}
    for request_id, (groups, repeats) in requests.items():
        repeat_count = int(repeats)
        if not request_id or not groups or repeat_count < 1:
            raise ContractError("permutation request is invalid")
        rows = []
        for group_id, columns in groups.items():
            indices = tuple(int(value) for value in columns)
            if (
                not indices or len(set(indices)) != len(indices)
                or min(indices) < 0 or max(indices) >= features.shape[1]
            ):
                raise ContractError(
                    f"permutation group indices invalid: {group_id}"
                )
            canonical = tuple(sorted(indices))
            canonical_repeats[canonical] = max(
                repeat_count, canonical_repeats.get(canonical, 0),
            )
            rows.append((str(group_id), canonical, repeat_count))
        request_rows[str(request_id)] = rows

    def evaluate_intervention(
        item: tuple[tuple[int, ...], int],
    ) -> tuple[tuple[int, ...], tuple[np.ndarray, np.ndarray]]:
        canonical, repeats = item
        indices = np.asarray(canonical, dtype=np.int64)
        batch_repeats = (
            repeats if prediction_batch_repeats is None
            else int(prediction_batch_repeats)
        )
        if batch_repeats < 1 or batch_repeats > repeats:
            raise ContractError("permutation prediction repeat batch is invalid")
        rng = np.random.Generator(np.random.PCG64DXSM(
            _canonical_permutation_seed(seed, canonical),
        ))
        deltas = []
        constant_days = []
        for start in range(0, repeats, batch_repeats):
            count = min(batch_repeats, repeats - start)
            if coefficient is None and components is None:
                permuted = np.tile(features, (count, 1))
            else:
                source = features if components is None else components
                permuted_columns = np.tile(source[:, indices], (count, 1))
            for local_repeat in range(count):
                offset = local_repeat * len(features)
                for rows in rows_by_date:
                    order = rng.permutation(rows)
                    target_rows = offset + rows
                    if coefficient is None and components is None:
                        permuted[np.ix_(target_rows, indices)] = features[
                            np.ix_(order, indices)
                        ]
                    else:
                        source = features if components is None else components
                        permuted_columns[target_rows] = source[
                            np.ix_(order, indices)
                        ]
            if coefficient is None and components is None:
                scores = np.asarray(predict(permuted), dtype=np.float64)
            else:
                # Affine and additive ensembles change only through the
                # permuted columns. Reuse frozen per-row contributions.
                source = features if components is None else components
                difference = (
                    permuted_columns - np.tile(
                        source[:, indices], (count, 1)
                    )
                )
                delta = (
                    difference @ coefficient[indices]
                    if components is None else difference.sum(axis=1)
                )
                scores = np.tile(baseline, count) + delta
            if (
                scores.shape != (count * len(features),)
                or not np.isfinite(scores).all()
            ):
                raise ContractError("batched permutation prediction is invalid")
            batch_rankic, batch_constant_days = (
                _mean_daily_rankic_columns_attribution(
                scores.reshape(count, len(features)), ranked_targets_by_date,
                )
            )
            deltas.extend((baseline_rankic - batch_rankic).tolist())
            constant_days.extend(batch_constant_days.tolist())
        return canonical, (
            np.asarray(deltas, dtype=np.float64),
            np.asarray(constant_days, dtype=np.int64),
        )

    inventory = tuple(canonical_repeats.items())
    if prediction_workers == 1 or len(inventory) == 1:
        evaluated = map(evaluate_intervention, inventory)
        delta_cache = dict(evaluated)
    else:
        with ThreadPoolExecutor(
            max_workers=min(prediction_workers, len(inventory)),
            thread_name_prefix="attribution-predict",
        ) as executor:
            # executor.map retains frozen inventory order even though the
            # independent interventions finish in a different order.
            delta_cache = dict(executor.map(evaluate_intervention, inventory))
    return {
        request_id: pd.DataFrame([
            _permutation_record(
                group_id, canonical, repeats,
                delta_cache[canonical][0], delta_cache[canonical][1],
                baseline_constant_days=baseline_constant_days,
            )
            for group_id, canonical, repeats in rows
        ])
        for request_id, rows in request_rows.items()
    }


def _ensemble_affine_coefficient(
    models: Sequence[Any], *, feature_count: int,
) -> np.ndarray | None:
    """Return the exact raw-feature slope for a wholly affine ensemble."""

    from .linear_models import LinearFit, SparseGroupFit
    from .representations import PCRFit, WeightedPLSFit

    coefficients: list[np.ndarray] = []
    for model in models:
        if isinstance(model, (LinearFit, SparseGroupFit, WeightedPLSFit)):
            coefficient = np.asarray(model.coefficient, dtype=np.float64)
        elif isinstance(model, PCRFit):
            coefficient = np.asarray(
                model.pca.components[:, :model.dimension]
                @ model.ridge.coefficient,
                dtype=np.float64,
            )
        else:
            return None
        if (
            coefficient.shape != (feature_count,)
            or not np.isfinite(coefficient).all()
        ):
            raise ContractError("affine attribution coefficient coverage differs")
        coefficients.append(coefficient)
    if not coefficients:
        raise ContractError("attribution ensemble is empty")
    return np.mean(np.stack(coefficients), axis=0)


def _ensemble_additive_component_scores(
    models: Sequence[Any], features: np.ndarray,
) -> np.ndarray | None:
    """Return raw-column contribution scores for additive ensembles."""

    from .gam import PSplineFit

    x = np.asarray(features, dtype=np.float64)
    if x.ndim != 2:
        raise ContractError("additive attribution features are invalid")
    ensembles: list[np.ndarray] = []
    for model in models:
        if not isinstance(model, PSplineFit):
            return None
        if len(model.transformers) != x.shape[1]:
            raise ContractError("additive attribution feature coverage differs")
        components = np.empty_like(x)
        for index, (transformer, basis_mean, coefficient) in enumerate(zip(
            model.transformers, model.basis_means, model.coefficients,
            strict=True,
        )):
            components[:, index] = (
                transformer.transform(x[:, [index]]) - basis_mean
            ) @ coefficient
        if not np.isfinite(components).all():
            raise ContractError("additive attribution component is nonfinite")
        ensembles.append(components)
    if not ensembles:
        raise ContractError("attribution ensemble is empty")
    return np.mean(np.stack(ensembles), axis=0)


def _attribution_prediction_workers(family: str) -> int:
    """Use the externally frozen CPU capacity only for CPU tree inference."""

    if family != "hist_gbrt":
        return 1
    try:
        workers = int(os.environ.get(
            ATTRIBUTION_CPU_PREDICTION_WORKERS_ENV, "1",
        ))
    except ValueError as exc:
        raise ContractError("attribution CPU capacity is invalid") from exc
    if workers < 1:
        raise ContractError("attribution CPU capacity is invalid")
    return workers


def _subset_sufficient_statistics(
    statistics: WeightedSufficientStatistics, keep: np.ndarray,
) -> WeightedSufficientStatistics:
    indices = np.asarray(keep, dtype=np.int64)
    if (
        indices.ndim != 1 or not len(indices)
        or indices.min() < 0 or indices.max() >= statistics.feature_count
        or not np.array_equal(indices, np.unique(indices))
    ):
        raise ContractError("LOFO sufficient-statistic columns are invalid")
    return WeightedSufficientStatistics(
        total_weight=statistics.total_weight,
        row_count=statistics.row_count,
        feature_count=len(indices),
        x_mean=statistics.x_mean[indices],
        y_mean=statistics.y_mean,
        gram=statistics.gram[np.ix_(indices, indices)],
        rhs=statistics.rhs[indices],
        y_quadratic=statistics.y_quadratic,
    )


def native_model_importance(model: Any, feature_names: Sequence[str], x: np.ndarray | None = None) -> Mapping[str, float]:
    if hasattr(model, "model") and hasattr(model, "checkpoint"):
        wrapper = model
        if getattr(wrapper, "family", None) == "lightgbm":
            import lightgbm as lgb
            model = lgb.Booster(model_str=wrapper.model.model_to_string(num_iteration=wrapper.checkpoint))
        elif getattr(wrapper, "family", None) == "xgboost":
            model = wrapper.model[:wrapper.checkpoint]
        else:
            model = wrapper.model
    if hasattr(model, "coefficient"):
        values = np.asarray(model.coefficient, dtype=np.float64)
    elif hasattr(model, "pca") and hasattr(model, "ridge"):
        values = np.asarray(model.pca.components[:, :model.dimension] @ model.ridge.coefficient, dtype=np.float64)
    elif hasattr(model, "autoencoder") and hasattr(model, "ridge"):
        if x is None:
            raise ContractError("AE native Jacobian importance requires an attribution sample")
        import torch
        device = str(getattr(model, "device", "cpu"))
        sample = torch.tensor(
            np.asarray(x[: min(512, len(x))], dtype=np.float32),
            device=device, requires_grad=True,
        )
        latent = model.autoencoder.encoder(sample)
        coefficient = np.asarray(model.ridge.coefficient, dtype=np.float32)
        if model.raw_plus:
            raw = torch.from_numpy(coefficient[:len(feature_names)]).to(device)
            latent_weight = torch.from_numpy(
                coefficient[len(feature_names):]
            ).to(device)
            output = sample @ raw + latent @ latent_weight
        else:
            output = latent @ torch.from_numpy(coefficient).to(device)
        gradient = torch.autograd.grad(output.sum(), sample)[0]
        values = (
            gradient.detach().abs().mean(dim=0).cpu().numpy().astype(np.float64)
        )
    elif hasattr(model, "coefficients") and len(model.coefficients) == len(feature_names):
        values = np.asarray([np.linalg.norm(value) for value in model.coefficients], dtype=np.float64)
    elif hasattr(model, "coef_"):
        values = np.asarray(model.coef_, dtype=np.float64).reshape(-1)
    elif hasattr(model, "feature_importances_"):
        values = np.asarray(model.feature_importances_, dtype=np.float64)
    elif hasattr(model, "feature_importance"):
        values = np.asarray(model.feature_importance(importance_type="gain"), dtype=np.float64)
    elif hasattr(model, "get_score"):
        score = model.get_score(importance_type="gain")
        values = np.asarray([score.get(f"f{index}", 0.0) for index in range(len(feature_names))])
    elif type(model).__name__ == "HistGradientBoostingRegressor":
        # sklearn intentionally exposes no ``feature_importances_`` for its
        # histogram booster.  Its fitted TreePredictor nodes do, however,
        # persist the exact split gain and feature index used by the native
        # training backend.  Sum those gains across every non-leaf node; this
        # is the same native split-gain definition used by the other boosting
        # adapters and does not require a refit or an attribution surrogate.
        predictors = getattr(model, "_predictors", None)
        if not isinstance(predictors, list) or not predictors:
            raise ContractError("HistGBRT native predictors are absent")
        values = np.zeros(len(feature_names), dtype=np.float64)
        for iteration in predictors:
            if not isinstance(iteration, list) or not iteration:
                raise ContractError("HistGBRT native predictor inventory differs")
            for predictor in iteration:
                nodes = getattr(predictor, "nodes", None)
                fields = getattr(getattr(nodes, "dtype", None), "names", ()) or ()
                if not {"feature_idx", "gain", "is_leaf"}.issubset(fields):
                    raise ContractError("HistGBRT native node schema differs")
                internal = np.asarray(nodes["is_leaf"] == 0)
                features = np.asarray(nodes["feature_idx"][internal], dtype=np.int64)
                gains = np.asarray(nodes["gain"][internal], dtype=np.float64)
                if (
                    not np.isfinite(gains).all()
                    or (gains < 0.0).any()
                    or (features < 0).any()
                    or (features >= len(feature_names)).any()
                ):
                    raise ContractError("HistGBRT native split gains differ")
                np.add.at(values, features, gains)
    else:
        raise ContractError(f"native importance unsupported for {type(model).__name__}")
    if values.shape != (len(feature_names),) or not np.isfinite(values).all():
        raise ContractError("native importance coverage differs")
    return {name: float(value) for name, value in zip(feature_names, values, strict=True)}


def tree_shap_importance(
    model: Any, x: np.ndarray, feature_names: Sequence[str], *,
    keys: Sequence[tuple[str, str]], background_rows: int = 512,
    feature_perturbation: str = TREE_SHAP_FEATURE_PERTURBATION,
) -> Mapping[str, float]:
    if hasattr(model, "model") and hasattr(model, "checkpoint"):
        wrapper = model
        if getattr(wrapper, "family", None) == "lightgbm":
            import lightgbm as lgb
            model = lgb.Booster(model_str=wrapper.model.model_to_string(num_iteration=wrapper.checkpoint))
        elif getattr(wrapper, "family", None) == "xgboost":
            model = wrapper.model[:wrapper.checkpoint]
        else:
            model = wrapper.model
    try:
        import shap
    except ImportError as exc:  # pragma: no cover - server runtime dependency gate.
        raise ContractError("SHAP dependency is absent") from exc
    values = np.asarray(x, dtype=np.float64)
    if len(keys) != len(values):
        raise ContractError("SHAP sample keys do not align")
    if feature_perturbation == "interventional":
        background_index = date_balanced_attribution_sample(
            keys, salt="shap_background", per_date_cap=background_rows,
            total_cap=min(background_rows, len(values)),
        )
        explainer = shap.TreeExplainer(
            model, data=values[background_index],
            feature_perturbation=feature_perturbation, model_output="raw",
        )
    elif feature_perturbation == "tree_path_dependent":
        explainer = shap.TreeExplainer(
            model, feature_perturbation=feature_perturbation,
            model_output="raw",
        )
    else:
        raise ContractError("SHAP feature perturbation backend is unsupported")
    explained = np.asarray(explainer.shap_values(values, check_additivity=True), dtype=np.float64)
    if explained.shape != values.shape or not np.isfinite(explained).all():
        raise ContractError("SHAP explanation coverage/values differ")
    importance = np.mean(np.abs(explained), axis=0)
    return {name: float(value) for name, value in zip(feature_names, importance, strict=True)}


def build_attribution_work_manifest(
    unit_specs_path: Path,
    dataset_manifest_path: Path,
    *,
    feature_root: Path,
    label_root: Path,
    output_root: Path,
    outer_refit_model_bundles: Sequence[Path],
) -> Path:
    """Reuse frozen OOF refits and materialize immutable attribution units."""
    import joblib

    specs = json.loads(unit_specs_path.read_text(encoding="utf-8"))
    if specs.get("schema_version") != "intraday_ml_attribution_unit_specs_v1" or not specs.get("units"):
        raise ContractError("attribution unit specs schema/units invalid")
    manifest = json.loads(dataset_manifest_path.read_text(encoding="utf-8"))
    feature_names = tuple(manifest.get("feature_ids", []))
    if len(feature_names) != 127:
        raise ContractError("attribution unit feature inventory differs")
    shared_root = Path(os.environ.get(
        "ALGOBENCH_ML_STUDY_SHARED_CACHE_ROOT",
        str(output_root / "attribution_cache"),
    ))
    dataset = DevelopmentDataset(
        manifest, feature_root, label_root,
        shared_weight_cache_root=shared_root / "weights",
        shared_fit_cache_root=shared_root / "fit_arrays",
    )
    work_root = output_root / "attribution_work"
    work_root.mkdir(parents=True, exist_ok=True)
    work_units: list[dict[str, Any]] = []
    mandatory_lofo: list[str] = []
    validation_artifacts: dict[
        str, tuple[Path, str, Path, str]
    ] = {}
    model_index: dict[str, tuple[str, Any]] = {}
    model_source_index: dict[str, dict[str, str]] = {}
    model_bundle_sources: list[dict[str, str]] = []
    for bundle_path in outer_refit_model_bundles:
        source_record = {
            "path": str(bundle_path.resolve()),
            "sha256": sha256_file(bundle_path),
        }
        model_bundle_sources.append(source_record)
        bundle = joblib.load(bundle_path)
        if (
            not isinstance(bundle, Mapping)
            or bundle.get("schema_version")
            != "intraday_ml_outer_refit_model_bundle_v1"
            or not isinstance(bundle.get("records"), list)
            or not isinstance(bundle.get("models"), Mapping)
        ):
            raise ContractError("outer-refit model bundle schema differs")
        records = {str(item["key"]): item for item in bundle["records"]}
        models = dict(bundle["models"])
        if set(records) != set(models):
            raise ContractError("outer-refit model bundle coverage differs")
        for key, model in models.items():
            if key in model_index:
                raise ContractError("outer-refit model key is duplicated across bundles")
            model_index[key] = (str(records[key]["candidate_id"]), model)
            model_source_index[key] = source_record
    if not model_index:
        raise ContractError("outer-refit model bundles are absent")
    for raw in specs["units"]:
        candidate_raw = raw["candidate"]
        candidate = PredictiveCandidate(
            str(candidate_raw["candidate_id"]), str(candidate_raw["family"]),
            str(candidate_raw["base_id"]), int(candidate_raw["half_life_H"]),
            dict(candidate_raw["hyperparameters"]),
            None if candidate_raw.get("checkpoint") is None else int(candidate_raw["checkpoint"]),
            int(candidate_raw["candidate_order"]),
        )
        train_dates = tuple(str(value) for value in raw["train_dates"])
        validation_dates = tuple(str(value) for value in raw["validation_dates"])
        seeds = tuple(int(seed) for seed in raw["seeds"])
        model_keys = []
        for seed in seeds:
            key = f"{raw['fold_id']}|{candidate.family}|{seed}"
            registered = model_index.get(key)
            if registered is None or registered[0] != candidate.candidate_id:
                raise ContractError(
                    f"outer-refit model selection differs: {raw['unit_id']}/{seed}"
                )
            model_keys.append(key)
        unit_id = str(raw["unit_id"])
        validation_key = logical_hash(list(validation_dates))
        validation_artifact = validation_artifacts.get(validation_key)
        if validation_artifact is None:
            validation_root = work_root / "shared_validation" / validation_key
            feature_parts: list[pd.DataFrame] = []
            label_parts: list[pd.DataFrame] = []
            for value in validation_dates:
                day = dataset.day(value)
                mask = day.evaluation_mask
                feature_parts.append(pd.DataFrame({
                    "date": value, "code": day.codes[mask],
                    **{
                        name: day.features[mask, index]
                        for index, name in enumerate(feature_names)
                    },
                }))
                label_parts.append(pd.DataFrame({
                    "date": value, "code": day.codes[mask],
                    "raw_return": day.raw_return[mask],
                }))
            feature_path = validation_root / "features.parquet"
            label_path = validation_root / "labels.parquet"
            atomic_write_parquet(
                pd.concat(feature_parts, ignore_index=True), feature_path,
            )
            atomic_write_parquet(
                pd.concat(label_parts, ignore_index=True), label_path,
            )
            validation_artifact = (
                feature_path, sha256_file(feature_path),
                label_path, sha256_file(label_path),
            )
            validation_artifacts[validation_key] = validation_artifact
        feature_path, feature_sha, label_path, label_sha = validation_artifact
        lofo_groups = dict(raw.get("lofo_groups", {}))
        training_fields: dict[str, Any] = {}
        if lofo_groups:
            mandatory_lofo.append(unit_id)
            training_fields = {
                "train_dates": list(train_dates),
            }
        work_units.append({
            "unit_id": unit_id, "family": candidate.family,
            "model_keys": model_keys,
            "model_bundle_sources": list({
                source["path"]: source
                for source in (model_source_index[key] for key in model_keys)
            }.values()),
            "feature_path": str(feature_path.resolve()), "feature_sha256": feature_sha,
            "label_path": str(label_path.resolve()), "label_sha256": label_sha,
            **training_fields,
            "candidate": dict(candidate_raw), "base_config": dict(raw["base_config"]),
            "seeds": list(seeds), "shap_required": bool(raw.get("shap_required")),
            "lofo_groups": lofo_groups,
            "permutation_groups": dict(raw.get("permutation_groups", {})),
        })
    if not mandatory_lofo:
        raise ContractError("attribution unit specs contain no mandatory LOFO work")
    def factor_day(value: str) -> np.ndarray | None:
        day = dataset.day(value)
        if not day.data_valid:
            return None
        mask = day.evaluation_mask
        return daily_rankic_columns_against_ranked_returns(
            day.features[mask], average_rank(day.raw_return[mask]),
        )

    factor_daily: dict[str, list[float]] = {name: [] for name in feature_names}
    with ThreadPoolExecutor(max_workers=FACTOR_SIGN_WORKERS) as executor:
        daily_values = executor.map(factor_day, manifest["development_dates"])
        for rankic in daily_values:
            if rankic is None:
                continue
            for index, name in enumerate(feature_names):
                factor_daily[name].append(float(rankic[index]))
    factor_signs = {
        name: development_sign(float(np.mean(values))) for name, values in factor_daily.items()
    }
    factor_sign_path = output_root / "DEVELOPMENT_FACTOR_SIGNS.json"
    atomic_write_json(factor_sign_path, {
        "schema_version": "intraday_ml_development_factor_signs_v1",
        "factor_count": 127, "factor_order": list(feature_names), "signs": factor_signs,
        "mean_development_daily_rankic": {
            name: float(np.mean(values)) for name, values in factor_daily.items()
        },
        "selector_atol": 1e-12,
        "final_multiplicity": {
            "method": "Benjamini-Yekutieli", "q": 0.05,
            "block_length": 5, "replicates": 10000,
            "bh_sensitivity_only": True,
        },
    })
    work = {
        "schema_version": "intraday_ml_attribution_work_v2", "feature_names": list(feature_names),
        "layer_groups": specs["layer_groups"], "mandatory_lofo_unit_ids": mandatory_lofo,
        "units": work_units, "selection_eligible": False,
        "dataset_manifest_path": str(dataset_manifest_path.resolve()),
        "dataset_manifest_sha256": sha256_file(dataset_manifest_path),
        "feature_root": str(feature_root.resolve()),
        "label_root": str(label_root.resolve()),
        "outer_refit_model_bundles": model_bundle_sources,
        "factor_signs_path": str(factor_sign_path.resolve()),
        "factor_signs_sha256": sha256_file(factor_sign_path),
    }
    path = output_root / "ATTRIBUTION_WORK_MANIFEST.json"
    atomic_write_json(path, work)
    return path


def _run_attribution_lane(
    manifest_path: Path, output_root: Path, lane: str,
) -> dict[str, Any]:
    if lane.startswith("cpu"):
        os.environ[ATTRIBUTION_CPU_PREDICTION_WORKERS_ENV] = str(
            ATTRIBUTION_CPU_LANE_CAPACITY
        )
    return run_attribution_work_manifest(manifest_path, output_root)


def _attribution_lane_units(
    manifest: Mapping[str, Any],
) -> dict[str, list[Mapping[str, Any]]]:
    """Partition CPU work by family while retaining one exclusive GPU lane."""

    units = manifest.get("units", ())
    if not isinstance(units, Sequence) or not units:
        raise ContractError("attribution lane inventory is empty")
    lanes: dict[str, list[Mapping[str, Any]]] = {"gpu": []}
    for unit in units:
        if not isinstance(unit, Mapping):
            raise ContractError("attribution lane unit is not an object")
        family = str(unit.get("candidate", {}).get("family", ""))
        if not family:
            raise ContractError("attribution lane unit family is empty")
        lane = "gpu" if family in GPU_ATTRIBUTION_FAMILIES else f"cpu__{family}"
        lanes.setdefault(lane, []).append(unit)
    if not lanes["gpu"] or not any(lane.startswith("cpu__") for lane in lanes):
        raise ContractError("attribution CPU/GPU lane inventory is incomplete")
    return lanes


def _merge_attribution_lanes(
    manifest: Mapping[str, Any], output_root: Path,
    lane_results: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    output_root.mkdir(parents=True, exist_ok=True)
    unit_order = {
        str(unit["unit_id"]): index
        for index, unit in enumerate(manifest["units"])
    }

    def merge(name: str, *, columns: Sequence[str] = ()) -> pd.DataFrame:
        frames = []
        for result in lane_results.values():
            frame = pd.read_parquet(str(result[f"{name}_path"]))
            if name == "permutation":
                # A recovered lane produced before the explicit audit columns
                # can only have completed under the old strict evaluator, so
                # its constant counts are provably zero.  Materialize those
                # zeros before the cross-lane concat instead of emitting NaN.
                for column in (
                    "baseline_constant_prediction_day_count",
                    "intervention_constant_prediction_day_count",
                ):
                    if column not in frame:
                        frame[column] = np.int64(0)
            frames.append(frame)
        frame = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
            columns=columns
        )
        if not frame.empty:
            frame["__unit_order"] = frame["unit_id"].map(unit_order)
            if frame["__unit_order"].isna().any():
                raise ContractError("attribution lane produced an unknown unit")
            frame = frame.sort_values("__unit_order", kind="stable").drop(
                columns="__unit_order"
            ).reset_index(drop=True)
        return frame

    frames = {
        "permutation": merge("permutation"),
        "native": merge("native"),
        "shap": merge("shap", columns=(
            "unit_id", "seed_index", "factor_id", "mean_abs_shap",
        )),
        "lofo": merge("lofo", columns=(
            "unit_id", "group_id", "removed_column_count",
            "delta_mean_daily_rankic", "constant_prediction_day_count",
            "baseline_constant_prediction_day_count",
            "inner_selection_repeated",
        )),
    }
    paths = {
        "permutation": output_root / "PERMUTATION_ATTRIBUTION.parquet",
        "native": output_root / "NATIVE_IMPORTANCE.parquet",
        "shap": output_root / "SHAP_IMPORTANCE.parquet",
        "lofo": output_root / "LOFO_ATTRIBUTION.parquet",
    }
    for name, frame in frames.items():
        atomic_write_parquet(frame, paths[name])
    coverage_by_id = {
        str(row["unit_id"]): row
        for result in lane_results.values()
        for row in result["coverage"]
    }
    if set(coverage_by_id) != set(unit_order):
        raise ContractError("attribution lane coverage differs")
    coverage = [
        coverage_by_id[str(unit["unit_id"])] for unit in manifest["units"]
    ]
    result = {
        "schema_version": "intraday_ml_attribution_result_v1",
        "status": "complete", "development_complete": False,
        "completion_scope": "attribution_batch", "unit_count": len(coverage),
        "coverage": coverage,
        **{
            f"{name}_path": str(path.resolve())
            for name, path in paths.items()
        },
        **{
            f"{name}_sha256": sha256_file(path)
            for name, path in paths.items()
        },
        "factor_signs_path": manifest["factor_signs_path"],
        "factor_signs_sha256": manifest["factor_signs_sha256"],
        "tree_shap_feature_perturbation": TREE_SHAP_FEATURE_PERTURBATION,
        "tree_shap_exact_additivity_check": True,
        "selection_eligible": False, "restricted_label_roles_opened": [],
        "execution_lanes": {
            "cpu": {
                "unit_count": sum(
                    str(unit["candidate"]["family"])
                    not in GPU_ATTRIBUTION_FAMILIES
                    for unit in manifest["units"]
                ),
                "capacity": ATTRIBUTION_CPU_LANE_CAPACITY,
                "family_processes": ATTRIBUTION_CPU_FAMILY_PROCESSES,
                "family_partition_count": len({
                    str(unit["candidate"]["family"])
                    for unit in manifest["units"]
                    if str(unit["candidate"]["family"])
                    not in GPU_ATTRIBUTION_FAMILIES
                }),
            },
            "gpu": {
                "unit_count": sum(
                    str(unit["candidate"]["family"])
                    in GPU_ATTRIBUTION_FAMILIES
                    for unit in manifest["units"]
                ),
                "gpu_tokens": 1,
            },
            "overlapped": True,
        },
    }
    atomic_write_json(output_root / "DEVELOPMENT_RESULT.json", result)
    return result


def _run_attribution_parallel_lanes(
    manifest: Mapping[str, Any], work_manifest_path: Path, output_root: Path,
) -> dict[str, Any]:
    lane_units = _attribution_lane_units(manifest)
    lane_root = output_root / ".lanes"
    lane_root.mkdir(parents=True, exist_ok=True)
    lane_specs: dict[str, tuple[Path, Path]] = {}
    mandatory = set(str(value) for value in manifest["mandatory_lofo_unit_ids"])
    for lane, units in lane_units.items():
        sources = {
            str(source["path"]): dict(source)
            for unit in units
            for source in unit.get("model_bundle_sources", ())
        }
        if not sources:
            raise ContractError(f"attribution {lane} lane has no bound model sources")
        lane_manifest = {
            **manifest,
            "units": units,
            "mandatory_lofo_unit_ids": [
                str(unit["unit_id"]) for unit in units
                if str(unit["unit_id"]) in mandatory
            ],
            "outer_refit_model_bundles": list(sources.values()),
            "execution_partition": lane,
        }
        lane_output = lane_root / lane
        lane_manifest_path = lane_root / f"{lane}.json"
        atomic_write_json(lane_manifest_path, lane_manifest)
        lane_specs[lane] = lane_manifest_path, lane_output
    results: dict[str, Mapping[str, Any]] = {}
    pending = dict(lane_specs)
    recovery_root_raw = os.environ.get(
        "ALGOBENCH_ML_ATTRIBUTION_RECOVERY_LANES_ROOT", "",
    )
    if recovery_root_raw:
        recovery_root = Path(recovery_root_raw)
        recovered = _load_recovered_attribution_lane(
            lane="gpu", lane_manifest=json.loads(
                lane_specs["gpu"][0].read_text(encoding="utf-8")
            ), recovery_root=recovery_root,
        )
        results["gpu"] = recovered
        pending.pop("gpu")
        atomic_write_json(output_root / "RECOVERED_LANE_ADOPTION.json", {
            "schema_version": "intraday_ml_attribution_lane_recovery_v1",
            "status": "adopted_exact_sealed_lane",
            "lane": "gpu",
            "unit_count": recovered["unit_count"],
            "source_manifest_sha256": sha256_file(recovery_root / "gpu.json"),
            "artifact_sha256": {
                name: recovered[f"{name}_sha256"]
                for name in ("permutation", "native", "shap", "lofo")
            },
        })
    context = mp.get_context("spawn")
    cpu_pending = sum(lane.startswith("cpu__") for lane in pending)
    max_workers = (
        int("gpu" in pending)
        + min(ATTRIBUTION_CPU_FAMILY_PROCESSES, cpu_pending)
    )
    with ProcessPoolExecutor(
        max_workers=max(1, max_workers), mp_context=context,
    ) as executor:
        futures = {
            lane: executor.submit(
                _run_attribution_lane, manifest_path, lane_output, lane,
            )
            for lane, (manifest_path, lane_output) in pending.items()
        }
        results.update({
            lane: future.result() for lane, future in futures.items()
        })
    return _merge_attribution_lanes(manifest, output_root, results)


def _load_recovered_attribution_lane(
    *, lane: str, lane_manifest: Mapping[str, Any], recovery_root: Path,
) -> dict[str, Any]:
    """Load one completed lane only after exact manifest/artifact validation."""
    if lane != "gpu":
        raise ContractError("only the sealed GPU attribution lane is recoverable")
    manifest_path = recovery_root / f"{lane}.json"
    lane_root = recovery_root / lane
    result_path = lane_root / "DEVELOPMENT_RESULT.json"
    if not manifest_path.is_file() or not result_path.is_file():
        raise ContractError("attribution recovery lane is incomplete")
    recovered_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if recovered_manifest != dict(lane_manifest):
        raise ContractError("attribution recovery lane manifest differs")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    expected_units = [str(unit["unit_id"]) for unit in lane_manifest["units"]]
    coverage = result.get("coverage", [])
    if (
        result.get("schema_version") != "intraday_ml_attribution_result_v1"
        or result.get("status") != "complete"
        or result.get("unit_count") != len(expected_units)
        or [str(row.get("unit_id")) for row in coverage] != expected_units
        or result.get("factor_signs_sha256")
        != lane_manifest.get("factor_signs_sha256")
        or result.get("tree_shap_feature_perturbation")
        != TREE_SHAP_FEATURE_PERTURBATION
        or result.get("tree_shap_exact_additivity_check") is not True
    ):
        raise ContractError("attribution recovery lane result differs")
    normalized = dict(result)
    for name, filename in (
        ("permutation", "PERMUTATION_ATTRIBUTION.parquet"),
        ("native", "NATIVE_IMPORTANCE.parquet"),
        ("shap", "SHAP_IMPORTANCE.parquet"),
        ("lofo", "LOFO_ATTRIBUTION.parquet"),
    ):
        path = lane_root / filename
        if not path.is_file() or sha256_file(path) != result.get(f"{name}_sha256"):
            raise ContractError(f"attribution recovery {name} identity differs")
        frame = pd.read_parquet(path, columns=["unit_id"])
        observed = set(frame["unit_id"].astype(str)) if not frame.empty else set()
        if not observed.issubset(expected_units):
            raise ContractError(f"attribution recovery {name} coverage differs")
        if name in {"permutation", "native"} and observed != set(expected_units):
            raise ContractError(f"attribution recovery {name} coverage differs")
        normalized[f"{name}_path"] = str(path.resolve())
    return normalized


def run_attribution_work_manifest(work_manifest_path: Path, output_root: Path) -> dict[str, Any]:
    """Execute a manifest of already-frozen OOF model/sample attribution units.

    Each unit contains a model joblib, a label-free X/key parquet, and a separate
    Development-label parquet.  Model selection is therefore outside this stage;
    attribution cannot change a champion.
    """
    import joblib

    manifest = json.loads(work_manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != "intraday_ml_attribution_work_v2" or not manifest.get("units"):
        raise ContractError("attribution work manifest schema/units invalid")
    feature_names = tuple(manifest.get("feature_names", []))
    if len(feature_names) != 127:
        raise ContractError("attribution feature inventory differs")
    layer_groups = {name: indices for name, indices in manifest.get("layer_groups", {}).items()}
    if sorted(sum((list(value) for value in layer_groups.values()), [])) != list(range(127)):
        raise ContractError("attribution layer groups are not exhaustive")
    output_root.mkdir(parents=True, exist_ok=True)
    if (
        "execution_partition" not in manifest
        and all(unit.get("model_bundle_sources") for unit in manifest["units"])
    ):
        return _run_attribution_parallel_lanes(
            manifest, work_manifest_path, output_root,
        )
    all_permutation: list[pd.DataFrame] = []
    native_records: list[dict[str, Any]] = []
    shap_records: list[dict[str, Any]] = []
    lofo_records: list[dict[str, Any]] = []
    coverage: list[dict[str, Any]] = []
    mandatory_lofo = set(manifest.get("mandatory_lofo_unit_ids", []))
    if (
        not mandatory_lofo
        and manifest.get("execution_partition") != "gpu"
        and not str(manifest.get("execution_partition", "")).startswith(
            "cpu__"
        )
    ):
        raise ContractError("attribution work manifest lacks mandatory LOFO units")
    dataset_manifest_path = Path(str(manifest.get("dataset_manifest_path", "")))
    if (
        not dataset_manifest_path.is_file()
        or sha256_file(dataset_manifest_path)
        != manifest.get("dataset_manifest_sha256")
    ):
        raise ContractError("attribution dataset manifest identity differs")
    dataset_manifest = json.loads(dataset_manifest_path.read_text(encoding="utf-8"))
    shared_root = Path(os.environ.get(
        "ALGOBENCH_ML_STUDY_SHARED_CACHE_ROOT",
        str(Path(work_manifest_path).parent / "attribution_cache"),
    ))
    dataset = DevelopmentDataset(
        dataset_manifest, Path(manifest["feature_root"]),
        Path(manifest["label_root"]),
        shared_weight_cache_root=shared_root / "weights",
        shared_fit_cache_root=shared_root / "fit_arrays",
    )
    persisted_models: dict[str, tuple[str, Any]] = {}
    for source in manifest.get("outer_refit_model_bundles", ()):
        bundle_path = Path(str(source.get("path", "")))
        if (
            not bundle_path.is_file()
            or sha256_file(bundle_path) != source.get("sha256")
        ):
            raise ContractError("attribution outer-refit bundle identity differs")
        bundle = joblib.load(bundle_path)
        records = {str(item["key"]): item for item in bundle["records"]}
        if set(records) != set(bundle["models"]):
            raise ContractError("attribution outer-refit bundle coverage differs")
        for key, model in bundle["models"].items():
            if key in persisted_models:
                raise ContractError("attribution outer-refit bundle key duplicated")
            persisted_models[key] = (str(records[key]["candidate_id"]), model)
    for unit in manifest["units"]:
        for field in ("model_keys", "feature_path", "feature_sha256", "label_path", "label_sha256"):
            if field not in unit:
                raise ContractError(f"attribution unit missing {field}")
        for path_field, hash_field in (("feature_path", "feature_sha256"), ("label_path", "label_sha256")):
            path = Path(unit[path_field])
            if not path.is_file() or sha256_file(path) != unit[hash_field]:
                raise ContractError(f"attribution unit artifact differs: {unit.get('unit_id')}/{path_field}")
        candidate_id = str(unit["candidate"]["candidate_id"])
        models = []
        for key in unit["model_keys"]:
            registered = persisted_models.get(str(key))
            if registered is None or registered[0] != candidate_id:
                raise ContractError("attribution persisted model selection differs")
            models.append(registered[1])
        features = pd.read_parquet(unit["feature_path"])
        labels = pd.read_parquet(unit["label_path"], columns=["date", "code", "raw_return"])
        if not features[["date", "code"]].equals(labels[["date", "code"]]):
            raise ContractError(
                f"attribution feature/label key order differs: {unit['unit_id']}"
            )
        joined = pd.concat(
            [features.reset_index(drop=True), labels[["raw_return"]].reset_index(drop=True)],
            axis=1, copy=False,
        )
        keys = list(zip(joined["date"].astype(str), joined["code"].astype(str), strict=True))
        sample = date_balanced_attribution_sample(keys)
        sampled = joined.iloc[sample].reset_index(drop=True)
        x = sampled[list(feature_names)].to_numpy(dtype=np.float64)
        y = sampled["raw_return"].to_numpy(dtype=np.float64)
        dates = sampled["date"].astype(str).to_numpy()
        family = str(unit["candidate"]["family"])
        prediction_workers = _attribution_prediction_workers(family)

        def predict(values, ensemble=models):
            if family == "hist_gbrt":
                with threadpool_limits(
                    limits=prediction_workers, user_api="openmp",
                ):
                    return np.mean(
                        [model.predict(values) for model in ensemble], axis=0,
                    )
            return np.mean(
                [model.predict(values) for model in ensemble], axis=0,
            )
        affine_coefficient = _ensemble_affine_coefficient(
            models, feature_count=len(feature_names),
        )
        additive_component_scores = _ensemble_additive_component_scores(
            models, x,
        )
        single = {name: [index] for index, name in enumerate(feature_names)}
        additional_groups = unit.get("permutation_groups", {})
        if not additional_groups:
            raise ContractError(f"metadata/cluster permutation groups absent: {unit['unit_id']}")
        permutation_sets = within_date_permutation_reuse(
            predict, x, y, dates,
            requests={
                "single_factor": (single, 30),
                "layer": (layer_groups, 100),
                "metadata_or_train_only_cluster": (additional_groups, 100),
            },
            affine_coefficient=affine_coefficient,
            additive_component_scores=additive_component_scores,
            prediction_workers=1,
        )
        permutation = permutation_sets["single_factor"]
        permutation["unit_id"] = unit["unit_id"]
        permutation["group_type"] = "single_factor"
        layers = permutation_sets["layer"]
        layers["unit_id"] = unit["unit_id"]
        layers["group_type"] = "layer"
        all_permutation.extend([permutation, layers])
        grouped = permutation_sets["metadata_or_train_only_cluster"]
        grouped["unit_id"] = unit["unit_id"]
        grouped["group_type"] = "metadata_or_train_only_cluster"
        all_permutation.append(grouped)
        for seed_index, model in enumerate(models):
            native = native_model_importance(model, feature_names, x)
            native_records.extend({
                "unit_id": unit["unit_id"], "seed_index": seed_index,
                "factor_id": key, "native_importance": value,
                "model_conditional": True,
            } for key, value in native.items())
        shap_status = "not_required_non_tree"
        if unit.get("shap_required"):
            shap_status = "complete"
            for seed_index, model in enumerate(models):
                sampled_keys = list(zip(sampled["date"].astype(str), sampled["code"].astype(str), strict=True))
                shap_values = tree_shap_importance(model, x, feature_names, keys=sampled_keys)
                shap_records.extend({
                    "unit_id": unit["unit_id"], "seed_index": seed_index,
                    "factor_id": key, "mean_abs_shap": value,
                } for key, value in shap_values.items())
        lofo_groups = unit.get("lofo_groups", {})
        if unit["unit_id"] in mandatory_lofo:
            required_training = {
                "train_dates", "candidate", "base_config", "seeds",
            }
            if required_training - set(unit) or not lofo_groups:
                raise ContractError(f"mandatory LOFO work is incomplete: {unit['unit_id']}")
            candidate_raw = unit["candidate"]
            candidate = PredictiveCandidate(
                str(candidate_raw["candidate_id"]), str(candidate_raw["family"]),
                str(candidate_raw["base_id"]), int(candidate_raw["half_life_H"]),
                dict(candidate_raw["hyperparameters"]),
                None if candidate_raw.get("checkpoint") is None else int(candidate_raw["checkpoint"]),
                int(candidate_raw["candidate_order"]),
            )
            full_x, train_y, train_weight, train_dates = dataset.fit_data(
                tuple(str(value) for value in unit["train_dates"]),
                candidate.half_life,
            )
            full_statistics = (
                prepare_weighted_sufficient_statistics(
                    full_x, train_y, train_weight,
                )
                if candidate.family in {"raw_ridge", "raw_elastic_net"}
                else None
            )
            baseline_mean, baseline_constant_days = _mean_daily_rankic_lofo(
                np.asarray(predict(x)), y, dates,
            )
            for group_id, columns in lofo_groups.items():
                removed = np.asarray(columns, dtype=np.int64)
                keep = np.setdiff1d(np.arange(127), removed)
                if not removed.size or len(keep) == 0:
                    raise ContractError(f"LOFO group invalid: {unit['unit_id']}/{group_id}")
                predictors = []
                reduced_x: np.ndarray | None = None
                if full_statistics is not None:
                    subset = _subset_sufficient_statistics(
                        full_statistics, keep,
                    )
                    if candidate.family == "raw_ridge":
                        predictors.append(fit_weighted_ridge_from_statistics(
                            subset,
                            normalized_lambda=float(
                                candidate.hyperparameters["normalized_lambda"]
                            ),
                        ))
                    else:
                        ratio = float(candidate.hyperparameters["l1_ratio"])
                        fraction = float(
                            candidate.hyperparameters["lambda_max_fraction"]
                        )
                        precomputed = prepare_coordinate_descent(
                            np.empty((0, len(keep))), np.empty(0), np.empty(0),
                            l1_ratio=ratio, statistics=subset,
                        )
                        placeholder = np.broadcast_to(
                            np.zeros((1, len(keep)), dtype=np.float64),
                            (subset.row_count, len(keep)),
                        )
                        predictors.append(fit_coordinate_descent_path(
                            placeholder, train_y, train_weight,
                            family="raw_elastic_net", fractions=(fraction,),
                            l1_ratio=ratio, precomputed=precomputed,
                        )[0])
                else:
                    reduced_x = np.ascontiguousarray(full_x[:, keep])
                    lofo_booster_cache: dict[tuple[object, ...], object] = {}
                    lofo_context = logical_hash({
                        "unit_id": unit["unit_id"], "group_id": str(group_id),
                        "kept_columns": keep.tolist(),
                    })
                    for seed in unit["seeds"]:
                        fitted = fit_checkpoint_group(
                            (candidate,), reduced_x, train_y, train_weight,
                            row_dates=train_dates, seed=int(seed),
                            frozen_base_row=unit["base_config"],
                            fit_context_id=f"attribution_lofo:{lofo_context}",
                            booster_matrix_cache=lofo_booster_cache,
                            inputs_prevalidated=True,
                        )
                        predictors.append(fitted[candidate.candidate_id])
                score = np.mean([model.predict(x[:, keep]) for model in predictors], axis=0)
                lofo_mean, constant_days = _mean_daily_rankic_lofo(
                    score, y, dates,
                )
                lofo_records.append({
                    "unit_id": unit["unit_id"], "group_id": str(group_id),
                    "removed_column_count": len(removed),
                    "delta_mean_daily_rankic": baseline_mean - lofo_mean,
                    "constant_prediction_day_count": constant_days,
                    "baseline_constant_prediction_day_count": (
                        baseline_constant_days
                    ),
                    "inner_selection_repeated": False,
                })
                if candidate.family in {"lightgbm", "xgboost"}:
                    del fitted, lofo_booster_cache
                del score, predictors
                if reduced_x is not None:
                    del reduced_x
                gc.collect()
        coverage.append({
            "unit_id": unit["unit_id"], "sample_rows": len(sampled),
            "sample_key_logical_hash": logical_hash([keys[index] for index in sample]),
            "single_factor_permutation_count": len(permutation),
            "layer_permutation_count": len(layers), "shap_status": shap_status,
            "metadata_cluster_permutation_count": len(grouped),
            "lofo_group_count": len(lofo_groups),
            "permutation_native_prediction_threads": prediction_workers,
        })
    permutation_path = output_root / "PERMUTATION_ATTRIBUTION.parquet"
    native_path = output_root / "NATIVE_IMPORTANCE.parquet"
    shap_path = output_root / "SHAP_IMPORTANCE.parquet"
    lofo_path = output_root / "LOFO_ATTRIBUTION.parquet"
    atomic_write_parquet(pd.concat(all_permutation, ignore_index=True), permutation_path)
    atomic_write_parquet(pd.DataFrame(native_records), native_path)
    atomic_write_parquet(pd.DataFrame(shap_records, columns=[
        "unit_id", "seed_index", "factor_id", "mean_abs_shap",
    ]), shap_path)
    atomic_write_parquet(pd.DataFrame(lofo_records, columns=[
        "unit_id", "group_id", "removed_column_count",
        "delta_mean_daily_rankic", "constant_prediction_day_count",
        "baseline_constant_prediction_day_count",
        "inner_selection_repeated",
    ]), lofo_path)
    result = {
        "schema_version": "intraday_ml_attribution_result_v1", "status": "complete",
        "development_complete": False, "completion_scope": "attribution_batch",
        "unit_count": len(coverage), "coverage": coverage,
        "permutation_path": str(permutation_path.resolve()), "permutation_sha256": sha256_file(permutation_path),
        "native_path": str(native_path.resolve()), "native_sha256": sha256_file(native_path),
        "shap_path": str(shap_path.resolve()), "shap_sha256": sha256_file(shap_path),
        "lofo_path": str(lofo_path.resolve()), "lofo_sha256": sha256_file(lofo_path),
        "factor_signs_path": manifest["factor_signs_path"],
        "factor_signs_sha256": manifest["factor_signs_sha256"],
        "tree_shap_feature_perturbation": TREE_SHAP_FEATURE_PERTURBATION,
        "tree_shap_exact_additivity_check": True,
        "selection_eligible": False, "restricted_label_roles_opened": [],
    }
    atomic_write_json(output_root / "DEVELOPMENT_RESULT.json", result)
    return result


def require_attribution_coverage(feature_names: Sequence[str], *, native: Mapping[str, float], permutation: Mapping[str, float], shap: Mapping[str, float], lofo: Mapping[str, float]) -> None:
    expected = set(feature_names)
    for name, payload in (("native", native), ("permutation", permutation), ("shap", shap), ("lofo", lofo)):
        if set(payload) != expected or not all(np.isfinite(value) for value in payload.values()):
            raise ContractError(f"mandatory {name} attribution coverage is incomplete/nonfinite")


def benjamini_yekutieli(p_values: Mapping[str, float], *, q: float = 0.05) -> dict[str, object]:
    if len(p_values) != 127 or q != 0.05 or not all(np.isfinite(value) and 0 <= value <= 1 for value in p_values.values()):
        raise ContractError("formal single-factor BY family must contain 127 finite p-values at q=0.05")
    ordered = sorted(p_values, key=lambda key: (p_values[key], key))
    m = len(ordered)
    harmonic = sum(1.0 / k for k in range(1, m + 1))
    adjusted = np.empty(m)
    running = 1.0
    for index in range(m - 1, -1, -1):
        rank = index + 1
        running = min(running, m * harmonic * p_values[ordered[index]] / rank)
        adjusted[index] = min(1.0, running)
    q_values = {key: float(adjusted[index]) for index, key in enumerate(ordered)}
    return {"method": "Benjamini-Yekutieli", "q": q, "q_values": q_values, "discoveries": tuple(key for key in ordered if q_values[key] <= q), "bh_sensitivity_only": True}


def development_sign(mean_daily_rankic: float, *, atol: float = 1e-12) -> int:
    if not np.isfinite(mean_daily_rankic):
        raise ContractError("Development factor RankIC sign is nonfinite")
    return -1 if mean_daily_rankic < -atol else 1
