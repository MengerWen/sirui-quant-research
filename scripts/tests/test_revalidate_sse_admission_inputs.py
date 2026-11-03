from copy import deepcopy
import pandas as pd
import pytest

import revalidate_sse_admission_inputs as readmission
from algobench.sse_phase import PhaseStatus
from snapshot.scheduler import CodeDayInput


def fixture():
    frames={name:pd.DataFrame({'seq':[2,1],'qty':[20,10]}) for name in readmission.production.FIELDS}
    item=CodeDayInput(date='2026-07-15',code='600129',**frames)
    phase=PhaseStatus(True,False)
    row=dict(code=item.code,status='described',input_rows=item.input_rows,
        input_sha256=readmission.production.stock_input_identity(item,phase),candidate_edges=5,
        f40_maximum_side_edges=3,f40_retained_candidates=5,f40_sides=[])
    return item,phase,row


def test_complete_current_description_binds_new_canonical_input_and_retains_prior_identity():
    item,phase,old=fixture();before=deepcopy(old);calls=[]
    for name in readmission.production.FIELDS:getattr(item,name).sort_values('seq',inplace=True,ignore_index=True)
    def describe(current,status):
        calls.append(current.code)
        return dict(old,input_sha256=readmission.production.stock_input_identity(current,status))
    row=readmission.readmit_stock(item,phase,old,describe=describe)
    assert calls==[item.code]
    assert old==before
    assert row['input_sha256']==readmission.production.stock_input_identity(item,phase)
    assert row['input_sha256']!=old['input_sha256']
    assert row['input_readmission']['prior_input_sha256']==old['input_sha256']
    assert row['input_readmission']['historical_raw_multiset_equivalence_verified'] is False
    assert len(row['current_raw_multiset_sha256'])==64


def test_matching_input_reuses_candidate_description():
    item,phase,old=fixture()
    for name in readmission.production.FIELDS:getattr(item,name).sort_values('seq',inplace=True,ignore_index=True)
    old['input_sha256']=readmission.production.stock_input_identity(item,phase)
    row=readmission.readmit_stock(item,phase,old,describe=lambda *a:pytest.fail('不应重算已匹配描述符'))
    assert row['input_sha256']==old['input_sha256']
    assert row['input_revalidation_refreshed'] is False


def test_candidate_contract_change_stops_before_new_admission():
    item,phase,old=fixture()
    for name in readmission.production.FIELDS:getattr(item,name).sort_values('seq',inplace=True,ignore_index=True)
    def changed(current,status):
        return dict(old,input_sha256=readmission.production.stock_input_identity(current,status),candidate_edges=6)
    with pytest.raises(ValueError,match='候选契约改变'):
        readmission.readmit_stock(item,phase,old,describe=changed)


def test_verified_input_seals_canonical_sequence_order_without_recomputing_candidates():
    item,phase,old=fixture()
    row=readmission.readmit_stock(item,phase,old,describe=lambda *a:pytest.fail('精确匹配输入不应重描述'))
    assert row['input_sha256']==readmission.production.stock_input_identity(item,phase)
    assert row['input_sha256']!=old['input_sha256']
    assert row['input_order_normalization']['verified_input_sha256']==old['input_sha256']
    assert row['input_revalidation_refreshed'] is False
    assert row['input_revalidation_normalized'] is True
    assert item.order.seq.tolist()==[1,2]


def test_readmission_and_production_accept_different_arrival_orders_of_identical_rows():
    item,phase,old=fixture()
    row=readmission.readmit_stock(item,phase,old,describe=lambda *a:pytest.fail('复用完整候选'))
    for name in readmission.production.FIELDS:
        frame=getattr(item,name)
        frame.iloc[:]=frame.iloc[::-1].to_numpy()
    readmission.validate_stock(item,phase,row)
    assert readmission.production.stock_input_identity(item,phase)==row['input_sha256']
    assert item.order.seq.tolist()==[1,2]


def test_refreshed_descriptor_is_sealed_before_native_content_validation():
    item,phase,row=fixture();identity=dict(execution_revision='a'*40,date=item.date)
    value=dict(schema_version='sse-input-admission-day-v1',identity=identity,date=item.date,stocks=[row],
        factor_production_accepted=False,parameters_reestimated=False,raw_three_tables_persisted=False,
        content_sha256='prior-content')
    assert readmission.seal_descriptor(value,identity,[item.code]) is value
    assert value['content_sha256']==readmission.production.content_hash(
        {k:v for k,v in value.items() if k!='content_sha256'})
