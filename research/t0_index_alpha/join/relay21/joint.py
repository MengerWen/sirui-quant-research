"""Day-synchronous attribution of signed conditional results. No stock rows."""

from math import fsum, isclose

from ..after.launch import require


def eq(a, b):
    require(isclose(a, b, rel_tol=0, abs_tol=1e-5), "signed amount")


def side(a, i, j, n):
    alloc, h = a["reports"][i]["side_daily"][j][n]
    s = a["schema"]
    x = dict(zip(s["allocation"], alloc, strict=True))
    cell = h[s["horizons"].index("session_end")]
    c = dict(zip(s["h_counts"], cell[0], strict=True))
    require(
        x["requests"] >= x["accepted"] == x["within"] + x["outside"] + x["sweep_out"]
        and c["n"]
        == x["within"]
        == sum(c[k] for k in ("paired", "exit_only", "entry_only", "both_gap"))
        and c["qty"] == c["paired_qty"] + c["unknown_qty"],
        "denominator",
    )
    require((cell[1] is None) == (not c["paired"]), "missing pair")
    keys = [
        "requests",
        "accepted",
        "qty",
        "within",
        "within_qty",
        "outside",
        "sweep_out",
        "entry_bbo_missing",
        "used_fen",
        "reserve_fen",
        "cash_rejected",
    ]
    return (
        {k: x[k] for k in keys}
        | {
            k: c[k]
            for k in (
                "paired",
                "paired_qty",
                "exit_only",
                "entry_only",
                "both_gap",
                "unknown_qty",
                "exit_only_q",
                "entry_only_q",
            )
        }
        | {
            "proxy": None if not c["paired"] else cell[1][-1],
            "costs": None
            if not c["paired"]
            else dict(zip(s["legs"], cell[1], strict=True)),
        }
    )


def sell(a, b, i, n):
    x = side(a, i, 0, n)
    z = b["series"][b["order"].index(a["schema"]["arms"][i])][1]["days"][n]
    require(
        z["date"] == a["days"][n]
        and z["reserve_fen"] == x["reserve_fen"]
        and z["shares"] == x["within_qty"]
        and z["gap_shares"] == x["unknown_qty"]
        and z["paired"] == x["paired"]
        and z["gap"] == x["within"] - x["paired"],
        "side coverage",
    )
    eq(z["proxy_net_yuan"] or 0, x["proxy"] or 0)
    x["pressure"] = z["gap_pressure_fen"] / 100
    return x


def compare(a, b, days):
    require(b["endpoints"][-1] == "session_end" and a["days"] == b["calendar"], "axis")
    out = {}
    for d in days:
        n = a["days"].index(d)
        out[d] = {}
        for i in (1, 3):
            solo = sell(a, b, i + 4, n)
            both = sell(a, b, i, n)
            buy = side(a, i, 1, n)
            require(
                both["requests"] == solo["requests"]
                and both["used_fen"] + buy["used_fen"] <= a["schema"]["arms"][i][2]
                and solo["used_fen"] <= a["schema"]["arms"][i][2],
                "pool",
            )
            shift = (both["proxy"] or 0) - (solo["proxy"] or 0)
            relief = solo["pressure"] - both["pressure"]
            # Empty matched subsets have zero contribution to sums, never a zero imputation for an unresolved order.
            out[d][str(a["schema"]["arms"][i][2] // 100)] = {
                "solo": solo,
                "both": both,
                "buy": buy,
                "sell_delta": shift,
                "buy_contribution": buy["proxy"] or 0,
                "relief": relief,
                "sell_scenario": shift + relief,
                "equal_cover": both["reserve_fen"] == solo["reserve_fen"],
                "buy_pressure_yuan": None if buy["unknown_qty"] else 0,
                "buy_loss_envelope_yuan": [
                    0,
                    buy["used_fen"] / 100 if buy["unknown_qty"] else 0,
                ],
            }
    return out


def summarize(a, b, control, gate):
    days = a["days"]
    daily = gate | compare(a, b, [d for d in days if d not in gate])
    require(
        len(daily) == 104
        and sum(
            daily[d]["3000000"][side]["requests"]
            for side in ("both", "buy")
            for d in days
        )
        == 5944,
        "scope",
    )
    summary = {}
    for k, ref in enumerate(control["effects"]):
        budget = str(b["order"][k][2] // 100)
        v = [daily[d][budget] for d in days]

        def total(field, v=v):
            return fsum(x[field] for x in v)

        diff = {
            name: dict(zip(b["diff_fields"], b["diff"][k][1][i], strict=True))
            for i, name in enumerate(b["slice_order"])
            if name in ("all", "within", "within_gap")
        }
        same = [x for x in v if x["equal_cover"]]
        eq(total("sell_delta"), ref["observed_sell"])
        eq(total("buy_contribution"), ref["observed_buy"])
        eq(total("sell_scenario"), ref["stress_sell_only_difference"])
        eq(total("sell_delta"), -diff["within"]["sell_minus_dual"])
        eq(len(same), ref["same_days"])
        eq(fsum(x["buy_contribution"] for x in same), ref["same_days_buy"])
        eq(
            sum(x["solo"]["unknown_qty"] - x["both"]["unknown_qty"] for x in v),
            diff["within"]["sell_excess_gap_qty"]
            - diff["within"]["dual_excess_gap_qty"],
        )
        aggregate = {}
        for s in ("solo", "both", "buy"):
            aggregate[s] = {
                f: sum(x[s][f] for x in v)
                for f in v[0][s]
                if f not in ("proxy", "costs")
            }
            aggregate[s]["proxy"] = fsum(x[s]["proxy"] or 0 for x in v)
            aggregate[s]["gap_days"] = sum(x[s]["unknown_qty"] > 0 for x in v)
        summary[budget] = {
            "observed": ref,
            "excess_pressure": total("relief"),
            "stress_shift": total("sell_scenario"),
            "signed_key_groups": diff,
            "by_side": aggregate,
            "buy_gap_loss_envelope": [
                0,
                fsum(x["buy_loss_envelope_yuan"][1] for x in v),
            ],
            "days_changed_quantity": sum(
                x["solo"]["qty"] != x["both"]["qty"] for x in v
            ),
            "days_relief": sum(x["relief"] > 0 for x in v),
            "days_reverse": sum(x["sell_delta"] < 0 < x["sell_scenario"] for x in v),
            "daily_identity": None,
            "buy_pressure": None,
            "combined_pressure": None,
        }
    lo, hi = summary["2550000"], summary["3000000"]
    bridge = {k: lo[k] - hi[k] for k in ("excess_pressure", "stress_shift")}
    bridge["matched_delta"] = (
        lo["observed"]["observed_sell"] - hi["observed"]["observed_sell"]
    )
    eq(bridge["matched_delta"] + bridge["excess_pressure"], bridge["stress_shift"])
    return {
        "summary": summary,
        "daily": daily,
        "lower_minus_higher": bridge,
        "formal_days": 0,
        "new_minus_old": None,
        "new_minus_off": None,
        "relative_index": None,
        "scope": "conditional session-end, no confirmed executions",
        "buy_gap_loss_assumption": "nonnegative loss only at frozen entry limit plus fee with nonnegative net sale proceeds, bounded by total daily buy spend on gap days",
        "uncovered_days": 204,
        "actual_net": None,
        "trading_eligible": False,
        "queries": 0,
    }
