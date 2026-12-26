"""Causal controls for the three fixed sell decisions."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from research.t0_index_alpha.exec import exit_phase as ex
from research.t0_index_alpha.exec import phase_run as run
from research.t0_index_alpha.exec.after_pages import library
from research.t0_index_alpha.exec.phase_inputs import ARMS, D, S
from research.t0_index_alpha.exec.test_after import DAY, C, row

TMP = Path(".local-output/t0ia-exec/w24/tmp").resolve()
KEY = DAY, C


class Contract(TestCase):
    def test_break_even(self):
        a = {"holdings": {"x": 200, "y": 300}, "unknown": {"x": 100}}
        b = {"holdings": {"x": 200, "z": 300}, "unknown": {}}
        diff, z = ex.difference(a, b, 100)
        self.assertEqual(diff, {"y": 300, "z": -300})
        self.assertEqual(z["common_shares"], 200)
        self.assertEqual(z["unresolved_keys"], 1)
        self.assertEqual(z["break_even_difference_1e7"], -100)

    def test_interruption(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp).resolve() / "orders.json"
            (p.parent / "interrupted").write_bytes(b"{")
            with self.assertRaises(ValueError):
                run.commit(p, {}, True)
            pin = run.commit(p, {"m": 1})
            self.assertEqual(run.commit(p, {"m": 1}, True), pin)
            with self.assertRaises(ValueError):
                run.commit(p, {"m": 2})


@skipUnless((TMP / "archive").is_dir(), "pinned W27 source archive")
class Timing(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = library(TMP / "archive", None)

    def test_pre(self):
        def limit(s, d):
            return ex.quote(self.lib, KEY, ex.lines(self.lib, KEY, s, D - 6 * S, D), d)

        edge = row(D, -5000, -2000)
        poison = row(D, -2000, -1999, bid=981)
        self.assertEqual(limit(edge, D - 2 * S), limit(edge + poison, D - 2 * S))
        self.assertEqual(limit(edge, D - 2 * S)["price"], 999)
        self.assertIsNone(limit(edge, D - S)["price"])
        self.assertEqual(limit(edge + row(D, -3000, -2000), D - 2 * S)["reason"], "same_r")
        self.assertEqual(limit(row(D, -2000, -100), D - S)["reason"], "no_frame")
        self.assertEqual(limit(row(D, -3000, -10) + row(D, -2000, -20), D)["reason"], "stale_event")

    def test_missing(self):
        self.assertEqual(ex.quote(self.lib, KEY, None, D)["reason"], "missing_page")
        self.assertIsNone(ex.select(self.lib, KEY, [], None, D)[0])
        self.assertIsNone(ex.select(self.lib, KEY, None, [], D - S)[0])
        with self.assertRaises(ValueError):
            ex.lines(self.lib, KEY, row(D, 6000, 6100), D, D + 6 * S)
        with self.assertRaises(ValueError):
            ex.lock(self.lib, {KEY: ""}, {(*KEY, "T"): {"filled": 100, "ack": D - S}})

    @skipUnless(os.name == "posix", "native")
    def test_frames(self):
        def project(d, s):
            data = ex.lines(self.lib, KEY, s, D, D + 6 * S)
            job = ex.select(self.lib, KEY, [], data, ex.DECISIONS[d])
            return next(ex.decode(TMP / "project", {(d, KEY): job}))[2]

        t = row(D, 3000, 3100)
        self.assertEqual(project("D", t)["reason"], "no_frame")
        for m in ("D1", "D2"):
            self.assertEqual(project(m, t)["e"], D + 3 * S)
        early = row(D, 1100, 1200)
        self.assertEqual(project("D2", early + t)["e"], D + 1100000000)
        self.assertEqual(project("D2", early * 2 + t)["reason"], "same_r")
        self.assertEqual(project("D2", row(D, 2000, 4000))["reason"], "ok")
        self.assertEqual(project("D2", row(D, 2000, 4001))["reason"], "no_frame")

    @skipUnless(os.name == "posix", "native")
    def test_pipeline(self):
        keys = [(day, C) for day in run.DAYS]
        m = self.lib.m
        order = m.order(2000, [1000, 999])
        first = {"reason": "ok", "ask": [[1000, 200]], "r": 34509 * S}
        last = {"reason": "ok", "bid": [[999, 200]], "r": D + 3100000000}
        gap = {"reason": "no_frame", "e": None, "r": None}
        old = {
            "order": order,
            "results": {
                "original": m.replay(self.lib.rp, order, [first, last]),
                "exit_after": m.replay(self.lib.rp, order, [first, gap]),
            },
            "clocks": {"exit_after": [None, gap]},
        }
        raw = {(dt, C): row(D, -2500, -2100, day=dt) for dt in run.DAYS}
        refs = {(dt, C, a): old for dt in run.DAYS for a in ARMS}
        entries = {k: {"filled": 200, "ack": 34510 * S} for k in refs}
        frozen, pre, q = ex.lock(self.lib, raw, entries)
        post = {(dt, C): row(D, 3000, 3100, day=dt) for dt in run.DAYS}
        base = {}
        for mode, qty in (("original", 0), ("exit_after", 200)):
            stats = {
                "entry_filled": 200,
                "exit_filled": 200 - qty,
                "pending_shares": qty,
                "entry_fee_1e7": 1800000,
                "exit_fee_1e7": (200 - qty) * 999 * 59,
                "cash_delta_1e7": (200 - qty) * 999 * 99941 - 200000 * 100009,
            }
            base[mode] = {a: stats for a in ARMS}
            pairs = {
                a + "-" + b: {
                    "common_shares": qty,
                    "difference_keys": 0,
                    "signed_shares": 0,
                    "absolute_shares": 0,
                    "cash_difference_1e7": 0,
                    "break_even_difference_1e7": None,
                    "unresolved_keys": int(bool(qty)),
                    "missing_price_and_unknown": 0,
                }
                for a, b in ex.PAIRS
            }
            base[mode].update(
                unique=int(bool(qty)), arm_rows=3 * int(bool(qty)), difference_keys=0, pairs=pairs
            )

        def reconcile():
            return run.reconcile(
                self.lib,
                keys,
                [],
                pre,
                post,
                q,
                refs,
                {"days": dict.fromkeys(run.DAYS, base)},
                TMP / "project",
                lambda day, data: run.fingerprint(data),
            )

        report = reconcile()
        self.assertEqual(report["totals"]["D"]["T"]["unknown_exit_shares"], 800)
        self.assertEqual(report["totals"]["D1"]["T"]["exit_filled"], 800)
        self.assertEqual(
            report["totals"]["D2"]["T"]["matched_tick_yuan"],
            report["totals"]["D2"]["T"]["matched_yuan"] - 16,
        )
        post[KEY] = row(D, 3000, 3100, bid=990)
        self.assertEqual(reconcile()["totals"]["D1"]["T"]["exit_filled"], 600)
        self.assertEqual(frozen, ex.lock(self.lib, raw, entries)[0])

    def test_fees(self):
        old = {
            "order": {"n": 300, "principal": 3000},
            "results": {"original": {"entry": {"filled": 250, "gross_fen": 250000}}},
        }
        x = ex.settle(
            self.lib,
            old,
            {"price": 999},
            {"reason": "ok", "r": D + 4 * S, "bid": [[999, 130], [998, 90]]},
        )
        self.assertEqual((x["pending"], x["exit"]["limit_loss"]), (120, 70))
        self.assertEqual(x["exit"]["fee_1e7"], 999 * 130 * 59)
        y = ex.settle(self.lib, old, {"price": 999}, {"reason": "no_frame"})
        self.assertIsNone(y["exit"]["filled"])
        self.assertEqual(y["pending"], 250)
        groups = {a: {C: {"original": ex.scenario(old, {"price": 999}, y)}} for a in ARMS}
        self.assertEqual(ex.positions(groups["T"], "original")["known"], {C: 50})
