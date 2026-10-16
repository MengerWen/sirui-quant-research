"""Time-valid conditional feasible sets for observed original orders.

Prices use A-share ticks (0.01 yuan). A limit price and a market protection
price are different attributes; the cage constrains only the former.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

RULE_VERSION = "sse-original-order-rules-2023-v2"
SSE_TYPES = ("L", "five_ioc", "five_to_limit", "opposite_best", "own_best")
SZSE_TYPES = ("L", "five_ioc", "all_ioc", "fill_or_kill", "opposite_best", "own_best")
SSE_MAX_SUBMISSION_PRICE_TICK = 999999


@dataclass(frozen=True)
class RuleContext:
    date: str
    market: str
    board: str
    continuous: bool
    opposite_best: int | None = None
    own_best: int | None = None
    latest_trade: int | None = None
    previous_close: int | None = None
    daily_lower: int | None = None
    daily_upper: int | None = None
    risk_warning_or_delisting: bool = False
    temporary_halt: bool = False
    daily_band_known_absent: bool = False
    auction_phase: str = "opening"

    def __post_init__(self):
        if not "2024-01-02" <= self.date <= "2026-06-30":
            raise ValueError("outside verified rule dates")
        if self.market not in ("XSHG", "XSHE"):
            raise ValueError("unsupported exchange")
        if self.board not in ("main", "star", "chinext"):
            raise ValueError("unsupported stock board")
        if self.auction_phase not in ("opening", "closing", "halt"):
            raise ValueError("unsupported auction phase")
        if self.daily_band_known_absent and (self.daily_lower or self.daily_upper):
            raise ValueError("absent daily band conflicts with band prices")
        for value in (self.opposite_best, self.own_best, self.latest_trade,
                      self.previous_close, self.daily_lower, self.daily_upper):
            if value is not None and (not isinstance(value, int) or value <= 0):
                raise ValueError("rule prices require positive integer ticks")

    @property
    def base(self):
        return next((v for v in (self.opposite_best, self.own_best,
                                self.latest_trade, self.previous_close) if v is not None), None)

    @property
    def cage_ticks_minimum(self):
        return 0 if self.market == "XSHG" and self.board == "star" else 10


@dataclass(frozen=True)
class Observation:
    side: str
    executed: int
    execution_prices: tuple[int, ...]
    residual_qty: int = 0
    residual_price: int | None = None
    last_level_exhausted: bool | None = None
    episode_complete: bool = True
    proof_price: int | None = None
    proof_type: str | None = None
    proof_qty: int | None = None

    def __post_init__(self):
        if self.side not in ("B", "S") or min(self.executed, self.residual_qty) < 0:
            raise ValueError("invalid observed side/quantity")
        if bool(self.executed) != bool(self.execution_prices):
            raise ValueError("execution quantity and prices disagree")
        if self.residual_qty and self.residual_price is None:
            raise ValueError("residual requires a resting price")


@dataclass(frozen=True)
class FeasibleSet:
    limit_lower: int | None
    limit_upper: int | None
    protection_lower: int | None
    protection_upper: int | None
    types: tuple[str, ...]
    quantity_by_type: dict[str, tuple[int, int]]
    proof_price: int | None
    proof_type: str | None
    proof_qty: int | None
    cannot_reach_next_level: bool | None
    limitations: tuple[str, ...]


def half_up_ratio(ticks: int, numerator: int, denominator: int = 100) -> int:
    """Positive prices round to the nearest tick, with ties away from zero."""
    return (2*ticks*numerator+denominator)//(2*denominator)


def absolute_price_bounds(market, daily_lower=None, daily_upper=None):
    """Combine a known daily band with the gateway's strict 10000-yuan ceiling."""
    lower, upper = daily_lower or 1, daily_upper
    if market == "XSHG":
        upper = min(upper or SSE_MAX_SUBMISSION_PRICE_TICK, SSE_MAX_SUBMISSION_PRICE_TICK)
    return lower, upper


def price_bounds(context: RuleContext, side: str) -> tuple[int, int | None]:
    lower, upper = absolute_price_bounds(context.market, context.daily_lower, context.daily_upper)
    if (context.market == "XSHG" and context.board == "main" and context.daily_band_known_absent
            and (not context.continuous or context.temporary_halt)):
        base = context.previous_close if context.auction_phase == "opening" and not context.temporary_halt else (context.latest_trade or context.previous_close)
        if base is not None:
            low_ratio, high_ratio = (50, 900) if context.auction_phase == "opening" and not context.temporary_halt else (90, 110)
            lower = max(lower, half_up_ratio(base, low_ratio))
            upper = min(upper, half_up_ratio(base, high_ratio))
    base = context.base
    if context.continuous and not context.temporary_halt and base is not None:
        floor = context.cage_ticks_minimum
        if side == "B":
            cage = max(half_up_ratio(base, 102), base+floor, base+1)
            upper = min(upper, cage) if upper is not None else cage
        else:
            cage = max(1, min(half_up_ratio(base, 98), base-floor, base-1))
            lower = max(lower, cage)
    return lower, upper


def maximum_order_quantity(context: RuleContext, kind: str) -> int:
    """竞价申报上限；市价子类型共用所在板块的市价上限。"""
    if kind not in (SSE_TYPES if context.market == "XSHG" else SZSE_TYPES):
        raise ValueError("unsupported exchange order type")
    if context.market == "XSHG" and context.board == "star":
        return 100000 if kind == "L" else 50000
    if context.market == "XSHE" and context.board == "chinext":
        return 300000 if kind == "L" else 150000
    return 1000000


def feasible_set(observation: Observation, context: RuleContext,
                 next_opposite_price: int | None = None) -> FeasibleSet:
    o, c = observation, context
    types = set(SSE_TYPES if c.market == "XSHG" else SZSE_TYPES)
    limitations = []
    lower, upper = price_bounds(c, o.side)
    if (not c.continuous or c.temporary_halt or
            (c.market == "XSHG" and c.board == "main" and c.risk_warning_or_delisting) or
            (c.market == "XSHE" and c.daily_band_known_absent)):
        types = {"L"}
    levels = len(set(o.execution_prices))
    if o.executed:
        types.discard("own_best")
    if levels > 1:
        types.discard("opposite_best")
    if levels > 5:
        types.difference_update(("five_ioc", "five_to_limit"))
    if o.residual_qty:
        types.difference_update(("five_ioc", "all_ioc", "fill_or_kill"))
        if o.executed:
            extreme = max(o.execution_prices) if o.side == "B" else min(o.execution_prices)
            if o.residual_price != extreme:
                types.discard("five_to_limit")
                types.discard("opposite_best")
            if o.residual_price != c.opposite_best:
                types.discard("opposite_best")
        else:
            if o.residual_price != c.own_best:
                types.difference_update(("own_best", "five_to_limit"))
            if o.residual_price != c.opposite_best:
                types.discard("opposite_best")
        lower = max(lower, o.residual_price)
        upper = min(upper, o.residual_price) if upper is not None else o.residual_price
    elif o.executed:
        if o.side == "B":
            lower = max(lower, max(o.execution_prices))
        else:
            extreme = min(o.execution_prices)
            upper = min(upper, extreme) if upper is not None else extreme
    if o.proof_price is not None:
        lower, upper = max(lower, o.proof_price), min(upper or o.proof_price, o.proof_price)
    if upper is not None and lower > upper:
        types.discard("L")
        lower, upper = None, None
    if o.proof_type is not None:
        if o.proof_type not in types:
            raise ValueError("proof conflicts with time-valid feasible types")
        types = {o.proof_type}
    if not types:
        raise ValueError("empty original-order feasible set")
    observed = o.executed+o.residual_qty
    known_qty = o.proof_qty
    if known_qty is None and o.episode_complete and (
            o.residual_qty or (o.executed and o.last_level_exhausted is False)):
        known_qty = observed
    quantity = {}
    for kind in sorted(types):
        maximum = maximum_order_quantity(c, kind)
        minimum = observed
        # A zero-trade unpublished order has an existence uncertainty; this
        # function only describes an identity whose existence was observed.
        if c.market == "XSHG" and c.board == "star" and o.side == "B":
            minimum = max(minimum, 200)
        elif o.side == "B":
            minimum = ((minimum+99)//100)*100
        type_quantity = known_qty
        if o.executed and not o.residual_qty and o.episode_complete and kind in (
                'L', 'five_to_limit', 'opposite_best', 'fill_or_kill'):
            # These types cannot discard a partially filled remainder. The
            # uncertainty after an exhausted level belongs to IOC components.
            type_quantity = observed
        if type_quantity is not None and type_quantity < minimum:
            continue
        if type_quantity is not None:
            if not minimum <= type_quantity <= maximum:
                continue
            minimum = maximum = type_quantity
        if minimum > maximum:
            continue
        quantity[kind] = (minimum, maximum)
    types.intersection_update(quantity)
    if not types:
        raise ValueError("empty quantity feasible set")
    exact_quantities={lo for t,(lo,hi) in quantity.items() if t in types and lo==hi}
    if known_qty is None and len(exact_quantities)==1 and all(lo==hi for t,(lo,hi) in quantity.items() if t in types):
        known_qty=next(iter(exact_quantities))
    if not o.episode_complete:
        limitations.append("initial_episode_censored_by_cutoff")
    if c.base is None:
        limitations.append("cage_base_unavailable")
    if not c.daily_band_known_absent and (c.daily_lower is None or c.daily_upper is None):
        limitations.append("daily_price_band_unavailable")
    protection_lower, protection_upper = None, None
    if c.market == "XSHG" and types.difference({"L"}):
        protection_lower, protection_upper = absolute_price_bounds(c.market, c.daily_lower, c.daily_upper)
        if o.executed:
            if o.side == "B": protection_lower = max(protection_lower,max(o.execution_prices))
            else: protection_upper = min(protection_upper,min(o.execution_prices))
        if o.residual_price is not None:
            if o.side == "B": protection_lower = max(protection_lower, o.residual_price)
            else: protection_upper = min(protection_upper, o.residual_price)
    cannot = None
    if next_opposite_price is not None and "L" in types:
        cannot = upper < next_opposite_price if o.side == "B" and upper is not None else (
            lower > next_opposite_price if o.side == "S" and lower is not None else None)
    if "L" not in types:
        lower, upper = None, None
    proof_type=o.proof_type or (next(iter(types)) if len(types)==1 else None)
    proof_price=o.proof_price
    if proof_price is None and types=={'L'} and lower is not None and lower==upper:
        proof_price=lower
    return FeasibleSet(lower, upper, protection_lower, protection_upper,
                       tuple(sorted(types)), {t:quantity[t] for t in sorted(types)},
                       proof_price, proof_type, known_qty, cannot, tuple(limitations))


def rule_identity(catalog_path: str | Path) -> dict:
    catalog = json.loads(Path(catalog_path).read_text(encoding="utf-8"))
    payload = json.dumps(catalog, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return dict(version=RULE_VERSION, catalog_sha256=hashlib.sha256(payload).hexdigest(),
                implementation_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                official_sse_text_sha256=catalog['sources'][0]['joined_word_text_sha256'])
