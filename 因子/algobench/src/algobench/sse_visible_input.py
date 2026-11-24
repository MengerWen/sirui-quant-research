"""公开订单事实替换层；输出不携带原始委托或回放计划。"""
from __future__ import annotations

from time import perf_counter

import numpy as np
import pandas as pd
from .formal_datetime import to_datetime

from .formal_factor_input import FactorInput, FactorInputOptions


PUBLIC_PRESTATE_ATTRIBUTES=frozenset(('szse_post_event_hold','szse_post_state_frame','replay_options','trade_price_source',
    'szse_replay_version','szse_replay_fix_a','szse_replay_fix_c',
    'event_prestate_schema_version','source_event_order_proven','window',
    'factor_window_id','factor_window_spec_hash','top_n','trade_lookback_ms',
    'fifo_queue_schema_version','order_event_semantics',
    'original_submissions_established','legal_unrested_trade_legs'))


def public_price_level_quantities(events, facts, rows, *, observation=None):
    """仅用公开挂出、成交和撤单的整数增量，查询动作前的同侧价位量。"""
    from .formal_array_native import current_array_native_execution
    execution = current_array_native_execution()
    if observation is not None:
        observation['backend'] = 'reference'
    if execution.enabled and execution.public_level_manifest:
        from .sse_public_levels_native import load_public_levels
        result = load_public_levels(execution.public_level_manifest).before(events, facts, rows)
        if result is not None:
            if observation is not None:
                observation['backend'] = 'native'
            return result
    resting = facts.loc[facts.has_add].copy()
    additions = resting[['side','display_price','initial_end_seq']].rename(
        columns={'display_price':'price','initial_end_seq':'seq'})
    additions['delta'] = (resting.quantity-resting.initial_quantity).to_numpy(np.int64)
    deltas = [additions]
    for kind, key in (('trade','bid_id'),('trade','ask_id'),('cancel','order_id')):
        part = events.loc[events.etype.eq(kind)]
        if part.empty:
            continue
        part = part.loc[part[key].isin(resting.index)]
        # 初始主动成交时尚未挂出，挂出余量只在最后初始成交之后加入。
        part = part.loc[part.seq.gt(part[key].map(resting.initial_end_seq))]
        deltas.append(pd.DataFrame(dict(seq=part.seq.to_numpy(np.int64),
            side=part[key].map(resting.side).to_numpy(),
            price=part[key].map(resting.display_price).to_numpy(float),
            delta=-part.qty.to_numpy(np.int64))))
    changes = pd.concat(deltas,ignore_index=True)
    result = np.zeros(len(rows),np.int64)
    if changes.empty or rows.empty:
        return result
    changes['seq'] = changes.seq.astype(np.int64)
    changes['price'] = changes.price.astype(float)
    changes = changes.groupby(['side','price','seq'],as_index=False,sort=True).delta.sum()
    changes['level_qty'] = changes.groupby(['side','price'],sort=False).delta.cumsum()
    if (changes.level_qty < 0).any():
        raise ValueError('public price-level quantity became negative')
    query = pd.DataFrame(dict(seq=rows.seq.to_numpy(np.int64),
        side=rows.action_side.to_numpy(),price=rows.price_tick.to_numpy(float),
        position=np.arange(len(rows))))
    query = query.loc[query.side.isin(('B','S')) & query.price.gt(0)]
    if not query.empty:
        selected = pd.merge_asof(query.sort_values('seq',kind='stable'),
            changes.sort_values('seq',kind='stable'),on='seq',by=['side','price'],
            direction='backward',allow_exact_matches=False)
        result[selected.position.to_numpy(np.int64)] = selected.level_qty.fillna(0).to_numpy(np.int64)
    return result


def substitute_public_input(events, replay, facts, *, variant, public_definition='v5', take_ownership=False,
                            level_observation=None):
    """投影公开定义；take_ownership 仅用于调用方独占且不再复用的表。"""
    def select(frame, mask):
        return frame if take_ownership and mask.all() else frame.loc[mask].copy()

    def reset(frame):
        if take_ownership and frame.index.equals(pd.RangeIndex(len(frame))):
            return frame
        return frame.reset_index(drop=True)

    options = FactorInputOptions(public_order_behavior=True, response_variant=variant,
        union_a=True, trade_price_concentration=True, public_definition=public_definition)
    ids = pd.Index(facts.index)
    prices = pd.Series(np.where(facts.has_add, facts.display_price, facts.execution_price), index=ids)
    if not np.isfinite(prices.to_numpy(float)).all() or (prices <= 0).any():
        raise ValueError('public orders require a positive visible price')
    lifecycle = select(replay.lifecycle, replay.lifecycle.order_id.isin(ids))
    aligned = facts.reindex(lifecycle.order_id)
    lifecycle['visible_has_add'] = aligned.has_add.to_numpy(bool)
    lifecycle['visible_initial_quantity'] = aligned.initial_quantity.to_numpy(np.int64)
    lifecycle['ord_type'] = 'L'
    if 'amount_reference_reason_pre' in lifecycle:
        lifecycle['amount_reference_reason_pre'] = 'submit_price'
    lifecycle_prices = lifecycle.order_id.map(prices).to_numpy(float)
    for name in ('submit_price_tick','effective_price_tick_pre','amount_reference_price_tick_pre'):
        if name in lifecycle:
            lifecycle[name] = lifecycle_prices
    lifecycle['submit_qty'] = aligned.quantity.to_numpy(np.int64)
    lifecycle['submit_ts'] = to_datetime(aligned.first_time.to_numpy())
    lifecycle['fill_ratio'] = lifecycle.traded_qty/lifecycle.submit_qty
    lifecycle['cancel_ratio'] = lifecycle.cancelled_qty/lifecycle.submit_qty

    prestate = replay.event_prestate if take_ownership else replay.event_prestate.copy()
    known = prestate.action_order_id.isin(ids)
    order = prestate.event_leg.eq('order')
    known_orders = known & order
    trade = prestate.event_leg.astype(str).str.startswith('trade')
    prestate['visible_has_add'] = prestate.action_order_id.map(facts.has_add).fillna(True).to_numpy(bool)
    prestate['visible_initial_quantity'] = prestate.action_order_id.map(facts.initial_quantity).fillna(0).to_numpy(np.int64)
    prestate['visible_side_sign'] = np.where(prestate.action_order_id.map(facts.side).eq('B'),1.,-1.)
    initial_orders = known_orders & prestate.visible_initial_quantity.gt(0)
    ends = prestate.loc[initial_orders,'action_order_id'].map(facts.initial_end_seq).to_numpy(np.int64)
    positions = np.searchsorted(prestate.seq.to_numpy(np.int64), ends, side='right')
    valid = positions < len(prestate)
    targets = np.flatnonzero(initial_orders)[valid]
    for name in ('best_bid_tick_pre','best_ask_tick_pre'):
        prestate['visible_display_'+name] = prestate[name].to_numpy(copy=True)
        prestate.iloc[targets,prestate.columns.get_loc('visible_display_'+name)] = prestate[name].to_numpy()[positions[valid]]
    prestate['ord_type'] = 'L'
    if 'amount_reference_reason_pre' in prestate:
        prestate.loc[known_orders, 'amount_reference_reason_pre'] = 'submit_price'
    prestate_prices = prestate.action_order_id.map(prices)
    for name in ('price_tick','effective_price_tick_pre','amount_reference_price_tick_pre'):
        if name in prestate:
            prestate[name] = prestate[name].astype(float)
            selected = known & ~trade if name == 'price_tick' else known
            prestate.loc[selected,name] = prestate_prices[selected].to_numpy(float)
    prestate.loc[known_orders,'qty'] = prestate.loc[known_orders,'action_order_id'].map(facts.quantity).to_numpy()
    prestate.loc[known_orders,'ts'] = to_datetime(prestate.loc[known_orders,'action_order_id'].map(facts.first_time)).to_numpy()
    prestate.loc[initial_orders,'qty_ahead_pre'] = 0.
    if 'trade_price_tick' in prestate:
        prestate.loc[trade,'price_tick'] = prestate.loc[trade,'trade_price_tick']

    canonical = events if take_ownership else events.copy()
    selected = canonical.etype.eq('order') & canonical.order_id.isin(ids)
    canonical['ord_type'] = 'L'
    canonical['price_tick'] = canonical.price_tick.astype(float)
    canonical.loc[selected,'price_tick'] = canonical.loc[selected,'order_id'].map(prices).to_numpy(float)
    canonical.loc[selected,'qty'] = canonical.loc[selected,'order_id'].map(facts.quantity).to_numpy()
    canonical.loc[selected,'ts'] = to_datetime(canonical.loc[selected,'order_id'].map(facts.first_time)).to_numpy()
    removed = set(facts.removed_cancel_seq.dropna().astype(int))
    removed.update(facts.attrs.get('removed_cancel_sequences', ()))
    canonical = select(canonical, (~canonical.etype.eq('order') | canonical.order_id.isin(ids))
        & ~(canonical.etype.eq('cancel') & canonical.seq.isin(removed)))
    prestate = select(prestate, (~order | known)
        & ~(prestate.event_leg.eq('cancel') & prestate.seq.isin(removed)))
    if 'price_level_qty_pre' in prestate:
        level_started = perf_counter() if level_observation is not None else None
        prestate['price_level_qty_pre'] = public_price_level_quantities(canonical,facts,prestate,
            observation=level_observation)
        if level_observation is not None:
            level_observation['wall_seconds'] = perf_counter()-level_started
    for frame in (canonical, lifecycle, prestate):
        for name in tuple(frame.columns):
            if name.startswith(('original_','raw_','native_','source_ord_type','source_price')):
                frame.drop(columns=name, inplace=True)
    canonical.attrs = {}
    lifecycle.attrs = {}
    holder = prestate.attrs.get('szse_post_state_frame')
    if holder is not None:
        post = holder.frame if take_ownership else holder.frame.copy()
        post.attrs = {}
        known_post = post.action_order_id.isin(ids)
        if 'ord_type' in post:
            post['ord_type'] = 'L'
        for name in ('price_tick','effective_price_tick_pre','amount_reference_price_tick_pre'):
            if name in post:
                post[name] = post[name].astype(float)
                selected = known_post.copy()
                if name == 'price_tick':
                    selected &= ~post.event_leg.astype(str).str.startswith('trade')
                post.loc[selected,name] = post.loc[selected,'action_order_id'].map(prices).to_numpy(float)
        order_post = post.event_leg.eq('order')
        if 'price_tick' in post:
            trade_post = post.event_leg.astype(str).str.startswith('trade')
            trade_prices = canonical.loc[canonical.etype.eq('trade')].set_index('seq').price_tick
            post.loc[trade_post,'price_tick'] = post.loc[trade_post,'seq'].map(trade_prices).to_numpy(float)
        if 'qty_ahead_pre' in post:
            initial_post = post.action_order_id.map(facts.initial_quantity).fillna(0).gt(0)
            post.loc[known_post & order_post & initial_post,'qty_ahead_pre'] = 0.
        if 'amount_reference_reason_pre' in post:
            post.loc[known_post & order_post, 'amount_reference_reason_pre'] = 'submit_price'
        if 'qty' in post:
            post.loc[known_post & order_post,'qty'] = post.loc[known_post & order_post,'action_order_id'].map(facts.quantity).to_numpy()
        post.loc[known_post & order_post,'ts'] = to_datetime(post.loc[known_post & order_post,'action_order_id'].map(facts.first_time)).to_numpy()
        post = select(post, (~order_post | known_post)
            & ~(post.event_leg.eq('cancel') & post.seq.isin(removed)))
        if 'price_level_qty_pre' in post:
            keys = ['seq','event_leg','action_order_id']
            levels = prestate.set_index(keys).price_level_qty_pre
            post['price_level_qty_pre'] = levels.reindex(pd.MultiIndex.from_frame(post[keys])).to_numpy(np.int64)
        post = reset(post)
        prestate.attrs['szse_post_state_frame'] = type(holder)(post)
    prestate.attrs = {k:v for k,v in prestate.attrs.items()
        if k in PUBLIC_PRESTATE_ATTRIBUTES}
    result = FactorInput(reset(canonical), reset(lifecycle), reset(prestate), options)
    assert_public_input(result, facts)
    return result


def assert_public_input(value, facts):
    prices = pd.Series(np.where(facts.has_add,facts.display_price,facts.execution_price),index=facts.index)
    for frame, identity, mask, price_columns in (
        (value.lifecycle,'order_id',np.ones(len(value.lifecycle),bool),('submit_price_tick','effective_price_tick_pre','amount_reference_price_tick_pre')),
        (value.event_prestate,'action_order_id',value.event_prestate.event_leg.eq('order'),('price_tick','effective_price_tick_pre','amount_reference_price_tick_pre')),
        (value.events,'order_id',value.events.etype.eq('order'),('price_tick',))):
        known = frame[identity].isin(facts.index)
        if 'ord_type' in frame and not frame.loc[known,'ord_type'].eq('L').all():
            raise ValueError('factor input contains a nonpublic order type')
        present=tuple(name for name in price_columns if name in frame)
        if present:
            selected=known & mask
            expected=frame.loc[selected,identity].map(prices).to_numpy(float)
            for name in present:
                if not np.array_equal(frame.loc[selected,name].to_numpy(float),expected,equal_nan=True):
                    raise ValueError('factor input contains a nonpublic order price: '+name)
        if any(c.startswith(('original_','raw_','native_')) for c in frame):
            raise ValueError('factor input retains a hidden-field alias')


def summarize_public_input(value, facts, *, clock=None):
    """核对公开事实到生命周期的交付，原表及因子数值保持不变。"""
    life = value.lifecycle
    if not value.options.public_order_behavior:
        raise ValueError('input handoff requires the public behavior contract')
    if facts.index.has_duplicates or not life.order_id.isin(facts.index).all():
        raise ValueError('input handoff order identities differ from public facts')
    aligned = facts.loc[:,['quantity','first_time','complete','has_add','initial_quantity']].reindex(life.order_id)
    quantity_columns = ('submit_qty', 'traded_qty', 'cancelled_qty', 'live_qty')
    quantities = {}
    for name in quantity_columns:
        values = pd.to_numeric(life[name], errors='raise').to_numpy(float)
        if not np.isfinite(values).all() or (values < 0).any() or (values != np.floor(values)).any():
            raise ValueError('input handoff requires nonnegative integer quantities: '+name)
        quantities[name] = values.astype(np.int64)
    if not np.array_equal(quantities['submit_qty'], aligned.quantity.to_numpy(np.int64)):
        raise ValueError('input handoff quantity differs from public facts')
    accounted = quantities['traded_qty'] + quantities['cancelled_qty'] + quantities['live_qty']
    if not np.array_equal(quantities['submit_qty'], accounted):
        raise ValueError('input handoff lifecycle quantity conservation failed')
    if not np.array_equal(to_datetime(life.submit_ts).to_numpy('datetime64[ns]'),
                          to_datetime(aligned.first_time).to_numpy('datetime64[ns]')):
        raise ValueError('input handoff time differs from the first public message')
    complete = aligned.complete.fillna(False).to_numpy(bool)
    if not complete.all():
        raise ValueError('input handoff contains an unclosed initial episode')
    displayed = aligned.has_add.to_numpy(bool)
    initial = aligned.initial_quantity.to_numpy(np.int64)
    if (initial < 0).any() or (initial > quantities['submit_qty']).any():
        raise ValueError('input handoff initial execution quantity is invalid')
    if not np.array_equal(life.visible_has_add.to_numpy(bool), displayed):
        raise ValueError('input handoff display qualification differs from public facts')
    if not np.array_equal(life.visible_initial_quantity.to_numpy(np.int64), initial):
        raise ValueError('input handoff initial execution differs from public facts')
    incomplete = value.event_prestate.get('pre_state_complete_pre', pd.Series(dtype=bool))
    counts = dict(context_orders=len(facts), window_orders=len(life),
        displayed_orders=int(displayed.sum()), pure_execution_orders=int((~displayed).sum()),
        execution_with_residual_orders=int((displayed & (initial > 0)).sum()),
        resting_only_orders=int((displayed & (initial == 0)).sum()),
        unclosed_window_orders=int((~complete).sum()),
        prestate_marked_incomplete_rows=int((~incomplete.fillna(False).astype(bool)).sum()),
        visible_quantity=int(quantities['submit_qty'].sum()),
        executed_quantity=int(quantities['traded_qty'].sum()),
        cancelled_quantity=int(quantities['cancelled_qty'].sum()),
        remaining_quantity=int(quantities['live_qty'].sum()))
    return dict(schema_version='sse-public-input-handoff-v1', input_qualified=True,
        input_status='ready' if len(life) else 'empty_window',
        public_definition=value.options.public_definition,
        response_variant=value.options.response_variant, parameter_validation='not_performed',
        roles=dict(price='published_display_or_execution_proxy',
            original_price='not_asserted', order_type='synthetic_limit_not_original_type',
            quantity='initial_execution_plus_published_residual',
            time='first_public_message_not_original_submission',
            queue='public_fifo_reference',
            zero='interpret_with_branch_qualification_not_as_missing_data'),
        counts=counts, clock=clock)
