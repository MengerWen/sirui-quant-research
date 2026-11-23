from __future__ import annotations

from pathlib import Path
import hashlib
import json
import os
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.gam import fit_pspline_gam, second_difference_penalty
from algobench.ml.tree_models import (
    fit_adaboost,
    fit_hist_gbrt_checkpoints,
    fit_lightgbm,
    fit_random_forest,
    fit_regression_tree,
    load_frozen_family_table,
    render_lightgbm_config,
    render_xgboost_config,
    staged_predictions,
)
from algobench.ml.model_adapters import (
    AdaCheckpointPredictor, PredictiveCandidate, fit_checkpoint_group,
)
from algobench.ml.adaboost_native import _native_library_path


CONFIG = Path(__file__).parents[1] / "configs" / "intraday_ml_candidate_tables_v1.yaml"


def data() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    rng = np.random.default_rng(4)
    x = rng.normal(size=(300, 4))
    y = np.sin(x[:, 0]) + x[:, 1] ** 2 + rng.normal(scale=0.1, size=300)
    weight = np.linspace(0.5, 1.5, 300)
    return x, y, weight


def test_native_adaboost_library_is_hash_bound_to_backend_freeze(
    tmp_path: Path, monkeypatch,
) -> None:
    library = tmp_path / "libada.so"
    library.write_bytes(b"frozen-native-library")
    library_hash = hashlib.sha256(library.read_bytes()).hexdigest()
    freeze = tmp_path / "BACKEND_FREEZE.json"
    freeze.write_text(json.dumps({
        "families": {"adaboost": {"native_library": {
            "path": str(library), "sha256": library_hash,
        }}},
    }), encoding="utf-8")
    freeze_hash = hashlib.sha256(freeze.read_bytes()).hexdigest()
    monkeypatch.delenv("ALGOBENCH_ADABOOST_NATIVE_LIBRARY", raising=False)
    monkeypatch.delenv("ALGOBENCH_ADABOOST_NATIVE_LIBRARY_SHA256", raising=False)
    monkeypatch.setenv("ALGOBENCH_ML_BACKEND_FREEZE", str(freeze))
    monkeypatch.setenv("ALGOBENCH_ML_BACKEND_FREEZE_SHA256", freeze_hash)
    assert _native_library_path() == library.resolve()
    library.write_bytes(b"tampered")
    with pytest.raises(ContractError, match="library hash differs"):
        _native_library_path()


def test_mounted_native_adaboost_library_is_hash_bound_to_backend_freeze(
    tmp_path: Path, monkeypatch,
) -> None:
    frozen_library = tmp_path / "host-libada.so"
    mounted_library = tmp_path / "mounted-libada.so"
    frozen_library.write_bytes(b"frozen-native-library")
    mounted_library.write_bytes(frozen_library.read_bytes())
    library_hash = hashlib.sha256(frozen_library.read_bytes()).hexdigest()
    freeze = tmp_path / "BACKEND_FREEZE.json"
    freeze.write_text(json.dumps({
        "families": {"adaboost": {"native_library": {
            "path": str(frozen_library), "sha256": library_hash,
        }}},
    }), encoding="utf-8")
    monkeypatch.setenv("ALGOBENCH_ADABOOST_NATIVE_LIBRARY", str(mounted_library))
    monkeypatch.setenv("ALGOBENCH_ADABOOST_NATIVE_LIBRARY_SHA256", library_hash)
    monkeypatch.setenv("ALGOBENCH_ML_BACKEND_FREEZE", str(freeze))
    monkeypatch.setenv(
        "ALGOBENCH_ML_BACKEND_FREEZE_SHA256",
        hashlib.sha256(freeze.read_bytes()).hexdigest(),
    )
    assert _native_library_path() == mounted_library.resolve()
    mounted_library.write_bytes(b"tampered")
    with pytest.raises(ContractError, match="library hash differs"):
        _native_library_path()


def test_native_adaboost_prediction_preserves_float32_thresholds_and_fit(monkeypatch) -> None:
    from algobench.ml.adaboost_cuda import PresortedRegressionTree
    from algobench.ml.adaboost_native import (
        NativePresortedAdaBoostRegressor, NativePresortedShallowTreeBuilder,
    )

    if not os.environ.get("ALGOBENCH_ADABOOST_NATIVE_LIBRARY"):
        pytest.skip("requires a locally built native Ada library")
    lower = np.nextafter(np.float32(1), np.float32(2))
    upper = np.nextafter(lower, np.float32(2))
    features = np.array([[lower], [upper], [np.nan]], dtype=np.float32)
    builder = NativePresortedShallowTreeBuilder(features, np.zeros(len(features)))
    if builder.predict_function is None:
        pytest.skip("requires a native Ada library with tree prediction")
    leaf = dict(feature=None, threshold=None, left=None, right=None, sse=0.0)
    nodes = (
        dict(feature=0, threshold=(float(lower) + float(upper)) / 2,
             left=1, right=2, value=0.0, sse=0.0),
        dict(leaf, value=-0.0),
        dict(leaf, value=1.0),
    )
    tree = PresortedRegressionTree(nodes, 1)
    expected = tree.predict(features)
    np.testing.assert_array_equal(builder.predict(tree).view(np.uint64), expected.view(np.uint64))
    assert np.signbit(expected[1]) and expected[2] == 1.0

    x, y, weights = data()
    weights[:3] = 0.0
    kwargs = dict(base_depth=2, learning_rate=0.5, seed32=7, n_estimators=16, device="native_cpu")
    candidate = fit_adaboost(x, y, weights, **kwargs)
    monkeypatch.setattr(
        NativePresortedAdaBoostRegressor, "_predict_training_tree",
        lambda self, builder, tree, features: tree.predict(features),
    )
    reference = fit_adaboost(x, y, weights, **kwargs)
    assert candidate.termination_reason_ == reference.termination_reason_
    assert candidate.estimators_ == reference.estimators_
    for actual, expected in (
        (candidate.estimator_weights_, reference.estimator_weights_),
        (candidate.estimator_errors_, reference.estimator_errors_),
        (candidate.predict(x), reference.predict(x)),
    ):
        np.testing.assert_array_equal(actual.view(np.uint64), expected.view(np.uint64))


def test_tree_and_rf_consume_weighted_leaf_contract() -> None:
    x, y, weight = data()
    tree = fit_regression_tree(x, y, weight, max_depth=3, min_weight_fraction_leaf=0.01, seed32=7)
    assert tree.max_features == 1.0 and tree.min_weight_fraction_leaf == 0.01
    rf = fit_random_forest(x, y, weight, max_depth=6, min_weight_fraction_leaf=0.003, max_features="sqrt", seed32=7, n_estimators=20)
    assert rf.min_weight_fraction_leaf == 0.003 and rf.oob_score


def test_rf_oob_diagnostic_deferral_is_bitwise_prediction_equivalent() -> None:
    x, y, weight = data()
    kwargs = {
        "max_depth": 6, "min_weight_fraction_leaf": 0.003,
        "max_features": "sqrt", "seed32": 7, "n_estimators": 20,
    }
    with_oob = fit_random_forest(x, y, weight, **kwargs)
    without_oob = fit_random_forest(
        x, y, weight, compute_oob_diagnostic=False, **kwargs,
    )
    assert hasattr(with_oob, "oob_prediction_")
    assert not hasattr(without_oob, "oob_prediction_")
    assert np.array_equal(with_oob.predict(x), without_oob.predict(x))
    assert all(
        np.array_equal(left.tree_.value, right.tree_.value)
        and np.array_equal(left.tree_.feature, right.tree_.feature)
        and np.array_equal(left.tree_.threshold, right.tree_.threshold)
        for left, right in zip(with_oob.estimators_, without_oob.estimators_, strict=True)
    )


def test_rf_tree_parallelism_preserves_tree_identity_and_prediction_tolerance() -> None:
    x, y, weight = data()
    kwargs = {
        "max_depth": 6, "min_weight_fraction_leaf": 0.003,
        "max_features": "sqrt", "seed32": 7, "n_estimators": 20,
        "compute_oob_diagnostic": False,
    }
    serial = fit_random_forest(x, y, weight, n_jobs=1, **kwargs)
    parallel = fit_random_forest(x, y, weight, n_jobs=4, **kwargs)
    assert all(
        np.array_equal(left.tree_.feature, right.tree_.feature)
        and np.array_equal(left.tree_.threshold, right.tree_.threshold)
        and np.array_equal(left.tree_.value, right.tree_.value)
        for left, right in zip(serial.estimators_, parallel.estimators_, strict=True)
    )
    # Parallel prediction reduces the same bitwise-identical trees in a
    # scheduler-dependent order.  Thirty repetitions on the frozen server
    # reached at most 8 eps (1.7763568394002505e-15).
    assert np.allclose(serial.predict(x), parallel.predict(x), atol=2.0e-15, rtol=0.0)


def test_adaboost_fits_once_and_uses_public_staged_predictions() -> None:
    x, y, weight = data()
    model = fit_adaboost(x, y, weight, base_depth=1, learning_rate=0.1, seed32=8, n_estimators=20)
    prediction = staged_predictions(model, x, checkpoints=(5, 10, 20))
    assert list(prediction) == [5, 10, 20]
    assert model.estimator.min_weight_fraction_leaf == 0.001


def test_adaboost_direct_checkpoint_prediction_is_bitwise_staged_result() -> None:
    x, y, weight = data()
    model = fit_adaboost(
        x, y, weight, base_depth=1, learning_rate=0.1,
        seed32=8, n_estimators=20,
    )
    staged = list(model.staged_predict(x))[9]
    direct = AdaCheckpointPredictor(model, 10).predict(x)
    assert np.array_equal(direct, staged)


def test_adaboost_converts_the_sklearn_tree_input_once_to_float32(monkeypatch) -> None:
    x, y, weight = data()
    observed: list[np.dtype] = []

    def capture(self, features, target, sample_weight):
        observed.append(features.dtype)
        return self

    monkeypatch.setattr(
        "algobench.ml.tree_models.AdaBoostRegressor.fit", capture,
    )
    fit_adaboost(
        x, y, weight, base_depth=1, learning_rate=0.1,
        seed32=8, n_estimators=20,
    )
    assert observed == [np.dtype(np.float32)]


def test_adaboost_checkpoint_candidates_share_one_maximum_fit(monkeypatch) -> None:
    x, y, weight = data()
    calls: list[int] = []

    def counted(*args, n_estimators, **kwargs):
        calls.append(n_estimators)
        return fit_adaboost(*args, n_estimators=n_estimators, **kwargs)

    monkeypatch.setattr("algobench.ml.model_adapters.fit_adaboost", counted)
    candidates = tuple(
        PredictiveCandidate(
            f"ada_{checkpoint}", "adaboost", "A01", 120,
            {"base_depth": 1, "learning_rate": 0.1}, checkpoint, order,
        )
        for order, checkpoint in enumerate((5, 10, 20))
    )
    predictors = fit_checkpoint_group(
        candidates, x, y, weight, row_dates=np.zeros(len(y)), seed=8,
        frozen_base_row={"id": "A01"},
    )
    assert calls == [20]
    assert all(predictors[item.candidate_id].predict(x).shape == y.shape for item in candidates)


def test_hist_gbrt_warm_staged_no_early_stopping_and_count_leaf_exception() -> None:
    x, y, weight = data()
    config = {"max_depth": 2, "max_leaf_nodes": None, "min_samples_leaf": 20, "learning_rate": 0.1, "l2_regularization": 0}
    model, prediction = fit_hist_gbrt_checkpoints(x, y, weight, config=config, seed32=9, checkpoints=(10, 20))
    assert model.early_stopping is False and model.warm_start is True
    assert model.min_samples_leaf == 20
    assert set(prediction) == {10, 20}


def test_pspline_has_second_difference_penalty_and_edf() -> None:
    x, y, weight = data()
    penalty = second_difference_penalty(6)
    assert np.linalg.matrix_rank(penalty) == 4
    model = fit_pspline_gam(x[:, :2], y, weight, interior_knots=4, smoothness_lambda=0.1)
    assert 0 < model.effective_degrees_of_freedom < 2 * 7
    assert np.corrcoef(model.predict(x[:, :2]), y)[0, 1] > 0.8


def test_frozen_booster_tables_have_exact_16_rows_and_deterministic_render() -> None:
    lightgbm = load_frozen_family_table(CONFIG, "lightgbm")
    xgboost = load_frozen_family_table(CONFIG, "xgboost")
    assert len(lightgbm["base_configs"]) == len(xgboost["base_configs"]) == 16
    assert lightgbm["checkpoints"] == xgboost["checkpoints"] == [200, 500, 1000]
    lconfig = render_lightgbm_config(lightgbm["base_configs"][1], seed=20260804, device_type="cuda")
    assert lconfig["bagging_freq"] == 1 and lconfig["deterministic"] is True and lconfig["num_threads"] == 8
    assert lconfig["force_row_wise"] is True and lconfig["force_col_wise"] is False
    assert lconfig["use_quantized_grad"] is True and lconfig["num_grad_quant_bins"] == 256
    assert lconfig["stochastic_rounding"] is False and lconfig["quant_train_renew_leaf"] is False
    shared = render_lightgbm_config(
        lightgbm["base_configs"][0], seed=20260804, device_type="cuda",
        data_random_seed=314159,
    )
    assert shared["data_random_seed"] == 314159
    assert len({lconfig[key] for key in ("seed", "data_random_seed", "feature_fraction_seed", "bagging_seed", "drop_seed")}) == 5
    xconfig = render_xgboost_config(xgboost["base_configs"][0], seed=20260804, base_score=0.25)
    assert xconfig["device"] == "cpu" and xconfig["tree_method"] == "hist" and xconfig["base_score"] == 0.25
    assert logical_hash(lightgbm["base_configs"]) == logical_hash(load_frozen_family_table(CONFIG, "lightgbm")["base_configs"])


def test_booster_schema_drift_fails_closed() -> None:
    table = load_frozen_family_table(CONFIG, "lightgbm")["base_configs"][0]
    with pytest.raises(ContractError, match="schema drift"):
        render_lightgbm_config({**table, "unfrozen": 1}, seed=1)


def test_lightgbm_cuda_dataset_is_constructed_for_the_frozen_backend(monkeypatch) -> None:
    x, y, weight = data()
    captured = {}

    class FakeDataset:
        def __init__(self, features, *, label, weight, free_raw_data, params):
            captured["params"] = params

    class FakeModel:
        @staticmethod
        def current_iteration() -> int:
            return 200

    def fake_train(parameters, training, *, num_boost_round):
        captured["training"] = training
        captured["parameters"] = parameters
        captured["rounds"] = num_boost_round
        return FakeModel()

    monkeypatch.setattr("algobench.ml.tree_models.require_booster_dependencies", lambda *args: None)
    monkeypatch.setitem(sys.modules, "lightgbm", SimpleNamespace(Dataset=FakeDataset, train=fake_train))
    base = load_frozen_family_table(CONFIG, "lightgbm")["base_configs"][0]
    fit_lightgbm(x, y, weight, base_config=base, seed=20260804, rounds=200, device_type="cuda")
    assert captured["params"]["device_type"] == "cuda"
    assert captured["params"]["data_random_seed"] == captured["parameters"]["data_random_seed"]
    assert captured["params"]["bin_construct_sample_cnt"] == x.shape[0]
    assert captured["params"]["feature_pre_filter"] is False
