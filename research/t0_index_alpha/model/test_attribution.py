from decimal import Decimal

import pytest

from . import attribution as a
from .test_evidence import quotes
from .test_frozen_rank import fixture


def sample():
    ids = ["000001", "000002", "000003", "300001"]
    pieces = {
        "00": {"in": ids[:2], "out": ids[2:3], "shared": []},
        "30": {"in": [], "out": ids[3:], "shared": []},
    }
    mask = {
        c: ("positive", w)
        for c, w in zip(ids, [".02", ".01", ".005", ".005"], strict=True)
    }
    plan = a.allocate(pieces, mask)
    frame = quotes(ids)
    frame.loc[ids[0], ["entry_ask", "no_long"]] = [11.0, True]
    frame.loc[ids[-1], ["exit_mid", "exit_bid"]] = [9.0, 8.99]
    return plan, frame


def signed(plan, frame):
    obs = a.e.windows(frame)
    return {
        k: {
            "hash": a.fingerprint(block),
            "window": {s: a.e.window_stats(ids, *obs) for s, ids in block.items()},
        }
        for k, block in plan["parts"].items()
    }


def test_two_board_cash_bridge():
    plan, frame = sample()
    old = signed(plan, frame)
    row = a.compare(plan, old, *a.e.windows(frame))
    assert row["target"] == 970000 and row["sides"]["in"]["unused"] == 1940000
    assert row["sides"]["in"]["scale"] == pytest.approx(1 / 3)
    assert row["sides"]["out"]["scale"] == 1
    assert row["sides"]["in"]["mixed"]["n"] == 2
    assert row["sides"]["in"]["no_long"]["n"] == 1
    for mode in ("matched", "raw"):
        gap = row[mode]["all"]
        assert gap[0] - sum(gap[1:5]) == pytest.approx(gap[5])
        assert gap == pytest.approx(
            [
                u + v
                for u, v in zip(row[mode]["no_long"], row[mode]["other"], strict=True)
            ]
        )

        def cash(s, mode=mode):
            leg = plan["legs"][s]
            return sum(
                v
                * (
                    frame.loc[c, "exit_bid"] / frame.loc[c, "entry_ask"] * 0.99941
                    - 1.00009
                )
                for c, v in leg["cash"].items()
            ) * (leg["scale"] if mode == "matched" else 1)

        assert gap[5] == pytest.approx(cash("in") - cash("out"))
    summary = a.report({"2024-07-01": row})
    assert summary["matched"]["all"]["bp_per_1e8"][0] == pytest.approx(9.7)
    assert a.report({})["matched"]["net_yuan"] is None


def test_missing_quote_does_not_resize():
    plan, frame = sample()
    original = a.fingerprint(plan)
    old = signed(plan, frame)
    frame.loc["000001", "label_valid"] = False
    with pytest.raises(ValueError, match="decomposition"):
        a.compare(plan, old, *a.e.windows(frame))
    row = a.compare(plan, signed(plan, frame), *a.e.windows(frame))
    assert row["matched"]["all"] is None and row["raw"]["all"] is None
    assert (
        row["sides"]["in"]["all"]["seen"] == 1 and row["sides"]["in"]["all"]["n"] == 2
    )
    assert row["target"] == 970000 and original == a.fingerprint(plan)
    assert a.report({"2024-07-01": row})["complete"] == 0


def test_prior_and_membership():
    plan = a.f.freeze(fixture())
    day = "2024-07-01"
    mask = a.x.freeze(day, a.x.SEED, plan, {"000001.XSHE": Decimal(".01")}, None)
    result = a.prepare(day, a.x.SEED, mask, plan)
    assert len(result) == 8 and all(r["target"] == 0 for r in result.values())
    with pytest.raises(ValueError, match="prior"):
        a.prepare(day, day, mask, plan)
    mask["selected"]["00"][a.MAIN]["in"].append("000099")
    with pytest.raises(ValueError, match="membership"):
        a.prepare(day, a.x.SEED, mask, plan)


def test_reentry_and_tamper(tmp_path):
    path = tmp_path / "days" / "2024-07-01.json"
    plan, frame = sample()
    tag = a.fingerprint(plan)
    with pytest.raises(InterruptedError):
        a.seal(path, tag, lambda: (_ for _ in ()).throw(InterruptedError()))
    assert not path.exists()
    expected = a.seal(
        path, tag, lambda: a.compare(plan, signed(plan, frame), *a.e.windows(frame))
    )
    assert a.seal(path, tag, lambda: pytest.fail("read twice")) == expected
    path.write_bytes(path.read_bytes().replace(b'"target":970000', b'"target":980000'))
    with pytest.raises(ValueError):
        a.seal(path, tag, lambda: None)


def test_quote_partition_precedes_read():
    with pytest.raises(ValueError, match="quote date"):
        a.get_frame(
            "2025-10-01", {"date": "2025-10-01"}, lambda: pytest.fail("read"), ""
        )
