from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from audit_factor_candidates_gap_coverage import probe_sql,intervals
import pytest


def test_snapshot_probe_has_no_time_filter_and_never_aggregates():
    sql=probe_sql('2026-10-30','sse')
    assert "date = '2026-10-30'" in sql and "code >= '600000'" in sql and sql.endswith('LIMIT 5')
    assert 'source_event_time <' not in sql
    assert all(s not in sql.upper() for s in ['COUNT(', 'MAX(', 'OFFSET','ORDER BY',' IN '])
    assert 'SELECT code,data_time,price,qty' in probe_sql('2026-10-30','szse','trade')


def test_census_intervals_follow_trading_calendar_including_holidays():
    days=['2026-09-30','2026-10-09','2026-10-12']
    assert intervals(days,days[:2])==[dict(start='2026-09-30',end='2026-10-09',days=2)]
    assert len(intervals(days,[days[0],days[2]]))==2
    with pytest.raises(ValueError):probe_sql('2026-10-30 OR 1=1','sse')
