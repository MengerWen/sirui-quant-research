"""Sample-weight consuming nonlinear model adapters and frozen booster tables."""

from __future__ import annotations

from dataclasses import dataclass
import importlib.util
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
from sklearn.ensemble import AdaBoostRegressor, HistGradientBoostingRegressor, RandomForestRegressor
from sklearn.tree import DecisionTreeRegressor
import yaml

from .bootstrap import derive_seed
from .contracts import ContractError, canonical_json_bytes


# Eight host threads are the real-largest-fold isolated optimum. They remain
# the whole-pipeline optimum because the serialized GPU model+attribution lane
# is the measured critical path; four concurrent CPU tokens still keep the
# shorter CPU lane overlapped beneath it.
GPU_BOOSTER_HOST_THREADS = 8


def _finite_inputs(x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    features = np.asarray(x, dtype=np.float64)
    target = np.asarray(y, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    if features.ndim != 2 or target.shape != (features.shape[0],) or weight.shape != target.shape or not np.isfinite(features).all() or not np.isfinite(target).all() or not np.isfinite(weight).all() or weight.sum() <= 0:
        raise ContractError("nonlinear fit inputs must be finite, aligned, and positively weighted")
    return features, target, weight


def _aligned_inputs(
    x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray,
    *, inputs_prevalidated: bool,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if not inputs_prevalidated:
        return _finite_inputs(x, y, sample_weight)
    features = np.asarray(x, dtype=np.float64)
    target = np.asarray(y, dtype=np.float64)
    weight = np.asarray(sample_weight, dtype=np.float64)
    if (
        features.ndim != 2
        or target.shape != (features.shape[0],)
        or weight.shape != target.shape
    ):
        raise ContractError("prevalidated nonlinear fit inputs are unaligned")
    return features, target, weight


def fit_regression_tree(x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *, max_depth: int, min_weight_fraction_leaf: float, seed32: int, inputs_prevalidated: bool = False) -> DecisionTreeRegressor:
    features, target, weight = _aligned_inputs(
        x, y, sample_weight, inputs_prevalidated=inputs_prevalidated,
    )
    model = DecisionTreeRegressor(
        criterion="squared_error", splitter="best", max_features=1.0,
        min_samples_split=2, min_samples_leaf=1, min_weight_fraction_leaf=min_weight_fraction_leaf,
        min_impurity_decrease=0.0, ccp_alpha=0.0, max_depth=max_depth, random_state=seed32,
    )
    model.fit(features, target, sample_weight=weight)
    return model


def fit_random_forest(x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *, max_depth: int | None, min_weight_fraction_leaf: float, max_features: str | float, seed32: int, n_estimators: int = 500, compute_oob_diagnostic: bool = True, n_jobs: int = 1) -> RandomForestRegressor:
    features, target, weight = _finite_inputs(x, y, sample_weight)
    model = RandomForestRegressor(
        n_estimators=n_estimators, criterion="squared_error", bootstrap=True, max_samples=1.0,
        oob_score=compute_oob_diagnostic, n_jobs=n_jobs, min_samples_split=2, min_samples_leaf=1,
        min_weight_fraction_leaf=min_weight_fraction_leaf, min_impurity_decrease=0.0, ccp_alpha=0.0,
        warm_start=False, max_depth=max_depth, max_features=max_features, random_state=seed32,
    )
    model.fit(features, target, sample_weight=weight)
    return model


def fit_adaboost(x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *, base_depth: int, learning_rate: float, seed32: int, n_estimators: int = 600, device: str = "cpu") -> Any:
    features, target, weight = _finite_inputs(x, y, sample_weight)
    if device == "native_cpu":
        from .adaboost_native import NativePresortedAdaBoostRegressor

        return NativePresortedAdaBoostRegressor(
            base_depth=base_depth, learning_rate=learning_rate,
            random_state=seed32, n_estimators=n_estimators,
        ).fit(features, target, weight)
    if device in {"cuda", "cuda:0"}:
        from .adaboost_cuda import CudaPresortedAdaBoostRegressor

        return CudaPresortedAdaBoostRegressor(
            base_depth=base_depth, learning_rate=learning_rate,
            random_state=seed32, n_estimators=n_estimators,
        ).fit(features, target, weight)
    if device != "cpu":
        raise ContractError(f"AdaBoost device is not frozen: {device}")
    # sklearn's tree builder consumes float32 internally.  Converting once at
    # the family boundary avoids retaining the redundant float64 design during
    # every weak-tree fit; the real 777,192-row gate proved tree structure and
    # validation predictions bitwise identical to the legacy conversion path.
    features = np.ascontiguousarray(features, dtype=np.float32)
    base = DecisionTreeRegressor(max_depth=base_depth, min_weight_fraction_leaf=0.001, max_features=1.0, random_state=seed32)
    model = AdaBoostRegressor(estimator=base, n_estimators=n_estimators, learning_rate=learning_rate, loss="linear", random_state=seed32)
    model.fit(features, target, sample_weight=weight)
    return model


def staged_predictions(model: AdaBoostRegressor, x: np.ndarray, checkpoints: Sequence[int] = (100, 300, 600)) -> dict[int, np.ndarray]:
    wanted = set(checkpoints)
    output: dict[int, np.ndarray] = {}
    for iteration, prediction in enumerate(model.staged_predict(x), start=1):
        if iteration in wanted:
            output[iteration] = np.asarray(prediction, dtype=np.float64).copy()
    if set(output) != wanted:
        raise ContractError("AdaBoost fit did not reach all frozen checkpoints")
    return output


def fit_hist_gbrt_checkpoints(x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *, config: Mapping[str, Any], seed32: int, checkpoints: Sequence[int] = (100, 300, 600, 1000), retain_training_predictions: bool = True, inputs_prevalidated: bool = False) -> tuple[HistGradientBoostingRegressor, dict[int, np.ndarray]]:
    features, target, weight = _aligned_inputs(
        x, y, sample_weight, inputs_prevalidated=inputs_prevalidated,
    )
    model = HistGradientBoostingRegressor(
        loss="squared_error", max_features=1.0, max_bins=255, early_stopping=False, warm_start=True,
        max_depth=config["max_depth"], max_leaf_nodes=config["max_leaf_nodes"], min_samples_leaf=config["min_samples_leaf"],
        learning_rate=config["learning_rate"], l2_regularization=config["l2_regularization"], random_state=seed32,
    )
    predictions: dict[int, np.ndarray] = {}
    for checkpoint in checkpoints:
        model.set_params(max_iter=checkpoint)
        model.fit(features, target, sample_weight=weight)
        if retain_training_predictions:
            predictions[checkpoint] = model.predict(features).copy()
    return model, predictions


def load_frozen_family_table(config_path: Path, family_slug: str) -> dict[str, Any]:
    payload = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    matches = [item for item in payload["families"] if item["family_slug"] == family_slug]
    if len(matches) != 1:
        raise ContractError(f"frozen family table missing or duplicated: {family_slug}")
    return matches[0]


def render_lightgbm_config(
    base: Mapping[str, Any], *, seed: int, device_type: str = "cpu",
    data_random_seed: int | None = None,
) -> dict[str, Any]:
    required = {"id", "num_leaves", "max_depth", "min_data_in_leaf", "feature_fraction", "bagging_fraction", "learning_rate", "lambda_l1", "lambda_l2"}
    if set(base) != required:
        raise ContractError("LightGBM base row schema drift")
    if device_type not in {"cpu", "cuda"}:
        raise ContractError("LightGBM backend must be cpu or cuda")
    output = {key: base[key] for key in required - {"id"}}
    output.update({
        "boosting_type": "gbdt", "objective": "regression_l2", "metric": "None", "device_type": device_type,
        "deterministic": True,
        "force_col_wise": device_type == "cpu", "force_row_wise": device_type == "cuda",
        # Integer histogram accumulation is required for bitwise repeatability
        # on the same CUDA device.  The Dataset must be binned from every fit
        # row (see fit_lightgbm / model_adapters); default sampled binning made
        # L01 constant on one data-valid real-fold cross-section.
        "use_quantized_grad": device_type == "cuda", "num_grad_quant_bins": 256,
        "stochastic_rounding": False, "quant_train_renew_leaf": False,
        "num_threads": GPU_BOOSTER_HOST_THREADS,
        "max_bin": 255, "bagging_freq": 1 if base["bagging_fraction"] < 1 else 0,
        "feature_pre_filter": False, "boost_from_average": True, "verbosity": -1,
    })
    for namespace, field in (("model", "seed"), ("data", "data_random_seed"), ("feature", "feature_fraction_seed"), ("bagging", "bagging_seed"), ("drop", "drop_seed")):
        output[field] = derive_seed(f"lightgbm_{namespace}", fold="runtime", candidate=str(base["id"]), replicate=seed, master_seed=seed).seed32
    if data_random_seed is not None:
        if not isinstance(data_random_seed, int) or isinstance(data_random_seed, bool) or data_random_seed <= 0:
            raise ContractError("LightGBM shared data seed must be a positive integer")
        output["data_random_seed"] = data_random_seed
    return output


def render_xgboost_config(
    base: Mapping[str, Any], *, seed: int, base_score: float,
    device: str = "cpu",
) -> dict[str, Any]:
    required = {"id", "max_depth", "min_child_weight", "subsample", "colsample_bytree", "eta", "reg_lambda"}
    if set(base) != required or not np.isfinite(base_score):
        raise ContractError("XGBoost base row schema drift or invalid base score")
    if device not in {"cpu", "cuda"}:
        raise ContractError("XGBoost backend must be cpu or cuda")
    output = {key: base[key] for key in required - {"id"}}
    output.update({
        "booster": "gbtree", "objective": "reg:squarederror", "eval_metric": "rmse", "tree_method": "hist",
        "device": device, "max_bin": 256,
        "nthread": GPU_BOOSTER_HOST_THREADS if device == "cuda" else 1,
        "grow_policy": "depthwise", "sampling_method": "uniform",
        "gamma": 0.0, "max_delta_step": 0.0, "reg_alpha": 0.0, "seed_per_iteration": False,
        "verbosity": 0, "base_score": float(base_score),
        "seed": derive_seed("xgboost_model", fold="runtime", candidate=str(base["id"]), replicate=seed, master_seed=seed).seed32,
    })
    return output


def require_booster_dependencies(*names: str) -> None:
    requested = names or ("lightgbm", "xgboost")
    missing = [name for name in requested if importlib.util.find_spec(name) is None]
    if missing:
        raise ContractError(f"nonlinear batch dependency preflight failed: missing {missing}")


def fit_lightgbm(
    x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *,
    base_config: Mapping[str, Any], seed: int, rounds: int = 1000,
    device_type: str = "cpu", dataset: Any | None = None,
    data_random_seed: int | None = None,
    inputs_prevalidated: bool = False,
):
    require_booster_dependencies("lightgbm")
    import lightgbm as lgb

    features, target, weight = _aligned_inputs(
        x, y, sample_weight, inputs_prevalidated=inputs_prevalidated,
    )
    if rounds not in {200, 500, 1000}:
        raise ContractError("LightGBM rounds are outside the frozen checkpoints")
    parameters = render_lightgbm_config(
        base_config, seed=seed, device_type=device_type,
        data_random_seed=data_random_seed,
    )
    training = dataset if dataset is not None else lgb.Dataset(
        features, label=target, weight=weight, free_raw_data=False,
        params={
            "device_type": str(parameters["device_type"]),
            "max_bin": int(parameters["max_bin"]),
            "data_random_seed": int(parameters["data_random_seed"]),
            "bin_construct_sample_cnt": int(features.shape[0]),
            "feature_pre_filter": False,
            "num_threads": int(parameters["num_threads"]),
        },
    )
    model = lgb.train(parameters, training, num_boost_round=rounds)
    reached = int(model.current_iteration())
    if reached <= 0 or reached > rounds:
        raise ContractError(
            "LightGBM returned an invalid terminal iteration: "
            f"requested={rounds}, reached={reached}, "
            f"base_id={base_config['id']}"
        )
    return model


def predict_lightgbm(model: Any, x: np.ndarray, *, checkpoint: int) -> np.ndarray:
    prediction = np.asarray(model.predict(
        np.asarray(x, dtype=np.float64), num_iteration=checkpoint,
        num_threads=GPU_BOOSTER_HOST_THREADS,
    ), dtype=np.float64)
    if not np.isfinite(prediction).all():
        raise ContractError("LightGBM prediction is nonfinite")
    return prediction


def fit_xgboost(
    x: np.ndarray, y: np.ndarray, sample_weight: np.ndarray, *,
    base_config: Mapping[str, Any], seed: int, rounds: int = 1000,
    device: str = "cpu", matrix: Any | None = None,
    inputs_prevalidated: bool = False,
):
    require_booster_dependencies("xgboost")
    import xgboost as xgb

    features, target, weight = _aligned_inputs(
        x, y, sample_weight, inputs_prevalidated=inputs_prevalidated,
    )
    if rounds not in {200, 500, 1000}:
        raise ContractError("XGBoost rounds are outside the frozen checkpoints")
    base_score = float(np.average(target, weights=weight))
    parameters = render_xgboost_config(
        base_config, seed=seed, base_score=base_score, device=device,
    )
    training = matrix
    if training is None:
        training = (
            xgb.QuantileDMatrix(
                features, label=target, weight=weight,
                nthread=GPU_BOOSTER_HOST_THREADS, max_bin=256,
            )
            if device == "cuda"
            else xgb.DMatrix(features, label=target, weight=weight, nthread=1)
        )
    return xgb.train(parameters, training, num_boost_round=rounds, verbose_eval=False)


def predict_xgboost(model: Any, x: np.ndarray, *, checkpoint: int) -> np.ndarray:
    prediction = np.asarray(model.inplace_predict(
        np.asarray(x, dtype=np.float64),
        iteration_range=(0, checkpoint), validate_features=True,
    ), dtype=np.float64)
    if not np.isfinite(prediction).all():
        raise ContractError("XGBoost prediction is nonfinite")
    return prediction
