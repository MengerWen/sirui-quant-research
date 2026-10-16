"""在原始属性的合法可行集上精确判断布尔条件，不估计隐藏价格。"""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Iterable

from .sse_original_order_rules import FeasibleSet


class Truth(IntEnum):
    UNKNOWN = -1
    FALSE = 0
    TRUE = 1


def conjunction(values: Iterable[Truth]) -> Truth:
    values = tuple(values)
    if Truth.FALSE in values:
        return Truth.FALSE
    return Truth.UNKNOWN if Truth.UNKNOWN in values else Truth.TRUE


def disjunction(values: Iterable[Truth]) -> Truth:
    values = tuple(values)
    if Truth.TRUE in values:
        return Truth.TRUE
    return Truth.UNKNOWN if Truth.UNKNOWN in values else Truth.FALSE


@dataclass(frozen=True)
class Predicate:
    """只包含类型集合及整数价格与固定阈值比较的布尔表达式。"""
    operation: str
    operand: object

    def __and__(self, other: Predicate) -> Predicate:
        return Predicate('and', (self, other))

    def __or__(self, other: Predicate) -> Predicate:
        return Predicate('or', (self, other))

    def __invert__(self) -> Predicate:
        return Predicate('not', self)

    @property
    def thresholds(self) -> tuple[int, ...]:
        if self.operation in ('lt', 'le', 'eq', 'ge', 'gt'):
            return (int(self.operand),)
        if self.operation in ('and', 'or'):
            return tuple(sorted(set(t for p in self.operand for t in p.thresholds)))
        return self.operand.thresholds if self.operation == 'not' else ()

    def evaluate(self, kind: str, limit_price_tick: int | None) -> Truth:
        op = self.operation
        if op == 'types':
            return Truth(kind in self.operand)
        if op == 'constant':
            return Truth(bool(self.operand))
        if op in ('and', 'or'):
            values = (p.evaluate(kind, limit_price_tick) for p in self.operand)
            return conjunction(values) if op == 'and' else disjunction(values)
        if op == 'not':
            value = self.operand.evaluate(kind, limit_price_tick)
            return Truth.UNKNOWN if value == Truth.UNKNOWN else Truth(1 - value)
        if op not in ('lt', 'le', 'eq', 'ge', 'gt'):
            raise ValueError(f'unsupported predicate: {op}')
        # A market protection price is never an original limit price.
        if kind != 'L' or limit_price_tick is None:
            return Truth.UNKNOWN
        price, target = int(limit_price_tick), int(self.operand)
        return Truth({'lt': price < target, 'le': price <= target, 'eq': price == target,
                      'ge': price >= target, 'gt': price > target}[op])


def types_in(*kinds: str) -> Predicate:
    return Predicate('types', frozenset(kinds))


def price_comparison(operation: str, target_tick: int) -> Predicate:
    if operation not in ('lt', 'le', 'eq', 'ge', 'gt'):
        raise ValueError('price predicate requires a Boolean comparison')
    if not isinstance(target_tick, int) or target_tick <= 0:
        raise ValueError('target price requires positive integer ticks')
    return Predicate(operation, target_tick)


def marketable(side: str, opposite_best_tick: int) -> Predicate:
    """纯成交可行类型中，本方最优已排除；其余市价类型可成交。"""
    if side not in ('B', 'S'):
        raise ValueError('side must be B or S')
    return ~types_in('L', 'own_best') | (
        types_in('L') & price_comparison('ge' if side == 'B' else 'le', opposite_best_tick))


def decide(predicate: Predicate, feasible: FeasibleSet) -> Truth:
    """按全部合法类型、价格区间求值；覆盖阈值两侧及等号的完整分区。

    每个比较在相邻整数阈值间为常量，故这些分区代表全部合法值。
    这不同于选两个端点检验：等号或复合条件的内部反例也会被检查。
    """
    if not feasible.types:
        raise ValueError('cannot quantify an empty feasible set')
    outcomes = set()
    for kind in feasible.types:
        if kind != 'L':
            outcomes.add(predicate.evaluate(kind, None))
            continue
        lower, upper = feasible.limit_lower, feasible.limit_upper
        if lower is None or (upper is not None and lower > upper):
            raise ValueError('limit branch lacks a nonempty price interval')
        points = {lower}
        if upper is not None:
            points.add(upper)
        for target in predicate.thresholds:
            points.update(p for p in (target - 1, target, target + 1)
                          if p >= lower and (upper is None or p <= upper))
        outcomes.update(predicate.evaluate(kind, price) for price in points)
    if outcomes == {Truth.TRUE}:
        return Truth.TRUE
    if outcomes == {Truth.FALSE}:
        return Truth.FALSE
    return Truth.UNKNOWN


def native_truth(predicate: Predicate, native_kind: str, limit_price_tick: int | None) -> Truth:
    """原生M仅表明市价大类；只有各子类型结论一致时才作为真值。"""
    if native_kind == 'M':
        values = {predicate.evaluate(kind, None) for kind in (
            'five_ioc', 'all_ioc', 'fill_or_kill', 'opposite_best')}
        return next(iter(values)) if len(values) == 1 else Truth.UNKNOWN
    return predicate.evaluate('own_best' if native_kind == 'U' else native_kind, limit_price_tick)


def truth_conflicts(decision: Truth, actual: Truth) -> bool:
    if decision == Truth.UNKNOWN:
        return False
    if actual == Truth.UNKNOWN:
        raise ValueError('determinate decision requires a determinate truth check')
    return decision != actual
