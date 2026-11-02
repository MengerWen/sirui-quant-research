from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from audit_factor_candidates_gap_coverage import probe_sql,intervals
import pytest
import json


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


def test_event_clock_offset_is_measured_per_ingestion_batch():
    from audit_factor_candidates_gap_coverage import clock_offset
    row=dict(source_time_basis='SZ_VENDOR_EVENT_TIMESTAMP_AND_RECEIVE_TIMESTAMP',raw_fields_json=json.dumps(dict(fields=[dict(name='timeStamp',value='20261030092500000')])) )
    assert clock_offset(dict(row,source_event_time='2026-10-30 09:25:00'),'2026-10-30')[0]==0
    assert clock_offset(dict(row,source_event_time='2026-10-30 17:25:00'),'2026-10-30')[0]==8
    with pytest.raises(ValueError,match='unconfirmed'):clock_offset(dict(row,source_event_time='2026-10-30 10:25:00'),'2026-10-30')
    for basis,raw in [('DISK_SZ_ORIGTIME_MILLISECONDS',{'hq':['20261030','20261030092500000']}),('DISK_SSE_BUSINESS_DATETIME_SECONDS',['600000','20261030092501'])]:
        event='2026-10-30 09:25:00' if 'SZ_' in basis else '2026-10-30 09:25:01'
        assert clock_offset(dict(source_time_basis=basis,raw_fields_json=json.dumps(raw),source_event_time=event),'2026-10-30')[0]==0
    assert clock_offset(dict(source_time_basis='xtp_data_time;receiver_unavailable',raw_fields_json='NULL',decoded_json=json.dumps({'sdk':{'data_time':20261030092501000}}),source_event_time='2026-10-30 09:25:01'),'2026-10-30')[0]==0
