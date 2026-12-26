"""Independent frozen allocations and conditional day-band sensitivity. Money in fen."""

from collections import Counter
from math import fsum, isclose
from pathlib import Path

from research.t0_index_alpha.factor import reserve, tail_plan
from research.t0_index_alpha.join.after.launch import require
from research.t0_index_alpha.join.reconcile import read
from research.t0_index_alpha.join.relay21 import adapter

prev = reserve.prev
BUDGET = ("3000000", "2550000")


def factor(wave, table, d, pin):
    path = Path(f"/tmp/wenjie-t0ia-factor-w{wave}/outputs/{table}/{d}.json")
    require(path.resolve() == path, "source path")
    return read(path, pin)


def freeze(plan, b, d, pre):
    doc = adapter.frozen(
        Path("/tmp/wenjie-t0ia-factor-w19/outputs"), plan["binding"], b, d
    )
    base = factor(15, "frozen", d, plan["w15"][d])
    mid = factor(17, "join", d, plan["w17"][d][0])
    old = factor(18, "join", d, b["parent"][d][0])
    require(
        base["pins"]["day"] == d and mid == prev.freeze(d, base, plan["w15"][d]),
        "first request",
    )
    require(
        old["pins"] == {"day": d, "protocol": plan["w18"], "parent": plan["w17"][d][0]},
        "parent pre",
    )
    rows = doc["orders"]
    require(
        [x["pre"] for x in rows] == old["result"]["requests"] == mid["requests"],
        "source ids",
    )
    require(
        len(rows) == pre["requests"] and pre["missing_ready"] == len(rows), "W21 pre"
    )
    for i, j in enumerate(tail_plan.INDEX):
        amounts = [x["arms"][i] for x in rows]
        parent = old["result"]["scenarios"][j]
        require(
            amounts == parent["orders"]
            and sum(a[0] for a in amounts) == pre["allocated"][i]
            and sum(a[1] for a in amounts) + parent["free_fen"] == adapter.ARMS[i][2],
            "frozen amount",
        )
    return doc


def outcome(plan, b, d):
    x = factor(18, "daily", d, b["parent"][d][1])
    require(
        x["pins"]
        == {
            "day": d,
            "protocol": plan["w18"],
            "join": b["parent"][d][0],
            "parent": plan["w17"][d][1],
        },
        "post",
    )
    return x["result"]


def pressure(q, gross, fee, lower):
    require(q > 0 and gross > 0 and fee == (gross * 9 + 99999) // 100000, "buyer terms")
    if lower is None:
        return None
    require(type(lower) is int and 0 < q * lower <= gross, "band")
    return gross + fee - q * lower + (q * lower * 59 + 99999) // 100000


def classify(rows, post, ref):
    arms = [Counter() for _ in range(4)]
    terms = {k: Counter() for k in BUDGET}
    diffs = {k: Counter() for k in BUDGET}
    keys = []
    for x, r, u in zip(rows, post["rows"], post["unit"], strict=True):
        p = x["pre"]
        sell = p["side"] == "sell"
        require(
            prev.TIMES[r[1]] == p["ns"]
            and r[6] == prev.cash(p)
            and prev.DIMS[r[0]]
            == (
                p["market"],
                p["board"],
                p["side"],
                "am" if p["ns"] < reserve.rule.PM else "pm",
            ),
            "post link",
        )
        inside = prev.LIMITS[r[3]] == "within"
        pair, entry, exit_gap, *_ = r[7][-1]
        require(pair == int(not (entry or exit_gap)), "pair")
        gaps = []
        for i, a in enumerate(x["arms"]):
            q, used, cover, fee, gross, _ = a
            require(
                0 <= q <= p["q"] <= p["demand"]
                and (not q or gross == q * x["open_limit_fen"]),
                "stock",
            )
            if not q:
                continue
            arms[i].update(n=1, qty=q, used=used, cover=cover)
            if not inside:
                continue
            t = terms[BUDGET[i % 2]]
            prefix = ("solo" if i < 2 else "both") if sell else "buy"
            t[prefix + "_within"] += 1
            if pair:
                t[prefix + "_net"] += q * u[-1][-1]
                t[prefix + "_paired_qty"] += q
            elif sell:
                t[prefix + "_loss"] += cover + fee - gross
                t[prefix + "_unknown_qty"] += q
            else:
                require(not entry and exit_gap and used == gross + fee, "buyer exit")
                # Signed W15-W19 schemas carry only the upper band. Never invert it.
                require(
                    all(k not in p for k in ("lower", "lower_fen", "limit_down")),
                    "band schema",
                )
                t.update(
                    buy_gap=1,
                    buy_unknown_qty=q,
                    gap_debit=used,
                    gap_gross=gross,
                    gap_fee=fee,
                )
                bucket = "am" if p["ns"] < reserve.rule.PM else "pm"
                t[bucket + "_gap"] += 1
                t[bucket + "_gap_debit"] += used
                t[bucket + "_gap_qty"] += q
                gaps.append([i, q, gross, fee, pressure(q, gross, fee, None)])
        if gaps:
            keys.append(
                {"identity": p["id"], "limit": p["ask"], "arms": gaps, "lower": None}
            )
        if sell:
            for i, budget in enumerate(BUDGET):
                a, c = x["arms"][i][0], x["arms"][i + 2][0]
                kind = (
                    "solo_only"
                    if a and not c
                    else "dual_only"
                    if c and not a
                    else "different"
                    if a != c
                    else "same"
                    if a
                    else "neither"
                )
                diffs[budget][kind] += 1
                if inside:
                    diffs[budget]["within_" + kind] += 1
                diffs[budget]["lost_qty"] += max(0, a - c)
                diffs[budget]["gained_qty"] += max(0, c - a)
    for i, k in enumerate(BUDGET):
        t, y = terms[k], ref[k]
        for side in ("solo", "both", "buy"):
            z = y[side]
            require(
                t[side + "_within"] == z["within"]
                and t[side + "_unknown_qty"] == z["unknown_qty"]
                and t[side + "_paired_qty"] == z["paired_qty"]
                and isclose(t[side + "_net"], z["proxy"] or 0, abs_tol=1e-5)
                and isclose(
                    t[side + "_loss"], 100 * z.get("pressure", 0), abs_tol=1e-5
                ),
                "W21 proxy",
            )
        for j, sides in [(i, ["solo"]), (i + 2, ["buy", "both"])]:
            for key, field in [
                ("qty", "qty"),
                ("used", "used_fen"),
                ("n", "accepted"),
                ("cover", "reserve_fen"),
            ]:
                require(arms[j][key] == sum(y[s][field] for s in sides), "arm sum")
            arms[j]["idle"] = adapter.ARMS[j][2] - arms[j]["used"]
            require(arms[j]["idle"] >= 0, "cash")
        t["equal_cover"] = int(y["solo"]["reserve_fen"] == y["both"]["reserve_fen"])
        t["equal_cover_changed_set"] = int(
            t["equal_cover"] and bool(diffs[k]["solo_only"] + diffs[k]["dual_only"])
        )
        t["equal_cover_changed_qty"] = int(
            t["equal_cover"] and bool(diffs[k]["different"])
        )
        t["matched"] = y["sell_delta"] + y["buy_contribution"]
        t["seller_stressed"] = t["matched"] + y["relief"]
        t["zero_recovery"] = t["seller_stressed"] - t["gap_debit"] / 100
        t["breakeven_net_sale"] = -t["zero_recovery"]
        t["joint_stressed"] = None if t["buy_gap"] else t["seller_stressed"]
    return {
        "n": len(rows),
        "arms": arms,
        "terms": terms,
        "diff": diffs,
        "gap_union": len(keys),
        "gap_shared": sum(len(x["arms"]) == 2 for x in keys),
    }, keys


def totals(days):
    out = {}
    for k in BUDGET:
        top = max(sorted(days), key=lambda d: days[d]["terms"][k].get("gap_debit", 0))

        def group(ds, k=k):
            xs = [days[d]["terms"][k] for d in ds]
            v = {
                key: fsum(x.get(key, 0) for x in xs)
                for key in set().union(*xs) - {"joint_stressed"}
            }
            v.update(
                days=len(ds),
                gap_days=sum(x.get("buy_gap", 0) > 0 for x in xs),
                joint_stressed=None if v.get("buy_gap") else v["seller_stressed"],
            )
            return v

        seq = sorted(days)
        out[k] = {
            "all": group(seq),
            "first": group(seq[: len(seq) // 2]),
            "last": group(seq[len(seq) // 2 :]),
            "removed": top,
            "without_max": group([d for d in seq if d != top]),
            "diff": dict(sum((Counter(days[d]["diff"][k]) for d in seq), Counter())),
        }
    return out
