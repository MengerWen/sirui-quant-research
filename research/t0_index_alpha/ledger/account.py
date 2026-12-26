"""Single-account session boundary. All prices and cash in RMB, clocks in Beijing ns."""

import math
from dataclasses import asdict, dataclass, field

from research.t0_eval_fixture.dev_catalog import DEV_MAX_DATE, validate_iso_date
from research.t0_relay_ledger import dynamic_t1_ledger as relay

from . import im as im_ledger

CAPITAL = relay.INITIAL_EQUITY_RMB
EPS = 1e-6


def check_day(date):
    if not "2024-01-02" <= validate_iso_date(date) <= DEV_MAX_DATE:
        raise ValueError("outside development calendar")


def positive(x):
    return type(x) in (float, int) and math.isfinite(x) and x > 0


@dataclass(frozen=True)
class Seed:
    cash: float
    shares: dict[str, int]
    marks: dict[str, float]
    buy_fee: float = relay.DEFAULT_BUY_FEE_RATE
    sell_fee: float = relay.DEFAULT_SELL_FEE_RATE
    futures: tuple[relay.FuturesOverlayPosition, ...] = ()
    variation: float = 0.0


@dataclass(frozen=True)
class Day:
    date: str
    up: dict[str, float]
    down: dict[str, float]
    close: dict[str, float]
    actions: dict[str, dict] = field(default_factory=dict)
    futures_close: dict[str, float] = field(default_factory=dict)
    futures_fee: float = 0.0
    external_open_flow: float = 0.0
    im: im_ledger.Session | None = None


def initial(seed):
    if any(type(q) is not int or q < 0 for q in seed.shares.values()):
        raise ValueError("integer inventory required")
    if not all(map(positive, seed.marks.values())) or not seed.shares.keys() <= seed.marks.keys():
        raise ValueError("missing or invalid previous mark")
    if not (0 <= seed.buy_fee < 1 and 0 <= seed.sell_fee < 1):
        raise ValueError("fee rates")
    margin = math.fsum(abs(p.units) * p.mark_px * p.margin_rate for p in seed.futures)
    if len({p.instrument for p in seed.futures}) != len(seed.futures):
        raise ValueError("duplicate futures")
    return {
        "date": None,
        "nav": CAPITAL,
        "free": seed.cash,
        "marks": dict(seed.marks),
        "shares": dict(seed.shares),
        "base": dict(seed.shares),
        "legs": {},
        "basis": {},
        "futures": [asdict(p) for p in seed.futures],
        "margin": margin,
        "variation": seed.variation,
        "buy_fee": seed.buy_fee,
        "sell_fee": seed.sell_fee,
    }


def begin(s, day):
    check_day(day.date)
    if s.get("expired_unrepaired"):
        raise ValueError("expired IM requires delivery evidence before continuation")
    if s["date"] and s["date"] >= day.date:
        raise ValueError("date order")
    if not s["date"] and day.actions:
        raise ValueError("provide ex-adjusted seed for first session")
    if day.up.keys() != day.down.keys() or not all(
        positive(v) and positive(day.down[c]) and v >= day.down[c] for c, v in day.up.items()
    ):
        raise ValueError("daily limits")
    for c, action in day.actions.items():
        div = action.get("cash_div_per_share", 0)
        if (
            action.keys() - {"cash_div_per_share", "share_mult"}
            or c not in s["marks"]
            or not positive(action.get("share_mult", 1))
            or not 0 <= div < s["marks"][c]
        ):
            raise ValueError("corporate action")
    positions = [relay.FuturesOverlayPosition(**p) for p in s["futures"]]
    locked = math.fsum(l["reserved_cash_rmb"] for l in s["legs"].values())
    free = s["free"] + day.external_open_flow
    if not math.isfinite(free) or free < -EPS:
        raise ValueError("external cash flow")
    book = relay.DynamicT1RelayLedger(
        current_date=s["date"] or day.date,
        initial_equity_rmb=s["nav"] + day.external_open_flow,
        initial_free_cash_rmb=free + locked,
        initial_settled_shares=dict(sorted(s["shares"].items())),
        initial_marks=s["marks"],
        limit_up_prices=day.up,
        limit_down_prices=day.down,
        initial_futures_positions=positions,
        futures_initial_margin_rmb=s["margin"],
        futures_variation_cash_rmb=s["variation"],
        buy_fee_rate=s["buy_fee"],
        sell_fee_rate=s["sell_fee"],
    )
    book._initial_base_shares = dict(s["base"])
    # Keep the relay's compensation across session boundaries, including the
    # rounding from temporarily recombining free and reserved cash at startup.
    book._add_free_cash(
        math.fsum(
            (s["free"], s.get("free_residual", 0.0), day.external_open_flow, locked, -book.free_cash_rmb)
        )
    )
    book._add_free_cash(-locked)
    book._reserved_buyback_cs.add(locked)
    for key, fields in sorted(s["legs"].items()):
        leg = relay._OpenLeg(**fields)
        if leg.code not in day.up:
            raise ValueError("missing carry limits")
        book._open_legs[key] = leg
        book._active_locks.add((leg.code, leg.side))
        if leg.side == "buy":
            book.reserved_buy_first_exit_shares[leg.code] = (
                book.reserved_buy_first_exit_shares.get(leg.code, 0) + leg.reserved_exit_shares
            )
    if s["date"]:
        book.end_of_day_rollover(
            day.date,
            next_limit_ups=day.up,
            next_limit_downs=day.down,
            corp_actions=dict(sorted(day.actions.items())),
        )
    book.assert_exact_spot_mv_audit()
    return book


def finish(s, day, b, basis, rows, opening_marks, prepared=None):
    ts = relay._offset(day.date) + relay.DAY - 1
    shares = {
        c: b.settled_live_shares.get(c, 0) + b.intraday_bought_shares.get(c, 0)
        for c in b.settled_live_shares.keys() | b.intraday_bought_shares.keys()
    }
    legs = {k: asdict(v) for k, v in b._open_legs.items() if not v.closed}
    shares = {c: q for c, q in shares.items() if q}
    traded = {r["code"] for r in rows if r["gross"]}
    needed = shares.keys() | traded | {l["code"] for l in legs.values()}
    if not needed <= day.close.keys() or not all(positive(day.close[c]) for c in needed):
        raise ValueError("missing closing mark")
    for c in sorted(needed):
        b.mark_stock_price(c, day.close[c], ts)
    if (
        (day.im is None and day.futures_close.keys() != b.futures_positions.keys())
        or (day.im is not None and (day.futures_close or day.futures_fee))
        or not all(map(positive, day.futures_close.values()))
        or not math.isfinite(day.futures_fee)
        or day.futures_fee < 0
    ):
        raise ValueError("futures settlement")
    detail = None
    if day.im is not None:
        detail = im_ledger.settle(b, day.im, prepared)
    else:
        b.mark_futures_and_settle_variation(day.futures_close, ts)
    futures_fee = day.futures_fee if detail is None else detail["fees"]
    if day.futures_fee:
        b._add_free_cash(-day.futures_fee)
        b._cum_fees_cs.add(day.futures_fee)
        b._cum_dynamic_hedge_fees_cs.add(day.futures_fee)
    b.assert_exact_spot_mv_audit()
    b._assert_invariants(ts)
    if b.base_underweight_shares or legs.keys() != basis.keys():
        raise ValueError("untracked carry")
    nav = b.total_equity_net_rmb
    physical = math.fsum(
        [
            b.free_cash_rmb,
            b.reserved_buyback_cash_rmb,
            b.futures_initial_margin_rmb,
            b.futures_variation_cash_rmb,
            *(q * day.close[c] for c, q in shares.items()),
        ]
    )
    fees = math.fsum(r["fee"] for r in rows)
    if abs(physical - nav) > EPS or abs(fees - b.cum_stock_fees_rmb) > EPS or not positive(nav):
        raise ValueError("NAV or fees mismatch")
    state = {
        "date": day.date,
        "nav": nav,
        "free": b.free_cash_rmb,
        "free_residual": math.fsum((b._free_cash_hi_rmb, b._free_cash_lo_rmb, -b.free_cash_rmb)),
        "marks": {c: day.close[c] for c in sorted(shares.keys() | {l["code"] for l in legs.values()})},
        "shares": shares,
        "base": dict(b._initial_base_shares),
        "legs": legs,
        "basis": basis,
        "futures": [asdict(p) for p in b.futures_positions.values()],
        "margin": b.futures_initial_margin_rmb,
        "variation": b.futures_variation_cash_rmb,
        "buy_fee": b.buy_fee_rate,
        "sell_fee": b.sell_fee_rate,
    }
    pnl = nav - s["nav"] - day.external_open_flow
    # W5 NAV bridge from opening inventory and decision references.
    # Impact is attributed once, independently of engine cash movements.
    hold = math.fsum(q * (day.close[c] - opening_marks[c]) for c, q in b.t0_settled_shares.items() if q)
    flow = math.fsum(
        (1 if r["side"] == "buy" else -1) * r["report"]["qty"] * (day.close[r["code"]] - r["reference"])
        - r["impact"]
        for r in rows
        if r["gross"]
    )
    error = abs(pnl - (hold + flow - fees + b.cum_futures_mtm_pnl_rmb - futures_fee))
    if error > EPS:
        raise ValueError("opening inventory and executions do not bridge NAV")
    t = [r for r in rows if r["kind"] != "base"]
    metrics = {
        "date": day.date,
        "prev_nav": s["nav"],
        "close_nav": nav,
        "net_external_flow": day.external_open_flow,
        "daily_total_net_bp": pnl * 1e4 / CAPITAL,
        "prev_nav_bp": pnl * 1e4 / s["nav"],
        "opening_rmb": math.fsum(r["gross"] for r in t if r["kind"] == "open"),
        "matched_one_way_rmb": math.fsum(r["matched"] for r in t),
        "both_legs_rmb": math.fsum(r["gross"] for r in t),
        "t_fees": math.fsum(r["fee"] for r in t),
        "t_impact": math.fsum(r["impact"] for r in t),
        "stock_fees": fees,
        "base_turnover": math.fsum(r["gross"] for r in rows if r["kind"] == "base"),
        "futures_gross": b.cum_futures_mtm_pnl_rmb,
        "futures_fee": futures_fee,
        "free": b.free_cash_rmb,
        "reserve": b.reserved_buyback_cash_rmb,
        "deficit": b.total_reserve_deficit_rmb,
        "hold_pnl": hold,
        "trade_gross": flow,
        "max_error": max(error, abs(physical - nav), b.max_conservation_err_rmb),
    }
    for side, sign in (("buy", 1), ("sell", -1)):
        pos = [l for l in legs.values() if l["side"] == side]
        metrics[side + "_carry_mv"] = math.fsum(
            l["remaining_shares"] * day.close[l["code"]] for l in pos
        )
        metrics[side + "_unrealized"] = math.fsum(
            sign * l["remaining_shares"] * (day.close[l["code"]] - l["entry_avg_px"]) for l in pos
        )
        # Gross stress relative to the adjusted entry, never a second NAV debit.
        bound = day.down if side == "buy" else day.up
        metrics["D_plus" if side == "buy" else "D_minus"] = math.fsum(
            l["remaining_shares"] * max(0.0, sign * (l["entry_avg_px"] - bound[l["code"]])) for l in pos
        )
    if detail is not None:
        state["expired_unrepaired"] = detail["expired_unrepaired"]
        metrics["im"] = detail
        basis_net = detail["basis_net"]
        metrics["prev_nav_ex_basis_bp"] = (
            None if basis_net is None else (pnl - basis_net) * 1e4 / s["nav"]
        )
    return state, metrics
