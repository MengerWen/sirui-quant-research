from collections import Counter
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _bootstrap
from algobench.ml.baseline_fill_rules import CLOSE_AM, DECISION, SECOND, ExitSlice, Position
from baseline_fill_evaluation import eligible, executions, old_decomposition, original_audit
from baseline_fill_inputs import open_book


def test_exact_cutoff_and_missing_side(monkeypatch):
    def query(day, codes, intervals, stats, **kwargs):
        assert intervals[0][1] == DECISION + SECOND
        assert set(codes) == {'000001', '000002'}
        frame = pd.DataFrame([
            ['000001', day + ' 09:35:00.001', '10', '100', '10', '100'],
            ['000001', day + ' 09:35:00', '10', '100', '0', '0'],
            ['000001', day + ' 09:34:57', '10', '100', '10', '100'],
        ])
        yield '000001', frame
        yield '000002', pd.DataFrame([['000002', day + ' 09:35:00', '0', '0', '10', '100']])
    original = query
    def bounded(day, codes, intervals, stats, **kwargs):
        if codes:
            yield from original(day, codes, intervals, stats, **kwargs)
    monkeypatch.setattr('baseline_fill_inputs.query', bounded)
    states = open_book('2026-10-30', ['000001', '000002'], Counter())
    assert states.has_bid.tolist() == [True, False]
    assert states.has_ask.tolist() == [False, True]
    states = states.assign(halted=False, reference_missing=False, risk_warning=False, delisting_period=False)
    assert not eligible(states).any()


@pytest.mark.parametrize('side', ['long', 'short'])
def test_audit_reuses_previous_exit_and_carries_an_unpriced_exit(side):
    data = SimpleNamespace(day='2026-10-30', horizon='morning', scores=np.array([2., 1.]),
        block=SimpleNamespace(stock_codes=np.array(['a', 'b']), raw_return=np.array([.1, .2]),
                              short_return=np.array([.1, .2]), no_long=np.array([False, False]),
                              no_short=np.array([False, False])))
    data.state = pd.DataFrame(dict(source_event_time=[pd.Timestamp('2026-10-30 09:35')] * 2,
                                  halted=[False, False], has_bid=[True, False], has_ask=[False, True]))
    entry = pd.DataFrame(dict(fraction=[.5, .5], price=[10., 10.], signed_price=[10., 10.]))
    closing = pd.DataFrame(dict(fraction=[0., 0.], price=[np.nan, np.nan],
        signed_price=[np.nan, np.nan], signed_fraction=[0., np.nan], minute_traded_rows=[0, 1]))
    data.fills = {(window, book): frame for window, frame in [('entry', entry), ('morning', closing)]
                  for book in ('bid', 'ask')}
    lot = Position(side, .5, 10.)
    lot.fill(ExitSlice(CLOSE_AM + 10 * SECOND, 1, 10.))
    execution = executions(data, side, {0: lot, 1: lot})
    previous = pd.DataFrame(dict(f_in=[.5, .5], f_out=[0., 0.], carry_price=[10., 10.],
        planned_return=[0., 0.], unresolved=[False, False]), index=['a', 'b'])
    selected = np.array([True, True])
    old = data.block.raw_return
    effects, missing = old_decomposition(data, side, selected, old, data.block.no_long, previous)
    assert not missing
    assert effects.tolist() == pytest.approx([-.075, 0, -.075])
    count, status, reasons, _, _ = original_audit(data, side, .75, execution, previous,
                                                 with_decomposition=True)
    assert count == 2 and set(status) == {'no_bid', 'no_ask'}
    assert reasons == {'no_counterparty_whole_window': 1, 'snapshot_gap_with_minute_trade': 1}
