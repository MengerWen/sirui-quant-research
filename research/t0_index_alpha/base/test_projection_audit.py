"""Synthetic four-date tests, including failure before publication."""

import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from . import projection_audit as audit


def example():
    keys = ["000001", "000002", "300001", "300002"]
    scores = dict(zip(keys, [1.0, 1.0, None, None], strict=True))
    docs = {}
    blocks, plans, pins = {}, {}, {}
    for day in audit.DAYS:
        raw = dict(list(scores.items())[:3])
        raw["300003"] = 10.0
        raw[audit.LATER] = None
        docs[f"w9/projection/{day}.json"] = {
            "date": day,
            "values": {"D": raw, "B": raw.copy()},
        }
        rows = [{"code": k, "scores": {"D": v, "T": v}} for k, v in scores.items()]
        docs[f"w9/output/{day}.json"] = {
            "date": day,
            "decision_ns": audit.DECISION,
            "research_only": True,
            "trading_eligible": False,
            "sources": {"D": audit.PINS["morning-d4b-d-aware.parquet"]},
            "roster_sha256": audit.ROSTERS[day],
            "rows": [dict(r, board=r["code"][:2]) for r in rows],
        }
        blocks[day] = {
            "members": keys,
            "active": [[k, 0.25, 4.0] for k in keys],
            "scores": rows,
            "w9_outside_D": 2,
            "score_sha256": audit.FILES[f"w9/output/{day}.json"],
        }
        plans[day] = {
            "D": {
                "pool": keys[:2],
                "ranking": keys[:2],
                "head": keys[:1],
                "top5": keys[:1],
            }
        }
        pins[day] = {"D": audit.digests(plans[day]["D"])}
    docs.update(
        {
            "w11/projection.json": {"days": blocks},
            "w11/orders.json": plans,
            "w11/digests.json": pins,
        }
    )
    return docs, audit.sha(json.dumps(keys, separators=(",", ":")).encode())


class TestProjection(unittest.TestCase):
    def test_four_dates(self):
        docs, token = example()
        with patch.object(audit, "ACTIVE_SHA", token):
            result = audit.audit(docs.__getitem__)
        self.assertEqual(set(result), set(audit.DAYS))
        for row in result.values():
            self.assertEqual(
                row["missing_positive"],
                {
                    "total": 2,
                    "roster_excluded": 0,
                    "absent_at_source": 1,
                    "explicit_null": 1,
                    "lost_finite": 0,
                },
            )
            self.assertEqual(row["outside"]["wrong_period"], 1)
            self.assertEqual(row["outside"]["finite"], 1)
            self.assertTrue(all(row["same"].values()))

    def test_rank_boundary(self):
        scores = {f"{n:06d}": 1.0 for n in range(51)}
        plan = audit.order(scores, set(scores))
        self.assertEqual(plan["top5"], ["000000", "000001", "000002"])
        self.assertEqual(plan["head"], plan["top5"][:2])
        raw = {**scores, "300001": 999.0}
        self.assertTrue(all(audit.compare(raw, scores, set(scores))["same"].values()))
        self.assertFalse(audit.compare(raw, scores, set(raw))["same"]["head"])
        for x in (float("inf"), float("nan"), False):
            with self.assertRaisesRegex(ValueError, "nonfinite"):
                audit.compare({"300001": x}, {}, set())

    def test_fail_closed(self):
        day = audit.DAYS[0]
        for trial in ("date", "value", "roster", "order", "period", "weight", "axis"):
            docs, token = example()
            raw = docs[f"w9/projection/{day}.json"]
            out = docs[f"w9/output/{day}.json"]
            if trial == "date":
                raw["date"] = "2025-10-01"
            if trial == "value":
                raw["values"]["D"]["000001"] = 2.0
            if trial == "roster":
                out["roster_sha256"] = "0" * 64
            if trial == "order":
                docs["w11/orders.json"][day]["D"]["ranking"].reverse()
            if trial == "period":
                out["rows"][-1]["code"] = audit.LATER
            if trial == "weight":
                docs["w11/projection.json"]["days"][day]["active"][0][1] = 0
            if trial == "axis":
                docs["w11/orders.json"]["2025-10-01"] = {}
            seen = []

            def load(k, seen=seen, docs=docs):
                seen.append(k)
                return docs[k]

            with (
                self.subTest(trial=trial),
                patch.object(audit, "ACTIVE_SHA", token),
                self.assertRaises(ValueError),
            ):
                audit.audit(load)
            self.assertNotIn(f"w9/projection/{audit.DAYS[1]}.json", seen)

    def test_receipt(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as d:
            p = Path(d).resolve() / "test.json"
            with (
                patch("os.link", side_effect=OSError("interrupted")),
                self.assertRaises(OSError),
            ):
                audit.publish(p, {"n": 1})
            self.assertFalse(p.exists())
            audit.publish(p, {"n": 1})
            pin = audit.sha(p.read_bytes())
            audit.publish(p, {"n": 1})
            with self.assertRaises(ValueError):
                audit.publish(p, {"n": 2})
            self.assertEqual(audit.signed(p, pin), {"n": 1})
            with self.assertRaisesRegex(ValueError, "input digest"):
                audit.signed(p, "0" * 64)
            p.write_bytes(b'{"x":1,"x":2}')
            with self.assertRaisesRegex(ValueError, "duplicate"):
                audit.signed(p, audit.sha(p.read_bytes()))

    def test_lease(self):
        args = [
            "wangly",
            audit.ROOT / "repo",
            "guard-t0ia-base-w12-test.scope",
            datetime(2026, 12, 26, 10, tzinfo=UTC),
        ]
        audit.authorize(*args)
        for n, bad in enumerate(
            ["wenjie", audit.ROOT, "none", datetime(2026, 12, 26, 11, 15, tzinfo=UTC)]
        ):
            with self.assertRaisesRegex(ValueError, "guard or lease"):
                audit.authorize(*args[:n], bad, *args[n + 1 :])
