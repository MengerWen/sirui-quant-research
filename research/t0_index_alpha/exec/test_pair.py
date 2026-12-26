"""双表签收归属与事前读取边界，全部使用临时合成日片。"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import account_feed as feed
    from .test_prior import roster
else:
    import account_feed as feed
    from test_prior import roster


DAY = "2024-09-25"
FIXTURE = Path(os.getenv("TMPDIR", "."))/"feed_fixture"


@unittest.skipUnless(sys.platform == "linux" and FIXTURE.is_file(), "Linux 合成入口")
class Pair(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)/"feed"
        self.day = self.root/DAY
        path = roster(Path(temp.name), DAY)
        receipt = feed.export_day(self.root, DAY, path, feed.digest(path), FIXTURE, "synthetic")
        self.expected = dict(summary=receipt["summary_sha256"], pre=receipt["pre_sha256"],
                             post=receipt["post_sha256"], roster=feed.digest(path), git=None,
                             binary=feed.digest(FIXTURE), mode="synthetic",
                             sources={n:feed.digest(feed.HERE/n) for n in feed.SOURCES})

    def verify(self, **overrides):
        return feed.verify_pair(self.root, DAY, {**self.expected, **overrides})

    def resign(self, name, edit):
        path = self.day/(name+".json")
        doc = json.loads(path.read_bytes())
        doc.pop("seal")
        edit(doc)
        path.write_text(json.dumps(dict(doc, seal=feed.sim.fingerprint(doc)), sort_keys=True))
        pin = feed.digest(path)
        if name in self.expected:
            self.expected[name] = pin
        if name != "summary":
            key = name if name in ("pre", "post") else name+"_sha256"
            self.resign("summary", lambda s:s.update({key:pin}))

    def test_cross_mode_and_build(self):
        self.resign("post", lambda t:t["identity"].update(mode="snapshot", git="1"*40, binary="2"*64))
        with self.assertRaises(ValueError):
            self.verify()
        with self.assertRaises(ValueError):
            next(feed.read_post(self.root, DAY, self.expected["post"]))

    def test_external_provenance(self):
        path = roster(self.root, DAY)
        data = json.loads(path.read_bytes())
        data["source_sha256"] = "1"*64
        path.write_text(json.dumps(data))
        for changes in (dict(roster=feed.digest(path)), dict(mode="snapshot", git="1"*40),
                        dict(git="1"*40), dict(binary="a"*64), dict(summary="1"*64),
                        dict(pre=self.expected["post"]), dict(post="f"*64), dict(sources={}),
                        dict(sources={**self.expected["sources"], "account_feed.py":"a"*64}),
                        dict(extra=1)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.verify(**changes)
        for field in self.expected:
            with self.subTest(field=field), self.assertRaises(ValueError):
                feed.verify_pair(self.root, DAY, {k:v for k,v in self.expected.items() if k != field})
        (self.day/path.name).write_bytes(path.read_bytes())
        with self.assertRaises(ValueError):
            self.verify(roster=feed.digest(path))

    def test_resigned_children(self):
        for name in ("pre", "post", "request", "audit", "summary"):
            with self.subTest(name=name):
                original = {p:p.read_bytes() for p in self.day.glob("*.json")}
                pins = self.expected.copy()
                self.resign(name, lambda d:d["identity"].update(trading_eligible=0))
                with self.assertRaises(ValueError):
                    self.verify()
                for p,data in original.items():
                    p.write_bytes(data)
                self.expected = pins
        self.resign("request", lambda d:d.update(mode="snapshot"))
        with self.assertRaises(ValueError):
            self.verify()

    def test_summary_links(self):
        self.resign("summary", lambda d:d.update(post="a"*64))
        with self.assertRaises(ValueError):
            self.verify()

    def test_audit_mirror(self):
        self.resign("audit", lambda d:d["audit"].update(rows=0))
        with self.assertRaises(ValueError):
            self.verify()

    def test_generation_revision(self):
        external = dict(mode="snapshot", git="1"*40)
        for name in ("pre", "post", "request", "audit", "summary"):
            self.resign(name, lambda d:d["identity"].update(**external))
        self.resign("request", lambda d:d.update(mode="snapshot"))
        with self.assertRaisesRegex(ValueError, "summary binding"):
            self.verify(mode="snapshot", git="2"*40)
        # 改生成身份和请求也不能将合成审计认作快照来源。
        with self.assertRaises(ValueError):
            self.verify(**external)

    def test_payload_checked_at_consumption(self):
        path = self.day/"post.jsonl.gz"
        data = path.read_bytes()
        path.write_bytes(data[:-1]+bytes([data[-1]^1]))
        self.verify()
        self.assertEqual(next(feed.read_pre(self.root, DAY, self.expected["pre"]))["date"], DAY)
        with self.assertRaisesRegex(ValueError, "payload"):
            next(feed.read_post(self.root, DAY, self.expected["post"]))

    def test_table_shape(self):
        self.resign("pre", lambda d:d.update(rows=True))
        with self.assertRaises(ValueError):
            self.verify()

    def test_duplicate_keys_and_reentry(self):
        first = self.verify()
        self.assertEqual(first, self.verify())
        path = self.day/"post.json"
        path.write_bytes(b'{"kind":"post",'+path.read_bytes()[1:])
        self.expected["post"] = feed.digest(path)
        self.resign("summary", lambda d:d.update(post=self.expected["post"]))
        with self.assertRaises(ValueError):
            self.verify()

    def test_frozen_boundary(self):
        original = Path.open
        touched = []
        def observe(path, *args, **kw):
            if path.suffix == ".gz":
                touched.append(path.name)
            return original(path, *args, **kw)
        with patch.object(Path, "open", observe):
            receipt = self.verify()
            self.assertEqual(receipt["summary"], self.expected["summary"])
            self.assertEqual(receipt["reader_sha256"], feed.reader_revision())
            self.assertNotIn("audit", receipt)
            self.assertNotIn("reasons", receipt)
            pre = feed.read_pre(self.root, DAY, self.expected["pre"])
            post = feed.read_post(self.root, DAY, self.expected["post"])
            self.assertEqual(touched, [])
            self.assertEqual([next(pre)["decision_ns"] for _ in range(4)], [feed.prior.D]*4)
            self.assertEqual(touched, ["pre.jsonl.gz"])
            self.assertEqual(next(post)["decision_ns"], feed.prior.D)
            self.assertEqual(touched, ["pre.jsonl.gz", "post.jsonl.gz"])

    def test_original_generation_distinct_from_reader(self):
        # 用独立的旧生成端源码清单签收，当前读者需按外部清单核对。
        old = {**self.expected["sources"], "account_feed.py":"a"*64}
        for name in ("pre", "post", "request", "audit", "summary"):
            self.resign(name, lambda d:d["identity"].update(sources=old))
        with self.assertRaises(ValueError):
            self.verify()
        accepted = self.verify(sources=old)
        self.assertEqual(accepted["reader_sha256"], feed.reader_revision())
        self.assertEqual(len(list(feed.read_pre(self.root, DAY, self.expected["pre"]))), 8)
        self.assertEqual(len(list(feed.read_post(self.root, DAY, self.expected["post"]))), 8)


if __name__ == "__main__":
    unittest.main(verbosity=2)
