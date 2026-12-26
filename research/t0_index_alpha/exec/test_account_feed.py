"""仅使用虚构快照，检验两次决策和两份独立签收。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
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
class Feed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = roster(self.root, DAY)
        self.pin = feed.digest(self.path)

    def export(self, mode="synthetic"):
        return feed.export_day(self.root/mode, DAY, self.path, self.pin, FIXTURE, mode)

    def test_decision_blocks(self):
        for day in feed.prior.PRIOR:
            path = roster(self.root, day)
            out = self.root/"days"
            pins = feed.export_day(out, day, path, feed.digest(path), FIXTURE, "synthetic")
            pre = list(feed.read_pre(out, day, pins["pre_sha256"]))
            post = list(feed.read_post(out, day, pins["post_sha256"]))
            codes = json.loads(path.read_bytes())["codes"]
            for table in (pre, post):
                self.assertEqual([(x["decision_ns"],x["code"]) for x in table],
                                 [(d,c) for d in feed.DECISIONS for c in codes])
            self.assertLess(pre[0]["strength"], 0)
            self.assertEqual(pre[0]["book"]["received_ns"], feed.prior.D-feed.SEC)
            self.assertIsNone(pre[1]["strength"])
            self.assertIsNone(pre[1]["book"])
            self.assertIsNone(pre[3]["window_sha256"])
            self.assertEqual(pre[3]["reason"], "no_predecessor")
            self.assertEqual(pre[7]["reason"], "ok")
            self.assertIsNone(pre[7]["strength"])
            self.assertIsNotNone(pre[7]["book"])
            self.assertEqual(post[1]["books"], [])
            self.assertEqual([post[k]["reason"] for k in (2,6)], ["same_r","same_r"])
            self.assertEqual(post[3]["books"][0]["asks"][:3], [[1000,250],[0,0],[1002,200]])
            self.assertEqual(post[4]["books"][0]["received_ns"], feed.END)
            self.assertEqual(post[4]["books"][0]["event_ns"], feed.END-1)
            self.assertEqual(post[7]["reason"], "invalid_depth")
            self.assertEqual(post[7]["books"], [])

    def test_independent_signatures(self):
        clean = self.export()
        other = self.export("poison")
        for k in ("pre_sha256","post_sha256"):
            self.assertEqual(other[k], clean[k])
        self.assertNotEqual(other["summary_sha256"], clean["summary_sha256"])
        audit = json.loads((self.root/"poison"/DAY/"summary.json").read_bytes())["audit"]
        self.assertEqual(audit["clock_by_board"]["00"]["nonpositive"], 1)
        self.assertEqual(audit["clock_by_board"]["00"]["missing_r"], 1)
        for kind, opposite in (("pre","post"), ("post","pre")):
            changed = self.export(kind)
            self.assertEqual(changed[opposite+"_sha256"], clean[opposite+"_sha256"])
            self.assertNotEqual(changed[kind+"_sha256"], clean[kind+"_sha256"])

    def test_reentry(self):
        run = feed._table
        def interrupted(proc, folder, identity, codes, kind):
            if kind=="post":
                raise RuntimeError("interrupted")
            return run(proc, folder, identity, codes, kind)
        with patch.object(feed, "_table", interrupted), self.assertRaises(RuntimeError):
            self.export()
        folder = self.root/"synthetic"/DAY
        pin = feed.digest(folder/"pre.json")
        self.assertFalse((folder/"summary.json").exists())
        with self.assertRaises(ValueError):
            next(feed.read_pre(self.root/"synthetic", DAY, pin))
        receipt = self.export()
        self.assertEqual(receipt["pre_sha256"], pin)
        with patch.object(subprocess, "Popen", side_effect=AssertionError("重复取数")):
            self.assertEqual(receipt, self.export())
        out = self.root/"synthetic"
        with self.assertRaises(ValueError):
            next(feed.read_post(out, DAY, pin))
        for file in ("pre.jsonl.gz", "post.json", DAY+".json", "summary.json", "audit.json", "request.json"):
            path = folder/file
            data = path.read_bytes()
            path.write_bytes(data+b"x")
            with self.assertRaises(ValueError):
                self.export()
            path.write_bytes(data)
        with self.assertRaises(ValueError):
            next(feed.read_pre(out, "2025-10-01", pin))
        self.pin = "0"*64
        with self.assertRaises(ValueError):
            self.export()

    def test_limits(self):
        receipt = self.export()
        row = next(feed.read_post(self.root/"synthetic", DAY, receipt["post_sha256"]))
        b = row["books"][0]
        b["ask_total"] = feed.MAX_QTY
        b["asks"][0] = [10_000_000, feed.MAX_QTY]
        feed._validate_book(b, feed.prior.D, True)
        for level in ([10_000_001,1], [1,feed.MAX_QTY+1], [0,1], [False,0], [999,0]):
            b["asks"][0] = level
            with self.assertRaises(ValueError):
                feed._validate_book(b, feed.prior.D, True)

    @unittest.skipUnless(os.getenv("JOIN_ACTIVE_BINARY"), "另附只读 join 原生入口")
    def test_active(self):
        receipt = self.export()
        rows = list(feed.read_post(self.root/"synthetic", DAY, receipt["post_sha256"]))
        cmd = ["day "+DAY, "load XSHE000001 2"]
        for row in (rows[0], rows[4]):
            b = row["books"][0]
            fields = [b["event_ns"], b["received_ns"], int(b["official"]), 1]
            for side in ("ask","bid"):
                fields.append(b[side+"_total"])
                for pair in b[side+"s"]:
                    fields.extend(pair)
            cmd.append(" ".join(map(str, fields)))
        for side,d in enumerate(feed.DECISIONS):
            cmd.append(f"active 1 XSHE000001 child{side} {d} 100 {side} 1 2 {1 if side else 1000}")
        output = subprocess.check_output([os.environ["JOIN_ACTIVE_BINARY"]],
                                         input="\n".join(cmd)+"\n", text=True).splitlines()
        self.assertEqual(output[:3], ["active-v1","ready","ready"])
        for reply, expected in zip(output[3:], [(100,100000,900000),(80,79920,4715280)], strict=True):
            cells = reply.split(",")
            self.assertEqual(tuple(int(cells[i]) for i in (11,12,14)), expected)


def capacity():
    import resource
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        codes = [f"{prefix}{k:03d}" for prefix in
                 ("000","001","002","003","300","301","302","600","601","688") for k in range(1000)]
        codes = codes[:8191]+codes[-1:]
        path = roster(root, DAY, codes)
        args = root/"feed", DAY, path, feed.digest(path), FIXTURE, "synthetic"
        start = time.monotonic()
        receipt = feed.export_day(*args)
        elapsed = time.monotonic()-start
        start = time.monotonic()
        feed.require(receipt==feed.export_day(*args), "reentry")
        resume = time.monotonic()-start
        folder = root/"feed"/DAY
        summary = json.loads((folder/"summary.json").read_bytes())
        print(json.dumps(dict(receipt, stocks=len(codes), prefix_checks=summary["audit"]["prefix_comparisons"],
                              bytes=sum(f.stat().st_size for f in folder.iterdir()), elapsed_s=elapsed,
                              resume_s=resume, fixture_sha256=feed.digest(FIXTURE),
                              snapshot_sha256=feed.digest(FIXTURE.parent/"account_feed"),
                              python_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                              child_rss_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)))


if __name__ == "__main__":
    if sys.argv[1:] == ["--capacity"]:
        capacity()
    else:
        unittest.main(verbosity=2)
