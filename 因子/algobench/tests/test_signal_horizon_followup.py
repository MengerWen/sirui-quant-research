import math
import json

import numpy as np
import pandas as pd
import pytest

from algobench.signal_horizon import EXIT_TIMES, GROUP_TIMES, evaluate_day, summarize_daily
from algobench.signal_horizon_followup import (HALVES, check_k6, independent_k5, n2_tables,
    neutralize_day, percentile_rank, score_variants, summarize_variants)


def sample(day="2025-10-09", n=60):
    rng = np.random.default_rng(12)
    codes = [f"000{i:03}" if i % 2 else f"300{i:03}" for i in range(n)]
    panel = pd.DataFrame(dict(date=day, code=codes, score=rng.normal(size=n), rank_base=True,
                              entry_valid=True, no_long=False, no_short=False))
    features = pd.DataFrame(dict(date=day, code=codes, previous_cap=rng.uniform(1, 20, n),
        previous_return=rng.normal(size=n), opening_gap=rng.normal(size=n),
        opening_turnover=rng.uniform(1, 2, n), adv20=20.))
    prices = panel[["date", "code"]].assign(entry_price=10.)
    returns = .0001 * np.arange(n) - .002
    for h in EXIT_TIMES:
        prices[f"price_{h}"] = 10 * (1 + returns)
        prices[f"fallback_{h}"] = False
    _, _, priced = evaluate_day(panel, prices, exits=("10:05",), quantiles=(.2,))
    return panel, features, prices, priced


def test_percentile_rank_average_ties_and_centering():
    assert percentile_rank([10, 20, 20, 40]).tolist() == [.25 - .5, .625 - .5, .625 - .5, 1 - .5]
    assert percentile_rank([4, 4, 4]).tolist() == pytest.approx([1 / 6] * 3)
    with pytest.raises(ValueError, match="finite"):
        percentile_rank([1, np.nan])


def test_intercept_ols_fitted_plus_residual_and_orthogonality():
    _, features, _, priced = sample()
    scored, x, beta, diag = neutralize_day(priced, features)
    y = percentile_rank(scored["score"])
    assert x.columns.tolist() == ["intercept", "previous_cap", "previous_return", "opening_gap", "opening_fraction", "growth_board"]
    assert x.to_numpy().T @ scored["residual"].to_numpy() == pytest.approx(np.zeros(6), abs=1e-13)
    assert scored["residual"].mean() == pytest.approx(0, abs=1e-15)
    assert (scored["fitted"] + scored["residual"]).to_numpy() == pytest.approx(y)
    assert scored["fitted"].to_numpy() == pytest.approx(x.to_numpy() @ beta)
    assert 0 < diag["r2"] < 1
    assert independent_k5(scored, x, beta)["passed"]


def test_missing_features_removed_before_ranking_and_all_variants_share_pool():
    _, features, _, priced = sample()
    features.loc[0, "previous_return"] = np.nan
    features.loc[1, "adv20"] = 0
    features.loc[2, "opening_gap"] = np.inf
    scored, _, _, diag = neutralize_day(priced, features)
    assert diag["missing_features"] == 3
    assert diag["N"] == 57
    assert not set(features["code"].iloc[:3]) & set(scored["code"])
    daily = score_variants(scored, exits=("09:45", "10:05"), quantiles=(.05, .1, .2))
    assert daily["N"].eq(57).all()
    assert set(daily["scoring"]) == {"original", "residual", "fitted"}
    for h in ("09:45", "10:05"):
        for q in (.05, .1, .2):
            rows = daily.loc[daily["exit"].eq(h) & daily["q"].eq(q)]
            assert rows["selected_each"].eq(math.ceil(q * 57)).all()
    assert set(summarize_variants(daily)["metric"]) == {"L", "S", "A", "IC"}


def test_industry_complete_cases_and_fixed_reference_dummy():
    _, features, _, priced = sample()
    industries = priced[["date", "code"]].copy()
    industries["industry"] = ["A", "B", "C"] * 20
    industries.loc[0, "industry"] = None
    scored, x, beta, diag = neutralize_day(priced, features, industries=industries, categories=("A", "B", "C"))
    assert diag["N"] == 59
    assert x.columns.tolist()[-2:] == ["industry_B", "industry_C"]
    assert independent_k5(scored, x, beta)["passed"]
    with pytest.raises(ValueError, match="categories"):
        neutralize_day(priced, features, industries=industries, categories=("A",))


def test_each_day_has_separate_regression_and_exact_linear_rank_reconstruction():
    _, features, _, priced = sample()
    cap = features.set_index("code")["previous_cap"]
    priced["score"] = priced["code"].map(cap)
    scored, _, beta, diag = neutralize_day(priced, features)
    assert diag["r2"] == pytest.approx(1)
    assert beta[1] == pytest.approx(1)
    assert beta[0] == pytest.approx(0, abs=1e-14)
    assert np.max(np.abs(scored["residual"])) < 1e-14
    with pytest.raises(ValueError, match="one trading date"):
        neutralize_day(pd.concat([priced, priced.assign(date="2025-10-10")]), features)


def test_half_summary_t_values_and_full_period_m1_thresholds():
    stock_rows, day_rows, states = [], [], []
    for i, day in enumerate(("2025-10-09", "2026-02-27", "2026-03-02", "2026-06-30")):
        panel, _, prices, _ = sample(day)
        metrics, _, _ = evaluate_day(panel, prices, exits=GROUP_TIMES, quantiles=(.1, .2))
        # M1 全期档位固定；两个半期都保留组1、组3，而不各自重分档。
        states.append(dict(date=day, M1_group=1 if i % 2 == 0 else 3))
        day_rows.append(metrics)
        for group in ("1", "2", "3"):
            stock_rows.append(metrics.assign(grouping="C1", group=group,
                                             A=(i + 1 + int(group)) * .0001))
        stock_rows.append(metrics.assign(grouping="C2", group="growth", A=0.))
        stock_rows.append(metrics.assign(grouping="C2", group="main", A=.0001 if i < 2 else -.0002))
    stock, daily, state = pd.concat(stock_rows), pd.concat(day_rows), pd.DataFrame(states)
    summary, differences = n2_tables(stock, daily, state)
    cell = summary.loc[summary["period"].eq(HALVES[0]) & summary["grouping"].eq("C1") &
        summary["group"].eq("1") & summary["exit"].eq("09:45") & summary["q"].eq(.2) & summary["metric"].eq("A")].iloc[0]
    assert cell["mean"] == pytest.approx(2.5)
    assert cell["std"] == pytest.approx(np.std([2, 3], ddof=1))
    assert cell["t"] == pytest.approx(5)
    assert cell["days"] == 2
    assert summary.loc[summary["grouping"].eq("M1"), "group"].unique().tolist() == ["1", "3"]
    assert differences.loc[differences["grouping"].eq("C1"), "sign_relation"].eq("same").all()
    assert differences.loc[differences["grouping"].eq("C2"), "sign_relation"].eq("different").all()
    assert differences.loc[differences["grouping"].eq("C1"), "half1_difference_bp"].to_numpy() == pytest.approx(np.full(8, 2.))
    stock_summary = summarize_daily(stock, keys=("grouping", "group", "exit", "minutes", "q"))
    m1 = summary.loc[summary["period"].eq("full") & summary["grouping"].eq("M1")].rename(columns={"grouping": "state"})
    assert check_k6(summary, stock_summary, m1)["passed"]
    stock_summary.loc[0, "mean"] += 1
    assert not check_k6(summary, stock_summary, m1)["passed"]


def test_synthetic_n1_run_persists_all_exits_summaries_and_three_day_check(tmp_path, monkeypatch):
    from algobench import signal_horizon_followup as followup
    root, source, output = (tmp_path / name for name in ("root", "source", "output"))
    for path in (root / "reference/price_reference", root / "reference/circulating_market_cap",
                 root / "stocks", source / "exit_prices"):
        path.mkdir(parents=True)
    days = ["2025-10-09", "2026-02-27", "2026-06-30"]
    panels, features = [], []
    for day in days:
        panel, feature, prices, _ = sample(day)
        panels.append(panel)
        features.append(feature.drop(columns="opening_turnover"))
        prices.to_parquet(source / "exit_prices" / f"{day}.parquet", index=False)
        bars = pd.DataFrame([dict(rq_code=r.code + ".XSHE", timestamp=pd.Timestamp(day + " " + clock),
            volume=100., total_turnover=r.opening_turnover / 5, open=10., close=10.)
            for r in feature.itertuples() for clock in ("09:31", "09:32", "09:33", "09:34", "09:35")])
        bars.to_parquet(root / "stocks" / f"{day}.parquet", index=False)
    pd.DataFrame(dict(dummy=[1])).to_parquet(root / "reference/price_reference/one.parquet")
    pd.DataFrame(dict(dummy=[1])).to_parquet(root / "reference/circulating_market_cap/one.parquet")
    (root / "reference_calendar.json").write_text(json.dumps(days))
    (source / "analysis.json").write_text(json.dumps(dict(dataset_manifest_sha256="manifest")))
    monkeypatch.setattr(followup, "_checked_identity", lambda **kwargs: (pd.concat(panels),
        dict(signal_sha256="signal", dataset_manifest_sha256="manifest")))
    monkeypatch.setattr(followup, "stock_daily_features", lambda *args: pd.concat(features))
    result = followup.run_n1(signal=tmp_path / "signal", root=root, source=source, output=output,
                             revision="a" * 40, variant="n1a")
    assert result["days"] == 3 and result["K5_passed"]
    assert result["N1_stock_days"] == 180
    daily = pd.read_parquet(output / "n1a-daily.parquet")
    assert len(daily) == 3 * 16 * 3 * 3
    assert set(daily["exit"]) == set(EXIT_TIMES)
    assert json.loads((output / "n1a-k5.json").read_text())["passed"]
    summary = pd.read_csv(output / "n1a-summary.csv")
    assert summary["days"].eq(3).all()
