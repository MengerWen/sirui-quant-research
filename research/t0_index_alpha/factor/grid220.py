"""Fixed five-minute exchange-relative shock. Only pre-decision data enter freeze."""

import math
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from itertools import groupby

import numpy as np
import pandas as pd

from research.t0_index_alpha import capacity as cap
from research.t0_track_b.panel_v4_schema import exit_decision_ns_v4

from .adapter import GRID
from .r6_shock import check, fee_check

NS = 10**9
MIN = 60 * NS
AM, PM = 570 * MIN, 780 * MIN
TIMES = tuple(
    int(t) for t in GRID if 575 * MIN <= t <= 684 * MIN or 785 * MIN <= t <= 891 * MIN
)
PRE = [
    "code",
    "decision_at_ns",
    "trigger_kind",
    "slot_id",
    "market_board",
    "max_feature_available_at_ns",
    "state_flags",
    "pre_bid1",
    "pre_ask1",
    "ret_5m_bp",
    "turnover_1m_rmb",
    "ret_1m_bp",
    "dist_to_limit_up_bp",
]
POST = [
    "entry_next_snap_avail_ns",
    "state_flags",
    "exit_lock_flags",
    "entry_next_snap_bid1",
    "entry_next_snap_ask1",
    "entry_buy_sweep_extra_bp",
    "entry_sell_sweep_extra_bp",
    "entry_next_d10_ask_rmb",
    "entry_next_d10_bid_rmb",
    "exit_5m_bid1",
    "exit_5m_ask1",
    "exit_5m_next_bid1",
    "exit_5m_next_ask1",
    "exit_5m_next_buy_sweep_extra_bp",
    "exit_5m_next_sell_sweep_extra_bp",
]
BUDGET = 300_000_000
NAME = "factor-w15-grid220"


def price(value):
    if not math.isfinite(value) or value <= 0:
        return None
    cents = round(value * 100)
    return cents if cents and np.float32(cents / 100) == np.float32(value) else None


def upper_fen(bid, ask, dist):
    if not math.isfinite(dist) or not 0 <= dist < 20000:
        return None
    mid = (bid / 100 + ask / 100) * 0.5
    upper = round(mid * (1 + dist / 10000) * 100)

    def fits(n):
        return np.float32((n / 100 - mid) / mid * 10000) == np.float32(dist)

    if upper >= ask and fits(upper) and not fits(upper - 1) and not fits(upper + 1):
        return upper
    return None


def prepare(data, market, day, table):
    # Row positions are local join keys, never ordering or ranking keys.
    x = data[PRE].reset_index(drop=True)
    x = x.loc[x.trigger_kind.eq(0)].copy()
    check(
        x.decision_at_ns.isin(GRID).all()
        and (x.slot_id == np.searchsorted(GRID, x.decision_at_ns)).all(),
        "grid",
    )
    check(
        x.code.notna().all() and x.code.astype(str).str.fullmatch("[0-9]{6}").all(),
        "code",
    )
    x["code"] = x.code.astype(str)
    check(x.market_board.isin((2, 3) if market == "XSHE" else (0, 1)).all(), "market")
    weights = {}
    for (m, code), w in table.items():
        if m != market or not w or w <= 0:
            continue
        try:
            cap._exchange_stock((m, code), date.fromisoformat(day))
        except ValueError:
            continue
        weights[code] = w
    stats = Counter(
        rows=len(data),
        grid=len(x),
        positive_prior=sum(
            m == market and w is not None and w > 0 for (m, _), w in table.items()
        ),
    )
    stats.update(legal_prior=len(weights), absent_prior=len(set(weights) - set(x.code)))
    x = x[x.code.isin(weights)].copy()
    x["state_flags"] = x.state_flags & 1
    x["unique"] = ~x.duplicated(["code", "decision_at_ns"], keep=False)
    t = x.decision_at_ns
    x["session"] = np.where(t < PM, AM, PM)
    x["seen"] = (x.max_feature_available_at_ns > 0) & (
        x.max_feature_available_at_ns <= t
    )
    x["book"] = (
        (x.state_flags == 1)
        & (x.pre_bid1 > 0)
        & (x.pre_ask1 >= x.pre_bid1)
        & np.isfinite(x.pre_ask1)
    )
    x = x.sort_values(["code", "decision_at_ns"])
    # With this exact grid the preceding selected witness is at least 5 min old,
    # except at 09:35 where the explicit lag bound discards 09:31.
    ok = x.seen & x.unique & x.book
    g = [x.code, x.session]
    changed = ok.groupby(g).shift(fill_value=False) & (
        (x.pre_bid1 != x.pre_bid1.groupby(g).shift())
        | (x.pre_ask1 != x.pre_ask1.groupby(g).shift())
    )
    fresh = (x.decision_at_ns - MIN >= x.session) & (
        (np.isfinite(x.turnover_1m_rmb) & (x.turnover_1m_rmb > 0))
        | (np.isfinite(x.ret_1m_bp) & (x.ret_1m_bp != 0))
    )
    witness = x.decision_at_ns.where(ok & (fresh | changed), 0).groupby(g).cummax()
    last = witness.groupby(g).shift(fill_value=0)
    x["same_session"] = (last >= x.session) & (last <= x.decision_at_ns - 5 * MIN)
    return x, weights, stats


def freeze(data, market, day, table, old):
    x, weights, stats = prepare(data, market, day, table)
    x = x[x.decision_at_ns.isin(TIMES)].copy()
    x["finite"] = np.isfinite(x.ret_5m_bp)
    valid = pd.Series(True, index=x.index)
    filters = {"prior_window": valid}
    for name in ("unique", "seen", "book", "finite", "same_session"):
        valid = valid & x[name]
        filters[name] = valid
    check(
        (
            exit_decision_ns_v4(np.asarray(TIMES), 1) == np.asarray(TIMES) + 5 * MIN
        ).all(),
        "truncated exit",
    )
    ret = x.ret_5m_bp.astype("float64")
    med = ret.where(valid).groupby(x.decision_at_ns).transform("median")
    x["resid"] = ret - med
    bid = np.rint(x.pre_bid1.astype("float64") * 100)
    ask = np.rint(x.pre_ask1.astype("float64") * 100)
    spread = valid & (ask > bid) & ((ask - bid) * 20000 <= 18 * (bid + ask))
    hits = spread & (x.resid.abs() >= 220)
    filters.update(
        spread=spread,
        hit=hits,
        sell_hit=hits & (x.resid >= 220),
        buy_hit=hits & (x.resid <= -220),
    )
    conflict = x.decision_at_ns.where(~x.unique).groupby(x.code).transform("min")
    first = (
        hits
        & ~x.code.where(hits).duplicated()
        & (conflict.isna() | (x.decision_at_ns < conflict))
    )
    filters.update(
        first=first,
        conflict_rows=~x.unique,
        blocked_after_conflict=hits & (x.decision_at_ns >= conflict),
        missing_baseline=filters["finite"] & ~x.same_session,
        clock_future=x.max_feature_available_at_ns > x.decision_at_ns,
    )
    slots = {str(t): {} for t in TIMES}
    for field, mask in filters.items():
        stats[field] = int(mask.sum())
        for t, n in mask.groupby(x.decision_at_ns).sum().items():
            slots[str(t)][field] = int(n)
    plans = []
    for r in x.loc[first].itertuples():
        b, a = price(r.pre_bid1), price(r.pre_ask1)
        check(b and a and a > b, "price unit")
        stock = market, r.code
        side = "sell" if r.resid > 0 else "buy"
        w = weights[r.code]
        q = cap._lot(stock, int(Decimal(97_000_000) * 200 * w / (b + a)))
        plans.append(
            {
                "market": market,
                "code": r.code,
                "side": side,
                "ns": int(r.decision_at_ns),
                "board": cap._board(stock),
                "row": int(r.Index),
                "resid": float(r.resid),
                "available": int(r.max_feature_available_at_ns),
                "bid": b,
                "ask": a,
                "upper": upper_fen(b, a, r.dist_to_limit_up_bp),
                "demand": q,
            }
        )
    eligible = set(zip(x.code[valid], x.decision_at_ns[valid]))
    shared = {(c, t, d) for c, t, d in old if (c, t) in eligible}
    selected = {(p["code"], p["ns"], p["side"]) for p in plans}
    overlap = {}
    for side in ("buy", "sell"):
        for phase in ("am", "pm"):

            def subset(keys, side=side, phase=phase):
                return {
                    (c, t, d)
                    for c, t, d in keys
                    if d == side and (t < PM) == (phase == "am")
                }

            before, after = subset(shared), subset(selected)
            overlap[phase + "/" + side] = {
                "w17": len(subset(old)),
                "w17_common_scope": len(before),
                "new": len(after),
                "intersection": len(before & after),
                "union": len(before | after),
                "code_day_intersection": len(
                    {c for c, _, _ in before} & {c for c, _, _ in after}
                ),
            }
    return plans, {"counts": stats, "slots": slots, "w17": overlap}


def cash(p, q):
    buy = p["side"] == "buy"
    limit = p["ask"] if buy else p["bid"]
    if not buy and not p["upper"]:
        check(q == 0, "unknown cover")
    upper = p["upper"] or limit
    if not q:
        return {
            "cash_need_fen": 0,
            "sell_cover_fen": 0,
            "open_fee_fen": 0,
            "gross_fen": 0,
        }
    funds, cover, fee = cap._cash_terms(p["side"], q * limit, q * upper, 90, 590)
    v = fee_check(p["side"], q * limit, q * upper)
    check(
        (funds, cover, fee)
        == (v["cash_need_fen"], v["sell_cover_fen"], v["open_fee_fen"]),
        "cash identity",
    )
    return {
        "cash_need_fen": funds,
        "sell_cover_fen": cover,
        "open_fee_fen": fee,
        "gross_fen": q * limit,
    }


def allocate(plans):
    free = BUDGET
    plans.sort(key=lambda p: (p["ns"], p["market"], p["code"]))
    check(len({(p["market"], p["code"]) for p in plans}) == len(plans), "first")
    for _, batch in groupby(plans, key=lambda p: p["ns"]):
        rows = list(batch)
        for p in rows:
            p["unpriced"] = p["side"] == "sell" and not p["upper"]
            p["requested"] = 0 if p["unpriced"] else p["demand"]
        need = sum(cash(p, p["requested"])["cash_need_fen"] for p in rows)
        start = free
        for p in rows:
            q = p["requested"]
            if need > start:
                q = cap._lot((p["market"], p["code"]), q * start // need)
            p.update(q=q, **cash(p, q))
            free -= p["cash_need_fen"]
        check(0 <= free <= start, "budget")
    return free


def diagnose(p, r):
    """Unit diagnostics only. Keep uncovered legs in the denominator."""
    buy = p["side"] == "buy"
    sign = 1 if buy else -1
    q = p["q"]
    out = Counter(
        first=1,
        demand=p["demand"],
        nominal_qty=q,
        nominal_funded=int(q > 0),
        missing_upper=int(p["upper"] is None),
        no_cover_price=int(p["unpriced"]),
        unknown_execution=1,
        **{
            k: p[k]
            for k in ("gross_fen", "cash_need_fen", "sell_cover_fen", "open_fee_fen")
        },
    )
    m = (p["bid"] + p["ask"]) / 200
    b, a = r["exit_5m_bid1"], r["exit_5m_ask1"]
    if math.isfinite(b + a) and 0 < b <= a:
        mid = sign * ((a + b) * 0.5 / m - 1) * 10000
        out.update(mid_n=1, mid_sum_bp=mid)
    else:
        mid = None
        out["mid_missing"] += 1
    entry = r["entry_next_snap_ask1" if buy else "entry_next_snap_bid1"]
    exit_ = r["exit_5m_next_bid1" if buy else "exit_5m_next_ask1"]
    se = r["entry_buy_sweep_extra_bp" if buy else "entry_sell_sweep_extra_bp"]
    sx = r[
        "exit_5m_next_sell_sweep_extra_bp" if buy else "exit_5m_next_buy_sweep_extra_bp"
    ]
    delay = int(r["entry_next_snap_avail_ns"]) - p["ns"]
    depth = r["entry_next_d10_ask_rmb" if buy else "entry_next_d10_bid_rmb"]
    entry_bad = bool(int(r["state_flags"]) & (32 if buy else 64))
    exit_bad = bool(int(r["exit_lock_flags"]) & (1 << (17 if buy else 16)))
    et = 0 < delay <= 60 * NS
    if not et:
        out["entry_time_missing_or_invalid"] += 1
    elif delay > 3 * NS:
        out["entry_max_clock_gt_3s"] += 1
    entry_ok = (
        et and not entry_bad and entry > 0 and math.isfinite(entry + se) and se >= 0
    )
    exit_ok = not exit_bad and exit_ > 0 and math.isfinite(exit_ + sx) and sx >= 0
    out.update(
        entry_missing=int(not entry_ok),
        exit_missing=int(not exit_ok),
        exit_depth_unknown=1,
        exit_time_unknown=1,
        entry_thin=int(0 < depth < 100000),
        entry_depth_unknown=int(not (math.isfinite(depth) and depth > 0)),
        limit_cross_unknown=int(not entry_ok),
        entry_ok_no_exit=int(entry_ok and not exit_ok),
    )
    if entry_ok:
        out["entry_opposite_outside_frozen_limit"] += int(
            sign * (entry - (p["ask"] if buy else p["bid"]) / 100) > 1e-5
        )
    if not entry_ok or not exit_ok:
        out["nominal_unmatched_qty"] += q if entry_ok and not exit_ok else 0
        return out
    e = entry * (1 + sign * se / 10000)
    x = exit_ * (1 - sign * sx / 10000)
    check(e > 0 and x > 0, "sweep")
    gross = sign * (x - e)
    open_fee = e * (0.00009 if buy else 0.00059)
    exit_fee = x * (0.00059 if buy else 0.00009)
    net = gross - open_fee - exit_fee
    # All leg costs and the mid comparison use exactly the same initial mid.
    out.update(
        proxy_n=1,
        proxy_gross_sum_bp=gross / m * 10000,
        open_fee_sum_bp=open_fee / m * 10000,
        exit_fee_sum_bp=exit_fee / m * 10000,
        proxy_net_sum_bp=net / m * 10000,
        proxy_qty=q,
        proxy_open_yuan=q * e,
        proxy_exit_yuan=q * x,
        proxy_gross_yuan=q * gross,
        proxy_open_fee_yuan=q * open_fee,
        proxy_exit_fee_yuan=q * exit_fee,
        proxy_net_yuan=q * net,
    )
    if mid is not None:
        opening = sign * (e - m) / m * 10000
        closing = sign * ((a + b) * 0.5 - x) / m * 10000
        check(
            abs(mid - opening - closing - gross / m * 10000) < 1e-7, "impact identity"
        )
        out.update(
            paired=1,
            paired_mid_sum_bp=mid,
            paired_net_sum_bp=net / m * 10000,
            open_drag_sum_bp=opening,
            exit_drag_sum_bp=closing,
            paired_fee_sum_bp=(open_fee + exit_fee) / m * 10000,
        )
    return out


def settle(plans, get_post):
    results = defaultdict(Counter)
    for market in ("XSHE", "XSHG"):
        rows = [p for p in plans if p["market"] == market]
        if not rows:
            continue
        post = get_post(market, [p["row"] for p in rows])
        for p, r in zip(rows, post, strict=True):
            phase = "am" if p["ns"] < PM else "pm"
            key = "/".join([market, p["side"], phase, p["board"]])
            results[key].update(diagnose(p, r))
    check(sum(g["first"] for g in results.values()) == len(plans), "denominator")
    return dict(results)
