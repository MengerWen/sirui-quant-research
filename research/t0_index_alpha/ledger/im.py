"""IM cash substitution. Plan at 14:57, book confirmed trades, mark after close."""

import math
import re
from dataclasses import asdict, dataclass

from research.t0_eval_fixture.dev_catalog import validate_iso_date
from research.t0_relay_ledger import dynamic_t1_ledger as relay

MULTIPLIER = 200
MARGIN = 0.15
FEE = 0.0000115
ROLL_BP = 2.0
CUT = relay.CLOSE_PM
END = 15 * 3600 * relay.SECOND
EPS = 1e-6


def contract(code):
    return isinstance(code, str) and bool(re.fullmatch(r"IM[0-9]{2}(0[1-9]|1[012])", code))


def price(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


@dataclass(frozen=True)
class Bar:
    settlement: float
    close: float
    open_interest: float


@dataclass(frozen=True)
class Session:
    date: str
    prior_date: str
    previous: dict[str, Bar]
    today: dict[str, Bar]
    # Published as of the preceding session, covering all previous IM listings.
    last_trade: dict[str, str] | None = None
    schedule_asof: str | None = None
    csi1000_return: float | None = None
    cash_fraction: float = 0.03


@dataclass(frozen=True)
class Plan:
    date: str
    prior_date: str
    held: str | None
    old: int
    selected: str
    target: int
    previous_mark: float
    reference: float
    budget: float
    buffer: float
    rule: str
    decision_ns: int = CUT

    @property
    def orders(self):
        if self.old and self.selected != self.held:
            return (
                {self.held: -self.old, self.selected: self.target}
                if self.target
                else {self.held: -self.old}
            )
        return {self.selected: self.target - self.old} if self.target != self.old else {}


@dataclass(frozen=True)
class Fill:
    date: str
    contract: str
    delta: int
    price: float
    fill_ns: int
    ack_ns: int
    source_hash: str


def freeze(state, book, session):
    """Only previous bars and dated contract metadata participate in sizing."""
    d = session.date
    if (
        d != book.current_date
        or validate_iso_date(session.prior_date) >= d
        or (state["date"] and session.prior_date != state["date"])
    ):
        raise ValueError("IM calendar gap")
    prev = session.previous
    if not prev or not all(contract(c) and price(v.settlement) for c, v in prev.items()):
        raise ValueError("invalid previous IM marks")
    if not 0 <= session.cash_fraction <= 1 or len(book.futures_positions) > 1:
        raise ValueError("IM account configuration")
    held = next(iter(book.futures_positions), None)
    old = 0
    mark = 0.0
    if held is not None:
        pos = book.futures_positions[held]
        if (
            held not in prev
            or pos.units <= 0
            or pos.units % MULTIPLIER
            or pos.margin_rate != MARGIN
            or abs(prev[held].settlement - pos.mark_px) > EPS
        ):
            raise ValueError("IM opening position or prior settlement mismatch")
        old = int(pos.units / MULTIPLIER)
        mark = pos.mark_px
    schedule = session.last_trade
    if schedule is None:
        known = [c for c, v in prev.items() if price(v.open_interest)]
        if not known:
            raise ValueError("missing previous IM open interest")
        selected = min(known, key=lambda c: (-prev[c].open_interest, c))
        rule = "prior_oi_diagnostic"
    else:
        if (
            not session.schedule_asof
            or validate_iso_date(session.schedule_asof) > session.prior_date
            or not prev.keys() <= schedule.keys()
        ):
            raise ValueError("missing or late IM expiry schedule")
        eligible = [c for c in prev if validate_iso_date(schedule[c]) > d]
        if not eligible or (held and schedule[held] < d):
            raise ValueError("expired IM or no eligible successor")
        selected = min(eligible, key=lambda c: (schedule[c], c))
        rule = "published_near_month"
    ref = prev[selected].settlement
    cash = math.fsum(
        [book.free_cash_rmb, book.futures_initial_margin_rmb, book.futures_variation_cash_rmb]
    )
    buffer = min(state["nav"] * session.cash_fraction, cash * (1 - MARGIN))
    per = ref * MULTIPLIER
    # Required margin increases faster than the fee saved by reducing a sale.
    switched = held is not None and selected != held
    lo, hi = 0, max(0, math.floor(cash / per))
    while lo < hi:
        target = (lo + hi + 1) // 2
        turnover = old * mark * MULTIPLIER + target * per if switched else abs(target - old) * per
        roll = min(old * mark * MULTIPLIER, target * per) * ROLL_BP / 10000 if switched else 0.0
        if target * per * MARGIN + turnover * FEE + roll + buffer <= cash + EPS:
            lo = target
        else:
            hi = target - 1
    target = lo
    return Plan(d, session.prior_date, held, old, selected, target, mark, ref, cash, buffer, rule)


def prepare(state, book, session, executor):
    p = freeze(state, book, session)
    if not p.orders or executor is None or p.rule != "published_near_month":
        return p, ()
    # Provider sees no closing marks. One terminal report per changed contract.
    fills = tuple(executor(p) or ())
    seen = set()
    remainder = p.old
    old_ack = 0
    for f in fills:
        request = p.orders.get(f.contract, 0)
        if (
            f.date != p.date
            or not isinstance(f.source_hash, str)
            or not f.source_hash.strip()
            or f.contract in seen
            or type(f.delta) is not int
            or request * f.delta <= 0
            or abs(f.delta) > abs(request)
            or not price(f.price)
            or type(f.fill_ns) is not int
            or type(f.ack_ns) is not int
            or not CUT < f.fill_ns < END
            or not f.fill_ns <= f.ack_ns < relay.DAY
        ):
            raise ValueError("invalid IM execution")
        if p.held != p.selected:
            if f.contract == p.held:
                remainder += f.delta
                old_ack = max(f.ack_ns, f.fill_ns + relay.DEFAULT_ACK_LAG_NS)
            elif remainder or f.fill_ns < old_ack:
                raise ValueError("IM roll requires confirmed old close")
        seen.add(f.contract)
    return p, fills


def settle(book, session, prepared):
    p, fills = prepared
    bars = session.today
    codes = {f.contract for f in fills}
    if p.old:
        codes.add(p.held)
    if any(c not in bars or not price(bars[c].settlement) for c in codes):
        raise ValueError("missing IM settlement")
    counts = {p.held: p.old} if p.old else {}
    buys = sells = adjust = 0.0
    for f in fills:
        counts[f.contract] = counts.get(f.contract, 0) + f.delta
        adjust += f.delta * MULTIPLIER * (bars[f.contract].settlement - f.price)
        if f.delta > 0:
            buys += f.delta * MULTIPLIER * f.price
        else:
            sells -= f.delta * MULTIPLIER * f.price
    live = {c: n for c, n in counts.items() if n}
    if len(live) > 1 or any(n < 0 for n in live.values()):
        raise ValueError("invalid IM closing inventory")
    closing = next(iter(live), None)
    old_end = bars[p.held].settlement if p.old else 0.0
    carry = p.old * MULTIPLIER * (old_end - p.previous_mark)
    gross = carry + adjust
    final_mark = bars[closing].settlement if closing else 0.0
    units = live.get(closing, 0) * MULTIPLIER
    notional = units * final_mark
    # Independent check via marked opening and closing notionals and actual trades.
    if abs(gross - (notional - p.old * MULTIPLIER * p.previous_mark + sells - buys)) > EPS:
        raise ValueError("IM MTM identity")
    roll = (
        min(p.old * MULTIPLIER * old_end, notional) * ROLL_BP / 10000
        if p.old and closing and p.held != closing
        else 0.0
    )
    fees = (buys + sells) * FEE + roll
    net = gross - fees
    margin = notional * MARGIN
    ret = session.csi1000_return
    if ret is not None and not math.isfinite(ret):
        raise ValueError("invalid CSI1000 return")
    beta = None if ret is None else p.old * p.previous_mark * MULTIPLIER * ret
    # Only this account's unencumbered cash, VM and former IM are available.
    cash = math.fsum(
        [
            book.free_cash_rmb,
            book.futures_initial_margin_rmb,
            book.futures_variation_cash_rmb,
            net,
            -margin,
        ]
    )
    if cash < -1e-7:
        raise relay.CashDeficitError("IM daily margin call exceeds available funds")
    book.futures_positions = (
        {closing: relay.FuturesOverlayPosition(closing, units, final_mark, MARGIN)} if closing else {}
    )
    book._cum_futures_mtm_cs.add(gross)
    book._cum_gross_mtm_cs.add(gross)
    book._futures_variation_cs.set(0.0)
    book._futures_im_cs.set(margin)
    book.free_cash_rmb = cash
    book._cum_fees_cs.add(fees)
    book._cum_dynamic_hedge_fees_cs.add(fees)
    complete = live == ({p.selected: p.target} if p.target else {})
    return {
        "plan": asdict(p),
        "fills": [asdict(f) for f in fills],
        "status": (
            "diagnostic"
            if p.rule == "prior_oi_diagnostic"
            else "complete"
            if complete
            else "partial"
            if fills
            else "unfilled"
        ),
        "contract": closing,
        "contracts": live.get(closing, 0),
        "settlement": final_mark,
        "expired_unrepaired": bool(
            closing and session.last_trade and session.last_trade[closing] == p.date
        ),
        "hold_mtm": carry,
        "execution_mtm": adjust,
        "margin": margin,
        "buy_fee": buys * FEE,
        "sell_fee": sells * FEE,
        "roll_cost": roll,
        "fees": fees,
        "net": net,
        "beta": beta,
        "basis_net": None if beta is None else net - beta,
    }
