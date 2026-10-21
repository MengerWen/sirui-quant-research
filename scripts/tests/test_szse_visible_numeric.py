from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_szse_visible_tables import frames, b_case, rc_case, DAY
from test_szse_replay_book import sweeping_limit
from test_szse_replay_production import market_source
from snapshot.replay.visible import (szse_visible_tables, OBSERVABLE_IMMEDIATE_RESIDUAL,
    LIMIT_TERMINAL_CLOSURE)


@pytest.fixture(autouse=True)
def numeric_path(monkeypatch):
    from snapshot.replay import visible_numeric
    if visible_numeric._scan is None:
        monkeypatch.setattr(visible_numeric, '_scan', visible_numeric._scan_impl)


def terminal_source():
    return frames([(1, 1, 'S', 100, 10., 'L', '09:29:00'),
        (2, 10, 'B', 200, 10., 'L', '09:34:59.900')],
        [(3, 10, 1, 100, 10., 'N', '09:34:59.900')])


@pytest.mark.parametrize('source', [b_case, rc_case, sweeping_limit, market_source, terminal_source,
    lambda: frames([(1, 10, 'B', 200, 0., 'U', '09:30:00')],
        cancels=[(2, 10, 'B', 200, '09:30:00')]),
    lambda: frames([(1, 10, 'B', 200, 0., 'M', '09:30:00')],
        cancels=[(2, 10, 'B', 200, '09:30:00')])])
@pytest.mark.parametrize('wide', [False, True])
@pytest.mark.parametrize('terminal_closure', [None, LIMIT_TERMINAL_CLOSURE])
def test_numeric_classification_matches_complete_visible_contract(source, wide, terminal_closure, monkeypatch):
    raw = source()
    if wide:
        for table in raw:
            for column in ('seq', 'order_id', 'bid_id', 'ask_id'):
                if column in table:
                    table[column] += 2**53
    options = dict(day=DAY, anomalies='automatic',
        cancel_classification=OBSERVABLE_IMMEDIATE_RESIDUAL, terminal_closure=terminal_closure)
    reference = szse_visible_tables(*raw, **options, _accelerated=False)
    from snapshot.replay import visible_numeric
    original = visible_numeric.numeric_visible_evidence
    used = []
    def checked(*args, **kwargs):
        result = original(*args, **kwargs)
        assert result is not None
        used.append(True)
        return result
    monkeypatch.setattr(visible_numeric, 'numeric_visible_evidence', checked)
    actual = szse_visible_tables(*raw, **options)
    assert used
    for name in ('order', 'trade', 'cancel', 'classifications'):
        pd.testing.assert_frame_equal(getattr(actual, name), getattr(reference, name), check_exact=True)
    assert actual.diagnostics == reference.diagnostics
    assert actual.terminal_price_proofs == reference.terminal_price_proofs


@pytest.mark.parametrize('failure', ['unknown_cancel', 'over_cancel', 'over_trade', 'unknown_type', 'zero_M', 'zero_U'])
def test_numeric_classification_preserves_native_failure(failure):
    raw = market_source()
    if failure == 'unknown_cancel':
        raw = (*raw[:2], frames([], cancels=[(9, 999, 'B', 100, '09:30:04')])[2])
    elif failure == 'over_cancel':
        raw = (*raw[:2], frames([], cancels=[(9, 1, 'B', 1000, '09:30:04')])[2])
    elif failure == 'over_trade':raw[1].loc[0, 'qty'] = 1000
    elif failure == 'unknown_type':raw[0].loc[0, 'ord_type'] = 'X'
    else:raw = frames([(1, 10, 'B', 15, 0., failure[-1], '09:30:00')])
    options = dict(day=DAY, anomalies='automatic', cancel_classification=OBSERVABLE_IMMEDIATE_RESIDUAL)
    with pytest.raises((ValueError, KeyError)) as reference:
        szse_visible_tables(*raw, **options, _accelerated=False)
    with pytest.raises(type(reference.value)) as actual:
        szse_visible_tables(*raw, **options)
    assert str(actual.value) == str(reference.value)
