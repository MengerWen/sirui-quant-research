"""No market inputs. Exercise the same allocation, pricing and recovery code."""

import copy

import pytest

from . import hold_bridge as h
from . import hold_review as review
from .test_keep_bridge import frozen


def sample(lag=True):
    plan, intent = frozen()
    for scope in h.inv.e.SCOPES:
        for name in ("D", "B"):
            plan["arms"][scope + "/" + name] = plan["arms"][
                scope + "/" + h.inv.f.NEW[0]
            ]
    row = {"today": True, "has_weight": True, "prior": plan["prior"], "lag": lag}
    return plan, row, intent if lag else None


@pytest.mark.parametrize("lag", [False, True])
def test_private_freeze_and_anonymous_bridge(lag):
    plan, row, intent = sample(lag)
    locked = h.freeze(plan, row, intent)
    pin = h.fingerprint(locked)
    q = {c: [35.0, 3.0, 2.0, 0.9, 5.9, 23.2] for c in plan["cap"]}
    cells = h.price(locked, q, set(q))
    assert sorted(cells) == review.KEYS
    identity = {"day": plan["date"], "order": pin, "registration": "x"}
    obj = {"identity": identity, "items": cells, "cache": None}
    header = {"orders": {plan["date"]: pin}, "registration": "x"}
    review.validate(obj, header, plan["date"])
    for c in cells.values():
        for panel in c["boards"].values():
            assert (panel["books"]["C"] is None) == (not lag)
            if not lag:
                assert panel["books"]["A"] == panel["books"]["B"]
            for part in panel["four"]["A-B0"][2]:
                assert part[-1] == pytest.approx(part[1] * 23.2 / 10000)
    plan["label_valid"] = False
    h.price(locked, {}, set())
    assert h.fingerprint(h.freeze(plan, row, intent)) == h.fingerprint(locked) == pin
    obj["items"][review.KEYS[0]]["extra"] = "bad"
    with pytest.raises(ValueError):
        review.validate(obj, header, plan["date"])


def test_same_name_offset_precedes_price():
    a = {"000001": 4.0, "300001": 2.0, "300002": 3.0}
    b = {"000001": 3.0, "300001": 1.0, "000002": 1.0}
    d, shared = h.split(a, b, 0.5, 1.0)
    assert d == {
        "enter": {"300002": 1.5},
        "leave": {"000002": -1.0},
        "up": {},
        "down": {"000001": -1.0},
    }
    assert shared == {"000001": 2.0, "300001": 1.0}
    missing = h.vector(d["leave"], {}, set())
    assert missing[3] == 1 and missing[-1] is None
    with pytest.raises(ValueError):
        h.split(a, b, 1.01, 1.0)


def test_binding_rejects_another_plan_day_or_cache():
    obj = {
        "identity": ["reg", "day", "plan", "quote"],
        "data": {"date": "day", "plan": "plan"},
    }
    h.check_binding("day", "reg", "plan", obj, "quote")
    for i in range(4):
        wrong = copy.deepcopy(obj)
        wrong["identity"][i] = "wrong"
        with pytest.raises(ValueError):
            h.check_binding("day", "reg", "plan", wrong, "quote")


def test_reserved_overlap_and_changed_preprice():
    plan, row, intent = sample()
    locked = h.freeze(plan, row, intent)
    locked["groups"][review.KEYS[0]]["scale"]["four"]["A"] = 2.0
    with pytest.raises(ValueError):
        h.price(locked, {}, set())
    for v in intent["orders"].values():
        if v["missing"]:
            v["paired"][1][v["missing"][0]] = 1.0
            break
    intent["orders_sha256"] = h.fingerprint(intent["orders"])
    with pytest.raises(ValueError):
        h.freeze(plan, row, intent)


def test_checkpoint_exact_resume_and_conflict(tmp_path):
    args = ("day", "a", "s", tmp_path / "data", tmp_path / "done")
    pin = h.checkpoint(*args, lambda: {"value": 2}, False)

    def fail():
        raise AssertionError("reopened")

    assert pin == h.checkpoint(*args, fail, False) == h.checkpoint(*args, fail, True)
    args[3].write_text("{}", encoding="ascii")
    with pytest.raises(ValueError):
        h.checkpoint(*args, fail, False)


def test_smaller_net_fill_when_smaller_names_displace_head():
    plan, scores, _ = h.cb.synthetic("2024-12-17", "2024-12-16")
    for code in plan["cap"]:
        plan["cap"][code] = 500000.0 if int(code[2:]) <= 2 else 10000.0
    for scope in h.inv.e.SCOPES:
        book = plan["arms"][scope + "/" + h.inv.f.NEW[0]]
        book["budgets"] = {
            str(v): h.inv.portfolio(book["boards"], plan["cap"], v) for v in h.inv.CASH
        }
        for name in ("D", "B"):
            plan["arms"][scope + "/" + name] = book
    costs = {k: (100 if v == 500000.0 else 0) for k, v in plan["cap"].items()}
    intent = h.ko.host.lc.freeze(
        plan, dict.fromkeys(h.inv.f.NEW, scores["values"]), costs
    )
    doc = h.freeze(
        plan,
        {"today": True, "has_weight": True, "prior": plan["prior"], "lag": True},
        intent,
    )
    cell = doc["groups"][review.KEYS[0]]
    assert h.amount(cell["books"]["A"]) == pytest.approx(cell["selected_cap"])
    assert (
        h.amount(cell["books"]["A"])
        < h.amount(cell["books"]["H"])
        < h.amount(cell["books"]["B"])
    )
    assert cell["scale"]["four"]["A"] == 1.0
