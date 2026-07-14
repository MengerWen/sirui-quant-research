'''
维护三样东西：
- orders：每个订单号当前还剩多少量、买卖方向、挂在哪个价格。
- bid_book：买盘，每个买价上总共有多少量。
- ask_book：卖盘，每个卖价上总共有多少量。
'''

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


BUY = "B"
SELL = "S"


@dataclass
class OrderState: # 单个订单的小档案
    side: str
    price_i: int # 整数价格
    # 把价格乘以 10000 存，避免浮点小数误差，比较价格也更稳定
    initial_qty: int
    remaining: int
    resting: bool
    ord_type: str


class OrderBook:
    """Full-depth order book state machine fed by standardized events."""

    def __init__(self, *, strict: bool = True) -> None:
        self.orders: dict[int, OrderState] = {}
        self.bid_book: dict[int, int] = {}
        self.ask_book: dict[int, int] = {}
        self.strict = strict
        self.missing_refs = 0

    def apply_order(self, order_id: int, side: str, price_i: int, qty: int, ord_type: str = "L") -> None:
        # 处理新委托
        side = normalize_side(side) # 把买卖方向统一成 "B" 或 "S"
        ord_type = normalize_ord_type(ord_type) # 把订单类型统一取首字母，比如限价单 "L"、市价单 "M"
        qty = int(qty)
        price_i = int(price_i)
        resting = ord_type == "L" and price_i > 0
        # 如果是正常限价单，并且有价格，就把它加入盘口
        # 这里 `resting` 可以理解成“是否真的躺在盘口簿子里排队”

        if ord_type == "U" or (ord_type != "L" and price_i == 0 and ord_type != "M"):
            # 特殊类型 "U" 或某些无价格订单，会尝试用当前同方向最优价代替
            best = self.best_price(side)
            if best is not None:
                price_i = best
                resting = True
            else:
                resting = False
        elif ord_type == "M": # 如果是不会挂单的市价单，就只记录订单状态，不增加买卖盘深度
            resting = False
            # 市价单的意思是“马上去成交”，不是“在某个固定价格排队”。
            # 如果它成交了，后面的 `trade` 事件会告诉我们成交量，然后 `apply_trade()` 去扣两边订单数量。
            # 它不应该自己变成一个 0 价格档位

        state = OrderState(side=side, price_i=price_i, initial_qty=qty, remaining=qty, resting=resting, ord_type=ord_type)
        self.orders[int(order_id)] = state
        if resting:
            self._add_level(side, price_i, qty)
# 订单进来后，不一定都会“挂在盘口上”。只有 `resting=True` 的订单才会进入 bid_book 或 ask_book


    def apply_trade(self, bid_id: int, ask_id: int, qty: int) -> None:
        # 处理成交
        for order_id in (bid_id, ask_id):
            self._reduce_order(int(order_id), int(qty), reason="trade")
            # 买方订单少掉成交数量，卖方订单也少掉成交数量。如果它们原来挂在盘口里，对应价格档位的总量也要减少

    def apply_cancel(self, order_id: int, qty: int) -> None:
        # 处理撤单
        self._reduce_order(int(order_id), int(qty), reason="cancel")
        # 找到订单号，把剩余量减掉撤单数量。如果这个订单还挂在盘口上，也同步减少该价格档位的量

    def best_price(self, side: str) -> int | None:
        book = self.bid_book if normalize_side(side) == BUY else self.ask_book
        if not book:
            return None
        return max(book) if normalize_side(side) == BUY else min(book)

    def depth(self, side: str, top_n: int | None = None) -> tuple[list[int], list[int]]:
        # 返回当前盘口，买盘按价格从高到低排，卖盘按价格从低到高排
        side = normalize_side(side)
        book = self.bid_book if side == BUY else self.ask_book
        prices = sorted(book.keys(), reverse=(side == BUY))
        if top_n is not None:
            prices = prices[:top_n]
        return prices, [book[p] for p in prices]

    def totals(self) -> tuple[int, int]:
        return sum(self.bid_book.values()), sum(self.ask_book.values())

    def _reduce_order(self, order_id: int, qty: int, *, reason: str) -> None:
        state = self.orders.get(order_id)
        if state is None:
            self.missing_refs += 1
            if self.strict:
                raise KeyError(f"{reason} references unknown order_id={order_id}")
            return
            # 如果 `strict=False`，它会 `missing_refs += 1`` 后跳过
            # 这对某些“主动方订单没有完整委托记录”的情况有用
        if qty > state.remaining:
            if self.strict:
                raise ValueError(f"{reason} qty exceeds remaining for order_id={order_id}: {qty}>{state.remaining}")
            qty = state.remaining
        state.remaining -= qty
        if state.resting:
            self._add_level(state.side, state.price_i, -qty)

    def _add_level(self, side: str, price_i: int, delta: int) -> None:
        book = self.bid_book if normalize_side(side) == BUY else self.ask_book
        new_value = book.get(price_i, 0) + int(delta)
        if new_value < 0 and self.strict:
            raise ValueError(f"negative book level side={side} price_i={price_i} qty={new_value}")
        if new_value <= 0:
            book.pop(price_i, None)
        else:
            book[price_i] = new_value


def normalize_side(value: Any) -> str:
    if isinstance(value, bytes):
        value = value.decode("ascii", errors="ignore")
    text = str(value).strip().upper()
    if text in {"B", "BUY", "1"}:
        return BUY
    if text in {"S", "SELL", "2"}:
        return SELL
    raise ValueError(f"unknown side={value!r}")


def normalize_ord_type(value: Any) -> str:
    if isinstance(value, bytes):
        value = value.decode("ascii", errors="ignore")
    text = str(value).strip().upper()
    return text[:1] if text else "L"
