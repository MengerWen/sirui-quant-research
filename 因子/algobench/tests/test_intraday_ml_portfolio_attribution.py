from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algobench.ml.attribution import (
    _attribution_lane_units, _merge_attribution_lanes,
    ATTRIBUTION_CPU_FAMILY_PROCESSES, GPU_ATTRIBUTION_FAMILIES,
    TREE_SHAP_FEATURE_PERTURBATION,
    _date_row_indices, _mean_daily_rankic_columns, _mean_daily_rankic_lofo,
    _mean_daily_rankic_rows,
    _load_recovered_attribution_lane,
    _subset_sufficient_statistics,
    benjamini_yekutieli, date_balanced_attribution_sample, development_sign,
    require_attribution_coverage, shared_hash_sample, within_date_permutation,
    native_model_importance, within_date_permutation_reuse,
)
from algobench.ml.linear_models import prepare_weighted_sufficient_statistics
from algobench.ml.contracts import ContractError
from algobench.ml.metrics import average_rank
from algobench.ml.portfolio import (
    continuous_rank_weights,
    cross_day_weight_churn,
    decile_returns,
    fractional_decile_weights,
    gross_signal_return,
    intraday_round_trip_gross_turnover,
    requested_quantile_portfolio_returns,
    require_approved_combination,
)


def test_lightgbm_attribution_uses_cpu_lane() -> None:
    assert "lightgbm" not in GPU_ATTRIBUTION_FAMILIES
    assert GPU_ATTRIBUTION_FAMILIES == {
        "ae_ridge", "raw_plus_ae_ridge", "xgboost",
    }
    assert ATTRIBUTION_CPU_FAMILY_PROCESSES == 4


def test_attribution_cpu_lanes_partition_by_family_in_manifest_order() -> None:
    units = [
        {"unit_id": "ridge-1", "candidate": {"family": "raw_ridge"}},
        {"unit_id": "xgb-1", "candidate": {"family": "xgboost"}},
        {"unit_id": "tree-1", "candidate": {"family": "regression_tree"}},
        {"unit_id": "ridge-2", "candidate": {"family": "raw_ridge"}},
        {"unit_id": "ae-1", "candidate": {"family": "ae_ridge"}},
    ]
    lanes = _attribution_lane_units({"units": units})

    assert list(lanes) == [
        "gpu", "cpu__raw_ridge", "cpu__regression_tree",
    ]
    assert [item["unit_id"] for item in lanes["gpu"]] == ["xgb-1", "ae-1"]
    assert [item["unit_id"] for item in lanes["cpu__raw_ridge"]] == [
        "ridge-1", "ridge-2",
    ]


def test_only_four_frozen_combinations_are_allowed() -> None:
    for value in ("pcr_ridge", "weighted_pls", "ae_ridge", "raw_plus_ae_ridge"):
        require_approved_combination(value)
    with pytest.raises(ContractError, match="unapproved"):
        require_approved_combination("pca_x_xgboost")


def test_fractional_deciles_preserve_ties_and_exact_mass() -> None:
    scores = np.repeat(np.arange(5.0), 4)
    weights = fractional_decile_weights(scores)
    np.testing.assert_allclose(weights.sum(axis=0), np.ones(10))
    for score in np.unique(scores):
        block = weights[scores == score]
        np.testing.assert_allclose(block, np.tile(block[0], (block.shape[0], 1)))
    result = decile_returns(scores, np.linspace(-0.1, 0.1, 20))
    assert result["gross1_q10_minus_q1"] == pytest.approx(0.5 * result["raw_q10_minus_q1"])
    assert result["raw_spread_round_trip_turnover"] == 4.0


def test_requested_long_short_portfolios_have_correct_sign_and_quantiles() -> None:
    scores = np.arange(100, dtype=np.float64)
    returns = np.arange(100, dtype=np.float64) / 10_000.0
    result = requested_quantile_portfolio_returns(scores, returns)
    assert result["long_top20_return"] == pytest.approx(returns[80:].mean())
    assert result["short_bottom20_return"] == pytest.approx(-returns[:20].mean())
    assert result["long_short_top10_bottom10_return"] == pytest.approx(
        returns[90:].mean() - returns[:10].mean()
    )


def test_continuous_ex_ante_weights_and_missing_labels_do_not_renormalize() -> None:
    weights = continuous_rank_weights([0, 0, 1, 2, 3])
    assert weights[0] == weights[1]
    assert weights.sum() == pytest.approx(0.0)
    assert np.abs(weights).sum() == pytest.approx(1.0)
    result = gross_signal_return(weights, [0.1, np.nan, 0.2, 0.0, -0.1])
    assert result["unobserved_absolute_weight"] == abs(weights[1])
    assert result["cost_status"] == "not_evaluated_costs_deferred"
    assert intraday_round_trip_gross_turnover(weights) == pytest.approx(2.0)


def test_cross_day_churn_uses_union() -> None:
    assert cross_day_weight_churn({"a": 0.5, "b": -0.5}, {"b": -0.2, "c": 0.2}) == pytest.approx(0.5)


def test_shared_hash_sample_and_all_attribution_keys() -> None:
    assert TREE_SHAP_FEATURE_PERTURBATION == "tree_path_dependent"
    keys = [("2025-01-02", f"c{i:03d}") for i in range(100)]
    first = shared_hash_sample(keys, salt="attribution-v1", sample_size=32)
    second = shared_hash_sample(keys, salt="attribution-v1", sample_size=32)
    np.testing.assert_array_equal(first, second)
    features = [f"f{i}" for i in range(127)]
    payload = {feature: float(i) for i, feature in enumerate(features)}
    require_attribution_coverage(features, native=payload, permutation=payload, shap=payload, lofo=payload)
    with pytest.raises(ContractError, match="LOFO|lofo"):
        require_attribution_coverage(features, native=payload, permutation=payload, shap=payload, lofo={})


def test_date_balanced_sample_and_joint_within_date_permutation() -> None:
    keys = [(f"2026-01-{day:02d}", f"{index:06d}") for day in range(1, 4) for index in range(200)]
    selected = date_balanced_attribution_sample(keys)
    assert len(selected) == 3 * 128
    counts = {}
    for index in selected:
        counts[keys[index][0]] = counts.get(keys[index][0], 0) + 1
    assert set(counts.values()) == {128}
    rng = np.random.default_rng(9)
    x = rng.normal(size=(300, 2))
    dates = np.repeat(["d1", "d2", "d3"], 100)
    y = x[:, 0] + rng.normal(scale=0.05, size=300)
    result = within_date_permutation(
        lambda values: values[:, 0], x, y, dates, {"signal": [0], "noise": [1]},
        repeats=10,
    ).set_index("group_id")
    assert result.loc["signal", "delta_mean_daily_rankic"] > 0.5
    assert abs(result.loc["noise", "delta_mean_daily_rankic"]) < 0.05


def test_permutation_constant_interventions_are_zero_skill_and_audited() -> None:
    x = np.zeros((12, 2), dtype=np.float64)
    x[:, 0] = np.tile([0.0, 1.0, 2.0, 3.0], 3)
    dates = np.repeat(["d1", "d2", "d3"], 4)
    y = x[:, 0].copy()
    result = within_date_permutation(
        lambda values: np.zeros(len(values), dtype=np.float64),
        x, y, dates, {"signal": [0]}, repeats=5,
    ).iloc[0]
    assert result["delta_mean_daily_rankic"] == 0.0
    assert result["baseline_constant_prediction_day_count"] == 3
    assert result["intervention_constant_prediction_day_count"] == 15


def test_affine_permutation_delta_matches_full_prediction_path() -> None:
    rng = np.random.default_rng(17)
    x = rng.normal(size=(480, 6))
    dates = np.repeat(["d1", "d2", "d3", "d4"], 120)
    coefficient = np.asarray([1.2, -0.8, 0.0, 0.3, -0.2, 0.7])
    y = x @ coefficient + rng.normal(scale=0.1, size=len(x))
    groups = {"a": [0], "b": [1, 3], "c": [2, 4, 5]}
    predict = lambda values: 0.25 + values @ coefficient
    reference = within_date_permutation(
        predict, x, y, dates, groups, repeats=20,
        prediction_batch_repeats=1,
    )
    optimized = within_date_permutation(
        predict, x, y, dates, groups, repeats=20,
        affine_coefficient=coefficient,
        prediction_batch_repeats=20,
    )
    assert reference[["group_id", "column_count", "repeats"]].equals(
        optimized[["group_id", "column_count", "repeats"]]
    )
    np.testing.assert_allclose(
        reference[[
            "delta_mean_daily_rankic", "delta_p025", "delta_p975",
            "sign_stability",
        ]],
        optimized[[
            "delta_mean_daily_rankic", "delta_p025", "delta_p975",
            "sign_stability",
        ]],
        rtol=0.0, atol=1e-15,
    )


def test_additive_component_permutation_matches_full_prediction_path() -> None:
    rng = np.random.default_rng(19)
    x = rng.normal(size=(360, 5))
    dates = np.repeat(["d1", "d2", "d3"], 120)
    components = np.column_stack([
        np.sin(x[:, 0]), x[:, 1] ** 2, np.exp(-x[:, 2] ** 2),
        np.tanh(x[:, 3]), 0.25 * x[:, 4],
    ])
    y = components.sum(axis=1) + rng.normal(scale=0.05, size=len(x))
    groups = {"a": [0], "b": [1, 3], "c": [2, 4]}
    predict = lambda values: (
        np.sin(values[:, 0]) + values[:, 1] ** 2
        + np.exp(-values[:, 2] ** 2) + np.tanh(values[:, 3])
        + 0.25 * values[:, 4]
    )
    reference = within_date_permutation(
        predict, x, y, dates, groups, repeats=20,
        prediction_batch_repeats=1,
    )
    optimized = within_date_permutation(
        predict, x, y, dates, groups, repeats=20,
        additive_component_scores=components,
        prediction_batch_repeats=20,
    )
    columns = [
        "delta_mean_daily_rankic", "delta_p025", "delta_p975",
        "sign_stability",
    ]
    np.testing.assert_allclose(
        reference[columns], optimized[columns], rtol=0.0, atol=1e-15,
    )


def test_nonaffine_permutation_batches_model_calls_without_changing_result() -> None:
    rng = np.random.default_rng(23)
    x = rng.normal(size=(240, 4))
    dates = np.repeat(["d1", "d2", "d3"], 80)
    y = np.sin(x[:, 0]) + x[:, 1] ** 2
    groups = {"signal": [0, 1], "noise": [2, 3]}
    calls = {"reference": 0, "batched": 0}

    def reference_predict(values):
        calls["reference"] += 1
        return np.sin(values[:, 0]) + values[:, 1] ** 2

    def batched_predict(values):
        calls["batched"] += 1
        return np.sin(values[:, 0]) + values[:, 1] ** 2

    reference = within_date_permutation(
        reference_predict, x, y, dates, groups, repeats=12,
        prediction_batch_repeats=1,
    )
    batched = within_date_permutation(
        batched_predict, x, y, dates, groups, repeats=12,
        prediction_batch_repeats=12,
        prediction_workers=2,
    )
    pd_columns = [
        "delta_mean_daily_rankic", "delta_p025", "delta_p975",
        "sign_stability",
    ]
    np.testing.assert_allclose(
        reference[pd_columns], batched[pd_columns], rtol=0.0, atol=0.0,
    )
    assert calls == {"reference": 25, "batched": 3}


def test_permutation_reuses_canonical_groups_across_output_aliases() -> None:
    rng = np.random.default_rng(41)
    x = rng.normal(size=(240, 4))
    dates = np.repeat(["d1", "d2", "d3"], 80)
    y = x[:, 0] - x[:, 1] + rng.normal(scale=0.1, size=len(x))
    calls = 0

    def predict(values):
        nonlocal calls
        calls += 1
        return values[:, 0] - values[:, 1]

    results = within_date_permutation_reuse(
        predict, x, y, dates,
        requests={
            "short": ({"factor_0": [0]}, 10),
            "aliases": ({"logical": [0], "source": [0], "pair": [1, 0]}, 30),
        },
    )
    short = results["short"].iloc[0]
    aliases = results["aliases"].set_index("group_id")
    assert calls == 3  # baseline plus the two unique canonical column sets.
    assert aliases.loc["logical"].equals(aliases.loc["source"])
    assert short["repeats"] == 10
    assert aliases.loc["logical", "repeats"] == 30


def test_permutation_group_statistics_do_not_depend_on_inventory_order() -> None:
    rng = np.random.default_rng(43)
    x = rng.normal(size=(180, 3))
    dates = np.repeat(["d1", "d2", "d3"], 60)
    y = x[:, 0] + rng.normal(scale=0.1, size=len(x))
    predict = lambda values: values[:, 0]
    forward = within_date_permutation(
        predict, x, y, dates, {"a": [0], "b": [1]}, repeats=12,
    ).set_index("group_id")
    reverse = within_date_permutation(
        predict, x, y, dates, {"b": [1], "a": [0]}, repeats=12,
    ).set_index("group_id")
    np.testing.assert_array_equal(
        forward.sort_index().to_numpy(), reverse.sort_index().to_numpy(),
    )


def test_batched_daily_rankic_reuses_target_ranks_without_changing_statistics() -> None:
    rng = np.random.default_rng(31)
    dates = np.repeat(["d1", "d2", "d3", "d4"], 96)
    target = rng.normal(size=len(dates))
    scores = rng.normal(size=(17, len(dates)))
    rows_by_date = _date_row_indices(dates)
    ranked_targets = tuple(
        (rows, average_rank(target[rows])) for rows in rows_by_date
    )
    reference = np.asarray([
        _mean_daily_rankic_rows(score, target, rows_by_date)
        for score in scores
    ])
    optimized = _mean_daily_rankic_columns(scores, ranked_targets)
    np.testing.assert_allclose(reference, optimized, rtol=0.0, atol=1e-15)


def test_ae_native_importance_uses_the_predictor_device() -> None:
    torch = pytest.importorskip("torch")
    from algobench.ml.linear_models import LinearFit
    from algobench.ml.model_adapters import AEPredictor

    class Encoder(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.encoder = torch.nn.Linear(127, 3, bias=False)

    autoencoder = Encoder().to("cpu")
    ridge = LinearFit(
        family="ae_ridge", coefficient=np.ones(3), intercept=0.0,
        normalized_lambda=1.0, raw_alpha=1.0, converged=True,
        iterations=None, dual_gap=None, residual=0.0, nonzero_count=3,
    )
    predictor = AEPredictor(autoencoder, ridge, False, "cpu")
    importance = native_model_importance(
        predictor, [f"f{index}" for index in range(127)],
        np.ones((16, 127)),
    )
    assert len(importance) == 127
    assert np.isfinite(list(importance.values())).all()


def test_hist_gbrt_native_importance_is_exact_split_gain() -> None:
    from sklearn.ensemble import HistGradientBoostingRegressor

    rng = np.random.default_rng(71)
    x = rng.normal(size=(800, 4))
    y = 3.0 * x[:, 2] + 0.2 * x[:, 0] + rng.normal(scale=0.05, size=len(x))
    model = HistGradientBoostingRegressor(
        max_iter=8, max_leaf_nodes=7, min_samples_leaf=10,
        early_stopping=False, random_state=17,
    ).fit(x, y)
    expected = np.zeros(4, dtype=np.float64)
    for iteration in model._predictors:
        for predictor in iteration:
            nodes = predictor.nodes
            internal = nodes["is_leaf"] == 0
            np.add.at(
                expected, nodes["feature_idx"][internal], nodes["gain"][internal],
            )
    observed = native_model_importance(model, [f"f{i}" for i in range(4)])
    np.testing.assert_array_equal(
        np.asarray(list(observed.values()), dtype=np.float64), expected,
    )
    assert int(np.argmax(expected)) == 2


def test_lofo_constant_prediction_day_is_explicit_zero_skill() -> None:
    dates = np.repeat(["d1", "d2"], 4)
    target = np.asarray([0.0, 1.0, 2.0, 3.0, 3.0, 2.0, 1.0, 0.0])
    score = np.asarray([1.0, 1.0, 1.0, 1.0, 3.0, 2.0, 1.0, 0.0])
    mean, constant_days = _mean_daily_rankic_lofo(score, target, dates)
    assert constant_days == 1
    assert mean == 0.5


def test_lofo_numerically_flat_day_uses_frozen_metric_boundary() -> None:
    dates = np.repeat(["d1", "d2"], 4)
    target = np.asarray([0.0, 1.0, 2.0, 3.0, 3.0, 2.0, 1.0, 0.0])
    score = np.asarray([
        1.0, 1.0 + 2e-13, 1.0 + 4e-13, 1.0 + 6e-13,
        3.0, 2.0, 1.0, 0.0,
    ])
    mean, constant_days = _mean_daily_rankic_lofo(score, target, dates)
    assert constant_days == 1
    assert mean == 0.5


def test_lofo_gram_submatrix_equals_direct_reduced_statistics() -> None:
    rng = np.random.default_rng(29)
    x = rng.normal(size=(500, 9))
    y = rng.normal(size=500)
    weight = rng.uniform(0.1, 2.0, size=500)
    keep = np.asarray([0, 2, 3, 6, 8])
    subset = _subset_sufficient_statistics(
        prepare_weighted_sufficient_statistics(x, y, weight), keep,
    )
    direct = prepare_weighted_sufficient_statistics(x[:, keep], y, weight)
    assert subset.total_weight == direct.total_weight
    assert subset.row_count == direct.row_count
    assert subset.feature_count == direct.feature_count
    assert subset.y_mean == direct.y_mean
    np.testing.assert_allclose(subset.x_mean, direct.x_mean, rtol=0, atol=1e-15)
    np.testing.assert_allclose(subset.gram, direct.gram, rtol=0, atol=1e-15)
    np.testing.assert_allclose(subset.rhs, direct.rhs, rtol=0, atol=1e-15)
    assert subset.y_quadratic == direct.y_quadratic


def test_formal_by_127_and_frozen_development_sign() -> None:
    p_values = {f"f{i:03d}": (i + 1) / 1000 for i in range(127)}
    result = benjamini_yekutieli(p_values)
    assert result["method"] == "Benjamini-Yekutieli" and result["bh_sensitivity_only"] is True
    assert development_sign(0.0) == 1 and development_sign(-0.01) == -1
    with pytest.raises(ContractError, match="127"):
        benjamini_yekutieli({"f": 0.01})


def test_attribution_lane_merge_restores_manifest_unit_order(tmp_path) -> None:
    lane_results = {}
    for lane, unit_id in (("cpu", "unit_b"), ("gpu", "unit_a")):
        root = tmp_path / lane
        root.mkdir()
        paths = {}
        for name in ("permutation", "native", "shap", "lofo"):
            path = root / f"{name}.parquet"
            pd.DataFrame({"unit_id": [unit_id], "value": [lane]}).to_parquet(
                path, index=False,
            )
            paths[f"{name}_path"] = str(path)
        lane_results[lane] = {
            **paths, "coverage": [{"unit_id": unit_id, "sample_rows": 1}],
        }
    manifest = {
        "units": [
            {"unit_id": "unit_a", "candidate": {"family": "xgboost"}},
            {"unit_id": "unit_b", "candidate": {"family": "raw_ridge"}},
        ],
        "factor_signs_path": "/frozen/factor_signs.json",
        "factor_signs_sha256": "a" * 64,
    }
    result = _merge_attribution_lanes(
        manifest, tmp_path / "merged", lane_results,
    )
    assert result["execution_lanes"]["overlapped"] is True
    assert [row["unit_id"] for row in result["coverage"]] == [
        "unit_a", "unit_b",
    ]
    for name in ("permutation", "native", "shap", "lofo"):
        assert pd.read_parquet(result[f"{name}_path"])["unit_id"].tolist() == [
            "unit_a", "unit_b",
        ]
    permutation = pd.read_parquet(result["permutation_path"])
    assert permutation["baseline_constant_prediction_day_count"].tolist() == [
        0, 0,
    ]
    assert permutation[
        "intervention_constant_prediction_day_count"
    ].tolist() == [0, 0]


def test_recovered_attribution_lane_requires_exact_manifest_and_hashes(
    tmp_path,
) -> None:
    from algobench.ml.artifacts import atomic_write_json, sha256_file
    from algobench.ml.data import atomic_write_parquet

    root = tmp_path / "lanes"
    lane_root = root / "gpu"
    lane_root.mkdir(parents=True)
    units = [
        {"unit_id": "u1", "candidate": {"family": "xgboost"}},
        {"unit_id": "u2", "candidate": {"family": "ae_ridge"}},
    ]
    manifest = {
        "units": units, "factor_signs_sha256": "signs",
        "execution_partition": "gpu",
    }
    atomic_write_json(root / "gpu.json", manifest)
    artifact_names = {
        "permutation": "PERMUTATION_ATTRIBUTION.parquet",
        "native": "NATIVE_IMPORTANCE.parquet",
        "shap": "SHAP_IMPORTANCE.parquet",
        "lofo": "LOFO_ATTRIBUTION.parquet",
    }
    hashes = {}
    for name, filename in artifact_names.items():
        unit_ids = ["u1", "u2"] if name in {"permutation", "native"} else []
        path = lane_root / filename
        atomic_write_parquet(pd.DataFrame({"unit_id": unit_ids}), path)
        hashes[name] = sha256_file(path)
    result = {
        "schema_version": "intraday_ml_attribution_result_v1",
        "status": "complete", "unit_count": 2,
        "coverage": [{"unit_id": "u1"}, {"unit_id": "u2"}],
        "factor_signs_sha256": "signs",
        "tree_shap_feature_perturbation": TREE_SHAP_FEATURE_PERTURBATION,
        "tree_shap_exact_additivity_check": True,
        **{f"{name}_sha256": value for name, value in hashes.items()},
    }
    atomic_write_json(lane_root / "DEVELOPMENT_RESULT.json", result)
    recovered = _load_recovered_attribution_lane(
        lane="gpu", lane_manifest=manifest, recovery_root=root,
    )
    assert recovered["unit_count"] == 2
    changed = {**manifest, "factor_signs_sha256": "different"}
    with pytest.raises(ContractError, match="manifest differs"):
        _load_recovered_attribution_lane(
            lane="gpu", lane_manifest=changed, recovery_root=root,
        )
