import numpy as np
import pandas as pd
import pytest
from scipy.stats import pearsonr, spearmanr, rankdata

from algobench.formal_style_evaluation import PREV_STYLE_COLUMNS, daily_style_ics, load_style_controls


def test_daily_partial_ics_match_independent_single_control_formula():
    rng = np.random.default_rng(91011)
    x = np.arange(80) / 80
    noise = rng.normal(size=80)
    frame = pd.DataFrame(dict(date="2026-04-22", code=[f"{i:06d}" for i in range(80)],
        value=4*x+noise, price_d1_0935_last_raw=np.exp(x), window_order_messages=np.exp(x),
        **{name: x for name in PREV_STYLE_COLUMNS}, **{"return": 3*x+.2*noise+rng.normal(size=80)}))
    frame.loc[0, "value"] = np.nan
    actual, coverage = daily_style_ics(frame)
    usable = frame.iloc[1:]
    a, b, c = usable.value, usable["return"], rankdata(x[1:])
    for name, corr in (("rank_ic", spearmanr), ("pearson_ic", pearsonr)):
        ab, ac, bc = corr(a, b).statistic, corr(a, c).statistic, corr(b, c).statistic
        expected = (ab-ac*bc)/np.sqrt((1-ac**2)*(1-bc**2))
        assert actual.iloc[0][name] == pytest.approx(expected, abs=1e-12)
    assert actual.n.tolist() == [79]
    assert actual.design_rank.tolist() == [1]
    assert coverage.observed_count.eq(79).all()


def test_style_lags_exclude_missing_preceding_stock_day(tmp_path):
    bars = pd.DataFrame(dict(order_book_id=["000001.XSHE"]*3+["000002.XSHE"]*2,
        date=["2023-12-29", "2024-01-02", "2024-01-03", "2023-12-29", "2024-01-03"],
        close=[10.,20.,9999.,10.,9999.], total_turnover=[1.,2.,9999.,1.,9999.],
        volume=[10.,20.,9999.,10.,9999.], num_trades=[1.,2.,9999.,1.,9999.], circulation_a=[100.]*5))
    flow = pd.DataFrame(dict(date=["2024-01-02", "2024-01-03", "2024-01-03"],
        code=["000001", "000001", "000002"], window_order_messages=[10,20,30]))
    bp, fp = tmp_path/"bars.parquet", tmp_path/"flow.parquet"
    bars.to_parquet(bp, index=False); flow.to_parquet(fp, index=False)
    controls = load_style_controls(bp, fp, ["2024-01-02", "2024-01-03"]).set_index(["date", "code"])
    assert controls.loc[("2024-01-03", "000001"), "log_amount_prev"] == np.log1p(2.)
    assert controls.loc[("2024-01-03", "000002"), list(PREV_STYLE_COLUMNS)].isna().all()
    assert controls.loc[("2024-01-03", "000002"), "style_source_date"] == "2023-12-29"
    bars.loc[bars.date.eq("2024-01-03"), "close"] *= 1000
    bars.to_parquet(bp, index=False)
    changed = load_style_controls(bp, fp, ["2024-01-02", "2024-01-03"]).set_index(["date", "code"])
    pd.testing.assert_frame_equal(controls, changed)
