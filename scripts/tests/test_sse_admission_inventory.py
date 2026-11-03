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
from verify_sse_admission_descriptors import compare_stocks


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


def test_descriptor_reuse_keeps_true_execution_revision_and_rejects_changed_science(monkeypatch):
    import copy
    import inspect_sse_factor_admission as inspector
    expected=dict(execution_revision='b'*40,date='2026-07-01',runtime_sha256='runtime')
    value=dict(schema_version=inspector.SCHEMA,identity={**expected,'execution_revision':'a'*40},
        date=expected['date'],stocks=[dict(code='600000',status='excluded',input_rows=0,
            candidate_edges=0,f40_maximum_side_edges=0,f40_retained_candidates=0)],
        factor_production_accepted=False,parameters_reestimated=False,raw_three_tables_persisted=False)
    value['content_sha256']=production.content_hash(value);original=copy.deepcopy(value)
    monkeypatch.setattr(inspector,'descriptor_execution_compatible',lambda old,new:True)
    assert inspector.checked_descriptor(value,expected,['600000']) is value
    assert value==original
    with pytest.raises(ValueError):inspector.checked_descriptor(value,{**expected,'runtime_sha256':'other'},['600000'])
    monkeypatch.setattr(inspector,'descriptor_execution_compatible',lambda old,new:False)
    with pytest.raises(ValueError,match='计算源码改变'):inspector.checked_descriptor(value,expected,['600000'])


def test_descriptor_execution_compatibility_uses_actual_git_sources(tmp_path,monkeypatch):
    import subprocess
    import inspect_sse_factor_admission as inspector
    def git(*args):
        return subprocess.check_output(['git',*args],cwd=tmp_path,text=True).strip()
    git('init','-q');git('config','user.name','test');git('config','user.email','test@example.invalid')
    for relative in ('因子/algobench/src/math.py','lv2_snapshot_workspace/src/source.py',
            'lv2_snapshot_workspace/src/snapshot/bounded_page_io.py',
            '因子/lowlat/src/math.py','PLAN/factor_preregister_intraday_open5m_raw_bank_v7.yaml',
            'scripts/run_sse_public340_factor_production.py'):
        path=tmp_path/relative;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('value=1\n')
    path=tmp_path/'scripts/inspect_sse_factor_admission.py'
    path.write_text('def calculate():return 1\ndef checked_descriptor():return 1\n')
    def commit():
        git('add','.');git('-c','commit.gpgsign=false','commit','-q','-m','fixture');return git('rev-parse','HEAD')
    source=commit();path.write_text('def calculate():return 1\ndef checked_descriptor():return 2\n');target=commit()
    monkeypatch.setattr(production,'ROOT',tmp_path)
    assert inspector.descriptor_execution_compatible(source,target)
    transport=tmp_path/'lv2_snapshot_workspace/src/snapshot/bounded_page_io.py'
    transport.write_text('value=2\n');transport_changed=commit()
    assert inspector.descriptor_execution_compatible(source,transport_changed)
    training=tmp_path/'因子/algobench/src/algobench/ml/cohort_scheduler.py'
    training.parent.mkdir(parents=True);training.write_text('value=1\n');training_added=commit()
    assert inspector.descriptor_execution_compatible(source,training_added)
    path.write_text('def calculate():return 2\ndef checked_descriptor():return 2\n');changed=commit()
    assert not inspector.descriptor_execution_compatible(source,changed)


def test_plain_input_projection_keeps_computations_and_requires_identity_recovery_branch():
    import ast
    from inspect_sse_factor_admission import plain_input_tree
    source="def calculate(item):\n return score(item)\n"
    wrapped="def calculate(item):\n return score(recovered_inputs(item,preflight))\n"
    assert plain_input_tree(ast.parse(source))==plain_input_tree(ast.parse(wrapped))
    assert plain_input_tree(ast.parse(source))!=plain_input_tree(ast.parse(wrapped.replace('score(','other_score(')))
    with pytest.raises(ValueError,match='恒等合同'):
        plain_input_tree(ast.parse("def recovered_inputs(items,preflight):\n recovery=preflight.get('trade_side_recovery')\n if recovery is None:return altered(items)\n"))
    valid="def recovered_inputs(items,preflight):\n recovery=preflight.get('trade_side_recovery')\n if recovery is None:return items\n from algobench.sse_trade_side_recovery import recover_stock\n return (recover_stock(item,recovery['policy']) for item in items)\n"
    plain_input_tree(ast.parse(valid))
    with pytest.raises(ValueError,match='恒等合同'):
        plain_input_tree(ast.parse(valid.replace("recovery['policy']","other_policy")))


def test_changed_stock_bytes_are_rejected_before_cached_results_or_compute(monkeypatch):
    monkeypatch.setattr(production,'stock_input_identity',lambda *a:'actual')
    item=SimpleNamespace(date='2026-07-01',code='600000',input_rows=3)
    row=dict(code='600000',input_rows=3,input_sha256='actual')
    inventory.validate_stock(item,None,row)
    for key,value in [('code','600001'),('input_rows',4),('input_sha256','changed')]:
        changed={**row,key:value}
        with pytest.raises(ValueError):inventory.validate_stock(item,None,changed)


@pytest.mark.parametrize('change',['value','dtype','null','multiplicity'])
def test_stock_validation_restores_exact_reference_sequence_and_preserves_duplicate_rows(change):
    import pandas as pd
    from dataclasses import dataclass
    from snapshot.scheduler import CodeDayInput
    @dataclass
    class Phase:
        present:bool=True
        excluded:bool=False
    phase=Phase()
    order=pd.DataFrame(dict(seq=[1,2,2],qty=[10,20,20]))
    trade=pd.DataFrame(dict(seq=[3],qty=[1]))
    cancel=trade.iloc[:0].copy()
    item=CodeDayInput('2026-07-03','600773',order,trade,cancel)
    row=dict(code=item.code,input_rows=item.input_rows,input_sha256=production.stock_input_identity(item,phase))
    order_reference=item.order
    item.order.iloc[:]=item.order.iloc[[1,2,0]].to_numpy()
    inventory.validate_stock(item,phase,row)
    assert item.order is order_reference
    assert production.stock_input_identity(item,phase)==row['input_sha256']
    assert len(item.order)==3 and item.order.seq.tolist()==[1,2,2]
    if change=='value':item.order.loc[0,'qty']=11
    if change=='dtype':item.order['qty']=item.order.qty.astype(float)
    if change=='null':item.order.loc[0,'qty']=float('nan')
    if change=='multiplicity':item.order.drop(index=2,inplace=True)
    with pytest.raises(ValueError,match='实际股票输入'):inventory.validate_stock(item,phase,row)


@pytest.mark.parametrize('change',['valid','codes','status','rows','kernel','f40_positive','f40_maximum','f40_candidates','missing'])
def test_descriptor_qualification_checks_actual_full_scoring_candidate_counts(change):
    left=dict(code='600000',status='described',input_rows=3,candidate_edges=5,
        f40_maximum_side_edges=2,f40_retained_candidates=3,f40_sides=[{'candidate_edges':7}])
    right=dict(code='600000',status='computed',input_rows=3,
        pair_counts={'pair_reduction_accepted_pair_rows':5},
        f40_candidate_workload=dict(candidate_edges=7,positive_edges=3,maximum_side_edges=2))
    if change=='valid':compare_stocks([left],[right]);return
    if change=='codes':right['code']='600001'
    if change=='status':right['status']='no_evidence'
    if change=='rows':right['input_rows']=4
    if change=='kernel':right['pair_counts']['pair_reduction_accepted_pair_rows']=6
    if change=='f40_positive':right['f40_candidate_workload']['positive_edges']=4
    if change=='f40_maximum':right['f40_candidate_workload']['maximum_side_edges']=3
    if change=='f40_candidates':right['f40_candidate_workload']['candidate_edges']=8
    if change=='missing':right['f40_candidate_workload']=None
    with pytest.raises(ValueError):compare_stocks([left],[right])


@pytest.mark.parametrize('formal',[False,True])
def test_descriptor_verification_reads_native_diagnostics_and_creates_fresh_readback(tmp_path,monkeypatch,formal):
    import pandas as pd
    import verify_sse_admission_descriptors as verifier
    day='2024-02-22';revision='a'*40;code='600000'
    root=tmp_path/'primary';hot=tmp_path/'new-hot';descriptor=tmp_path/'descriptor'
    panel=tmp_path/'panel.parquet'
    pd.DataFrame(dict(date=[day],code=[code],factor=[float('nan')])).to_parquet(panel,index=False)
    preflight=dict(revision=revision,dates=[day],formal_production=formal,
        members={day:[code]},manifest={'features':[{'model_column':'factor'}]})
    preflight['content_sha256']=production.content_hash(preflight)
    stock=dict(code=code,status='no_evidence',input_rows=0,candidate_edges=0)
    clock=dict(stock_sources={},stock_rows={},content_sha256='clock')
    values={str(root/'preflight.json'):preflight,
        str(root/'complete.json'):dict(revision=revision,passed=True,dates=[day],accepted=[dict(reused=False)]),
        str(root/'factor-bank/run_identity.json'):{},
        str(descriptor/'admission'/(day+'.json.gz')):dict(stocks=[stock],clock=dict(path=str(descriptor/'clock.json'),sha256='sha')),
        str(root/'clocks'/day/'clock.json'):clock,str(descriptor/'clock.json'):clock,
        str(root/'factor-bank/stock_diagnostics'/(day+('.json.gz' if formal else '.json'))):dict(stocks=[stock])}
    class Publication:
        def read_json(self,path,*,with_sha256=False):
            value=values[str(path)]
            return (value,'sha') if with_sha256 else value
        def stage_verified(self,path,local,**kwargs):
            local.write_bytes(panel.read_bytes())
    pub=Publication()
    class Store:
        def __init__(self,root,hot,identity,manifest,*,publisher):
            self.root,self.hot_root,self.publisher=root,hot,publisher
        def load(self,*args):return dict(artifacts=[dict(role='panel',path='primary-panel',sha256='sha')])
        def receipt_hash(self,*args):return 'receipt'
        def read_json(self,path):return pub.read_json(self.root/path)
    monkeypatch.setattr(production,'revision',lambda expected:None)
    monkeypatch.setattr(production,'publication',lambda:pub)
    monkeypatch.setattr(production,'production_manifest',lambda:{})
    monkeypatch.setattr(production,'save',lambda args,path,value:value)
    monkeypatch.setattr(verifier,'ReceiptStore',Store)
    monkeypatch.setattr(verifier,'day_identity',lambda *args:{})
    monkeypatch.setattr(verifier,'checked_descriptor',lambda *args:None)
    result=verifier.verify(SimpleNamespace(expected_revision=revision,production_output=root,
        descriptor_output=descriptor,hot=hot,control=tmp_path/'control',output=tmp_path/'out'))
    assert result['status']=='accepted' and result['stock_days']==1
    assert (hot/'readback').is_dir() and not list((hot/'readback').iterdir())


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


def test_monthly_cutoff_preserves_bank_identity_and_does_not_require_removed_date(monkeypatch):
    calls=[];views=[]
    class Journal:
        market='XSHG'
        def __init__(self,view):views.append(view)
        def record(self,day):calls.append(day)
    monkeypatch.setattr(reconciliation,'ProductionAuditJournal',Journal)
    canonical=['2026-10-30','2026-11-02']
    def load(day,source):
        assert day=='2026-10-30'
        return dict(completion_timing={'finalization_pending':False})
    store=SimpleNamespace(identity={'canonical_dates':canonical},identity_hash='unchanged',
        manifest={'scope_sha256':'scope'},root=Path('/bank'),publisher=None,load=load,write_json=lambda *a:None)
    result=reconciliation.reconcile(store,['2026-10-30'])
    assert result['dates']==calls==['2026-10-30']
    assert store.identity['canonical_dates']==canonical
    assert views[0].identity_hash=='unchanged' and views[0].identity['canonical_dates']==['2026-10-30']
    with pytest.raises(ValueError):reconciliation.reconcile(store,['2026-11-03'])
