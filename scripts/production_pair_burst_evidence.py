"""Bounded benchmark observers for canonical burst reductions; no scoring changes."""
from contextlib import contextmanager
import hashlib
import json
import os


def burst_identity(result):
    from algobench.formal_pair_reducers import _signature_label
    rows = {}
    for spec, evidence in result.burst_evidence.items():
        values = [[list(ids), float(score).hex(), int(anchor.value), source]
            for ids, score, anchor, source in evidence]
        rows[_signature_label(spec.signature)] = dict(components=len(values),
            sha256=hashlib.sha256(json.dumps(values, separators=(',', ':')).encode()).hexdigest())
    return rows


@contextmanager
def capture_bursts():
    from algobench.formal_pair_reducers import PairReducerSink, _signature_label, _burst_find_roots
    from algobench.formal_pairing import _prepare_order_columns, _flatten_cancel_columns
    from algobench.formal_exactness import frame_exactness_identity
    import algobench.formal_engine as engine
    import numpy as np
    owner = os.getpid()
    records, axes = {}, {}
    original_finish = PairReducerSink.finish
    original_produce = engine._produce_pair_candidate_source
    def produce(lifecycle, prestate, **kwargs):
        if os.getpid() == owner and not axes:
            orders = _prepare_order_columns(lifecycle)
            cancels = _flatten_cancel_columns(orders)
            axes['positions'] = {(int(orders.order_id[position]), int(sequence)):index
                for index, (position, sequence) in enumerate(zip(cancels.cancel_old_position, cancels.cancel_seq))}
            axes['count'] = len(cancels)
            records['lifecycle'] = frame_exactness_identity(lifecycle)
        return original_produce(lifecycle, prestate, **kwargs)
    def finish(self, *args, **kwargs):
        result = original_finish(self, *args, **kwargs)
        if os.getpid() != owner:
            return result
        if result.burst_evidence:
            records['bursts'] = burst_identity(result)
            boundaries = {}
            for spec, reducer in self.bursts.items():
                if not hasattr(reducer, 'cancel_nodes') or 'positions' not in axes:
                    continue
                node_count=getattr(reducer,'node_count',len(reducer.parent))
                parent=np.asarray(reducer.parent,dtype=np.int64).copy()
                if _burst_find_roots is not None:
                    roots = _burst_find_roots(parent,np.arange(node_count,dtype=np.int64))
                else:
                    roots=np.arange(node_count,dtype=np.int64)
                    for node in range(node_count):
                        while parent[roots[node]]!=roots[node]:roots[node]=parent[roots[node]]
                groups = {}
                for key, node in reducer.cancel_nodes.items():
                    groups.setdefault(int(roots[node]), []).append(axes['positions'][key])
                boundaries[_signature_label(spec.signature)] = {}
                for count in (2, 4, 8, 15):
                    cuts = [axes['count']*i//count for i in range(1, count)]
                    crossed = [sum(min(group) < cut <= max(group) for group in groups.values()) for cut in cuts]
                    boundaries[_signature_label(spec.signature)][str(count)] = dict(
                        components_crossing_any=sum(any(min(group) < cut <= max(group) for cut in cuts) for group in groups.values()),
                        components_crossing_each=crossed)
            records['boundaries'] = boundaries
        return result
    PairReducerSink.finish = finish
    engine._produce_pair_candidate_source = produce
    try:
        yield records
    finally:
        PairReducerSink.finish = original_finish
        engine._produce_pair_candidate_source = original_produce
