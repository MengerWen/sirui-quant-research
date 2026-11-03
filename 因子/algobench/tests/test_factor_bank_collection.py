import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_factor_bank_acceptance import verify_bank
from algobench.formal_factor_collection import FactorCollection,open_collection
from algobench.formal_factor_run_schedule import ReceiptStore,SOURCES
from algobench.formal_model328_manifest import content_hash,source_columns
from algobench.formal_production_audit import _daily_document,ProductionAuditJournal


def guard():
    events=dict(oom=0,oom_kill=0,max=0)
    return dict(git_revision='fixture',mode='systemd',exit_code=0,sentinel_exit_code=0,guard_error=None,
        killed_by_guard=False,termination_reason=None,memory_max='100G',memory_swap_max='0',cpu_quota='1600%',
        watchdog={'triggered':False},argv=['python','fixture'],business_command_timing=dict(
            schema_version='guard-business-command-timing-v1',exit_code=0,command=['python','fixture'],
            active_wall_seconds=1.,raw_wall_seconds=1.),resource_usage=dict(memory_peak_bytes=1000000,
            swap_peak_bytes=0,cpu_usage_seconds=1.,wall_seconds=1.),scope={'events_delta':events},
        parent_slice={'events_delta':events.copy()},resource_evidence={key:{'status':'observed'} for key in
            ('memory_peak_bytes','swap_peak_bytes','cpu_usage_seconds','wall_seconds')})


def bank(tmp_path,day='2026-07-01',exchange='XSHE',canonical_dates=None):
    if exchange=='XSHE':
        from algobench.formal_corrected344_manifest import load_corrected344_manifest,CURRENT_METHOD_SCOPE
        manifest=load_corrected344_manifest(CURRENT_METHOD_SCOPE);code='000001'
        science=dict(scientific_identity=dict(runtime_content_sha256='fixed-runtime',
            feature_manifest_sha256=manifest['content_sha256'],replay_parameter_binding={'fixed':True}))
    else:
        from algobench.formal_sse_production import production_manifest
        manifest=production_manifest();code='600001'
        science=dict(runtime_sha256='fixed-runtime',scope_sha256=manifest['scope_sha256'])
    root=tmp_path/('bank-'+day);hot=tmp_path/('hot-'+day)
    canonical_dates=canonical_dates or [day]
    identity=dict(revision='fixture',canonical_dates=canonical_dates,priority_dates=[],performance_policy='record_only',
        stock_keys_sha256={date:content_hash([code]) for date in canonical_dates},**science)
    store=ReceiptStore(root,hot,identity,manifest)
    store.write_json('run_identity.json',identity)
    audit=_daily_document(day,exchange,[dict(code=code,availability_reason='available',special_positive_gap_edges=0,
        nodes=10,censored_nodes=0,positive_count_numerator=2.,censored_positive_count_numerator=0.)],[])
    artifacts=[]
    for source in (*SOURCES,'model328'):
        names=([row['model_column'] for row in manifest['features']] if source=='model328' else list(source_columns(manifest,source)))
        frame=pd.DataFrame({'date':[day],'code':[code],**{name:[.25] for name in names}})
        frame[names[-1]]=np.nan
        directory=root/'panels'/source;directory.mkdir(parents=True)
        panel=directory/'panel.parquet';frame.to_parquet(panel,index=False)
        audit_path=directory/'audit.json';audit_path.write_text('{}')
        acceptance=directory/'acceptance.json'
        acceptance.write_text(json.dumps({'production_audits':[audit]} if source=='old' else {}))
        components=[dict(role=role,path=str(path),sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            for role,path in [('panel',panel),('audit',audit_path),('manifest',acceptance)]]
        artifacts+=components
        receipt=dict(date=day,source=source,status='accepted',attempt='r01',run_identity_sha256=store.identity_hash,
            columns=names,stock_keys_sha256=identity['stock_keys_sha256'][day],artifacts=components,
            business_correctness_passed=True,resource_passed=True)
        if source=='model328':
            receipt.update(date_class='ordinary',business_wall_seconds=1.,performance_passed=True,
                source_receipts={name:store.receipt_hash(day,name) for name in SOURCES})
            store.accept_completed_day(receipt,started=0.,fresh_sources=True,clock=lambda:1.)
        else:store.accept(receipt)
    view=store
    if exchange=='XSHG':
        view=SimpleNamespace(root=store.root,publisher=None,identity={**identity,'canonical_dates':[day]},identity_hash=store.identity_hash,
            manifest={'content_sha256':manifest['scope_sha256']},load=store.load,write_json=store.write_json)
    ProductionAuditJournal(view).record(day)
    def inventory(target):
        assert target==day
        for artifact in artifacts:
            assert hashlib.sha256(Path(artifact['path']).read_bytes()).hexdigest()==artifact['sha256']
        return dict(bytes=sum(Path(row['path']).stat().st_size for row in artifacts),objects=len(artifacts))
    coverage={day:dict(stock_days=1,stock_keys_sha256=identity['stock_keys_sha256'][day])}
    return store,coverage,inventory


def accept(store,coverage,inventory,exchange):
    return verify_bank(store,list(coverage),coverage,exchange=exchange,guard=guard(),
        controller_exit={'exit_codes':[0]},scope_absent=True,verify_inventory=inventory)


@pytest.mark.parametrize('exchange,count',[('XSHE',344),('XSHG',340)])
def test_complete_bank_checks_real_four_source_receipts_parquet_and_scientific_audits(tmp_path,exchange,count):
    store,coverage,inventory=bank(tmp_path,exchange=exchange)
    result=accept(store,coverage,inventory,exchange)
    assert result['columns']==count and result['stock_days']==1
    assert result['all_sources_and_merged_native_verified'] and result['monthly_scientific_audits_passed']
    assert result['days'][0]['inventory']['objects']==15


def test_three_batches_roundtrip_through_signed_collection_and_model_reader(tmp_path):
    banks=[];stores={}
    for number,day in enumerate(('2026-07-01','2026-07-02','2026-07-03'),start=1):
        store,coverage,inventory=bank(tmp_path,day)
        result=accept(store,coverage,inventory,'XSHE')
        result.update(retained_bytes=number*100,inputs_complete=dict(path='/accepted/inputs.json',sha256='a'*64),
            input_retained_bytes=1000)
        result['content_sha256']=content_hash({k:v for k,v in result.items() if k!='content_sha256'})
        digest=store.write_json('bank-acceptance.json',result)
        banks.append(dict(store=store,dates=[day],acceptance=dict(path=str(store.root/'bank-acceptance.json'),sha256=digest)))
        stores[str(store.root)]=store
    collection=FactorCollection(banks,exchange='XSHE')
    results,inputs=collection.retained_components()
    assert sum(results.values())==600 and sum(inputs.values())==1000
    index=collection.index()
    def loader(item):
        prior=stores[item['root']]
        identity=json.loads((prior.root/'run_identity.json').read_text())
        return ReceiptStore(prior.root,prior.hot_root,identity,prior.manifest)
    reopened=open_collection(json.loads(json.dumps(index)),store_loader=loader)
    from algobench.ml.szse344_data import production_days
    actual=list(production_days(reopened,None,collection.dates,collection.columns))
    assert len(actual)==3 and actual[-1][0]=='2026-07-03'
    for (_,left),(_,right) in zip(collection.iter_days(collection.dates),actual,strict=True):
        np.testing.assert_array_equal(left[collection.columns].to_numpy().view('uint64'),
            right[collection.columns].to_numpy().view('uint64'))
    with pytest.raises(ValueError,match='多个来源'):
        FactorCollection([banks[0],banks[0]],exchange='XSHE')
    with pytest.raises(ValueError,match='缺少请求日期'):
        list(collection.iter_days(['2026-07-06']))
    last=reopened.store_for('2026-07-03');receipt=last.load('2026-07-03','model328')
    panel=Path(next(row['path'] for row in receipt['artifacts'] if row['role']=='panel'))
    panel.write_bytes(panel.read_bytes()+b'changed')
    with pytest.raises(ValueError):reopened.read_day('2026-07-03')


def test_bank_rejects_failed_guard_missing_commit_and_bad_monthly_audit(tmp_path,monkeypatch):
    store,coverage,inventory=bank(tmp_path)
    failed=guard();failed['scope']['events_delta']['max']=1
    with pytest.raises(ValueError):
        verify_bank(store,list(coverage),coverage,exchange='XSHE',guard=failed,
            controller_exit={'exit_codes':[0]},scope_absent=True,verify_inventory=inventory)
    original=store.load
    monkeypatch.setattr(store,'load',lambda day,source:None if source=='depth' else original(day,source))
    with pytest.raises(ValueError,match='缺少原生来源签收'):accept(store,coverage,inventory,'XSHE')
    monkeypatch.setattr(store,'load',original)
    monthly=store.read_json('production_audits/2026-07.json');monthly['passed']=False
    store.write_json('production_audits/2026-07.json',monthly)
    with pytest.raises(ValueError,match='月度科学审计'):accept(store,coverage,inventory,'XSHE')


def test_collection_rejects_different_frozen_parameters_and_unsigned_index(tmp_path):
    first,_,_=bank(tmp_path,'2026-07-01');second,_,_=bank(tmp_path,'2026-07-02')
    second.identity['scientific_identity']['runtime_content_sha256']='changed'
    with pytest.raises(ValueError,match='科学身份不同'):
        FactorCollection([first,second],exchange='XSHE')
    with pytest.raises(ValueError,match='正式验收凭证'):
        FactorCollection([first],exchange='XSHE').index()


def test_object_collection_stages_hash_verified_parquet_in_new_bounded_hot_directory(tmp_path):
    import shutil
    original,_,_=bank(tmp_path)
    calls=[]
    def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    def read(path,*,optional=False,with_sha256=False):
        path=Path(path)
        if optional and not path.exists():return None
        value=json.loads(path.read_text())
        return (value,digest(path)) if with_sha256 else value
    def stage(source,target,*,expected_sha256,maximum_bytes):
        assert digest(source)==expected_sha256 and Path(source).stat().st_size<=maximum_bytes
        calls.append(str(source));shutil.copyfile(source,target)
    publisher=SimpleNamespace(target=lambda path:path,read_json=read,readback_sha256=digest,stage_verified=stage)
    hot=tmp_path/'bounded-readback'
    store=ReceiptStore(original.root,hot,original.identity,original.manifest,publisher=publisher)
    panel=FactorCollection([store],exchange='XSHE').read_day('2026-07-01')
    assert len(panel)==1 and len(calls)==1 and hot.is_dir() and list(hot.iterdir())==[]


def test_collection_cli_extends_signed_index_without_copying_or_rechecking_old_panels(tmp_path,monkeypatch):
    import sys
    sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))
    from build_factor_result_collection import main,load_collection
    requests=[]
    for day in ('2026-07-01','2026-07-02','2026-11-02'):
        store,coverage,inventory=bank(tmp_path,day)
        result=accept(store,coverage,inventory,'XSHE')
        digest=store.write_json('bank-acceptance.json',result)
        requests.append(dict(root=str(store.root),dates=[day],acceptance=dict(path=str(store.root/'bank-acceptance.json'),sha256=digest)))
    request=tmp_path/'request.json';request.write_text(json.dumps(dict(exchange='XSHE',banks=requests[:2])))
    first=tmp_path/'first.json';final=tmp_path/'final.json';hot=tmp_path/'collection-hot'
    assert main(['--request',str(request),'--output',str(first),'--hot-root',str(hot)])==0
    import algobench.formal_model328_sources as sources
    with monkeypatch.context() as patch:
        patch.setattr(sources,'source_panel_frame',lambda *a,**k:pytest.fail('索引扩展不应回读旧面板'))
        request.write_text(json.dumps(dict(exchange='XSHE',extend=str(first),banks=requests[2:])))
        assert main(['--request',str(request),'--output',str(final),'--hot-root',str(hot)])==0
    loaded=load_collection(final,hot_root=hot)
    assert loaded.dates==['2026-07-01','2026-07-02','2026-11-02']
    assert len(loaded.read_day('2026-11-02'))==1


@pytest.mark.parametrize('exchange',['XSHE','XSHG'])
def test_collection_index_keeps_market_specific_manifest_and_native_identity(tmp_path,exchange):
    canonical=['2026-07-01','2026-07-02'] if exchange=='XSHG' else None
    store,coverage,inventory=bank(tmp_path,exchange=exchange,canonical_dates=canonical)
    result=accept(store,coverage,inventory,exchange)
    digest=store.write_json('bank-acceptance.json',result)
    collection=FactorCollection([dict(store=store,dates=list(coverage),
        acceptance=dict(path=str(store.root/'bank-acceptance.json'),sha256=digest))],exchange=exchange)
    document=collection.index()
    assert open_collection(document,store_loader=lambda _:store).read_day('2026-07-01').shape[1] in (342,346)
    if exchange=='XSHG':
        with pytest.raises(ValueError,match='缺少日期'):collection.store_for('2026-07-02')
    document['columns'].reverse()
    document['content_sha256']=content_hash({k:v for k,v in document.items() if k!='content_sha256'})
    with pytest.raises(ValueError,match='列定义或列序'):
        open_collection(document,store_loader=lambda _:store)


def sse_joint_acceptance(stores):
    rows=[]
    for store in stores:
        day=store.identity['canonical_dates'][0];receipt=store.load(day,'model328')
        rows.append(dict(date=day,stock_days=1,receipt_sha256=store.receipt_hash(day,'model328'),
            panel_sha256=next(row['sha256'] for row in receipt['artifacts'] if row['role']=='panel'),
            special_positive_gap_edges=0,all_source_artifacts_readback_exact=True))
    value=dict(schema_version='sse-factor-campaign-final-acceptance-v1',passed=True,
        scientific_complete=True,expected_dates=len(rows),accepted_dates=[row['date'] for row in rows],
        gaps=[],stock_days=len(rows),expected_stock_days=len(rows),columns=340,days=rows,
        months={row['date'][:7]:dict(censoring={'passed':True},special_positive_gap_edges=0) for row in rows},
        all_source_artifacts_readback_exact=True,runtime_sha256=stores[0].identity['runtime_sha256'],
        scope_sha256=stores[0].identity['scope_sha256'])
    value['content_sha256']=content_hash(value)
    return value


def test_sse_joint_proof_indexes_two_banks_without_reading_old_panels(tmp_path,monkeypatch):
    stores=[bank(tmp_path,day,exchange='XSHG')[0] for day in ['2026-07-01','2026-07-02']]
    value=sse_joint_acceptance(stores)
    digest=stores[0].write_json('joint-acceptance.json',value)
    ref=dict(path=str(stores[0].root/'joint-acceptance.json'),sha256=digest)
    with monkeypatch.context() as patch:
        for store in stores:patch.setattr(store,'load',lambda *a:pytest.fail('索引不得重新回读历史因子'))
        collection=FactorCollection([dict(store=store,acceptance=ref) for store in stores],exchange='XSHG')
        index=collection.index()
        reopened=open_collection(index,store_loader=lambda item:next(s for s in stores if str(s.root)==item['root']))
    assert reopened.dates==['2026-07-01','2026-07-02']
    assert reopened.read_day('2026-07-02').shape==(1,342)


@pytest.mark.parametrize('change',['gaps','science','dates','monthly','source','raw_hash'])
def test_sse_joint_proof_requires_complete_unchanged_historical_evidence(tmp_path,change):
    store=bank(tmp_path,exchange='XSHG')[0];value=sse_joint_acceptance([store])
    if change=='gaps':value['gaps']=[{'date':'2026-07-01'}]
    if change=='science':value['runtime_sha256']='changed'
    if change=='dates':value['expected_dates']=2
    if change=='monthly':value['months']['2026-07']['censoring']['passed']=False
    if change=='source':value['days'][0]['all_source_artifacts_readback_exact']=False
    value['content_sha256']=content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    digest=store.write_json('joint-acceptance.json',value)
    ref=dict(path=str(store.root/'joint-acceptance.json'),sha256='a'*64 if change=='raw_hash' else digest)
    with pytest.raises(ValueError):FactorCollection([dict(store=store,acceptance=ref)],exchange='XSHG')


def test_sse_joint_day_receipt_is_bound_before_reading_panel(tmp_path,monkeypatch):
    store=bank(tmp_path,exchange='XSHG')[0];value=sse_joint_acceptance([store])
    value['days'][0]['receipt_sha256']='a'*64
    value['content_sha256']=content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    digest=store.write_json('joint-acceptance.json',value)
    collection=FactorCollection([dict(store=store,acceptance=dict(
        path=str(store.root/'joint-acceptance.json'),sha256=digest))],exchange='XSHG')
    import algobench.formal_model328_sources as sources
    monkeypatch.setattr(sources,'source_panel_frame',lambda *a:pytest.fail('收据不匹配不得读面板'))
    with pytest.raises(ValueError,match='原生收据'):collection.read_day('2026-07-01')
