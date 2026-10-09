from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from algobench.grouped_calibration_precheck import assign_buckets, bucket_boundaries, hierarchical_centers
from algobench.grouped_kernel_calibration import (
    fit_full_model, kernel_buckets, level_centers, load_config, market_boundaries,
    predict, resolve_parameters, tracking_error,
)

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "因子/algobench/configs/grouped_kernel_calibration_szse_v1.yaml"


@pytest.fixture
def config():
    return load_config(CONFIG, ROOT)


def test_raw_scale_predictions_match_standardized_fit_and_missing_target(config):
    rng = np.random.default_rng(17)
    x = rng.normal(size=(50, 4))
    rule = config["models"]["activity_slim"]
    f = pd.DataFrame(x, columns=rule["features"])
    f["code"] = np.repeat(["000001", "000002", "000003", "000004", "000005"], 10)
    f[rule["target"]] = .7 + x @ [1., -.3, .1, .9] + rng.normal(size=50) * .1
    f.loc[0, rule["target"]] = np.nan
    f.loc[1, rule["features"][0]] = np.nan
    model = fit_full_model(f, rule, config["models"]["fit"])
    expected = model["standardized_intercept"] + ((x - model["train_mean"]) / model["train_std"]) @ model["standardized_coefficients"]
    actual = predict(f, model)
    np.testing.assert_allclose(actual[np.isfinite(actual)], expected[np.isfinite(actual)], atol=1e-9, rtol=0)
    assert np.isfinite(actual[0]) and np.isnan(actual[1])
    assert model["train_stock_days"] == 48


@pytest.mark.parametrize("mode,k", [("equal_frequency", 3), ("equal_frequency", 6), ("prediction_equal_width", 12)])
def test_boundaries_and_assignment_match_precheck_including_missing_target(config, mode, k):
    config["kernels"]["theta_qty"]["stock_layer"].update(mode=mode, k=k)
    f = pd.DataFrame({"code": ["a"] * 7 + ["b"] * 4,
                      "log_lots_per_trade_20d": [0, 0, 1, 1, 2, 2, np.nan, 0, 1, 2, 2],
                      "theta_qty__median": [np.nan] * 11})
    sb, mb, boundary = kernel_buckets(f, "theta_qty", config, {}, {})
    edges = bucket_boundaries(f.log_lots_per_trade_20d, f.code, k, mode)
    np.testing.assert_array_equal(boundary["stock_edges"], edges)
    np.testing.assert_array_equal(sb, assign_buckets(f.log_lots_per_trade_20d, edges))
    assert np.all(mb == 0)
    assert assign_buckets(edges, edges).tolist() == list(range(len(edges)))


def test_duplicate_boundaries_merge(config):
    f = pd.DataFrame({"code": ["a", "b", "a"], "log_lots_per_trade_20d": [2, 2, 2]})
    sb, _, boundary = kernel_buckets(f, "theta_qty", config, {}, {})
    assert boundary["stock_edges"] == [2.] and boundary["stock_actual_k"] == 2
    assert sb.tolist() == [0, 0, 0]


def test_market_edges_are_day_equal_and_nested(config):
    f = pd.DataFrame({"date": ["2024-01-02"] * 30 + ["2024-01-03", "2024-01-04", "2024-01-05"],
                      "log_trades_t1": [1.] * 30 + [2., 3., 4.]})
    edges = market_boundaries(f, config)
    assert edges[2].tolist() == [2.] and edges[4].tolist() == [1., 2., 3.]
    assert edges[2][0] == edges[4][1]
    f.loc[0, "log_trades_t1"] = 9.
    with pytest.raises(ValueError, match="one value"):
        market_boundaries(f, config)


def fallback_cells():
    return pd.DataFrame([
        ("cell", 0, 0, 1.), ("cell", 0, 1, np.nan), ("cell", 1, 0, np.nan), ("cell", 1, 1, 4.),
        ("stock_only", 0, -1, 2.), ("stock_only", 1, -1, np.nan),
        ("market_only", -1, 0, 3.), ("market_only", -1, 1, np.nan),
        ("shared", -1, -1, 5.),
    ], columns=["level", "stock_bucket", "market_bucket", "m"])


def test_four_level_fallback_and_conservation(config):
    resolved = resolve_parameters([0, -1, 0, -1, 1, 0, 1], [0, 0, -1, -1, 0, 1, -1],
                                  fallback_cells(), config["fallback"])
    assert resolved.level.tolist() == ["cell", "market_only", "stock_only", "shared", "market_only", "shared", "shared"]
    assert resolved.m.tolist() == [1., 3., 2., 5., 3., 5., 5.]
    assert resolved.reason.tolist() == ["cell", "missing_stock_feature", "missing_market_feature", "missing_both", "empty_cell", "empty_cell", "empty_stock_only"]
    assert resolved.groupby("level").size().sum() == 7
    np.testing.assert_allclose(resolved.theta, resolved.m / np.log(2))


def test_no_market_layer_missing_stock_uses_shared(config):
    result = resolve_parameters([-1], [0], fallback_cells(), config["fallback"], has_market_layer=False)
    assert result.level.tolist() == ["shared"] and result.m.tolist() == [5.]


def test_hierarchical_half_integer_centers_and_annual_support():
    f = pd.DataFrame({"date": ["2024-01-02", "2024-01-02", "2025-01-02", "2025-01-02"],
                      "code": ["a", "b", "a", "b"], "theta_events__median": [1., 2., 3., 4.],
                      "theta_events__positive_count": [2, 3, 4, 5]})
    cells = level_centers(f, "theta_events", [0] * 4, [0] * 4, 2, 1)
    shared = cells[cells.level == "shared"].iloc[0]
    assert shared.m == 2.5 and shared.center_2024 == 1.5 and shared.center_2025 == 3.5
    assert shared.positive_pairs == 14 and shared.stock_days == 4 and shared.days == 2
    assert shared.stocks_per_day_median == 2 and shared.stocks_per_day_min == 2
    assert cells[(cells.level == "cell") & (cells.stock_bucket == 1)].iloc[0].days == 0
    expected, _ = hierarchical_centers(f.rename(columns={"theta_events__median": "median"}).assign(group=0), leave_one=False)
    assert shared.m == expected.center.iloc[0]


def test_tracking_error_averages_days_then_equal_stocks():
    result = tracking_error(["a", "a", "b", "b"], [1., 1., np.exp(3), 0.], [1., np.exp(2), 1., 1.])
    assert result["stock_equal_mean_abs_log_error"] == pytest.approx(2.)
    assert result["positive_stock_days"] == 3 and result["stocks"] == 2


def test_configuration_hash_contract(tmp_path):
    with pytest.raises(ValueError, match="configuration hash"):
        load_config(CONFIG, ROOT, "0" * 64)
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    for field in ["dates", "precheck_config"]:
        changed = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
        changed["input"][field]["sha256"] = "0" * 64
        path = tmp_path / "bad.yaml"
        path.write_text(yaml.safe_dump(changed), encoding="utf-8")
        with pytest.raises(ValueError, match=field + " hash"):
            load_config(path, ROOT)
    assert config["models"]["fit"]["subsample"] == "none"
