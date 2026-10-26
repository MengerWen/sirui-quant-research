from types import SimpleNamespace

import pandas as pd
import pytest

from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE
from benchmark_production_pair_stock import read_matching_stock_input


def stock():
    frames = {table:pd.DataFrame(dict(seq=[1, 2], value=[0.0, -0.0]))
        for table in FORMAL_L2_COLUMNS_BY_TABLE}
    return SimpleNamespace(code='001391', **frames)


def identities(item):
    return {table:frame_exactness_identity(getattr(item, table)) for table in FORMAL_L2_COLUMNS_BY_TABLE}


def test_reference_read_matches_every_table_and_row_order_before_returning_input(monkeypatch):
    import snapshot.query_plan as query
    reference, reordered = stock(), stock()
    reordered.trade = reordered.trade.iloc[::-1].reset_index(drop=True)
    inputs, calls, attempts = iter((reordered, reference)), [], []
    def read(plan, **kwargs):
        calls.append(kwargs)
        return [next(inputs)]
    monkeypatch.setattr(query, 'iter_raw_day_by_code', read)
    result = read_matching_stock_input('plan', code='001391', expected=identities(reference),
        maximum_attempts=3, attempt_sink=attempts.append)
    assert result is reference and len(calls) == 2
    assert [row['matched'] for row in attempts] == [False, True]
    assert attempts[-1]['input_tables'] == identities(reference)
    assert all(row['arrow_threads'] == 4 for row in calls)
    assert reordered.trade.seq.tolist() == [2, 1]


def test_reference_mismatch_stops_after_bounded_reads_and_preserves_diagnostics(monkeypatch):
    import snapshot.query_plan as query
    reference, changed = stock(), stock()
    changed.trade.loc[0, 'value'] = 1.0
    attempts = []
    monkeypatch.setattr(query, 'iter_raw_day_by_code', lambda *a, **k:[changed])
    with pytest.raises(ValueError, match='未启动评分'):
        read_matching_stock_input('plan', code='001391', expected=identities(reference),
            maximum_attempts=3, attempt_sink=attempts.append)
    assert len(attempts) == 3 and not any(row['matched'] for row in attempts)
    assert all(row['input_tables'] == identities(changed) for row in attempts)


def test_unpinned_input_uses_one_original_read_without_identity_work(monkeypatch):
    import algobench.formal_exactness as exactness
    import snapshot.query_plan as query
    item, calls = stock(), []
    def read(*args, **kwargs):
        calls.append(kwargs)
        return [item]
    def unexpected(*args):
        raise AssertionError('unpinned benchmark added identity work')
    monkeypatch.setattr(query, 'iter_raw_day_by_code', read)
    monkeypatch.setattr(exactness, 'frame_exactness_identity', unexpected)
    assert read_matching_stock_input('plan', code='001391') is item
    assert len(calls) == 1


@pytest.mark.parametrize('attempts, pinned', [(0, True), (5, True), (True, True), (2, False)])
def test_input_match_attempt_limit_is_explicit_and_bounded(attempts, pinned):
    with pytest.raises(ValueError, match='bounded reference reads'):
        read_matching_stock_input('plan', code='001391',
            expected=identities(stock()) if pinned else None, maximum_attempts=attempts)


def test_input_reference_rejects_incomplete_tables_and_wrong_stock_coverage(monkeypatch):
    import snapshot.query_plan as query
    with pytest.raises(ValueError, match='all production tables'):
        read_matching_stock_input('plan', code='001391', expected={})
    monkeypatch.setattr(query, 'iter_raw_day_by_code', lambda *a, **k:[stock(), stock()])
    with pytest.raises(ValueError, match='覆盖不符'):
        read_matching_stock_input('plan', code='001391')
