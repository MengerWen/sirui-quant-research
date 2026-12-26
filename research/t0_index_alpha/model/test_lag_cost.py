from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from . import cost_bridge as cb
from . import lag_cost as lc
from . import lag_host as host
from .frozen_rank import fingerprint


def test_adjacent_session_and_missing_previous_archive():
    days = ["2024-12-13", "2024-12-16", "2024-12-17", "2024-12-18"]
    rows = {
        d: {"source": "range", "prior": p, "status": "proxy"}
        for d, p in zip(days, ["2024-12-12", *days[:-1]])
    }
    cal = lc.calendar(rows, {days[0], days[2]})
    assert cal[days[1]]["lag"] and not cal[days[2]]["lag"]
    with pytest.raises(ValueError):
        lc.lagged(days[2], cal, days[0], {}, set())
    with pytest.raises(ValueError):
        lc.lagged(days[1], cal, days[1], {}, set())
    assert lc.coverage(cal)["range"]["lag_archive"] == 2
    rows[days[2]]["prior"] = days[0]
    with pytest.raises(ValueError):
        lc.calendar(rows, set())
    with pytest.raises(ValueError):
        lc.calendar({"2025-10-01": {}}, set())


def test_cost_ready_and_prediction_causality():
    d = lc.D
    v = {
        "unlock_ns": d - 5,
        "received_ns": d - 3,
        "feature_ns": d - 2,
        "prediction_ns": d - 1,
        "rank_ns": d,
        "cost_ready_ns": d,
    }
    assert lc.clock(**v) == "ordered"
    assert lc.clock(**{**v, "unlock_ns": d}) == "invalid_order"
    assert lc.clock(**{**v, "cost_ready_ns": d + 1}) == "invalid_order"
    assert lc.clock(**{**v, "prediction_ns": None}) == "unknown"
    v.update(unlock_ns=d, feature_ns=d, prediction_ns=d)
    assert lc.clock(**v) == "same_tick"
    assert lc.clock(**{**v, "rank_ns": d + 1}) == "requires_new_decision_and_execution"


def test_signed_components_and_nonidentification():
    plan, _, _ = cb.synthetic("2024-12-16", "2024-12-13")
    cells, refs = host.synthetic_cost(plan, inputs=True)
    rows = host.daily(cells, refs)
    assert len(rows) == 32
    for r in rows.values():
        assert r["boards"]["all"]["equal"]["principal"] == pytest.approx(0, abs=1e-7)

    # Same two daily nets and same aggregate spread, different matched spread.
    def account(s):
        mid = [m + x for m, x in zip((30, 50), s)]
        return (
            sum(mid),
            sum(s),
            [x - y for x, y in zip(mid, s)],
            s[0] * 0.25 + s[1] * 0.75,
        )

    a, b = account([2, 10]), account([10, 2])
    assert a[:3] == b[:3] and a[3] != b[3]
    cells[next(iter(cells))]["mid"] += 1
    with pytest.raises(ValueError):
        host.daily(cells, refs)


def test_previous_only_and_unobservable_exits():
    d, p = "2024-12-16", "2024-12-13"
    plan, scores, _ = cb.synthetic(d, p)
    alpha = dict.fromkeys(lc.inv.f.NEW, scores["values"])
    prior = {c: (0.0, 1.0, 2.0, 0.9, 5.9, -9.8) for c in plan["cap"]}
    removed = next(iter(prior))
    cal = {d: {"prior": p, "lag": True}}
    costs = lc.lagged(d, cal, p, prior, {removed})
    assert removed not in costs
    frozen = lc.freeze(plan, alpha, costs)
    digest = fingerprint(frozen)
    poisoned = lc.price(frozen, {}, set())
    assert all(r["net"] is None and r["missing"] == 1 for r in poisoned.values())
    assert fingerprint(frozen) == digest
    assert all(
        r["net"] is None
        for r in lc.price(lc.freeze(plan, alpha, {}), prior, set()).values()
    )
    assert lc.freeze(plan, alpha, costs) == frozen


def test_host_gate_resume_and_tamper(tmp_path, monkeypatch):
    axis = [(date(2024, 7, 1) + timedelta(days=i)).isoformat() for i in range(156)]
    dates = [axis[0], axis[-2], axis[-1]]
    base = tmp_path / "output"
    calendar = {
        day: {
            "prior": axis[i - 1] if i else "2024-06-28",
            "source": "range",
            "status": "proxy" if day in dates else "unknown",
        }
        for i, day in enumerate(axis)
    }
    refs = {}
    for d in dates:
        plan, scores, _ = cb.synthetic(d, calendar[d]["prior"])
        plan["axis_sha256"] = "synthetic"
        cells, refs[d] = host.synthetic_cost(plan, inputs=True)
        h = cb.immutable(base / "plans" / (d + ".json"), {"data": plan})
        result = cb.immutable(
            base / "days" / (d + ".json"),
            {"data": {"date": d, "plan": h, "cells": cells}},
        )
        calendar[d].update(plan_sha256=h, result_sha256=result)
    targets = {
        k: dict.fromkeys(
            ("first154", "last154", "all", "00", "30"),
            row["boards"]["all"]["equal"]["net"],
        )
        for k, row in host.daily(cells, refs[d]).items()
    }
    for k, row in host.daily(cells, refs[d]).items():
        for b in lc.inv.f.BOARDS:
            targets[k][b] = row["boards"][b]["equal"]["net"]
    bundle = {
        "reference": refs,
        "targets": targets,
        "registration": {"calendar": calendar, "days": dates, "gate": dates[:2]},
    }
    monkeypatch.setattr(host, "bind", lambda *_: bundle)
    monkeypatch.setattr(host.inv, "ROOT", tmp_path)
    monkeypatch.setattr(
        host,
        "checked_inputs",
        lambda _: (
            {d: {"keys_sha256": "synthetic"} for d in dates},
            dict.fromkeys(dates),
        ),
    )
    monkeypatch.setattr(
        host.inv.f,
        "scores",
        lambda *_: (
            SimpleNamespace(
                to_dict=lambda: dict.fromkeys(lc.inv.f.NEW, scores["values"])
            ),
            None,
            None,
        ),
    )
    monkeypatch.setattr(
        host.inv.w,
        "cache",
        lambda *_: ({c: (0.0, 1.0, 2.0, 0.9, 5.9, -9.8) for c in plan["cap"]}, set()),
    )
    pin = fingerprint(bundle)
    gate = host.run(tmp_path, pin, "gate")
    assert host.run(tmp_path, pin, "gate") == gate
    with pytest.raises(ValueError):
        host.run(tmp_path, pin, "full", "0" * 64)
    full = host.run(tmp_path, pin, "full", gate)

    def fail(*args):
        raise AssertionError("already complete")

    monkeypatch.setattr(host.inv.f, "scores", fail)
    assert host.run(tmp_path, pin, "full", gate) == full
    assert host.run(tmp_path, pin, "verify", gate) == full
    assert host.read_orders(tmp_path, full, dates[-1])["clock"] == "unknown"
    assert host.read_orders(tmp_path, full, dates[0]) is None
    (tmp_path / "host" / "day" / (dates[-1] + ".json")).write_bytes(b"{}")
    with pytest.raises(ValueError):
        host.run(tmp_path, pin, "verify", gate)
