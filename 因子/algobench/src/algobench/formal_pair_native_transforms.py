"""原生 transform 的逐股投影；lookup 与生命周期分量复用现行评分入口。"""
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class NativeTransform:
    spec: object
    kind: int
    scale: float = 1.
    left: object = None
    right: object = None
    extra: object = None
    identities: object = None


def _legacy_queue_projection(cursor, artifacts, spec):
    from .formal_scorers import (_queue_order_actions, _effective_queue_price, _optional_non_negative,
        _latest_better_price_order, _hybrid_kernel, _columnar_numeric_values, _take_int_lookup_values)
    context, orders, cancels = artifacts.pair_stock_context, cursor.orders, cursor.cancels
    actions = _queue_order_actions(artifacts)
    old_ids = orders.order_id[cancels.cancel_old_position]
    old_ahead, strength = np.full(len(cancels), np.nan), np.full(len(cancels), np.nan)
    choices, times = np.full((2, len(cancels)), -1, np.int64), np.full((2, len(cancels)), np.nan)
    for position, (old_id, sequence) in enumerate(zip(old_ids, cancels.cancel_seq, strict=True)):
        old = context.lifecycle.get(int(old_id))
        submit = context.order_prestate.get(int(old_id))
        cancel = context.cancel_prestate.get((int(old_id), int(sequence)))
        if old is None or submit is None or cancel is None:
            continue
        first = _optional_non_negative(submit.get('qty_ahead_pre'))
        last = _optional_non_negative(cancel.get('qty_ahead_pre'))
        if first is None or last is None:
            continue
        old_ahead[position] = last
        strength[position] = max(last-first, 0.)/last if last > 0 else 0.
        if strength[position] == 0:
            continue
        price = _effective_queue_price(old, submit)
        excluded = {int(old_id)}
        for choice in range(2):
            value = _latest_better_price_order(actions.get(str(old.side), ()), old_side=str(old.side),
                old_price=price, after_seq=int(old.submit_seq), through_seq=int(sequence), excluded_order_ids=excluded)
            if value is None:
                break
            excluded.add(value[2])
            choices[choice, position] = value[2]
            times[choice, position] = _hybrid_kernel(value[1], cancel.get('ts'), value[0], cancel.get('seq'), spec.params)
    new_ahead, _ = _take_int_lookup_values(context.order_prestate,
        _columnar_numeric_values(context.order_prestate, 'qty_ahead_pre'), orders.order_id)
    return NativeTransform(spec, 7, spec.params.c_queue_improvement, strength, new_ahead,
        np.vstack((old_ahead, times)), choices)


def prepare_pair_native_transforms(cursor, artifacts, specs):
    from .formal_response_engine import PairStockContext, ScoredPairArrays
    from .formal_scorers import (_columnar_numeric_values, _take_int_lookup_values,
        _marketability_by_order, _execution_speed_by_order, build_pair_stream_array_transform)
    context = artifacts.pair_stock_context
    if not isinstance(context, PairStockContext):
        raise ValueError('native transforms require the shared pair stock context')
    orders, cancels = cursor.orders, cursor.cancels
    old_ids = orders.order_id[cancels.cancel_old_position]
    result = []
    for spec in specs:
        logic, params = spec.base_logic, spec.params
        if logic == 'same_level_refresh':
            result.append(NativeTransform(spec, 1, params.same_level_theta_ticks))
        elif logic in {'aggressive_repost', 'price_saving_repost'}:
            result.append(NativeTransform(spec, 2 if logic == 'aggressive_repost' else 3, params.c_price))
        elif logic == 'queue_improving_repost':
            positions = context.cancel_prestate.positions(old_ids, cancels.cancel_seq)
            source = _columnar_numeric_values(context.cancel_prestate, 'qty_ahead_pre')
            old = np.full(len(cancels), np.nan)
            valid = positions >= 0
            old[valid] = source[positions[valid]]
            new, _ = _take_int_lookup_values(context.order_prestate,
                _columnar_numeric_values(context.order_prestate, 'qty_ahead_pre'), orders.order_id)
            result.append(NativeTransform(spec, 4, params.c_queue_improvement, old, new))
        elif logic == 'cancel_to_marketable':
            market = _marketability_by_order(artifacts, params)
            speed = _execution_speed_by_order(artifacts, params)
            arrays = [np.fromiter((values.get(int(order), np.nan) for order in orders.order_id),
                np.float64, len(orders)) for values in (market, speed)]
            result.append(NativeTransform(spec, 5, left=arrays[0], right=arrays[1]))
        elif logic == 'urgent_repost':
            transform = build_pair_stream_array_transform(artifacts, params, base_logic=logic)
            batch = ScoredPairArrays(dict(cancel_order_id=old_ids, cancel_seq=cancels.cancel_seq,
                cancel_ts=cancels.cancel_ts_ns.view('datetime64[ns]'), edge_score=np.ones(len(cancels))))
            result.append(NativeTransform(spec, 6, left=transform(batch)))
        elif logic == 'queue_dilution_response' and params.registered_logic != 'queue_dilution_response_formal':
            result.append(_legacy_queue_projection(cursor, artifacts, spec))
        else:
            raise ValueError('native transform requires a registered descriptor: '+logic)
    return tuple(result)
