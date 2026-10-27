"""候选 visitor 的响应描述符；借用现行 evaluator 的逐股强度和 RMQ。"""
import ctypes as ct

import numpy as np

from .formal_pair_native import (_I, _P, _pointer, NativeResponseIndex, current_pair_native_execution)


class _Profile(ct.Structure):
    _fields_ = [(name, ct.c_double) for name in ('price', 'quantity', 'queue', 'marketability', 'raw_tick')]+[
        ('public_mode', _I)]+[(name, _P) for name in ('cancel_ahead', 'new_ahead', 'cancel_quantity',
            'new_quantity', 'old_price', 'side_sign', 'opponent', 'pure', 'cancel_valid', 'new_valid')]


class _Group(ct.Structure):
    _fields_ = [('index', _P)]+[(name, _I) for name in ('signature', 'profile', 'rules', 'no_shock')]+[
        ('descriptors', _P)]


class _Config(ct.Structure):
    _fields_ = [('profiles', _I), ('groups', _I), ('profile', _P), ('spec', _P)]


def prepare_native_response_profiles(cursor, context, profiles):
    from .formal_factor_input import lookup_column
    keep_arrays = []
    def keep(values, dtype=np.float64):
        array = np.ascontiguousarray(values, dtype=dtype)
        array.flags.writeable = False
        keep_arrays.append(array)
        return _pointer(array)

    orders, cancels = cursor.orders, cursor.cancels
    old_ids = orders.order_id[cancels.cancel_old_position]
    cancel = context.cancel_prestate.positions(old_ids, cancels.cancel_seq)
    new = context.order_prestate.positions(orders.order_id)
    old_life = context.lifecycle.positions(old_ids)
    new_life = context.lifecycle.positions(orders.order_id)
    old_ahead = keep(lookup_column(context.cancel_prestate, 'qty_ahead_pre', cancel))
    new_ahead = keep(lookup_column(context.order_prestate, 'qty_ahead_pre', new))
    cancel_quantity = keep(lookup_column(context.cancel_prestate, 'qty', cancel))
    new_quantity = keep(lookup_column(context.lifecycle, 'submit_qty', new_life))
    old_price = keep(lookup_column(context.lifecycle, 'submit_price_tick', old_life))
    side_values = lookup_column(context.order_prestate, 'visible_side_sign', new)
    side = keep(side_values)
    bid = lookup_column(context.order_prestate, 'best_bid_tick_pre', new)
    ask = lookup_column(context.order_prestate, 'best_ask_tick_pre', new)
    opponent = keep(np.where(side_values > 0, ask, bid))
    pure_values = ~(lookup_column(context.order_prestate, 'visible_has_add', new, default=1.) > 0)
    pure = keep(pure_values, np.uint8)
    cancel_valid = keep((cancel >= 0) & (old_life >= 0), np.uint8)
    new_valid = keep(new_life >= 0, np.uint8)
    options = context.input_options
    public_mode = 0
    if options is not None and options.public_order_behavior:
        public_mode = (1 if options.public_definition == 'v3' else 3)+(options.response_variant == 'act')
    quote = context.quote_tick_metadata
    tick = float(quote.raw_units_per_tick) if quote is not None else np.nan
    parameters = []
    for profile in profiles:
        marketability = profile.theta_marketability_ticks
        if public_mode in (2, 4) and np.any(pure_values) and (
                not np.isfinite(tick) or tick <= 0 or marketability is None
                or not np.isfinite(marketability) or marketability <= 0):
            raise ValueError('public act native response requires verified tick and marketability scale')
        parameters.append(_Profile(profile.c_price, profile.c_quantity_reduction, profile.c_queue_improvement,
            1. if marketability is None else marketability, tick, public_mode, old_ahead, new_ahead,
            cancel_quantity, new_quantity, old_price, side, opponent, pure, cancel_valid, new_valid))
    return (_Profile*len(parameters))(*parameters), keep_arrays


class NativeResponseBundle:
    def __init__(self, cursor, signatures, evaluator):
        from .formal_response_engine import RESPONSE_EVALUATOR_IMPACT
        self._borrowers, self._closed = 0, False
        self._keep, self._indices = [], {}
        self.groups = tuple(g for g in evaluator.compute_groups if g.evaluator == RESPONSE_EVALUATOR_IMPACT)
        self.source_labels = evaluator.source_labels
        context, response = evaluator.context, evaluator.context.response
        self.orders, self.cancels = cursor.orders, cursor.cancels
        profiles = tuple(dict.fromkeys(g.action_profile_signature for g in self.groups))
        kernels = tuple(dict.fromkeys(g.kernel_signature for g in self.groups))
        settings = current_pair_native_execution()
        cache_budget = min(settings.maximum_workspace_bytes//4, 64*1024**2)//max(len(kernels), 1)
        for kernel in kernels:
            weighted = evaluator._time_weighted_event_values.get(kernel)
            sparse = evaluator._time_weighted_block_sparse_argmax.get(kernel)
            if sparse is None or weighted is None or np.any(response.shock_timestamps.view(np.int64)%1000 != 0):
                weighted = sparse = None
            self._indices[kernel] = NativeResponseIndex(response, kernel, weighted, sparse, cache_budget=cache_budget)

        self._profiles, arrays = prepare_native_response_profiles(cursor, context, profiles)
        self._keep.extend(arrays)

        def keep(values, dtype):
            array = np.ascontiguousarray(values, dtype=dtype)
            self._keep.append(array)
            return _pointer(array)

        positions = {signature.cache_key:i for i, signature in enumerate(signatures)}
        groups, modes = [], {'aggressive':0, 'retreat':1, 'queue':2}
        for group in self.groups:
            descriptors = np.asarray([(evaluator._index_rule_positions[rule.strength_column], modes[rule.action_mode],
                evaluator._source_codes[rule.response_kind]) for rule in group.rule_specs], np.int64).reshape(-1, 3)
            groups.append(_Group(self._indices[group.kernel_signature]._handle, positions[group.pair_score_signature],
                profiles.index(group.action_profile_signature), len(descriptors), evaluator._source_codes['no_shock'],
                keep(descriptors, np.int64)))
        self._groups = (_Group*len(groups))(*groups)
        self.config = _Config(len(self._profiles), len(groups), ct.cast(self._profiles, _P), ct.cast(self._groups, _P))

    def retained_bytes(self):
        return 0 if self._closed else sum(a.nbytes for a in self._keep)+ct.sizeof(self._profiles)+ct.sizeof(self._groups)+sum(
            index.retained_bytes() for index in self._indices.values())

    def acquire(self):
        if self._closed or any(not index._release.alive for index in self._indices.values()):
            raise RuntimeError('native response bundle is closed')
        self._borrowers += 1
        for index in self._indices.values():
            index._borrowers += 1

    def release(self):
        self._borrowers -= 1
        for index in self._indices.values():
            index._borrowers -= 1

    def close(self):
        if self._borrowers:
            raise RuntimeError('native response bundle is leased to a reducer')
        for index in self._indices.values():
            index.close()
        self._keep.clear()
        self._closed = True
