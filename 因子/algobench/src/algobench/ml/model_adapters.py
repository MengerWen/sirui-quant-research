"""Unified frozen predictive-model adapters for formal Development execution."""

from __future__ import annotations

from dataclasses import dataclass
import copy
from contextlib import contextmanager
import os
from pathlib import Path
from typing import Any, Mapping, MutableMapping, Protocol, Sequence
import warnings

import numpy as np

from .autoencoders import fit_autoencoder
from .backend_contract import family_backend
from .bootstrap import derive_seed
from .contracts import ContractError, logical_hash
from .gam import (
    PSplineBackfitStatistics, PSplineDesign, build_pspline_design,
    fit_pspline_gam_backfit, prepare_pspline_backfit_statistics,
)
from .linear_models import (
    RIDGE_LAMBDAS, fit_adaptive_lasso, fit_coordinate_descent_path,
    fit_sparse_group_lasso, fit_weighted_ridge, prepare_adaptive_lasso,
    prepare_sparse_group_lasso,
)
from .representations import fit_pcr_ridge, fit_weighted_pls
from .structural import PCAResult
from .tree_models import (
    GPU_BOOSTER_HOST_THREADS, fit_adaboost, fit_hist_gbrt_checkpoints,
    fit_lightgbm, fit_random_forest,
    fit_regression_tree, fit_xgboost, predict_lightgbm, predict_xgboost,
)


class Predictor(Protocol):
    def predict(self, x: np.ndarray) -> np.ndarray: ...


@dataclass(frozen=True)
class PredictiveCandidate:
    candidate_id: str
    family: str
    base_id: str
    half_life: int
    hyperparameters: Mapping[str, Any]
    checkpoint: int | None
    order: int


@contextmanager
def _booster_file_lock(path: Path):
    """Serialize one immutable booster-cache fill across stage workers."""

    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            if path.stat().st_size == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if os.name == "nt":
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _lightgbm_cached_dataset(
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    cache_root: Path,
    matrix_context_id: str,
    device: str,
    data_random_seed: int,
    max_bin: int = 255,
    num_threads: int = GPU_BOOSTER_HOST_THREADS,
) -> Any:
    """Load/build one all-row binned Dataset for an exact frozen fold.

    ``max_bin`` and ``num_threads`` are part of the binned matrix identity, so
    they enter the cache key.  Their defaults reproduce the 127-factor study's
    key byte for byte, which keeps that research line's caches valid.
    """

    import lightgbm as lgb

    cache_root.mkdir(parents=True, exist_ok=True)
    cache_id = logical_hash({
        "schema": "lightgbm_all_row_binary_v2_host_threads",
        "matrix_context_id": matrix_context_id,
        "rows": int(x.shape[0]),
        "features": int(x.shape[1]),
        "dtype": np.asarray(x).dtype.str,
        "device": device,
        "max_bin": int(max_bin),
        "bin_construct_sample_cnt": int(x.shape[0]),
        "data_random_seed": data_random_seed,
        "host_threads": int(num_threads),
    })
    binary = cache_root / f"{cache_id}.bin"
    params = {
        "device_type": device, "max_bin": int(max_bin),
        "data_random_seed": data_random_seed,
        "bin_construct_sample_cnt": int(x.shape[0]),
        "feature_pre_filter": False,
        "num_threads": int(num_threads),
    }
    with _booster_file_lock(binary.with_suffix(".lock")):
        if not binary.is_file():
            built = lgb.Dataset(
                x, label=y, weight=sample_weight, free_raw_data=False,
                params=params,
            )
            built.construct()
            temporary = binary.with_name(f".{binary.name}.tmp-{os.getpid()}")
            if temporary.exists():
                temporary.unlink()
            built.save_binary(str(temporary))
            with temporary.open("r+b") as handle:
                os.fsync(handle.fileno())
            os.replace(temporary, binary)
            dataset = built
        else:
            dataset = lgb.Dataset(str(binary), free_raw_data=False, params=params)
            dataset.construct()
        dataset.set_label(y)
        dataset.set_weight(sample_weight)
    if dataset.num_data() != x.shape[0] or dataset.num_feature() != x.shape[1]:
        raise ContractError("LightGBM cached Dataset shape differs")
    return dataset


@dataclass(frozen=True)
class CandidateFailure:
    """Stable candidate-local failure emitted without discarding siblings."""

    candidate_id: str
    family: str
    checkpoint: int | None
    stage: str
    error_type: str
    reason: str
    error: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "family": self.family,
            "checkpoint": self.checkpoint,
            "stage": self.stage,
            "error_type": self.error_type,
            "reason": self.reason,
            "error": self.error,
        }


def is_registered_adaboost_checkpoint_unreachable(
    failure: CandidateFailure,
) -> bool:
    """Return whether a failure is an audited AdaBoost.R2 terminal state.

    The frozen AdaBoost.R2 algorithm can terminate before the requested
    estimator budget after a perfect fit or when the next weak learner has
    weighted error at least one half.  Later registered checkpoints are then
    algorithmically unreachable; they remain failed candidates rather than
    disappearing from the inventory.  Overflow and every other fit failure
    remain fatal.
    """

    return (
        failure.family == "adaboost"
        and failure.stage == "checkpoint_reachability"
        and failure.error_type == "FrozenCheckpointUnavailable"
        and failure.reason in {
            "perfect_fit_zero_weighted_error",
            "next_weak_learner_weighted_error_at_least_half",
            "sklearn_perfect_fit_zero_weighted_error",
            "sklearn_next_weak_learner_weighted_error_at_least_half",
        }
    )


@dataclass(frozen=True)
class CheckpointGroupDiagnostics:
    family: str
    requested_checkpoints: tuple[int, ...]
    reached_stage_count: int | None
    reached_checkpoints: tuple[int, ...]
    unreachable_checkpoints: tuple[int, ...]
    termination_reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "family": self.family,
            "requested_checkpoints": list(self.requested_checkpoints),
            "reached_stage_count": self.reached_stage_count,
            "reached_checkpoints": list(self.reached_checkpoints),
            "unreachable_checkpoints": list(self.unreachable_checkpoints),
            "termination_reason": self.termination_reason,
        }


@dataclass(frozen=True)
class CheckpointGroupResult:
    predictors: Mapping[str, Predictor]
    failures: tuple[CandidateFailure, ...]
    diagnostics: CheckpointGroupDiagnostics

    def __post_init__(self) -> None:
        predictors = dict(self.predictors)
        failures = tuple(self.failures)
        if set(predictors) & {item.candidate_id for item in failures}:
            raise ContractError("checkpoint result marks one candidate successful and failed")
        object.__setattr__(self, "predictors", predictors)
        object.__setattr__(self, "failures", failures)


@dataclass
class BoosterPredictor:
    model: Any
    family: str
    checkpoint: int

    def predict(self, x: np.ndarray) -> np.ndarray:
        from .resource_scheduler import global_family_lease_if_unmanaged

        with global_family_lease_if_unmanaged(self.family):
            if self.family == "lightgbm":
                return predict_lightgbm(
                    self.model, x, checkpoint=self.checkpoint,
                )
            return predict_xgboost(
                self.model, x, checkpoint=self.checkpoint,
            )


@dataclass
class AdaCheckpointPredictor:
    model: Any
    checkpoint: int

    def predict(self, x: np.ndarray) -> np.ndarray:
        if hasattr(self.model, "predict_checkpoint"):
            return np.asarray(
                self.model.predict_checkpoint(x, self.checkpoint),
                dtype=np.float64,
            )
        if hasattr(self.model, "_get_median_predict"):
            # The pinned sklearn implementation's checkpoint median is the
            # exact final item of staged_predict without recomputing all prior
            # medians for every validation day and candidate checkpoint.
            return np.asarray(
                self.model._get_median_predict(x, self.checkpoint),
                dtype=np.float64,
            )
        for iteration, prediction in enumerate(self.model.staged_predict(x), start=1):
            if iteration == self.checkpoint:
                return np.asarray(prediction, dtype=np.float64)
        raise ContractError("AdaBoost model did not reach the requested frozen checkpoint")


@dataclass
class AEPredictor:
    autoencoder: Any
    ridge: Any
    raw_plus: bool
    device: str = "cpu"

    def encode(self, x: np.ndarray) -> np.ndarray:
        import torch
        from .resource_scheduler import global_family_lease_if_unmanaged

        values = np.asarray(x, dtype=np.float32)
        self.autoencoder.eval()
        family = "raw_plus_ae_ridge" if self.raw_plus else "ae_ridge"
        with global_family_lease_if_unmanaged(family), torch.no_grad():
            return self.autoencoder.encoder(
                torch.from_numpy(values).to(self.device)
            ).cpu().numpy().astype(np.float64)

    def predict_from_latent(
        self, x: np.ndarray, latent: np.ndarray,
    ) -> np.ndarray:
        features = np.column_stack([np.asarray(x, dtype=np.float64), latent]) if self.raw_plus else latent
        return self.ridge.predict(features)

    def predict(self, x: np.ndarray) -> np.ndarray:
        return self.predict_from_latent(x, self.encode(x))


AutoencoderRepresentationKey = tuple[str, int, int, int]
AutoencoderRepresentationCache = MutableMapping[AutoencoderRepresentationKey, Any]
PCARepresentationKey = tuple[str, int]
PCARepresentationCache = MutableMapping[PCARepresentationKey, PCAResult]
PSplineDesignKey = tuple[object, ...]
PSplineDesignCache = MutableMapping[PSplineDesignKey, Any]
SparsePrecomputeCache = MutableMapping[tuple[object, ...], Any]


def render_predictive_candidates(
    candidate_table: Mapping[str, Any],
    families: Sequence[str],
    *,
    feature_hash: str,
) -> tuple[PredictiveCandidate, ...]:
    tables = {item["family_slug"]: item for item in candidate_table["families"]}
    output: list[PredictiveCandidate] = []
    for family in families:
        if family not in tables or tables[family]["status"] != "eligible":
            raise ContractError(f"predictive family is absent or ineligible: {family}")
        table = tables[family]
        checkpoints = table["checkpoints"] or [None]
        ridge_grid = table["fixed_parameters"].get("ridge_normalized_lambdas", [None])
        for base in table["base_configs"]:
            for normalized_lambda in ridge_grid:
                for checkpoint in checkpoints:
                    for half_life in table["half_life_H"]:
                        hyperparameters = {key: value for key, value in base.items() if key != "id"}
                        if normalized_lambda is not None:
                            hyperparameters["normalized_lambda"] = normalized_lambda
                        payload = {
                            "family": family, "preprocessing_mode": "same_day_robust_z_clip10",
                            "feature_inventory_hash": feature_hash,
                            "representation": {
                                "pcr_ridge": "fold_local_weighted_pca",
                                "weighted_pls": "fold_local_weighted_pls",
                                "ae_ridge": "x_only_autoencoder",
                                "raw_plus_ae_ridge": "raw_plus_x_only_autoencoder",
                            }.get(family, "raw"),
                            "representation_version": "intraday_ml_representation_v1",
                            "dimension": hyperparameters.get("dimension"),
                            "model_hyperparameters": hyperparameters,
                            "half_life_H": int(half_life), "checkpoint": checkpoint,
                        }
                        output.append(PredictiveCandidate(
                            f"{family}__{logical_hash(payload)[:12]}", family, str(base["id"]),
                            int(half_life), hyperparameters, checkpoint, len(output),
                        ))
    if len({item.candidate_id for item in output}) != len(output):
        raise ContractError("rendered predictive candidate identities are not unique")
    return tuple(output)


def fit_predictive_candidate(
    candidate: PredictiveCandidate,
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    row_dates: Sequence[object],
    seed: int,
    frozen_base_row: Mapping[str, Any],
    fit_context_id: str | None = None,
    ae_representation_cache: AutoencoderRepresentationCache | None = None,
    pca_representation_cache: PCARepresentationCache | None = None,
    pspline_design_cache: PSplineDesignCache | None = None,
    pspline_gram_row_block_size: int | None = None,
    ae_device: str = "cpu",
    booster_device: str | None = None,
    sparse_precompute_cache: SparsePrecomputeCache | None = None,
    compute_rf_oob_diagnostic: bool = True,
    rf_n_estimators: int = 500,
    inputs_prevalidated: bool = False,
) -> Predictor:
    hp = candidate.hyperparameters
    family = candidate.family
    resolved_booster_device = (
        family_backend(family) if booster_device is None else booster_device
    )
    if family == "raw_ridge":
        return fit_weighted_ridge(
            x, y, sample_weight, normalized_lambda=float(hp["normalized_lambda"]),
        )
    if family == "raw_lasso":
        return fit_coordinate_descent_path(
            x, y, sample_weight, family="raw_lasso",
            fractions=(float(hp["lambda_max_fraction"]),),
        )[0]
    if family == "raw_elastic_net":
        return fit_coordinate_descent_path(
            x, y, sample_weight, family="raw_elastic_net",
            fractions=(float(hp["lambda_max_fraction"]),),
            l1_ratio=float(hp["l1_ratio"]),
        )[0]
    if family == "adaptive_lasso":
        prepared = None
        if sparse_precompute_cache is not None:
            if not fit_context_id:
                raise ContractError("sparse precompute cache requires a fit context id")
            preliminary_key = ("adaptive_preliminary", fit_context_id, candidate.half_life)
            preliminary = sparse_precompute_cache.get(preliminary_key)
            if preliminary is None:
                preliminary = fit_weighted_ridge(
                    x, y, sample_weight, normalized_lambda=1.0,
                )
                sparse_precompute_cache[preliminary_key] = preliminary
            prepared_key = (
                "adaptive", fit_context_id, candidate.half_life, float(hp["gamma"]),
            )
            prepared = sparse_precompute_cache.get(prepared_key)
            if prepared is None:
                prepared = prepare_adaptive_lasso(
                    x, y, sample_weight, gamma=float(hp["gamma"]),
                    preliminary=preliminary,
                )
                sparse_precompute_cache[prepared_key] = prepared
        return fit_adaptive_lasso(
            x, y, sample_weight, gamma=float(hp["gamma"]),
            lambda_max_fraction=float(hp["lambda_max_fraction"]),
            precomputed=prepared,
        )[0]
    if family == "sparse_group_lasso":
        groups = tuple(np.asarray(item, dtype=int) for item in np.array_split(np.arange(127), [47, 51, 79, 91]))
        prepared = None
        if sparse_precompute_cache is not None:
            if not fit_context_id:
                raise ContractError("sparse precompute cache requires a fit context id")
            prepared_key = (
                "sparse_group", fit_context_id, candidate.half_life,
                float(hp["l1_mix"]),
            )
            prepared = sparse_precompute_cache.get(prepared_key)
            if prepared is None:
                prepared = prepare_sparse_group_lasso(
                    x, y, sample_weight, groups=groups, l1_mix=float(hp["l1_mix"]),
                )
                sparse_precompute_cache[prepared_key] = prepared
        return fit_sparse_group_lasso(
            x, y, sample_weight, groups=groups,
            lambda_max_fraction=float(hp["lambda_max_fraction"]), l1_mix=float(hp["l1_mix"]),
            precomputed=prepared,
        )
    if family == "pcr_ridge":
        cache_key: PCARepresentationKey | None = None
        pca = None
        if pca_representation_cache is not None:
            if not fit_context_id:
                raise ContractError("PCA representation cache requires a nonempty fit context id")
            cache_key = (fit_context_id, candidate.half_life)
            pca = pca_representation_cache.get(cache_key)
        fit = fit_pcr_ridge(
            x, y, sample_weight, dimension=int(hp["dimension"]),
            normalized_lambda=float(hp["normalized_lambda"]),
            pca=pca,
        )
        if pca_representation_cache is not None and pca is None:
            assert cache_key is not None
            pca_representation_cache[cache_key] = fit.pca
        return fit
    if family == "weighted_pls":
        return fit_weighted_pls(x, y, sample_weight, dimension=int(hp["dimension"]))
    if family == "regression_tree":
        return fit_regression_tree(
            x, y, sample_weight, max_depth=int(hp["max_depth"]),
            min_weight_fraction_leaf=float(hp["min_weight_fraction_leaf"]), seed32=seed,
            inputs_prevalidated=inputs_prevalidated,
        )
    if family == "random_forest":
        if rf_n_estimators not in {100, 500}:
            raise ContractError("RF tree count is outside the approved two-stage contract")
        return fit_random_forest(
            x, y, sample_weight, max_depth=hp["max_depth"],
            min_weight_fraction_leaf=float(hp["min_weight_fraction_leaf"]),
            max_features=hp["max_features"], seed32=seed,
            compute_oob_diagnostic=compute_rf_oob_diagnostic,
            n_estimators=rf_n_estimators,
            n_jobs=1,
        )
    if family == "adaboost":
        if candidate.checkpoint is None:
            raise ContractError("AdaBoost candidate checkpoint is required")
        return fit_adaboost(
            x, y, sample_weight, base_depth=int(hp["base_depth"]),
            learning_rate=float(hp["learning_rate"]), seed32=seed,
            n_estimators=candidate.checkpoint, device=resolved_booster_device,
        )
    if family == "hist_gbrt":
        if candidate.checkpoint is None:
            raise ContractError("HistGBRT candidate checkpoint is required")
        return fit_hist_gbrt_checkpoints(
            x, y, sample_weight, config=hp, seed32=seed, checkpoints=(candidate.checkpoint,),
        )[0]
    if family == "pspline_gam":
        design_key: PSplineDesignKey | None = None
        statistics_key: PSplineDesignKey | None = None
        design = None
        statistics: PSplineBackfitStatistics | None = None
        if pspline_design_cache is not None:
            if not fit_context_id:
                raise ContractError("P-spline design cache requires a nonempty fit context id")
            design_key = ("design", fit_context_id, int(hp["interior_knots"]))
            statistics_key = (
                "statistics", fit_context_id, candidate.half_life,
                int(hp["interior_knots"]),
            )
            if design_key not in pspline_design_cache:
                pspline_design_cache.clear()
            design = pspline_design_cache.get(design_key)
            statistics = pspline_design_cache.get(statistics_key)
        if design is None:
            design = build_pspline_design(
                x, interior_knots=int(hp["interior_knots"]),
            )
            if pspline_design_cache is not None:
                assert design_key is not None
                pspline_design_cache[design_key] = design
        if statistics is None:
            statistics = prepare_pspline_backfit_statistics(
                design, y, sample_weight,
                row_block_size=(
                    50_000 if pspline_gram_row_block_size is None
                    else pspline_gram_row_block_size
                ),
            )
            if pspline_design_cache is not None:
                assert statistics_key is not None
                pspline_design_cache[statistics_key] = statistics
        return fit_pspline_gam_backfit(
            statistics,
            smoothness_lambda=float(hp["smoothness_lambda"]),
        )
    if family == "lightgbm":
        if candidate.checkpoint is None:
            raise ContractError("LightGBM candidate checkpoint is required")
        model = fit_lightgbm(
            x, y, sample_weight, base_config=frozen_base_row, seed=seed,
            rounds=candidate.checkpoint,
            device_type="cuda" if resolved_booster_device == "cuda" else "cpu",
        )
        return BoosterPredictor(model, family, candidate.checkpoint)
    if family == "xgboost":
        if candidate.checkpoint is None:
            raise ContractError("XGBoost candidate checkpoint is required")
        model = fit_xgboost(
            x, y, sample_weight, base_config=frozen_base_row, seed=seed,
            rounds=candidate.checkpoint, device=resolved_booster_device,
        )
        return BoosterPredictor(model, family, candidate.checkpoint)
    if family in {"ae_ridge", "raw_plus_ae_ridge"}:
        dimension = int(hp["dimension"])
        cache_key: AutoencoderRepresentationKey | None = None
        model = None
        if ae_representation_cache is not None:
            if not fit_context_id:
                raise ContractError("AE representation cache requires a nonempty fit context id")
            cache_key = (fit_context_id, candidate.half_life, dimension, seed)
            model = ae_representation_cache.get(cache_key)
        if model is None:
            model, _ = fit_autoencoder(
                x, row_dates, sample_weight, latent_dimension=dimension, seed=seed,
                device=ae_device,
            )
            if ae_representation_cache is not None:
                assert cache_key is not None
                ae_representation_cache[cache_key] = model
        import torch
        model.eval()
        with torch.no_grad():
            latent = model.encoder(
                torch.from_numpy(np.asarray(x, dtype=np.float32)).to(ae_device),
            ).cpu().numpy().astype(np.float64)
        train_features = np.column_stack([x, latent]) if family == "raw_plus_ae_ridge" else latent
        ridge = fit_weighted_ridge(
            train_features, y, sample_weight, normalized_lambda=float(hp["normalized_lambda"]),
        )
        return AEPredictor(model, ridge, family == "raw_plus_ae_ridge", ae_device)
    raise ContractError(f"no formal model adapter for {family}")


def checkpoint_group_key(candidate: PredictiveCandidate) -> tuple[object, ...]:
    """Identity of candidates that differ only by a prediction checkpoint."""
    return (
        candidate.family, candidate.base_id, candidate.half_life,
        logical_hash(dict(candidate.hyperparameters)),
    )


def _fit_failure_result(
    candidates: Sequence[PredictiveCandidate],
    checkpoints: Sequence[int],
    exc: Exception,
) -> CheckpointGroupResult:
    family = candidates[0].family
    failures = tuple(
        CandidateFailure(
            item.candidate_id, item.family, item.checkpoint, "fit",
            type(exc).__name__, "checkpoint_group_fit_failed", str(exc),
        )
        for item in candidates
    )
    return CheckpointGroupResult(
        {}, failures,
        CheckpointGroupDiagnostics(
            family, tuple(int(item) for item in checkpoints), None, (),
            tuple(int(item) for item in checkpoints), "fit_failed",
        ),
    )


def _adaboost_termination_reason(
    model: Any,
    reached_stage_count: int,
    requested_maximum: int,
    fit_warnings: Sequence[warnings.WarningMessage],
) -> str:
    explicit = getattr(model, "termination_reason_", None)
    if explicit is not None:
        return str(explicit)
    if reached_stage_count >= requested_maximum:
        return "requested_maximum_reached"
    if (
        reached_stage_count > 0
        and float(model.estimator_errors_[reached_stage_count - 1]) == 0.0
    ):
        return "sklearn_perfect_fit_zero_weighted_error"
    if any("infinite values" in str(item.message) for item in fit_warnings):
        return "sklearn_nonfinite_sample_weight_sum"
    # With finite non-negative input weights, sklearn clips positive weights at
    # epsilon and multiplies them only by positive factors.  After excluding
    # perfect-fit and overflow exits, AdaBoostRegressor._boost can therefore
    # return None here only when the next weak learner has weighted error >= .5.
    return "sklearn_next_weak_learner_weighted_error_at_least_half"


def _fit_checkpoint_group_result_unleased(
    candidates: Sequence[PredictiveCandidate],
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    *,
    row_dates: Sequence[object],
    seed: int,
    frozen_base_row: Mapping[str, Any],
    fit_context_id: str | None = None,
    ae_representation_cache: AutoencoderRepresentationCache | None = None,
    pca_representation_cache: PCARepresentationCache | None = None,
    pspline_design_cache: PSplineDesignCache | None = None,
    pspline_gram_row_block_size: int | None = None,
    ae_device: str = "cpu",
    booster_device: str | None = None,
    booster_matrix_cache: dict[tuple[object, ...], object] | None = None,
    booster_matrix_cache_root: Path | None = None,
    sparse_precompute_cache: SparsePrecomputeCache | None = None,
    compute_rf_oob_diagnostic: bool = True,
    rf_n_estimators: int = 500,
    inputs_prevalidated: bool = False,
) -> CheckpointGroupResult:
    """Fit once and return reachable predictors plus candidate-local failures."""
    if not candidates or len({checkpoint_group_key(item) for item in candidates}) != 1:
        raise ContractError("checkpoint fit group is empty or not aligned")
    family = candidates[0].family
    resolved_booster_device = (
        family_backend(family) if booster_device is None else booster_device
    )
    checkpoints = sorted({item.checkpoint for item in candidates if item.checkpoint is not None})
    if len(checkpoints) != len(candidates):
        if len(candidates) != 1 or candidates[0].checkpoint is not None:
            raise ContractError("non-checkpoint candidates cannot share a checkpoint fit group")
        item = candidates[0]
        try:
            predictor = fit_predictive_candidate(
                item, x, y, sample_weight, row_dates=row_dates, seed=seed,
                frozen_base_row=frozen_base_row,
                fit_context_id=fit_context_id,
                ae_representation_cache=ae_representation_cache,
                pca_representation_cache=pca_representation_cache,
                pspline_design_cache=pspline_design_cache,
                pspline_gram_row_block_size=pspline_gram_row_block_size,
                ae_device=ae_device,
                booster_device=booster_device,
                sparse_precompute_cache=sparse_precompute_cache,
                compute_rf_oob_diagnostic=compute_rf_oob_diagnostic,
                rf_n_estimators=rf_n_estimators,
                inputs_prevalidated=inputs_prevalidated,
            )
        except Exception as exc:
            return _fit_failure_result(candidates, (), exc)
        return CheckpointGroupResult(
            {item.candidate_id: predictor}, (),
            CheckpointGroupDiagnostics(family, (), None, (), (), "not_checkpointed"),
        )
    maximum = int(checkpoints[-1])
    if family == "adaboost":
        hp = candidates[0].hyperparameters
        try:
            with warnings.catch_warnings(record=True) as fit_warnings:
                warnings.simplefilter("always")
                model = fit_adaboost(
                    x, y, sample_weight, base_depth=int(hp["base_depth"]),
                    learning_rate=float(hp["learning_rate"]), seed32=seed,
                    n_estimators=maximum, device=resolved_booster_device,
                )
        except Exception as exc:
            return _fit_failure_result(candidates, checkpoints, exc)
        reached_stage_count = len(model.estimators_)
        reached = tuple(int(item) for item in checkpoints if int(item) <= reached_stage_count)
        unreachable = tuple(int(item) for item in checkpoints if int(item) > reached_stage_count)
        reason = _adaboost_termination_reason(
            model, reached_stage_count, maximum, fit_warnings,
        )
        predictors = {
            item.candidate_id: AdaCheckpointPredictor(model, int(item.checkpoint))
            for item in candidates
            if int(item.checkpoint) <= reached_stage_count
        }
        failures = tuple(
            CandidateFailure(
                item.candidate_id, item.family, item.checkpoint,
                "checkpoint_reachability", "FrozenCheckpointUnavailable", reason,
                (
                    "AdaBoost fit reached "
                    f"{reached_stage_count} stages; frozen checkpoint "
                    f"{int(item.checkpoint)} is unreachable"
                ),
            )
            for item in candidates
            if int(item.checkpoint) > reached_stage_count
        )
        return CheckpointGroupResult(
            predictors, failures,
            CheckpointGroupDiagnostics(
                family, tuple(int(item) for item in checkpoints), reached_stage_count,
                reached, unreachable, reason,
            ),
        )
    if family == "hist_gbrt":
        # sklearn exposes no public iteration_range at prediction time.  Warm
        # start grows the same estimator and we snapshot it at each approved
        # checkpoint; no checkpoint is independently refit from iteration 0.
        hp = candidates[0].hyperparameters
        model = None
        snapshots: dict[int, Any] = {}
        try:
            for checkpoint in checkpoints:
                if model is None:
                    model, _ = fit_hist_gbrt_checkpoints(
                        x, y, sample_weight, config=hp, seed32=seed,
                        checkpoints=(int(checkpoint),),
                        retain_training_predictions=False,
                        inputs_prevalidated=inputs_prevalidated,
                    )
                else:
                    model.set_params(max_iter=int(checkpoint))
                    model.fit(x, y, sample_weight=sample_weight)
                # Warm-start only appends immutable fitted trees.  A shallow
                # estimator snapshot with an independent predictor list keeps
                # checkpoint semantics without copying every prior tree at
                # every checkpoint (quadratic model memory/serialization).
                snapshot = copy.copy(model)
                snapshot._predictors = list(model._predictors)
                snapshots[int(checkpoint)] = snapshot
        except Exception as exc:
            return _fit_failure_result(candidates, checkpoints, exc)
        return CheckpointGroupResult(
            {item.candidate_id: snapshots[int(item.checkpoint)] for item in candidates},
            (), CheckpointGroupDiagnostics(
                family, tuple(int(item) for item in checkpoints), maximum,
                tuple(int(item) for item in checkpoints), (), "requested_maximum_reached",
            ),
        )
    if family in {"lightgbm", "xgboost"}:
        fit = fit_lightgbm if family == "lightgbm" else fit_xgboost
        shared_matrix = None
        data_random_seed = None
        if booster_matrix_cache is not None:
            if not fit_context_id:
                raise ContractError("booster matrix cache requires a fit context id")
            matrix_context_id = (
                fit_context_id.rsplit(":H", 1)[0]
                if family == "lightgbm" else fit_context_id
            )
            matrix_key = (family, matrix_context_id, resolved_booster_device)
            shared_matrix = booster_matrix_cache.get(matrix_key)
            if family == "lightgbm":
                data_random_seed = derive_seed(
                    "lightgbm_data", fold=matrix_context_id,
                    candidate="shared_all_rows_all_seeds", replicate=20260804,
                    master_seed=20260804,
                ).seed32
            if shared_matrix is None:
                if family == "lightgbm":
                    import lightgbm as lgb

                    device_type = (
                        "cuda" if resolved_booster_device == "cuda" else "cpu"
                    )
                    if booster_matrix_cache_root is not None:
                        shared_matrix = _lightgbm_cached_dataset(
                            x, y, sample_weight,
                            cache_root=booster_matrix_cache_root,
                            matrix_context_id=matrix_context_id,
                            device=device_type,
                            data_random_seed=data_random_seed,
                        )
                    else:
                        shared_matrix = lgb.Dataset(
                            x, label=y, weight=sample_weight,
                            free_raw_data=False,
                            params={
                                "device_type": device_type, "max_bin": 255,
                                "data_random_seed": data_random_seed,
                                "bin_construct_sample_cnt": int(x.shape[0]),
                                "feature_pre_filter": False,
                                "num_threads": GPU_BOOSTER_HOST_THREADS,
                            },
                        )
                        shared_matrix.construct()
                else:
                    import xgboost as xgb

                    shared_matrix = (
                        xgb.QuantileDMatrix(
                            x, label=y, weight=sample_weight,
                            nthread=GPU_BOOSTER_HOST_THREADS, max_bin=256,
                        )
                        if resolved_booster_device == "cuda"
                        else xgb.DMatrix(x, label=y, weight=sample_weight, nthread=1)
                    )
                booster_matrix_cache[matrix_key] = shared_matrix
            else:
                # Update supervised metadata on every cache reuse.  LightGBM
                # may reuse its all-row bins across H after real-fold bitwise
                # equivalence; XGBoost's weighted cuts retain H in the key.
                if family == "lightgbm":
                    shared_matrix.set_label(y)
                    shared_matrix.set_weight(sample_weight)
                else:
                    shared_matrix.set_info(label=y, weight=sample_weight)
        try:
            model = fit(
                x, y, sample_weight, base_config=frozen_base_row, seed=seed,
                rounds=maximum,
                inputs_prevalidated=inputs_prevalidated,
                **(
                    {
                        "device_type": "cuda" if resolved_booster_device == "cuda" else "cpu",
                        "dataset": shared_matrix,
                        "data_random_seed": data_random_seed,
                    }
                    if family == "lightgbm" else {
                        "device": resolved_booster_device, "matrix": shared_matrix,
                    }
                ),
            )
        except Exception as exc:
            return _fit_failure_result(candidates, checkpoints, exc)
        reached = (
            int(model.current_iteration()) if family == "lightgbm" else maximum
        )
        termination_reason = (
            "requested_maximum_reached" if reached == maximum
            else "lightgbm_terminal_no_further_positive_gain"
        )
        return CheckpointGroupResult(
            {
                item.candidate_id: BoosterPredictor(model, family, int(item.checkpoint))
                for item in candidates
            },
            (), CheckpointGroupDiagnostics(
                family, tuple(int(item) for item in checkpoints), reached,
                tuple(int(item) for item in checkpoints), (), termination_reason,
            ),
        )
    raise ContractError(f"family does not define checkpoint snapshots: {family}")


def fit_checkpoint_group_result(
    candidates: Sequence[PredictiveCandidate],
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    **kwargs: Any,
) -> CheckpointGroupResult:
    """Fit under the calibrated global lease unless a scheduler owns it."""

    if not candidates:
        raise ContractError("checkpoint fit group is empty")
    from .resource_scheduler import global_family_lease_if_unmanaged

    with global_family_lease_if_unmanaged(candidates[0].family):
        return _fit_checkpoint_group_result_unleased(
            candidates, x, y, sample_weight, **kwargs,
        )


def fit_checkpoint_group(
    candidates: Sequence[PredictiveCandidate],
    x: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    **kwargs: Any,
) -> Mapping[str, Predictor]:
    """Strict compatibility wrapper requiring every checkpoint to succeed."""

    result = fit_checkpoint_group_result(candidates, x, y, sample_weight, **kwargs)
    if result.failures:
        first = result.failures[0]
        raise ContractError(
            f"{first.error_type}: {first.candidate_id}: {first.error}"
        )
    return result.predictors
