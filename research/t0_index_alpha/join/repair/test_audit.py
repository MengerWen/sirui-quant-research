"""Quantity-only fixtures. Fixed order records exercise no ranking, PnL or matching."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from research.t0_index_alpha.ledger import run

from .. import agreement_feed as feed
from .. import score_gate as sg
from . import audit as a

A, B, C = "000001", "000002", "300001"


def fixed_order(c, kind, n, filled):
    return {
        "code": c,
        "leg_id": c,
        "kind": kind,
        "side": "buy" if kind == "open" else "sell",
        "qty": n,
        "confirmed_qty": filled,
        "cancelled": n - filled,
        "report": {"fills": [{"qty": filled}] if filled else []},
        "order_id": kind + c,
        "reject": "",
    }


def fixture(root):
    def change(row, pre):
        if pre and row["date"] == feed.DAYS[1] and row["decision_ns"] == feed.CUTS[0]:
            if row["code"] == A:
                row.update(reason="same_r", strength=None, window_sha256=None)
            if row["code"] == C:
                row.update(
                    reason="missing", book=None, strength=None, window_sha256=None
                )

    inputs = sg.fixture(root / "inputs", change_feed=change)
    src = inputs.market
    _, seed = feed.initialize(src)
    old = root / "old"
    old.mkdir()
    docs = []
    records = []
    before = {}
    for day, after, requests in zip(
        feed.DAYS,
        ({A: 100, B: 250, C: 100}, {A: 100, B: 150, C: 100}, {B: 50}, {B: 50}),
        ({}, {B: 200}, {A: 100, B: 100, C: 100}, {}),
        strict=True,
    ):
        stream = iter(sg.Tables.read_pre(src.feed_root, day, src.pins(day)["pre"]))
        cuts = []
        for ns in feed.CUTS:
            rows = sg.Roster.bind_batch(
                None, None, ns, feed.batch(stream, day, ns, sg.PARENT)
            )
            quotes, _ = feed.snapshot(rows)
            cuts.append({"decision_ns": ns, "quotes": quotes})
        orders = (
            [fixed_order(c, "open", 300, n) for c, n in after.items()]
            if not before
            else [
                fixed_order(c, "repair", n, before[c] - after.get(c, 0))
                for c, n in requests.items()
            ]
        )
        plan = {
            "exits": [
                {
                    "code": c,
                    "leg_id": c,
                    "closable": qty,
                    "planned": requests.get(c, 0),
                    "depth": 200,
                }
                for c, qty in before.items()
            ],
            "submitted": [o for o in orders if o["kind"] == "repair"],
        }
        cuts[0]["plans"] = dict.fromkeys(a.OLD, plan)
        shares = seed.shares.copy()
        for c, n in after.items():
            shares[c] += n
        state = {
            "date": day,
            "shares": shares,
            "legs": {
                c: {"side": "buy", "code": c, "remaining_shares": n}
                for c, n in after.items()
            },
        }
        metrics = {
            k: {"filled": sum(o["confirmed_qty"] for o in orders if o["kind"] == k)}
            for k in ("open", "repair", "close")
        }
        metrics["remaining_shares"] = sum(after.values())
        metrics["repair"]["requested"] = sum(requests.values())
        doc = {
            "synthetic": True,
            "summary": {"date": day},
            "cuts": cuts,
            "pins": [
                src.pins(day),
                None,
                inputs.usable_pins[day],
                inputs.pair_pins[day],
            ],
            "accounts": {
                key: {"orders": orders, "state": state, "metrics": metrics}
                for key in a.OLD
            },
        }
        run.publish(old / (day + ".json"), doc)
        records.append({"date": day, "sha256": run.digest(doc)})
        docs.append(doc)
        before = after
    run.publish(
        old / "receipt.json",
        {
            "synthetic": True,
            "trading_eligible": False,
            "initial_sha256": src.initial_sha256,
            "days": records,
        },
    )
    return {
        "inputs": inputs,
        "baseline": old,
        "output": root / "audit",
        "receipt_pin": feed.prior.digest(old / "receipt.json"),
        "expected": None,
        "injected": sg.READERS,
    }, docs


def test_legacy_summary_and_reentry(tmp_path, monkeypatch):
    args, _ = fixture(tmp_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected execution data")

    monkeypatch.setattr(sg.Tables, "read_post", staticmethod(forbidden))
    result, days = a.inspect_series(**args)
    assert days == list(feed.DAYS)
    assert result["orders_sent"] == 0 and result["missed_fills"] is None
    assert result["unsubmitted"] == 6 * 350
    assert result["reasons"] == {
        "depth": 300,
        "no_book": 600,
        "signal_blocked_valid_book": 600,
        "lot": 600,
    }
    second = result["days"][1]
    assert second["pre"]["valid_book_suppressed"] == 1
    for name in a.OLD:
        row = second["accounts"][name]
        assert (
            row["prior_qty"],
            row["requested"],
            row["repaired"],
            row["remaining"],
        ) == (450, 200, 100, 350)
        assert row["abnormal_with_valid_book"] == {"same_r": 100}
        assert row["gap"] == sum(row["reasons"].values()) == 250
    assert all(
        c.encode() not in run.encode(result)
        for c in ("leg_id", "order_id", "book_sha256")
    )
    monkeypatch.setattr(run, "publish", forbidden)
    assert a.inspect_series(**args) == (result, [])


def test_interruption_and_corrupt_day(tmp_path, monkeypatch):
    args, docs = fixture(tmp_path)
    commit = run.publish

    def crash(path, data):
        if path.stem == feed.DAYS[2]:
            raise OSError("interrupted")
        commit(path, data)

    with monkeypatch.context() as m:
        m.setattr(run, "publish", crash)
        with pytest.raises(OSError, match="interrupted"):
            a.inspect_series(**args)
    assert a.inspect_series(**args)[1] == list(feed.DAYS[2:])
    commit(args["baseline"] / (feed.DAYS[0] + ".json"), dict(docs[0], synthetic=False))
    with pytest.raises(ValueError, match="digest"):
        a.inspect_series(**args)


@pytest.mark.parametrize(
    "target", ["position", "leg", "cancelled", "fill", "day", "request"]
)
def test_inconsistent_quantities_stop(tmp_path, target):
    _, docs = fixture(tmp_path)
    prior = {k: v["state"] for k, v in docs[0]["accounts"].items()}
    old = deepcopy(docs[1])
    acct = old["accounts"][a.OLD[0]]
    if target == "position":
        acct["state"]["shares"][B] += 1
    if target == "leg":
        acct["state"]["legs"][B]["remaining_shares"] -= 1
    if target == "cancelled":
        acct["orders"][0]["cancelled"] -= 1
    if target == "fill":
        acct["orders"][0]["report"]["fills"][0]["qty"] += 1
    if target == "day":
        acct["state"]["date"] = feed.DAYS[2]
    if target == "request":
        old["cuts"][0]["plans"][a.OLD[0]]["submitted"] = []
    with pytest.raises(ValueError):
        a.audit_day(feed.DAYS[1], prior, old, {}, SimpleNamespace(date=feed.DAYS[1]))


def test_reasons_require_distinct_evidence():
    d = feed.DAYS[1]
    row = {"code": A, "exchange": "XSHE", "date": d, "decision_ns": feed.CUTS[0]}
    frame = sg.gate.frame(d, A, feed.CUTS[0], True)
    b, reason = feed.book(row, frame, True)
    assert not reason
    market = SimpleNamespace(up={A: 11}, down={A: 9})

    def classify(pre, planned=0, rejected=False):
        return a.classify(
            {"code": A},
            250,
            0,
            pre,
            market,
            5000,
            {"closable": 250, "code": A, "planned": planned, "depth": 200},
            rejected,
        )

    assert classify(None) == {"unproven": 250}
    assert classify((b, "", "same_r", False))["signal_blocked_valid_book"] == 200
    assert classify((b, "", "ok", True), 200)["unproven"] == 200
    assert classify((b, "", "ok", True), 200, True)["other_restriction"] == 200
    bad = feed.book(row, dict(frame, received_ns=feed.CUTS[0]), True)
    assert classify((*bad, "same_r", False)) == {"invalid_book": 250}
    market.up = {}
    assert classify((b, "", "same_r", False)) == {"unproven": 250}


@pytest.mark.parametrize("field", ["code", "duplicate", "swapped", "pre", "quantity"])
def test_wrong_identity_preserves_neither_proof_nor_aggregate(tmp_path, field):
    args, docs = fixture(tmp_path)
    day = feed.DAYS[1]
    doc = docs[1]
    plan = doc["cuts"][0]["plans"][a.OLD[0]]
    if field == "code":
        plan["submitted"] = [dict(plan["submitted"][0], code=C)]
    if field == "duplicate":
        plan["submitted"] *= 2
    if field == "swapped":
        shares = doc["accounts"][a.OLD[0]]["state"]["shares"]
        shares[A] -= 100
        shares[B] += 100
    if field == "pre":
        doc["cuts"][0]["quotes"][A]["book_reason"] = ""
    if field == "quantity":
        doc["accounts"][a.OLD[0]]["orders"][0]["confirmed_qty"] = -1
    path = args["baseline"] / "receipt.json"
    receipt = a.read(path)
    run.publish(args["baseline"] / (day + ".json"), doc)
    receipt["days"][1]["sha256"] = run.digest(doc)
    run.publish(path, receipt)
    args["receipt_pin"] = feed.prior.digest(path)
    with pytest.raises(ValueError):
        a.inspect_series(**args)


def test_changed_checkpoint_is_not_replaced(tmp_path):
    args, _ = fixture(tmp_path)
    a.inspect_series(**args)
    path = args["output"] / (feed.DAYS[1] + ".json")
    run.publish(path, {"unsubmitted": 0})
    with pytest.raises(ValueError, match="digest"):
        a.inspect_series(**args)
    assert a.read(path) == {"unsubmitted": 0}
