"""Synthetic sealed-page fixture. The only native operation is depth_page offline."""

import json
import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from research.t0_index_alpha.exec import after_compare as cmp
from research.t0_index_alpha.exec import after_pages as pg
from research.t0_index_alpha.exec.after_pages import DAYS, TIMES, S, fingerprint

TMP = Path(".local-output/t0ia-exec/w23/tmp").resolve()
ARCHIVE = TMP / "archive"
DAY = DAYS[0]
C = "000001"


def write(path, data, identity):
    b = json.dumps(
        {"data": data, "identity": identity, "sha256": fingerprint(data)}, sort_keys=True
    ).encode()
    path.write_bytes(b)
    return sha256(b).hexdigest()


def row(d, event, receipt, qty=200, ask=1001, bid=999, day=DAY, c=C):
    def stamp(delta):
        t = d // S * 1000 + delta
        return f"{day} {t // 3600000:02}:{t // 60000 % 60:02}:{t // 1000 % 60:02}.{t % 1000:03}"

    z = [c, stamp(event), stamp(receipt) if receipt is not None else r"\N", "OFFICIAL_MDDATE_MDTIME"]
    for start, step in ((ask, 1), (bid, -1)):
        z.extend(f"{(start + i * step) / 100:.2f}" for i in range(10))
        z.extend([str(qty)] * 10)
    return "\t".join(z) + "\n"


class Checks(TestCase):
    def test_seal(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp).resolve() / "page"
            pin = write(p, {"rows": []}, 1)
            self.assertEqual(pg.sealed(p, pin, 1), pg.sealed(p, pin, 1))
            with self.assertRaises(ValueError):
                pg.sealed(p, pin, 2)
            p.write_bytes(b"{}")
            with self.assertRaises(ValueError):
                pg.sealed(p, pin, 1)

    def test_same_quantity_and_unknown(self):
        def pos(s, credit):
            return {
                "order": {"n": 200},
                "result": {
                    "entry": {"filled": 200, "gross_fen": 200000},
                    "exit": {"filled": s, "gross_fen": credit},
                    "pending": 200 - s if s else 200,
                },
            }

        a, b = pos(200, 200000), pos(100, 100100)
        r = cmp.compare([{"original": a, "alt": b}, {"original": a, "alt": pos(None, None)}], "alt")
        self.assertEqual(r["counts"]["common_sold"], 100)
        self.assertEqual(r["counts"]["excluded_unknown"], 1)
        self.assertAlmostEqual(r["common_price_yuan"], 0.99941)
        self.assertAlmostEqual(r["quantity_yuan"], 0.68)


@skipUnless(ARCHIVE.is_dir(), "run with pinned git archives")
class Frozen(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lib = pg.library(ARCHIVE, TMP / "depth_page")

    def test_range(self):
        d = TIMES[0]
        first = row(d, 3001, 4000)
        second = row(d, 4001, 6000)
        equal = row(d, 3000, 3100)
        self.assertEqual(cmp.batches(self.lib, DAY, C, d, second + equal + first)[0], first)
        self.assertEqual(
            cmp.batches(self.lib, DAY, C, d, first + row(d, 3000, 4000))[0], first + row(d, 3000, 4000)
        )
        with self.assertRaises(ValueError):
            cmp.batches(self.lib, DAY, C, d, row(d, 6000, 6001))
        with self.assertRaises(ValueError):
            cmp.batches(self.lib, DAY, C, d, row(d, 1, 2, day=DAYS[1]))

    def test_unknown(self):
        m = self.lib.m
        order = m.order(2000, [1000, 1001])
        frame = {"reason": "no_frame"}
        quotes = [{"reason": "ok"}] * 2
        book = {
            "reason": "ok",
            "e": TIMES[0] + 3 * S,
            "r": TIMES[0] + 4 * S,
            "ask": [[1000, 200]],
            "bid": [[1001, 200]],
        }

        def leg(a, b):
            return {
                "order": order,
                "quotes": quotes,
                "principal": 2000,
                "window": None,
                "books": [a, b],
                "result": m.replay(self.lib.rp, order, [a, b]),
            }

        baseline = leg(book, dict(book, e=TIMES[1] + 3 * S, r=TIMES[1] + 4 * S))
        rows = [{"original": baseline, "exit_after": leg(book, frame), "both_after": leg(frame, frame)}]
        result = cmp.reduce_arm(self.lib, rows, self.lib.r.additional([baseline]))
        self.assertIsNone(result["exit_after"]["common_vs_original"]["paired_delta_yuan"])
        self.assertEqual(result["exit_after"]["totals"]["known_pending_shares"], 0)
        self.assertEqual(result["exit_after"]["totals"]["unknown_exit_shares"], 200)
        self.assertEqual(result["both_after"]["totals"]["unknown_entry_shares"], 200)
        self.assertIsNone(result["both_after"]["totals"]["matched_yuan"])

    def test_partial_and_fees(self):
        m = self.lib.m
        b = {
            "reason": "ok",
            "r": TIMES[0] + 4 * S,
            "ask": [[1000, 250]],
            "bid": [[1001, 100], [999, 200]],
        }
        x = m.replay(self.lib.rp, m.order(3000, [1000, 1001]), [b, dict(b, r=TIMES[1] + 4 * S)])
        self.assertEqual(
            (x["pending"], x["entry"]["depth_loss"], x["exit"]["limit_loss"]), (150, 50, 100)
        )
        self.assertEqual(x["entry"]["fee_1e7"], 250000 * 9)
        self.assertEqual(x["exit"]["fee_1e7"], 100100 * 59)
        self.assertEqual(m.replay(self.lib.rp, m.order(1, [1000, 1001]), [])["pending"], 0)

    @skipUnless(os.name == "posix", "native fixture via Linux unittest")
    def test_first_batch(self):
        def pair(*args):
            return cmp.clocks(self.lib, DAY, C, ["".join(row(d, *v) for v in args) for d in TIMES])[0]

        equal = (3000, 3100)
        better = (5000, 6000, 300, 1000, 998)
        a, b = pair(equal), pair(equal, better)
        for i in (0, 1):
            self.assertEqual(a["original"][i]["ask"], b["original"][i]["ask"])
            self.assertEqual(a["both_after"][i]["reason"], "no_frame")
            self.assertEqual(b["both_after"][i]["r"], TIMES[i] + 6 * S)
        for args, reason in [
            ([(3100, 3200), (3100, 3200, 201), better], "same_r"),
            ([(3100, 3200, 0), better], "invalid_depth"),
            ([(3100, 3200, 200, 999, 1000), better], "crossed"),
            ([(3100, None), better], "unknown_clock"),
            ([(3100, 3100)], "clock_invalid"),
            ([(3100, 6001)], "no_frame"),
        ]:
            self.assertEqual(pair(*args)["both_after"][1]["reason"], reason)
        self.assertEqual(pair((3001, 3100), better)["both_after"][0]["ask"][0][0], 1001)

    @skipUnless(os.name == "posix", "native fixture via Linux unittest")
    def test_chain(self):
        with TemporaryDirectory(dir=TMP) as td:
            roots = {i: Path(td) / str(i) for i in pg.SUMS}
            for root in roots.values():
                (root / "pages").mkdir(parents=True)
            with patch.dict(pg.SUMS, synthetic(self.lib, roots)):
                a, priv = cmp.run(self.lib, roots)
                self.assertEqual(len(priv), 381)
                self.assertEqual(a["keys"], 209)
                self.assertNotIn('"code":', json.dumps(a))
                self.assertEqual(a, cmp.run(self.lib, roots)[0])
                print(
                    json.dumps(
                        {
                            "synthetic_only": True,
                            "keys": a["keys"],
                            "requests": a["requests"],
                            "report_sha": fingerprint(a),
                            "details_sha": a["details_sha256"],
                            "reentry": True,
                            "clocks": a["clocks"][DAY],
                            "arms": {
                                k: {
                                    name: {
                                        field: v["totals"].get(field, 0)
                                        for field in (
                                            "entry_filled",
                                            "exit_filled",
                                            "unknown_exit_shares",
                                            "unknown_entry_shares",
                                        )
                                    }
                                    for name, v in arm.items()
                                }
                                for k, arm in a["arms"].items()
                            },
                        },
                        sort_keys=True,
                    )
                )
                for v in a["arms"].values():
                    self.assertGreater(v["original"]["filled_by_event"]["exit"]["equal"], 0)
                    self.assertGreater(v["exit_after"]["totals"]["unknown_exit_shares"], 0)
                    self.assertIsNone(v["both_after"]["account_net"])
                path = roots[27] / "pages/18.json"
                orig = path.read_bytes()
                path.write_bytes((roots[27] / "pages/17.json").read_bytes())
                with self.assertRaises(ValueError):
                    pg.freeze(self.lib, roots)
                path.write_bytes(orig)
                (roots[25] / "pages/00.raw").write_bytes(b"")
                with self.assertRaises(ValueError):
                    pg.freeze(self.lib, roots)


def synthetic(lib, roots):
    """Full-size artificial four-day partitions; no request identifiers from the producer."""
    root = roots[27]
    roster = {}
    plans = []
    axis = {}
    keys = []
    orders = {}
    parts = {}
    for day, n in zip(DAYS, (57, 52, 51, 49), strict=True):
        codes = [f"{i + 1:06}" for i in range(n)]
        roster[day] = {}
        keys.extend([[day, c, t] for c in codes[:2] for t in TIMES])
        axis[day] = {"keys_sha256": fingerprint(codes[2:])}
        for c in codes:
            arms = cmp.ARMS if int(c) <= (22 if day in DAYS[:2] else 21) else cmp.ARMS[:1]
            amounts = {k: 3100 for k in arms}
            roster[day][c] = {"amounts": amounts}
            pre = [row(t, -2000, -1000, day=day, c=c) for t in TIMES]
            post = [
                row(t, 3000, 3100, day=day, c=c)
                + (row(t, 5000, 6000, qty=100, day=day, c=c) if int(c) % 2 else "")
                for t in TIMES
            ]
            parts[day, c] = [pre, post]
            orders[day, c] = lib.r.intent(day, c, amounts, pre)
    old_orders = [orders[d, c] for d, c, t in keys[::2]]
    summaries = {}
    for i in (25, 26):
        pins = []
        for j, key in enumerate(keys):
            d, c, _t = key
            body = parts[d, c][int(i == 25)][j % 2]
            if i == 25:
                body = "".join(line[7:] for line in body.splitlines(True))
            meta = {"queries": 1, "rows": body.count("\n"), "bytes": len(body)}
            raw = (json.dumps(meta) + "\n" + body).encode()
            path = roots[i] / "pages" / f"{j:02}.raw"
            path.write_bytes(raw)
            pin = {"meta": meta, "sha": sha256(raw).hexdigest(), "plan": fingerprint(key)}
            write(path.with_suffix(".json"), pin, fingerprint(["g", j, key, pin["plan"]]))
            path.with_suffix(".started").touch()
            pins.append(pin)
        h = write(roots[i] / "prior.json", {"pins": pins, "orders": old_orders}, "g")
        summaries[i] = write(roots[i] / "summary.json", {"gate": "g", "prior": h, "pages": pins}, "g")
    chunks = []
    for j, phase in enumerate(("pre", "post")):
        for day in DAYS:
            codes = list(roster[day])[2:]
            n = 5 if day in DAYS[:2] else 4
            for i in range(n):
                block = codes[i * len(codes) // n : (i + 1) * len(codes) // n]
                plans.append(
                    {"phase": phase, "day": day, "keys": len(block), "axis": fingerprint(block)}
                )
                chunks.append({c: parts[day, c][j] for c in block})
    ident = {"code": pg.SOURCES["model/range_limits"], "exec_revision": pg.EXEC}
    lock = write(root / "lock.json", {"roster": roster, "plans": plans, "excluded": keys}, ident)
    windows = {
        "pre": [["09:34:59", "09:35:05"], ["11:19:54", "11:20:00"]],
        "post": [["09:35:05", "09:35:11"], ["11:20:00", "11:20:06"]],
    }
    gate = write(
        root / "gate.json",
        {
            "identity": ident,
            "plans": plans,
            "queries": 0,
            "locked": lock,
            "source": "l2.snapshot",
            "axis": axis,
            "windows": windows,
        },
        ident,
    )
    pins = []
    for i, (plan, rows) in enumerate(zip(plans, chunks, strict=True)):
        if i == 18:
            prior = write(root / "prior.json", {"orders": list(orders.values()), "pins": pins}, gate)
        sig = fingerprint([gate if i < 18 else prior, i, plan])
        path = root / "pages" / f"{i:02}.json"
        count = sum(s.count("\n") for seq in rows.values() for s in seq)
        metrics = {"retained": count, "discarded": 0, "rows": count}
        page = write(path, {"metrics": metrics, "rows": rows}, sig)
        path.with_suffix(".started").write_bytes(sig.encode())
        pins.append(dict(metrics, index=i, page_sha256=page))
    records = []
    groups = []
    for (day, c), o in orders.items():
        books = lib.r.books(day, c, parts[day, c][1])
        arms = {}
        for k, x in o["intents"].items():
            arms[k] = lib.m.replay(lib.rp, x, books)
            groups.append(
                {
                    "day": day,
                    "arm": k,
                    "order": x,
                    "quotes": o["quotes"],
                    "principal": x["principal"],
                    "window": None,
                    "result": arms[k],
                }
            )
        records.append({"day": day, "code": c, "books": books, "arms": arms})

    def group(day=None):
        return {
            k: lib.r.additional([z for z in groups if z["arm"] == k and day in (None, z["day"])])
            for k in cmp.ARMS
        }

    details = write(root / "details.json", records, prior)
    summaries[27] = write(
        root / "summary.json",
        {
            "gate": gate,
            "prior": prior,
            "pages": pins,
            "details": details,
            "arms": group(),
            "daily": {day: group(day) for day in DAYS},
        },
        gate,
    )
    return summaries
