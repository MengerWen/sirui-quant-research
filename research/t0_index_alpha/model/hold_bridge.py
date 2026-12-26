"""Audit W34 on sealed host artifacts. Private books stay on the host."""

import argparse
import gzip
import json
import math
import os
import sys
from importlib.metadata import version
from pathlib import Path

from . import keep_orders as ko
from .frozen_rank import fingerprint, require, sha256_file
from .run_folds import encode

inv, cb = ko.inv, ko.cb
T = json.loads((cb.HERE / "hold_trial.json").read_bytes())
ROOT = Path("/tmp/wangly-t0ia-model-w35")
PARENT = ROOT.with_name("wangly-t0ia-model-w32")
PLAN = inv.ROOT / "output"
PAIRS = {
    "A-H": ("A", "H"),
    "A-D": ("A", "D"),
    "A-B0": ("A", "B0"),
    "B0-D": ("B0", "D"),
    "A-B": ("A", "B"),
}
PARTS = ("enter", "leave", "up", "down")
MODES = ("own", "four")
BOARDS = inv.f.BOARDS
FIELDS = [
    "n",
    "principal",
    "missing",
    "missing_cash",
    "flagged",
    "flag_net",
    "mid",
    "entry_drag",
    "exit_drag",
    "buy_fee",
    "sell_fee",
    "observed",
    "net",
]
CASH = ("A", "H", "D", "B0")
total = math.fsum


def amount(book):
    return total(book.values())


def split(left, right, x, y):
    """Signed residuals after cancelling the smaller holding in each name."""
    require(0 <= x <= 1 and 0 <= y <= 1, "amplification")
    out = {name: {} for name in PARTS}
    matched = {}
    for c in sorted(left.keys() | right.keys()):
        a, b = x * left.get(c, 0.0), y * right.get(c, 0.0)
        if a and b:
            matched[c] = min(a, b)
        if a != b:
            part = ("up" if b else "enter") if a > b else ("down" if a else "leave")
            out[part][c] = a - b
    offset = amount(matched)
    cb.agree(offset + amount(out["enter"]) + amount(out["up"]), amount(left) * x)
    cb.agree(offset - amount(out["leave"]) - amount(out["down"]), amount(right) * y)
    return out, matched


def residual(cell, mode, pair):
    names = PAIRS[pair]
    return split(
        *(cell["books"][k] for k in names), *(cell["scale"][mode][k] for k in names)
    )


def freeze(plan, row, intent):
    day = plan["date"]
    results = ko.from_intent(day, row, plan, intent)
    out = {}
    for key, maps in results.items():
        scope, budget, arm, _method = key.split("/")
        books = dict(maps, H=results[f"{scope}/{budget}/{arm}/market2"]["B"])
        for ref, name in (("D", "D"), ("B0", "B")):
            money = plan["arms"][scope + "/" + name]["budgets"][budget]["market2"][
                "money"
            ]
            ko.compose(money, plan["cap"], int(budget), None)
            books[ref] = money
        p = {k: amount(m) for k, m in books.items() if m is not None}
        common = min(p[k] for k in CASH)
        require(common > 0 and p["B"] + inv.EPS >= p["H"], "four principals")
        # B fill contains H with its original allocation. B is a diagnostic fifth leg.
        require(all(books["B"][c] == v for c, v in books["H"].items()), "head")
        held = set(books["A"]) - set(books["C"] or {})
        require(all(books["A"][c] == books["B"][c] for c in held), "reserve")
        h = total(books["A"][c] for c in held)
        cap = total(plan["cap"][c] for c in books["C"] or {})
        cb.agree(p["A"], h + min(p["B"] - h, cap))
        cell = {
            "books": books,
            "min": common,
            "held": h,
            "selected_cap": cap,
            "idle": {
                k: max(0.0, int(budget) - v * (1 + inv.w.BUY)) for k, v in p.items()
            },
            "scale": {
                "own": dict.fromkeys(CASH + ("B",), 1.0),
                "four": {k: min(1.0, common / p[k]) for k in CASH + ("B",)},
            },
        }
        cell["parts"] = {
            mode: {pair: fingerprint(residual(cell, mode, pair)) for pair in PAIRS}
            for mode in MODES
        }
        out[key] = cell
    return {"day": day, "previous": row["prior"], "lag": row["lag"], "groups": out}


def read_difference(root, full_sha, day, key, mode, pair):
    """Host-only signed reader. Return CNY differences and cancelled amounts."""
    require(root == ROOT and root.resolve() == root, "host")
    manifest = inv.oof._load(root / "full.json", full_sha)
    require(day in manifest["orders"] and "2024-07-01" <= day <= "2025-09-30", "day")
    doc = inv.oof._load(root / "orders" / (day + ".json"), manifest["orders"][day])
    cell = doc["groups"][key]
    diff = residual(cell, mode, pair)
    require(
        doc["day"] == day and fingerprint(diff) == cell["parts"][mode][pair], "delta"
    )
    return diff


def vector(money, quotes, flags):
    v = inv.values(money, quotes, flags)
    observed = v["observed"]
    cb.agree(
        observed,
        v["mid"] - v["entry_drag"] - v["exit_drag"] - v["buy_fee"] - v["sell_fee"],
    )
    return [
        v["n"],
        v["principal"],
        v["missing"],
        total(abs(cash) for c, cash in money.items() if c not in quotes),
        v["no_long"],
        v["flag_net"],
        *(v[k] for k in inv.FIELDS[:-1]),
        observed,
        v["net"],
    ]


def price(doc, quotes, flags):
    out = {}
    for key, cell in doc["groups"].items():
        boards = {}
        for b in BOARDS:
            books = {
                k: None if m is None else vector(inv.subset(m, b), quotes, flags)
                for k, m in cell["books"].items()
            }
            boards[b] = {"books": books, "own": {}, "four": {}}
        for mode in MODES:
            for pair, (l, r) in PAIRS.items():
                parts, offset = residual(cell, mode, pair)
                require(
                    fingerprint((parts, offset)) == cell["parts"][mode][pair],
                    "preprice",
                )
                for b, block in boards.items():
                    matched = inv.subset(offset, b)
                    rows = [
                        vector(inv.subset(parts[t], b), quotes, flags) for t in PARTS
                    ]
                    s = cell["scale"][mode]
                    u, v = block["books"][l], block["books"][r]
                    for i in (1, 5, 6, 7, 8, 9, 10, 11):
                        cb.agree(total(a[i] for a in rows), s[l] * u[i] - s[r] * v[i])
                    block[mode][pair] = [len(matched), amount(matched), rows]
        out[key] = {
            k: cell[k] for k in ("min", "held", "selected_cap", "idle", "scale")
        }
        out[key]["boards"] = boards
    return out


def check_binding(day, pin, order_sha, result, quote_sha):
    require(
        result["identity"] == [pin, day, order_sha, quote_sha]
        and result["data"]["date"] == day
        and result["data"]["plan"] == order_sha,
        "quote binding",
    )


def prices(day, row, reg29):
    # W29 checkpoint identity binds the exact W23 Parquet bytes to this plan.
    path = inv.a.ROOT / "cache" / (day + ".parquet")
    require(day in reg29["eligible"] and path.resolve() == path, "cache")
    if not path.is_file():
        return {}, set(), None
    require(path.stat().st_size <= 128 << 20, "size")
    with inv.f.pq.ParquetFile(path) as pf:
        inv.f.shards.date_bounds(pf, "date", day, day)
    data = path.read_bytes()
    pin = cb.digest(data)
    signed = inv.oof._load(PLAN / "days" / (day + ".json"), row["result_sha256"])
    check_binding(day, fingerprint(reg29), row["plan_sha256"], signed, pin)
    frame = inv.f.shards._day_table(
        data, day, inv.f.shards.QUOTE_FIELDS + inv.e.PRICE + ["no_long"]
    )
    require(
        fingerprint(sorted(frame.index)) == reg29["day_keys"][day]
        and frame.no_long.notna().all(),
        "keys",
    )
    return (*inv.e.windows(frame), pin)


def bind():
    require(
        ROOT.resolve() == ROOT
        and cb.HERE == ROOT / "repo/research/t0_index_alpha/model",
        "root",
    )
    reg = inv.oof._load(PARENT / "bundle.json", ko.TRIAL["bundle"])["registration"]
    ko.check_deps(reg)
    cal = ko.host.lc.calendar(reg["calendar"], set(reg["days"]))
    prior = inv.oof._load(inv.ROOT / "registration.json", T["registration29"])
    require(
        prior["eligible"] == reg["days"]
        and prior["objects"] == inv.OBJECTS
        and len(cal) == 308
        and len(reg["days"]) == 109
        and sum(cal[d]["lag"] for d in reg["days"]) == 99,
        "axis",
    )
    require(
        [sys.version.split()[0], *(version(n) for n in ("numpy", "pandas", "pyarrow"))]
        == T["versions"],
        "versions",
    )
    rev = cb.git("rev-parse", "HEAD").decode().strip()
    require(
        rev == os.environ["REV"] and not cb.git("status", "--porcelain"), "revision"
    )
    files = (
        "keep_orders.py",
        "keep_trial.json",
        "hold_trial.json",
        "hold_bridge.py",
        "hold_review.py",
        "test_hold_bridge.py",
    )
    pins = {n: sha256_file(cb.HERE / n) for n in files}
    deps = {
        n: sha256_file(Path(mod.__file__))
        for n, mod in list(sys.modules.items())
        if n.split(".")[0] in {"base", "capacity", "factor"}
        and getattr(mod, "__file__", None)
    }
    registration = {
        "trial": T,
        "base": ko.TRIAL,
        "days": reg["days"],
        "gate": reg["gate"],
        "calendar": cal,
        "scripts": pins,
        "loaded": deps,
        "revision": rev,
        "order": "freeze all, seal, check W29 evidence, price",
    }
    return reg, prior, cal, registration


def checkpoint(day, order, registration, result, done, build, verify):
    identity = {"day": day, "order": order, "registration": registration}
    if done.exists() or verify:
        mark = inv.oof._load(done)
        require(
            mark["identity"] == identity and sha256_file(result) == mark["sha"],
            "checkpoint",
        )
        return mark["sha"]
    data = build()
    pin = cb.immutable(result, dict(identity=identity, **data))
    cb.immutable(done, {"identity": identity, "sha": pin})
    return pin


def run(mode, admit=None):
    reg, prior, cal, registration = bind()
    run_id = cb.immutable(ROOT / "registration.json", registration, mode != "register")
    if mode == "register":
        return run_id
    verify = mode == "verify"
    gate = mode == "gate"
    if not gate:
        require(bool(admit), "admission")
        signed = inv.oof._load(ROOT / "gate.json", admit)
        require(
            signed["registration"] == run_id
            and sorted(signed["orders"]) == reg["gate"],
            "admission",
        )
    dates = reg["gate"] if gate else reg["days"]
    orders, results = {}, {}
    for day in dates:
        row = reg["calendar"][day]
        path = ROOT / "orders" / (day + ".json")
        if verify:
            orders[day] = sha256_file(path)
            continue
        plan = inv.oof._load(PLAN / "plans" / path.name, row["plan_sha256"])["data"]
        require(
            plan["date"] == day and plan["axis_sha256"] == prior["day_keys"][day], "day"
        )
        intent = ko.host.read_orders(PARENT, ko.TRIAL["intent"], day)
        doc = freeze(plan, cal[day], intent)
        orders[day] = cb.immutable(path, doc)
    stage = "gate" if gate else "full"
    cb.immutable(
        ROOT / (stage + "-orders.json"),
        {"registration": run_id, "orders": orders},
        verify,
    )
    for day in dates:
        name = day + ".json"

        def build(dt=day, fn=name):
            locked = inv.oof._load(ROOT / "orders" / fn, orders[dt])
            q, flags, pin = prices(dt, reg["calendar"][dt], prior)
            return {"cache": pin, "items": price(locked, q, flags)}

        results[day] = checkpoint(
            day,
            orders[day],
            run_id,
            ROOT / "days" / name,
            ROOT / "done" / name,
            build,
            verify,
        )
        if not gate and day in reg["gate"]:
            require(
                signed["orders"][day] == orders[day]
                and signed["results"][day] == results[day],
                "gate identity",
            )
    manifest = {
        "orders": orders,
        "results": results,
        "registration": run_id,
        "fields": FIELDS,
        "parts": PARTS,
        "version": T["version"],
        "tradable": False,
    }
    pin = cb.immutable(ROOT / (stage + ".json"), manifest, verify)
    if verify:
        export(pin, manifest)
    return pin


def export(pin, manifest):
    """Only release the closed numeric schema, after validation and signed day binding."""
    from .hold_review import validate

    target = ROOT / "anonymous.json.gz"
    tmp = ROOT / "anonymous.part"
    with (
        tmp.open("wb") as out,
        gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0) as stream,
    ):
        stream.write(encode({"pin": pin, "manifest": manifest}) + b"\n")
        for day, h in manifest["results"].items():
            item = inv.oof._load(ROOT / "days" / (day + ".json"), h)
            validate(item, manifest, day)
            stream.write(encode(item) + b"\n")
    if target.exists():
        require(sha256_file(tmp) == sha256_file(target), "export conflict")
        tmp.unlink()
    else:
        os.link(tmp, target)
        tmp.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=T["sequence"])
    parser.add_argument("--admit")
    args = parser.parse_args()
    print(run(args.mode, args.admit))
