"""用原生投影和双表验签区分窗口与修复盘口。"""
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import account_feed as feed, split_feed as split, test_pair
    from .test_prior import roster
else:
    import account_feed as feed
    import split_feed as split
    import test_pair
    from test_prior import roster

TMP = Path(os.environ.get("TMPDIR", "."))
DAY = "2024-09-25"
AGE = 3 * feed.SEC


@unittest.skipUnless((TMP/"test_split").is_file(), "需编译原生盘口反例")
class Reference(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = json.loads(subprocess.check_output([TMP/"test_split"]))

    def project(self, name):
        return split._project(self.cases[name], AGE)

    def test_early_and_last_batches(self):
        good = self.project("clean")
        self.assertEqual(good["signal_reason"], "ok")
        for name in ("early_same", "early_conflict"):
            row = self.project(name)
            self.assertEqual(row["signal_reason"], self.cases[name]["reason"])
            self.assertEqual(row["book_reason"], "ok")
            self.assertEqual(row["book"], good["book"])
            self.assertEqual(row["book"]["bids"][0], [999, 100])
            self.assertIsNone(row["strength"])
            self.assertIsNone(row["window_sha256"])
        for name in ("last_same", "last_conflict", "reverse_conflict", "stale_event"):
            row = self.project(name)
            self.assertIsNone(row["book"])
            self.assertNotEqual(row["book_reason"], "ok")
            self.assertNotEqual(row["signal_reason"], "ok")
        self.assertEqual(self.project("future"), self.project("early_same"))

    def test_side_specific_depth(self):
        for name, side, other in (("ask_only", "buy", "sell"), ("bid_only", "sell", "buy")):
            row = self.project(name)
            self.assertEqual(row[side+"_book_reason"], "ok")
            self.assertEqual(row[other+"_book_reason"], "no_quote")
            self.assertEqual(row["signal_reason"], "missing_bbo")
        for side in ("asks", "bids"):
            row = copy.deepcopy(self.cases["early_same"])
            row["book"][side][1] = [1001 if side == "asks" else 998, 1001]
            with self.assertRaises(ValueError):
                split._project(row, AGE)

    def test_age_and_clock(self):
        row = copy.deepcopy(self.cases["early_same"])
        d = row["decision_ns"]
        for e,r in ((d-AGE, d-feed.SEC), (d-AGE-1, d-feed.SEC), (d-AGE-1, d-AGE)):
            row["book"].update(event_ns=e, received_ns=r)
            result = split._project(row, AGE)
            self.assertEqual(result["book"] is not None, e == d-AGE)
        for e,r in ((d-AGE, d-feed.SEC+1), (d-AGE,d-AGE), (d,d-AGE), (0,d-feed.SEC)):
            row["book"].update(event_ns=e, received_ns=r)
            with self.assertRaises(ValueError):
                split._project(row, AGE)


@unittest.skipUnless((TMP/"feed_fixture").is_file(), "需编译原生合成双表")
class Signed(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.root, self.out = base/"feed", base/"split"
        path = roster(base, DAY)
        binary = TMP/"feed_fixture"
        m = feed.export_day(self.root, DAY, path, feed.digest(path), binary, "synthetic")
        self.expected = dict(summary=m["summary_sha256"], pre=m["pre_sha256"],
                             post=m["post_sha256"], roster=feed.digest(path), git=None,
                             binary=feed.digest(binary), mode="synthetic",
                             sources={n:feed.digest(feed.HERE/n) for n in feed.SOURCES})
        self.args = self.root, DAY, self.expected, self.out
        self.options = dict(mode="synthetic", max_age_ns=AGE)

    def export(self):
        return split.export_day(*self.args, **self.options)

    def test_pair_and_freeze(self):
        def legacy():
            return {p.name:feed.digest(p) for p in (self.root/DAY).iterdir()}
        before = legacy()
        with patch.object(feed, "read_post", side_effect=AssertionError("未冻结")):
            receipt = self.export()
            pin = receipt["summary_sha256"]
            args = (*self.args, pin)
            rows = list(split.read_pre(*args, **self.options))
            self.assertEqual(len(rows), 8)
            self.assertTrue(all("reason" not in r for r in rows))
            self.assertTrue(all(r["signal_reason"]=="not_applicable" for r in rows[4:]))
            self.assertEqual(rows[4]["sell_book_reason"], "ok")
            self.assertEqual(receipt, self.export())
        self.assertEqual(list(split.read_post(*args, **self.options)),
                         list(feed.read_post(self.root, DAY, self.expected["post"])))
        self.assertEqual(before, legacy())
        for key, val in (("mode","snapshot"), ("max_age_ns",AGE+1), ("max_age_ns",True)):
            with self.assertRaises(ValueError):
                split.verify_pair(*args, **{**self.options, key:val})
        with self.assertRaises(ValueError):
            next(split.read_pre(*self.args, "0"*64, **self.options))
        with self.assertRaises(ValueError):
            split.export_day(*self.args[:-1], self.root, **self.options)
        self.assertEqual(before, legacy())

    def test_crash_and_drift(self):
        with patch.object(feed.sim, "sign", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.export()
        self.assertFalse((self.out/DAY/"summary.json").exists())
        pin = self.export()["summary_sha256"]
        for p in (self.out/DAY/"pre.jsonl.gz", self.root/DAY/"pre.jsonl.gz"):
            raw = p.read_bytes()
            p.write_bytes(bytes([raw[0]^1])+raw[1:])
            with self.assertRaises(ValueError):
                next(split.read_pre(*self.args, pin, **self.options))
            with self.assertRaises(ValueError):
                self.export()
            p.write_bytes(raw)
        self.assertEqual(self.export()["summary_sha256"], pin)

    @unittest.skipUnless((TMP/"test_split").is_file(), "需编译原生盘口反例")
    def test_signed_conflicts(self):
        src = self.root.parent/"conflicts"
        path = self.root.parent/(DAY+".json")
        binary = TMP/"test_split"
        m = feed.export_day(src, DAY, path, feed.digest(path), binary, "synthetic")
        expected = dict(self.expected, summary=m["summary_sha256"], pre=m["pre_sha256"],
                        post=m["post_sha256"], binary=feed.digest(binary))
        args = src, DAY, expected, self.out
        pin = split.export_day(*args, **self.options)["summary_sha256"]
        rows = list(split.read_pre(*args, pin, **self.options))
        self.assertEqual([r["signal_reason"] for r in rows[:4]],
                         ["same_r", "conflict", "same_r", "conflict"])
        self.assertTrue(all(r["strength"] is None for r in rows))
        self.assertEqual([r["sell_book_reason"] for r in rows[:4]],
                         ["ok", "ok", "unproven", "unproven"])
        self.assertEqual([r["book"]["bids"][0] for r in rows[:2]], [[999,100]]*2)
        self.assertTrue(all(r["book"] is None for r in rows[2:4]))
        self.assertTrue(all(r["book_reason"]=="ok" for r in rows[4:]))
        post = list(split.read_post(*args, pin, **self.options))
        self.assertEqual(len(post), len(rows))
        self.assertTrue(all(r["reason"]=="ok" for r in post))

    def test_unknown_projection_cannot_certify_unique_batch(self):
        original = test_pair.Pair()
        self.addCleanup(original.doCleanups)
        original.setUp()
        sources = dict(original.expected["sources"], **{"account_feed.cpp": "a"*64})
        for name in ("pre", "post", "request", "audit", "summary"):
            original.resign(name, lambda doc: doc["identity"].update(sources=sources))
        original.expected["sources"] = sources
        original.verify()
        with self.assertRaisesRegex(ValueError, "fixture sources"):
            split.export_day(original.root, DAY, original.expected, self.out, **self.options)

    def test_external_identity(self):
        for field in ("summary","post","binary","roster","pre"):
            with self.assertRaises(ValueError):
                split.export_day(self.root, DAY, dict(self.expected, **{field:"f"*64}),
                                 self.out, **self.options)
        self.expected["sources"]["account_feed.cpp"]="1"*64
        with self.assertRaises(ValueError):
            self.export()
