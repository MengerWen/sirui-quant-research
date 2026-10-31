from types import SimpleNamespace

import numpy as np
import pytest

from algobench.formal_bbo_side_execution import compare_complete_graphs
from algobench.formal_bbo_matching import BboEdgeAccumulator, _rehash_edges
from test_production_pair_shards import _graph_rows, _append


def test_complete_graph_comparison_aligns_keys_and_checks_all_payload_bits():
    left,right = BboEdgeAccumulator(),BboEdgeAccumulator()
    _append(left,_graph_rows())
    right._reserve(left.count)
    order = np.arange(left.count)[::-1]
    right.data[:,:left.count] = left.data[:,order]
    right.scores[:left.count] = left.scores[order]
    right.count,right.source_count = left.count,left.source_count
    _rehash_edges(right.slots,right.data,right.count)
    def collector(graph):
        return SimpleNamespace(_accumulator=graph,best=np.ones((2,3)),positive_count=8,rejected_count=0)
    a,b = collector(left),collector(right)
    assert compare_complete_graphs(a,b)['compared_graph_edges']==left.count
    for column in (6,7,8):
        right.data[column,0] += 1
        with pytest.raises(ValueError): compare_complete_graphs(a,b)
        right.data[column,0] -= 1
    right.scores[0] = np.nextafter(right.scores[0],np.inf)
    with pytest.raises(ValueError): compare_complete_graphs(a,b)
