from pathlib import Path
import json
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from factor_candidates_batch3b_events import event_day,event_panel
from verify_factor_candidates_batch3b import Oracle
import factor_candidates_batch3b_round16 as version
import run_factor_candidates_batch3b as source

DAY='2024-01-04'
CALENDAR=['2024-01-02','2024-01-03',DAY]


def sample(known=99,unknown=1):
    codes=[str(600000+i) for i in range(known+unknown)]
    frame=pd.DataFrame(dict(code=codes,period=['2023:FY']*known+[None]*unknown,
        event_type=['annual']*(known+unknown),info_date=[DAY]*(known+unknown),
        create_tm=[pd.Timestamp(DAY+' 08:00')]*(known+unknown),classification_unknown=False))
    return codes,frame


def evaluate(frame,codes):
    return event_day(frame,DAY,codes,'2024-01-03',1000,CALENDAR,
                     congestion_policy='round16_interval',include_age=False)


def test_one_percent_boundary_counts_the_union_of_companies_once():
    codes,frame=sample()
    # Several unknown versions for the same company do not widen the interval.
    duplicate=frame.iloc[-1:].copy()
    known_company_unknown=duplicate.copy();known_company_unknown['code']=codes[0]
    frame=pd.concat([frame,duplicate,known_company_unknown],ignore_index=True)
    _,value,audit=evaluate(frame,codes)
    assert value==.099
    assert audit['congestion_lower_companies']==99 and audit['congestion_upper_companies']==100
    assert audit['congestion_interval_fraction']==.01 and not audit['congestion_interval_rejected']
    assert np.isnan(event_day(frame,DAY,codes,'2024-01-03',1000,CALENDAR)[1])


def test_interval_above_one_percent_and_unknown_coverage_stay_missing():
    codes,frame=sample(98,2)
    assert np.isnan(evaluate(frame,codes)[1])
    codes,frame=sample()
    frame.loc[0,'create_tm']=pd.NaT
    _,value,audit=evaluate(frame,codes)
    assert np.isnan(value) and audit['congestion_unknown_ingestion']


def test_empty_covered_day_is_zero_and_future_unknown_announcements_do_not_change_it():
    codes,frame=sample(0,1)
    frame['create_tm']=pd.Timestamp(DAY+' 09:35')
    assert evaluate(frame,codes)[1]==0.
    assert evaluate(frame.iloc[:0],codes)[1]==0.
    frame['create_tm']=pd.Timestamp(DAY+' 08:00');frame['info_date']='2024-01-05'
    assert evaluate(frame,codes)[1]==0.


def test_scalar_oracle_agrees_at_interval_boundary_without_calling_the_panel():
    codes,frame=sample()
    pool=pd.DataFrame(dict(date=DAY,code=codes,market='sse'))
    raw=pool[['date','code']]
    empty=pd.DataFrame()
    metadata=dict(public_calendar=CALENDAR,company_counts={'2024-01-03':1000},congestion_policy='round16_interval')
    oracle=Oracle(raw,[DAY],pool,empty,empty,empty,empty,frame,metadata)
    assert oracle.congestion(DAY)==evaluate(frame,codes)[1]==.099
    frame.loc[0,'create_tm']=pd.NaT
    oracle=Oracle(raw,[DAY],pool,empty,empty,empty,empty,frame,metadata)
    assert np.isnan(oracle.congestion(DAY))


def test_congestion_only_panel_leaves_age_unpublished_and_uses_the_existing_history_rule():
    codes,frame=sample()
    pool=pd.DataFrame(dict(date=DAY,code=codes,market='sse'))
    stock,market,reasons=event_panel(frame,[DAY],pool,CALENDAR,{'2024-01-03':1000},
        congestion_policy='round16_interval',include_age=False)
    assert list(stock)==['date','code','market']
    assert market[version.IDS[0]].tolist()==[.099]
    assert market[version.IDS[1]].isna().all()


def test_committed_interval_supplement_replaces_only_the_two_congestion_ids():
    pre=source.registered(source.common.REPO/'PLAN/factor_preregister_candidates_batch3b_round16_v1.yaml')
    assert {r['variant_id'] for r in pre['records']}==set(version.IDS)
    assert pre['replaces_registry']=='PLAN/factor_preregister_candidates_batch3b_round15_v1.yaml'
    assert pre['replaces_registry_sha256']=='0f3dc419ae99e0067cf3c942f5d63231d643e2001341ac8c5f41f3720cffc76e'


def test_comparison_reports_recovery_distributions_and_preserves_both_old_columns(tmp_path):
    import run_factor_candidates_batch3b_compute as compute
    old=pd.DataFrame(dict(date=['2024-01-02','2024-01-03','2024-01-04'],a=[None,.2,.3],b=[None,2.,3.]))
    file=compute.source.batch2.base.write_frame(old,tmp_path/'market-2024.parquet')
    manifest=dict(files=[file],records=[dict(variant_id=c,shared_market_column=n) for c,n in zip(version.IDS,['a','b'])])
    market=pd.DataFrame(dict(date=old.date,**{version.IDS[0]:[.1,.2,.3],version.IDS[1]:[1.,2.,3.]}))
    reasons=[dict(date=d,congestion_lower_companies=n,congestion_upper_companies=n+1,
        congestion_interval_difference=1,congestion_interval_fraction=1/(n+1),congestion_interval_rejected=False)
        for d,n in zip(old.date,[100,200,300])]
    result=version.compare(market,reasons,prior=(dict(path='prior',sha256='identity'),manifest))
    assert result['interval_diagnostics']['recovered_days']==1
    assert result['interval_diagnostics']['groups']['prior_152_missing_days']['lower_companies']['median']==100
    assert [r['old_valid'] for r in result['comparisons']]==[2,2]
    assert [r['new_valid'] for r in result['comparisons']]==[3,3]
    assert all(r['r']==pytest.approx(1.) for r in result['comparisons'])
    assert compute.sha256_file(file['path'])==file['sha256']


def test_imported_etf_receipt_reuses_verified_bytes_and_rejects_modified_payload(tmp_path):
    import run_factor_candidates_batch3b_compute as compute
    from result_transfer_contract import publish,verify
    root=tmp_path/'producer-run';folder=root/'work/primitives';folder.mkdir(parents=True)
    payload=folder/'etf-2026-06-30.parquet'
    pd.DataFrame(dict(etf=['510050'],net_flow=[None])).to_parquet(payload,index=False)
    row=dict(revision='source-revision',file=dict(path='/home/wenjie/hdd-store/scratch/sirui/producer-run/work/primitives/'+payload.name,
        sha256=compute.sha256_file(payload),bytes=payload.stat().st_size))
    receipt=payload.with_suffix('.json');receipt.write_text(json.dumps(row),encoding='utf-8')
    original=receipt.read_bytes()
    publish(root,producer='wenjie',producer_host='dataserver-1',git_revision='source-revision',run_id=root.name)
    verify(root,expected_producer='wenjie',expected_host='dataserver-1',write_marker=True)
    resolved=version.imported_primitive(receipt,row)
    assert resolved['file']['path']==str(payload) and receipt.read_bytes()==original
    payload.write_bytes(b'changed')
    with pytest.raises(ValueError,match='sealed source'):
        version.imported_primitive(receipt,row)


def test_pressure_quality_separates_empty_windows_from_known_direction_dates():
    flows=pd.DataFrame(dict(date=['2026-06-30','2026-07-13','2026-07-14'],
        etf=['510050']*3,rows=[0.,1.,1.],classified_fraction=[None,0.,0.]))
    result=version.pressure_quality(flows)
    assert result['total_empty_window']==1 and result['empty_window_gate']['empty_etf_days']==1
    assert result['total_direction_below_95']==2 and len(result['known_direction_days'])==2


@pytest.mark.parametrize('seconds,source_sha,admitted',[(1679.952,'source',True),(1800.001,'source',False),(1679.952,'other-source',False)])
def test_short_run_admission_requires_signed_full_cost_and_the_same_announcement_source(tmp_path,monkeypatch,seconds,source_sha,admitted):
    import run_factor_candidates_batch3b_compute as compute
    old=tmp_path/'prior.json'
    identities=dict(path=str(old),sha256='signed-prior')
    proof=dict(status='verified',rows=3517578,days=683,wall_seconds=seconds,failed=[],source_manifest_sha256=source_sha)
    monkeypatch.setattr(compute.source,'registered',lambda path:dict(congestion_policy='round16_interval'))
    monkeypatch.setattr(compute,'sha256_file',lambda path:'signed-prior')
    def read(path):
        if Path(path)==old:return proof
        if Path(path).name=='input-publication.json':return dict(manifest_sha256='source')
        return dict(G=dict(acceptance=identities))
    monkeypatch.setattr(compute,'read_json',read)
    args=SimpleNamespace(preregister=tmp_path/'pre.yaml',families=['events'],root=tmp_path,revision='new-revision')
    if admitted:
        assert version.short_duration_evidence(args)['full_run_admitted']
    else:
        with pytest.raises(ValueError,match='under-30-minute'):
            version.short_duration_evidence(args)
