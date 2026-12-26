"""Synthetic primary-only coverage, paired accounting and immutable replay."""

import tempfile
from collections import Counter
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

from research.t0_index_alpha.exec import primary_run as job
from research.t0_index_alpha.exec import primary_stats as stats
from research.t0_index_alpha.exec import tail_book as b
from research.t0_index_alpha.exec import tail_run
from research.t0_index_alpha.exec.test_tail import BUILD, DAY, D, order, page


def sample():
    orders = []
    for i in range(3):
        r = order()
        q = 300 if i != 1 else 0
        p = {
            "id": str(i),
            "market": "XSHE",
            "code": f"{i + 1:06}",
            "ns": D,
            "board": "main",
            "side": "sell",
            "upper": 1100,
            "bid": 999,
            "ask": 1001,
            "q": q,
            "available": D,
        }
        cover = r["cover"] if q else 0
        orders.append(
            {
                "pre": p,
                "arms": [[q, cover, cover, b.ceiling(q * 999 * 59), q * 999, 1]],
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
        )
    return orders


class Primary(TestCase):
    @skipUnless((BUILD / "tail_plan.py").exists(), "pinned W19 planner")
    def test_selection(self):
        orders = sample()
        plan = job.planner(BUILD / "tail_plan.py")
        plans = {}
        for kind, indices in (("pilot", [0]), ("primary", [0, 2])):
            pages, cost = plan(DAY, orders, indices)
            plans[kind] = {"pages": pages, "budget": cost}
        z = {
            "day": DAY,
            "eligible": False,
            "orders": orders,
            "plans": plans,
            "queries": 0,
            "existing_verified_pages": 0,
        }
        frozen, pages = job.pilot(DAY, z, plan, primary=True)
        subset, old = job.pilot(DAY, z, plan)
        self.assertEqual(frozen[:1], subset)
        self.assertEqual(job.mapping(pages, old), [0, 1, None, None])
        self.assertEqual([o["idx"] for o in frozen], [0, 2])
        z["plans"]["primary"] = plans["pilot"]
        with self.assertRaises(ValueError):
            job.pilot(DAY, z, plan, primary=True)

    def test_bounds(self):
        p = page()
        for items in ([p, p], [p | {"end_exclusive_ns": p["end_exclusive_ns"] + 1}]):
            with self.assertRaises(ValueError):
                job.mapping(items, [p])
        job.budget(Counter(size=job.CAP - job.PAGE, attempts=744))
        for c in (Counter(attempts=745), Counter(size=job.CAP - job.PAGE + 1)):
            with self.assertRaises(ValueError):
                job.budget(c)

    def test_interruption(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(tail_run, "invoke", side_effect=AssertionError),
        ):
            root = Path(tmp).resolve()
            p = page() | {"render": "locked"}
            with self.assertRaises(ValueError):
                job.request(root, p, {}, True)
            job.commit(root / "started.json", {})
            self.assertTrue(job.request(root, p, {}, False)[1]["incomplete"])
            with self.assertRaises(ValueError):
                job.request(root, p, {"other": 1}, False)

    def test_pair(self):
        t = order()
        q = {
            "quote": {"ask": 1001, "bid": 999},
            "links": [[0, k] for k in ("open", *b.HORIZONS)],
        }
        books = {}
        for m in b.MODES:
            books[0, "open", m] = {
                "reason": "ok",
                "bid": [[999, 250]],
                "e": D + 4 * b.S,
                "r": D + 5 * b.S,
            }
            for h in b.HORIZONS:
                books[0, h, m] = {
                    "reason": "ok",
                    "ask": [[1001, 200 if m == "base" else 100]],
                    "e": D + 3604 * b.S,
                    "r": D + 3605 * b.S,
                }
        books[0, "session_end", "strict"] = {"reason": "no_frame"}
        rows, _ = b.report([t], [q], books)
        table = stats.slices([t], rows, {0: "outside"}, {0})
        self.assertEqual(table["base_60m"]["outside"]["any_pair"], 1)
        a = table["pair_60m"]["all"]
        self.assertEqual((a["common_qty"], a["base_extra_qty"]), (100, 100))
        self.assertAlmostEqual(a["common_strict_minus_base_yuan"], 0)
        z = table["pair_session_end"]["all"]
        self.assertEqual((z["common_qty"], z["base_opposite_missing_qty"]), (0, 200))
        self.assertEqual(table["strict_session_end"]["pilot"]["exit_unknown"], 200)
        with self.assertRaises(ValueError):
            stats.slices([t], rows[:-1], {0: "within"}, set())
        rows[0]["values"]["close_fee_1e7"] += 1
        with self.assertRaises(ValueError):
            stats.slices([t], rows, {0: "within"}, set())

    def test_reuse_only(self):
        p = page() | {"render": "sealed"}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(job, "OLD", Path(tmp).resolve()),
            patch.object(tail_run, "invoke", side_effect=AssertionError),
        ):
            root = job.OLD / DAY / "00"
            root.mkdir(parents=True)
            z = {"plan": "plan", "orders": "orders"}
            j = job.identity("orders", 0, "plan", p)
            job.commit(root / "started.json", j)
            f = root / "page.raw"
            f.write_bytes(b'{"queries":1,"bytes":0,"rows":0,"wait_s":0,"drain_s":0}\n')
            meta, _ = tail_run.validate(f.read_bytes())
            job.commit(
                root / "receipt.json",
                {"identity": j, "meta": meta, "sha256": job.digest(f), "elapsed_us": 1},
            )
            old = z, {"pages": [p]}, {"pages": [job.manifest(root)]}
            self.assertEqual(job.old_packet(DAY, 0, p, old)[1]["reuse"], 1)
            with self.assertRaises(ValueError):
                job.old_packet(DAY, 0, p | {"render": "other"}, old)
            f.write_bytes(b"")
            with self.assertRaises(ValueError):
                job.old_packet(DAY, 0, p, old)

    def test_position(self):
        src = sample()
        gate = {
            "chain": {DAY: [stats.PINS[DAY], "post"]},
            "slots": [[D, *src[0]["ends"]]],
        }
        rows = [[10, 0, 4, 0, 0, [], [], [], o["arms"]] for o in src]
        body = {
            "pins": {"day": DAY, "protocol": stats.PROTOCOL, "join": stats.PINS[DAY]},
            "result": {"rows": rows},
        }
        with (
            patch.object(stats, "signed", return_value={"orders": src}),
            patch.object(
                stats,
                "checked",
                side_effect=lambda *args: {
                    "body": body,
                    "sha256": job.fingerprint(body),
                },
            ),
        ):
            self.assertEqual(stats.proxy(DAY, gate), {0: "within", 2: "within"})
            rows.reverse()
            rows[0], rows[1] = rows[1], rows[0]
            with self.assertRaises(ValueError):
                stats.proxy(DAY, gate)

    def test_signed_gate(self):
        body = {"days": list(job.DAYS)}
        doc = {"body": body, "sha256": job.fingerprint(body)}
        self.assertEqual(stats.gate_body(doc), body)
        doc["body"]["days"].pop()
        with self.assertRaises(ValueError):
            stats.gate_body(doc)
