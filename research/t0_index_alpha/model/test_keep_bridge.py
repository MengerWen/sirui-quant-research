"""Synthetic only. Read the same signed-order envelope as the original host."""

import copy
import math

import pytest

from . import keep_bridge as bridge
from . import keep_orders as ko

cb, inv = ko.cb, ko.inv
D, P = "2024-12-17", "2024-12-16"


def frozen():
    plan, scores, _ = cb.synthetic(D, P)
    costs = {c: (30 if c.endswith("02") else 0) for c in plan["cap"] if c != "000001"}
    return plan, ko.host.lc.freeze(
        plan, dict.fromkeys(inv.f.NEW, scores["values"]), costs
    )


def test_read_intent_and_plan_without_outcome(tmp_path):
    plan, orders = frozen()
    axis = {
        P: {"prior": "2024-12-13", "source": "range", "status": "proxy"},
        D: {"prior": P, "source": "range", "status": "proxy"},
    }
    reg = {"calendar": axis, "days": [P, D]}
    filename = D + ".json"
    axis[D]["plan_sha256"] = cb.immutable(tmp_path / "plans" / filename, {"data": plan})
    pin = cb.immutable(
        tmp_path / "host/intent" / filename,
        {"day": D, "bundle": "signed", "orders": orders},
    )
    full = cb.immutable(
        tmp_path / "host/full.json", {"bundle": "signed", "intents": {D: pin}}
    )

    def read():
        return ko.read_day(D, tmp_path, tmp_path, reg, full)

    result = read()
    assert len(result) == 48
    expected = {"items": {}}
    for k, books in result.items():
        panels = expected["items"][k] = {}
        for board in ko.host.lc.BOARDS:
            totals = ko.totals(books, board)
            n = totals["B"][0]
            panels[board] = {
                "counts": [n, n - totals["C"][0]],
                "books": {s: [v[1], None] for s, v in totals.items()},
            }
    ko.verify_totals(result, expected)
    panels["all"]["books"]["A"][0] += 1
    with pytest.raises(ValueError):
        ko.verify_totals(result, expected)
    for key, item in result.items():
        hole = orders["orders"][key]["missing"]
        assert hole == ["000001"]
        assert item["A"] == {**item["C"], hole[0]: item["B"][hole[0]]}
        assert ko.totals(item)["A"][0] == len(item["B"])
    (tmp_path / "host/day").mkdir()
    (tmp_path / "host/day" / filename).write_bytes(b"future poison")
    assert read() == result
    axis[D]["prior"] = "2024-12-13"
    with pytest.raises(ValueError):
        read()
    axis[D]["prior"] = P
    (tmp_path / "host/intent" / filename).write_bytes(b"bad")
    with pytest.raises(ValueError):
        read()


def test_duplicate_overlap_and_budget():
    plan, f = frozen()
    item = next(iter(f["orders"].values()))

    def make(row):
        return ko.compose(row["gross"], plan["cap"], 2550000, row)

    for x in ("duplicate", "overlap", "cap", "budget"):
        row = copy.deepcopy(item)
        if x == "duplicate":
            row["missing"] *= 2
        elif x == "overlap":
            row["paired"][1][row["missing"][0]] = 1.0
        elif x == "cap":
            row["gross"][row["missing"][0]] = 300001.0
        else:
            row["gross"] = {c: 300000.0 for c in list(plan["cap"])[:9]}
        with pytest.raises(ValueError):
            make(row)


def test_common_scale_can_move_principal_across_boards():
    base = {"000001": 400.0, "300001": 600.0}
    cap = {**base, "000002": 500.0, "300002": 300.0}
    row = {
        "gross": base,
        "missing": [],
        "paired": ko.host.lc.net_rank.paired(base, {"000002": 500.0, "300002": 300.0}),
        "added": ["000002", "300002"],
        "displaced": sorted(base),
        "board": {
            b: {"slots": 1, "missing_head": 0, "known_slots": 1} for b in inv.f.BOARDS
        },
    }
    assert ko.compose(base, cap, 2550000, row)["A"]["000002"] == 500
    row["paired"][0] = {"000001": 400.0, "300001": 400.0}
    with pytest.raises(ValueError):
        ko.compose(base, cap, 2550000, row)


def test_reverse_scaling_and_zero_coverage():
    pr = {
        "principal": 120.0,
        "original_net": 13.0,
        "allocated": 2,
        "missing_prior": 1,
        "covered_slots": 1,
        "covered_principal": 100.0,
        "missing_prior_cash": 20.0,
        "paired_principal": 80.0,
        "scaled_out": 20.0,
        "missing_outcome": 0,
    }
    r = {
        "comparable": 1,
        "missing_old": 0,
        "missing_new": 0,
        "slots": 2,
        "eligible": 1,
        "holes": 1,
        "new": 1,
        "displaced": 1,
        "gross": 8.0,
        "ranked": 12.0,
        "net": 4.0,
        "missing_prior_cash": 20.0,
        "principal_old": 80.0,
        "principal_new": 80.0,
    }
    books, parts = bridge.restore(pr, r, 0.8)
    assert books == {"A": [100.0, 15.0], "B": [120.0, 13.0], "C": [80.0, 12.0]}
    assert parts["excluded_net"] == 3 and parts["removed_net"] == 2
    assert bridge.contrast(books["A"], books["B"], "matched")[2] == pytest.approx(
        15 - 13 * 100 / 120
    )
    with pytest.raises(ValueError):
        bridge.restore(pr, dict(r, missing_new=1), 0.8)
    zero = dict(
        pr,
        principal=20.0,
        allocated=1,
        covered_slots=0,
        covered_principal=0.0,
        paired_principal=0.0,
        scaled_out=0.0,
    )
    blank = dict(
        r,
        slots=1,
        eligible=0,
        new=0,
        displaced=0,
        gross=0.0,
        ranked=0.0,
        net=0.0,
        principal_old=0.0,
        principal_new=0.0,
    )
    assert bridge.restore(zero, blank, 0.8)[0]["A"] == [20.0, 13.0]


def test_no_archive_unknown_and_off():
    plan, intent = frozen()
    row = {"lag": False, "prior": P, "has_weight": True, "today": True}
    books = ko.from_intent(D, row, plan, None)
    assert all(m["A"] == m["B"] and m["C"] is None for m in books.values())
    with pytest.raises(ValueError):
        ko.from_intent(D, row, plan, intent)
    assert bridge.contrast(None, [10, 3], "own") is None
    assert bridge.contrast([10, 3], [0, 0], "matched") is None
    stats = bridge.stats({D: None, P: [10, 7, 3]}, [D, P])
    assert stats["days"] == stats["missing"] == 1
    assert math.isclose(stats["extra_left_bp"], 3000)


def test_same_aggregates_cannot_prove_disjoint_keys():
    # Duplicate exposure on the reserved stock has the same cash and marked net.
    def summary(m):
        return (len(m), sum(m.values()), sum(v * 0.001 for v in m.values()))

    hole = {"000001": 10}
    other = {"000002": 10}
    assert summary(other) == summary(hole)
    assert len(hole | other) == 2 and len(hole | hole) == 1


def test_immutable_restart(tmp_path):
    target = tmp_path / "day.json"
    h = cb.immutable(target, {"a": 1})
    before = target.stat().st_mtime_ns
    (tmp_path / "uncommitted.tmp").write_bytes(b"{")
    assert cb.immutable(target, {"a": 1}) == cb.immutable(target, {"a": 1}, True) == h
    assert target.stat().st_mtime_ns == before
    with pytest.raises(ValueError):
        cb.immutable(target, {"a": 2})
