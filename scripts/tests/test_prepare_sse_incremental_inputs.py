import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import prepare_sse_incremental_inputs as entry


@pytest.mark.parametrize('missing_phase',[False,True])
def test_input_preparation_signs_monthly_sources_and_reuses_completed_bytes(tmp_path,monkeypatch,missing_phase):
    from algobench import artifact_io
    root=entry.production.ROOT
    raw=(root/'reports/2026-10/2026-10-29-sse-17e9a303-formal-calibration-evidence/runtime_parameters.json').read_bytes()
    runtime=json.loads(raw)
    frozen=tmp_path/'runtime.json';frozen.write_bytes(raw)
    digest=hashlib.sha256(raw).hexdigest()
    seed=tmp_path/'preflight.json';seed.write_text(json.dumps(dict(runtime_sha256=digest,runtime_path=str(frozen),sources={})))
    output=tmp_path/'incremental'/'inputs'
    hot=tmp_path/'hot'; control=tmp_path/'control'
    args=SimpleNamespace(expected_revision='a'*40,output=output,hot=hot,control=control,
        campaign_output=output.parent,parent_output=tmp_path/'parent',parent_preflight=seed,
        parent_acceptance=tmp_path/'parent/final-acceptance.json',expected_parent_acceptance_sha256='parent-sha',
        start='2026-07-01',end='2026-07-02',defer_empty_phase_days=missing_phase)
    documents,artifacts,calls={},{},[]
    class Files:
        def __init__(self,root,hot,pub,**kwargs):self.root=root;self.artifacts={}
        def keep(self,path,expected=None):
            path=Path(path);actual=hashlib.sha256(path.read_bytes()).hexdigest()
            if expected is not None and actual!=expected:raise ValueError('signed input changed')
            value=dict(path=str(path),sha256=actual,bytes=path.stat().st_size)
            self.artifacts[str(path)]=value
            return value
        def existing(self,relative):
            path=self.root/relative
            if path.exists():self.keep(path);return json.loads(path.read_bytes())
        def keep_many(self,artifacts):
            return [self.keep(row['path'],row['sha256']) for row in artifacts]
        def json(self,relative,value):
            path=self.root/relative;path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps(value));return self.keep(path)
        def parquet(self,relative,frame):
            path=self.root/relative;path.parent.mkdir(parents=True,exist_ok=True)
            frame.to_parquet(path,index=False);return self.keep(path)
        def frame(self,ref,*,columns=None):
            self.keep(ref['path'],ref['sha256']);return pd.read_parquet(ref['path'],columns=columns)
    publisher=SimpleNamespace(read_json=lambda path,**kwargs:documents.get(str(path)))
    def publish(source,target,**kwargs):documents[str(target)]=json.loads(Path(source).read_bytes())
    def fetch(table,*,day,telemetry):
        calls.append((table,day));telemetry(dict(query_count=1))
        common=dict(date=[day],order_book_id=['600000.XSHG'])
        if table=='instrument_daily':common.update(exchange=['XSHG'],name=['sample'],status=['Active'],
            board_type=['Main'],special_type=['Normal'],listed_date=['1999-11-10'],de_listed_date=[''])
        elif table=='daily_bar':common.update(volume=['100'],num_trades=['10'])
        elif table=='st_status':common['is_st']=['0']
        else:common['circulation_a']=['1000']
        return pd.DataFrame(common)
    monkeypatch.setattr(entry,'RetainedInputs',Files)
    monkeypatch.setattr(entry.production,'revision',lambda _:None)
    monkeypatch.setattr(entry.production,'publication',lambda:publisher)
    monkeypatch.setattr(entry.production,'RUNTIME_SHA',digest)
    monkeypatch.setattr(entry,'observe_scope_resources',lambda:dict(cpu_cores=16,memory_max_bytes=100*1024**3))
    baseline=dict(account='wenjie',runtime_sha256=digest,root=str(args.parent_output),quota_bytes=644245094400,
        baseline_account_bytes=350198229072,migration_peak_bytes=8589934592,content_sha256='parent')
    monkeypatch.setattr(entry,'capacity',lambda _:dict(parent_baseline=baseline,
        carried_baseline_bytes=baseline['baseline_account_bytes']+60_000_000_000,
        parent_capacity={'acceptance_sha256':args.expected_parent_acceptance_sha256,'observed_epoch':len(calls)}))
    monkeypatch.setattr(artifact_io,'publish_file',publish)
    monkeypatch.setattr(entry,'fetch_l1_day',fetch)
    monkeypatch.setattr(entry,'l2_readiness',lambda day,bars,**kwargs:dict(date=day))
    def phase_source(day,codes,**kwargs):
        if missing_phase and day=='2026-07-02' and not kwargs.get('clock_rules'):
            return pd.DataFrame(columns=['code','mdtime','tradingphasecode']),dict(date=day,
                source='l2.snapshot',rows=0,pages=[dict(read_rows=0)],history_probe_pages=[dict(read_rows=0)])
        return pd.DataFrame(dict(code=codes,mdtime=[93000000]*len(codes),tradingphasecode=[3]*len(codes))),{}
    monkeypatch.setattr(entry,'load_sse_phase_codes',phase_source)
    monkeypatch.setattr(entry,'validate_sse_runtime',lambda _:dict(bundle=runtime['structural_calibration']))
    checked=entry.validate_inputs
    def validate(value,**kwargs):
        from copy import deepcopy
        copied=deepcopy(value)
        copied['phase_root']='/home/wenjie/hdd-store/outputs/sirui/synthetic/inputs/phases'
        for day,record in copied['phase_catalog']['days'].items():
            record['path']=copied['phase_root']+'/'+day+'/phases.parquet'
        copied['content_sha256']=entry.content_hash({k:v for k,v in copied.items() if k!='content_sha256'})
        return checked(copied,**kwargs)
    monkeypatch.setattr(entry,'validate_inputs',validate)
    result=entry.prepare(args)
    assert result['dates']==(['2026-07-01'] if missing_phase else ['2026-07-01','2026-07-02'])
    assert result['stock_days']==(1 if missing_phase else 2)
    assert result['requested_dates']==['2026-07-01','2026-07-02']
    assert result['pending_dates']==(['2026-07-02'] if missing_phase else [])
    assert result['requested_scope_complete'] is not missing_phase
    assert len(calls)==8 and result['additional_stock_metadata']=={}
    assert result['identity']['fetched_at']
    assert frozen.read_bytes()==raw
    assert len(result['months']['2026-07']['artifacts'])==7
    # 从保留的月断点恢复时，新的盘点观察时间不改变第一次固定的账户基数。
    (output/'INPUTS_COMPLETE.json').unlink()
    resumed=entry.prepare(args)
    assert resumed['dates']==result['dates'] and len(calls)==8
    assert entry.prepare(args)==resumed and len(calls)==8
    if missing_phase:
        args.defer_empty_phase_days=False
        with pytest.raises(ValueError,match='阶段源缺口'):entry.prepare(args)
        args.defer_empty_phase_days=True
        partial_bytes=(output/'INPUTS_COMPLETE.json').read_bytes()
        mapping=tmp_path/'clocks.json';mapping.write_text(json.dumps(dict(complete=True,
            source_path='/verified/clock-map.json',source_sha256='c'*64,
            days={'2026-07-02':{'SSE_VENDOR_RECEIVE_DATE_PLUS_HHMMSS|batch':8}})))
        args.resolve_pending_phases=True;args.phase_clock_map=mapping
        resolved=entry.prepare(args)
        assert resolved['dates']==result['requested_dates'] and resolved['pending_dates']==[]
        assert resolved['stock_days']==2 and resolved['requested_scope_complete']
        assert resolved['phase_catalog']['days']['2026-07-01']==resumed['phase_catalog']['days']['2026-07-01']
        assert len(calls)==8 and (output/'INPUTS_COMPLETE.json').read_bytes()==partial_bytes
        assert entry.prepare(args)==resolved
    signed=Path(next(item['path'] for item in result['artifacts'] if item['path'].endswith('.parquet')))
    signed.write_text('changed')
    with pytest.raises(ValueError,match='signed input changed'):entry.prepare(args)


def test_capacity_carries_parent_recovery_bytes_and_rechecks_account_growth(tmp_path,monkeypatch):
    import cleanup_s3_retired_trials
    baseline=dict(account='wenjie',root=str(tmp_path/'parent'),quota_bytes=644245094400,
        runtime_sha256=entry.production.RUNTIME_SHA,baseline_account_bytes=350198229072,
        additional_account_reserve_bytes=110000000000,migration_peak_bytes=8589934592,
        fault_reserve_bytes=64000000000)
    baseline['content_sha256']=entry.content_hash(baseline)
    account=dict(size=218000000000,details=dict(quota=dict(quota=baseline['quota_bytes'])))
    accepted=dict(passed=True,scientific_complete=True,expected_dates=601,accepted_dates=list(range(601)),
        gaps=[],stock_days=1370521,runtime_sha256=entry.production.RUNTIME_SHA,
        all_source_artifacts_readback_exact=True)
    accepted['content_sha256']=entry.content_hash(accepted)
    def read(path,**kwargs):return (accepted,'accepted-sha') if kwargs.get('with_sha256') else baseline
    monkeypatch.setattr(entry.production,'publication',lambda:SimpleNamespace(read_json=read))
    monkeypatch.setattr(cleanup_s3_retired_trials,'client',lambda _:SimpleNamespace(account=lambda:account))
    calls=[]
    def parent_storage(*args):
        calls.append(1)
        return dict(persistent_bytes=20_000_000_000,persistent_objects=100,hot_bytes=0)
    monkeypatch.setattr(entry.production,'check_storage',parent_storage)
    def reject_payload_scan(*args):
        raise AssertionError('父成果空间核对只需要对象大小，不读取签收载荷')
    monkeypatch.setattr(entry.production,'formal_capacity',reject_payload_scan)
    monkeypatch.setattr(entry,'quota',lambda:dict(available_bytes=3*1024**3))
    args=SimpleNamespace(parent_output=tmp_path/'parent',parent_acceptance=tmp_path/'accepted.json',
        hot=tmp_path/'hot',control=tmp_path/'control',expected_parent_acceptance_sha256='accepted-sha')
    value=entry.capacity(args)
    assert value['carried_baseline_bytes']==baseline['baseline_account_bytes']+80_000_000_000
    assert value['parent_capacity']['reusable_signed_artifact_bytes']==0
    assert value['parent_capacity']['signed_capacity_credit_claimed'] is False
    assert entry.capacity(args)['carried_baseline_bytes']==value['carried_baseline_bytes'] and len(calls)==1
    args.campaign_output=tmp_path/'incremental'
    fixed=dict(root=str(args.campaign_output),parent_baseline_sha256=baseline['content_sha256'],
        baseline_account_bytes=value['carried_baseline_bytes']+1024**3,
        account='wenjie',runtime_sha256=entry.production.RUNTIME_SHA,quota_bytes=baseline['quota_bytes'],
        parent_capacity=value['parent_capacity'])
    fixed['content_sha256']=entry.content_hash(fixed)
    monkeypatch.setattr(entry.production,'publication',lambda:SimpleNamespace(read_json=lambda path,**kwargs:
        fixed if path==args.campaign_output/'ACCOUNT_CAPACITY_BASELINE.json' else read(path,**kwargs)))
    assert entry.capacity(args)['carried_baseline_bytes']==fixed['baseline_account_bytes']
    resumed=SimpleNamespace(**{k:v for k,v in vars(args).items() if not k.startswith('_')})
    assert entry.capacity(resumed)['parent_capacity']['reused_parent_inventory'] is True
    assert len(calls)==1
    account['size']=baseline['quota_bytes']-1
    with pytest.raises(ValueError,match='容量准入'):entry.capacity(args)
    fixed['parent_capacity']['acceptance_sha256']='changed'
    fixed['content_sha256']=entry.content_hash({k:v for k,v in fixed.items() if k!='content_sha256'})
    with pytest.raises(ValueError,match='父成果'):
        entry.capacity(SimpleNamespace(**{k:v for k,v in vars(args).items() if not k.startswith('_')}))
