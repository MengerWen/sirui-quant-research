"""Synthetic L1 pages through the historical and extended roster consumers."""

from datetime import date, timedelta

import pandas as pd
import pytest

from . import prior_roster as r
from .test_reference import fail


def page(table, *, day, lower, upper, exchange, columns, timeout_s, telemetry):
    assert (lower, upper) in r.ref.RANGES[exchange] and day in r.GATE.values()
    assert timeout_s == 20 and table == "instrument_daily" and columns == r.ref.MASTER
    codes = {
        "600000": ["600001"],
        "688000": ["688001"],
        "000000": ["000001", "000002", "000003", "000004"],
        "300000": ["300114", "302132", "301002"],
    }[lower]
    rows = [
        (
            code + "." + exchange,
            day,
            exchange,
            "Suspended" if code == "000001" else "Delisted",
            "2025-10-01" if code == "000004" else "2010-01-04",
            {"000002": day, "000003": "2020-05-01"}.get(code, "0000-00-00"),
        )
        for code in codes
    ]
    telemetry(
        {
            "status": "complete",
            "seconds": 0.1,
            "query_count": 1,
            "bytes_read": 35,
            "read_rows": len(rows),
            "retained_rows": len(rows),
            "exchange": exchange,
            "lower": lower,
            "upper": upper,
            "table": table,
            "date": day,
            "sql_sha256": r.sha(r.page_sql(day, exchange, lower, upper).encode()),
        }
    )
    return pd.DataFrame(rows, columns=columns)


@pytest.fixture
def batch(tmp_path, monkeypatch):
    base = tmp_path / "w7"
    receipt = r.w7.run(base, r.W7_REV, page)
    monkeypatch.setattr(r, "OLD", base)
    monkeypatch.setattr(r, "W7_PIN", receipt)
    return tmp_path / "w14"


def test_calendar():
    assert len(r.projection.DAYS) == 308
    assert r.previous("2024-07-01") == "2024-06-28"
    assert r.previous("2024-09-30") == "2024-09-27"
    assert r.previous("2024-10-08") == "2024-09-30"
    for s in ["2024-09-29", "2024-10-01", "2024-06-28", "2025-10-01", "20240930"]:
        with pytest.raises(ValueError):
            r.previous(s)
    start = date(2024, 1, 2)
    weekdays = [
        str(start + timedelta(days=i))
        for i in range(179)
        if (start + timedelta(days=i)).weekday() < 5
    ]
    calendar = weekdays[:1] + weekdays[-116:] + list(map(str, r.projection.DAYS))
    assert r.previous("2024-07-01", calendar) == "2024-06-28"
    calendar[116] = "2024-06-29"
    with pytest.raises(ValueError):
        r.previous("2024-07-01", calendar)


def test_reentry_and_binding(batch, monkeypatch):
    calls = []

    def track(*args, **kw):
        calls.append(kw["day"])
        return page(*args, **kw)

    original = r.publish

    def interrupt(path, value):
        if path.name == "receipt.json" and path.parent.name == "2024-08-30":
            raise InterruptedError
        original(path, value)

    monkeypatch.setattr(r, "publish", interrupt)
    with pytest.raises(InterruptedError):
        r.run(batch, "v1", track)
    assert not (batch / "batch.json").exists()
    monkeypatch.setattr(r, "publish", original)
    pin = r.run(batch, "v1", track)
    assert calls == [d for d in r.NEW.values() for _ in range(4)]
    assert r.run(batch, "v1", fail) == pin == r.run(batch, "v1", None, pin)
    report = r.read(batch / "batch.json", pin)[0]
    assert report["formal_days"] == 0
    for day, row in report["days"].items():
        assert (
            row["count"] == 5
            and row["total"] == 7
            and row["markets"] == {"XSHG": 2, "XSHE": 3}
        )
        assert row["expired_after_prior"] == row["excluded_wrong_period"] == 1
        assert row["outside_listing"] == 2 and not row["trading_eligible"]
        doc = r.read(batch / day / "roster.json", row["roster_sha256"])[0]
        assert doc["available_ns"] is None and set(doc["sigma_bp"].values()) == {None}
        assert "000001" in doc["sigma_bp"] and "000002" not in doc["sigma_bp"]
        assert ("300114" in doc["sigma_bp"]) == (day < "2025-02-17")
        assert ("302132" in doc["sigma_bp"]) == (day >= "2025-02-17")
        assert row["codes_sha256"] == r.codes_digest(list(doc["sigma_bp"]))
    with pytest.raises(ValueError):
        r.run(batch, "v1", None, "f" * 64)
    with pytest.raises(ValueError):
        r.run(batch, "v2", fail)
    first = batch / "2024-07-09" / "parent.json"
    first.write_bytes(first.read_bytes() + b" ")
    with pytest.raises(ValueError):
        r.run(batch, "v1", fail, pin)


def test_factor_rejects_unproven_clock(batch):
    from factor import day_intents as factor

    pin = r.run(batch, "v1", page)
    day = "2024-09-30"
    item = r.read(batch / "batch.json", pin)[0]["days"][day]
    manifest = batch / day / "manifest.json"
    r.publish(
        manifest,
        {
            "date": day,
            "version": factor.VERSION,
            "spec": factor.SPEC,
            "producer": "a" * 40,
            "roster": item["roster_sha256"],
            "markets": {"XSHG": {}, "XSHE": {}},
        },
    )
    with pytest.raises(ValueError, match="全市场日期有效名册"):
        factor.inputs(batch, day, r.ref.digest(manifest))


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_date",
        "missing_page",
        "wrong_market",
        "stale_only",
        "no_board",
        "bad_sql",
        "late_page",
    ],
)
def test_before_publication(tmp_path, fault):
    def poisoned(*args, **kw):
        emit = kw["telemetry"]

        def hook(row):
            if fault == "bad_sql":
                row["sql_sha256"] = "a" * 64
            if fault == "late_page":
                row["date"] = "2025-10-01"
            if fault != "missing_page":
                emit(row)

        kw["telemetry"] = hook
        df = page(*args, **kw)
        if fault == "wrong_date":
            df.loc[0, "date"] = "2025-10-01"
        if fault == "wrong_market":
            df.loc[0, "exchange"] = "XSHE"
        if fault == "no_board" and kw["lower"] == "688000":
            df.loc[0, "de_listed_date"] = "2023-01-01"
        if fault == "stale_only" and kw["lower"] == "300000":
            df.loc[0, "de_listed_date"] = "2023-01-01"
        return df

    with pytest.raises((ValueError, r.l1_io.L1QueryError)):
        r.source_path(tmp_path, "2024-07-08", poisoned, "v1", tmp_path / "day")
    assert not list(tmp_path.glob("*.json"))


def test_lifetime_budget_and_scope(tmp_path):
    for i in range(32):
        (tmp_path / f"attempt-{i:02}.txt").touch()
    with pytest.raises(ValueError, match="budget"):
        r.fetch("2024-07-08", tmp_path, "v1", fail)
    for prior in ["2024-09-24", "2024-07-09", "2025-10-01"]:
        with pytest.raises(ValueError, match="fetch"):
            r.fetch(prior, tmp_path, "v1", fail)
    with pytest.raises(ValueError, match="reference day"):
        r.ref.fetch_master("2024-07-08", {}, fail)
