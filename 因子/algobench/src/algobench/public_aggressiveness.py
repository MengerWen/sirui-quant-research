"""沪深共用的公开主动成交原子量与股票日归约。"""

import numpy as np
import pandas as pd


ATOM_COLUMNS = (
    'sweep_levels', 'pre_d1', 'pre_d2', 'trade_legs', 'first_price', 'farthest_price',
    'executed_qty', 'episode_closed',
)


def public_aggressiveness_orders(replay):
    """读取原生账本单遍采集的原子量。样本按首笔成交纳入证据窗。"""
    projection = replay._public_aggressiveness
    if projection is None:
        raise ValueError('replay requires capture_public_aggressiveness=True')
    ids, sides, positions, atoms = projection
    timestamps = replay.events.ts.to_numpy('datetime64[ns]')[positions]
    start = pd.Timestamp.combine(replay.day.date(), replay.window_spec.evidence_start)
    selected = (atoms[:, 3] > 0) & (timestamps >= start.to_datetime64()) & (
        timestamps < replay.cutoff.to_datetime64())
    frame = pd.DataFrame(atoms[selected], columns=ATOM_COLUMNS)
    frame.insert(0, 'side', sides[selected])
    frame.insert(0, 'order_id', ids[selected])
    return frame


def aggregate_public_aggressiveness(orders, *, tick_size, high_legs):
    """按侧等权归约每笔订单。深度分母缺失时，该订单仅退出对应比率。

    tick_size 使用输入价格的整数单位。high_legs 为尾部的最小成交腿数。
    首腿价是认证沪市主动成交前的对侧最优价，也是跨市场的公开基准。
    截点未闭合的订单以已出现的成交腿计入，另报数量供下游审计。
    """
    if not np.isfinite(tick_size) or tick_size <= 0:
        raise ValueError('tick_size must be positive and finite')
    if not isinstance(high_legs, (int, np.integer)) or high_legs < 1:
        raise ValueError('high_legs must be a positive integer')
    if not orders.side.isin((1, -1)).all():
        raise ValueError('side must be 1 or -1')
    if ((orders.sweep_levels < 1) | (orders.trade_legs < orders.sweep_levels) |
            (orders.executed_qty <= 0) | (orders.first_price <= 0) |
            (orders.farthest_price <= 0) | (orders.pre_d1 < 0) | (orders.pre_d2 < 0) |
            ~orders.episode_closed.isin((0, 1))).any():
        raise ValueError('invalid public aggressiveness atoms')

    output = {}
    for sign, side in ((1, 'buy'), (-1, 'sell')):
        part = orders.loc[orders.side == sign]
        d1, d2 = (part[column].astype(float) for column in ('pre_d1', 'pre_d2'))
        has_d1 = d1 > 0
        has_d2 = has_d1 & (d2 > 0)
        quantity = part.executed_qty
        distance = sign * (part.farthest_price - part.first_price)
        if (distance < 0).any():
            raise ValueError('farthest execution price reverses side direction')
        metrics = {
            'orders': len(part),
            'unclosed_orders': int((part.episode_closed == 0).sum()),
            'sweep_levels_mean': part.sweep_levels.mean(),
            'sweep_levels_ge2_share': (part.sweep_levels >= 2).mean(),
            'sweep_levels_max': part.sweep_levels.max(),
            'depth_consumption_l1_mean': (quantity[has_d1] / d1[has_d1]).mean(),
            'depth_consumption_l1_orders': int(has_d1.sum()),
            'depth_consumption_l1_l2_mean': (quantity[has_d2] / (d1[has_d2] + d2[has_d2])).mean(),
            'depth_consumption_l1_l2_orders': int(has_d2.sum()),
            'trade_legs_mean': part.trade_legs.mean(),
            'trade_legs_high_share': (part.trade_legs >= high_legs).mean(),
            'leg_price_dispersion_ticks_mean': (distance / tick_size).mean(),
            'leg_price_dispersion_bps_mean': (10_000.0 * distance / part.first_price).mean(),
        }
        output.update((f'{name}_{side}', value) for name, value in metrics.items())
    return output
