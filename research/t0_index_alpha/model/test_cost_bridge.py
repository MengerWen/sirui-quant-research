import json
import math
from concurrent.futures import ThreadPoolExecutor

import pytest

from . import cost_bridge as cb
from . import net_rank as rank
from .frozen_rank import fingerprint
from .run_folds import encode


def sample():
    return cb.synthetic("2024-12-16", "2024-12-13")


def process(plan, scores, proof, budget=3000000):
    return rank.controls(plan, "common", scores["arm"], budget, "fill", scores, proof)


def test_causal_projection_and_equal_budget():
    p, scores, proof = sample()
    for budget in cb.inv.CASH:
        result = process(p, scores, proof, budget)
        assert result["displaced"] and result["added"]
        assert not result["holes"]
        for comparison in ("equal_rank", "equal_skip"):
            x, y = result[comparison]
            assert math.fsum(x.values()) == pytest.approx(
                math.fsum(y.values()), abs=1e-7
            )
            assert math.fsum(x.values()) * (1 + cb.BUY) <= budget + 1e-7
            assert all(a <= p["cap"][c] for m in (x, y) for c, a in m.items())
        assert all(v >= -1e-7 for v in result["idle"].values())
        for quote in proof["quotes"].values():
            quote.update(exit_mid=-1, volume=0, halted=True, valid=False, label=1e10)
        scores["future_mask"] = []
        assert process(p, scores, proof, budget) == result


@pytest.mark.parametrize(
    "bad",
    [
        {"ask_fen": None},
        {"receive_ns": rank.D + 1},
        {"done_ns": None},
        {"bid_fen": 2000},
    ],
)
def test_unproven_head_reserves_one_slot(bad):
    p, scores, proof = sample()
    before = process(p, scores, proof)
    code = next(iter(before["orders"]["gross"]))
    proof["quotes"][code].update(bad)
    r = process(p, scores, proof)
    assert r["holes"] == [code]
    orders = r["orders"]
    assert len(orders["net_rank"]) == len(orders["gross"]) - 1
    assert code not in orders["net_rank"] and code not in r["displaced"]
    assert r["idle"]["net_rank"] >= orders["gross"][code] - 1e-7


def test_missing_pre_and_zero_orders():
    p, scores, proof = sample()
    proof["quotes"].clear()
    r = process(p, scores, proof)
    assert r["zero"]["net_rank"] and r["equal_rank"] is None
    assert r["orders"]["gross"] and r["idle"]["net_rank"] == 3000000
    for bad in (
        {"prediction_done_ns": rank.D + 1},
        {"max_input_received_ns": None},
        {"causal_pool": False},
    ):
        assert process(p, {**scores, **bad}, proof)["orders"] is None
    assert (
        process(p, {**scores, "arm": "T_relative_bp"}, proof)["orders"]["skip"] is None
    )
    assert (
        process(p, scores, {**proof, "weights_available_ns": rank.D + 1})["orders"]
        is None
    )


def test_signed_plan_and_day_boundary(tmp_path, monkeypatch):
    p, scores, proof = sample()
    day = p["date"]
    plan = {"data": p}
    lock = {"data": {"version": cb.inv.VERSION, "days": {day: fingerprint(plan)}}}
    monkeypatch.setattr(rank, "W29_LOCK", fingerprint(lock))
    args = (
        "native",
        scores["arm"],
        2550000,
        "market2",
        scores,
        proof,
        {"scores": fingerprint(scores), "evidence": fingerprint(proof)},
    )
    with pytest.raises(ValueError):
        rank.signed_day(tmp_path, "2025-10-01", *args)
    (tmp_path / "plans").mkdir()
    f = tmp_path / "plans" / (day + ".json")
    f.write_bytes(encode(plan))
    (tmp_path / "lock.json").write_bytes(encode(lock))
    actual = rank.signed_day(tmp_path, day, *args)
    assert actual["status"] == "conditional" and actual["plan_sha256"] == fingerprint(
        plan
    )
    f.write_bytes(b"{}")
    with pytest.raises(ValueError):
        rank.signed_day(tmp_path, day, *args)
    with pytest.raises(ValueError):
        process(p, {**scores, "day": "2024-12-17"}, proof)
    with pytest.raises(ValueError):
        process(p, {**scores, "unit": "yuan"}, proof)


def test_cost_and_settlement_share_units():
    p, scores, proof = sample()
    result = process(p, scores, proof)
    money = result["orders"]["net_rank"]
    quotes = {}
    for c in money:
        rec = proof["quotes"][c]
        bp = rank.proxy_bp(rec, p["date"], c)
        ratio = rec["bid_fen"] / rec["ask_fen"]
        half = (1 - ratio) * 5000
        quotes[c] = (0, half, half, 0.9, 5.9 * ratio, -bp)
    v = cb.inv.values(money, quotes, set())
    assert v["net"] == pytest.approx(-sum(v[k] for k in cb.inv.FIELDS[1:-1]), abs=1e-7)
    assert cb.fees(v["principal"], v["net"]) == pytest.approx(
        (v["buy_fee"], v["sell_fee"])
    )
    quotes.pop(next(iter(quotes)))
    assert cb.inv.values(money, quotes, set())["net"] is None


def test_equal_net_does_not_identify_equal_spread():
    # Both ledgers share daily net, aggregate mid and aggregate cost.
    def stats(spreads):
        mid = [12 + spreads[0], 18 + spreads[1]]
        return (
            sum(mid),
            sum(spreads),
            [m - c for m, c in zip(mid, spreads)],
            0.5 * spreads[0] + 0.9 * spreads[1],
        )

    a, b = stats([2, 8]), stats([8, 2])
    assert a[:3] == b[:3] and a[3] != b[3]


def test_crash_reentry_and_integrity(tmp_path):
    path = tmp_path / "result.json"
    (tmp_path / "aborted").write_bytes(b"{")
    record = {"synthetic": True}
    with ThreadPoolExecutor(2) as pool:
        assert (
            list(pool.map(lambda _: cb.immutable(path, record), range(2)))
            == [fingerprint(record)] * 2
        )
    before = path.stat().st_mtime_ns
    cb.immutable(path, record, verify=True)
    with pytest.raises(ValueError):
        cb.immutable(path, {"different": True})
    assert json.loads(path.read_bytes()) == record and path.stat().st_mtime_ns == before
