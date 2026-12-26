import json
from datetime import date
from decimal import Decimal

import pytest

from .day_source import INDEX, RQSource, read_day
from .prior import load_for_join, previous_day, publish, simulate_prior

D = date(2024, 9, 30)
P = date(2024, 9, 27)


def sample(day, kind="weights"):
    assert kind == "weights"
    return {
        "date": day.isoformat(),
        "kind": kind,
        "index": INDEX,
        "provider": "index_weights_ex",
        "response_shape": "dated_weight_table",
        "response_date": day.isoformat(),
        "request_start": day.isoformat(),
        "request_end": day.isoformat(),
        "code_space": "exchange",
        "sha256": "a" * 64,
        "weight_unit": "fraction",
        "weight_unit_basis": "project_assumption",
        "data": [
            {"order_book_id": code, "weight": weight}
            for code, weight in (
                ("600001.XSHG", "0.50000000009"),
                ("000001.XSHE", "0.4"),
                ("000002.XSHE", "0"),
                ("920001.BJSE", "0.08"),
            )
        ],
    }


def test_dates_and_future_poison():
    assert [previous_day(date(2024, 9, d)).day for d in [25, 26, 27, 30]] == [
        24,
        25,
        26,
        27,
    ]
    seen = []

    def load(day):
        seen.append(day)
        assert day == P
        return sample(day)

    assert simulate_prior(D, load)["summary"]["asof"] == P.isoformat()
    for invalid in [date(2024, 9, 24), date(2024, 9, 29), date(2025, 10, 1)]:
        with pytest.raises(ValueError):
            simulate_prior(invalid, load)
    assert seen == [P]
    with pytest.raises(ValueError):
        simulate_prior(D, lambda _: sample(D))


def test_raw_targets_cash_and_no_inventory():
    j = simulate_prior(D, sample)
    r = j["summary"]
    assert not r["formal_eligible"] and r["simulation_ready"]
    assert r["stock_fen"] == 8730000000 and r["cash_fen"] == 1270000000
    assert r["other_unallocated_fen"] == "776000000.00"
    assert Decimal(r["gap_fen"]) + Decimal(r["rounding_fen"]) == 194000000
    assert r["quality"]["zero"] == 1 and r["inventory"] is None
    assert r["published"] is r["received"] is None
    assert r["quality"]["full_index_complete"] is None
    assert {x["code"]: x["target_fen"] for x in j["targets"]} == {
        "600001": 4850000000,
        "000001": 3880000000,
        "000002": 0,
    }


def test_total_excess_and_budget_excess_are_distinct():
    item = sample(P)
    item["data"][0]["weight"] = "0.54"
    row = simulate_prior(D, lambda _: item)["summary"]
    assert Decimal(row["excess_fen"]) == 194000000
    assert row["simulation_ready"] and row["cash_fen"] >= 300000000
    item["data"][0]["weight"] = "0.61"
    j = simulate_prior(D, lambda _: item)
    assert not j["summary"]["simulation_ready"] and not j["targets"]
    assert j["summary"]["cash_fen"] == 10000000000


@pytest.mark.parametrize(
    "field,bad", [("order_book_id", "000001.XSHE"), ("weight", "-1"), ("weight", "NaN")]
)
def test_invalid_slice_quarantined(field, bad):
    doc = sample(P)
    doc["data"][0][field] = bad
    j = simulate_prior(D, lambda _: doc)
    assert not j["targets"] and j["summary"]["cash_fen"] == 10000000000


def test_partition_to_join_reentry_and_poison(tmp_path):
    cache = tmp_path / "cache"
    out = tmp_path / "out"
    for d in (24, 25, 26, 27):
        read_day(cache, date(2024, 9, d), "weights", sample, archive=False)
    path = publish(cache, out, "offline")
    raw = path.read_bytes()
    assert b"600001.XSHG" not in raw and b'"code":' not in raw
    assert publish(cache, out, "offline").read_bytes() == raw
    summary = json.loads(raw)
    assert summary["formal_days"] == 0 and summary["simulation_days"] == 4
    first = summary["days"][0]
    digest = first["target_sha256"]
    decision = date(2024, 9, 25)
    for poison in (cache, out):
        for f in poison.rglob("*.json"):
            if "2024-09-27" in f.parts:
                f.write_bytes(b"invalid")
    a = load_for_join(out, decision, digest)
    assert a["amounts_fen"][("XSHE", "000001")] == 3880000000
    assert sum(a["amounts_fen"].values()) + a["cash_fen"] == 10000000000
    assert a["inventory"] is None and not a["formal_eligible"]
    with pytest.raises(ValueError):
        load_for_join(out, D, digest)
    with pytest.raises(ValueError):
        load_for_join(out, decision, "0" * 64)
    with pytest.raises(ValueError):
        publish(cache, out, "offline")


def test_prior_source_guard(tmp_path):
    src = RQSource(tmp_path, 625000, window="september")
    for bad in [date(2025, 6, 12), D, date(2024, 9, 28)]:
        with pytest.raises(ValueError):
            src(bad, "weights")
    assert not list(tmp_path.iterdir())


def test_native_four_slices_once_and_signed_join(tmp_path, monkeypatch):
    from .test_native import Client, Frame

    client = Client()
    monkeypatch.setattr(
        Frame,
        "reset_index",
        lambda self: {
            "date": [self.day] * 2,
            "order_book_id": ["300001.XSHE", "688001.XSHG"],
            "weight": ["0.1", "0.9"],
        },
    )
    monkeypatch.setattr(RQSource, "_prepare", lambda self: (client, 4000000))
    monkeypatch.setattr(RQSource, "_remaining", lambda self: 3990000)
    cache = tmp_path / "cache"
    out = tmp_path / "out"
    raw = publish(cache, out, "rq").read_bytes()
    assert publish(cache, out, "rq").read_bytes() == raw
    assert client.calls == ["2024-09-24", "2024-09-25", "2024-09-26", "2024-09-27"]
    for summary in json.loads(raw)["days"]:
        assert summary["by_exchange"]["XSHG"]["target_fen"] == 8730000000
        assert summary["by_exchange"]["XSHE"]["target_fen"] == 970000000
        assert summary["quota_prechecked"] and not summary["formal_eligible"]
        a = load_for_join(
            out, date.fromisoformat(summary["date"]), summary["target_sha256"]
        )
        assert a["cash_fen"] == 300000000


def test_missing_and_false_units(tmp_path):
    assert (
        simulate_prior(D, lambda day: None)["summary"]["blocked"] == "missing_weights"
    )
    doc = sample(P)
    doc["weight_unit"] = "percent"
    assert not simulate_prior(D, lambda day: doc)["targets"]
