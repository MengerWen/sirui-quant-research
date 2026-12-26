"""Assign fills, overnight marks and fees to the original opening slot."""

import math
from collections import Counter

from .. import score_accounts as sa


def buckets():
    return {
        board: {
            tier: {
                "slots": 0,
                "slot_budget_fen": 0,
                "planned_fen": 0,
                "frozen_fen": 0,
                "known_old_shares": 0,
                "old_unknown_slots": 0,
                "known_depth_shares": 0,
                "depth_unknown_slots": 0,
                "below_lot_shares": 0,
                "budget_shortfall_shares": 0,
                "old_below_depth_slots": 0,
                "depth_below_old_slots": 0,
                "slot_reasons": Counter(),
                "exit_reasons": Counter(),
                "prior_qty": 0,
                "prior_mv_fen": 0,
                "remaining_qty": 0,
                "remaining_mv_fen": 0,
                **{
                    k: {
                        "submitted": 0,
                        "requested": 0,
                        "submitted_limit_fen": 0,
                        "filled_orders": 0,
                        "filled": 0,
                        "gross_fen": 0,
                        "fee_1e7": 0,
                        "cancelled": 0,
                        "unfilled_reasons": Counter(),
                        "ledger_rejections": Counter(),
                    }
                    for k in ("open", "repair", "close")
                },
            }
            for tier in ("head", "tail")
        }
        for board in ("00", "30")
    }


def marks(groups, origins, state, prefix):
    for leg_id, leg in state["legs"].items():
        c = leg["code"]
        g = groups[c[:2]][origins[leg_id]]
        qty = leg["remaining_shares"]
        g[prefix + "_qty"] += qty
        g[prefix + "_mv_fen"] += qty * round(state["marks"][c] * 100)


def detail(doc, name, prior, origins, off):
    acct = doc["accounts"][name]
    groups = buckets()
    marks(groups, origins, prior, "prior")
    plans = [cut["plans"][name] for cut in doc["cuts"]]
    ranking = plans[0]["ranking"]
    for c, r in ranking.items():
        if r["tier"] == "outside":
            continue
        g = groups[c[:2]][r["tier"]]
        g["slots"] += 1
        g["slot_budget_fen"] += r["slot_budget_fen"]
        g["planned_fen"] += r.get("planned", 0) * r.get("limit_fen", 0)
        g["frozen_fen"] += r.get("frozen_fen", 0)
        if r["reject"]:
            g["slot_reasons"][r["reject"]] += 1
        if "old" in r or r["reject"] == "no_old":
            g["known_old_shares"] += r.get("old", 0)
        else:
            g["old_unknown_slots"] += 1
        if "depth" not in r:
            g["depth_unknown_slots"] += 1
            continue
        old, depth = r["old"], r["depth"]
        g["known_depth_shares"] += depth
        g["old_below_depth_slots"] += old < depth
        g["depth_below_old_slots"] += depth < old
        g["below_lot_shares"] += min(old, depth) - r["maximum"]
        g["budget_shortfall_shares"] += r["maximum"] - r.get("planned", 0)
    for o in acct["orders"]:
        c = o["code"]
        leg = o["leg_id"]
        if o["kind"] == "open":
            if leg in origins:
                raise ArithmeticError("duplicate leg")
            origins[leg] = ranking[c]["tier"]
        row = groups[c[:2]][origins[leg]][o["kind"]]
        if o["reject"]:
            row["ledger_rejections"][o["reject"]] += 1
            continue
        row["submitted"] += 1
        row["requested"] += o["qty"]
        row["submitted_limit_fen"] += o["qty"] * round(o["limit"] * 100)
        row["filled_orders"] += o["confirmed_qty"] > 0
        row["filled"] += o["confirmed_qty"]
        row["gross_fen"] += round(o["gross"] * 100)
        row["fee_1e7"] += o["fee_1e7"]
        row["cancelled"] += o["cancelled"]
        if o["cancelled"]:
            why = o["reason"]
            row["unfilled_reasons"][
                why
                if why
                in ("limit_price", "depth_exhausted", "no_quote", "no_fresh_book")
                else "unknown"
            ] += o["cancelled"]
    for plan in plans:
        for row in plan["exits"]:
            if row["reject"]:
                groups[row["code"][:2]][origins[row["leg_id"]]]["exit_reasons"][
                    row["reject"]
                ] += 1
    marks(groups, origins, acct["state"], "remaining")
    all_groups = [g for tiers in groups.values() for g in tiers.values()]
    for g in all_groups:
        buys, close, repair = (g[k] for k in ("open", "close", "repair"))
        if (
            g["prior_qty"] + buys["filled"] - close["filled"] - repair["filled"]
            != g["remaining_qty"]
        ):
            raise ArithmeticError("slot shares")
        cash = close["gross_fen"] + repair["gross_fen"] - buys["gross_fen"]
        fees = sum(row["fee_1e7"] for row in (buys, close, repair))
        g["pnl_1e7"] = (
            cash + g["remaining_mv_fen"] - g["prior_mv_fen"]
        ) * 100000 - fees
    if sum(g["frozen_fen"] for g in all_groups) != plans[0]["budget"]["used_fen"]:
        raise ArithmeticError("slot budget")
    gap = sa.bridge(acct["metrics"], off)["net_rmb"]
    if not math.isclose(
        sum(g["pnl_1e7"] for g in all_groups) / 1e7, gap, rel_tol=0, abs_tol=1e-6
    ):
        raise ArithmeticError("slot cash and marks")
    return groups
