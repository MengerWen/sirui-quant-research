"""Signed pilot geometry, first receipt, cost and interruption checks."""

import os
import tempfile
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

from research.t0_index_alpha.exec import tail_book as b
from research.t0_index_alpha.exec import tail_gateway as g
from research.t0_index_alpha.exec import tail_manifest as mf
from research.t0_index_alpha.exec import tail_run as run
from research.t0_index_alpha.exec.phase_run import commit
from research.t0_index_alpha.exec.test_after import row

BUILD = Path(".local-output/t0ia-exec/w25/build").resolve()
BIN = BUILD / "pilot_page"
D = 34800 * g.S
DAY = g.DAYS[0]


def packet(e, r, **kw):
    return row(D, e, r, day=DAY, **kw).split("\t", 1)[1].encode()


def page():
    return {
        "date": DAY,
        "market": "XSHE",
        "code": "000001",
        "start_inclusive_ns": D - 6 * g.S,
        "end_exclusive_ns": D + 6 * g.S,
        "decisions": [[D, [[0, "open"]]]],
    }


def order():
    return {
        "idx": 0,
        "ns": D,
        "code": "000001",
        "market": "XSHE",
        "board": "00",
        "sell": 999,
        "qty": 300,
        "up": 1100,
        "cover": b.ceiling(300 * 1100 * 100009),
        "ends": dict.fromkeys(b.HORIZONS, D + 3600 * g.S),
    }


class Pilot(TestCase):
    @skipUnless((BUILD / "tail_plan.py").exists(), "pinned source")
    def test_pilot(self):
        r = order()
        q = r["qty"]
        p = {
            "id": "x",
            "market": r["market"],
            "code": r["code"],
            "ns": D,
            "board": 2,
            "side": "sell",
            "upper": 1100,
            "bid": 999,
            "ask": 1001,
            "q": q,
            "available": D,
        }
        orders = [
            {
                "pre": p,
                "arms": [[q, r["cover"], r["cover"], b.ceiling(q * 999 * 59), q * 999, 1]],
                "open_side": "sell",
                "exit_side": "buy",
                "open_limit_fen": 999,
                "exit_limit_fen": None,
                "feature_ready_ns": None,
                "confirmed_inventory": None,
                "receipt_ns": None,
                "ends": list(r["ends"].values()),
                "lunch": 0,
                "shortened": 0,
            }
        ]
        plan = mf.planner(BUILD / "tail_plan.py")
        pages, budget = plan(DAY, orders, [0])
        z = {
            "orders": orders,
            "day": DAY,
            "eligible": False,
            "queries": 0,
            "existing_verified_pages": 0,
            "plans": {"pilot": {"pages": pages, "budget": budget}},
        }
        self.assertEqual(len(mf.pilot(DAY, z, plan)[1]), 2)
        pages[0]["end_exclusive_ns"] += g.S
        with self.assertRaises(ValueError):
            mf.pilot(DAY, z, plan)

    def test_freeze(self):
        good = packet(-3500, -100)
        future = packet(-2000, 50, ask=1020)
        pinned = b.quotes([page()], [good])
        self.assertEqual(pinned, b.quotes([page()], [good + future + packet(0, 100)]))
        self.assertEqual(pinned[0]["quote"]["ask"], 1001)
        self.assertEqual(b.quotes([page()], [good + good])[0]["quote"]["reason"], "same_r")
        self.assertEqual(b.quotes([page()], [None])[0]["quote"]["reason"], "missing_page")
        with self.assertRaises(ValueError):
            b.parse(page(), packet(6000, 6001))

    def test_cost(self):
        o = order()
        for code, q, expected in (("688001", 201, 201), ("688001", 199, 0), ("000001", 251, 200)):
            self.assertEqual(b.quantity(code, q), expected)
        entry = b.trade(
            {"reason": "ok", "bid": [[999, 250]], "e": D + g.S, "r": D + 3 * g.S}, "sell", 999, 300
        )
        late = {"reason": "no_frame"}
        x, t = b.result(o, entry, late, "60m", 1001)
        b.audit(t)
        self.assertEqual(
            (t["known_pending"], t["exit_unknown"], t["reserve_1e7"]), (50, 200, 250 * 1100 * 100009)
        )
        book = {
            "reason": "ok",
            "ask": [[1001, 120], [1002, 80]],
            "e": D + 3601 * g.S,
            "r": D + 3603 * g.S,
        }
        x, t = b.result(o, entry, book, "60m", 1001)
        b.audit(t)
        self.assertEqual((t["closed"], t["close_limit_loss"], t["known_pending"]), (120, 80, 130))
        self.assertAlmostEqual(t["matched_yuan"], 120 * (999 * 99941 - 1001 * 100009) / 1e7)
        self.assertAlmostEqual(t["matched_tick_yuan"], t["matched_yuan"] - 2.4)
        x, t = b.result(o, entry, book, "60m", None)
        self.assertIsNone(x["filled"])

    def test_interrupted(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve()
            p = page() | {"render": g.sha(b"spec")}
            commit(path / "started.json", {"plan": 1})
            with patch.object(run, "invoke", side_effect=AssertionError):
                self.assertEqual(run.request(path, p, {"plan": 1}, False)[1]["incomplete"], 1)
                with self.assertRaises(ValueError):
                    run.request(path, p, {"plan": 2}, True)

    @skipUnless(os.name == "posix", "Linux durable marker")
    def test_reentry(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve()
            p = page() | {"render": g.sha(b"spec")}
            with patch.object(
                run,
                "invoke",
                side_effect=[
                    b"spec",
                    b'{"queries":1,"bytes":0,"rows":0,"wait_s":0,"drain_s":0}' + b"\n",
                ],
            ) as inv:
                first = run.request(path, p, {}, False)
                self.assertEqual(first, run.request(path, p, {}, True))
                self.assertEqual(inv.call_count, 2)
                (path / "page.raw").write_bytes(b"bad")
                with self.assertRaises(ValueError):
                    run.request(path, p, {}, True)

    @skipUnless(os.name == "posix", "native reader")
    def test_gateway(self):
        for day in g.DAYS:
            for market, c in (("XSHE", "000001"), ("XSHG", "600000")):
                g.invoke(BIN, page() | {"date": day, "code": c, "market": market}, "plan")
        with self.assertRaises(ValueError):
            g.invoke(BIN, page() | {"date": "2025-10-01"}, "plan")
        packet1 = packet(3000, 3100)
        packet2 = packet(4000, 6000)

        def check(raw, mode):
            return b.observe(BIN, page(), b.parse(page(), raw), D, mode)[0]

        self.assertEqual(check(packet1 + packet2, "base")["e"], D + 3 * g.S)
        self.assertEqual(check(packet1 + packet2, "strict")["r"], D + 6 * g.S)
        self.assertEqual(check(packet1 + packet(5000, 6001), "strict")["reason"], "no_frame")
        self.assertEqual(
            check(packet1 + packet(3000, 3100, qty=201) + packet2, "base")["reason"], "same_r"
        )
        self.assertEqual(check(packet(3000, None) + packet2, "strict")["reason"], "unknown_clock")
        self.assertEqual(check(packet(2000, 3000) + packet1, "base")["e"], D + 2 * g.S)
        pages = [page(), page() | {"decisions": [[D, [[0, h] for h in b.HORIZONS]]]}]
        raw = [packet(-3000, -1500) + packet1 + packet2] * 2
        frozen = b.quotes(pages, raw)
        data, _z = b.books(BIN, pages, raw, frozen)
        rows, stats = b.report([order()], frozen, data)
        self.assertEqual(len(rows), 4)
        self.assertEqual(stats["base_60m"]["all"]["closed"], 200)
        self.assertEqual(stats["strict_session_end"]["all"]["closed"], 200)
