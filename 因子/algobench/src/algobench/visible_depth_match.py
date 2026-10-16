"""用公开初始执行和已发布余量归约dm09、dm10。"""
from __future__ import annotations

import numpy as np

from .depth_match_panel import project_depth_match_events
from .depth_match_factors import aggregate_depth_match


def visible_depth_values(events, visible, *, version=2):
    """复用公开盘口投影和原归约；纯成交R2由实际两档执行证明。"""
    if version not in (1, 2):
        raise ValueError('visible depth version must be 1 or 2')
    projected = project_depth_match_events(events)
    if not projected.empty:
        ids = projected.order_key.str.rsplit(':', n=1).str[-1].astype('int64')
        facts = visible.classifications.set_index('order_id').reindex(ids.to_numpy())
        has_add = facts.has_visible_add.to_numpy(bool)
        initial = facts.initial_quantity.to_numpy(np.int64)
        q = projected.Q.to_numpy(np.int64)
        d1, d2 = (projected[c].to_numpy(np.int64) for c in ('D1', 'D2'))
        proved = (~has_add & (q == initial) & (q == d1+d2) & (d1 > 0) & (d2 > 0))
        # 成交价只证明可达及消耗价位，不参与委托价差幅度。
        for i in np.flatnonzero(proved):
            context = visible.price_contexts.get(int(ids.iloc[i]))
            prices = set(context['execution_prices']) if context is not None else set()
            proved[i] = prices == {int(projected.p1.iloc[i])//100,
                                   int(projected.p2.iloc[i])//100}
        projected['R2'] = proved.astype(np.int8) if version == 2 else np.zeros(len(projected), np.int8)
        projected.loc[~has_add, 'B1'] = 0
    values, diagnostics = aggregate_depth_match(projected)
    selected = {c: v for c, v in values.items() if c.startswith(('dm09_', 'dm10_'))}
    return selected, {k: v for k, v in diagnostics.items()
                      if k == 'N' or k.startswith(('dm09_', 'dm10_'))}
