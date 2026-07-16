from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from algobench.formal_labels import (
    FORMAL_PRICE_COLUMNS,
    FORMAL_RETURN_COLUMNS,
    PriceBatch,
    aggregate_full_day_vwap_raw,
    assemble_formal9_labels,
    audit_rqdata_vwap_units,
    extract_d1_1030_close_raw,
    prepare_rqdata_price_frame,
)


CALENDAR = pd.to_datetime(
    [
        "2024-01-02",
        "2024-01-03",
        "2024-01-04",
        "2024-01-05",
        "2024-01-08",
        "2024-01-09",
    ]
)
D1_DATES = CALENDAR[:3]
CODES = ("000001.XSHE", "000002.XSHE", "000003.XSHE")


def _synthetic_batch() -> PriceBatch:
    adjusted_prices = {
        pd.Timestamp("2024-01-02"): (100.0, 100.0, 100.0),
        pd.Timestamp("2024-01-03"): (101.0, 102.0, 103.0),
        pd.Timestamp("2024-01-04"): (104.0, 105.0, 106.0),
        pd.Timestamp("2024-01-05"): (107.0, 108.0, 109.0),
        pd.Timestamp("2024-01-08"): (110.0, 111.0, 112.0),
        pd.Timestamp("2024-01-09"): (113.0, 114.0, 115.0),
    }
    factors = {
        "000001.XSHE": (2.0, 2.5, 4.0, 4.0, 4.0, 4.0),
        "000002.XSHE": (1.0,) * 6,
        "000003.XSHE": (4.0,) * 6,
    }
    adjusted_rows: list[dict[str, object]] = []
    raw_rows: list[dict[str, object]] = []
    for code in CODES:
        for offset, day in enumerate(CALENDAR):
            open_adj, close_adj, vwap_adj = adjusted_prices[day]
            factor = factors[code][offset]
            suspended = code == "000002.XSHE" and day == pd.Timestamp("2024-01-04")
            volume = 100.0
            if code == "000003.XSHE" and day == pd.Timestamp("2024-01-05"):
                volume = np.nan
            raw_vwap = vwap_adj / factor
            adjusted_rows.append(
                {
                    "code": code,
                    "date": day,
                    "open_adj": open_adj,
                    "close_adj": close_adj,
                    "is_suspended": suspended,
                }
            )
            raw_rows.append(
                {
                    "code": code,
                    "date": day,
                    "close": close_adj / factor,
                    "low": (min(open_adj, close_adj, vwap_adj) - 1.0) / factor,
                    "high": (max(open_adj, close_adj, vwap_adj) + 1.0) / factor,
                    "total_turnover": raw_vwap * volume,
                    "volume": volume,
                }
            )
    frame = prepare_rqdata_price_frame(
        pd.DataFrame(adjusted_rows), pd.DataFrame(raw_rows)
    )
    return PriceBatch(
        frame=frame,
        calendar=tuple(CALENDAR),
        fingerprint="synthetic-batch-v1",
        anchor_date=pd.Timestamp("2026-07-16"),
    )


def _d1_raw_prices(batch: PriceBatch) -> pd.DataFrame:
    factor = batch.frame.set_index(["code", "date"])["adjustment_factor"]
    rows: list[dict[str, object]] = []
    for code in CODES:
        for day in D1_DATES:
            raw_close = 100.0 / factor.loc[(code, day)]
            if code == "000003.XSHE" and day == pd.Timestamp("2024-01-03"):
                raw_close = np.nan
            rows.append(
                {
                    "code": code,
                    "date": day,
                    "price_d1_1030_close_raw": raw_close,
                }
            )
    return pd.DataFrame(rows)


def _row(code: str, day: str, values: list[float]) -> dict[str, object]:
    return {
        "code": code,
        "date": pd.Timestamp(day),
        **dict(zip(FORMAL_RETURN_COLUMNS, values, strict=True)),
    }


def test_manual_three_stocks_by_three_days_all_formal9_labels() -> None:
    batch = _synthetic_batch()
    result = assemble_formal9_labels(
        _d1_raw_prices(batch), batch, d1_dates=D1_DATES, vwap_source="rqdata"
    )

    n = np.nan
    # Hand-computed 3-stock x 3-D1 comparison table.  The D1 adjusted base is
    # exactly 100 in every non-missing row, so each literal is target/100 - 1.
    expected = pd.DataFrame(
        [
            _row("000001.XSHE", "2024-01-02", [.01, .02, .03, .04, .05, .06, .07, .08, .09]),
            _row("000001.XSHE", "2024-01-03", [.04, .05, .06, .07, .08, .09, .10, .11, .12]),
            _row("000001.XSHE", "2024-01-04", [.07, .08, .09, .10, .11, .12, .13, .14, .15]),
            _row("000002.XSHE", "2024-01-02", [.01, .02, .03, n, n, n, .07, .08, .09]),
            _row("000002.XSHE", "2024-01-03", [n, n, n, .07, .08, .09, .10, .11, .12]),
            _row("000002.XSHE", "2024-01-04", [n, n, n, n, n, n, n, n, n]),
            _row("000003.XSHE", "2024-01-02", [.01, .02, .03, .04, .05, .06, .07, .08, n]),
            _row("000003.XSHE", "2024-01-03", [n, n, n, n, n, n, n, n, n]),
            _row("000003.XSHE", "2024-01-04", [.07, .08, n, .10, .11, .12, .13, .14, .15]),
        ]
    )
    actual = result.loc[:, ["code", "date", *FORMAL_RETURN_COLUMNS]]
    pd.testing.assert_frame_equal(actual.reset_index(drop=True), expected, atol=1e-12)

    assert tuple(column for column in result if column.startswith("price_")) == FORMAL_PRICE_COLUMNS
    assert result.loc[result["code"].eq("000001.XSHE"), "price_d1_1030_close"].tolist() == [100.0] * 3


def test_d1_strict_cutoff_valid_trade_and_no_trade_edges() -> None:
    local_times = pd.to_datetime(
        [
            "2024-01-02 09:29:59.000",
            "2024-01-02 10:29:59.999",
            "2024-01-02 10:29:59.999",
            "2024-01-02 10:30:00.000",
            "2024-01-02 10:29:59.999",
            "2024-01-02 10:29:59.999",
        ]
    ).tz_localize("Asia/Shanghai").tz_convert("UTC")
    trades = pd.DataFrame(
        [
            {"seq": 1, "data_time": local_times[0], "price": 9.0, "qty": 10},
            {"seq": 2, "data_time": local_times[1], "price": 10.0, "qty": 10},
            {"seq": 3, "data_time": local_times[2], "price": 11.0, "qty": 20},
            {"seq": 4, "data_time": local_times[3], "price": 20.0, "qty": 10},
            {"seq": 5, "data_time": local_times[4], "price": 0, "qty": 10},
            {"seq": 6, "data_time": local_times[5], "price": 12.0, "qty": 0},
        ]
    )
    assert extract_d1_1030_close_raw(trades, "2024-01-02") == pytest.approx(11.0)
    assert math.isnan(extract_d1_1030_close_raw(trades.iloc[0:0], "2024-01-02"))
    assert math.isnan(
        extract_d1_1030_close_raw(trades.loc[trades["seq"].eq(4)], "2024-01-02")
    )


def test_full_day_doris_vwap_uses_only_valid_trades() -> None:
    trades = pd.DataFrame(
        {
            "channel_no": [1, 1, 1, 1, 1],
            "seq": [1, 2, 2, 3, 4],
            "price": [10.0, 20.0, 20.0, 0, 30.0],
            "qty": [100, 300, 300, 50, 0],
        }
    )
    assert aggregate_full_day_vwap_raw(trades) == pytest.approx(17.5)


def test_vwap_unit_audit_records_missing_volume_and_rejects_bad_scale() -> None:
    frame = _synthetic_batch().frame
    report = audit_rqdata_vwap_units(frame, sample_size=8, min_coverage=0.90)
    assert report["passed"] is True
    assert report["sample_size"] == 8
    assert report["missing_or_nonpositive_volume_rows"] == 1
    assert len(report["samples"]) == 8

    corrupt = frame.copy()
    first = corrupt.index[(~corrupt["is_suspended"]) & corrupt["volume"].gt(0)][0]
    corrupt.loc[first, "total_turnover"] *= 1_000
    failed = audit_rqdata_vwap_units(corrupt, sample_size=len(corrupt), min_coverage=0.90)
    assert failed["passed"] is False
    assert failed["out_of_price_range_rows"] == 1


def test_vwap_unit_audit_tolerates_turnover_fen_truncation() -> None:
    # One-price day (low == high): exchange turnover is truncated to 0.01 CNY,
    # so turnover/volume lands a fraction of a bp below the bound.  Measured
    # server maximum was 0.08 bp; the relative tolerance must absorb it while
    # still rejecting >=100x unit errors (covered by the test above).
    frame = _synthetic_batch().frame
    truncated = frame.copy()
    row = truncated.index[(~truncated["is_suspended"]) & truncated["volume"].gt(0)][0]
    price = float(truncated.loc[row, "low_raw"])
    truncated.loc[row, "high_raw"] = price
    volume = float(truncated.loc[row, "volume"])
    truncated.loc[row, "total_turnover"] = float(np.floor(price * volume * 100.0) / 100.0)
    report = audit_rqdata_vwap_units(truncated, sample_size=4, min_coverage=0.90)
    assert report["passed"] is True
    assert report["out_of_price_range_rows"] == 0
    assert report["schema_version"] == "rqdata-vwap-unit-audit-v2"
    assert report["relative_tolerance"] == pytest.approx(1e-4)


def test_duplicate_price_cache_keys_are_rejected() -> None:
    adjusted = pd.DataFrame(
        {
            "code": ["000001.XSHE", "000001.XSHE"],
            "date": ["2024-01-02", "2024-01-02"],
            "open_adj": [10.0, 10.0],
            "close_adj": [10.0, 10.0],
            "is_suspended": [False, False],
        }
    )
    raw = pd.DataFrame(
        {
            "code": ["000001.XSHE"],
            "date": ["2024-01-02"],
            "close": [10.0],
            "low": [9.0],
            "high": [11.0],
            "total_turnover": [1_000.0],
            "volume": [100.0],
        }
    )
    with pytest.raises(ValueError, match="duplicate"):
        prepare_rqdata_price_frame(adjusted, raw)


def test_d1_close_accepts_naive_beijing_data_time() -> None:
    # Doris delivers naive Beijing wall-clock timestamps; forcing utc=True
    # shifted them +8h out of the morning window and returned NaN for every
    # stock-day in the 2026-07-16 server pilot.  Naive and tz-aware inputs
    # for the same instants must give the same answer.
    naive = pd.to_datetime(
        ["2026-06-30 09:25:00.050", "2026-06-30 10:29:59.990", "2026-06-30 10:30:00.000"]
    )
    trades_naive = pd.DataFrame(
        {
            "seq": [1, 2, 3],
            "data_time": naive,
            "price": [9.0, 11.5, 20.0],
            "qty": [10, 10, 10],
        }
    )
    assert extract_d1_1030_close_raw(trades_naive, "2026-06-30") == pytest.approx(11.5)

    trades_aware = trades_naive.copy()
    trades_aware["data_time"] = naive.tz_localize("Asia/Shanghai").tz_convert("UTC")
    assert extract_d1_1030_close_raw(trades_aware, "2026-06-30") == pytest.approx(11.5)
