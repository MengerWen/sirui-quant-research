"""Offline clock comparison with independent terminal reconciliation."""

from collections import Counter
from itertools import combinations
from math import isclose
from time import perf_counter

from research.t0_index_alpha.exec import after_compare as ac
from research.t0_index_alpha.exec import after_pages as pages
from research.t0_index_alpha.ledger import close_mark as cm
from research.t0_index_alpha.model import sealed_import as sealed

from .launch import (
    CLOCK_PLAN,
    CLOCK_SHA,
    MANIFEST,
    SUMMARY,
    encode,
    publish,
    require,
    sha,
)

SCALE = 10**7
ARMS = ac.ARMS
PAIRS = tuple(combinations(ARMS, 2))


def known(row, mode):
    return ac.resolved({"order": row["order"], "result": row["results"][mode]})


def cash(row, mode):
    """Only observed prints. Preserve the unresolved flag alongside these amounts."""
    x = row["results"][mode]
    order = row["order"]
    counts = Counter()
    for i, (side, rate) in enumerate((("entry", 9), ("exit", 59))):
        hit = x[side]
        if not hit or hit["filled"] is None:
            continue
        clock = row["clocks"][mode][i]
        d = ac.TIMES[i]
        require(
            d < clock["e"] < clock["r"] <= d + 6 * ac.S
            and clock["r"] >= d + 3 * ac.S
            and hit["ack"] == clock["r"] + 50000000
            and (
                mode == "original"
                or (mode == "exit_after" and i == 0)
                or clock["e"] > d + 3 * ac.S
            ),
            "arrival",
        )
        n = hit["filled"]
        gross = hit["gross_fen"]
        limit = order["sell" if i else "buy"]
        requested = (x["entry"]["filled"] // 100 * 100) if i else order["n"]
        require(
            hit["fee_1e7"] == gross * rate
            and n >= 0
            and gross >= 0
            and n + hit["depth_loss"] + hit["limit_loss"] == requested
            and (gross >= limit * n if i else gross <= limit * n),
            "price or fee",
        )
        counts[side] = n
        counts[side + "_gross"] = gross
        counts[side + "_fee"] = gross * rate
    require(counts["entry"] - counts["exit"] == (x["pending"] or 0), "inventory")
    counts["cash"] = (
        (counts["exit_gross"] - counts["entry_gross"]) * 100000
        - counts["entry_fee"]
        - counts["exit_fee"]
    )
    return counts


def check_phase(root, d, k, rows):
    phases = [sealed.read_phase(root, MANIFEST, d, k, p) for p in sealed.PHASES]
    records = list(zip(*phases, strict=True))
    require([r[0]["code"] for r in records] == sorted(rows), "order axis")
    for r, o, a, e, b, t in records:
        line = rows[r["code"]]
        require(
            all(sealed.base(item) == sealed.base(r) for item in (o, a, e, b, t))
            and all(item["official_eligible"] is False for item in (r, o, e, t))
            and all("official_eligible" not in item for item in (a, b))
            and (r["date"], r["arm"], r["exchange"]) == (d, k, "XSHE"),
            "stage keys",
        )
        require(
            all(
                r[f] is None
                for f in (
                    "signal_ready_ns",
                    "source_received_ns",
                    "feature_available_ns",
                    "old_sellable",
                )
            ),
            "availability",
        )
        prior = {"quotes": [o["quote"], e["quote"]], "intents": {k: line["order"]}}
        require(
            sealed.entry(r, prior) == o and sealed.exit_plan(r, prior, a) == e,
            "order change",
        )
        x = line["results"]["original"]
        for hit, order, leg, clock in zip(
            (a, b), (o, e), ac.LEGS, line["clocks"]["original"], strict=True
        ):
            result = x[leg]
            require(
                [hit["event_ns"], hit["received_ns"], hit["book_reason"]]
                == [clock["e"], clock["r"], clock["reason"]]
                and hit["order_id"] == order["order_id"]
                and hit["side"] == order["side"]
                and hit["arrival_ns"] == order["decision_ns"] + 3 * ac.S
                and hit["simulated"] is True
                and hit["fill_ns"] is None,
                "frame",
            )
            require(hit["filled"] == (result["filled"] if result else None), "fill")
            if result:
                require(
                    hit["reason"] == result["reason"]
                    and hit["ack_ns"] == result.get("ack")
                    and all(
                        hit[field] == result.get(field)
                        for field in (
                            "fee_1e7",
                            "gross_fen",
                            "impact_fen",
                            "limit_loss",
                            "depth_loss",
                        )
                    ),
                    "receipt",
                )
        require(sealed.terminal(r, a, b, x, e) == t, "terminal")
    return records


def ledger_day(root, d, rows, summary):
    state = cm.freeze(root, MANIFEST, d)
    batches = {k: check_phase(root, d, k, rows[k]) for k in ARMS}
    expected = summary["daily"][d]
    require(
        sealed.settlement(d, batches) == expected["settlement"]
        and all(
            sealed.aggregate(batch) == expected["arms"][k]
            for k, batch in batches.items()
        ),
        "W28 settlement",
    )
    require(len(state["keys"]) == cm.COUNTS[ac.DAYS.index(d)], "terminal count")
    return state


def gap(holdings):
    """Residual price coefficients. An absent coefficient means exact cancellation."""
    out = {}
    for a, b in PAIRS:
        left, right = holdings[a], holdings[b]
        out[a + "-" + b] = {
            c: n
            for c in sorted(left.keys() | right.keys())
            if (n := left.get(c, 0) - right.get(c, 0))
        }
    return out


def union(pairs):
    return set().union(*pairs.values())


def reduce_day(day, rows, table, state):
    holds = {}
    marks = {}
    local = {}
    for mode in ac.MODES:
        positions = {}
        unresolved = {}
        measures = {}
        for arm in ARMS:
            totals = table[arm][mode]["totals"]
            pos = {}
            unknown = {}
            delta = Counter()
            sums = Counter()
            for code, row in rows[arm].items():
                x = row["results"][mode]
                amounts = cash(row, mode)
                sums.update(amounts)
                if x["pending"]:
                    pos[code] = x["pending"]
                if not known(row, mode):
                    unknown[code] = {
                        "entry_request": row["order"]["n"]
                        if amounts["entry"] == 0
                        else None,
                        "exit_request": amounts["entry"] // 100 * 100
                        if amounts["entry"]
                        else None,
                    }
                elif mode != "original" and known(row, "original"):
                    old = cash(row, "original")
                    delta["supported"] += 1
                    for part in (
                        "entry_fee",
                        "exit_fee",
                        "cash",
                        "entry_gross",
                        "exit_gross",
                    ):
                        delta[part] += amounts[part] - old[part]
            require(
                sums["entry"] == totals["entry_filled"]
                and sums["exit"] == totals["exit_filled"]
                and sums["entry_fee"] + sums["exit_fee"] == totals["fees_1e7"]
                and sum(pos.values()) == totals["pending_shares"]
                and len(rows[arm]) == len(unknown) + totals["fully_resolved_keys"]
                and sums["entry_gross"] * 100009
                <= totals["reserved_1e7"]
                <= sealed.CASH
                and sealed.CASH + sums["cash"] >= 0
                and isclose(
                    sums["cash"] / SCALE + totals["pending_cost_yuan"],
                    totals["matched_yuan"] or 0,
                    abs_tol=1e-6,
                    rel_tol=0,
                ),
                "daily settlement",
            )
            if mode == "original":
                original = state["amounts"][arm]
                require(
                    pos == state["holdings"][arm]
                    and sums["cash"] == original["cash_delta_1e7"]
                    and sums["entry_fee"] == original["buy_fee_1e7"]
                    and sums["exit_fee"] == original["sell_fee_1e7"],
                    "ledger disagreement",
                )
            else:
                comparison = table[arm][mode]["common_vs_original"]
                require(
                    delta["supported"] == comparison["counts"].get("supported", 0),
                    "pair domain",
                )
                if delta["supported"]:
                    require(
                        abs(comparison["cash_delta_yuan"] - delta["cash"] / SCALE)
                        < 1e-6,
                        "paired cash",
                    )
            positions[arm] = pos
            unresolved[arm] = unknown
            measures[arm] = {
                "pending_shares": sum(pos.values()),
                "cash_delta_1e7": sums["cash"],
                "break_even_terminal_1e7": -sums["cash"] if pos else None,
                "unresolved": len(unknown),
                "common_delta": dict(delta) if delta else None,
            }
        holds[mode] = positions
        keys = sorted(union(positions))
        diff = gap(positions)
        local[mode] = {
            "full": keys,
            "difference": sorted(union(diff)),
            "coefficients": diff,
            "holdings": positions,
            "unknown": unresolved,
        }
        view = cm.value(
            state
            if mode == "original"
            else {
                "day": day,
                "holdings": positions,
                "amounts": measures,
                "keys": keys,
                "pages": {c: cm.page_hash(day, c) for c in keys},
            }
        )
        require(
            view["difference_keys"] == len(union(diff)) and view["unique"] == len(keys),
            "differential",
        )
        pairs = {}
        for name, coef in diff.items():
            a, b = name.split("-")
            v = view["pairs"][name]
            require(
                len(coef) == v["difference_keys"]
                and v["cash_difference_1e7"]
                == measures[a]["cash_delta_1e7"] - measures[b]["cash_delta_1e7"],
                "pair value",
            )
            pairs[name] = {
                "common_shares": v["common_shares"],
                "difference_keys": len(coef),
                "signed_shares": sum(coef.values()),
                "absolute_shares": sum(map(abs, coef.values())),
                "cash_difference_1e7": v["cash_difference_1e7"],
                "break_even_difference_1e7": -v["cash_difference_1e7"]
                if coef
                else None,
                "unresolved_keys": len(unknown_keys(unresolved, a, b)),
                "missing_price_and_unknown": len(
                    coef.keys() & unknown_keys(unresolved, a, b)
                ),
            }
        marks[mode] = {
            "arms": measures,
            "pairs": pairs,
            "arm_rows": view["arm_rows"],
            "unique": len(keys),
            "difference_keys": len(union(diff)),
            "new_full": len(set(keys) - union(holds["original"])),
            "new_difference": len(union(diff) - set(local["original"]["difference"])),
            "unknown_keys": len(union(unresolved)),
            "conditional_only": True,
        }
    return marks, local


def unknown_keys(unknown, a, b):
    return unknown[a].keys() | unknown[b].keys()


def proof(path, pin, create, allow):
    if not path.exists():
        require(allow, "checkpoint missing")
        data = create()
        publish(path, {"identity": pin, "sha256": sha(encode(data)), "data": data})
    return pages.sealed(path, pages.digest(path), pin)


def run(out, plan, pin, mode):
    started = perf_counter()
    gate = mode == "gate"
    root = sealed.ROOT / "daily"
    summary = pages.sealed(root / "summary.json", SUMMARY, MANIFEST)
    require(
        summary["manifest"] == MANIFEST
        and summary["identity"] == sealed.registration()
        and summary["phase_files"] == 72,
        "daily manifest",
    )
    folder = out / "private"
    folder.mkdir(exist_ok=True)
    path = folder / "clock.json"
    import json

    raw = (out / "plan.json").read_bytes()
    require(
        sha(raw) == CLOCK_PLAN and plan["capture"] == [CLOCK_PLAN, CLOCK_SHA],
        "capture manifest",
    )
    parent = json.loads(raw)
    require(
        all(
            plan[k] == v for k, v in parent.items() if k not in ("scripts", "revision")
        ),
        "capture dependencies",
    )
    clock = pages.sealed(path, CLOCK_SHA, CLOCK_PLAN)
    report = clock["report"]
    rows = clock["rows"]
    require(
        report["details_sha256"] == sealed.fp(rows)
        and len(rows) == report["requests"] == 381
        and report["keys"] == 209
        and report["queries"] == 0,
        "clock signature",
    )
    index = {d: {k: {} for k in ARMS} for d in ac.DAYS}
    for item in rows:
        slot = index[item["day"]][item["arm"]]
        require(item["code"] not in slot, "duplicate")
        slot[item["code"]] = item
    require(sum(len(union(day)) for day in index.values()) == 209, "roster")
    stage = {"clock": pages.digest(path)}
    daily = {}
    totals = {m: Counter() for m in ac.MODES}
    for d in ac.DAYS:
        path = folder / (d + ".json")
        state = proof(
            path,
            sha(encode([pin, d, stage["clock"], MANIFEST])),
            lambda d=d: ledger_day(root, d, index[d], summary),
            gate,
        )
        stage[d] = pages.digest(path)
        daily[d], local = reduce_day(d, index[d], report["daily"][d], state)
        stage[d + "/marks"] = publish(
            folder / (d + "-marks.json"),
            {"day": d, "pin": pin, "source": stage[d], "modes": local},
        )
        for name, x in daily[d].items():
            totals[name].update({k: v for k, v in x.items() if type(v) is int})
            for pair, t in x["pairs"].items():
                for key in ("difference_keys", "common_shares", "unresolved_keys"):
                    totals[name][pair + "_" + key] += t[key]
    require(
        totals["original"]["unique"] == 60 and totals["original"]["arm_rows"] == 105,
        "W28 coverage",
    )
    output = {
        "pins": plan["pins"],
        "revision": plan["revision"],
        "plan": pin,
        "manifest": MANIFEST,
        "days": daily,
        "totals": totals,
        "matches_55": totals["original"]["difference_keys"] == 55,
        "stages": stage,
        "report": report,
        "account_net": None,
        "formal_days": 0,
        "trading_eligible": False,
    }
    if gate:
        require(perf_counter() - started < 120, "gate time")
        publish(out / "gate.json", output)
    else:
        require(encode(output) == (out / "gate.json").read_bytes(), "reentry")
        publish(out / "result.json", output)
        from .anonymous import aggregate

        publish(out / "anonymous.json", aggregate(output))
