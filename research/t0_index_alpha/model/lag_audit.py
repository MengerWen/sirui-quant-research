"""Read-only W31 observer and receipt builder for a sealed on-host run."""

import argparse
import gzip
import json
import math
import statistics
import sys
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

from research.t0_index_alpha.model import lag_host as host
from research.t0_index_alpha.model.cost_bridge import agree, immutable
from research.t0_index_alpha.model.frozen_rank import fingerprint, require, sha256_file
from research.t0_index_alpha.model.run_folds import encode

PIN = "48c2b9baf995f82ccd577818679bfc4148bc2b029e40e0ec558fc9bbdee5805b"
ROOT = Path("/tmp/wangly-t0ia-model-w32")
FIELDS = host.lc.FIELDS
BOARDS = host.lc.BOARDS
inv = host.inv
COLUMNS = (
    "slots",
    "holes",
    "eligible",
    "excluded_pool",
    "new",
    "displaced",
    "missing_prior_cash",
    "comparable",
    "principal_old",
    "principal_new",
    "missing_old",
    "missing_new",
    "missing_cash_old",
    "missing_cash_new",
    "flags_old",
    "flags_new",
    "gross",
    "ranked",
    "net",
)
CASES = [f"{s}/{b}/{a}" for s in inv.e.SCOPES for b in inv.CASH for a in inv.f.ARMS]
LAG = [
    f"{k}/{m}"
    for k in CASES
    if k.split("/")[-1] in inv.f.NEW
    for m in ("market2", "fill")
]


def pick(m, b):
    return m if b == "all" else [c for c in m if c.startswith(b)]


def money(m, q, flags, b):
    keys = pick(m, b)
    missing = [c for c in keys if c not in q]
    vec = [math.fsum(m[c] * q[c][i] * 1e-4 for c in keys if c in q) for i in range(6)]
    agree(vec[-1], vec[0] - math.fsum(vec[1:-1]))
    return {
        "principal": math.fsum(m[c] for c in keys),
        "missing": len(missing),
        "cash": math.fsum(m[c] for c in missing),
        "flags": sum(c in flags for c in keys),
        "vec": vec,
        "net": None if missing else vec[-1],
    }


def observe(frozen, quotes, flags, priced):
    """Only fixed counts, amounts and anonymous hashes are persisted."""
    require(frozen["orders_sha256"] == fingerprint(frozen["orders"]), "intent")
    result = {}
    for key, o in frozen["orders"].items():
        pair = o["paired"]
        a, z = pair or ({}, {})
        row = priced[key]
        boards = {}
        for b in BOARDS:
            old, new = [money(m, quotes, flags, b) for m in (a, z)]
            original = len(pick(o["gross"], b))
            missing = pick(o["missing"], b)
            added = len(pick(o["added"], b))
            lost = len(pick(o["displaced"], b))
            require(
                added == lost
                and len(pick(a, b)) == len(pick(z, b)) == original - len(missing),
                "slots",
            )
            excluded = sum(
                v["missing_pool"] for t, v in o["board"].items() if b in ("all", t)
            )
            valid = bool(pair) and old["net"] is not None and new["net"] is not None
            x, y = (old["net"], new["net"]) if valid else (None, None)
            boards[b] = [
                original,
                len(missing),
                original - len(missing),
                excluded,
                added,
                lost,
                math.fsum(o["gross"][c] for c in missing),
                int(valid),
                old["principal"],
                new["principal"],
                old["missing"],
                new["missing"],
                old["cash"],
                new["cash"],
                old["flags"],
                new["flags"],
                x,
                y,
                y - x if valid else None,
            ]
            if b == "all":
                agree(old["principal"], new["principal"])
                require(
                    row["original"] == original
                    and row["missing"] == len(missing)
                    and row["added"] == added
                    and row["displaced"] == lost,
                    "counts",
                )
                agree(boards[b][6], row["missing_cash"])
                if pair:
                    for ref, r in ((row["gross"], old), (row["ranked"], new)):
                        for k, h in zip(FIELDS[:-1], r["vec"][:-1], strict=True):
                            agree(ref[k], h)
                        agree(ref["observed"], r["vec"][-1])
                        agree(ref["missing_cash"], r["cash"])
                        agree(ref["principal"], r["principal"])
                if valid:
                    agree(row["net"], y - x)
                else:
                    require(row["net"] is None, "unpriced")
        for i, k in enumerate(COLUMNS):
            if k != "comparable" and boards["all"][i] is not None:
                agree(boards["all"][i], boards["00"][i] + boards["30"][i])
        result[key] = boards
    return result


@contextmanager
def board_observer(root):
    """Monitor only the return of the pinned pricing function. Never alter inputs."""
    monitor = sys.monitoring
    tool = 3

    def save(code, offset, value):
        frame = sys._getframe(1)
        require(frame.f_code is code and code is host.lc.price.__code__, "price frame")
        args = frame.f_locals
        frozen = args["frozen"]
        rows = observe(frozen, args["quotes"], args["flags"], value)
        immutable(
            root / "boards" / (frozen["date"] + ".json"),
            {
                "intent": frozen["orders_sha256"],
                "lag": fingerprint(value),
                "rows": rows,
            },
        )

    monitor.use_tool_id(tool, "lag-board-audit")
    try:
        monitor.register_callback(tool, monitor.events.PY_RETURN, save)
        monitor.set_local_events(tool, host.lc.price.__code__, monitor.events.PY_RETURN)
        yield
    finally:
        monitor.set_local_events(tool, host.lc.price.__code__, 0)
        monitor.register_callback(tool, monitor.events.PY_RETURN, None)
        monitor.free_tool_id(tool)


def dist(v):
    ys = [x for x in v if x is not None]
    if not ys:
        return {"n": 0, "mean": None}
    return {
        "n": len(ys),
        "mean": statistics.fmean(ys),
        "median": statistics.median(ys),
        "positive": sum(x > 0 for x in ys),
        "low": min(ys),
        "high": max(ys),
        "drop_max": statistics.fmean(sorted(ys)[:-1]) if len(ys) > 1 else None,
    }


def crosscheck(root, day, reg, run):
    record = reg["calendar"][day]
    name = day + ".json"
    info = inv.oof._load(root / "host/day" / name, run["results"][day])
    pending = host.read_orders(root, run["sha"], day)
    require(info["day"] == day and info["intent"] == run["intents"][day], "binding")
    raw = inv.oof._load(inv.ROOT / "output/days" / name, record["result_sha256"])[
        "data"
    ]
    require(raw["date"] == day and raw["plan"] == record["plan_sha256"], "upstream")
    cells = raw["cells"]
    lag = {}
    if info["lag"]:
        side = inv.oof._load(root / "boards" / name)
        require(
            side["intent"] == pending["orders_sha256"]
            and side["lag"] == fingerprint(info["lag"])
            and set(side["rows"]) == set(LAG),
            "lag signature",
        )
        lag = side["rows"]
    out = {}
    for key in CASES:
        t = info["cost"][key]
        p = cells[key + "/market2/all"]["principal"]
        q = cells[key + "/fill/all"]["principal"]
        ratio = p / q
        agree(t["scale"], ratio)
        boards = {}
        for b in BOARDS:
            a, z = [
                cells[key + "/" + method + "/" + b] for method in ("market2", "fill")
            ]
            vectors = []
            for j in ("shift", "added", "equal"):
                r = t["boards"][b][j]
                v = []
                for k in ("principal", *FIELDS):
                    expected = {
                        "shift": -a[k] * (q - p) / q,
                        "added": (z[k] - a[k]) * ratio,
                        "equal": z[k] * ratio - a[k],
                    }[j]
                    agree(expected, r[k])
                    v.append(r[k])
                vectors.append(v)
            boards[b] = vectors
        out[key] = boards
    head = [
        cells[f"common/3000000/{k}/market2/all"]["net"] for k in ("T_relative_bp", "D")
    ]
    return {
        "cost": out,
        "lag": lag,
        "gap": info["lag_gap"],
        "original_td": head[0] - head[1],
    }


def report(root, pin):
    bundle = host.bind(root, PIN)
    reg = bundle["registration"]
    run = inv.oof._load(root / "host/full.json", pin)
    run["sha"] = pin
    require(run["bundle"] == PIN and run["days"] == reg["days"], "full")
    days = {}
    groups = defaultdict(list)
    axis = sorted(reg["calendar"])
    for d in reg["days"]:
        days[d] = crosscheck(root, d, reg, run)
        has = reg["calendar"][d]["prior"] in reg["days"]
        for g in (
            "all",
            "adjacent" if has else "gap10",
            d[:7],
            "first154" if axis.index(d) < 154 else "last154",
        ):
            groups[g].append(d)
    require(len(groups["adjacent"]) == 99 and len(groups["gap10"]) == 10, "coverage")
    cost, lag = {}, {}
    for g, dates in groups.items():
        cost[g] = {}
        for k in CASES:
            block = cost[g][k] = {}
            for b in BOARDS:
                vals = [days[d]["cost"][k][b] for d in dates]
                block[b] = {
                    "mean": [
                        [statistics.fmean(r[i][j] for r in vals) for j in range(7)]
                        for i in range(3)
                    ],
                    "net": dist([r[2][-1] for r in vals]),
                }
                if g == "all" or (b == "all" and g in ("first154", "last154")):
                    agree(
                        block[b]["net"]["mean"],
                        bundle["targets"][k][b if g == "all" else g],
                    )
        lag[g] = {}
        for k in LAG:
            block = lag[g][k] = {}
            for b in BOARDS:
                rows = [days[d]["lag"][k][b] for d in dates if days[d]["lag"]]
                block[b] = {
                    "count": len(rows),
                    "sums": [math.fsum(col) for col in zip(*(r[:-3] for r in rows))],
                    "gross": dist([r[-3] for r in rows]),
                    "ranked": dist([r[-2] for r in rows]),
                    "net": dist([r[-1] for r in rows]),
                }
    doc = {
        "bundle": PIN,
        "full": pin,
        "days": days,
        "groups": groups,
        "cost": cost,
        "lag": lag,
        "td": {
            g: dist([days[d]["original_td"] for d in ds]) for g, ds in groups.items()
        },
        "cost_rows": ["shift", "added", "equal"],
        "cost_fields": ["principal", *FIELDS],
        "lag_fields": COLUMNS,
        "proxy_only": True,
        "account_net": None,
        "unknown": 199,
    }
    packed = gzip.compress(encode(doc), mtime=0)
    f = root / "anonymous.json.gz"
    if not f.exists():
        with f.open("xb") as stream:
            stream.write(packed)
    require(f.read_bytes() == packed, "receipt")
    return sha256_file(f)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["gate", "full", "verify", "report"])
    parser.add_argument("--pin")
    args = parser.parse_args()
    if args.mode == "report":
        result = report(ROOT, args.pin)
    else:
        with board_observer(ROOT):
            result = host.run(ROOT, PIN, args.mode, args.pin)
    print(json.dumps({"mode": args.mode, "sha256": result}))


if __name__ == "__main__":
    main()
