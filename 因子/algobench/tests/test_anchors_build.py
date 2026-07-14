from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pandas as pd
import pytest

from algobench.anchors.build import DAY_SCHEMA, STATIC_SCHEMA, build_anchor_tables


@contextmanager
def _fixture_raw_root():
    root = Path(__file__).with_name("_tmp_anchor_raw")
    if root.exists():
        _remove_tree(root)
    root.mkdir()
    try:
        yield root
    finally:
        _remove_tree(root)


def test_anchor_build_from_raw_fixtures():
    with _fixture_raw_root() as raw:
        _write_fixture_raw(raw)
        result = build_anchor_tables(
            raw_root=raw,
            stocks=["000001", "000002"],
            dates=["2024-01-02"],
            manual_quant_seats=["Quant Seat A"],
        )

    day = result.stock_day.set_index(["code", "date"])
    quant_row = day.loc[("000001", "2024-01-02")]
    noise_row = day.loc[("000002", "2024-01-02")]

    assert set(DAY_SCHEMA).issubset(result.stock_day.columns)
    assert int(quant_row["lhb_any"]) == 1
    assert int(quant_row["lhb_quant_seat"]) == 1
    assert int(quant_row["buyback_window"]) == 1
    assert int(quant_row["anchor_active"]) == 1
    assert int(quant_row["anchor_passive"]) == 1
    assert int(noise_row["anchor_noise"]) == 1
    assert int(noise_row["anchor_active"]) == 0
    assert int(noise_row["anchor_passive"]) == 0


def test_missing_raw_sources_generate_schema_and_warnings():
    with _fixture_raw_root() as raw:
        result = build_anchor_tables(raw_root=raw, stocks=["000001"], dates=["2024-01-02"])

    assert list(result.stock_day.columns) == DAY_SCHEMA
    assert list(result.stock_static.columns) == STATIC_SCHEMA
    assert len(result.stock_day) == 1
    assert any("lhb_detail raw source missing" in warning for warning in result.warnings)
    assert any("margin raw source missing" in warning for warning in result.warnings)


def test_buyback_window_requires_actual_repurchase_disclosure_month():
    with _fixture_raw_root() as raw:
        (raw / "repurchase").mkdir(parents=True)
        pd.DataFrame(
            [
                {
                    "code": "000001",
                    "start": "2024-01-01",
                    "end": "2024-03-31",
                    "disclosure_date": "2024-02-10",
                    "actual_amount": 100.0,
                }
            ]
        ).to_parquet(raw / "repurchase" / "sample.parquet", index=False)
        _write_market_daily(raw, "000001", ["2024-01-15", "2024-02-15", "2024-03-15"])

        result = build_anchor_tables(raw_root=raw, stocks=["000001"], dates=["2024-01-15", "2024-02-15", "2024-03-15"])

    values = result.stock_day.set_index("date")["buyback_window"].astype(int).to_dict()
    assert values["2024-01-15"] == 0
    assert values["2024-02-15"] == 1
    assert values["2024-03-15"] == 0


def test_buyback_plan_without_actual_amount_is_not_passive_anchor():
    with _fixture_raw_root() as raw:
        (raw / "repurchase").mkdir(parents=True)
        pd.DataFrame(
            [
                {
                    "code": "000001",
                    "start": "2024-01-01",
                    "end": "2024-01-31",
                    "disclosure_date": "2024-01-10",
                    "actual_amount": 0.0,
                }
            ]
        ).to_parquet(raw / "repurchase" / "sample.parquet", index=False)
        _write_market_daily(raw, "000001", ["2024-01-15"])

        result = build_anchor_tables(raw_root=raw, stocks=["000001"], dates=["2024-01-15"])

    row = result.stock_day.iloc[0]
    assert int(row["buyback_window"]) == 0
    assert int(row["anchor_passive"]) == 0


def test_market_daily_controls_are_carried_into_anchor_table():
    with _fixture_raw_root() as raw:
        _write_market_daily(raw, "000001", ["2024-01-15"], market_cap=500000.0)

        result = build_anchor_tables(raw_root=raw, stocks=["000001"], dates=["2024-01-15"])

    row = result.stock_day.iloc[0]
    assert float(row["market_amount"]) == 10000.0
    assert float(row["market_close"]) == 10.0
    assert float(row["market_turnover"]) == 2.5
    assert float(row["market_cap"]) == 500000.0
    assert float(row["market_intraday_vol"]) == pytest.approx(0.10008345855698253)


def test_missing_market_cap_degrades_without_crashing():
    with _fixture_raw_root() as raw:
        _write_market_daily(raw, "000001", ["2024-01-15"])

        result = build_anchor_tables(raw_root=raw, stocks=["000001"], dates=["2024-01-15"])

    row = result.stock_day.iloc[0]
    assert float(row["market_close"]) == 10.0
    assert pd.isna(row["market_cap"])


def _write_fixture_raw(raw: Path) -> None:
    (raw / "lhb_detail").mkdir(parents=True)
    pd.DataFrame(
        [
            {"code": "000001", "date": "2024-01-02", "market_amount": 10000.0, "turnover": 5.0},
        ]
    ).to_parquet(raw / "lhb_detail" / "sample.parquet", index=False)

    seat_dir = raw / "lhb_stock_detail" / "code=000001" / "date=2024-01-02"
    seat_dir.mkdir(parents=True)
    pd.DataFrame([{"seat_name": "Quant Seat A", "amount": 3000.0}]).to_parquet(seat_dir / "buy.parquet", index=False)

    margin_dir = raw / "margin" / "szse"
    margin_dir.mkdir(parents=True)
    pd.DataFrame(
        [
            {"code": "000001", "margin_buy_amount": 1.0, "margin_short_sell_qty": 0.0},
            {"code": "000002", "margin_buy_amount": 5000.0, "margin_short_sell_qty": 0.0},
        ]
    ).to_parquet(margin_dir / "date=2024-01-02.parquet", index=False)

    market_dir_1 = raw / "market_daily" / "code=000001"
    market_dir_2 = raw / "market_daily" / "code=000002"
    market_dir_1.mkdir(parents=True)
    market_dir_2.mkdir(parents=True)
    pd.DataFrame([{"date": "2024-01-02", "market_amount": 10000.0}]).to_parquet(market_dir_1 / "daily.parquet", index=False)
    pd.DataFrame([{"date": "2024-01-02", "market_amount": 10000.0}]).to_parquet(market_dir_2 / "daily.parquet", index=False)

    (raw / "repurchase").mkdir(parents=True)
    pd.DataFrame(
        [
            {"code": "000001", "start": "2024-01-01", "end": "2024-01-03", "actual_amount": 100.0},
        ]
    ).to_parquet(raw / "repurchase" / "sample.parquet", index=False)

    stock_basic = raw / "stock_basic"
    stock_basic.mkdir(parents=True)
    pd.DataFrame([{"code": "000001", "list_date": "1991-04-03"}, {"code": "000002", "list_date": "1991-01-29"}]).to_parquet(
        stock_basic / "stock_info_a_code_name.parquet",
        index=False,
    )


def _remove_tree(path: Path) -> None:
    if not path.exists():
        return
    for child in sorted(path.rglob("*"), reverse=True):
        if child.is_file():
            child.unlink()
        else:
            child.rmdir()
    path.rmdir()


def _write_market_daily(raw: Path, code: str, dates: list[str], *, market_cap: float | None = None) -> None:
    market_dir = raw / "market_daily" / f"code={code}"
    market_dir.mkdir(parents=True)
    rows = [
        {"date": date, "market_amount": 10000.0, "close": 10.0, "high": 10.5, "low": 9.5, "turnover": 2.5}
        for date in dates
    ]
    if market_cap is not None:
        for row in rows:
            row["market_cap"] = market_cap
    pd.DataFrame(
        [
            row
            for row in rows
        ]
    ).to_parquet(market_dir / "daily.parquet", index=False)
