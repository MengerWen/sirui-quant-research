from decimal import Decimal

import pytest

from . import cash_windows as c
from .test_evidence import quotes
from .test_frozen_rank import fixture


def scenario():
    lists = {"T": ["a", "b"], "D": ["a", "c"], "B": ["a", "d"]}
    mask = {
        k: ("positive", v)
        for k, v in zip("abcd", [".01", ".025", ".005", ".015"], strict=True)
    }
    frame = quotes(list(mask))
    frame.loc["a", "no_long"] = True
    frame.loc["c", "exit_bid"] = 10.89
    return lists, mask, frame


def test_budget_shared_and_residual_identity():
    lists, mask, frame = scenario()
    plan = c.book(lists, mask)
    assert plan["bins"]["TDB"] == ["a"]
    assert plan["allocation"]["own"]["T"]["idle"] == pytest.approx(0, abs=1e-7)
    assert plan["allocation"]["own"]["D"]["scale"] == 1
    q, flags = c.e.windows(frame)
    z = c.price(plan, q, flags)
    for mode, rows in z["allocation"].items():
        for k, items in rows.items():
            assert items["principal"] * (1 + c.BUY) + items["idle"] == pytest.approx(
                c.CASH
            )
            if mode == "equal":
                assert items["principal"] == 1455000
            expected = sum(
                plan["cash"][i]
                * (
                    frame.loc[i, "exit_bid"] * 0.99941 / frame.loc[i, "entry_ask"]
                    - 1.00009
                )
                for i in lists[k]
            )
            assert c.values(z, mode, "yuan")[k][-1] == pytest.approx(
                expected * items["scale"]
            )
        signed = {
            "matched": {
                "all": [485000 * (q["b"][j] - q["c"][j]) / 1e4 for j in range(6)]
            },
            "raw": {
                "all": [
                    (2425000 * q["b"][j] - 485000 * q["c"][j]) / 1e4 for j in range(6)
                ]
            },
        }
        bridge = c.bridge(z, mode, "D", [signed])
        assert bridge["w23"] + bridge["exclusive_change"] + bridge[
            "shared_change"
        ] == pytest.approx(bridge["full"])
        assert bridge["shared_change"] == pytest.approx(
            c.values(z, mode, "flag")["T-D"][-1]
        )
        assert bridge["shared_change"] != 0


def test_extension_and_cash_displacement():
    lists, mask, frame = scenario()
    q, flags = c.e.windows(frame)
    h = c.price(c.book(lists, mask), q, flags)
    t = c.price(c.book({key: list(mask) for key in c.ARMS}, mask), q, flags)
    for mode in c.MODES:
        delta = c.expansion(h, t, mode)
        if mode == "own":
            assert delta["T"]["head_cash_change"] < 0
        else:
            # The smallest roster grows enough to release a binding common cash limit.
            assert delta["T"]["head_cash_change"] > 0
        for key, r in delta.items():
            assert r["added_net"] + r["head_net_change"] == pytest.approx(r["net"])
            assert r["net"] == pytest.approx(
                c.values(t, mode, "yuan")[key][-1] - c.values(h, mode, "yuan")[key][-1]
            )
        assert c.values(t, mode, "yuan")["T-D"][-1] == 0


def test_null_quotes_do_not_reallocate():
    lists, mask, frame = scenario()
    mask["d"] = ("no_row", None)
    plan = c.book(lists, mask)
    pin = c.fingerprint(plan)
    frame.loc["b", "label_valid"] = False
    z = c.price(plan, *c.e.windows(frame))
    assert z["bins"]["B"]["states"] == [0, 0, 0, 1]
    assert z["bins"]["T"]["missing_cash"] == 2425000
    assert c.values(z, "equal", "yuan")["T-D"] is None
    assert c.values(z, "own", "yuan")["D"] is not None
    assert c.fingerprint(plan) == pin
    mask["a"] = ("null", None)
    empty = c.price(c.book(lists, mask), *c.e.windows(frame))
    assert c.values(empty, "equal", "yuan")["D"] is None


def test_frozen_nested_roster_and_reentry(tmp_path):
    f = fixture()
    f.loc["000010", c.e.T] = 4.0
    f.loc["000020", "D"] = 5.0
    f.loc["000030", "B"] = 6.0
    plan = c.f.freeze(f)
    day = "2024-07-01"
    w = c.x.freeze(
        day, c.x.SEED, plan, {i + ".XSHE": Decimal(".001") for i in f.index}, None
    )
    prev = c.a.prepare(day, c.x.SEED, w, plan)
    z = c.prepare(day, c.x.SEED, plan, w, prev)
    assert len(z) == 4
    path = tmp_path / "cash.json"
    with pytest.raises(InterruptedError):
        c.seal(path, "abc", lambda: (_ for _ in ()).throw(InterruptedError()))
    assert not path.exists()
    assert c.seal(path, "abc", lambda: z) == c.seal(
        path, "abc", lambda: pytest.fail("repeat")
    )
    with pytest.raises(ValueError):
        c.seal(path, "changed", lambda: z)
    plan["00"]["common"]["D"]["top5"].reverse()
    with pytest.raises(ValueError, match="nested"):
        c.prepare(day, c.x.SEED, plan, w, prev)


def test_signed_local_cache_only(tmp_path, monkeypatch):
    monkeypatch.setattr(c.a, "ROOT", tmp_path)
    with pytest.raises(ValueError, match="day"):
        c.cache("2025-10-01", {"date": "2025-10-01"}, "")
    with pytest.raises(FileNotFoundError):
        c.cache("2025-09-30", {"date": "2025-09-30"}, "")


def test_daily_groups_and_signed_cross_band_bridge():
    lists, mask, frame = scenario()
    q, flags = c.e.windows(frame)
    h = c.book(lists, mask)
    t = c.book({key: list(mask) for key in c.ARMS}, mask)
    plans = {
        scope + "/" + band: book
        for scope in c.e.SCOPES
        for band, book in (("head", h), ("top5", t))
    }
    prior = {}
    for scope in c.e.SCOPES:
        for ref in "DB":
            signed = c.linear(
                (1, c.subtotal(c.price(h, q, flags), "T")),
                (-1, c.subtotal(c.price(h, q, flags), ref)),
            )
            for band, sign in (("head", 1), ("extension", -1)):
                prior[f"{scope}/{band}/{c.e.T}-{ref}"] = {
                    mode: {"all": c.linear((sign, signed))}
                    for mode in ("raw", "matched")
                }
    data = c.evaluate(plans, q, flags, prior)
    day = "2024-07-01"
    report = c.summarize({day: data}, [day, "2024-09-30"])
    s = report["groups"]["all"]
    assert s["common/top5/own/T-D"]["mean_yuan"] == 0
    assert s["common/increment/own/T-D"]["mean_yuan"] == pytest.approx(
        -s["common/head/own/T-D"]["mean_yuan"]
    )
    assert report["groups"][c.x.SQUEEZE]["common/head/equal/T"]["mean_yuan"] is None
    assert s["native/head/own/T"]["complete"] == 1
