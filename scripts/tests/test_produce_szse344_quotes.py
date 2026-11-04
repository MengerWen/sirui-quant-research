from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import produce_szse344_quotes as production
from algobench.factor_candidates_batch1c import lagged_float_a_market_cap


def test_market_cap_reuses_previous_close_and_previous_known_shares():
    frame=pd.DataFrame(dict(close=[10.,11.,np.nan,13.,14.],circulation_a=[100.,np.nan,200.,np.nan,300.]))
    expected=pd.Series([np.nan,1000.,1100.,np.nan,2600.])
    pd.testing.assert_series_equal(lagged_float_a_market_cap(frame),expected,check_names=False)
    frame.loc[4,['close','circulation_a']]=[9999.,999999.]
    assert lagged_float_a_market_cap(frame).iloc[4]==2600.


def test_daily_five_capitalization_bands_include_invalid_labels_and_unknown():
    caps=pd.Series([1.,2.,3.,4.,5.,6.,7.,8.,9.,10.,np.nan])
    assert production.size_bands(caps).tolist()==['Q1','Q1','Q2','Q2','Q3','Q3','Q4','Q4','Q5','Q5','missing']
    assert production.size_bands(pd.Series([10.]*10)).nunique()==1
    assert production.size_bands(pd.Series([np.nan,0.])).eq('missing').all()


def receipt(day='2024-01-02'):
    return dict(complete=True,date=day,science_hash='science',artifacts={name:dict(
        path=str(production.OUTPUT/'days'/'prod'/day/(name+'.parquet')),sha256=name,bytes=10)
        for name in ('windows','m10','morning','close')})


def test_resume_verifies_all_payloads_and_rejects_corruption_identity_and_escape():
    row=receipt();seen=[]
    def readback(a):seen.append(a['path']);return Path(a['path']).stem
    assert production.verify_receipt(row,'science',['2024-01-02'],readback) is row
    assert len(seen)==4
    with pytest.raises(production.ContractError,match='损坏'):
        production.verify_receipt(row,'science',['2024-01-02'],lambda a:'bad')
    with pytest.raises(production.ContractError,match='身份'):
        production.verify_receipt(row,'different',['2024-01-02'],readback)
    row['artifacts']['windows']['path']='/outside/windows.parquet'
    with pytest.raises(production.ContractError,match='越出'):
        production.verify_receipt(row,'science',['2024-01-02'],readback)


def test_discovery_verifies_fixed_keys_and_keeps_noncontiguous_signed_days(monkeypatch):
    days=['2024-01-02','2024-01-03','2024-01-04'];records={}
    for day in (days[0],days[2]):
        key='outputs/sirui/'+production.TASK+'/receipts/prod-'+day+'.json'
        records[key]=receipt(day)
    class Objects:pass
    class Publication:
        def read_json(self,path,with_sha256,optional=False):
            key=path.relative_to('/home/wangly/hdd-store').as_posix()
            if key not in records:return None
            return records[key],'receipt-sha'
        def readback_sha256(self,path):return path.stem
        def object_size(self,path):return 100
    monkeypatch.setattr(production,'client',lambda account:Objects())
    monkeypatch.setattr(production.sources,'listing',lambda *args,**kwargs:(_ for _ in ()).throw(AssertionError('prefix listing')))
    monkeypatch.setattr(production.ObjectPublication,'for_path',lambda path:Publication())
    selected,recovery=production.discover('science',days)
    assert set(selected)=={days[0],days[2]}
    assert recovery['missing']==[days[1]] and recovery['known_signed_bytes']==280
    assert recovery['signed_payload_bytes']==80 and not recovery['unsigned_prefix_inventory_verified']
    assert recovery['covered_credit_bytes']==0
    assert recovery['receipt_prefix_dates']['prod']==[days[0],days[2]]


def test_explicit_prior_science_acceptance_preserves_receipts_and_derives_zero_duplicates():
    row=receipt();row['science_hash']=production.PRIOR_V3_SCIENCE
    assert production.verify_receipt(row,'current',[row['date']],lambda a:Path(a['path']).stem,
                                    accepted_science_hashes=(production.PRIOR_V3_SCIENCE,)) is row
    assert production.duplicate_report(row)['duplicate_keys']==0
    assert production.duplicate_report(row)['evidence']=='prior_signed_duplicate_rejection'
    row['science_hash']='unapproved'
    with pytest.raises(production.ContractError,match='科学身份'):
        production.verify_receipt(row,'current',[row['date']],lambda a:Path(a['path']).stem,
                                  accepted_science_hashes=(production.PRIOR_V3_SCIENCE,))


def test_source_inventory_uses_bounded_pages_and_keeps_continuation():
    calls=[]
    class Objects:
        def page(self,prefix,token,limit):
            calls.append((prefix,token,limit))
            return dict(rows=[dict(key='second' if token else 'first')],complete=bool(token),next_token=None if token else 'next')
    rows=production.sources.listing(Objects(),'outputs/sirui/task/',page_size=100)
    assert rows==[dict(key='first'),dict(key='second')]
    assert calls==[('outputs/sirui/task/',None,100),('outputs/sirui/task/','next',100)]


def test_capacity_reports_actual_notional_by_full_pool_cap_band():
    day='2024-01-02';codes=['000001','000002']
    windows=pd.DataFrame(dict(date=[day]*2,code=codes,window='entry',market_cap=0,
        snapshot_count=[1,0],minute_traded_rows=[1,1],window_volume=[100.,200.],window_turnover=[1000.,2000.],
        bid_qty_mean=[10.,np.nan],ask_qty_mean=[20.,np.nan],bid_notional_mean=[100.,np.nan],ask_notional_mean=[240.,np.nan],
        start_quote_present=[True,False],start_search_complete=True,lookback_queried_seconds=[3.,600.],
        no_bid_seconds=0.,no_ask_seconds=0.,both_missing_seconds=0.,window_seconds=60.))
    reference=pd.DataFrame(dict(code=codes,halted=False))
    labels={'m10':pd.DataFrame(dict(code=codes,label_valid=[True,False],exclusion_reason=['','missing_quote'],
        no_long=False,no_short=False,new_listing=False,delisting=False))}
    result=production.audit_day(day,codes,reference,windows.drop(columns='market_cap'),labels,
                                pd.Series([100.,np.nan],index=codes))
    assert result['label_audit'][0]['exclusions']=={'missing_quote':1}
    assert {r['size_band'] for r in result['capacity']}=={'Q1','missing'}
    assert result['missing_start_cases']==[dict(code='000002',window='entry',queried_seconds=600.)]
    assert result['traded_without_snapshot'][0]['code']=='000002'


def test_control_document_budget_rejects_growth_before_writing(tmp_path,monkeypatch):
    monkeypatch.setattr(production,'CONTROL',tmp_path)
    monkeypatch.setattr(production,'CONTROL_LIMIT',100)
    (tmp_path/'retained').write_bytes(b'a'*90)
    with pytest.raises(production.ContractError,match='写入前'):
        production.write_document('new.json',dict(value='new metadata'))
    assert not (tmp_path/'new.json').exists()


@pytest.mark.parametrize('reference_missing',[False,True])
def test_day_publication_keeps_receipt_identity_after_payload_staging(tmp_path,monkeypatch,reference_missing):
    import json
    day='2024-01-02';codes=['000001','000002']
    hot=tmp_path/'hot';hot.mkdir();control=tmp_path/'control'
    monkeypatch.setattr(production,'HOT',hot);monkeypatch.setattr(production,'CONTROL',control)
    monkeypatch.setattr(production,'_CONTEXT',{'features':{'dates':[day]}})
    monkeypatch.setattr(production,'_SCIENCE','science');monkeypatch.setattr(production,'_REVISION','revision')
    known=codes[:1] if reference_missing else codes
    reference=pd.DataFrame(dict(code=known,delisting=False))
    windows=pd.DataFrame([dict(code=c,date=day,window=w) for c in codes for w in production.WINDOWS])
    labels={h:pd.DataFrame(dict(code=known,date=day,raw_return=np.arange(len(known))*.1)) for h in ('m10','morning','close')}
    monkeypatch.setattr(production.shared,'prepare_quote_day',lambda day,ctx:(codes,reference,'receipt-sha'))
    monkeypatch.setattr(production,'iter_snapshot_summaries',lambda *a,**kw:iter([windows]))
    def minute_day(day,selected):
        assert selected==known
        return pd.DataFrame(),[]
    monkeypatch.setattr(production.b4,'minute_day',minute_day)
    monkeypatch.setattr(production,'minute_capacity',lambda *a,**kw:windows)
    monkeypatch.setattr(production,'build_quote_labels',lambda *a,**kw:labels)
    def complete(labels,selected,**kwargs):
        assert selected==codes
        for frame in labels.values():frame['delisting']=frame.delisting.astype('boolean')
        return {h:f.set_index('code').reindex(selected).rename_axis('code').reset_index() for h,f in labels.items()}
    monkeypatch.setattr(production.b4,'complete_label_universe',complete)
    monkeypatch.setattr(production.shared,'read_b4_json',lambda *a:({'artifacts':{}},'receipt-sha'))
    monkeypatch.setattr(production,'audit_day',lambda *a:{})
    monkeypatch.setattr(production,'comparisons',lambda *a:[])
    published=[]
    def publish(path,relative):
        assert path.exists()
        if relative.startswith('receipts/'):
            assert path==control/'receipts'/('b04-'+day+'.json')
            assert json.loads(path.read_text())['date']==day
        published.append(relative)
        return dict(path=str(production.OUTPUT/relative),sha256=path.name,bytes=path.stat().st_size)
    monkeypatch.setattr(production,'publish',publish)
    result=production.produce_day((day,'b04',pd.Series([1.,2.],index=codes)))
    assert published[-1]=='receipts/b04-'+day+'.json'
    assert len(published)==5 and len(result['row']['artifacts'])==4
    assert not list(hot.iterdir())


def test_completed_day_receipt_recovery_checks_dependencies_and_publishes_without_computation(tmp_path,monkeypatch):
    import json
    day='2024-01-02';hot=tmp_path/'hot';hot.mkdir()
    monkeypatch.setattr(production,'HOT',hot);monkeypatch.setattr(production,'CONTROL',tmp_path/'control')
    row=receipt(day);row.update(code_sha256='codes',b4_receipt_sha256='b4')
    source=hot/'completed-day.json';source.write_text(json.dumps(row))
    context={'features':{'dates':[day],'days':[dict(date=day,code_sha256='codes')]}}
    class Publication:
        def readback_sha256(self,path):return path.stem
    monkeypatch.setattr(production.ObjectPublication,'for_path',lambda path:Publication())
    monkeypatch.setattr(production.shared,'read_b4_json',lambda relative:({},'b4'))
    monkeypatch.setattr(production,'publish',lambda path,relative:dict(path=relative,sha256=production.sha256(path)))
    recovered=production.recover_receipt(source,'science',context)
    assert recovered['receipt']['path']=='receipts/prod-'+day+'.json'
    assert json.loads((production.CONTROL/'receipts'/('prod-'+day+'.json')).read_text())==row
    monkeypatch.setattr(production.shared,'read_b4_json',lambda relative:({},'different'))
    with pytest.raises(production.ContractError,match='依赖'):
        production.recover_receipt(source,'science',context)
