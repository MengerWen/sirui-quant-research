from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_factor_candidates_batch3b_pressure_round16 as p
from snapshot.io import build_select_sql


def test_full_day_projection_uses_only_the_five_approved_columns():
    plan=p.diagnostic_plan()
    spec=plan.code_range_spec('trade',['510050'])
    sql=build_select_sql(spec)
    assert tuple(spec.columns)==p.COLUMNS
    assert "date = '2026-06-30'" in sql
    assert "code >= '510050' AND code <= '510050'" in sql
    assert not spec.data_time_intervals
    assert all(s not in sql.upper() for s in ('ORDER BY','OFFSET','COUNT(', 'SUM('))


def test_diagnostic_sorts_times_and_preserves_half_open_window_and_unknown_received_time():
    clocks=pd.to_datetime(['2026-06-30 09:35','2026-06-30 09:30','2026-06-30 15:00','2026-06-30 09:29:59'],format='mixed')
    received=clocks+pd.to_timedelta([2,4,6,8],unit='s')
    frame=pd.DataFrame(dict(data_time=clocks,received_time=received))
    frame.loc[2,'received_time']=pd.NaT
    result=p.summarize(frame)
    assert result['opening_window_rows']==1 and result['total_rows']==4
    assert result['first_two_data_time'][0].endswith('09:29:59')
    assert result['last_two_data_time'][-1].endswith('15:00:00')
    assert sum(r['rows'] for r in result['half_hour_counts'])==3
    assert result['rows_at_or_after_1500']==1
    assert result['received_minus_data_seconds']==dict(valid_rows=3,unknown_rows=1,median=4.,minimum=2.,maximum=8.)


def test_full_day_empty_diagnostic_has_explicit_empty_statistics():
    result=p.summarize(pd.DataFrame(columns=p.COLUMNS))
    assert result['total_rows']==result['opening_window_rows']==0
    assert result['first_two_data_time']==result['last_two_data_time']==[]
    assert result['received_minus_data_seconds']['median'] is None
