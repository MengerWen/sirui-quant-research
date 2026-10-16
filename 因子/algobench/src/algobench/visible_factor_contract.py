"""可见口径的依赖清单、合法 P 场景与指定基础列计算。"""
from __future__ import annotations

from collections import Counter
import hashlib
import json

import numpy as np
import pandas as pd

from .sse_original_order_rules import RuleContext, Observation, feasible_set


def dependency_groups(frame):
    """P 的四类静态来源与原 union 的补集权重均传播到 G1。"""
    sources = frame[['numerator_sources', 'population_sources', 'denominator_sources', 'weight_sources']]
    dependent = sources.fillna('').astype(str).agg(' '.join, axis=1).str.contains('P_price|P_type')
    dependent |= frame.column.str.startswith('f130_')
    return pd.Series(np.where(dependent, 'G1', 'G0'), index=frame.index)


def legal_price_scenarios(visible, *, day, code, metadata):
    """取可行集的两个确定性端点，数量固定为可见量。

    端点按 L 下界、L 上界、可行市价类型的顺序排列。市价分支的原始
    限价不存在，事件价格 0 仅为原生 M 字段表示，不能充当原始限价。
    """
    def ticks(name):
        value = metadata.get(name)
        if value is None or pd.isna(value):
            return None
        return int(round(float(value) * 100))

    if ticks('limit_down') is None or ticks('limit_up') is None:
        raise ValueError('certified daily price bounds are required for legal P endpoints')
    variants = [visible.order.copy(), visible.order.copy()]
    positions = {int(oid): pos for pos, oid in enumerate(visible.order.order_id)}
    counts = Counter()
    endpoint_identity = hashlib.sha256()
    for oid, raw in visible.price_contexts.items():
        if oid not in positions:
            continue
        pos = positions[oid]
        row = visible.order.iloc[pos]
        if pd.notna(row.ord_type):
            continue
        context = RuleContext(day, 'XSHE', 'chinext' if code.startswith('3') else 'main', True,
            opposite_best=raw['opposite_best'], own_best=raw['own_best'], latest_trade=raw['latest_trade'],
            previous_close=ticks('prev_close'), daily_lower=ticks('limit_down'), daily_upper=ticks('limit_up'))
        observation = Observation(raw['side'], int(row.qty), tuple(raw['execution_prices']),
            episode_complete=raw['episode_complete'], last_level_exhausted=raw['last_level_exhausted'])
        feasible = feasible_set(observation, context, raw['next_opposite_price'])
        endpoints = []
        for kind in feasible.types:
            quantity_lo, quantity_hi = feasible.quantity_by_type[kind]
            maximum = (300000 if kind == 'L' else 150000) if code.startswith('3') else 1000000
            # Quantity is latent for an IOC. Only the existence of a legal
            # native quantity is required; neither endpoint changes visible Q.
            if quantity_lo > min(quantity_hi, maximum):
                continue
            if kind == 'L':
                if feasible.limit_lower is None or feasible.limit_upper is None:
                    raise ValueError('finite legal limit endpoints require cached daily bands')
                endpoints.extend([('L', feasible.limit_lower / 100, kind),
                                  ('L', feasible.limit_upper / 100, kind)])
            elif kind != 'own_best':
                endpoints.append(('M', 0., kind))
        if not endpoints:
            raise ValueError('no legal P endpoint under board quantity limits')
        # FeasibleSet sorts types with L first; both extreme L prices are used
        # when L is the sole type. Otherwise the far endpoint tests a market branch.
        selected = (endpoints[0], endpoints[-1])
        for i, (kind, price, native_kind) in enumerate(selected):
            variants[i].iat[pos, variants[i].columns.get_loc('price')] = price
            variants[i].iat[pos, variants[i].columns.get_loc('ord_type')] = kind
            counts[f'endpoint_{i}:{native_kind}'] += 1
        counts['pure_orders'] += 1
        counts['changed_type'] += selected[0][0] != selected[1][0]
        counts['changed_price'] += selected[0][1] != selected[1][1]
        endpoint_identity.update(json.dumps((oid, selected, feasible.quantity_by_type), sort_keys=True).encode())
    for i, order in enumerate(variants):
        if order.price.isna().any() or order.ord_type.isna().any():
            raise ValueError('pure order lacks a certified price context')
        order.attrs['P_scenario'] = f'legal-feasible-endpoint-{i}'
    return variants, dict(counts=counts, endpoint_sha256=endpoint_identity.hexdigest())


def source_projection_engine(catalog, scorer_registry, config, record_ids):
    """保留冻结目录与参数，只缩小评分规格的执行集合。"""
    from .formal_engine import PreregisterCatalog, FormalFactorEngine
    selected = tuple(spec for spec in catalog.specifications if set(spec.record_ids) & set(record_ids))
    if len(selected) != len(set(record_ids)):
        raise ValueError('source records must identify distinct frozen specifications')
    scoped = PreregisterCatalog(document=catalog._document, specifications=selected,
        registry_hash=catalog.registry_hash, window_spec=catalog.window_spec,
        count_proxy_registry=catalog.count_proxy_registry)
    return FormalFactorEngine(catalog=scoped, scorer_registry=scorer_registry, config=config)


def compute_candidate_values(events, *, engine, day, code, columns):
    """复用基础评分、撤单相位和深度匹配；不启动 union 与上层计算。"""
    from .cancel_phase_panel import compute_cancel_phase_directions_stock_day
    from .depth_match_panel import project_depth_match_events
    from .depth_match_factors import aggregate_depth_match
    result = engine.run_stock_day(events, date=day, code=code, source_projections_only=True)
    values = result.row.iloc[0].to_dict()
    phases = compute_cancel_phase_directions_stock_day(events, day=day, code=code)
    for direction, (row, _, _) in phases.items():
        values.update({f'{column}__side_{direction}': value for column, value in row.items()
                       if column not in ('date', 'code')})
    depth, diagnostics = aggregate_depth_match(project_depth_match_events(events))
    values.update(depth)
    missing = set(columns) - set(values)
    if missing:
        raise ValueError(f'candidate output inventory incomplete: {sorted(missing)}')
    return {column: float(values[column]) for column in columns}, dict(
        source_phase_seconds=dict(result.phase_seconds), depth_population=diagnostics['N'])
