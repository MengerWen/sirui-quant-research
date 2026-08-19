"""Offline synthetic tests for the Doris l1 reference-data fetcher."""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import pytest
import yaml

from algobench.anchors import l1_fetch, l1_io, sse_instruments
from algobench.anchors.l1_fetch import (
    PROVIDER,
    L1SchemaError,
    build_adjusted_daily,
    build_daily_price,
    build_instruments,
    build_st_status,
    build_turnover_rate,
    build_trading_calendar,
    fetch_l1_reference,
)
from algobench.anchors.rqdata_fetch import SCHEMAS
from algobench.config import load_config


def _synthetic_frames() -> dict[str, pd.DataFrame]:
    trading_days = pd.DataFrame(
        {"date": ["2020-01-02", "2020-01-03", "2020-02-03", "2020-02-04"]}
    )
    instrument_daily = pd.DataFrame(
        {
            "order_book_id": ["000001.XSHE", "000002.XSHE", "300001.XSHE", "600000.XSHG"],
            "name": ["平安银行", "万科A", "特锐德", "浦发银行"],
            "exchange": ["XSHE", "XSHE", "XSHE", "XSHG"],
            "status": ["Active", "Delisted", "Active", "Active"],
            "board_type": ["MainBoard", "MainBoard", "GEM", "MainBoard"],
            "special_type": ["Normal", "Normal", "Normal", "Normal"],
            "listed_date": ["1991-04-03", "1991-01-29", "2009-10-30", "1999-11-10"],
            "de_listed_date": ["0000-00-00", "2020-02-10", "0000-00-00", "0000-00-00"],
        }
    )
    daily_bar = pd.DataFrame(
        {
            "order_book_id": ["000001.XSHE"] * 4 + ["300001.XSHE"],
            "date": ["2020-01-02", "2020-01-03", "2020-02-03", "2020-02-04", "2020-01-02"],
            "open": ["9.8", "10.1", "11.9", "0", "20.0"],
            "close": ["10.0", "10.2", "12.0", "0", "21.0"],
            "high": ["10.1", "10.3", "12.1", "0", "21.5"],
            "low": ["9.7", "10.0", "11.8", "0", "19.9"],
            "total_turnover": ["1000.0", "0", "960.0", "0", "2100.0"],
            "volume": ["100", "0", "80", "0", "100"],
            "num_trades": ["11", "0", "9", "0", "13"],
        }
    )
    adjustment_factor = pd.DataFrame(
        {
            "order_book_id": ["000001.XSHE", "000001.XSHE"],
            "date": ["2019-06-01", "2020-02-01"],
            "ex_cum_factor": ["2.0", "4.0"],
        }
    )
    st_status = pd.DataFrame(
        {
            "order_book_id": ["000001.XSHE", "000001.XSHE", "300001.XSHE"],
            "date": ["2020-01-02", "2020-02-03", "2020-01-02"],
            "is_st": ["0", "1", "0"],
        }
    )
    return {
        "trading_days": trading_days,
        "instrument_daily": instrument_daily,
        "daily_bar": daily_bar,
        "adjustment_factor": adjustment_factor,
        "st_status": st_status,
    }


class FakeL1Runner:
    """Dispatch SQL text to synthetic frames, honouring the date window."""

    def __init__(self, frames: dict[str, pd.DataFrame], *, fail_tables: set[str] | None = None):
        self.frames = frames
        self.fail_tables = fail_tables or set()
        self.calls: list[str] = []

    def __call__(self, sql: str) -> pd.DataFrame:
        self.calls.append(sql)
        for table in ("trading_days", "instrument_daily", "daily_bar", "adjustment_factor", "st_status"):
            if f"FROM {table}" in sql:
                if table in self.fail_tables:
                    raise l1_io.L1QueryError(f"synthetic failure for {table}")
                frame = self.frames[table].copy()
                bounds = re.findall(r"\d{4}-\d{2}-\d{2}", sql)
                if "BETWEEN" in sql and len(bounds) >= 2 and "date" in frame:
                    frame = frame[(frame["date"] >= bounds[0]) & (frame["date"] <= bounds[1])]
                return frame.reset_index(drop=True)
        raise AssertionError(f"unexpected SQL: {sql}")


@pytest.fixture()
def cfg(tmp_path: Path):
    config = {
        "paths": {"output_root": str(tmp_path / "out")},
        "runtime": {"time_bucket_s": 1},
        "universe": {
            "stocks": [{"code": "000001", "stratum": "high", "board": "00"}],
            "dates": ["2020-01-02"],
        },
        "methods": {"enabled": []},
        "eval": {},
        "l1": {
            "start_date": "2020-01-01",
            "end_date": "2020-02-28",
            "adjusted_start_date": "2020-01-01",
            "adjusted_end_date": "2020-02-28",
        },
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    return load_config(path)


def _read_dataset(root: Path, dataset: str) -> pd.DataFrame:
    files = sorted((root / dataset).rglob("*.parquet"))
    assert files, f"no parquet written for {dataset}"
    return pd.concat([pd.read_parquet(item) for item in files], ignore_index=True)


def test_fetch_writes_all_datasets_with_frozen_schemas(cfg, monkeypatch):
    ticks = iter(
        f"2026-07-17T01:{minute:02d}:00+00:00" for minute in range(30)
    )
    monkeypatch.setattr(l1_fetch, "_now", lambda: next(ticks))
    runner = FakeL1Runner(_synthetic_frames())
    result = fetch_l1_reference(cfg, runner=runner, include_availability=False)
    assert result.passed, result.warnings

    root = cfg.output_root / "anchors" / "raw" / "reference"
    calendar = _read_dataset(root, "trading_calendar")
    assert list(calendar.columns) == list(SCHEMAS["trading_calendar"].columns)
    assert calendar["date"].tolist() == ["2020-01-02", "2020-01-03", "2020-02-03", "2020-02-04"]
    assert set(calendar["provider"]) == {PROVIDER}

    instruments = _read_dataset(root, "instruments")
    assert list(instruments.columns) == list(SCHEMAS["instruments"].columns)
    # XSHG excluded; delisted XSHE stock retained because it overlaps the window.
    assert set(instruments["code"]) == {"000001", "000002", "300001"}
    assert set(instruments["security_type"]) == {"CS"}
    delisted = instruments.set_index("code").loc["000002"]
    assert delisted["de_listed_date"] == "2020-02-10"

    daily = _read_dataset(root, "daily_price")
    assert list(daily.columns) == list(SCHEMAS["daily_price"].columns)

    st_frame = _read_dataset(root, "st_status")
    assert list(st_frame.columns) == list(SCHEMAS["st_status"].columns)
    flags = st_frame.set_index(["code", "date"])["is_st"]
    assert bool(flags.loc[("000001", "2020-02-03")]) is True
    assert bool(flags.loc[("000001", "2020-01-02")]) is False

    adjusted_root = cfg.output_root / "attention" / "prices" / "adjusted_daily"
    adjusted_files = sorted(adjusted_root.rglob("*.parquet"))
    assert adjusted_files
    adjusted = pd.concat([pd.read_parquet(item) for item in adjusted_files], ignore_index=True)
    assert list(adjusted.columns) == list(SCHEMAS["daily_price_adjusted"].columns)

    all_frames = [calendar, instruments, daily, st_frame, adjusted]
    assert {value for frame in all_frames for value in frame["provider"].unique()} == {
        "DorisL1"
    }
    generations = {
        value
        for frame in all_frames
        for value in frame["fetched_at"].astype(str).unique()
    }
    assert generations == {"2026-07-17T01:00:00+00:00"}
    preflight = pd.read_parquet(result.preflight_path)
    generation_gate = preflight.loc[
        preflight["gate"].eq("single_fetched_at_generation"), "passed"
    ]
    assert generation_gate.tolist() == [True]


def test_l1_fetch_default_never_runs_the_legacy_l2_availability_scan(
    cfg, monkeypatch
):
    monkeypatch.setattr(
        l1_fetch,
        "scan_doris_l2_availability",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("default L1 fetch must not query L2 availability")
        ),
    )

    result = fetch_l1_reference(cfg, runner=FakeL1Runner(_synthetic_frames()))

    assert result.passed, result.warnings
    assert not (
        cfg.output_root
        / "anchors"
        / "raw"
        / "reference"
        / "doris_l2_availability"
    ).exists()


def test_adjusted_asof_reanchoring_known_answers(cfg):
    runner = FakeL1Runner(_synthetic_frames())
    fetch_l1_reference(cfg, runner=runner, include_availability=False)
    adjusted_root = cfg.output_root / "attention" / "prices" / "adjusted_daily"
    adjusted = pd.concat(
        [pd.read_parquet(item) for item in sorted(adjusted_root.rglob("*.parquet"))],
        ignore_index=True,
    ).set_index(["code", "date"])

    # Factor timeline for 000001: f=2.0 from 2019-06-01, f=4.0 from 2020-02-01;
    # anchor (2020-02-28) factor is 4.0.  January rows scale by 2/4, February by 1.
    assert adjusted.loc[("000001", "2020-01-02"), "close_adj"] == pytest.approx(5.0)
    assert adjusted.loc[("000001", "2020-01-02"), "open_adj"] == pytest.approx(4.9)
    assert adjusted.loc[("000001", "2020-02-03"), "close_adj"] == pytest.approx(12.0)
    # No factor rows at all for 300001 -> factor and anchor default to 1.
    assert adjusted.loc[("300001", "2020-01-02"), "close_adj"] == pytest.approx(21.0)

    # Suspended day (volume=0) keeps its row with the flag; zero prices become NaN.
    suspended = adjusted.loc[("000001", "2020-01-03")]
    assert bool(suspended["is_suspended"]) is True
    active = adjusted.loc[("000001", "2020-01-02")]
    assert bool(active["is_suspended"]) is False
    masked = adjusted.loc[("000001", "2020-02-04")]
    assert bool(masked["is_suspended"]) is True
    assert pd.isna(masked["close_adj"])


def test_raw_daily_price_excludes_suspended_days(cfg):
    runner = FakeL1Runner(_synthetic_frames())
    fetch_l1_reference(cfg, runner=runner, include_availability=False)
    root = cfg.output_root / "anchors" / "raw" / "reference"
    daily = _read_dataset(root, "daily_price")
    keys = set(zip(daily["code"], daily["date"]))
    assert ("000001", "2020-01-03") not in keys
    assert ("000001", "2020-02-04") not in keys
    assert ("000001", "2020-01-02") in keys
    assert not daily["is_suspended"].any()
    assert daily.set_index(["code", "date"]).loc[("000001", "2020-01-02"), "volume"] == 100


def test_second_run_reuses_cache_without_new_queries(cfg):
    frames = _synthetic_frames()
    first = FakeL1Runner(frames)
    fetch_l1_reference(cfg, runner=first, include_availability=False)
    second = FakeL1Runner(frames)
    result = fetch_l1_reference(cfg, runner=second, include_availability=False)
    assert result.passed
    assert second.calls == []
    statuses = {record.status for record in [*result.records, *result.adjusted_records]}
    assert statuses == {"cached"}


def test_partial_refresh_with_a_same_day_new_fetched_at_generation_fails_closed(
    cfg, monkeypatch
):
    frames = _synthetic_frames()
    monkeypatch.setattr(l1_fetch, "_now", lambda: "2026-07-16T01:00:00+00:00")
    first = fetch_l1_reference(
        cfg, runner=FakeL1Runner(frames), include_availability=False
    )
    assert first.passed

    daily_files = sorted(
        (cfg.output_root / "anchors" / "raw" / "reference" / "daily_price").rglob(
            "*.parquet"
        )
    )
    assert daily_files
    daily_files[0].unlink()
    # A generation is one exact fetch invocation, not a UTC calendar date.
    monkeypatch.setattr(l1_fetch, "_now", lambda: "2026-07-16T02:00:00+00:00")
    mixed = fetch_l1_reference(
        cfg, runner=FakeL1Runner(frames), include_availability=False
    )

    assert not mixed.passed
    assert any("mixes fetched_at generations" in warning for warning in mixed.warnings)


def test_cached_fallback_provider_cannot_masquerade_as_doris_l1(cfg):
    frames = _synthetic_frames()
    first = fetch_l1_reference(
        cfg, runner=FakeL1Runner(frames), include_availability=False
    )
    assert first.passed
    calendar_path = next(
        (cfg.output_root / "anchors" / "raw" / "reference" / "trading_calendar").glob(
            "*.parquet"
        )
    )
    calendar = pd.read_parquet(calendar_path)
    calendar["provider"] = "RQData"
    calendar.to_parquet(calendar_path, index=False)

    checked = fetch_l1_reference(
        cfg, runner=FakeL1Runner(frames), include_availability=False
    )

    assert not checked.passed
    assert any("provider mismatch" in warning for warning in checked.warnings)


def test_failed_query_is_recorded_not_raised(cfg):
    runner = FakeL1Runner(_synthetic_frames(), fail_tables={"daily_bar"})
    result = fetch_l1_reference(cfg, runner=runner, include_availability=False)
    assert not result.passed
    failed = [record for record in [*result.records, *result.adjusted_records] if record.status == "failed"]
    assert failed
    assert all(record.dataset in {"daily_price", "daily_price_adjusted"} for record in failed)


def test_builders_reject_schema_drift():
    with pytest.raises(L1SchemaError):
        build_trading_calendar(pd.DataFrame({"day": ["2020-01-02"]}))
    with pytest.raises(L1SchemaError):
        build_daily_price(pd.DataFrame({"order_book_id": ["000001.XSHE"]}))
    with pytest.raises(L1SchemaError):
        build_st_status(
            pd.DataFrame(
                {"order_book_id": ["000001.XSHE"], "date": ["2020-01-02"], "is_st": ["maybe"]}
            )
        )
    with pytest.raises(L1SchemaError):
        build_instruments(pd.DataFrame({"order_book_id": ["000001.XSHE"]}), start="2020-01-01", end="2020-12-31")


def test_adjusted_defaults_to_unit_factor_before_first_event():
    bars = pd.DataFrame(
        {
            "order_book_id": ["000001.XSHE"],
            "date": ["2019-01-04"],
            "open": ["8.0"],
            "close": ["8.2"],
            "volume": ["50"],
        }
    )
    factors = pd.DataFrame(
        {
            "order_book_id": ["000001.XSHE"],
            "date": ["2019-06-01"],
            "ex_cum_factor": ["2.0"],
        }
    )
    result = build_adjusted_daily(bars, factors, anchor_date="2019-12-31")
    # Before the first factor event f=1, anchor f=2 -> price halves.
    assert result.loc[0, "close_adj"] == pytest.approx(4.1)
    assert result.loc[0, "open_adj"] == pytest.approx(4.0)


def test_sql_builders_validate_literals():
    with pytest.raises(ValueError):
        l1_io.sql_trading_days(start="2020-1-2", end="2020-02-28")
    with pytest.raises(ValueError):
        l1_io.sql_trading_days(start="2020-01-02", end="2020-02-28", market="cn'; DROP TABLE x")
    statement = l1_io.sql_daily_bar(start="2020-01-01", end="2020-01-31")
    assert "BETWEEN '2020-01-01' AND '2020-01-31'" in statement
    assert "prev_close" in statement
    assert "limit_up" in statement
    assert "limit_down" in statement
    minimal = l1_io.sql_daily_bar_price_reference(
        start="2020-01-01", end="2020-01-31"
    )
    assert "prev_close" in minimal
    assert "volume" in minimal
    assert "total_turnover" not in minimal
    assert "limit_up" not in minimal

    default_instruments = l1_io.sql_instruments_latest(end="2026-06-30")
    shanghai_instruments = l1_io.sql_instruments_latest(
        end="2026-06-30", exchange="XSHG"
    )
    assert "exchange = 'XSHE'" in default_instruments
    assert "exchange = 'XSHG'" in shanghai_instruments
    with pytest.raises(ValueError, match="unsupported exchange"):
        l1_io.sql_instruments_latest(end="2026-06-30", exchange="XBSE")


def test_sse_instrument_cache_normalizes_only_xshg_ordinary_a_shares(
    tmp_path: Path,
) -> None:
    raw = pd.DataFrame(
        {
            "order_book_id": [
                "600000.XSHG",
                "688001.XSHG",
                "900901.XSHG",
                "510300.XSHG",
            ],
            "name": ["浦发银行", "华兴源创", "云赛B股", "沪深300ETF"],
            "exchange": ["XSHG"] * 4,
            "status": ["Active"] * 4,
            "board_type": ["MainBoard", "STAR", "BShare", "Fund"],
            "special_type": ["Normal"] * 4,
            "listed_date": ["1999-11-10", "2019-07-22", "1996-07-26", "2012-05-28"],
            "de_listed_date": ["0000-00-00"] * 4,
        }
    )
    calls: list[str] = []

    def runner(sql: str) -> pd.DataFrame:
        calls.append(sql)
        return raw

    path = tmp_path / "xshg.parquet"
    manifest = sse_instruments.build_sse_instrument_cache(
        path,
        end="2026-06-30",
        runner=runner,
        fetched_at="2026-08-19T01:02:03+00:00",
    )

    cached = pd.read_parquet(path)
    assert cached["code"].tolist() == ["600000", "688001"]
    assert set(cached["exchange"]) == {"XSHG"}
    assert set(cached["security_type"]) == {"CS"}
    assert manifest["row_count"] == 2
    assert len(str(manifest["sha256"])) == 64
    assert len(calls) == 1 and "exchange = 'XSHG'" in calls[0]

    again = sse_instruments.build_sse_instrument_cache(
        path,
        end="2026-06-30",
        runner=lambda _sql: (_ for _ in ()).throw(AssertionError("queried")),
    )
    assert again["sha256"] == manifest["sha256"]


def test_l1_turnover_rate_uses_same_day_circulation_a_not_amount_or_free_float():
    raw = pd.DataFrame(
        {
            "order_book_id": ["000001.XSHE", "300001.XSHE"],
            "date": ["2026-03-23", "2026-03-23"],
            "volume": ["500000", "250000"],
            "circulation_a": ["100000000", "50000000"],
        }
    )

    result = build_turnover_rate(raw)

    assert result.to_dict("records") == [
        {"code": "000001", "date": "2026-03-23", "turnover_rate": 0.005},
        {"code": "300001", "date": "2026-03-23", "turnover_rate": 0.005},
    ]
    statement = l1_io.sql_turnover_rate(start="2026-03-23", end="2026-03-27")
    assert "FROM daily_bar b" in statement
    assert "LEFT JOIN share_structure s" in statement
    assert "b.order_book_id = s.order_book_id" in statement
    assert "b.`date` = s.`date`" in statement
    assert "b.volume" in statement
    assert "s.circulation_a" in statement
    assert "free_circulation" not in statement
    assert "total_turnover" not in statement


def test_l1_turnover_rate_fails_closed_on_duplicate_join_rows():
    raw = pd.DataFrame(
        {
            "order_book_id": ["000001.XSHE", "000001.XSHE"],
            "date": ["2026-03-23", "2026-03-23"],
            "volume": ["500000", "500000"],
            "circulation_a": ["100000000", "100000000"],
        }
    )

    with pytest.raises(L1SchemaError, match="duplicate"):
        build_turnover_rate(raw)
