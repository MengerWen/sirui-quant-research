from types import SimpleNamespace

import numpy as np
import pytest

from algobench.formal_response_engine import ResponseBatchEvaluator


@pytest.mark.parametrize('count', [0, 1, 17, 32775, 50000])
@pytest.mark.parametrize('pattern', ['empty', 'sparse', 'two', 'long_segment'])
def test_trigger_reverse_index_preserves_exact_exclusions_and_insertion_order(count, pattern):
    triggers = [[] for _ in range(count)]
    if pattern == 'sparse':
        for position in range(0, count, 11):
            triggers[position] = [position % 17 + 2**54]
    elif pattern == 'two':
        for position in range(count):
            triggers[position] = [position % 17 + 2**54, -(position % 7 + 1)]
    elif pattern == 'long_segment' and count:
        triggers[count // 2] = [2**63 - 1, 2**54 + 3, 2**63 - 1] * 10927
    expected = {}
    for position, orders in enumerate(triggers):
        for order_id in orders:
            expected.setdefault(order_id, set()).add(position)
    offsets = np.r_[np.int64(0), np.cumsum([len(orders) for orders in triggers], dtype=np.int64)]
    ids = np.asarray([order_id for orders in triggers for order_id in orders], dtype=np.int64)
    offsets.setflags(write=False)
    ids.setflags(write=False)
    original_offsets, original_ids = offsets.copy(), ids.copy()
    fixture = SimpleNamespace(context=SimpleNamespace(response=SimpleNamespace(
        event_count=count, trigger_offsets=offsets, trigger_order_ids=ids)))
    actual = ResponseBatchEvaluator._build_trigger_event_positions_by_order(fixture)
    assert actual == expected
    assert list(actual) == list(expected)
    assert all(type(order_id) is int and all(type(position) is int for position in positions)
        for order_id, positions in actual.items())
    np.testing.assert_array_equal(offsets, original_offsets)
    np.testing.assert_array_equal(ids, original_ids)
