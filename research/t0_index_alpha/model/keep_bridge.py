"""Reversible window attribution on checked anonymous daily vectors."""

import argparse
import gzip
import json
import math
import statistics as st
from pathlib import Path

from .keep_orders import TRIAL, cb, check_deps, host, inv, require

agree = cb.agree
OUT = cb.LOCAL / "w34"
BOARDS = host.lc.BOARDS
RECEIPT = "model-w34-receipt.json"


def checked(path, pin):
    require(path.resolve() == path and path.is_file(), "path")
    raw = path.read_bytes()
    require(cb.digest(raw) == pin, "digest")
    return json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)


def sources():
    signed, proof = {}, {}
    for stem, pin in TRIAL["verified"].items():
        n = stem.split("-w")[1]
        link = proof[n] = checked(cb.RT / (stem + "-verified.json"), pin)
        path = cb.LOCAL / ("w" + n) / (stem + "-receipt.json")
        require(Path(link["source"]).resolve() == path, "source")
        signed[n] = checked(path, link["digest"])
        require(signed[n]["revision"] == link["revision"], "release")
    top = proof["33"]
    require(
        top["revision"] == TRIAL["base"]
        and proof["32"]["revision"] == TRIAL["algorithm_source"],
        "base",
    )
    dec = checked(cb.RT / top["decomposition"], top["decomposition_sha256"])
    require(
        cb.digest((cb.RT / top["script"]).read_bytes()) == top["script_sha256"]
        and len(dec["nominal"]) == 48
        and len(dec["equal"]) == 24,
        "W33",
    )
    bundle = checked(cb.LOCAL / "w31/bundle.json", TRIAL["bundle"])
    reg = bundle["registration"]
    check_deps(reg)
    require(
        signed["31"]["reference"] == bundle["reference"]
        and signed["32"]["bundle_sha256"]
        == signed["31"]["bundle_sha256"]
        == TRIAL["bundle"],
        "source chain",
    )
    old = signed["29"]["summary"]
    axis = old["calendar"]
    dates = reg["days"]
    cal = host.lc.calendar(axis, set(dates))
    require(
        axis == reg["calendar"]
        and cal == signed["31"]["calendar"]
        and len(cal) == 308
        and len(dates) == 109
        and dates
        == sorted(old["plans"])
        == sorted(d for d in cal if cal[d]["has_weight"])
        and all(axis[d]["plan_sha256"] == old["plans"][d] for d in dates),
        "calendar",
    )
    rapid = [d for d in cal if inv.x.SQUEEZE in inv.f.strata(d)]
    require(len(rapid) == 11 and not set(rapid).intersection(dates), "rapid")
    artifacts = proof["32"]["artifacts"]
    require(
        artifacts["anonymous.json.gz"] == TRIAL["anonymous"]
        and proof["32"]["full"] == TRIAL["intent"],
        "sample",
    )
    launch = cb.git("rev-parse", "HEAD").decode().strip()
    code = {}
    for name in TRIAL["scripts"] + ["keep_trial.json", "lag_host.py", "net_rank.py"]:
        data = (cb.HERE / name).read_bytes().replace(b"\r\n", b"\n")
        base = (
            TRIAL["algorithm_source"]
            if name in ("lag_host.py", "net_rank.py")
            else launch
        )
        require(
            data == cb.git("show", base + ":research/t0_index_alpha/model/" + name),
            "locked source",
        )
        code[name] = cb.digest(data)
    registration = {
        "trial": TRIAL,
        "revision": launch,
        "upstream": {n: v["digest"] for n, v in proof.items()},
        "code": code,
        "reuse": reg["script_sha256"],
        "shared": reg["shared_sha256"],
        "calendar": cal,
        "days": dates,
        "rapid_unknown": rapid,
        "previous": signed["29"]["trials"],
        "decomposition": top["decomposition_sha256"],
        "script": top["script_sha256"],
        "artifacts": artifacts,
        "outputs": ["daily", "matrix.json", "groups.json", RECEIPT],
    }
    return registration, dec, bundle["reference"]


def sample(reg):
    root = cb.LOCAL / "w32"
    a, b = [
        checked(root / k, reg["artifacts"][k])
        for k in ("anonymous.json.gz", "denominators.json")
    ]
    require(
        a["full"] == TRIAL["intent"]
        and a["bundle"] == TRIAL["bundle"]
        and b["anonymous"] == TRIAL["anonymous"]
        and a["proxy_only"]
        and a["account_net"] is None
        and sorted(a["days"]) == sorted(b["days"]) == reg["days"]
        and len(a["groups"]["adjacent"]) == 99,
        "vectors",
    )
    return a, b


def restore(pr, r, ratio):
    """Undo one global proportional cut, even on a board with zero covered cash."""
    p, y = pr["principal"], pr["original_net"]
    require(not pr["missing_outcome"] and y is not None, "original quote")
    books = {"B": [p, y]}
    if r is None:
        agree(pr["missing_date_cash"], p)
        require(pr["missing_date"] == pr["allocated"], "date hole")
        return dict(books, A=[p, y], C=None), None
    require(
        r["comparable"]
        and not r["missing_old"]
        and not r["missing_new"]
        and r["slots"] == pr["allocated"]
        and r["holes"] == pr["missing_prior"]
        and r["eligible"] == pr["covered_slots"] == r["slots"] - r["holes"]
        and r["new"] == r["displaced"]
        and 0 < ratio <= 1 + 1e-12,
        "coverage",
    )
    c, m = pr["covered_principal"], pr["missing_prior_cash"]
    u, v = r["principal_old"], r["principal_new"]
    agree(p, c + m)
    agree(m, r["missing_prior_cash"])
    agree(u, pr["paired_principal"])
    agree(u, c * ratio)
    agree(pr["scaled_out"], c - u)
    old = r["gross"]
    restored = old / ratio
    hole = y - restored
    if not r["holes"]:
        agree(hole, 0)
        hole = 0.0
    if not r["eligible"]:
        agree(restored, 0)
    pure = r["ranked"] - old
    agree(pure, r["net"])
    removed = restored - old
    books.update(A=[m + v, hole + r["ranked"]], C=[v, r["ranked"]])
    agree(books["A"][1] - y, pure - removed)
    return books, {
        "missing_cash": m,
        "scaled_cash": c - u,
        "excluded_net": hole,
        "removed_net": removed,
        "pure": pure,
        "total": r["ranked"] - y,
    }


def day_rows(d, cal, a, b, reference, keys):
    row = a["days"][d]
    lag = cal[d]["lag"]
    require(
        (set(row["lag"]) == set(keys) and row["gap"] is None)
        if lag
        else (not row["lag"] and row["gap"] == "no_prior_archive"),
        "gap",
    )
    require(set(b["days"][d]) == set(keys), "key universe")
    result = {}
    for key in keys:
        prefix, method = key.rsplit("/", 1)
        cash = prefix.split("/")[1]
        pr = {
            board: dict(zip(b["fields"], x, strict=True))
            for board, x in b["days"][d][key].items()
        }
        rates = {
            board: dict(zip(a["lag_fields"], x, strict=True))
            for board, x in row["lag"].get(key, {}).items()
        }
        allp = pr["all"]
        ratio = allp["paired_principal"] / allp["covered_principal"] if lag else None
        boards = result[key] = {}
        for board in BOARDS:
            r = rates[board] if lag else None
            q = pr[board]
            books, bridge = restore(q, r, ratio)
            boards[board] = {
                "books": books,
                "bridge": bridge,
                "idle_including_buy_fee": {
                    k: None
                    if v is None
                    else max(0.0, int(cash) - v[0] * (1 + inv.w.BUY))
                    for k, v in books.items()
                }
                if board == "all"
                else None,
                "counts": [
                    q["allocated"],
                    q["missing_prior"] if lag else q["missing_date"],
                    q["entered"],
                    q["displaced"],
                ],
            }
        books = boards["all"]["books"]
        for k, book in books.items():
            if book is None:
                continue
            for j, value in enumerate(book):
                agree(value, math.fsum(boards[t]["books"][k][j] for t in inv.f.BOARDS))
            require(
                0 <= book[0] <= books["B"][0] + inv.EPS
                and book[0] * (1 + inv.w.BUY) <= int(cash) + inv.EPS,
                "cap",
            )
        if lag:
            agree(rates["all"]["principal_old"], books["C"][0])
            agree(books["B"][0] - books["A"][0], allp["scaled_out"])
        if method == "market2" and prefix in reference[d]:
            ref = reference[d][prefix]
            agree(books["B"][0], ref["principal"])
            agree(books["B"][1], ref["original"][-1])
    refs = {key: [v["principal"], v["original"][-1]] for key, v in reference[d].items()}
    for key in keys:
        if key.endswith("/fill"):
            head = result[key[:-4] + "market2"]
            p = head["all"]["books"]["B"][0]
            q = result[key]["all"]["books"]["B"][0]
            for board in BOARDS:
                delta = row["cost"][key[:-5]][board][2][-1]
                agree(
                    delta,
                    result[key][board]["books"]["B"][1] * p / q
                    - head[board]["books"]["B"][1],
                )
    return {"day": d, "lag": lag, "items": result, "heads": refs}


def contrast(left, right, mode):
    if left is None or right is None:
        return None
    p, x = left
    q, y = right
    if mode == "matched":
        if min(p, q) <= 0:
            return None
        s = min(p, q)
        return [s, s, x * (s / p) - y * (s / q)]
    return [p, q, x - y]


def contrasts(row, key):
    """Both boards share the original budget and the comparison denominator."""
    cells = row["items"]
    root = key.rsplit("/", 2)[0]
    head = cells[key.rsplit("/", 1)[0] + "/market2"]
    books = cells[key]["all"]["books"]
    refs = {
        "off": [0.0, 0.0],
        "head": head["all"]["books"]["B"],
        "D4b": row["heads"][root + "/D"],
        "B0": row["heads"][root + "/B"],
        "gross": books["B"],
        "vacant": books["C"],
        "kept_head": head["all"]["books"]["A"],
    }
    out = {}
    for name, left in books.items():
        for against, right in refs.items():
            for mode in ("own", "matched"):
                if mode == "matched" and against == "off":
                    continue
                tag = f"{name}/{against}/{mode}"
                pair = out[tag] = contrast(left, right, mode)
                if pair is None or against in ("D4b", "B0"):
                    continue
                for board in inv.f.BOARDS:
                    panel = cells[key][board]["books"]
                    other = head[board]["books"]
                    rhs = {
                        "off": [0.0, 0.0],
                        "head": other["B"],
                        "kept_head": other["A"],
                        "gross": panel["B"],
                        "vacant": panel["C"],
                    }[against]
                    lscale, rscale = (
                        (1.0, 1.0)
                        if mode == "own"
                        else (pair[0] / left[0], pair[1] / right[0])
                    )
                    pair.append(panel[name][1] * lscale - rhs[1] * rscale)
                agree(pair[2], pair[3] + pair[4])
    return out


def reconcile(rows, dec):
    days = [r for r in rows if r["lag"]]
    require(len(days) == 99, "adjacent")
    for key, anchor in dec["nominal"].items():
        observed = [r["items"][key]["all"]["bridge"] for r in days]
        for field, ref in anchor.items():
            if field.endswith("_days"):
                require(
                    sum(v[field[:-5] + "_cash"] > 1e-6 for v in observed) == ref,
                    "count",
                )
            else:
                agree(st.fmean(v[field] for v in observed), ref)
    for group, anchor in dec["equal"].items():
        vectors = []
        for row in days:
            rates = []
            for method in TRIAL["methods"]:
                panel = row["items"][group + "/" + method]["all"]
                old, y = panel["books"]["B"]
                matched, z = panel["books"]["C"]
                rates.extend(
                    ((old, y), (matched, z - panel["bridge"]["pure"]), (matched, z))
                )
            common = min(p for p, _ in rates)
            h, g, r, f, u, v = [y / p * common for p, y in rates]
            vectors.append(
                {
                    "elig_head": g - h,
                    "pure_head": r - g,
                    "rankhead": r - h,
                    "fill": f - h,
                    "eligibility": u - f,
                    "rank": v - u,
                    "joint": v - h,
                    "same_filter": v - g,
                    "vs_rankhead": v - r,
                }
            )
        for name in vectors[0]:
            agree(st.fmean(v[name] for v in vectors), anchor[name])


def stats(series, dates):
    valid = [(series[d], d) for d in dates if series[d] is not None]
    if not valid:
        return {"days": 0, "missing": len(dates), "mean": None}
    pairs = [(r[2], d) for r, d in valid]
    n = len(pairs)
    vals = [v for v, _ in pairs]
    total = math.fsum(vals)
    left = math.fsum(v[0] for v, _ in valid)
    lo, hi = min(pairs), max(pairs)
    return {
        "days": n,
        "missing": len(dates) - n,
        "mean": total / n,
        "median": st.median(vals),
        "positive_fraction": sum(v > inv.EPS for v in vals) / n,
        "left": left / n,
        "right": st.fmean(v[1] for v, _ in valid),
        "extra_left_bp": total * 10000 / left if left else None,
        "low": lo,
        "high": hi,
        "without_high": (total - hi[0]) / (n - 1) if n > 1 else None,
        "without_low": (total - lo[0]) / (n - 1) if n > 1 else None,
        "by_board": [st.fmean(v[i] for v, _ in valid) for i in (3, 4)]
        if len(valid[0][0]) == 5
        else None,
    }


def matrix(rows, cal, keys):
    periods = {
        "all": list(rows),
        "adjacent": [d for d in rows if cal[d]["lag"]],
        "gap10": [d for d in rows if not cal[d]["lag"]],
    }
    for label in ("first154", "last154"):
        periods[label] = [d for d in rows if cal[d]["period"] == label]
        periods["adjacent_" + label] = [d for d in periods[label] if cal[d]["lag"]]
    for regime in sorted({inv.f.strata(d)[1] for d in cal}):
        periods[regime] = [d for d in rows if regime in inv.f.strata(d)]
    months = sorted({d[:7] for d in cal})
    result = {}
    for key in keys:
        vectors = {d: contrasts(row, key) for d, row in rows.items()}
        for tag in next(iter(vectors.values())):
            series = {d: v[tag] for d, v in vectors.items()}
            out = result[key + "/" + tag] = {
                label: stats(series, dates) for label, dates in periods.items()
            }
            out["leave_month"] = {}
            for m in months:
                vals = [v[2] for d, v in series.items() if v is not None and d[:7] != m]
                out["leave_month"][m] = [len(vals), st.fmean(vals) if vals else None]
        for d, vals in vectors.items():
            rows[d]["items"][key]["differences"] = vals
    return result, periods


def reduce_days(reg, dec, refs, dates, verify):
    a, b = sample(reg)
    keys = sorted(dec["nominal"])
    rows = {d: day_rows(d, reg["calendar"], a, b, refs, keys) for d in dates}
    if dates == reg["days"]:
        reconcile(list(rows.values()), dec)
    table, periods = matrix(rows, reg["calendar"], keys)
    daily = {
        d: cb.immutable(OUT / "daily" / (d + ".json"), row, verify)
        for d, row in rows.items()
    }
    return table, periods, daily


def run(mode):
    reg, dec, refs = sources()
    require(OUT.resolve() == OUT, "output")
    rid = cb.immutable(OUT / "registration.json", reg, mode != "register")
    if mode == "register":
        return rid
    verify = mode == "verify"
    if mode == "gate":
        table, _, days = reduce_days(reg, dec, refs, TRIAL["gate"], False)
        return cb.immutable(
            OUT / "gate.json",
            {"registration": rid, "days": days, "matrix": host.fingerprint(table)},
        )
    gate = inv.oof._load(OUT / "gate.json")
    require(
        gate["registration"] == rid and sorted(gate["days"]) == TRIAL["gate"],
        "admission",
    )
    gate_table, _, gate_days = reduce_days(reg, dec, refs, TRIAL["gate"], True)
    require(
        gate_days == gate["days"] and host.fingerprint(gate_table) == gate["matrix"],
        "gate replay",
    )
    table, periods, daily = reduce_days(reg, dec, refs, reg["days"], verify)
    require(all(daily[k] == v for k, v in gate["days"].items()), "gate parity")
    groups = cb.immutable(OUT / "groups.json", periods, verify)
    matrix_hash = cb.immutable(OUT / "matrix.json", table, verify)
    receipt = {
        "work": cb.WORK,
        "wave": 34,
        "assignment": TRIAL["assignment"],
        "left_signature": TRIAL["left_signature"],
        "revision": reg["revision"],
        "registration": rid,
        "gate": host.fingerprint(gate),
        "matrix": matrix_hash,
        "groups": groups,
        "axis": {d: daily.get(d) for d in reg["calendar"]},
        "counts": {
            "adjacent": 99,
            "gap": 10,
            "weighted": 109,
            "unknown": 199,
            "rapid_unknown": 11,
            "nominal": 48,
            "equal": 24,
            "contrasts": len(table),
        },
        "cases": TRIAL["cases"],
        "unit": TRIAL["unit"],
        "proxy_only": True,
        "formal_days": 0,
        "account_net": None,
        "axis_missing": "null",
        "board_order": ["00", "30"],
        "daily_difference": [
            "left_yuan",
            "right_yuan",
            "delta_yuan",
            "00_if_identified",
            "30_if_identified",
        ],
        "counts_order": ["gross", "reserved_or_date_gap", "added", "displaced"],
        "books": ["principal", "net"],
        "guardrails": [
            "no evidence for real fills, inventory, clock or terminal marks",
            "D/B heads total only",
            "C absent on no archive; not zero",
            "no matched amount against off",
            "board contributions scaled at combined principal",
        ],
        "source_sha256": reg["upstream"],
        "script_sha256": reg["code"],
        "server": False,
        "training": False,
        "queries": 0,
        "host_order_check": "synthetic only; signed W29 plans and W32 intent required",
        "reference": {
            k: table["common/3000000/T_relative_bp/" + k]["all"]
            for k in (
                "market2/A/off/own",
                "market2/A/gross/own",
                "fill/A/head/own",
                "fill/A/head/matched",
                "fill/A/D4b/own",
                "fill/A/B0/own",
            )
        },
    }
    return cb.immutable(OUT / RECEIPT, receipt, verify)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("register", "gate", "full", "verify"))
    print(run(parser.parse_args().mode))
