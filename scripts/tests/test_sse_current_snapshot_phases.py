import json
from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import _bootstrap
from snapshot import external_snapshot as source
from algobench.sse_phase import phase_statuses


def snapshot(layout='disk',phase='T111'):
    base=dict(code='600000',source_event_time='2026-08-10 09:30:02')
    if layout=='disk':
        return dict(base,mapping_status='SSE_HEAD_V2_FULL_STOCK',schema_version='disk-snapshot-import/v1',
            source_time_basis='DISK_SSE_BUSINESS_DATETIME_SECONDS',
            decoded_json=json.dumps(dict(sending_time='20260810093002',trading_phase=phase)))
    if layout=='xtp':
        return dict(base,mapping_status='mapped_rebuild_completeness_unproven',
            schema_version='zt-xtp736-primary-20261016-v1',
            source_time_basis='xtp_data_time;receiver_unavailable',decoded_json=json.dumps(dict(
                provenance={},sdk=dict(ticker='600000',exchange_id=1,data_time=20260810093002000,
                    ticker_status=phase))))
    return dict(base,mapping_status='SSE72_EMPIRICAL_V1',schema_version='native-snapshot-v1',
        source_time_basis='SSE_VENDOR_RECEIVE_DATE_PLUS_HHMMSS',decoded_json=json.dumps(dict(
            mapping='SSE72_EMPIRICAL_V1',classification='stock',
            RAW=dict(securityID='600000',exchangeID='1',timeStamp='93002',phase=phase))))


@pytest.mark.parametrize('layout',['disk','native','xtp'])
def test_current_phase_projection_preserves_continuous_and_excluded_semantics(layout):
    frame=pd.DataFrame([snapshot(layout),snapshot(layout),snapshot(layout,'P001')])
    projected=source.project_current_sse_phases(frame,'2026-08-10')
    assert projected.mdtime.tolist()==[93002000]*3
    assert projected.tradingphasecode.tolist()==[3,3,0]
    assert phase_statuses(projected,['600000'])['600000'].excluded
    assert not phase_statuses(projected.iloc[:2],['600000'])['600000'].excluded


@pytest.mark.parametrize('change',[
    dict(mapping_status='unknown'),dict(source_time_basis='unknown'),dict(decoded_json='{}'),
    dict(source_event_time='2026-08-11 09:30:02'),dict(source_event_time='2026-08-10 09:30:02.001'),
])
def test_current_phase_projection_rejects_unbound_source(change):
    with pytest.raises((ValueError,TypeError)):
        source.project_current_sse_phases(pd.DataFrame([{**snapshot(),**change}]),'2026-08-10')


@pytest.mark.parametrize('phase',[None,'','Z111','Txyz','T111x'])
def test_current_phase_projection_rejects_unknown_phase(phase):
    with pytest.raises(ValueError,match='交易阶段'):
        source.project_current_sse_phases(pd.DataFrame([snapshot(phase=phase)]),'2026-08-10')


def test_disk_phase_uses_business_time_independently_of_sending_time():
    row=snapshot()
    decoded=json.loads(row['decoded_json']);decoded['sending_time']='20260810093003'
    row['decoded_json']=json.dumps(decoded)
    projected=source.project_current_sse_phases(pd.DataFrame([row]),'2026-08-10')
    assert projected.mdtime.tolist()==[93002000]


@pytest.mark.parametrize('field,value',[('securityID','600519'),('exchangeID','2'),('timeStamp','93003')])
def test_native_phase_projection_rejects_payload_identity_mismatch(field,value):
    row=snapshot('native')
    decoded=json.loads(row['decoded_json'])
    decoded['RAW'][field]=value
    row['decoded_json']=json.dumps(decoded)
    with pytest.raises(ValueError,match='身份不一致'):
        source.project_current_sse_phases(pd.DataFrame([row]),'2026-08-10')


def test_xtp_phase_preserves_business_milliseconds():
    row=snapshot('xtp');row['source_event_time']='2026-08-10 09:30:02.123'
    decoded=json.loads(row['decoded_json']);decoded['sdk']['data_time']=20260810093002123
    row['decoded_json']=json.dumps(decoded)
    result=source.project_current_sse_phases(pd.DataFrame([row]),'2026-08-10')
    assert result.mdtime.tolist()==[93002123]


@pytest.mark.parametrize('field,value',[('ticker','600519'),('exchange_id',2),('data_time',20260810093003000)])
def test_xtp_phase_rejects_payload_identity_mismatch(field,value):
    row=snapshot('xtp');decoded=json.loads(row['decoded_json']);decoded['sdk'][field]=value
    row['decoded_json']=json.dumps(decoded)
    with pytest.raises(ValueError,match='身份不一致'):
        source.project_current_sse_phases(pd.DataFrame([row]),'2026-08-10')


def test_phase_fallback_is_explicit_and_preserves_available_history(monkeypatch):
    history=pd.DataFrame(dict(code=['600000'],mdtime=['93002000'],tradingphasecode=['3']))
    calls=[]
    def read(day,codes,columns,*,history):
        calls.append(history)
        return (read.history.copy() if history else pd.DataFrame([snapshot()])),[]
    read.history=history
    monkeypatch.setattr(source,'_load_phase_projection',read)
    result,metrics=source.load_sse_phase_codes('2026-08-10',['600000','600519'],current_snapshot_fallback=True)
    assert calls==[True] and result.tradingphasecode.tolist()==['3']
    assert metrics['source']=='l2.official_snapshot_history_raw'
    read.history=history.iloc[:0]
    calls.clear()
    result,metrics=source.load_sse_phase_codes('2026-08-10',['600000'])
    assert result.empty and calls==[True]
    calls.clear()
    result,metrics=source.load_sse_phase_codes('2026-08-10',['600000'],current_snapshot_fallback=True)
    assert calls==[True,False] and result.tradingphasecode.tolist()==[3]
    assert result.nescsecurityid.tolist()==['600000.SH']
    assert metrics['source']=='l2.snapshot'
