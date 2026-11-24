"""原生回放与因子引擎之间的显式输入合同。"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    from .formal_pair_stream import ReplayedPairChildren


@dataclass(frozen=True)
class FactorInputOptions:
    public_order_behavior: bool = False
    response_variant: str = 'native'
    union_a: bool = False
    trade_price_concentration: bool = False
    public_definition: str = 'v5'

    def __post_init__(self):
        if self.public_definition not in ('v3', 'v4', 'v5'):
            raise ValueError('unknown public definition')
        if self.response_variant not in ('native', 'px', 'act'):
            raise ValueError('unknown response variant')
        if self.response_variant != 'native' and not self.public_order_behavior:
            raise ValueError('public response requires public order behavior')


DEFAULT_FACTOR_INPUT_OPTIONS = FactorInputOptions()


@dataclass(frozen=True)
class FactorInput:
    events: pd.DataFrame
    lifecycle: pd.DataFrame
    event_prestate: pd.DataFrame
    options: FactorInputOptions = DEFAULT_FACTOR_INPUT_OPTIONS
    _pair_children: ReplayedPairChildren | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if self.lifecycle.order_id.duplicated().any():
            raise ValueError('factor input lifecycle identity must be unique')
        if not isinstance(self.options, FactorInputOptions):
            raise TypeError('factor input requires explicit options')


def parameters_for_input(params, base_logic, options):
    if not options.public_order_behavior:
        return params
    displayed = base_logic in ('same_level_refresh', 'bbo_following_run', 'iceberg_like_replenishment')
    displayed |= base_logic == 'queue_priority_component' and params.registered_logic == 'priorityworse'
    displayed |= base_logic == 'best_quote_response' and 'targetrepair' in params.registered_logic
    if options.public_definition == 'v4':
        displayed = base_logic == 'queue_priority_component' and params.registered_logic == 'priorityworse'
    elif options.public_definition == 'v5':
        displayed = False
    return replace(params, display_only=displayed)


def lookup_column(lookup, name, positions, *, default=np.nan):
    positions = np.asarray(positions, dtype=np.int64)
    result = np.full(len(positions), default, dtype=float)
    source = lookup.columns.get(name)
    if source is not None:
        valid = positions >= 0
        result[valid] = np.asarray(source)[positions[valid]]
    return result


def public_response_profiles(context, signature, *, cancel_ids, cancel_sequences,
        replacement_ids, cancel_remaining, profiles):
    """先定义动作，再让生产剪枝使用同一动作上界。"""
    if not context.input_options.public_order_behavior:
        return profiles
    positions = context.order_prestate.positions(replacement_ids)
    displayed = lookup_column(context.order_prestate, 'visible_has_add', positions, default=1.) > 0
    pure = ~displayed
    if not pure.any():
        return profiles
    aggressive, retreat, queue = (value.copy() for value in profiles)
    remaining = np.asarray(cancel_remaining, dtype=float)
    if context.input_options.public_definition != 'v3':
        from .formal_response_engine import response_retreat_profile_array
        new_positions = context.lifecycle.positions(np.asarray(replacement_ids)[pure])
        qv = lookup_column(context.lifecycle, 'submit_qty', new_positions)
        retreat[pure] = response_retreat_profile_array(
            directed_price_change=np.zeros(np.count_nonzero(pure)),
            cancel_remaining_before=remaining[pure], replacement_submit_qty=qv,
            c_price=signature.c_price, c_quantity_reduction=signature.c_quantity_reduction)
    else:
        cancel_positions = context.cancel_prestate.positions(np.asarray(cancel_ids)[pure],np.asarray(cancel_sequences)[pure])
        quantity = lookup_column(context.cancel_prestate, 'qty', cancel_positions)
        selected_remaining=remaining[pure]
        retreat[pure] = np.clip(np.divide(quantity, selected_remaining,
            out=np.zeros(len(quantity)), where=selected_remaining > 0), 0., 1.)
    if context.input_options.response_variant == 'act':
        old_positions = context.lifecycle.positions(np.asarray(cancel_ids)[pure])
        old_price = lookup_column(context.lifecycle, 'submit_price_tick', old_positions)
        side = lookup_column(context.order_prestate, 'visible_side_sign', positions[pure])
        bid = lookup_column(context.order_prestate, 'best_bid_tick_pre', positions[pure])
        ask = lookup_column(context.order_prestate, 'best_ask_tick_pre', positions[pure])
        opponent = np.where(side > 0, ask, bid)
        gap = np.maximum(side*(opponent-old_price), 0.)
        quote = getattr(context, 'quote_tick_metadata', None)
        tick = float(quote.raw_units_per_tick) if quote is not None else np.nan
        if not np.isfinite(tick) or tick <= 0:
            raise ValueError('public act response requires verified quote tick metadata')
        active = np.clip(1.-np.exp(-gap/(tick*signature.theta_marketability_ticks)),0.,1.)
        aggressive[pure] = active
    return aggressive, retreat, queue


def display_marketability(lifecycle, prestates, theta, tick, *, options):
    aligned = prestates.reindex(lifecycle.order_id)
    buy = lifecycle.side.eq('B').to_numpy()
    prefix = 'visible_display_' if options.public_definition == 'v3' else ''
    opponent = np.where(buy,
        aligned[prefix+'best_ask_tick_pre'].to_numpy(float),
        aligned[prefix+'best_bid_tick_pre'].to_numpy(float))
    gap = np.where(buy,1.,-1.)*(opponent-lifecycle.submit_price_tick.to_numpy(float))
    result = np.where(lifecycle.visible_has_add.to_numpy(bool),
                      np.exp(-np.maximum(gap,0.)/(theta*tick)), 1.)
    if options.public_definition != 'v3':
        result[lifecycle.visible_initial_quantity.to_numpy(np.int64) > 0] = 1.
    return result


def public_escalation_scores(artifact, lifecycle, marketability, params, *, options):
    from .formal_primitives import sat
    edges = artifact.edges
    positions_by_chain = edges.groupby('chain_id', sort=False).indices
    if positions_by_chain:
        directed = pd.to_numeric(edges.directed_price_change_ticks, errors='coerce').to_numpy(float)
        eligible = np.isfinite(directed)
        if options.public_definition == 'v3':
            displayed = lifecycle.set_index('order_id').visible_has_add
            eligible &= displayed.reindex(edges.cancel_order_id).to_numpy(bool)
            eligible &= displayed.reindex(edges.replacement_order_id).to_numpy(bool)
    scores = {}
    for chain in artifact.chains.itertuples(index=False):
        positions = positions_by_chain.get(chain.chain_id)
        price_strength = 0.
        if positions is not None:
            selected = directed[positions[eligible[positions]]]
            nonzero = selected[selected != 0.]
            consistency = abs(float(np.sign(nonzero).sum()))/len(nonzero) if len(nonzero) else 0.
            price_strength = consistency*sat(float(np.maximum(selected,0.).sum()),c=params.c_price)
        changes = np.diff(np.array([marketability.get(int(oid),np.nan) for oid in chain.order_ids],float))
        active_strength = 0.
        if np.isfinite(changes).all() and len(changes):
            positive, absolute = float(np.maximum(changes,0.).sum()),float(np.abs(changes).sum())
            active_strength = (positive/absolute if absolute else 0.)*sat(positive,c=params.c_marketability_gain)
        scores[str(chain.chain_id)] = (float(chain.edge_quality_mean)
            *sat(max(int(chain.node_count)-1,0),c=params.theta_chain_length)
            *float(chain.quantity_conservation)*max(price_strength,active_strength))
    return scores
