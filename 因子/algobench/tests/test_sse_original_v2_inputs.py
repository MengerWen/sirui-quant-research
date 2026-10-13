import json
from pathlib import Path
import sys
from types import SimpleNamespace
import pytest
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))
import sse_original_v2_inputs as inputs
from snapshot import bounded_page_io as bounded
from snapshot.io import StreamMetrics


def test_failed_query_counts_against_selected_exchange(tmp_path,monkeypatch):
    def fail(spec,**kw):
        kw['metrics'].query_count+=1
        kw['metrics'].bytes_read+=42
        kw['metrics'].read_rows+=1
        raise ValueError('failed page')
    monkeypatch.setattr(bounded,'_read_one',fail)
    budget=inputs.ResearchBudget(tmp_path)
    budget.market='XSHE'
    budget.install('synthetic')
    spec=SimpleNamespace(date='2024-01-02',table='trade',code_range=('000001','000002'))
    with pytest.raises(ValueError,match='failed page'):
        bounded._read_one(spec,metrics=StreamMetrics())
    assert budget.value['XSHE']['query_count']==1
    assert budget.value['XSHE']['bytes_read']==42
    assert budget.value['XSHG']['query_count']==0
    assert budget.pending==0


def test_query_admission_preserves_byte_ceiling(tmp_path):
    b=inputs.ResearchBudget(tmp_path)
    b.value['XSHG']['bytes_read']=40_000_000_000-(64<<20)
    with pytest.raises(RuntimeError,match='AUTHORIZED_QUERY_BUDGET_EXHAUSTED'):
        b.reserve()
    assert b.pending==0


def test_storage_admission_refuses_write_before_budget_overflow(tmp_path):
    local=tmp_path/'local'
    local.write_bytes(b'payload')
    (tmp_path/'storage.json').write_text(json.dumps(dict(files=[dict(path='prior',bytes=29_990_000_000,sha256='x')])))
    target=tmp_path/'persistent'/'page.parquet'
    with pytest.raises(RuntimeError,match='AUTHORIZED_PERSISTENT_STORAGE_BUDGET_EXHAUSTED'):
        inputs.save_payload(local,target,tmp_path)
    assert not target.exists()


def test_reserved_payload_recovers_after_interrupted_copy(tmp_path):
    local=tmp_path/'local'
    local.write_bytes(b'payload')
    target=tmp_path/'persistent'/'page.parquet'
    item=dict(path=str(target),bytes=7,sha256=inputs.sha(local))
    (tmp_path/'storage.json').write_text(json.dumps(dict(files=[item])))
    assert inputs.save_payload(local,target,tmp_path)==item
    assert target.read_bytes()==b'payload'
    assert len(json.loads((tmp_path/'storage.json').read_text())['files'])==1


def test_retained_source_requires_exclusive_cutoff(tmp_path):
    data=tmp_path/'order.parquet'
    pd.DataFrame(dict(code=['600001'],data_time=['2024-01-02 09:35:00'])).to_parquet(data,index=False)
    (tmp_path/'order-complete.json').write_text(json.dumps(dict(date='2024-01-02',fields=['code','data_time'],files=[dict(path=str(data),sha256=inputs.sha(data))])))
    with pytest.raises(ValueError,match='outside window'):
        inputs.compatible_raw(tmp_path,'2024-01-02',{'order':['code','data_time']})


def test_native_membership_includes_cdr_and_excludes_fund_prefix(tmp_path):
    for table in inputs.TABLES:
        data=tmp_path/f'{table}.parquet'
        pd.DataFrame(dict(code=['600001','689009','510300'])).to_parquet(data,index=False)
        (tmp_path/f'{table}-complete.json').write_text(json.dumps(dict(files=[dict(path=str(data),sha256=inputs.sha(data))])))
    assert inputs.observed_stock_codes(tmp_path)=={'600001','689009'}
