from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from algobench.signal_horizon import (audit_minute_bars, build_exit_prices, eligible_panel, evaluate_day,
                                     holding_minutes, minute_price_diagnostics, opening_stock_features,
                                     prior_market_turnover_ratio, stock_daily_features, tail_metrics, terciles)
from algobench.anchors.rqdata_minute_dataset import (DownloadWindowClosed, assert_download_window,
                                                   quota_remaining)


def bars():
    times = ["09:35", "09:36", "09:40", "09:41", "09:46", "15:00"]
    return pd.DataFrame(dict(rq_code=["000001.XSHE"] * 6,
        timestamp=pd.to_datetime(["2025-10-09 " + x for x in times]),
        open=[10, 20, 30, 40, 50, 60], high=[10, 20, 30, 40, 50, 60],
        low=[10, 20, 30, 40, 50, 60], close=[10, 20, 30, 40, 50, 60],
        volume=[100.] * 6, total_turnover=[1000., 2000, 3000, 4000, 5000, 6000]))


def panel():
    return pd.DataFrame(dict(date=["2025-10-09"] * 5, code=[f"{i:06}" for i in range(1, 6)],
                             score=[1.] * 5, rank_base=True, entry_valid=True, no_long=False, no_short=False))


def test_end_and_start_alignment_use_exact_half_open_minute():
    end = build_exit_prices(bars(), exits=("09:40", "close")).iloc[0]
    start = build_exit_prices(bars(), alignment="start", exits=("09:40",)).iloc[0]
    assert end.entry_price == 20
    assert end["price_09:40"] == 40
    assert end["price_close"] == 60
    assert start.entry_price == 10
    assert start["price_09:40"] == 30


@pytest.mark.parametrize("mode", ["absent", "zero_volume", "zero_turnover"])
def test_exit_fallback_uses_previous_traded_close_without_lookahead(mode):
    frame = bars()
    if mode == "absent":
        frame = frame.drop(index=3)
    elif mode == "zero_volume":
        frame.loc[3, "volume"] = 0
    else:
        frame.loc[3, "total_turnover"] = 0
    price = build_exit_prices(frame, exits=("09:40",)).iloc[0]
    assert price["price_09:40"] == 30
    assert price["fallback_09:40"]


def test_zero_entry_has_no_fallback_and_is_counted_before_removal():
    frame = bars()
    frame.loc[1, "volume"] = 0
    prices = build_exit_prices(frame, exits=("09:40",))
    assert pd.isna(prices.entry_price.iloc[0])
    with pytest.raises(ValueError, match="no minute-priced"):
        evaluate_day(panel().iloc[:1], prices, exits=("09:40",))


def test_price_reader_rejects_duplicate_minutes_and_cross_day_fallback():
    with pytest.raises(ValueError, match="duplicate"):
        build_exit_prices(pd.concat([bars(), bars().iloc[:1]]))
    other = bars().copy()
    other["timestamp"] += pd.Timedelta(days=1)
    with pytest.raises(ValueError, match="exactly one"):
        build_exit_prices(pd.concat([bars(), other]))


def test_units_audit_detects_lots_and_keeps_zero_trade_minutes_separate():
    frame = bars()
    result, missing = audit_minute_bars(frame, expected_codes=["000001", "000002"])
    assert result["passed_units"]
    assert result["zero_bar_codes"] == 1
    assert missing.set_index("code").loc["000002", "bars"] == 0
    frame["total_turnover"] *= 100
    result, _ = audit_minute_bars(frame, expected_codes=["000001"])
    assert not result["passed_units"]
    assert result["out_of_price_range_bars"] == 6


def test_price_range_diagnostics_preserve_rates_and_distances_with_valid_units():
    frame = bars()
    frame.loc[0, "total_turnover"] = 1002.
    frame.loc[1, "total_turnover"] = 1996.
    frame.loc[2, "volume"] = 0.
    result, clocks, gaps = minute_price_diagnostics(frame)
    assert result["passed_units"]
    assert result["out_of_price_range_bars"] == 2
    assert result["traded_bars"] == 5
    assert sorted(gaps) == pytest.approx([20., 20.])
    assert clocks["out_of_range_bars"].sum() == 2
    assert clocks["below_low_bars"].sum() == clocks["above_high_bars"].sum() == 1


def test_opening_amount_includes_first_auction_bar_and_exactly_five_end_stamps():
    frame = bars()
    frame["timestamp"] = pd.date_range("2025-10-09 09:31", periods=6, freq="min")
    frame["total_turnover"] = [200000., 10., 20., 30., 40., 900000.]
    row = opening_stock_features(frame, alignment="end").iloc[0]
    assert row.opening_turnover == 200100.
    assert row.opening_first == 10
    assert row.opening_last == 50


def test_fixed_tie_order_then_side_exclusion_and_survivor_mean():
    work = panel().assign(return_value=np.arange(1., 6.))
    work.loc[0, "no_long"] = True
    work.loc[4, "no_short"] = True
    row = tail_metrics(work.sample(frac=1, random_state=2), quantile=.4, return_column="return_value")
    assert row["selected_each"] == 2
    assert row["long_trades"] == row["short_trades"] == 1
    assert row["L"] == 2
    assert row["S"] == -4
    assert row["A"] == -1
    assert row["spread"] == -2
    assert row["L_excess"] == row["S_excess"] == -1
    assert row["A_excess"] == row["A"]


def test_group_excess_uses_supplied_full_pool_baseline():
    work = panel().iloc[:2].assign(return_value=[.1, .2])
    row = tail_metrics(work, quantile=.5, return_column="return_value", baseline=.03)
    assert row["L_excess"] == pytest.approx(.07)
    assert row["S_excess"] == pytest.approx(-.17)


def test_empty_direction_is_missing_not_cash_or_backfill():
    work = panel().assign(return_value=.1, no_long=True)
    assert np.isnan(tail_metrics(work, quantile=.2, return_column="return_value")["L"])


def test_eligibility_rejects_unknown_flags_and_excludes_predefined_rows():
    frame = panel()
    frame.loc[0, "rank_base"] = False
    frame.loc[1, "entry_valid"] = False
    assert len(eligible_panel(frame)) == 3
    frame.loc[2, "entry_valid"] = None
    with pytest.raises(ValueError, match="boolean"):
        eligible_panel(frame)


def test_terciles_tie_by_date_and_missing_is_not_a_group():
    values = pd.Series([3., 3., 3., 3., 3., 3., 3., np.nan])
    keys = pd.Series(["g", "f", "e", "d", "c", "b", "a", "z"])
    result = terciles(values, keys)
    assert result.tolist()[:7] == [3, 3, 2, 2, 1, 1, 1]
    assert pd.isna(result.iloc[7])


def test_daily_features_shift_on_exchange_calendar_not_next_observation():
    dates = pd.bdate_range("2025-09-01", periods=23).strftime("%Y-%m-%d").tolist()
    reference = pd.DataFrame(dict(rq_code=["000001.XSHE"] * 23, date=dates, open=10.,
                                 close=11., prev_close=10., total_turnover=np.arange(1., 24.)))
    caps = pd.DataFrame(dict(rq_code=["000001.XSHE"] * 23, date=dates, circulating_market_cap=np.arange(101., 124.)))
    result = stock_daily_features(reference, caps, dates).iloc[-1]
    assert result.previous_cap == 122
    assert result.previous_return == pytest.approx(.1)
    assert result.previous_turnover == 22
    assert result.adv20 == pytest.approx(np.mean(np.arange(3., 23.)))
    assert result.previous_adv20 == pytest.approx(np.mean(np.arange(2., 22.)))


def test_market_turnover_aggregates_daily_pool_before_rolling_with_new_listings():
    dates = pd.bdate_range("2025-09-01", periods=23).strftime("%Y-%m-%d")
    turnover = pd.DataFrame({"000001": 100., "300001": np.nan}, index=dates)
    turnover.loc[dates[-3:], "300001"] = 1000.
    assert prior_market_turnover_ratio(turnover, trade_date=dates[-1], codes=["000001", "300001"]) == pytest.approx(1100 / 150)
    assert prior_market_turnover_ratio(turnover, trade_date=dates[-1], codes=["000001"]) == 1
    assert np.isnan(prior_market_turnover_ratio(turnover, trade_date=dates[5], codes=["000001"]))


@pytest.mark.parametrize("clock,minutes", [("09:40", 5), ("10:05", 30), ("10:35", 60),
                                         ("11:29", 114), ("13:00", 115), ("close", 235)])
def test_trading_minutes_exclude_lunch(clock, minutes):
    assert holding_minutes(clock) == minutes


@pytest.mark.parametrize("stamp,closed", [("2026-10-29 08:49:59", False), ("2026-10-29 08:50", True),
                                         ("2026-10-29 09:34:59", True), ("2026-10-29 09:35", False),
                                         ("2026-10-29 14:59:59", False), ("2026-10-29 15:00", False)])
def test_download_window_boundaries(stamp, closed):
    moment = pd.Timestamp(stamp, tz="Asia/Shanghai").to_pydatetime()
    if closed:
        with pytest.raises(DownloadWindowClosed):
            assert_download_window(moment, is_trading_day=lambda day: True)
    else:
        assert_download_window(moment, is_trading_day=lambda day: True)
    assert_download_window(moment, is_trading_day=lambda day: False)


def test_quota_unknown_is_not_unlimited():
    assert quota_remaining(dict(bytes_limit=100, bytes_used=90)) == 10
    with pytest.raises(ValueError, match="lacks"):
        quota_remaining(dict(bytes_limit=100))
