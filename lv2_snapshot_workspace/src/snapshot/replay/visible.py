"""可见口径所需的原生委托初始处理块及撤单相邻证据。"""
from __future__ import annotations

import numpy as np
import pandas as pd
from dataclasses import dataclass, field
from ..events import datetime_series

VISIBLE_CONTRACT = 'visible-orders-v2'
RULE_SUPPORTED_CANCEL = 'szse-investor-cancel-rules-v1'
OBSERVABLE_IMMEDIATE_RESIDUAL = 'szse-observable-immediate-residual-v1'
LIMIT_TERMINAL_CLOSURE = 'szse-limit-terminal-price-v1'


def observable_projection(plan, *, include_cutoff=False):
    """从已核验计划取得同一公开定义的稀疏投影，不改变原生事件身份。"""
    if plan is None or plan.diagnostics.get('cancel_classification') != OBSERVABLE_IMMEDIATE_RESIDUAL:
        return None
    frame = getattr(plan.classifications, '_columnar_frame', None)
    if frame is not None and (frame.label.isna().any()
            or include_cutoff and frame.terminal_incomplete.dtype != bool):
        frame = None
    if frame is not None:
        immediate = frame.label.eq('immediate_no_residual')
        parts = [frame.loc[immediate]]
        if include_cutoff:
            parts.append(frame.loc[frame.terminal_incomplete & ~immediate])
        selected = list(pd.concat(parts, ignore_index=True).itertuples(index=False))
    else:
        selected = [row for row in plan.classifications.values() if row.label == 'immediate_no_residual']
        if include_cutoff:
            selected.extend(row for row in plan.classifications.values()
                if row.terminal_incomplete and row.label != 'immediate_no_residual')
    if not selected:
        return None
    return dict(contract=OBSERVABLE_IMMEDIATE_RESIDUAL, source_identity=plan.source_identity,
        visible_quantities={int(row.order_id): int(row.visible_quantity) for row in selected},
        removed_cancel_sequences=tuple(int(row.removed_cancel_seq) for row in selected
            if row.removed_cancel_seq is not None and not pd.isna(row.removed_cancel_seq)))


def project_observable_frame(frame, projection, *, prestate=False):
    """保持原生序号及 event_pos，仅投影申报量和即时撤余事件。"""
    if not projection or frame.empty:
        return frame
    quantities = projection['visible_quantities']
    kind = frame.event_leg if prestate else frame.etype
    identity = frame.action_order_id if prestate else frame.order_id
    zero_ids = [oid for oid, qty in quantities.items() if qty == 0]
    remove = ((kind.eq('cancel') & frame.seq.isin(projection['removed_cancel_sequences']))
        | (kind.eq('order') & identity.isin(zero_ids)))
    result = frame.loc[~remove].copy()
    order = result.event_leg.eq('order') if prestate else result.etype.eq('order')
    ids = result.action_order_id if prestate else result.order_id
    selected = order & ids.isin(quantities)
    if 'qty' in result:
        result.loc[selected, 'qty'] = ids.loc[selected].map(quantities).astype('int64')
    result.attrs['szse_observable_projection'] = projection
    return result


def project_observable_post_frame(frame, projection):
    projected = project_observable_frame(frame, projection, prestate=True)
    frame.drop(index=frame.index.difference(projected.index), inplace=True)
    if 'qty' in frame:
        frame.loc[:, 'qty'] = projected.qty
    return frame


def szse_next_level_within_cage(side, opposite_prices, *, tick_units=100):
    """对手最优为基准，2% 与十个最小价位取宽者；整数交叉相乘。"""
    if side not in ('B', 'S') or tick_units <= 0:
        raise ValueError('price cage requires native side and positive tick size')
    if len(opposite_prices) < 2:
        return False
    best, following = (int(value) for value in opposite_prices[:2])
    if min(best, following) <= 0:
        raise ValueError('price cage requires positive native prices')
    if side == 'B':
        return best < following and 100*following <= max(102*best, 100*(best+10*tick_units))
    return following < best and 100*following >= min(98*best, 100*(best-10*tick_units))


@dataclass(frozen=True)
class VisibleTables:
    order: pd.DataFrame
    trade: pd.DataFrame
    cancel: pd.DataFrame
    classifications: pd.DataFrame
    diagnostics: dict
    price_contexts: dict = field(default_factory=dict)
    terminal_price_proofs: dict = field(default_factory=dict)


def szse_initial_processing(order, trade, cancel, *, day, cutoff=None):
    """逐订单汇总初始主动成交；通道序号连续性和存储时间分别保留。"""
    tables = (order, trade, cancel)
    if len(set().union(*(set(f.channel_no) for f in tables))) > 1:
        raise ValueError('one channel is required')
    if len(set().union(*(set(f.code.astype(str)) for f in tables))) != 1:
        raise ValueError('one security is required')
    cutoff = pd.Timestamp(day + ' 09:35:00') if cutoff is None else pd.Timestamp(cutoff)
    start = pd.Timestamp(day)
    if not start < cutoff <= start + pd.Timedelta(days=1):
        raise ValueError('replay cutoff must lie within the source trading date')
    source_times = tuple(datetime_series(f.data_time) for f in tables)
    if any(times.isna().any() or times.lt(start).any() for times in source_times):
        raise ValueError('source date identity differs from replay date')
    if any(times.ge(cutoff).any() for times in source_times):
        raise ValueError('source reaches the exclusive cutoff')
    if order.order_id.duplicated().any():
        raise ValueError('duplicate order identity')
    seq = pd.concat([f.seq for f in tables], ignore_index=True)
    if seq.duplicated().any():
        raise ValueError('duplicate native event sequence')
    orders = (order if order.seq.is_monotonic_increasing else order.sort_values('seq', kind='stable')).reset_index(drop=True)
    index = pd.Index(orders.order_id)
    source_seq = orders.seq.to_numpy(np.int64)
    bid = index.get_indexer(trade.bid_id)
    ask = index.get_indexer(trade.ask_id)
    known = (bid >= 0) & (ask >= 0)
    times = source_times[1]
    from ..sessions import continuous_time_mask
    continuous = continuous_time_mask(times) & times.lt(cutoff)
    valid = known & continuous.to_numpy()
    positions = np.flatnonzero(valid)
    newer_bid = source_seq[bid[positions]] > source_seq[ask[positions]]
    active = np.where(newer_bid, bid[positions], ask[positions])
    trade_sequences = trade.seq.to_numpy(np.int64)
    permutation = np.argsort(trade_sequences[positions], kind='stable')
    positions, active = positions[permutation], active[permutation]
    count = len(orders)
    quantities = np.zeros(count, dtype=np.int64)
    np.add.at(quantities, active, trade.qty.to_numpy(np.int64)[positions])
    messages = np.bincount(active, minlength=count).astype(np.int64, copy=False)
    prices, unique_prices = pd.factorize(trade.price.to_numpy()[positions], sort=False)
    priced = prices >= 0
    width = len(unique_prices) + 1
    levels = np.bincount(np.unique(active[priced] * width + prices[priced]) // width,
        minlength=count).astype(np.int64, copy=False)
    last = np.full(count, -1, dtype=np.int64)
    np.maximum.at(last, active, np.arange(len(active), dtype=np.int64))
    executed = last >= 0
    end_sequences = source_seq.copy()
    end_sequences[executed] = trade_sequences[positions[last[executed]]]
    end_times = pd.Series(pd.NaT, index=orders.index,
        dtype=times.dtype if len(positions) else 'datetime64[ns]')
    end_times.loc[executed] = times.iloc[positions[last[executed]]].to_numpy()
    result = orders.copy()
    result['initial_quantity'] = quantities
    result['initial_levels'] = levels
    result['initial_messages'] = messages
    result['initial_end_seq'] = end_sequences
    result['initial_end_time'] = end_times.fillna(datetime_series(result.data_time))
    result['initial_block_contiguous'] = result.initial_end_seq.sub(result.seq).eq(result.initial_messages)
    labels = {value: (value.decode('ascii') if isinstance(value, bytes) else str(value)).upper()
        for value in result.ord_type.unique()}
    result['ord_type'] = result.ord_type.map(labels)
    result.attrs['trade_messages_with_unknown_order_reference'] = int((~known & continuous.to_numpy()).sum())
    return result


def szse_cancel_adjacency(order, trade, cancel, *, day):
    """返回已知类型对照的分布；不凭该分布拟合撤单原因。"""
    initial = szse_initial_processing(order, trade, cancel, day=day)
    c = cancel.merge(initial[['order_id', 'ord_type', 'qty', 'initial_quantity', 'initial_levels',
        'initial_end_seq', 'initial_end_time', 'initial_block_contiguous']],
        on='order_id', how='left', suffixes=('_cancel', '_order'), validate='many_to_one')
    c = c.loc[pd.to_datetime(c.data_time).ge(day + ' 09:30:00')].copy()
    c['native_gap'] = c.seq - c.initial_end_seq
    c['time_delta_ns'] = (pd.to_datetime(c.data_time) - c.initial_end_time).astype('timedelta64[ns]').astype('int64')
    c['native_adjacent'] = c.native_gap.eq(1)
    c['same_timestamp'] = c.time_delta_ns.eq(0)
    c['adjacent_same_initial_block'] = c.native_adjacent & c.same_timestamp & c.initial_block_contiguous.fillna(False)
    c['full_remainder'] = c.qty_cancel.eq(c.qty_order - c.initial_quantity)

    def distribution(frame):
        gaps = frame.native_gap
        delta = frame.time_delta_ns.to_numpy(np.int64) / 1e6
        return dict(messages=len(frame), orders=int(frame.order_id.nunique()),
            native_adjacent=int(frame.native_adjacent.sum()), same_timestamp=int(frame.same_timestamp.sum()),
            adjacent_same_initial_block=int(frame.adjacent_same_initial_block.sum()),
            adjacent_same_order=int((frame.adjacent_same_initial_block & frame.initial_quantity.eq(0)).sum()),
            adjacent_same_execution_block=int((frame.adjacent_same_initial_block & frame.initial_quantity.gt(0)).sum()),
            adjacent_same_full_remainder=int((frame.adjacent_same_initial_block & frame.full_remainder).sum()),
            full_remainder=int(frame.full_remainder.sum()),
            native_gap_bins={
                'negative_or_zero': int(gaps.le(0).sum()), '1': int(gaps.eq(1).sum()),
                '2': int(gaps.eq(2).sum()), '3_to_10': int(gaps.between(3, 10).sum()),
                '11_to_100': int(gaps.between(11, 100).sum()), 'over_100': int(gaps.gt(100).sum())},
            time_delta_ms_quantiles={str(q): float(np.quantile(delta, q)) for q in (0, .5, .99, 1)} if len(delta) else {})

    first = c.sort_values('seq', kind='stable').drop_duplicates('order_id')
    multi = first.loc[first.ord_type.eq('M') & first.initial_levels.ge(2)]
    limits = c.loc[c.ord_type.eq('L')]
    return dict(code=str(initial.code.iloc[0]) if len(initial) else None,
        orders=len(initial), cancel_messages=len(c),
        unknown_cancel_references=int(c.ord_type.isna().sum()),
        unknown_trade_references=initial.attrs['trade_messages_with_unknown_order_reference'],
        multi_level_M=distribution(multi), L=distribution(limits))


def szse_visible_tables(order, trade, cancel, *, day, ambiguous='automatic', anomalies='raise',
                        capture_price_context=False, cutoff=None, cancel_classification=None,
                        terminal_closure=None, _initial_processing=None, _source_events=None,
                        _accelerated=True):
    """按通道处理块和盘口约束变换，b类与异常的情景开关独立登记。"""
    if ambiguous not in ('automatic', 'manual') or anomalies not in ('raise', 'automatic', 'manual'):
        raise ValueError('explicit automatic/manual scenario or fail-closed anomalies required')
    if cancel_classification not in (None, RULE_SUPPORTED_CANCEL, OBSERVABLE_IMMEDIATE_RESIDUAL):
        raise ValueError('unknown cancel classification contract')
    if terminal_closure not in (None, LIMIT_TERMINAL_CLOSURE):
        raise ValueError('unknown terminal closure contract')
    from ..events import build_event_stream
    from ..orderbook import OrderBook

    summary = (_initial_processing if _initial_processing is not None else
        szse_initial_processing(order, trade, cancel, day=day, cutoff=cutoff))
    if summary.attrs['trade_messages_with_unknown_order_reference']:
        raise ValueError('initial processing has unknown order references')
    if (_accelerated and anomalies == 'automatic' and not capture_price_context
            and cancel_classification in (None, OBSERVABLE_IMMEDIATE_RESIDUAL)):
        from .visible_numeric import numeric_visible_evidence
        native = build_event_stream(order, trade, cancel) if _source_events is None else _source_events
        numeric = numeric_visible_evidence(summary, order, trade, cancel, native,
            terminal_contract=terminal_closure,
            observable_immediate=cancel_classification == OBSERVABLE_IMMEDIATE_RESIDUAL,
            ambiguous_automatic=ambiguous == 'automatic')
        if numeric is not None:
            return _finish_visible_tables(order, trade, cancel, day=day, ambiguous=ambiguous,
                anomalies=anomalies, cancel_classification=cancel_classification,
                terminal_closure=terminal_closure, price_contexts={}, rule_supported_cancels=0,
                **numeric)
    first = {int(row.order_id): row for row in
        cancel.sort_values('seq', kind='stable').drop_duplicates('order_id').itertuples(index=False)}
    last_seq = max(int(f.seq.max()) for f in (order, trade, cancel) if len(f))
    rows = {int(r.order_id): r for r in summary.itertuples(index=False)}
    book = OrderBook(strict=True)
    classifications = {}
    price_contexts = {}
    latest_trade = None
    pending = None
    rule_supported_cancels = 0
    immediate_residual_orders = 0
    immediate_residual_removed_quantity = 0
    terminal_orders = []
    first_execution_prices = (dict(zip(trade.seq, np.rint(trade.price.to_numpy(np.float64)*10000).astype(np.int64)))
        if cancel_classification == RULE_SUPPORTED_CANCEL else {})

    def close_pending():
        nonlocal pending
        if pending is None:
            return
        oid = pending
        evidence = classifications[oid]
        state = book.orders[oid]
        if state.remaining and not evidence['automatic'] and evidence['has_visible_add']:
            price = evidence['resting_price_tick']
            if price <= 0:
                raise ValueError('published residual price unavailable')
            book.apply_order(oid, state.side, price, state.remaining, 'L')
        pending = None

    events = build_event_stream(order, trade, cancel) if _source_events is None else _source_events
    events = events.sort_values('seq', kind='stable')
    for e in events.itertuples(index=False):
        if pending is not None and int(e.seq) > rows[pending].initial_end_seq:
            close_pending()
        if e.evtype == 'order':
            oid = int(e.order_id)
            r = rows[oid]
            kind = r.ord_type
            own = book.best_price(e.side) if kind == 'U' else None
            opposite = 'S' if e.side == 'B' else 'B'
            prices, quantities = book.depth(opposite) if kind == 'M' else ([], [])
            remaining = int(r.qty - r.initial_quantity)
            if remaining < 0:
                raise ValueError('initial executions exceed submitted quantity')
            hit = first.get(oid)
            adjacent = bool(hit is not None and r.initial_block_contiguous
                and int(hit.seq) == int(r.initial_end_seq) + 1
                and pd.Timestamp(hit.data_time) == r.initial_end_time)
            full = bool(hit is not None and int(hit.qty) == remaining)
            label, automatic, uncertain = 'published', False, False
            resting_price = int(e.price_i)
            if kind == 'U':
                resting_price = int(own or 0)
                if own is None:
                    if not r.initial_quantity and adjacent and full:
                        label, automatic = 'Z', True
                        if cancel_classification == OBSERVABLE_IMMEDIATE_RESIDUAL:
                            label = 'immediate_no_residual'
                            immediate_residual_orders += 1
                            immediate_residual_removed_quantity += remaining
                    else:
                        label, uncertain = 'U_missing_own_quote', True
                elif hit is not None:
                    label = 'active_cancel'
            elif kind == 'M':
                resting_price = int(prices[0]) if prices else 0
                if cancel_classification == OBSERVABLE_IMMEDIATE_RESIDUAL and adjacent and full:
                    label, automatic = 'immediate_no_residual', True
                    immediate_residual_orders += 1
                    immediate_residual_removed_quantity += remaining
                elif not r.initial_quantity:
                    if adjacent and full:
                        label, automatic = 'Z', True
                    else:
                        label, uncertain = 'M_zero_fill_unclassified', True
                elif hit is not None:
                    if adjacent:
                        if not full:
                            label, uncertain = 'partial_remainder_exception', True
                        elif r.initial_levels >= 2:
                            label, automatic = 'R_a', True
                        elif len(prices) == 1 and int(r.initial_quantity) == quantities[0]:
                            label = 'R_b'
                            automatic = ambiguous == 'automatic'
                        elif (cancel_classification == RULE_SUPPORTED_CANCEL
                            and len(prices) >= 2 and int(r.initial_quantity) == int(quantities[0])
                            and first_execution_prices.get(int(r.seq)+1) == int(prices[0])
                            and szse_next_level_within_cage(e.side, prices)):
                            label = 'active_cancel'
                            rule_supported_cancels += 1
                        else:
                            label, uncertain = 'R_c', True
                    elif r.initial_levels >= 2:
                        label, uncertain = 'R_d', True
                    else:
                        label = 'active_cancel'
                elif remaining and r.initial_levels >= 2 and int(r.initial_end_seq) != last_seq:
                    label, uncertain = 'M_multilevel_missing_cancel', True
                if remaining and not automatic and resting_price <= 0:
                    label, uncertain = 'M_missing_opposite_quote', True
            elif kind != 'L':
                raise ValueError('unknown source order type')
            elif hit is not None:
                label = 'active_cancel'
            if uncertain:
                if anomalies == 'raise':
                    raise ValueError(f'unclassified cancellation: {label}, order_id={oid}')
                automatic = anomalies == 'automatic'
            # A partially observed matching block cannot publish a residual at
            # the cutoff. Keep only its observed executions and mark quality.
            terminal = bool(r.initial_quantity and remaining and int(r.initial_end_seq) == last_seq and hit is None)
            has_add = bool(remaining > 0 and not automatic and not terminal)
            if not r.initial_quantity and not automatic:
                has_add = True
            classifications[oid] = dict(order_id=oid, label=label, automatic=automatic,
                uncertain=uncertain, ambiguous=label == 'R_b', initial_quantity=int(r.initial_quantity),
                original_quantity=int(r.qty), published_remainder=remaining if has_add else 0,
                visible_quantity=int(r.initial_quantity) + (remaining if has_add else 0),
                has_visible_add=has_add, resting_price_tick=resting_price,
                terminal_incomplete=terminal, removed_cancel_seq=int(hit.seq) if automatic and hit is not None else None)
            if terminal:
                terminal_orders.append(oid)
            if capture_price_context and r.initial_quantity and not has_add:
                opposite_prices, opposite_quantities = book.depth(opposite, 10)
                price_contexts[oid] = dict(side=e.side,
                    opposite_best=int(opposite_prices[0]) // 100 if opposite_prices else None,
                    own_best=int(book.best_price(e.side)) // 100 if book.best_price(e.side) else None,
                    latest_trade=latest_trade, execution_prices=[],
                    episode_complete=not terminal, last_level_exhausted=None, next_opposite_price=None)
            if kind == 'M':
                book.apply_order(oid, e.side, int(e.price_i), e.qty, 'M')
                pending = oid
            elif kind == 'U' and own is None:
                book.apply_order(oid, e.side, 0, e.qty, 'M')
            else:
                book.apply_order(oid, e.side, resting_price, e.qty, 'L')
        elif e.evtype == 'trade':
            book.apply_trade(e.bid_id, e.ask_id, e.qty)
            if capture_price_context:
                active = int(e.bid_id) if rows[int(e.bid_id)].seq > rows[int(e.ask_id)].seq else int(e.ask_id)
                if active in price_contexts:
                    context = price_contexts[active]
                    context['execution_prices'].append(int(e.price_i) // 100)
                    next_price = book.best_price('S' if context['side'] == 'B' else 'B')
                    context['next_opposite_price'] = int(next_price) // 100 if next_price else None
                    context['last_level_exhausted'] = next_price != e.price_i
            latest_trade = int(e.price_i) // 100
        else:
            book.apply_cancel(e.order_id, e.qty)
    close_pending()
    terminal_price_proofs = {}
    if terminal_closure == LIMIT_TERMINAL_CLOSURE:
        for oid in terminal_orders:
            evidence = classifications[oid]
            meta = rows[oid]
            if not evidence['terminal_incomplete'] or meta.ord_type != 'L' or not meta.initial_block_contiguous:
                continue
            opposite = 'S' if meta.side == 'B' else 'B'
            best = book.best_price(opposite)
            limit = int(evidence['resting_price_tick'])
            outside = best is None or (best > limit if meta.side == 'B' else best < limit)
            if limit <= 0 or not outside:
                continue
            remaining = int(meta.qty - meta.initial_quantity)
            evidence.update(terminal_incomplete=False, has_visible_add=True,
                published_remainder=remaining, visible_quantity=int(meta.qty))
            terminal_price_proofs[oid] = dict(contract=LIMIT_TERMINAL_CLOSURE,
                reason='opposite_empty' if best is None else 'opposite_outside_limit')
            if oid in price_contexts:
                price_contexts[oid]['episode_complete'] = True
    records = list(classifications.values())
    evidence = pd.DataFrame([{k: v for k, v in r.items() if k != 'removed_cancel_seq'} for r in records])
    evidence['removed_cancel_seq'] = pd.array([r['removed_cancel_seq'] for r in records], dtype='Int64')
    evidence = evidence.set_index('order_id')
    return _finish_visible_tables(order, trade, cancel, evidence=evidence, day=day,
        ambiguous=ambiguous, anomalies=anomalies, cancel_classification=cancel_classification,
        terminal_closure=terminal_closure, price_contexts=price_contexts,
        terminal_price_proofs=terminal_price_proofs, rule_supported_cancels=rule_supported_cancels,
        immediate_residual_orders=immediate_residual_orders,
        immediate_residual_removed_quantity=immediate_residual_removed_quantity,
        source_live_quantity=sum(int(state.remaining) for state in book.orders.values()))


def _finish_visible_tables(order, trade, cancel, *, evidence, day, ambiguous, anomalies,
        cancel_classification, terminal_closure, price_contexts, terminal_price_proofs,
        rule_supported_cancels, immediate_residual_orders, immediate_residual_removed_quantity,
        source_live_quantity):
    """公共数量账和输出合同同时约束数值分类与逐消息分类。"""
    visible = order.copy()
    values = evidence.reindex(visible.order_id)
    visible['qty'] = values.visible_quantity.to_numpy(np.int64)
    visible['price'] = np.where(values.has_visible_add, values.resting_price_tick / 10000, np.nan)
    visible['ord_type'] = pd.array(np.where(values.has_visible_add, 'L', None), dtype='string')
    visible['visible_has_add'] = values.has_visible_add.to_numpy(bool)
    visible['visible_initial_complete'] = ~values.terminal_incomplete.to_numpy(bool)
    z = set(evidence.index[evidence.visible_quantity.eq(0) & evidence.automatic])
    visible = visible.loc[~visible.order_id.isin(z)].copy()
    if visible.qty.le(0).any():
        raise ValueError('unclassified zero visible quantity cannot enter factor orders')
    removed = set(evidence.removed_cancel_seq.dropna().astype('int64'))
    c = cancel.loc[~cancel.seq.isin(removed)].copy()
    diagnostics = dict(contract=VISIBLE_CONTRACT, ambiguous_policy=ambiguous, anomaly_policy=anomalies,
        counts=evidence.label.value_counts().to_dict(), original_orders=len(order), visible_orders=len(visible),
        original_quantity=int(order.qty.sum()), visible_quantity=int(visible.qty.sum()),
        removed_quantity=int(order.qty.sum()) - int(visible.qty.sum()),
        original_cancel_quantity=int(cancel.qty.sum()), visible_cancel_quantity=int(c.qty.sum()),
        removed_cancel_quantity=int(cancel.loc[cancel.seq.isin(removed), 'qty'].sum()),
        original_cancel_messages=len(cancel), visible_cancel_messages=len(c),
        terminal_incomplete=int(evidence.terminal_incomplete.sum()),
        unknown_price_orders=int(visible.price.isna().sum()), unknown_type_orders=int(visible.ord_type.isna().sum()))
    if cancel_classification == RULE_SUPPORTED_CANCEL:
        diagnostics.update(contract='visible-orders-v3', cancel_classification=cancel_classification,
            rule_supported_investor_cancels=rule_supported_cancels)
    elif cancel_classification == OBSERVABLE_IMMEDIATE_RESIDUAL:
        diagnostics.update(contract='visible-orders-v4', cancel_classification=cancel_classification,
            immediate_residual_orders=immediate_residual_orders,
            immediate_residual_removed_quantity=immediate_residual_removed_quantity)
    if terminal_closure is not None:
        diagnostics.update(terminal_price_closure_contract=terminal_closure,
            terminal_price_closed=len(terminal_price_proofs))
    diagnostics['trade_quantity'] = int(trade.qty.sum())
    diagnostics['source_live_quantity'] = source_live_quantity
    diagnostics['cutoff_unpublished_quantity'] = int((evidence.original_quantity - evidence.initial_quantity)
        .loc[evidence.terminal_incomplete].sum())
    open_ids = cancel.loc[datetime_series(cancel.data_time).ge(day + ' 09:30:00'), 'order_id'].unique()
    diagnostics['cancel_order_counts_open5m'] = evidence.loc[evidence.index.isin(open_ids), 'label'].value_counts().to_dict()
    accounted = int((evidence.original_quantity - evidence.visible_quantity).sum())
    if diagnostics['removed_quantity'] != accounted:
        raise ValueError('visible order quantity conservation failed')
    if diagnostics['original_cancel_quantity'] != diagnostics['visible_cancel_quantity'] + diagnostics['removed_cancel_quantity']:
        raise ValueError('visible cancellation conservation failed')
    filled_legs = 2 * diagnostics['trade_quantity']
    if diagnostics['original_quantity'] != filled_legs + diagnostics['original_cancel_quantity'] + diagnostics['source_live_quantity']:
        raise ValueError('native book quantity conservation failed')
    if diagnostics['visible_quantity'] != filled_legs + diagnostics['visible_cancel_quantity'] + diagnostics['source_live_quantity'] - diagnostics['cutoff_unpublished_quantity']:
        raise ValueError('visible quantity does not equal executions, cancellations and published live remainder')
    if diagnostics['removed_quantity'] != diagnostics['removed_cancel_quantity'] + diagnostics['cutoff_unpublished_quantity']:
        raise ValueError('removed quantity has no automatic-cancel or cutoff explanation')
    for frame in (visible, c):
        frame.attrs['visible_contract'] = VISIBLE_CONTRACT
    return VisibleTables(visible, trade.copy(), c, evidence.reset_index(), diagnostics, price_contexts,
        terminal_price_proofs)
