import numpy as np
import pandas as pd
import pytest

from algobench.signal_horizon import (OVERNIGHT_EXITS, build_exit_prices, overnight_day,
                                      overnight_prices, overnight_universe, summarize_overnight)


def fixture():
    codes = [f"{i:06}" for i in range(1, 6)]
    panel = pd.DataFrame(dict(date="2025-10-10", code=codes, score=[5., 4., 3., 2., 1.],
        rank_base=True, entry_valid=True, no_long=False, no_short=False))
    current = pd.DataFrame(dict(date="2025-10-10", code=codes, entry_price=10., price_close=11., fallback_close=False))
    rows = []
    for i, code in enumerate(codes):
        for clock in ("09:31", "09:35", "09:36", "10:01", "11:30", "15:00"):
            price = 12. + i
            rows.append(dict(rq_code=code+".XSHE", timestamp=pd.Timestamp("2025-10-13 "+clock),
                open=price, high=price, low=price, close=price, volume=100., total_turnover=price*100))
    bars = pd.DataFrame(rows)
    reference = pd.DataFrame(dict(date="2025-10-13", code=codes, open=[12., 13., 14., 15., 16.],
        is_suspended=[False, False, False, False, True], limit_down=[12., 9., 10., 11., np.nan]))
    following = build_exit_prices(bars, codes=codes, exits=("09:35", "10:00", "11:29", "close"))
    return panel, current, following, reference, bars


def test_next_trading_day_weekend_suspension_limit_and_chain():
    panel, current, following, reference, bars = fixture()
    prices = overnight_prices(current, following, reference, bars, next_date="2025-10-13")
    assert prices.nontrading_gap.all()
    suspended = prices.set_index("code").loc["000005"]
    assert suspended.suspended
    assert all(suspended[f"price_{h}"] == 11 for h in OVERNIGHT_EXITS[1:])
    assert all(not suspended[f"stuck_{h}"] for h in OVERNIGHT_EXITS)
    assert prices.loc[0, "stuck_next_open"] and prices.loc[0, "stuck_next_09:35"]
    daily, selected, audit = overnight_day(panel, prices, dict.fromkeys(OVERNIGHT_EXITS, .01), quantiles=(.2, .4))
    assert selected[.2] == {"000001"}
    assert audit["max_chain_error"] <= 1e-12
    row = daily.loc[daily.exit.eq("next_open") & daily.q.eq(.2)].iloc[0]
    assert row.L == pytest.approx(.2)
    assert row.L_excess == pytest.approx(.2 - np.mean([.2, .3, .4, .5, .1]))
    assert row.L_index_excess == pytest.approx(.19)
    assert row.stuck_fraction == 1
    assert row.segment_day == pytest.approx(.1)
    assert row.segment_overnight == pytest.approx(12/11-1)
    assert row.segment_next == 0
    summary = summarize_overnight(daily)
    assert summary.loc[summary.metric.eq("L_index_excess") & summary.exit.eq("next_open") & summary.q.eq(.2), "mean"].iloc[0] == pytest.approx(1900)


def test_fallback_before_exit_and_missing_limit_is_unknown():
    panel, current, following, reference, bars = fixture()
    bars.loc[bars.timestamp.eq(pd.Timestamp("2025-10-13 09:36")), "volume"] = 0
    following = build_exit_prices(bars, exits=("09:35", "10:00", "11:29", "close"))
    prices = overnight_prices(current, following, reference.drop(columns="limit_down"), bars, next_date="2025-10-13")
    assert prices.loc[0, "fallback_next_09:35"]
    assert prices.loc[0, "price_next_09:35"] == 12
    assert prices.limit_down.isna().all()
    assert not prices.filter(like="stuck_").to_numpy().any()
    assert not prices.loc[4, "fallback_next_09:35"]


def test_continuing_longs_turnover_and_ties_preserve_side_exclusion():
    panel, current, following, reference, bars = fixture()
    panel["score"] = 1.
    panel.loc[0, "no_long"] = True
    prices = overnight_prices(current, following, reference, bars, next_date="2025-10-13")
    daily, selected, _ = overnight_day(panel, prices, dict.fromkeys(OVERNIGHT_EXITS, 0.),
        previous_longs={.4:{"000001"}}, quantiles=(.4,))
    assert selected[.4] == {"000002"}
    assert daily.turnover.eq(1).all()
    daily, _, _ = overnight_day(panel, prices, dict.fromkeys(OVERNIGHT_EXITS, 0.),
        previous_longs={.4:{"000002"}}, quantiles=(.4,))
    assert daily.turnover.eq(0).all()


def test_unknown_suspension_or_exit_fails_without_changing_universe():
    panel, current, following, reference, bars = fixture()
    reference["is_suspended"] = reference["is_suspended"].astype(object)
    reference.loc[0, "is_suspended"] = None
    with pytest.raises(ValueError, match="suspension"):
        overnight_prices(current, following, reference, bars, next_date="2025-10-13")
    reference.loc[0, "is_suspended"] = False
    prices = overnight_prices(current, following, reference, bars, next_date="2025-10-13")
    prices.loc[0, "price_next_open"] = np.nan
    with pytest.raises(ValueError, match="valuation"):
        overnight_day(panel, prices, dict.fromkeys(OVERNIGHT_EXITS, 0.))


def test_missing_open_with_explicit_false_suspension_requires_valuation_decision():
    panel, current, following, reference, bars = fixture()
    reference.loc[0, "open"] = np.nan
    prices = overnight_prices(current, following, reference, bars, next_date="2025-10-13")
    assert not prices.loc[0, "suspended"] and pd.isna(prices.loc[0, "price_next_open"])
    with pytest.raises(ValueError, match="registered valuation decision required"):
        overnight_day(panel, prices, dict.fromkeys(OVERNIGHT_EXITS, 0.))
    reference.loc[0, "is_suspended"] = True
    prices = overnight_prices(current, following, reference, bars, next_date="2025-10-13")
    assert prices.loc[0, "price_next_open"] == 11


def test_limit_fetch_requests_only_unadjusted_daily_limit_and_sanitizes_failure(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from algobench import signal_horizon_study as study
    panel, *_ = fixture()
    monkeypatch.setattr(study, "read_signal", lambda _: panel)
    calls = []
    def get_price(codes, **kwargs):
        calls.append((codes, kwargs))
        return pd.DataFrame(dict(limit_down=[9.]), index=pd.MultiIndex.from_tuples(
            [("000001.XSHE", pd.Timestamp("2025-10-10"))], names=["order_book_id", "date"]))
    client = SimpleNamespace(user=SimpleNamespace(get_quota=lambda:dict(bytes_limit=10**9, bytes_used=0)), get_price=get_price)
    monkeypatch.setattr(study, "load_paced_client", lambda _:client)
    result = study.fetch_overnight_limits(signal=tmp_path/"signal", output=tmp_path/"limits", revision="a"*40,
                                          is_trading_day=lambda _:False)
    assert result["status"] == "complete"
    assert len(calls) == 1 and calls[0][1]["fields"] == ["limit_down"]
    assert calls[0][1]["adjust_type"] == "none"
    def fail(_):
        raise RuntimeError("private-connection-detail")
    monkeypatch.setattr(study, "load_paced_client", fail)
    result = study.fetch_overnight_limits(signal=tmp_path/"signal", output=tmp_path/"blocked", revision="a"*40,
                                          is_trading_day=lambda _:False)
    assert result["status"] == "blocked" and "private" not in str(result)


def test_d12_delisting_removes_stock_before_tail_size_and_market_baseline():
    panel, current, following, reference, bars = fixture()
    actions={"000001":1}
    prices=overnight_prices(current, following, reference, bars, next_date="2025-10-13", d12_actions=actions)
    daily, selected, _=overnight_day(overnight_universe(panel,actions), prices,
        dict.fromkeys(OVERNIGHT_EXITS,0.),quantiles=(.4,))
    row=daily.loc[daily.exit.eq("next_open")].iloc[0]
    assert row.N==4 and selected[.4]=={"000002","000003"}
    assert row.L==pytest.approx(.35)
    assert row.L_excess==pytest.approx(.35-(.3+.4+.5+.1)/4)
    assert not prices.code.eq("000001").any()


def test_d12_other_missing_quote_uses_prior_close_and_separate_flag():
    panel, current, following, reference, bars = fixture()
    reference.loc[0,"open"]=np.nan
    bars=bars.loc[~bars.rq_code.eq("000001.XSHE")]
    following=build_exit_prices(bars,codes=panel.code,exits=("09:35","10:00","11:29","close"))
    prices=overnight_prices(current,following,reference,bars,next_date="2025-10-13",d12_actions={"000001":2})
    row=prices.loc[prices.code.eq("000001")].iloc[0]
    assert row.no_t1_quote and not row.suspended
    assert all(row[f"price_{h}"]==11 for h in OVERNIGHT_EXITS[1:])
    daily,_,audit=overnight_day(panel,prices,dict.fromkeys(OVERNIGHT_EXITS,0.),quantiles=(.2,))
    assert daily.loc[daily.exit.ne("same_close"),"no_t1_quote_fraction"].eq(1).all()
    assert audit["max_chain_error"]<=1e-12


def test_each_d12_lookup_is_minimal_and_failure_selects_rule_two(monkeypatch):
    from types import SimpleNamespace
    from algobench import signal_horizon_study as study
    calls=[]
    def instruments(code):
        calls.append(code)
        if code.startswith("000003"):raise RuntimeError("private vendor detail")
        return SimpleNamespace(de_listed_date="2025-10-13" if code.startswith("000001") else "2099-12-31",symbol="sample")
    client=SimpleNamespace(instruments=instruments,user=SimpleNamespace(get_quota=lambda:dict(bytes_used=0,bytes_limit=10**9)))
    monkeypatch.setattr(study,"load_paced_client",lambda _:client)
    cases=[dict(date="2025-10-10",next_date="2025-10-13",code=f"{i:06}") for i in range(1,4)]
    result=study._lookup_d12_cases(cases,is_trading_day=lambda _:False)
    assert calls==[f"{i:06}.XSHE" for i in range(1,4)]
    assert [r["rule"] for r in result["cases"]]==[1,2,2]
    assert result["instrument_calls"]==3 and "private" not in str(result)
