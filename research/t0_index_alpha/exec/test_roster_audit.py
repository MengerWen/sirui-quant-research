"""Daily pair verification, selection order and causal batch boundaries."""
from hashlib import sha256
import inspect
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import roster_audit as audit, test_prior
else:
    import roster_audit as audit
    import test_prior

feed = audit.feed
DAY = "2024-09-25"
FIXTURE = Path(os.getenv("TMPDIR", ".")) / "feed_fixture"


class Pools(unittest.TestCase):
    def test_historical_rank(self):
        source = inspect.getsource(audit.rank).strip()
        self.assertEqual(sha256(source.encode()).hexdigest(),
                         "8463ca6056cb2aa5fb6af0297273e0431e3761c7332e91aad0d9b4ea538d7ede")

    def test_slots_and_ties(self):
        rows = [dict(code=f"000{i:03d}", reason="ok", strength=0.4) for i in range(50)]
        extra = dict(code="302132", reason="ok", strength=0.9)
        # Both boards share one exchange-side denominator.
        result = audit.compare(tuple(reversed(rows)) + (extra,), tuple(rows))
        pool = result["XSHE.buy"]
        self.assertEqual([pool[k]["before"] for k in audit.TIERS], [51, 2, 1])
        self.assertEqual([pool[k]["after"] for k in audit.TIERS], [50, 1, 2])
        self.assertEqual(pool["tail"]["added"], 1)
        self.assertFalse(result["selected"]["same_order"])
        self.assertEqual(result["XSHE.chinext.buy"]["head"]["removed"], 1)
        self.assertEqual(audit.delta(("a", "b"), ("b", "a"))["changed_positions"], 2)
        self.assertEqual(audit.delta(("a", "b"), ("b", "a"))["added"], 0)

    def test_no_future_selection(self):
        rows = [dict(code="000001", reason="ok", strength=-0.5),
                dict(code="600001", reason="neutral", strength=0.0)]
        revised = [dict(r, books=[], post_reason="missing_book") for r in rows]
        self.assertEqual(audit.compare(rows, rows), audit.compare(revised, revised))
        self.assertEqual(audit.compare(rows, rows)["XSHE.sell"]["head"]["before"], 1)


@unittest.skipUnless(FIXTURE.is_file() and os.getenv("T0IA_CAPACITY"), "native fixture and capacity")
class Signed(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.folder = base / "feed"
        self.codes = ["000001", "300114", "302132", "600001", "688001"]
        path = test_prior.roster(base, DAY, self.codes)
        cap, _ = audit.capacity(os.environ["T0IA_CAPACITY"])
        self.cap = cap
        pin = feed.digest(path)
        self.enterContext(patch.dict(cap.PINS, {DAY: [
            pin, "a"*64, cap.codes_digest(self.codes), len(self.codes)]}))
        child = base / "usable" / path.name
        cap.commit_bytes(child, cap.encode(cap.derive(base, audit.date.fromisoformat(DAY))))
        pins = feed.export_day(self.folder, DAY, path, pin, FIXTURE, "synthetic")
        expected = dict(summary=pins["summary_sha256"], pre=pins["pre_sha256"],
                        post=pins["post_sha256"], roster=pin, git=None,
                        binary=feed.digest(FIXTURE), mode="synthetic",
                        sources={n:feed.digest(feed.HERE/n) for n in feed.SOURCES})
        self.args = (cap, DAY, self.folder, base, child.parent, expected, feed.digest(child))

    def test_cuts_and_reentry(self):
        with patch.object(feed, "read_post", wraps=feed.read_post) as post:
            batches = audit.bound_batches(*self.args)
            d, kind, original, valid = next(batches)
            self.assertEqual((d, kind, len(original), len(valid)), (feed.prior.D, "pre", 5, 4))
            post.assert_not_called()
            self.assertEqual([k for _, k, _, _ in batches], ["post", "pre", "post"])
        one = audit.inspect_day(*self.args)
        self.assertEqual(one, audit.inspect_day(*self.args))
        self.assertTrue(one["ranking"]["selected"]["same_order"])
        self.assertEqual(one["excluded_rank_reject"], {"missing_book": 1})
        self.assertNotIn("302132", json.dumps(one))
        with self.assertRaises(ValueError):
            audit.inspect_day(*self.args[:-1], "b"*64)
        with self.assertRaises(ValueError):
            audit.inspect_day(*self.args[:-2], dict(self.args[-2], mode="snapshot"), self.args[-1])

    def test_excluded_key_must_be_present(self):
        for name in ("read_pre", "read_post"):
            read = getattr(feed, name)
            def corrupt(*args):
                for row in read(*args):
                    if row["code"] == "302132":
                        row["exchange"] = "XSHG"
                    yield row
            with patch.object(feed, name, corrupt), self.assertRaises(ValueError):
                audit.inspect_day(*self.args)

    def test_tail_integrity(self):
        read = feed.read_post
        def extra(*args):
            yield from read(*args)
            yield {}
        with patch.object(feed, "read_post", extra), self.assertRaises(ValueError):
            audit.inspect_day(*self.args)
        payload = self.folder / DAY / "post.jsonl.gz"
        data = bytearray(payload.read_bytes())
        data[-1] ^= 1
        payload.write_bytes(data)
        with self.assertRaises(ValueError):
            audit.inspect_day(*self.args)
