"""Read sealed XSHE intent and retained page chains without loading the acquisition stack."""

import ast
import json
import re
import subprocess
from collections import Counter
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

from .close_audit import load
from .seal import digest, fingerprint, require

MODEL = "f9f55f3650d2b913fb3010be91a137f00cdbba44"
EXEC = "b70d3966419b0d2cc2e10767ee3c52f6fbd443b8"
BIN = "d5df0d433a3cd4eacf0a07889b9010e7fd50e520fc201a18db84b15b0f603296"
DAYS = ("2024-12-16", "2024-12-17", "2024-12-20", "2024-12-25")
S = 10**9
TIMES = (34505 * S, 40800 * S)
ROOTS = {i: Path(f"/tmp/wangly-t0ia-model-w{i}") for i in (25, 26, 27)}
SUMS = {
    25: "6f012774f996da469c083d893dda12cd8eb2c7dde4aff674302231f3b3d463bf",
    26: "97721475847604e3f7504eae2e22241492ef80c6671e55f28f5895e254920598",
    27: "9f3a2ad08ffba50716d3e2ec8dd7c5979199e52decdb4c5b85b862fba1ac2f00",
}
SOURCES = {
    "exec/close_audit": "3c9c5c353830fb7f301263e6d7ab9d469dc92f0e7c2df5553193ffd51669c694",
    "exec/relay_probe": "7a5972503cd2f8d6c091ff9b1ab30ed8b60039ba772919094f4c7304ccda7b70",
    "model/cash_windows": "65c5b1acf12ab4a8ecba4cdfa669c87106097e0cc76fb31f8ae6195f27b05529",
    "model/depth_probe": "f47eb1711006af40a21b0a7555966683e52fb1d96bf1fdd612c8301038478ab9",
    "model/prior_limits": "1e7370e9cb5b29f30d955eddbe991d25e652343b518b7c0825784241dbdb9978",
    "model/range_limits": "615128db927bdb1f9a2f619a3708a276c4503a25b2b43d81e09a19c9b72291e5",
}


def library(archive, binary):
    """Load only pinned leaf definitions. Exclude all module initializers, SQL and checkpoint writers."""

    def take(name, names, **kw):
        path = archive / "research/t0_index_alpha" / (name + ".py")
        raw = path.read_bytes()
        require(sha256(raw).hexdigest() == SOURCES[name], "archive source")
        tree = ast.parse(raw)

        def selected(x):
            if isinstance(x, ast.FunctionDef):
                return x.name
            if isinstance(x, ast.Assign) and isinstance(x.targets[0], ast.Name):
                return x.targets[0].id

        tree.body = [n for n in tree.body if selected(n) in names.split()]
        require(len(tree.body) == len(names.split()), "definitions")
        env = dict(
            require=require, re=re, json=json, datetime=datetime, Counter=Counter, Decimal=Decimal, **kw
        )
        exec(compile(tree, str(path), "exec"), env)  # noqa: S102 - digest-pinned AST allowlist
        return SimpleNamespace(**{k: env[k] for k in names.split()})

    w = take("model/cash_windows", "CASH BUY LIMIT")
    rp = take("exec/relay_probe", "match", sweep=take("exec/close_audit", "sweep").sweep)
    p = take("model/depth_probe", "DAYS TIMES S invoke decode", BIN=binary, subprocess=subprocess)
    require((p.DAYS, p.TIMES, p.S) == (DAYS, TIMES, S), "clocks")
    m = take(
        "model/prior_limits",
        "PRICE_SCALE LEGS stamp quote latest order leg replay collect",
        S=S,
        TIMES=TIMES,
        w=w,
    )
    r = take("model/range_limits", "intent books additional", m=m, p=p, TIMES=TIMES, Fraction=Fraction)
    return SimpleNamespace(r=r, m=m, rp=rp)


def sealed(path, pin, identity=None):
    require(path.resolve() == path.absolute(), "alias")
    obj = load(path, pin)
    require(
        set(obj) == {"identity", "data", "sha256"}
        and fingerprint(obj["data"]) == obj["sha256"]
        and (identity is None or identity == obj["identity"]),
        "checkpoint",
    )
    return obj["data"]


def legacy(root, pins, gate, index, key, pre):
    path = root / "pages" / f"{index:02}.raw"
    pin = pins[index]
    require(path.resolve() == path.absolute() and path.stat().st_size < 5 << 20, "old path")
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == pin["sha"], "old digest")
    sig = fingerprint([gate, index, key, pin["plan"]])
    record = path.with_suffix(".json")
    require(
        sealed(record, digest(record), sig) == pin and path.with_suffix(".started").is_file(), "old key"
    )
    header, body = raw.split(b"\n", 1)
    meta = json.loads(header)
    require(
        meta == pin["meta"]
        and meta["queries"] == 1
        and meta["bytes"] == len(body) < 4194304
        and meta["rows"] == body.count(b"\n") <= 50000
        and (not body or body.endswith(b"\n")),
        "old size",
    )
    s = body.decode("ascii")
    return s if pre else "".join(key[1] + "\t" + row for row in s.splitlines(True))


def ranged(root, base, i, plan, pin, expected):
    path = root / "pages" / f"{i:02}.json"
    sig = fingerprint([base, i, plan])
    marker = path.with_suffix(".started")
    require(
        marker.resolve() == marker.absolute() and marker.read_bytes() == sig.encode(), "page marker"
    )
    page = sealed(path, pin["page_sha256"], sig)
    rows = page["rows"]
    stats = page["metrics"]
    require(
        pin == dict(stats, index=i, page_sha256=pin["page_sha256"])
        and stats["rows"] == stats["retained"] + stats["discarded"]
        and stats["retained"] == sum(s.count("\n") for pair in rows.values() for s in pair)
        and len(expected) == plan["keys"]
        and sorted(rows) == expected
        and fingerprint(expected) == plan["axis"],
        "page boundary",
    )
    return rows


def freeze(lib, roots):
    sums = {i: sealed(roots[i] / "summary.json", SUMS[i]) for i in SUMS}
    root = roots[27]
    u = sums[27]
    gate = sealed(root / "gate.json", u["gate"])
    identity = gate["identity"]
    lock = sealed(root / "lock.json", gate["locked"], identity)
    plans = gate["plans"]
    require(
        identity["code"] == SOURCES["model/range_limits"]
        and identity["exec_revision"] == EXEC
        and plans == lock["plans"]
        and len(plans) == len(u["pages"]) == 36
        and gate["source"] == "l2.snapshot"
        and gate["queries"] == 0
        and gate["windows"]
        == {
            "pre": [["09:34:59", "09:35:05"], ["11:19:54", "11:20:00"]],
            "post": [["09:35:05", "09:35:11"], ["11:20:00", "11:20:06"]],
        },
        "source",
    )
    old = lock["excluded"]
    require(
        len(old) == 16 and all(day in DAYS and d == TIMES[i % 2] for i, (day, c, d) in enumerate(old)),
        "legacy",
    )
    pairs = [(day, c) for day, c, d in old[::2]]
    require(
        len(set(pairs)) == 8 and old == [[day, c, d] for day, c in pairs for d in TIMES], "legacy axis"
    )
    roster = lock["roster"]
    require(sorted(roster) == list(DAYS), "days")
    universe = {(day, c) for day in DAYS for c in roster[day]}
    require(
        len(universe) == 209
        and set(pairs) <= universe
        and all(re.fullmatch(r"(?:00[0-3]|30[0-2])[0-9]{3}", c) for _, c in universe),
        "axis",
    )
    prior = sealed(root / "prior.json", u["prior"], u["gate"])
    previous = sealed(roots[26] / "prior.json", sums[26]["prior"], sums[26]["gate"])
    split = sum(q["phase"] == "pre" for q in plans)
    require(
        split == 18 and all(q["day"] in DAYS and q["phase"] in ("pre", "post") for q in plans),
        "date plan",
    )
    require(
        prior["pins"] == u["pages"][:split]
        and previous["pins"] == sums[26]["pages"]
        and len(previous["pins"]) == len(sums[25]["pages"]) == 16,
        "pre chain",
    )
    orders = {}
    for phase in ("pre", "post"):
        pre = phase == "pre"
        parts = {}
        for day in DAYS:
            codes = sorted(c for c in roster[day] if (day, c) not in pairs)
            require(fingerprint(codes) == gate["axis"][day]["keys_sha256"], "new axis")
            offset = 0
            for i, q in enumerate(plans):
                if q["phase"] != phase or q["day"] != day:
                    continue
                require((i < split) == pre and q["keys"] > 0, "page order")
                end = offset + q["keys"]
                block = codes[offset:end]
                require(
                    block
                    and block[0][:2] == block[-1][:2]
                    and not any(d == day and block[0] <= c <= block[-1] for d, c in pairs),
                    "range overlap",
                )
                rows = ranged(
                    root, u["gate"] if pre else u["prior"], i, q, u["pages"][i], codes[offset:end]
                )
                parts.update({(day, c): v for c, v in rows.items()})
                offset = end
            require(offset == len(codes), "partition")
        w = 26 if pre else 25
        for i, k in enumerate(pairs):
            parts[k] = [
                legacy(roots[w], sums[w]["pages"], sums[w]["gate"], j, old[j], pre)
                for j in (2 * i, 2 * i + 1)
            ]
        require(set(parts) == universe, "page coverage")
        if pre:
            orders = {
                k: lib.r.intent(*k, roster[k[0]][k[1]]["amounts"], parts[k]) for k in sorted(parts)
            }
            require(
                list(orders.values()) == prior["orders"]
                and [orders[k] for k in pairs] == previous["orders"]
                and sum(len(o["intents"]) for o in orders.values()) == 381,
                "order freeze",
            )
    records = sealed(root / "details.json", u["details"], u["prior"])
    require([(v["day"], v["code"]) for v in records] == list(orders), "original keys")
    return orders, parts, records, u
