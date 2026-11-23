"""BBO visitor 描述符与最终图转交；沿用现有事件轴和全局匹配收尾。"""
import ctypes as ct
from contextlib import contextmanager
from contextvars import ContextVar

import numpy as np

from .formal_pair_native import _I, _P, _pointer, current_pair_native_execution
from .formal_pair_native_response import prepare_native_response_profiles


_FROZEN_MATH = ContextVar('frozen_bbo_math', default=(False, False))


@contextmanager
def frozen_bbo_math(*, window_exp=False, action_amplitudes=False):
    token = _FROZEN_MATH.set((window_exp, action_amplitudes))
    try:
        yield
    finally:
        _FROZEN_MATH.reset(token)


class _Spec(ct.Structure):
    _fields_ = [(name, _I) for name in ('signature', 'geometry', 'events', 'own', 'support_only', 'cache_budget')]+[
        (name, ct.c_double) for name in ('wall', 'event_scale', 'power', 'penalty')]+[
        (name, _P) for name in ('timestamps', 'sequences', 'submit_timestamps', 'terminal_timestamps',
            'bid', 'ask', 'delta', 'strength', 'submit_sequences', 'terminal_sequences', 'old_price',
            'changed', 'is_limit', 'profile')]


class _Config(ct.Structure):
    _fields_ = [('count', _I), ('specs', _P)]


class NativeBboBundle:
    def __init__(self, cursor, signatures, specs, collectors, *, window_cache_bytes=None):
        from .formal_response_engine import ResponseActionProfileSignature, PairStockContext
        self._borrowers, self._closed = 0, False
        self.orders, self.cancels = cursor.orders, cursor.cancels
        self.specs, self.collectors = tuple(specs), tuple(collectors)
        if len(self.specs) != len(self.collectors):
            raise ValueError('native BBO specs and collectors differ in length')
        self._keep, self._profiles = [], []
        self.math_loops, self._math_capsules = None, ()
        window_exp, action_amplitudes = _FROZEN_MATH.get()
        if window_exp or action_amplitudes:
            from .formal_pair_native_batch import numpy_math_loops
            loops, self._math_capsules = numpy_math_loops(include_expm1=action_amplitudes)
            self.math_loops = (loops[0] if window_exp else None,
                               loops[0] if action_amplitudes else None,
                               loops[4] if action_amplitudes else None)
        geometry_keys = [(id(c.inputs._lifecycle_source), id(c.inputs._action_prestate), c.own,
            c.params.theta_wall_seconds, c.params.theta_events, c.params.p) for c in self.collectors]
        geometries = tuple(dict.fromkeys(geometry_keys))
        cache_budget = current_pair_native_execution().maximum_workspace_bytes//4//max(len(geometries), 1)
        if window_cache_bytes is not None:
            if type(window_cache_bytes) is not int or not 0 <= window_cache_bytes <= cache_budget:
                raise ValueError('native BBO window cache exceeds its configured workspace share')
            cache_budget = window_cache_bytes

        def keep(values, dtype=np.float64):
            array = np.ascontiguousarray(values, dtype=dtype)
            array.flags.writeable = False
            self._keep.append(array)
            return _pointer(array)

        parameters = []
        for spec, collector, geometry in zip(self.specs, self.collectors, geometry_keys, strict=True):
            if collector._finished is not None or collector.positive_count or collector.rejected_count or collector._accumulator.count:
                raise ValueError('native BBO binding requires a pristine collector')
            inputs, params = collector.inputs, collector.params
            if not isinstance(inputs.pair_context, PairStockContext):
                raise ValueError('native BBO requires the shared pair stock context')
            if np.any(inputs.ts[1:] < inputs.ts[:-1]):
                raise ValueError('native BBO requires an ordered event timestamp axis')
            profile = ResponseActionProfileSignature('replacement_action_profile_v1', params.c_price,
                params.c_quantity_reduction, params.c_queue_improvement, theta_marketability_ticks=params.theta_marketability_ticks)
            profiles, arrays = prepare_native_response_profiles(cursor, inputs.pair_context, (profile,))
            self._profiles.append(profiles)
            self._keep.extend(arrays)
            positions = inputs.orders.index.get_indexer(cursor.orders.order_id)

            def project(name, dtype=np.float64, default=np.nan):
                result = np.full(len(positions), default, dtype=dtype)
                valid = positions >= 0
                result[valid] = inputs.order_projection[name][positions[valid]]
                return keep(result, dtype)

            parameters.append(_Spec(tuple(signatures).index(spec.signature), geometries.index(geometry), len(inputs.ts),
                int(collector.own), int(collector.support_only), cache_budget,
                params.theta_wall_seconds, params.theta_events, params.p, params.lambda42,
                keep(inputs.ts, np.int64), keep(inputs.seq, np.int64), project('submit_ts', np.int64, np.iinfo(np.int64).min),
                project('terminal_ts', np.int64, np.iinfo(np.int64).min), keep(inputs.bid), keep(inputs.ask),
                keep(inputs.delta), keep(inputs.strength), project('submit_seq'), project('terminal_seq'), project('old_price'),
                keep(inputs.bid_changed, np.uint8), project('is_limit', np.uint8, 0), ct.cast(profiles, _P)))
        self._parameters = (_Spec*len(parameters))(*parameters)
        self.config = _Config(len(parameters), ct.cast(self._parameters, _P))

    def retained_bytes(self):
        arrays = {id(a):a for a in self._keep}
        return 0 if self._closed else sum(a.nbytes for a in arrays.values())+ct.sizeof(self._parameters)+sum(
            ct.sizeof(profile) for profile in self._profiles)

    def acquire(self):
        if self._closed:
            raise RuntimeError('native BBO bundle is closed')
        self._borrowers += 1

    def release(self):
        self._borrowers -= 1

    def close(self):
        if self._borrowers:
            raise RuntimeError('native BBO bundle is leased to a reducer')
        self._keep.clear()
        self._profiles.clear()
        self.math_loops, self._math_capsules = None, ()
        self._closed = True
