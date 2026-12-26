"""Daily equal-principal attribution and strict previous-session cost controls."""

import math
from datetime import date

from . import inventory_rank as inv
from . import net_rank
from .cost_bridge import agree
from .frozen_rank import fingerprint, require

VERSION = "xshe-prev-session-v1"
D = net_rank.D
FIELDS = inv.FIELDS
BOARDS = ("all", *inv.f.BOARDS)


def clock(*, unlock_ns, received_ns, feature_ns, prediction_ns, cost_ready_ns, rank_ns):
    """Independent timing test. Time of prior cost readiness is on the decision-day axis."""
    stamps = (unlock_ns, received_ns, feature_ns, prediction_ns, cost_ready_ns, rank_ns)
    if any(type(v) is not int for v in stamps):
        return "unknown"
    if not (
        0 <= unlock_ns <= feature_ns
        and 0 < received_ns <= feature_ns <= prediction_ns <= rank_ns
        and 0 <= cost_ready_ns <= rank_ns
    ):
        return "invalid_order"
    if rank_ns > D:
        return "requires_new_decision_and_execution"
    return "same_tick" if unlock_ns == D else "ordered"


def calendar(rows, objects):
    axis = sorted(rows)
    require(axis and axis[0] >= "2024-07-01" and axis[-1] <= "2025-09-30", "axis")
    result = {}
    for i, day in enumerate(axis):
        row = rows[day]
        prior = row["prior"]
        require(
            date.fromisoformat(day).isoformat() == day
            and date.fromisoformat(prior).isoformat() == prior
            and (prior == axis[i - 1] if i else prior < day)
            and row["status"] in ("proxy", "unknown"),
            "adjacency",
        )
        result[day] = {
            "prior": prior,
            "source": row["source"],
            "today": day in objects,
            "has_weight": row["status"] == "proxy",
            "lag": prior in objects,
            "period": "first154" if i < 154 else "last154",
        }
    return result


def coverage(cal):
    out = {}
    for name, pred in (
        ("range", lambda r: r["source"] == "range"),
        ("weighted", lambda r: r["has_weight"]),
        ("calendar", lambda r: True),
    ):
        rows = [r for r in cal.values() if pred(r)]
        out[name] = {
            "days": len(rows),
            "lag_archive": sum(r["lag"] for r in rows),
            "lag_missing": sum(not r["lag"] for r in rows),
            "both_archives": sum(r["lag"] and r["today"] for r in rows),
            "same_stock": None,
            "proven_clock": None,
        }
    return out


def decompose(cells, prefix):
    """An unchanged original basket plus a disjoint tail, one scale for both boards."""

    def read(method, b):
        return cells[f"{prefix}/{method}/{b}"]

    base, full = read("market2", "all"), read("fill", "all")
    p, q = base["principal"], full["principal"]
    require(0 < p <= q + inv.EPS and q > 0, "principal")
    factor = min(1.0, p / q)
    out = {}
    for b in BOARDS:
        old, new = read("market2", b), read("fill", b)
        diff = new["change"]
        require(
            not old["missing"]
            and not new["missing"]
            and diff["removed"]["n"] == 0
            and diff["added"]["n"] == new["n"] - old["n"],
            "signed prefix",
        )
        for k in ("principal", "spread", "fees", "observed"):
            agree(diff["rescaled"][k], 0)
        row = {}
        for kind in ("shift", "added", "equal"):
            weight = {
                "shift": (factor - 1, 0),
                "added": (-factor, factor),
                "equal": (-1, factor),
            }[kind]
            v = {
                k: weight[0] * old[k] + weight[1] * new[k]
                for k in ("principal", *FIELDS)
            }
            agree(v["net"], v["mid"] - math.fsum(v[k] for k in FIELDS[1:-1]))
            agree(v["buy_fee"], v["principal"] * inv.w.BUY)
            agree(
                v["sell_fee"],
                (v["net"] + v["principal"] + v["buy_fee"])
                * net_rank.SELL
                / (1 - net_rank.SELL),
            )
            row[kind] = v
        for k in row["equal"]:
            agree(row["equal"][k], row["shift"][k] + row["added"][k])
        agree(row["equal"]["net"], new["comparisons"]["origin"]["matched"])
        agree(row["added"]["net"], factor * diff["added"]["observed"])
        out[b] = row
    agree(out["all"]["equal"]["principal"], 0)
    for kind, v in out["all"].items():
        for k in v:
            agree(v[k], math.fsum(out[b][kind][k] for b in inv.f.BOARDS))
    return {"scale": factor, "original": p, "filled": q, "boards": out}


def lagged(day, cal, quote_day, quotes, flags):
    """Use only yesterday's W21 window costs. They are diagnostic proxies."""
    row = cal[day]
    require(row["lag"] and row["prior"] == quote_day < day, "wrong previous day")
    # No current-day quote or outcome. Known synthetic long entries are excluded.
    return {
        c: math.fsum(v[1:5])
        for c, v in quotes.items()
        if c not in flags and all(math.isfinite(x) for x in v[1:5])
    }


def freeze(plan, scores, costs):
    """Only research allocations. Neither missing clocks nor original scores are imputed."""
    out = {}
    for scope in inv.e.SCOPES:
        for arm in inv.f.NEW:
            for budget in inv.CASH:
                for method in ("market2", "fill"):
                    key = f"{scope}/{budget}/{arm}/{method}"
                    obj = net_rank.ranked_orders(
                        plan, scope, arm, budget, method, scores[arm], costs.get
                    )
                    out[key] = {
                        "board": obj["board"],
                        "paired": obj["equal_rank"],
                        "gross": obj["orders"]["gross"],
                        "missing": obj["holes"],
                        "displaced": obj["displaced"],
                        "added": obj["added"],
                    }
    return {
        "date": plan["date"],
        "prior": plan["prior"],
        "version": VERSION,
        "clock": "unknown",
        "tradable": False,
        "orders": out,
        "orders_sha256": fingerprint(out),
    }


def price(frozen, quotes, flags):
    result = {}
    for key, obj in frozen["orders"].items():
        pair = obj["paired"]
        row = {
            "board": obj["board"],
            "added": len(obj["added"]),
            "displaced": len(obj["displaced"]),
            "missing": len(obj["missing"]),
            "original": len(obj["gross"]),
            "net": None,
            "missing_cash": math.fsum(obj["gross"][c] for c in obj["missing"]),
        }
        if pair:
            old, new = [inv.values(m, quotes, flags) for m in pair]
            agree(old["principal"], new["principal"])
            row.update(principal=old["principal"], gross=old, ranked=new)
            if old["net"] is not None and new["net"] is not None:
                row["net"] = new["net"] - old["net"]
        result[key] = row
    return result


def stats(pairs):
    rows = list(pairs)
    if not rows:
        return None
    lo, hi = min(rows), max(rows)
    return {
        "days": len(rows),
        "mean": math.fsum(x for x, _ in rows) / len(rows),
        "low": lo,
        "high": hi,
        "positive": sum(x > 0 for x, _ in rows),
    }
