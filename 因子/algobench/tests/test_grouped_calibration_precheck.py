from pathlib import Path
import json

import numpy as np
import pandas as pd
import pytest

from algobench.grouped_calibration_precheck import (
    BucketBoundaryCache, assign_buckets, bucket_boundaries, crossfit_prediction, evaluation_metrics,
    hierarchical_centers, market_bucket_error, previous_dates, selected_dates,
    sha256, validate_panel, variance_decomposition)

ROOT = Path(__file__).resolve().parents[3]
import sys
sys.path.insert(0, str(ROOT / "scripts"))
from build_grouped_calibration_precheck_panel import daily_features, assemble_panel
from fetch_grouped_calibration_precheck_rqdata import normalize_response


def test_dates_contract_and_previous_trading_day(tmp_path):
    p = tmp_path / "dates.txt"
    p.write_text("2024-01-03\n2024-01-05\n")
    calendar = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]
    h = sha256(p)
    assert selected_dates(p, h, calendar, 2) == calendar[1::2]
    assert previous_dates(calendar[1::2], calendar) == {"2024-01-03": "2024-01-02", "2024-01-05": "2024-01-04"}
    for text, digest, count, frozen in [
        ("2024-01-03\n2024-01-04\n", h, 2, calendar),
        ("2024-01-03\n", None, 2, calendar),
        ("2024-01-05\n2024-01-03\n", None, 2, calendar),
        ("2024-01-03\n2024-01-03\n", None, 2, calendar),
        ("2024-01-03\n2024-01-05\n", None, 2, calendar[:-1]),
    ]:
        p.write_text(text)
        with pytest.raises(ValueError):
            selected_dates(p, digest or sha256(p), frozen, count)


def test_frozen_dates_have_200_days_in_archived_calendar():
    import yaml
    conf = yaml.safe_load((ROOT / "因子/algobench/configs/grouped_calibration_precheck_szse_v1.yaml").read_text(encoding="utf-8"))
    archive = json.loads((ROOT / conf["baseline"]).read_text(encoding="utf-8"))
    days = [row["date"] for row in archive["daily_values"]]
    assert len(days) == 601
    assert len(selected_dates(ROOT / conf["dates"]["path"], conf["dates"]["sha256"], days)) == 200


def test_full_period_dates_equal_all_601_archived_days():
    import yaml
    conf = yaml.safe_load((ROOT / "因子/algobench/configs/grouped_calibration_precheck_szse_601_v1.yaml").read_text(encoding="utf-8"))
    archive = json.loads((ROOT / conf["baseline"]).read_text(encoding="utf-8"))
    days = [row["date"] for row in archive["daily_values"]]
    selected = selected_dates(ROOT / conf["dates"]["path"], conf["dates"]["sha256"], days, conf["dates"]["count"])
    assert selected == days and len(selected) == 601
    assert selected[0] == "2024-01-02" and selected[-1] == "2026-06-30"


def test_foreground_ssh_preserves_server_paths_and_stdin_authorization(monkeypatch, capsys):
    import fetch_grouped_calibration_precheck_rqdata as fetch
    from types import SimpleNamespace
    captured = {}
    monkeypatch.setenv("RQDATAC_CONF", "test-stdin-only-value")
    monkeypatch.setattr(sys, "argv", ["fetch", "--ssh", "--run-root", "/home/wangly/results",
                                    "--calendar", "/home/wangly/calendar.parquet", "--days", "2025-04-02",
                                    "--pycache-prefix", "/tmp/wangly-test-pycache"])
    def run(argv, **kwargs):
        captured.update(argv=argv, **kwargs)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(fetch.subprocess, "run", run)
    assert fetch.main() == 0
    payload = json.loads(captured["input"])
    assert payload["conf"] == "test-stdin-only-value"
    assert payload["argv"][2] == "/home/wangly/results"
    assert payload["argv"][4] == "/home/wangly/calendar.parquet"
    assert "PYTHONPYCACHEPREFIX=/tmp/wangly-test-pycache" in captured["argv"][-1]
    assert "test-stdin-only-value" not in " ".join(captured["argv"])
    assert "test-stdin-only-value" not in capsys.readouterr().out


def test_exact_leave_one_matches_brute_force_with_changing_groups():
    rng = np.random.default_rng(31)
    rows = [{"date": day, "code": str(code), "group": rng.integers(0, 3), "median": rng.integers(1, 12)}
            for day in range(9) for code in range(7) if rng.random() > .2]
    rows.append({"date": 20, "code": "solo", "group": 99, "median": 2})
    f = pd.DataFrame(rows)
    centers, loo = hierarchical_centers(f)
    for row in loo.itertuples():
        other = f[(f.group == row.group) & (f.code != row.code)]
        brute = other.groupby("date")["median"].median().median()
        assert row.loo_center == pytest.approx(brute, nan_ok=True)
    assert centers.loc[centers.group == 99, "center"].iloc[0] == 2


def test_integer_ties_half_integer_and_v_condition():
    stocks, _ = evaluation_metrics(["a"] * 4 + ["b"] * 2,
                                   [1, 1.5, 2, 1.5, 2, 2], [1.5] * 4 + [2] * 2)
    assert stocks.v_i.tolist() == [0, 0]
    stocks, _ = evaluation_metrics(["a"] * 4, [1, 1, 1, 2], [1.5] * 4)
    assert stocks.v_i.iloc[0] == .25


def test_shared_leave_one_reuse_preserves_missing_and_sparse_group_results():
    from algobench.grouped_calibration_precheck import evaluate_scheme, shared_leave_one_centers
    f = pd.DataFrame({"date": [0, 0, 0, 1, 1, 2], "code": ["a", "b", "c", "a", "b", "c"],
                      "theta_events__median": [1., 2., 3., 2., np.nan, 4.],
                      "theta_events__positive_count": [10, 20, 30, 20, 0, 40]})
    groups = [0, 1, 1, -1, 1, 2]
    direct = evaluate_scheme(f, groups, "theta_events")
    reused = evaluate_scheme(f, groups, "theta_events", shared_leave_one_centers(f, "theta_events"))
    assert direct[0] == reused[0]
    for expected, actual in zip(direct[1:], reused[1:]):
        pd.testing.assert_frame_equal(expected, actual, check_exact=True)


def test_equal_boundary_lower_and_duplicate_edges_merge():
    edges = bucket_boundaries([1, 1, 1, 2, 2, 2], ["a"] * 3 + ["b"] * 3, 8)
    assert edges.tolist() == [1, 2]
    assert assign_buckets([1, 2, 3, np.nan], edges).tolist() == [0, 1, 2, -1]


def test_boundaries_equal_weight_each_stock_over_finite_feature_days():
    edges = bucket_boundaries([1, np.nan, np.nan, 2, 3, 4], ["a"] * 3 + ["b"] * 3, 2)
    assert edges.tolist() == [1]


def test_conditional_variance_preserves_physical_stock_weight():
    f = pd.DataFrame({"date": [0, 1, 0], "code": ["a", "a", "b"],
                      "stock_price": ["a:0", "a:1", "b:0"], "y": [0., 2., 4.]})
    result = variance_decomposition(f, "y", "stock_price")
    assert result[0]["total_variance"] == pytest.approx(2.75)
    assert result[1]["total_variance"] == pytest.approx(8 / 3)


@pytest.mark.parametrize("name", ["ret_1d", "label", "future_value", "rank_IC", "target", "returns"])
def test_panel_rejects_leaking_columns(name):
    with pytest.raises(ValueError, match="forbidden"):
        validate_panel(pd.DataFrame({"date": ["2024-01-03"], "code": ["000001"], name: [1]}))


def test_market_error_matches_all_601_day_archived_curves():
    evidence = ROOT / "reports/2026-10/2026-10-08-market-layer-precheck-evidence"
    market = pd.read_csv(evidence / "szse_market_daily.tsv", sep="\t", parse_dates=["date"]).sort_values("date").reset_index(drop=True)
    archive = json.loads((ROOT / "reports/2026-08/2026-08-31-旧因子时间尺度定标证据.json").read_text(encoding="utf-8"))
    centers = pd.DataFrame(archive["daily_values"])
    centers.date = pd.to_datetime(centers.date)
    for name, source in [("log_trades", "trades"), ("log_amount", "amount"), ("log_range", "med_range"), ("log_gap", "med_abs_gap")]:
        market[name + "_t1"] = np.log(market[source]).shift(1)
        market[name + "_mean5_t1"] = np.log(market[source]).rolling(5).mean().shift(1)
    f = centers.merge(market, on="date", validate="one_to_one")
    blocks = f.date.dt.to_period("Q").astype(str)
    expected = json.loads((evidence / "market_layer_precheck.json").read_text(encoding="utf-8"))
    for label, kernel in [("wall", "theta_wall_seconds"), ("seq", "theta_events")]:
        y = np.log(f[kernel + "__median"])
        f["proxy_" + label + "_t1"] = y.shift(1)
        for feature, curves in expected["kernels"][label]["bucket_error"].items():
            for cv, key in [(True, "leave_quarter_out"), (False, "in_sample")]:
                values = [round(market_bucket_error(f[feature], y, blocks, k, cv), 4) for k in expected["bucket_counts"]]
                assert values == curves[key]


def test_crossfit_stock_exclusion_and_sample_cap():
    f = pd.DataFrame([{"code": str(i), "x": float(i + j), "y": float(2 * (i + j) + 1)} for i in range(10) for j in range(3)])
    preds, coef, fits = crossfit_prediction(f, "y", ["x"], max_train=15)
    np.testing.assert_allclose(preds["0"], f.y, atol=1e-8)
    assert all(row["train_used"] <= 15 and row["train_stocks"] <= 8 for row in fits if row["fold"] >= 0)
    assert all(row["coefficient"] == pytest.approx(2) for row in coef if row["feature"] == "x")


def test_prediction_uses_features_even_when_l2_center_is_missing():
    f = pd.DataFrame([{"code": str(i), "x": float(i + j), "y": float(2 * (i + j) + 1)} for i in range(10) for j in range(3)])
    f.loc[f.code == "0", "y"] = np.nan
    preds, _, fits = crossfit_prediction(f, "y", ["x"], max_train=15)
    np.testing.assert_allclose(preds["0"], 2 * f.x + 1, atol=1e-8)
    assert sum(row["test_stocks"] for row in fits if row["fold"] >= 0) == 10
    f.loc[0, "x"] = np.nan
    preds, _, _ = crossfit_prediction(f, "y", ["x"])
    assert np.isnan(preds.loc[0, "0"])


def test_parallel_fits_preserve_sampling_and_predictions(monkeypatch):
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "1")
    f = pd.DataFrame([{"code": str(i), "x": float(i + j), "y": float(2 * (i + j) + 1)} for i in range(10) for j in range(3)])
    serial = crossfit_prediction(f, "y", ["x"], alphas=[0, .001], max_train=15)
    parallel = crossfit_prediction(f, "y", ["x"], alphas=[0, .001], max_train=15, workers=2)
    pd.testing.assert_frame_equal(serial[0], parallel[0], atol=1e-9, rtol=0)
    pd.testing.assert_frame_equal(pd.DataFrame(serial[1]), pd.DataFrame(parallel[1]), atol=1e-9, rtol=0)
    pd.testing.assert_frame_equal(pd.DataFrame(serial[2]).drop(columns="seconds"),
                                  pd.DataFrame(parallel[2]).drop(columns="seconds"), atol=1e-9, rtol=0)


@pytest.mark.parametrize("mode", ["equal_frequency", "prediction_equal_width"])
def test_cached_boundaries_preserve_ties_missing_and_stock_weights(mode):
    x = np.array([0., 0., 1., 2., 2., np.nan, np.inf, 5., 8.])
    codes = np.array(["a", "a", "a", "b", "b", "b", "b", "c", "c"])
    cache = BucketBoundaryCache(x, codes)
    for k in [1, 2, 3, 4, 6, 8, 10, 12]:
        np.testing.assert_array_equal(cache.boundaries(k, mode), bucket_boundaries(x, codes, k, mode))
    empty = BucketBoundaryCache([np.nan], ["a"])
    np.testing.assert_array_equal(empty.boundaries(2, mode), [])


def test_cached_cell_tables_preserve_missing_market_and_single_bin_evaluation(monkeypatch):
    from run_grouped_calibration_precheck_analysis import cell_analysis
    from algobench.grouped_calibration_precheck import KERNELS
    f = pd.DataFrame([{"date": day, "code": str(i), "log_prev_close": float(i), "market": float(j)}
                      for j, day in enumerate(["2024-12-30", "2025-04-02"]) for i in range(9)])
    for kernel in KERNELS:
        f[kernel + "__median"] = 1 + np.arange(len(f)) % 7
        f[kernel + "__positive_count"] = 20
        f["pred_" + kernel + "__slim"] = f.log_prev_close / 2
    f["log_trades_t1"] = f.market
    f["market_missing"] = f.market.where(f.date == "2024-12-30")
    conf = {"cell_stock_k": [2, 3], "cell_market_k": [1, 2], "market_features": ["market", "market_missing"],
            "scheme_registry": {key: ["log_prev_close", "pred_slim"]
                                for key in ["activity", "quantity", "price", "marketability"]}}
    monkeypatch.setenv("SIRUI_PRECHECK_ANALYSIS_WORKERS", "1")
    monkeypatch.setenv("SIRUI_PRECHECK_CACHE", "0")
    baseline = cell_analysis(f, conf)
    monkeypatch.setenv("SIRUI_PRECHECK_CACHE", "1")
    cached = cell_analysis(f, conf)
    for name in baseline:
        pd.testing.assert_frame_equal(cached[name], baseline[name], check_exact=True)


def test_ipm_crossfit_preserves_predictions_sample_and_penalty_scores():
    rng = np.random.default_rng(20261009)
    f = pd.DataFrame([{"code": str(i), "x": rng.normal(), "z": rng.normal()}
                      for i in range(20) for _ in range(12)])
    f["y"] = .3 * f.x - .2 * f.z + np.round(rng.normal(size=len(f)), 1)
    baseline = crossfit_prediction(f, "y", ["x", "z"], alphas=[0, .001, .01], max_train=100)
    optimized = crossfit_prediction(f, "y", ["x", "z"], alphas=[0, .001, .01], max_train=100, solver="highs-ipm")
    pd.testing.assert_frame_equal(baseline[0], optimized[0], atol=1e-8, rtol=0)
    pd.testing.assert_frame_equal(pd.DataFrame(baseline[1]), pd.DataFrame(optimized[1]), atol=1e-8, rtol=0)
    pd.testing.assert_frame_equal(pd.DataFrame(baseline[2]).drop(columns="seconds"),
                                  pd.DataFrame(optimized[2]).drop(columns="seconds"), atol=1e-8, rtol=0)


def test_parallel_stock_and_cell_tables_preserve_registered_order(monkeypatch):
    from run_grouped_calibration_precheck_analysis import analyze_stock, cell_analysis
    from algobench.grouped_calibration_precheck import KERNELS
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "1")
    f = pd.DataFrame([{"date": day, "code": str(i), "log_prev_close": float(i), "market": float(j)}
                      for j, day in enumerate(["2024-12-30", "2025-04-02"]) for i in range(9)])
    for k in KERNELS:
        f[k + "__median"] = 1 + (np.arange(len(f)) % 7)
        f[k + "__positive_count"] = 20
        f["pred_" + k + "__slim"] = f.log_prev_close / 2
    f["log_trades_t1"] = f.market
    conf = {"stock_k": [1, 2], "cell_stock_k": [2], "cell_market_k": [1, 2], "market_features": ["market"],
            "scheme_registry": {key: ["log_prev_close", "pred_slim"] for key in ["activity", "quantity", "price", "marketability"]}}
    ordinal = {"2024-12-30": 0, "2025-04-02": 1}
    monkeypatch.setenv("SIRUI_PRECHECK_ANALYSIS_WORKERS", "1")
    serial = {**analyze_stock(f, conf, ordinal), **cell_analysis(f, conf)}
    monkeypatch.setenv("SIRUI_PRECHECK_ANALYSIS_WORKERS", "2")
    parallel = {**analyze_stock(f, conf, ordinal), **cell_analysis(f, conf)}
    for name in serial:
        pd.testing.assert_frame_equal(serial[name], parallel[name], check_exact=True)


def test_variance_records_covariance_remainder():
    f = pd.DataFrame({"date": [0, 0, 1, 1], "code": ["a", "b", "a", "b"], "y": [0, 2, 1, 3]})
    for row in variance_decomposition(f, "y"):
        assert row["date_effect_share"] + row["stock_effect_share"] + row["residual_share"] + row["covariance_remainder_share"] == pytest.approx(1)


def test_daily_features_use_calendar_window_and_t1_not_current_day():
    dates = pd.bdate_range("2024-01-01", periods=31).strftime("%Y-%m-%d").tolist()
    bars = pd.DataFrame({"date": dates, "code": "000001", "prev_close": 10., "num_trades": np.arange(1, 32),
                         "total_turnover": 100., "high": 12., "low": 9., "volume": 10000.})
    bars.loc[30, "num_trades"] = 1e9
    f = daily_features(bars, dates[-1:], dates)
    assert f.log_trades_20d.iloc[0] == pytest.approx(np.log(np.arange(11, 31)).mean())
    sparse = bars.drop(index=list(range(11, 27)))
    assert np.isnan(daily_features(sparse, dates[-1:], dates).log_trades_20d.iloc[0])


def test_ricequant_date_validation_and_matrix_normalization():
    raw = pd.DataFrame({"000001.XSHE": [.2]}, index=pd.DatetimeIndex(["2024-01-02"], name="date"))
    got = normalize_response(raw, "get_specific_risk", "2024-01-02")
    assert got.to_dict("records") == [{"rq_date": "2024-01-02", "code": "000001", "specific_risk": .2}]
    with pytest.raises(ValueError, match="different"):
        normalize_response(raw, "get_specific_risk", "2024-01-03")


def test_panel_join_preserves_pool_missing_exposure_and_counts():
    from algobench.grouped_calibration_precheck import KERNELS
    l2 = pd.DataFrame({"date": ["2024-01-03"] * 2, "code": ["000001", "300001"], "candidate_edge_count": 10})
    for k in KERNELS:
        l2[k + "__median"] = 1.5
        for name, number in [("positive_count", 5), ("zero_count", 3), ("missing_count", 2)]:
            l2[k + "__" + name] = number
    features = l2[["date", "code"]].assign(log_prev_close=np.log(10))
    rq = pd.DataFrame({"rq_date": ["2024-01-02"], "code": ["000001"], "specific_risk": [.2], "raw_beta": [1.1]})
    inst = pd.DataFrame({"code": ["000001", "300001"], "board_type": ["MainBoard", "GEM"]})
    panel = assemble_panel(l2, features, pd.DataFrame({"date": ["2024-01-03"]}), rq, inst, {"2024-01-03": "2024-01-02"})
    assert len(panel) == 2 and np.isnan(panel.log_specific_risk.iloc[1])
    assert panel.log_tick_move.iloc[0] == pytest.approx(np.log(200))
    l2.loc[0, "theta_events__positive_count"] = 6
    with pytest.raises(ValueError, match="conservation"):
        assemble_panel(l2, features, pd.DataFrame({"date": ["2024-01-03"]}), rq, inst, {"2024-01-03": "2024-01-02"})


def test_analysis_canary_emits_all_diagnostic_tables(tmp_path):
    import yaml
    from algobench.grouped_calibration_precheck import KERNELS
    from run_grouped_calibration_precheck_analysis import run_analysis
    from fetch_grouped_calibration_precheck_rqdata import STYLES
    conf = yaml.safe_load((ROOT / "因子/algobench/configs/grouped_calibration_precheck_szse_v1.yaml").read_text(encoding="utf-8"))
    conf["stock_k"] = [1, 2]
    conf["market_k"] = [1, 2]
    conf["cell_stock_k"] = [2]
    conf["cell_market_k"] = [1, 2]
    conf["regression"]["full_alphas"] = [0, .01]
    rng = np.random.default_rng(43)
    f = pd.DataFrame([{"date": d, "code": f"{i:06d}", "candidate_edge_count": 100, "board": "GEM" if i % 2 else "MainBoard",
                       "rq_industry": "A" if i % 2 else "B", "log_prev_close": float(np.log(2 + i))}
                      for d in ["2024-12-30", "2025-04-02"] for i in range(10)])
    features = ["log_specific_risk", "raw_beta", "log_tick_move", "log_price_above_5", "log_lots_per_trade_20d"]
    features += ["rq_" + s for s in STYLES] + conf["market_features"]
    features += sum([conf["regression"][key] for key in ["slim_activity", "slim_price", "slim_qty", "daily_activity"]], [])
    for name in dict.fromkeys(features):
        if name not in f:
            f[name] = rng.uniform(.1, 1, len(f))
    for name in conf["market_features"]:
        f[name] = f.date.map({"2024-12-30": .2, "2025-04-02": .4})
    for kernel in KERNELS:
        f[kernel + "__median"] = rng.uniform(.1, 2, len(f))
        f["y_" + kernel] = np.log(f[kernel + "__median"])
        for name, n in [("positive_count", 70), ("zero_count", 20), ("missing_count", 10)]:
            f[kernel + "__" + name] = n
    result = run_analysis(f, conf, tmp_path, "a" * 40, canary=True)
    assert result["status"] == "canary_complete"
    assert result["date_count"] == 2 and result["baseline_consistency"]["compared_dates"] == 2
    required = ["stock_curves", "group_support", "stock_errors", "boundaries", "annual_centers", "coefficients", "coefficient_stability",
                "prediction_fits", "prediction_scores", "predictions", "distributions", "variance", "mechanism_correlations", "mechanism_bins",
                "quantity_atoms", "price_slopes", "daily_centers", "market_correlations", "market_curves", "cell_support", "cell_errors"]
    for name in required:
        assert (tmp_path / "tables" / (name + ".parquet")).is_file()
        assert (tmp_path / "tables" / (name + ".csv")).is_file()
    assert len(list((tmp_path / "plots").glob("*.png"))) == 9
    assert all(c in result for c in ["revision", "checks", "input_coverage", "defaults", "performance"])


def test_full_industry_models_keep_the_coefficient_solver(monkeypatch):
    import run_grouped_calibration_precheck_analysis as analysis
    monkeypatch.setenv("SIRUI_PRECHECK_FIT_SOLVER", "highs-ipm")
    frame = pd.DataFrame({"date": ["2024-12-30"], "code": ["000001"], "industry__A": [1.]})
    conf = {"seed": 43, "regression": {"full_alphas": [0, .001, .01, .1], "max_train": 20000, "folds": 5,
                                       "slim_activity": ["a"], "daily_activity": ["d"],
                                       "slim_price": ["p"], "slim_qty": ["q"]}}
    calls = []

    def fitted(f, outcome, features, alphas, *args, solver, **kwargs):
        calls.append((features, solver))
        return {str(alpha): np.array([0.]) for alpha in alphas}, [], [
            {"fold": -1, "alpha": alpha, "oof_fit": 0.} for alpha in alphas]

    monkeypatch.setattr(analysis, "crossfit_prediction", fitted)
    analysis.fit_predictions(frame, conf)
    full = [(features, solver) for features, solver in calls if "industry__A" in features]
    assert len(full) == 4 and all(solver == "highs" for _, solver in full)
    assert all(solver == "highs-ipm" for features, solver in calls if "industry__A" not in features)


def test_analysis_requires_all_preconditions_and_rejects_invalid_counts():
    from algobench.grouped_calibration_precheck import KERNELS, validate_l2_counts, validate_analysis_acceptance
    complete = dict(l2_complete=True, timing_gate=True, counts_conserved=True, rq_dates_verified=True)
    validate_analysis_acceptance(complete)
    for key in complete:
        with pytest.raises(ValueError, match="preconditions"):
            validate_analysis_acceptance({**complete, key: False})
    f = pd.DataFrame({"candidate_edge_count": [10]})
    for k in KERNELS:
        for name, n in [("positive_count", 5), ("zero_count", 3), ("missing_count", 2)]:
            f[k + "__" + name] = n
    validate_l2_counts(f)
    for value in [np.nan, -1, .5, 11]:
        bad = f.copy(); bad["theta_qty__positive_count"] = value
        with pytest.raises(ValueError):
            validate_l2_counts(bad)


def test_l2_phase_gate_and_progress_preserve_previous_day(tmp_path):
    from run_grouped_calibration_precheck_l2 import phase_dates, execute_days
    dates = ["2024-01-03", "2024-12-30", "2025-04-02"]
    assert phase_dates("normal", dates) == ["2025-04-02"]
    with pytest.raises(ValueError, match="ordinary"):
        phase_dates("extreme", dates)
    with pytest.raises(ValueError, match="all canary"):
        phase_dates("remaining", dates, {"normal_passed": True})
    gate = {name: True for name in ["normal_passed", "extreme_passed", "l2_extrapolation_passed", "rq_extrapolation_passed", "analysis_extrapolation_passed", "canary_correctness_passed"]}
    assert phase_dates("remaining", dates, gate) == ["2024-01-03"]
    (tmp_path / "l2/completed_dates").mkdir(parents=True)
    (tmp_path / "performance").mkdir()
    def fake(day):
        (tmp_path / "l2/completed_dates" / f"date={day}.json").write_text(json.dumps({"status": "complete", "revision": "a" * 40}))
        (tmp_path / "l2/progress.json").write_text(json.dumps({"end_to_end_wall_seconds": 1, "stage_wall_seconds": {}, "stage_cpu_seconds": {}, "workload": {}}))
        return 0
    execute_days([dates[0]], fake, tmp_path, "a" * 40, {"parser_threads": 8})
    result = execute_days([dates[1]], fake, tmp_path, "a" * 40, {"parser_threads": 8})
    assert [row["date"] for row in result["days"]] == dates[:2]
    assert json.loads((tmp_path / "progress.json").read_text())["completed_date_count"] == 2
    with pytest.raises(ValueError, match="drift"):
        execute_days([dates[2]], fake, tmp_path, "b" * 40, {"parser_threads": 8})
