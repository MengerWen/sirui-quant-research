import concurrent.futures,datetime,hashlib,io,json,pathlib,subprocess,sys,time
import numpy as np
import pyarrow.parquet as pq
repo=pathlib.Path('/home/wenjie/src/sirui-quant-research')
sys.path.insert(0,str(repo/'因子/algobench/src'))
from algobench.formal_preregister_loader import load_count_proxy_registry
from algobench.ml.artifacts import atomic_write_json
control=pathlib.Path(__file__).parent
base='quota/wenjie/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02'
mount=pathlib.Path('/home/wenjie/hdd-store')
started=time.monotonic()
def read(key):
    return subprocess.check_output(['mc','cat',key],stderr=subprocess.PIPE,timeout=90)
def sha(b):return hashlib.sha256(b).hexdigest()
def bound(identity):
    p=pathlib.Path(identity['path']);relative=p.relative_to(mount)
    key='quota/wenjie/'+relative.as_posix()
    if not key.startswith(base+'/'):raise ValueError('Artifact escapes frozen output root')
    b=read(key)
    if sha(b)!=identity['file_sha256']:raise ValueError('Artifact hash differs: '+key)
    return b
identity_bytes=read(base+'/run_identity.json')
assert sha(identity_bytes)=='127594d97ba967278bf6419737eccf553237194d83a31a84e57f6006d0359915'
identity=json.loads(identity_bytes);dates=identity['dates'];assert len(dates)==601 and dates==sorted(set(dates))
registry_path=repo/'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml'
assert sha(registry_path.read_bytes())==identity['registry_sha256']
registry=load_count_proxy_registry(registry_path);columns=list(registry.factor_ids)
assert len(columns)==288 and len(registry.formal_factor_ids)==284
runtime=json.loads(read('quota/wenjie/outputs/sirui/calibration-benchmarks/frozen-parameters-200-b086eab-r19/runtime_parameters.json'))
assert runtime['bundle_content_sha256']==identity['runtime_content_sha256']=='40513893b34f31abf82ea5c7e54aa5d3be15456169e05ef0a52cd84f68826f27'
assert runtime['kernel_calibration']['dates']==dates
atomic_write_json(control/'progress.json',dict(phase='verifying_final_outputs',verified_dates=0,total_dates=601))
def verify(day):
    key=base+'/derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0935/date='+day+'/retention.json'
    rb=read(key);r=json.loads(rb);d=r['day_commit']
    assert r['date']==d['date']==day and r['full_order_validation'] is True
    assert d['status']=='success' and d['formal_columns']==columns
    assert d.get('pending_calibration_specification_count',0)==0
    assert all(r['quality_checks'][k]['passed'] for k in ['context_projection','purpose_projection','state_projection'])
    codes=list(r['expected_codes']);assert len(codes)==len(set(codes)) and codes==d['expected_codes']
    b=bound(r['factor_panel']);t=pq.read_table(io.BytesIO(b),columns=['date','code',*columns]);f=t.to_pandas()
    assert not f.duplicated(['date','code']).any()
    assert set(f['date'].astype(str))=={day} and sorted(f['code'].astype(str).str.zfill(6))==sorted(codes)
    assert r['factor_panel']['file_sha256']==d['panel_parquet_sha256']
    values=f[columns].to_numpy(dtype=float);assert not np.isinf(values).any()
    finite=np.isfinite(values);assert (np.abs(values[finite])<=1+1e-12).all()
    for _,statuses in d['factor_status_counts'].items():
        assert statuses.get('skipped',0)==d['no_evidence_stock_count']
        assert all(n==0 for status,n in statuses.items() if status not in {'computed','skipped'})
    ab=bound(r['l2_availability']['parquet']);am=bound(r['l2_availability']['manifest']);av=pq.read_table(io.BytesIO(ab)).to_pandas();metadata=json.loads(am)
    assert metadata['status']=='success' and metadata['date']==day and metadata['parquet_sha256']==sha(ab)==d['availability_parquet_sha256']
    assert not av.duplicated(['date','code']).any() and set(av['date'].astype(str))=={day}
    assert sorted(av['code'].astype(str).str.zfill(6))==sorted(d['available_codes'])
    assert set(d['available_codes']).isdisjoint(d['no_evidence_codes'])
    assert set(d['available_codes'])|set(d['no_evidence_codes'])==set(codes)
    return dict(date=day,rows=len(f),factor_columns=len(columns),formal_columns=284,diagnostic_columns=4,finite_values=int(finite.sum()),panel=r['factor_panel'],receipt_object_key=key,receipt_sha256=sha(rb),availability=r['l2_availability'],full_order_validation=True,registry_hash=d['registry_hash'],frozen_gate_bundle_hash=d['frozen_gate_bundle_hash'],factor_window_spec_hash=d['factor_window_spec_hash'])
rows=[];errors=[]
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    futures={pool.submit(verify,day):day for day in dates}
    for future in concurrent.futures.as_completed(futures):
        try:rows.append(future.result())
        except Exception as exc:errors.append(dict(date=futures[future],error_type=type(exc).__name__,error=str(exc)))
        n=len(rows)+len(errors)
        if n%10==0 or n==601:
            progress=dict(phase='verifying_final_outputs',checked_dates=n,verified_dates=len(rows),failed_dates=len(errors),total_dates=601,wall_seconds=time.monotonic()-started)
            atomic_write_json(control/'progress.json',progress);print(json.dumps(progress),flush=True)
rows.sort(key=lambda r:r['date'])
contracts={k:sorted({r[k] for r in rows}) for k in ['registry_hash','frozen_gate_bundle_hash','factor_window_spec_hash']}
passed=not errors and [r['date'] for r in rows]==dates and all(len(v)==1 for v in contracts.values())
summary=dict(schema_version='open5m-frozen-output-finalization-v1',passed=passed,data_acceptance_passed=passed,total_dates=601,verified_dates=len(rows),total_panel_rows=sum(r['rows'] for r in rows),formal_column_count=284,diagnostic_column_count=4,run_identity_sha256=sha(identity_bytes),runtime_content_sha256=identity['runtime_content_sha256'],business_revision=identity['business_revision'],verification_revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=repo,text=True).strip(),first_date=dates[0],last_date=dates[-1],contracts=contracts,errors=errors,checked_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),wall_seconds=time.monotonic()-started,source_production_exit_code=124,source_production_guard_passed=False,performance_acceptance_claimed=False,calibration_performed=False,factor_recomputation_performed=False,labels_built=False,scope='Frozen daily panels, availability, content hashes, scorer states, and completed full-order audit receipts. Prior detailed F40 matching validation is reused; production guard exit failure remains recorded.')
atomic_write_json(control/'daily_artifact_identities.json',rows);atomic_write_json(control/'result.json',summary);print(json.dumps(summary),flush=True)
raise SystemExit(0 if passed else 1)
