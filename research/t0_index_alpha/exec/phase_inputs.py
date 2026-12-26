"""Read only the signed offline partitions, with entry evidence isolated from exit evidence."""

import importlib.util
from pathlib import Path

from . import after_pages as pg
from .after_pages import DAYS, TIMES, S, digest, fingerprint, require, sealed
from .close_audit import load

JOIN = Path("/tmp/wangly-t0ia-join-w20")
M28 = Path("/tmp/wangly-t0ia-model-w28/daily")
SAMPLE = "dccb9437e4685c4a22c66c8cdd2c380430b70fac11c57a33c2525ae0f9f24fa5"
CLOCK = "321a3362e96ba14b5bd698e3c9b390f113b501f5be430873d4adafbd5f106c47"
PARENT = "642a746117c4faedfeaf6d3ed52f43257738874db61bab6dc5be511a31e824fd"
MANIFEST = "5024ba35f2e33a0f6e111bad9ecfa24564519662e91ec6714fa3d49bb7bba32b"
READER = "1d9334659e22dafe9421d667bbcbfd72db216ba273e0a4add1c83914e04b01a8"
ARMS = ("T", "D", "B")
D = TIMES[1]
DECISIONS = {"D": D, "D1": D - S, "D2": D - 2 * S}


def entry_rows():
    src = JOIN / "deps/research/t0_index_alpha/model/sealed_import.py"
    require(src.resolve() == src and digest(src) == READER, "reader")
    spec = importlib.util.spec_from_file_location("frozen_import", src)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    result = {}
    for day in DAYS:
        for arm in ARMS:
            opening, receipt = [
                mod.read_phase(M28, MANIFEST, day, arm, p) for p in ("entry_plan", "entry_report")
            ]
            for o, x in zip(opening, receipt, strict=True):
                require(
                    mod.base(o) == mod.base(x)
                    and o["order_id"] == x["order_id"]
                    and o["side"] == x["side"] == "buy"
                    and x["simulated"] is True
                    and x["fill_ns"] is None
                    and o["decision_ns"] == TIMES[0],
                    "opening",
                )
                q = x["filled"]
                if q is not None:
                    require(
                        TIMES[0] < x["event_ns"] < x["received_ns"] <= TIMES[0] + 6 * S
                        and x["received_ns"] >= TIMES[0] + 3 * S
                        and x["ack_ns"] == x["received_ns"] + 50000000 <= min(DECISIONS.values())
                        and x["fee_1e7"] == x["gross_fen"] * 9
                        and 0 <= q <= o["qty_if_priced"],
                        "entry clock",
                    )
                result[day, o["code"], arm] = {
                    "filled": q,
                    "entry_limit": o["limit_fen"],
                    "entry_n": o["qty_if_priced"],
                    "ack": x["ack_ns"],
                    "gross": x["gross_fen"],
                    "fee": x["fee_1e7"],
                    "order_id": o["order_id"],
                }
    require(len(result) == 381, "requests")
    return result


class Archive:
    def __init__(self):
        self.sums = {n: sealed(pg.ROOTS[n] / "summary.json", h) for n, h in pg.SUMS.items()}
        self.u = self.sums[27]
        root = pg.ROOTS[27]
        gate = sealed(root / "gate.json", self.u["gate"])
        lock = sealed(root / "lock.json", gate["locked"], gate["identity"])
        self.plans = gate["plans"]
        self.old = lock["excluded"]
        self.pairs = [(d, c) for d, c, t in self.old[::2]]
        self.keys = sorted((d, c) for d in DAYS for c in lock["roster"][d])
        require(
            len(set(self.keys)) == 209
            and len(set(self.pairs)) == 8
            and set(self.pairs) <= set(self.keys)
            and self.old == [[d, c, t] for d, c in self.pairs for t in TIMES]
            and gate["windows"]
            == {
                "pre": [["09:34:59", "09:35:05"], ["11:19:54", "11:20:00"]],
                "post": [["09:35:05", "09:35:11"], ["11:20:00", "11:20:06"]],
            }
            and self.plans == lock["plans"]
            and len(self.plans) == len(self.u["pages"]) == 36,
            "window",
        )
        self.new = {
            d: [c for dt, c in self.keys if dt == d and (dt, c) not in self.pairs] for d in DAYS
        }
        require(
            all(fingerprint(v) == gate["axis"][day]["keys_sha256"] for day, v in self.new.items()),
            "axis",
        )

    def read(self, phase):
        pre = phase == "pre"
        require(phase in ("pre", "post"), "phase")
        out = {}
        for day in DAYS:
            offset = 0
            for i, q in enumerate(self.plans):
                if (q["phase"], q["day"]) != (phase, day):
                    continue
                end = offset + q["keys"]
                codes = self.new[day][offset:end]
                path = pg.ROOTS[27] / "pages" / f"{i:02}"
                if path.with_suffix(".json").exists() and path.with_suffix(".started").exists():
                    rows = pg.ranged(
                        pg.ROOTS[27],
                        self.u["gate" if pre else "prior"],
                        i,
                        q,
                        self.u["pages"][i],
                        codes,
                    )
                    out.update({(day, c): v[1] for c, v in rows.items()})
                else:
                    out.update({(day, c): None for c in codes})
                offset = end
            require(offset == len(self.new[day]), "coverage")
        w = 26 if pre else 25
        for j in range(1, 16, 2):
            key = self.old[j]
            path = pg.ROOTS[w] / "pages" / f"{j:02}"
            exists = all(path.with_suffix(ext).exists() for ext in (".started", ".json", ".raw"))
            out[tuple(key[:2])] = (
                pg.legacy(pg.ROOTS[w], self.sums[w]["pages"], self.sums[w]["gate"], j, key, pre)
                if exists
                else None
            )
        require(sorted(out) == self.keys, "keys")
        return out


def original(entries):
    anon = load(JOIN / "anonymous.json", SAMPLE)
    doc = sealed(JOIN / "private/clock.json", CLOCK, PARENT)
    require(
        fingerprint(doc["rows"]) == doc["report"]["details_sha256"]
        and anon["counts"] == {"queries": 0, "keys": 209, "requests": 381},
        "capture",
    )
    rows = {}
    for row in doc["rows"]:
        k = row["day"], row["code"], row["arm"]
        o = entries[k]
        fill = row["results"]["original"]["entry"] or {}
        require(
            row["order"]["n"] == o["entry_n"]
            and row["order"]["buy"] == o["entry_limit"]
            and all(
                fill.get(a) == o[b]
                for a, b in (
                    ("ack", "ack"),
                    ("gross_fen", "gross"),
                    ("filled", "filled"),
                    ("fee_1e7", "fee"),
                )
            )
            and k not in rows,
            "fixed entry",
        )
        rows[k] = row
    require(rows.keys() == entries.keys(), "roster")
    return anon, rows
