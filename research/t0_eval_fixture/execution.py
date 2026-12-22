"""成交读数。时间为北京时间当日纳秒，跨日由交易日键标识。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from math import isfinite

import numpy as np
from algobench.ml.baseline_fill_rules import (
    CLOSE_AM, CLOSE_PM, DAY, OPEN_AM, OPEN_PM, Position, QuoteSide, SECOND,
)

FEE_BP = 6.8
WINDOWS = (10, 30, 60, 180, 300)
SESSIONS = ((OPEN_AM, CLOSE_AM), (OPEN_PM, CLOSE_PM))
END = "2025-09-30"
START = "2024-01-02"


def _offset(day):
    return (date.fromisoformat(day)-date(1970, 1, 1)).days * DAY


def dev(day):
    if not (isinstance(day, str) and START <= day <= END and date.fromisoformat(day).isoformat() == day):
        raise ValueError("非开发期日期")
    return day


def positive(*xs):
    return all(isfinite(x) and x > 0 for x in xs)


@dataclass(frozen=True)
class Quote:
    day: str
    event: int
    received: int
    bid: float
    ask: float
    bid_qty: float
    ask_qty: float
    last: float
    halted: bool = False

    def __post_init__(self):
        dev(self.day)
        if not 0 <= self.event <= self.received < DAY:
            raise ValueError("未知、负延迟或跨日时钟")
        if self.halted not in (True, False):
            raise ValueError("停牌状态未知")

    def touch(self, buy):
        px, qty = (self.ask, self.ask_qty) if buy else (self.bid, self.bid_qty)
        return (px, qty) if not self.halted and positive(px, qty) else (0., 0.)

    def mid(self):
        bid, ask = self.touch(False)[0], self.touch(True)[0]
        if not 0 < bid <= ask:
            return None
        return (bid + ask) / 2


def arrival(quotes, day, t0, delay_ns):
    """只用同一连续时段、到达前已实收的最近事件。重复时间且无序时拒绝。"""
    dev(day)
    at = t0 + delay_ns
    if delay_ns < 0:
        raise ValueError("延迟为负")
    start = next((left for left, right in SESSIONS if left <= at < right), None)
    if start is None:
        raise ValueError("到达时间不在连续竞价")
    valid = [q for q in quotes if q.day == day and start <= q.event and q.received <= at]
    if not valid:
        return None
    best = max(valid, key=lambda q: (q.event, q.received))
    if sum((q.event, q.received) == (best.event, best.received) for q in valid) != 1:
        raise ValueError("相同时间无唯一报价")
    return best


def f5(quotes, side, entry_mid, exit_day, exit_end, *, through, delisted=False, last_mark=None):
    """F5 处理出场窗口结束后的剩余一单位。价格应已换算成相同复权单位。"""
    dev(exit_day)
    dev(through)
    if through < exit_day or not 0 <= exit_end < DAY:
        raise ValueError("清算时序错误")
    pos = Position(side, 1., entry_mid)
    days = {}
    mark = last_mark
    for q in quotes:
        if exit_day <= q.day <= through and (q.day > exit_day or q.received >= exit_end):
            days.setdefault(q.day, []).append(q)
    for day, rows in sorted(days.items()):
        rows.sort(key=lambda q: q.received)
        if any(a.received == b.received for a, b in zip(rows, rows[1:])):
            raise ValueError("缺少同一实收时间的排序键")
        offset = _offset(day)
        for q in rows:
            if positive(q.last):
                mark = q.last
        for start, end in SESSIONS:
            stamps, px, qty = [], [], []
            latest = -1
            for q in rows:
                if not start <= q.event <= q.received < end or q.event < latest:
                    continue
                latest = q.event
                p, v = q.touch(side == "short")
                stamps.append(offset + q.received)
                px.append(p)
                qty.append(v)
            series = QuoteSide(stamps, px, qty, offset + end)
            for tranche in series.minute_slices(offset + start):
                pos.fill(tranche)
                if not pos.remaining:
                    return pos
    pos.finish(stamp=_offset(through) + DAY - 1,
               delisted=delisted, last_price=0. if delisted else mark or 0.)
    return pos


def c_book(q, mid, levels, *, buy):
    """q 为扫单目标金额。允许最后一档部分成交，不对十档外的价格作假设。"""
    if not positive(q, mid) or len(levels) > 10:
        raise ValueError("报价或金额错误")
    cost = shares = 0.
    previous = mid
    ended = False
    for price, qty in levels:
        if qty == 0 and price == 0:
            ended = True
            continue
        if ended or not positive(price, qty) or (price < previous if buy else price > previous):
            raise ValueError("深度非正或价格逆序")
        previous = price
        take = min(q - cost, price * qty)
        cost += take
        shares += take / price
    if not shares:
        return dict(vwap=None, filled=0., missing=q, complete=False, cost_bp=None)
    vwap = cost / shares
    return dict(vwap=vwap, filled=cost, missing=max(0., q-cost), complete=cost >= q,
                cost_bp=(1 if buy else -1) * (vwap / mid - 1) * 1e4)


def besm(gross_bp, half_in_bp, half_out_bp):
    if not isfinite(gross_bp) or not positive(half_in_bp + half_out_bp) or min(half_in_bp, half_out_bp) < 0:
        raise ValueError("缺少双边可识别价差")
    return (gross_bp - FEE_BP) / (half_in_bp + half_out_bp)


def _window(trades):
    # 每腿相对委托起点的连续竞价秒、成交金额、股数。
    data = np.asarray(trades, float).reshape(-1, 3)
    if not np.isfinite(data).all() or (data[:, 1:] <= 0).any() or (data[:, 0] < 0).any():
        raise ValueError("成交记录无效")
    return np.array([data[data[:, 0] < t, 1:].sum(axis=0) for t in WINDOWS])


def execution_curve(q, entry, exit_, *, side, st, board, order_type="limit"):
    """研究约束分别报告 30% 和审慎 15%。成交窗口为左闭右开。"""
    if side not in ("long", "short") or not positive(q) or not isinstance(st, bool):
        raise ValueError("方向、金额或 ST 状态错误")
    cap = {"main": (1_000_000, 1_000_000), "star": (100_000, 50_000),
           "chinext": (300_000, 150_000)}[board][("limit", "market").index(order_type)]
    out = []
    for t, (v1, n1), (v2, n2) in zip(WINDOWS, _window(entry), _window(exit_), strict=True):
        if not positive(v1, v2):
            out.append(dict(seconds=t, net_bp=None, reason="无成交", allowed30=False, allowed15=False))
            continue
        p1, p2 = v1/n1, v2/n2
        shares = q/p1
        q2 = shares*p2
        rho1, rho2 = q/v1, q2/v2
        ok = max(q, q2) < (1_000_000 if st else 3_000_000) and shares <= cap
        out.append(dict(seconds=t, entry_vwap=p1, exit_vwap=p2, rho_in=rho1, rho_out=rho2,
                        allowed30=bool(ok and max(rho1, rho2) < .30),
                        allowed15=bool(ok and max(rho1, rho2) < .15),
                        net_bp=(p2/p1-1 if side == "long" else p1/p2-1)*1e4-FEE_BP))
    return out
