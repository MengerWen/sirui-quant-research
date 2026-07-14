from __future__ import annotations

from dataclasses import dataclass

from .orderbook import BUY, SELL, OrderBook, normalize_side


@dataclass(frozen=True)
class IndicativeAuction:
    price_i: int # 指示性成交价
    matched_vol: int # 可撮合成交量
    imbalance: int # 剩余不平衡量
    '''
    大于 0：买方剩余更多
    小于 0：卖方剩余更多
    等于 0：买卖刚好平衡
    '''
    

def indicative_auction(book: OrderBook, *, reference_price_i: int = 0) -> IndicativeAuction:
    """Compute call-auction indicative price/volume from current accumulated orders."""
    candidate_prices = sorted(set(book.bid_book) | set(book.ask_book)) # 拿出所有可能的成交价（当前买盘、卖盘里出现过的所有价格）
    if not candidate_prices:
        return IndicativeAuction(0, 0, 0)

    # 把市价单单独统计出来
    # 这些订单没有固定价格，但会参与集合竞价，所以要加进需求和供给里
    market_buy = 0
    market_sell = 0
    
    for state in book.orders.values():
        if state.remaining <= 0 or state.resting:
            continue
        if state.ord_type == "M":
            if normalize_side(state.side) == BUY:
                market_buy += state.remaining
            elif normalize_side(state.side) == SELL:
                market_sell += state.remaining

    best: tuple[int, int, int, int] | None = None
    best_result: IndicativeAuction | None = None
    for p in candidate_prices:
        demand = market_buy + sum(qty for px, qty in book.bid_book.items() if px >= p)
        # 如果以 p 这个价格撮合，愿意买的有多少？
        supply = market_sell + sum(qty for px, qty in book.ask_book.items() if px <= p)
        # 如果以 p 这个价格撮合，愿意卖的有多少？
        
        # 能成交多少，取买卖两边较小的一边
        matched = min(demand, supply)
        imbalance = demand - supply
        
        distance = abs(p - reference_price_i) if reference_price_i else 0
        key = (matched, -abs(imbalance), -distance, p)
        '''
        1. 优先选成交量最大的价格
        2. 如果成交量一样，选买卖差距最小的价格
        3. 如果还一样，选离参考价更近的价格
        4. 如果还一样，选价格更高的那个
        '''
        if best is None or key > best:
            best = key
            best_result = IndicativeAuction(p, matched, imbalance)
    if best_result is not None and best_result.matched_vol == 0:
        return IndicativeAuction(0, 0, 0)
        # 如果买卖根本无法成交，比如最高买价低于最低卖价，那就不要硬给一个“虚拟成交价”，而是返回全 0
    
    return best_result or IndicativeAuction(0, 0, 0)
