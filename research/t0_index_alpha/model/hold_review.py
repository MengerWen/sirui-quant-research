"""Validate anonymous W35 day vectors and reconcile the independent W34 review."""

import argparse
import gzip
import json
import math
import re
import statistics
from collections import defaultdict
from itertools import product

from . import hold_bridge as h
from .frozen_rank import fingerprint, require, sha256_file
from .keep_bridge import checked

cb, inv = h.cb, h.inv
OUT = cb.LOCAL / "w35"
KEYS = sorted(
    f"{s}/{b}/{a}/{m}"
    for s, b, a, m in product(inv.e.SCOPES, inv.CASH, inv.f.NEW, h.ko.TRIAL["methods"])
)
NAMES = set("ABC") | {"H", "D", "B0"}
mean = statistics.fmean
add = math.fsum


def numbers(seq):
    require(all(type(v) in (int, float) and math.isfinite(v) for v in seq), "numbers")


def vector(row):
    require(len(row) == len(h.FIELDS) and isinstance(row, list), "vector")
    numbers(row[:-1])
    if row[2]:
        require(row[-1] is None, "unknown")
    else:
        numbers(row[-1:])
        cb.agree(row[-1], row[-2])
    cb.agree(row[6] - add(row[7:11]), row[11])


def validate(item, manifest, day):
    require(
        set(item) == {"identity", "cache", "items"} and sorted(item["items"]) == KEYS,
        "schema",
    )
    require(
        item["identity"]
        == {
            "order": manifest["orders"][day],
            "day": day,
            "registration": manifest["registration"],
        },
        "order",
    )
    require(
        item["cache"] is None or re.fullmatch("[0-9a-f]{64}", item["cache"]), "cache"
    )
    for cell in item["items"].values():
        require(
            set(cell) == {"min", "held", "selected_cap", "idle", "scale", "boards"}
            and set(cell["boards"]) == set(h.BOARDS),
            "groups",
        )
        numbers([cell["min"], cell["held"], cell["selected_cap"]])
        require(
            set(cell["scale"]) == set(h.MODES)
            and set(cell["idle"]) in (NAMES, NAMES - {"C"}),
            "cash",
        )
        numbers(cell["idle"].values())
        for s in cell["scale"].values():
            require(set(s) == NAMES - {"C"}, "scale")
            numbers(s.values())
            require(all(0 < x <= 1 for x in s.values()), "scale")
        for b in cell["boards"].values():
            require(set(b) == {"books", *h.MODES} and set(b["books"]) == NAMES, "book")
            for name, row in b["books"].items():
                if name != "C" or row is not None:
                    vector(row)
            for mode in h.MODES:
                require(set(b[mode]) == set(h.PAIRS), "pairs")
                for count, cash, parts in b[mode].values():
                    numbers((count, cash))
                    require(len(parts) == len(h.PARTS), "parts")
                    for row in parts:
                        vector(row)


def audit(item, w34, smaller):
    day = w34["day"]
    rows = {}
    seen = 0
    for key, cell in item["items"].items():
        prefix, method = key.rsplit("/", 1)
        pool = prefix.rsplit("/", 1)[0]
        orig = w34["items"][key]
        head = w34["items"][prefix + "/market2"]
        refs = {
            **orig["all"]["books"],
            "H": head["all"]["books"]["B"],
            "D": w34["heads"][pool + "/D"],
            "B0": w34["heads"][pool + "/B"],
        }
        p = cell["min"]
        cb.agree(p, min(refs[k][0] for k in h.CASH))
        blocks = list(cell["boards"].values())
        for n, v in refs.items():
            legs = [b["books"][n] for b in blocks]
            if v is None:
                require(legs == [None, None], "gap")
                continue
            cb.agree(add(x[1] for x in legs), v[0])
            cb.agree(cell["idle"][n] + v[0] * (1 + inv.w.BUY), float(key.split("/")[1]))
            if all(x[-1] is not None for x in legs):
                cb.agree(add(x[-1] for x in legs), v[1])
                seen += 1
            if n in "ABC":
                for board, b in cell["boards"].items():
                    leg = b["books"][n]
                    exp = orig[board]["books"][n]
                    slots, holes = orig[board]["counts"][:2]
                    require(leg[0] == slots - (holes if n == "C" else 0), "slots")
                    cb.agree(leg[1], exp[0])
                    if leg[-1] is not None:
                        cb.agree(leg[-1], exp[1])
        a, b, g = refs["A"][0], refs["B"][0], refs["H"][0]
        reserved = cell["held"]
        cb.agree(
            reserved, b if not w34["lag"] else orig["all"]["bridge"]["missing_cash"]
        )
        cb.agree(a, reserved + min(b - reserved, cell["selected_cap"]))
        if method == "fill" and a < g - 1e-7:
            require(w34["lag"] and cell["selected_cap"] < b - reserved, "lower cap")
            smaller.append(
                [day, prefix, g - a, b - g, b - a, reserved, cell["selected_cap"]]
            )
        for pair, (l, r) in h.PAIRS.items():
            for mode in h.MODES:
                s = cell["scale"][mode]
                for n in (l, r):
                    cb.agree(s[n] * refs[n][0], p if mode == "four" else refs[n][0])
                components = [leg for block in blocks for leg in block[mode][pair][2]]
                net = None
                if all(x[-1] is not None for x in components):
                    net = add(x[-1] for x in components)
                    cb.agree(net, s[l] * refs[l][1] - s[r] * refs[r][1])
                rows[key, pair, mode] = net
    return rows, seen


def stats(data, days):
    good = [(data[d], d) for d in days if data[d] is not None]
    if not good:
        return {"observed": 0, "days": len(days)}
    v = [x for x, _ in good]
    high, low = max(good), min(good)
    n = len(v)
    return {
        "days": len(days),
        "observed": n,
        "mean": mean(v),
        "positive": sum(x > 0 for x in v),
        "high": high,
        "low": low,
        "median": statistics.median(v),
        "omit_high": (add(v) - high[0]) / (n - 1) if n > 1 else None,
        "omit_low": (add(v) - low[0]) / (n - 1) if n > 1 else None,
        "abs_top5_share": add(sorted(map(abs, v), reverse=True)[:5]) / add(map(abs, v))
        if any(v)
        else None,
    }


def sources():
    proof = checked(cb.RT / "model-w34-verified.json", h.T["proof34"])
    require(
        proof["revision"] == h.T["base"]
        and proof["digest"] == h.T["receipt34"]
        and sha256_file(cb.RT / proof["script"]) == proof["script_sha256"],
        "control",
    )
    report = checked(cb.RT / proof["checks"], proof["checks_sha256"])
    w = checked(cb.LOCAL / "w34/model-w34-receipt.json", h.T["receipt34"])
    for name, pin in w["script_sha256"].items():
        require(
            cb.digest((cb.HERE / name).read_bytes().replace(b"\r\n", b"\n")) == pin,
            "script",
        )
    reg = checked(cb.LOCAL / "w34/registration.json", w["registration"])
    matrix = checked(cb.LOCAL / "w34/matrix.json", w["matrix"])
    return report, w, reg, matrix


def summarize(series, parts, groups):
    summary = {}
    for (key, pair, mode), data in series.items():
        summary[f"{key}/{pair}/{mode}"] = {
            group: stats(data, days) for group, days in groups.items()
        }
    components = {}
    for label, rows in parts.items():
        # Signed sums preserve the direction of costs and removed holdings.
        components[label] = [
            add(x) if None not in x else None for x in zip(*rows, strict=True)
        ]
    return summary, components


def review(pin):
    controller, w, reg, matrix = sources()
    days = reg["days"]
    cal = reg["calendar"]
    groups = {
        "all": days,
        "adjacent": [d for d in days if cal[d]["lag"]],
        "gap": [d for d in days if not cal[d]["lag"]],
    }
    for p in ("first154", "last154"):
        groups[p] = [d for d in days if cal[d]["period"] == p]
    smaller = []
    series = defaultdict(dict)
    parts = defaultdict(list)
    verified = 0
    common = defaultdict(list)
    caches = {}
    path = OUT / "anonymous.json.gz"
    require(sha256_file(path) == pin, "transfer")
    with gzip.open(path, "rt", encoding="ascii") as f:
        header = json.loads(next(f))
        doc = header["manifest"]
        require(
            header["pin"] == fingerprint(doc)
            and sorted(doc["results"]) == days
            and doc["fields"] == h.FIELDS,
            "full",
        )
        for day, line in zip(days, f, strict=True):
            item = json.loads(line)
            require(fingerprint(item) == doc["results"][day], "signed day")
            validate(item, doc, day)
            caches[day] = item["cache"]
            old = checked(cb.LOCAL / "w34/daily" / (day + ".json"), w["axis"][day])
            require(old["day"] == day and old["lag"] == cal[day]["lag"], "day")
            data, n = audit(item, old, smaller)
            verified += n
            for k, v in data.items():
                series[k][day] = v
            for key, cell in item["items"].items():
                common[key].append(
                    [cell["min"]]
                    + [data[key, pair, "four"] for pair in ("A-H", "A-D", "A-B0")]
                )
                for b, block in cell["boards"].items():
                    for mode in h.MODES:
                        for pair, (_, _, rows) in block[mode].items():
                            for part, v in zip(h.PARTS, rows, strict=True):
                                label = f"{key}/{pair}/{mode}/{b}/{part}"
                                parts[label].append(v)
    for k, rows in common.items():
        for col, y in zip(
            zip(*rows, strict=True), controller["common"][k], strict=True
        ):
            if None not in col:
                cb.agree(mean(col), y)
    require(len(smaller) == len(controller["smaller"]) == 13, "lower principal cases")
    for row, ref in zip(smaller, controller["smaller"], strict=True):
        require(row[:2] == ref[:2], "case")
        cb.agree(row[2], ref[2])
    for (k, pair, mode), data in series.items():
        if mode == "own" and pair.startswith("A-") and None not in data.values():
            target = {"H": "head", "B": "gross", "B0": "B0", "D": "D4b"}[pair[2:]]
            cb.agree(
                mean(data.values()), matrix[k + "/A/" + target + "/own"]["all"]["mean"]
            )
    stats_doc, components = summarize(series, parts, groups)
    evidence = {"anonymous.json.gz": pin}
    for name, obj in (
        ("series", stats_doc),
        ("component_sums", components),
        ("lower", smaller),
    ):
        evidence[name + ".json"] = cb.immutable(OUT / (name + ".json"), obj)
    return cb.immutable(
        OUT / "review.json",
        {
            "full": header["pin"],
            "registration": doc["registration"],
            "groups": groups,
            "axis": w["axis"],
            "rapid_unknown": reg["rapid_unknown"],
            "caches": caches,
            "fields": h.FIELDS,
            "parts": h.PARTS,
            "checked_books": verified,
            "series": len(stats_doc),
            "lower": len(smaller),
            "artifacts": evidence,
            "formal_days": 0,
            "tradable": False,
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("pin")
    print(review(parser.parse_args().pin))
