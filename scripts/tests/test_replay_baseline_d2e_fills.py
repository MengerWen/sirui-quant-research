from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import replay_baseline_d2e_fills as replay


def test_exact_pages_join_only_adjacent_target_codes():
    spec = SimpleNamespace(codes=('000001', '000002', '000010', '300001'))
    base = "SELECT code FROM snapshot WHERE date = '2026-11-02' AND code >= '000001' AND code <= '300001';"
    sql = replay.exact_page_sql(lambda _: base, spec)
    assert sql == (base[:-1] + " AND ((code >= '000001' AND code <= '000002')"
                   " OR (code >= '000010' AND code <= '000010')"
                   " OR (code >= '300001' AND code <= '300001'));")


def test_reference_normalizes_the_signed_string_price_and_volume_fields():
    records = {'2026-11': {'path': 'signed'}}
    frame = pd.DataFrame({'date': ['2026-11-02'], 'code': ['600001'],
                          'limit_up': ['14.25'], 'limit_down': ['11.67'], 'volume': ['3000']})
    inputs = SimpleNamespace(reference_records=records, read=lambda record, columns: frame.copy())
    row = replay.Inputs.reference_month.__wrapped__(inputs, '2026-11').iloc[0]
    assert (row.limit_up, row.limit_down, row.volume) == (14.25, 11.67, 3000)


def test_unresolved_selected_position_keeps_the_day_missing():
    n = 20
    scores = np.arange(n, dtype=float)
    raw = np.full(n, .1)
    short = np.full(n, -.1)
    zero = np.zeros(n, bool)
    block = SimpleNamespace(raw_return=raw, short_return=short, mid_return=raw,
                            no_long=zero, no_short=zero,
                            stock_codes=np.array([f'{i:06d}' for i in range(n)]))

    def leg(indices, exit_fraction):
        n = len(indices)
        return replay.Leg(np.array(indices), replay.SideFill(np.ones(n), np.full(n, 10.)),
            replay.SideFill(np.array(exit_fraction), np.full(n, 11.)), np.ones(n, bool),
            np.full(n, 9.), np.full(n, np.nan), np.full(n, -1, dtype=np.int8),
            np.full(n, np.datetime64('NaT', 'ns')), np.zeros(n, bool))

    day = SimpleNamespace(day='2026-10-30', block=block, scores=scores,
                          legs={'long': leg([16, 17, 18, 19], [1., 1., .5, 1.]),
                                'short': leg([0, 1], [1., 1.])},
                          original={(s, q): .1 for s, q in replay.LANES})
    rows, _ = replay.evaluate_day(day)
    assert np.isnan(rows['L', .20]['planned'])
    assert np.isnan(rows['A', .20]['filled'])
    assert rows['L', .20]['drop_exit_missing_biased'] == pytest.approx(.1)
    assert rows['L', .01]['planned'] == pytest.approx(.1)


def test_carry_uses_earliest_prior_quote_and_same_day_only_after_lunch(monkeypatch):
    day = '2026-11-02'
    key = ('000001', 'long')
    unknown = ('000002', 'short')
    inputs = SimpleNamespace(reference=lambda _: pd.DataFrame({'volume': [1.]}, index=[key[0]]))
    calls = []

    def session(_day, pending, start, end, log, *, require_trade=False):
        calls.append((start, end, require_trade))
        if require_trade:
            if start == '09:30:00':
                return {unknown: (f'{day} 09:30:00', 12.)}, {unknown[0]}, set()
            return {}, {unknown[0]}, {unknown[0]}
        assert pending == {key}
        return {key: (f'{day} {start}', 10. if start == '09:30:00' else 11.)}, {key[0]}, set()

    monkeypatch.setattr(replay, 'resolve_session', session)
    result = replay.carry_day(inputs, day, {key, unknown}, {key})
    assert result['prior'] == [[*key, f'{day} 09:30:00', 10.], [*unknown, f'{day} 09:30:00', 12.]]
    assert result['same_day'] == [[*key, f'{day} 13:00:00', 11.]]
    assert not result['incomplete_prior'] and not result['incomplete_same_day']
    assert len(calls) == 4
