import gzip
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import build_sse_admission_inventory as inventory
import run_sse_public340_factor_production as production
import reconcile_sse_factor_audits as reconciliation


def frozen():
    preflight=dict(dates=['2026-07-01'],members={'2026-07-01':['600000']},runtime_sha256='runtime',
        manifest={'scope_sha256':'scope'},phase_catalog_sha256='phase',revision='a'*40,
        incremental_inputs=dict(path='/input/INPUTS_COMPLETE.json',sha256='b'*64))
    value=dict(schema_version=inventory.SCHEMA,dates=preflight['dates'],stock_days=1,
        runtime_sha256='runtime',scope_sha256='scope',phase_catalog_sha256='phase',
        execution_revision='a'*40,incremental_inputs=preflight['incremental_inputs'],threshold=100,
        day_references={'2026-07-01':dict(path='/bank/admission/2026-07-01.json.gz',sha256='c'*64)},
        factor_production_accepted=False)
    value['content_sha256']=production.content_hash(value)
    return preflight,value


@pytest.mark.parametrize('change',['valid','missing','runtime','inputs','revision','count','accepted','threshold','raw_hash'])
def test_complete_inventory_binds_exact_frozen_input_and_all_days(change):
    preflight,value=frozen()
    if change=='valid':assert inventory.validate_inventory(value,preflight) is value;return
    if change=='missing':value['day_references']={}
    if change=='runtime':value['runtime_sha256']='other'
    if change=='inputs':value['incremental_inputs']={}
    if change=='revision':value['execution_revision']='d'*40
    if change=='count':value['stock_days']=2
    if change=='accepted':value['factor_production_accepted']=True
    if change=='threshold':value['threshold']=False
    if change!='raw_hash':
        value['content_sha256']=production.content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    else:value['stock_days']=2
    with pytest.raises(ValueError):inventory.validate_inventory(value,preflight)


def test_changed_stock_bytes_are_rejected_before_cached_results_or_compute(monkeypatch):
    monkeypatch.setattr(production,'stock_input_identity',lambda *a:'actual')
    item=SimpleNamespace(date='2026-07-01',code='600000',input_rows=3)
    row=dict(code='600000',input_rows=3,input_sha256='actual')
    inventory.validate_stock(item,None,row)
    for key,value in [('code','600001'),('input_rows',4),('input_sha256','changed')]:
        changed={**row,key:value}
        with pytest.raises(ValueError):inventory.validate_stock(item,None,changed)


def test_execution_snapshot_restores_exact_bytes_and_per_attempt_date_binding(tmp_path,monkeypatch):
    preflight,_=frozen();preflight['content_sha256']=production.content_hash(preflight)
    raw=json.dumps(preflight,indent=3).encode()+b'\n'
    control=tmp_path/'control';control.mkdir();(control/'preflight.json').write_bytes(raw)
    args=SimpleNamespace(control=control,output=tmp_path/'out',attempt='p01',date=['2026-07-01'],date_file=None)
    published={};records=[]
    def publish(local,remote,**kwargs):
        published[str(remote)]=local.read_bytes();return production.sha(local)
    monkeypatch.setattr(production,'publication',lambda:None)
    monkeypatch.setattr(production,'publish_file',publish)
    monkeypatch.setattr(production,'save',lambda a,p,v:records.append(v))
    ref=production.preserve_execution_preflight(args,preflight)
    assert gzip.decompress(published[ref['path']])==raw
    assert ref['raw_sha256']==production.sha(control/'preflight.json')
    assert records[0]['dates']==['2026-07-01']
    (control/'preflight.json').write_text('{}')
    with pytest.raises(ValueError):production.preserve_execution_preflight(args,preflight)


def test_incremental_formal_dispatch_requires_complete_candidate_admission():
    with pytest.raises(ValueError,match='候选准入'):
        production.run(SimpleNamespace(formal_production=True),dict(incremental_inputs={'path':'input'}))


def test_monthly_reconciliation_checks_every_commit_before_writing(monkeypatch):
    calls=[]
    class Journal:
        market='XSHG'
        def __init__(self,view):pass
        def record(self,day):calls.append(day)
    monkeypatch.setattr(reconciliation,'ProductionAuditJournal',Journal)
    days=['2026-07-01','2026-07-02','2026-08-03']
    missing=[True]
    def load(day,source):
        if missing[0] and day==days[-1] and source==reconciliation.SOURCES[-1]:return None
        return dict(completion_timing={'finalization_pending':False})
    store=SimpleNamespace(identity={'canonical_dates':days},identity_hash='identity',manifest={'scope_sha256':'scope'},
        root=Path('/bank'),publisher=None,load=load,write_json=lambda *a:None)
    with pytest.raises(ValueError):reconciliation.reconcile(store)
    assert calls==[]
    missing[0]=False
    assert reconciliation.reconcile(store)['months']==['2026-07','2026-08']
    assert calls==days
