from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench import formal_scorers as scorers


def inputs(count=256):
    events = [dict(qty=position + 1, seq=2**54 + position,
        ts=pd.Timestamp('2026-03-19 09:30') + pd.Timedelta(position, unit='ms'))
        for position in range(count)]
    life = pd.DataFrame(dict(order_id=[1, 2], submit_qty=[1000, 2000],
        submit_ts=[pd.Timestamp('2026-03-19 09:30')]*2, submit_seq=[1, 2],
        trade_events=[events[::2], events[1::2]]))
    return SimpleNamespace(lifecycle=life, pair_stock_context=None)


@pytest.mark.parametrize('count', [0, 127, 128, 257, 1024])
def test_execution_projection_keeps_native_values_bits_order_and_readonly_axes(monkeypatch, count):
    artifacts = inputs(count)
    actual = scorers._execution_speed_projection(artifacts)
    with monkeypatch.context() as patch:
        patch.setattr(scorers, '_native_execution_event_arrays', lambda events: None)
        expected = scorers._execution_speed_projection(artifacts)
    for left, right in zip(actual, expected, strict=True):
        assert left.dtype == right.dtype and not left.flags.writeable
        np.testing.assert_array_equal(left.view(np.uint64) if left.dtype == np.float64 else left,
            right.view(np.uint64) if right.dtype == np.float64 else right)
    assert sum(map(len, artifacts.lifecycle.trade_events)) == count


@pytest.mark.parametrize('field,value', [('qty', None), ('qty', np.nan), ('qty', 'bad'),
    ('qty', True), ('qty', np.int64(10)), ('qty', 2**80), ('seq', '15'), ('seq', 2**80),
    ('ts', pd.NaT), ('ts', 'bad'), ('ts', datetime(2026, 3, 19, 9, 30)),
    ('ts', pd.Timestamp('2026-03-19 09:30', tz='Asia/Shanghai')),
    ('ts', pd.Timestamp('3000-01-01'))])
def test_generic_execution_fields_keep_the_complete_parser_contract(monkeypatch, field, value):
    artifacts = inputs()
    artifacts.lifecycle.trade_events.iloc[0][0][field] = value
    events = tuple(event for row in artifacts.lifecycle.trade_events for event in row)
    assert scorers._native_execution_event_arrays(events) is None
    def evaluate():
        try:
            return scorers._execution_speed_projection(artifacts), None
        except (ValueError, TypeError, OverflowError) as error:
            return None, (type(error), str(error))
    actual, actual_error = evaluate()
    with monkeypatch.context() as patch:
        patch.setattr(scorers, '_native_execution_event_arrays', lambda events: None)
        expected, expected_error = evaluate()
    assert actual_error == expected_error
    if actual_error is None:
        for left, right in zip(actual, expected, strict=True):
            np.testing.assert_array_equal(left.view(np.uint64) if left.dtype == np.float64 else left,
                right.view(np.uint64) if right.dtype == np.float64 else right)
