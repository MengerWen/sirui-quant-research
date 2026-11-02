"""正式输入来源与日级恢复边界，使用合成载荷。"""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import prepare_szse344_model_inputs as prepare
from algobench.ml.szse344_inputs import write_input_document,PreparedInputs


def test_signed_metadata_validates_producer_envelope():
    from algobench.anchors.rqdata_minute_dataset import canonical_hash
    value={'passed':True,'incomplete_codes':0}
    assert prepare.unwrap(dict(value=value,sha256=canonical_hash(value)))==value
    assert prepare.unwrap({'value':['2024-01-02']})==['2024-01-02']
    with pytest.raises(prepare.ContractError,match='校验和'):prepare.unwrap(dict(value=value,sha256='changed'))


def test_feature_receipt_preserves_values_and_rejects_source_or_payload_changes(tmp_path,monkeypatch):
    for n in ('features','receipts'):(tmp_path/n).mkdir()
    monkeypatch.setattr(prepare,'HOT',tmp_path)
    columns=[f'f{i:03}' for i in range(344)]
    panel=pd.DataFrame({'date':['2024-01-02']*3,'code':['000001','000002','000003'],
        **{c:np.array([1.,2.,3.]) for c in columns}})
    origin=['source-receipt']
    store=SimpleNamespace(identity_hash='production',receipt_hash=lambda *args:origin[0])
    reads=[]
    collection=SimpleNamespace(columns=columns,store_for=lambda day:store,
        read_day=lambda day:reads.append(day) or panel)
    monkeypatch.setattr(prepare,'_collection',collection)
    monkeypatch.setattr(prepare,'publish_file',lambda path,relative:dict(path=str(path),
        sha256=prepare.sha256(path),bytes=path.stat().st_size,persistent_path='signed/'+relative))
    first=prepare.feature_day('2024-01-02')
    assert prepare.feature_day('2024-01-02')==first
    assert reads==['2024-01-02']
    expected=prepare.preprocess_features(panel,{c:'stock' for c in columns})
    pd.testing.assert_frame_equal(pd.read_parquet(first['artifacts']['features']['path']),expected)
    origin[0]='different-source'
    with pytest.raises(prepare.ContractError,match='改变'):prepare.feature_day('2024-01-02')
    origin[0]='source-receipt'
    Path(first['artifacts']['features']['path']).write_bytes(b'changed')
    with pytest.raises(prepare.ContractError,match='改变'):prepare.feature_day('2024-01-02')


def test_input_document_uses_same_schema_and_binds_complete_day_inventory(tmp_path,monkeypatch):
    import algobench.ml.szse344_inputs as inputs
    dates=['2024-01-02','2025-10-09'];columns=[f'f{i:03}' for i in range(344)]
    contract=SimpleNamespace(contract_hash=lambda:'fixed-contract',folds=lambda dates:None)
    monkeypatch.setattr(inputs,'constituent_subsets',lambda *args:{})
    kwargs=dict(columns=columns,dates=dates,rows=[dict(date=d,artifacts={}) for d in dates],
        calendar=dates,calendar_record={'sha256':'calendar'},factor_dates=dates,minute_dates=dates,
        minute_import={'roots':['sealed']},test_end=dates[-1],completed_through=dates[-1],constituents={})
    document=write_input_document(contract,tmp_path,**kwargs)
    assert PreparedInputs(contract,tmp_path/'inputs.json','m10').document==document
    with pytest.raises(prepare.ContractError,match='日期'):
        write_input_document(contract,tmp_path/'incomplete',**{**kwargs,'rows':kwargs['rows'][:1]})


def test_security_name_query_is_single_day_and_reuses_signed_result(tmp_path,monkeypatch):
    import algobench.anchors.l1_io as l1
    for n in ('names','receipts'):(tmp_path/n).mkdir()
    monkeypatch.setattr(prepare,'HOT',tmp_path)
    calls=[]
    def fetch(table,**kwargs):
        calls.append((table,kwargs))
        assert kwargs['day']=='2024-01-02' and kwargs['exchange']=='XSHE'
        assert kwargs['columns']==('order_book_id','date','name','status')
        return pd.DataFrame(dict(order_book_id=['000001.XSHE'],date=['2024-01-02'],
            name=['证券简称'],status=['Active']))
    monkeypatch.setattr(l1,'fetch_l1_day',fetch)
    monkeypatch.setattr(prepare,'publish_file',lambda path,relative:dict(path=str(path),
        sha256=prepare.sha256(path),bytes=path.stat().st_size,persistent_path='signed/'+relative))
    row=prepare.security_names_day('2024-01-02')
    assert prepare.security_names_day('2024-01-02')==row and len(calls)==1
    Path(row['artifact']['path']).write_bytes(b'changed')
    with pytest.raises(prepare.ContractError,match='不同'):prepare.security_names_day('2024-01-02')


def test_halt_audit_detects_l1_difference_instead_of_accepting_proxy(tmp_path,monkeypatch):
    for n in ('halts','receipts'):(tmp_path/n).mkdir()
    monkeypatch.setattr(prepare,'HOT',tmp_path)
    codes=['000001','000002','000003'];path=tmp_path/'keys.parquet'
    pd.DataFrame({'code':codes}).to_parquet(path,index=False)
    feature=dict(artifacts={'features':{'path':str(path)}},code_sha256=prepare.logical_hash(codes))
    l1=pd.DataFrame(dict(date=['2024-01-02']*3,code=codes,open=[10.]*3,close=[10.]*3,volume=[100.,0.,np.nan]))
    class Source:
        def json(self,relative):
            return dict(passed=True,incomplete_codes=0,overfull_codes=0) if relative.endswith('summary.json') else [c+'.XSHE' for c in codes]
        def frame(self,relative):return pd.DataFrame(dict(code=['000002','000003'],bars=[0,0],is_suspended=[True,False]))
        def record(self,relative):return dict(path=relative,sha256='sealed')
    monkeypatch.setattr(prepare,'source',lambda name:Source())
    monkeypatch.setattr(prepare,'publish_file',lambda path,relative:dict(path=str(path),
        sha256=prepare.sha256(path),bytes=path.stat().st_size,persistent_path='signed/'+relative))
    result=prepare.halt_audit_day(('2024-01-02',l1,feature))
    assert result['different']==1 and result['unknown']==0
    assert prepare.halt_audit_day(('2024-01-02',l1,feature))==result
    actual=pd.read_parquet(result['artifact']['path'])
    assert actual['halted_l1'].tolist()==[False,True,True]
    assert actual['different'].tolist()==[False,False,True]


def test_halt_audit_records_missing_l1_and_minute_universe(tmp_path,monkeypatch):
    for n in ('halts','receipts'):(tmp_path/n).mkdir()
    monkeypatch.setattr(prepare,'HOT',tmp_path)
    codes=['000001','000002'];path=tmp_path/'keys.parquet'
    pd.DataFrame({'code':codes}).to_parquet(path,index=False)
    feature=dict(artifacts={'features':{'path':str(path)}},code_sha256=prepare.logical_hash(codes))
    l1=pd.DataFrame(dict(date=['2024-01-02'],code=['000001'],open=[10.],close=[10.],volume=[100.]))
    class Source:
        def json(self,relative):
            return dict(passed=True,incomplete_codes=0,overfull_codes=0) if relative.endswith('summary.json') else ['000001.XSHE']
        def frame(self,relative):return pd.DataFrame()
        def record(self,relative):return dict(path=relative,sha256='sealed')
    monkeypatch.setattr(prepare,'source',lambda name:Source())
    monkeypatch.setattr(prepare,'publish_file',lambda path,relative:dict(path=str(path),sha256=prepare.sha256(path)))
    row=prepare.halt_audit_day(('2024-01-02',l1,feature))
    assert row['unknown_l1']==row['unknown']==row['different']==1


def test_missing_reference_query_preserves_empty_source_without_filling_state(tmp_path,monkeypatch):
    import algobench.anchors.l1_io as l1
    (tmp_path/'receipts').mkdir();monkeypatch.setattr(prepare,'HOT',tmp_path)
    calls=[]
    def fetch(table,**kwargs):
        calls.append(table)
        assert kwargs['day']=='2024-01-25' and kwargs['ranges']==(('002776','002776'),)
        return pd.DataFrame(columns=kwargs['columns'])
    monkeypatch.setattr(l1,'fetch_l1_day',fetch)
    monkeypatch.setattr(prepare,'publish_file',lambda path,relative:dict(path=str(path),sha256=prepare.sha256(path)))
    row=prepare.supplement_reference_day(('2024-01-25',['002776']))
    assert row['rows']=={'daily_bar':0,'instrument_daily':0}
    assert calls==['daily_bar','instrument_daily']
    assert prepare.supplement_reference_day(('2024-01-25',['002776']))==row
