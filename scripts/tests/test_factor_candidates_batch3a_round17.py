from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import diagnose_factor_candidates_batch3a_round17 as diagnostic
import factor_candidates_batch3a as math3


def quotes(seconds):
    rows = []
    for second in seconds:
        r = dict.fromkeys(math3.COLUMNS, 0.)
        r.update(code='000001', source_event_time=pd.Timestamp('2025-01-02 09:20')+pd.Timedelta(seconds=second))
        for c in diagnostic.BOOK:
            r[c] = 10. if 'price' in c else 100.
        rows.append(r)
    return pd.DataFrame(rows)


def test_gap_boundary_and_changed_book_fields():
    f = quotes([0, 15, 31, 47])
    f.loc[2, 'bid_qty_2'] = 101.
    d = diagnostic.diagnose(f, '2025-01-02')
    assert len(d['gaps']) == 2
    assert d['gaps'][0]['differences'] == {'bid_qty_2': [100., 101.]}
    assert not d['gaps'][0]['fully_identical']


def test_identical_gap_requires_complete_fields():
    d = diagnostic.diagnose(quotes([0, 16]), '2025-01-02')
    assert d['gaps'][0]['fully_identical']
    f = quotes([0, 16])
    f['ask_qty_5'] = float('nan')
    d = diagnostic.diagnose(f, '2025-01-02')
    assert not d['gaps'][0]['fully_identical']
    assert d['gaps'][0]['unknown_fields'] == ['ask_qty_5']


def test_causal_grid_gap_and_tail_missing_are_separate():
    complete = quotes(range(-5, 301, 5))
    good = diagnostic.diagnose(complete, '2025-01-02')
    assert good['valid_grid_points'] == 60
    assert not good['coverage_below_80'] and not good['grid_gap_above_15'] and not good['tail_below_10']
    removed = complete.loc[~complete.source_event_time.between('2025-01-02 09:21', '2025-01-02 09:21:30')]
    result = diagnostic.diagnose(removed, '2025-01-02')
    assert result['grid_gap_above_15'] and not result['coverage_below_80']
    assert not result['tail_below_10']


def test_single_code_gateway_uses_inclusive_second_boundary():
    from snapshot.io import DataTimeInterval
    from snapshot.query_plan import QueryPlan
    from snapshot.external_snapshot import external_gateway
    day = '2025-01-02'
    with external_gateway(day, math3.COLUMNS, history=False, date_column='date', physical={}):
        plan = QueryPlan.for_research(day, ['000001'], tables=('snapshot',),
            columns_by_table={'snapshot': math3.COLUMNS},
            data_time_intervals_by_table={'snapshot': (DataTimeInterval(day+' 09:15:00', day+' 09:25:01'),)},
            code_range_page_size=1)
        sql = diagnostic.sample_sql(plan.code_range_spec('snapshot', ['000001']),
                                    {'OFFICIAL_MDDATE_MDTIME|signed': 0})
    assert "date = '2025-01-02'" in sql and "code >= '000001' AND code <= '000001'" in sql
    assert "source_event_time <= '2025-01-02 09:25:00'" in sql
    assert '09:25:01' not in sql
