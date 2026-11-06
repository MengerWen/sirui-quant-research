"""发布和运行已批准的B6第一段；完成后固定停在await_stage2_approval。"""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import gzip
import hashlib
import inspect
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid

import _bootstrap
import pyarrow as pa

from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.cohort_scheduler import run_cohort_queue
from algobench.ml.szse344_b6 import allocate_stage2, HORIZONS
from algobench.ml.szse344_contract import immutable_json, load_contract, V2_CONFIG, require_authorization
from algobench.ml.szse344_dataset_cache import DatasetCache
from algobench.ml.szse344_runtime import NativePath, sha256
from algobench.ml.szse344_search import summarize_development, training_units
from algobench.ml.szse344_stage1 import (stage1_manifest, dispatch_order, verify_unit,
    first_stage_projection, method_results, ranking_regression_comparison)
from algobench.ml.szse344_stopping import summarize_audits
from cleanup_s3_retired_trials import client
from benchmark_szse344 import coordination_lock
from measure_szse344_search_design import restore_current_weights
import measure_szse344_cohort_queue as queue
import measure_szse344_learning_rates as v4
import project_szse344_b6 as costs

REPO = Path(__file__).resolve().parents[1]
TASK = 'szse344-b6-stage1-20261105-01a1a9ba'
CONTROL = Path('/home/wangly/.local/state/sirui')/TASK
HOT = Path('/tmp/wangly-'+TASK)
OUTPUT = Path('/home/wangly/hdd-store/outputs/sirui')/TASK
LIMIT = 43200
PERSISTENT_LIMIT = (3<<30)+(256<<20)
CAPACITY_FLOOR = 494517538071
RESIDENT_MODELS = 24


def encoded(value):
    return (json.dumps(value,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(',',':'))+'\n').encode()


def payload(result):
    keys=('schema','status','manifest_hash','unit_id','records','checkpoint_curve',
          'stopped_iteration','stop_reason','stopping_rule','protection_a')
    return {k:result[k] for k in keys}


def block_lookup(blocks):
    return lambda day:blocks[str(day)]


def stage_clock(plan, control=CONTROL):
    path=control/'clock.json'
    if not path.exists():
        immutable_json(path,dict(started_epoch=time.time(),plan_hash=logical_hash(plan),limit_seconds=LIMIT))
    clock=json.loads(path.read_text())
    if clock['plan_hash'] not in (logical_hash(plan),plan.get('initial_plan_hash')):
        raise ContractError('Cumulative stage clock belongs to another plan')
    return clock


def manifest_coverage(manifests):
    fields=('horizon','stage','input_hash','fold_indices','candidates','stopping_rule','stop_after')
    return [{k:m[k] for k in fields} for m in manifests]


def science_equivalence(previous_revision):
    prefix='因子/algobench/src/algobench/'
    paths=[prefix+'ml/szse344_*.py',prefix+'ml/open5m_330_*.py',prefix+'ml/bootstrap.py',
        prefix+'ml/contracts.py',prefix+'signal_horizon.py','因子/algobench/configs/szse344_multih_v2.yaml',
        '因子/algobench/configs/intraday_ml_open5m_330_lightgbm_v1.yaml','scripts/run_szse344_multih.py']
    changed=subprocess.check_output(['git','diff','--name-only',previous_revision,'HEAD','--',*paths],cwd=REPO,text=True)
    if changed.strip():raise ContractError('Predecessor scientific sources differ: '+changed)
    return dict(previous_revision=previous_revision,checked_paths=paths,changed_scientific_paths=[])


def rebind_unit(job, science, source_manifest, expected_folds):
    source_unit=next((u for u in training_units(source_manifest) if u['unit_id']==job['id']),None)
    if source_unit!=job['unit'] or manifest_coverage([source_manifest])!=manifest_coverage([job['manifest']]):
        raise ContractError('Predecessor unit coverage differs')
    verify_unit(source_manifest,source_unit,science,expected_folds)
    view=dict(science,manifest_hash=job['manifest_hash'])
    verify_unit(job['manifest'],job['unit'],view,expected_folds)
    return view


def cumulative_cores(prior_rounds, current_cpu, current_wall):
    cpu=current_cpu+sum(r['resources']['cpu_seconds'] for r in prior_rounds)
    wall=current_wall+sum(r['resources']['wall_seconds'] for r in prior_rounds)
    return cpu/wall


class CpuLedger:
    def __init__(self, candidate_units, check=lambda:None, *, resident_limit=RESIDENT_MODELS):
        self.candidates=candidate_units;self.check=check;self.lock=threading.Lock()
        self.values=defaultdict(lambda:dict(native_cpu_seconds=0.,evaluation_cpu_seconds=0.,resident_wait_seconds=0.))
        self.slots=threading.BoundedSemaphore(resident_limit)
        self.current_models=0;self.peak_models=0;self.created_models=0

    def add(self, unit, field, value):
        with self.lock:self.values[unit][field]+=value

    def event(self, kind, **fields):
        if kind=='evaluation_process':
            self.add(self.candidates[fields['candidate_id']],'evaluation_cpu_seconds',fields['cpu'])

    def path_factory(self):
        ledger=self
        class MeteredPath(NativePath):
            def __init__(self, contract, candidate, train, validation, **kwargs):
                self.meter_unit=ledger.candidates[candidate['candidate_id']]
                self.meter_closed=False;wait=time.monotonic()
                while not ledger.slots.acquire(timeout=1):ledger.check()
                with ledger.lock:
                    ledger.current_models+=1;ledger.created_models+=1
                    ledger.peak_models=max(ledger.peak_models,ledger.current_models)
                ledger.add(self.meter_unit,'resident_wait_seconds',time.monotonic()-wait)
                started=time.thread_time()
                try:super().__init__(contract,candidate,train,validation,memory_limit=80<<30,**kwargs)
                except BaseException:
                    with ledger.lock:ledger.current_models-=1
                    ledger.slots.release();raise
                finally:ledger.add(self.meter_unit,'native_cpu_seconds',time.thread_time()-started)

            def advance(self, iteration):
                start=time.thread_time()
                try:return super().advance(iteration)
                finally:ledger.add(self.meter_unit,'native_cpu_seconds',time.thread_time()-start)

            def advance_rounds(self, iteration):
                start=time.thread_time()
                try:return super().advance_rounds(iteration)
                finally:ledger.add(self.meter_unit,'native_cpu_seconds',time.thread_time()-start)

            def close(self):
                if not self.meter_closed:
                    self.meter_closed=True
                    try:super().close()
                    finally:
                        with ledger.lock:ledger.current_models-=1
                        ledger.slots.release()
        return MeteredPath

    def completed(self, identity, result):
        with self.lock:row=dict(self.values[identity])
        row['cohort_thread_cpu_seconds']=result['cohort_thread_cpu_seconds']
        row['raw_cpu_seconds']=sum(row[k] for k in ('native_cpu_seconds','evaluation_cpu_seconds','cohort_thread_cpu_seconds'))
        row.update(wall_seconds=result['wall_seconds'],model_rounds=result['model_rounds'])
        return row


class Store:
    def __init__(self, root=None, control=None, hot=HOT):
        identity=load_contract(V2_CONFIG).contract_hash()
        root=OUTPUT/'implementations'/identity if root is None else root
        control=CONTROL/'implementations'/identity if control is None else control
        self.root,self.control,self.hot=Path(root),Path(control),Path(hot)
        self.objects=client('wangly');self.published_bytes=0;self.publish_lock=threading.Lock()
        self.control.mkdir(parents=True,exist_ok=True)
        (self.hot/'reads').mkdir(parents=True,exist_ok=True)

    def absent(self, path):
        return self.objects.absent(Path(path).relative_to('/home/wangly/hdd-store').as_posix())

    def publish(self, local, target):
        with self.publish_lock:return self._publish(local,target)

    def _publish(self, local, target):
        pub=ObjectPublication.for_path(target);digest=sha256(local)
        if self.absent(target):
            if self.published_bytes+local.stat().st_size>PERSISTENT_LIMIT:
                raise ContractError('First-stage persistent envelope exceeded')
            pub.upload(local,target);self.published_bytes+=local.stat().st_size
        if pub.readback_sha256(target)!=digest:raise ContractError('Published object content differs')
        return dict(path=str(target),sha256=digest,bytes=local.stat().st_size)

    def put(self, relative, document):
        local=self.control/relative
        immutable_json(local,document)
        return self.publish(local,self.root/relative)

    def read(self, relative):
        return ObjectPublication.for_path(self.root).read_json(self.root/relative)

    def unit(self, job, result, measured, expected_folds):
        science=payload(result)
        verify_unit(job['manifest'],job['unit'],science,expected_folds)
        directory=self.control/'units';directory.mkdir(exist_ok=True)
        compressed=gzip.compress(encoded(science),compresslevel=1,mtime=0)
        local=directory/(job['id']+'.json.gz')
        if local.exists() and local.read_bytes()!=compressed:raise ContractError('Uncommitted unit content differs')
        local.write_bytes(compressed)
        bound=dict(path=str(self.root/'units'/local.name),sha256=sha256(local),bytes=len(compressed))
        receipt=dict(id=job['id'],manifest_hash=job['manifest_hash'],artifact=bound,cost=measured,
            horizon=job['horizon'],family=job['family'],tree_id=job['unit']['tree_id'],methods=len(job['unit']['candidates']))
        immutable_json(directory/(job['id']+'.pending.json'),receipt)
        self.publish(local,Path(bound['path']))
        self.put('receipts/'+job['id']+'.json',receipt)
        # 唯一研究载荷已完整回读；控制盘只保留小收据及可恢复的在途状态。
        local.unlink();(directory/(job['id']+'.pending.json')).unlink()
        return science,receipt

    def recover(self, job, expected_folds):
        relative='receipts/'+job['id']+'.json'
        pending=self.control/'units'/(job['id']+'.pending.json')
        if self.absent(self.root/relative):
            if not pending.exists():return None
            receipt=json.loads(pending.read_text())
            local=self.control/'units'/(job['id']+'.json.gz')
            if sha256(local)!=receipt['artifact']['sha256']:raise ContractError('Pending payload differs')
            self.publish(local,Path(receipt['artifact']['path']));self.put(relative,receipt)
        receipt=self.read(relative)
        if receipt['id']!=job['id'] or receipt['manifest_hash']!=job['manifest_hash']:
            raise ContractError('Completed unit identity differs')
        artifact=receipt['artifact']
        with tempfile.TemporaryDirectory(dir=self.hot/'reads') as temp:
            target=Path(temp)/'metrics.gz'
            ObjectPublication.for_path(artifact['path']).stage_verified(artifact['path'],target,
                expected_sha256=artifact['sha256'],maximum_bytes=64<<20)
            science=json.loads(gzip.decompress(target.read_bytes()))
        source_hash=receipt.get('source_manifest_hash',job['manifest_hash'])
        if source_hash!=job['manifest_hash']:
            source=job.get('compatible_manifests',{}).get(source_hash)
            if source is None:raise ContractError('Receipt source is outside the verified execution lineage')
            science=rebind_unit(job,science,source,expected_folds)
        else:verify_unit(job['manifest'],job['unit'],science,expected_folds)
        if pending.exists():
            (self.control/'units'/(job['id']+'.json.gz')).unlink(missing_ok=True);pending.unlink()
        return science,receipt

    def adopt(self, job, source_job, recovered, source_store, expected_folds):
        science,receipt=recovered
        view=rebind_unit(job,science,source_job['manifest'],expected_folds)
        source_hash=receipt.get('source_manifest_hash',source_job['manifest_hash'])
        if source_hash not in job['compatible_manifests']:
            raise ContractError('Adopted source is outside the verified execution lineage')
        adopted=dict(receipt,manifest_hash=job['manifest_hash'],source_manifest_hash=source_hash,
            source_receipt=dict(path=str(source_store.root/'receipts'/(job['id']+'.json')),logical_hash=logical_hash(receipt)))
        self.put('receipts/'+job['id']+'.json',adopted)
        return view,adopted


def native_acceptance(junit_name='native-junit.xml', guard_pointer='native-guard.json'):
    import xml.etree.ElementTree as ET
    suite=ET.fromstring((CONTROL/junit_name).read_text()).find('testsuite')
    if suite is None or suite.get('tests')!='4' or any(suite.get(k)!='0' for k in ('errors','failures','skipped')):
        raise ContractError('All four original-library checks must pass')
    guard_path=Path((CONTROL/guard_pointer).read_text().strip())
    guard=json.loads(guard_path.read_text())
    if guard['exit_code']!=0 or guard['killed_by_guard']:
        raise ContractError('Original-library guard did not complete successfully')
    return dict(guard_path=str(guard_path),guard_sha256=sha256(guard_path),junit_sha256=sha256(CONTROL/junit_name),
        tested_revision=guard['git_revision'],tests=4,failures=0,skipped=0)


def admission(*, task=TASK):
    account=client('wangly').account();quota=account['details']['quota']['quota']
    peak=max(account['size'],CAPACITY_FLOOR)+PERSISTENT_LIMIT+(1<<30)
    if peak>quota:raise ContractError('S3 capacity admission failed')
    output=subprocess.check_output(['quota','-w'],text=True,stderr=subprocess.DEVNULL)
    fields=next(line.split() for line in output.splitlines() if '/dev/' in line)
    if (int(fields[3])-int(fields[1]))*1024<(1<<30)+(128<<20):raise ContractError('Personal ext4 headroom failed')
    import shutil
    free=shutil.disk_usage('/tmp').free
    if free<8<<30:raise ContractError('Hot filesystem headroom failed')
    if v4.other_computations(task=task):raise ContractError('Another computation overlaps the exclusive window')
    return dict(account_size=account['size'],conservative_floor=CAPACITY_FLOOR,quota=quota,projected_bytes=peak,
        persistent_limit=PERSISTENT_LIMIT,retry_and_external_reserve_bytes=1<<30,quota_output=output,
        hot_free_bytes=free,hot_limit_bytes=8<<30,other_pending_bytes=0)


def publish(revision, authorization):
    proof=native_acceptance();capacity=admission();contract=load_contract(V2_CONFIG)
    arena_proof=native_acceptance('arena-native-r03-junit.xml','arena-native-r03.pointer')
    require_authorization(authorization,phase='search-stage-1',contract_hash=contract.contract_hash(),input_hash=v4.COLLECTION_SHA)
    collection=v4.read_json(v4.V3/'collection.json',v4.COLLECTION_SHA)
    if not collection['complete']:raise ContractError('Label-v2 collection is incomplete')
    manifests=[stage1_manifest(contract,h,v4.COLLECTION_SHA,authorization) for h in HORIZONS]
    predecessors=[];initial_hash=None
    locations=[(OUTPUT,CONTROL)]+[(OUTPUT/'implementations'/p.parent.name,p.parent)
        for p in (CONTROL/'implementations').glob('*/plan.json') if p.parent.name!=contract.contract_hash()]
    for root,control in locations:
        prior=Store(root=root,control=control)
        if prior.absent(root/'plan.json'):continue
        old=prior.read('plan.json');old_contract=prior.read('contract.json')
        if old_contract['config']!=contract.config or manifest_coverage(old['manifests'])!=manifest_coverage(manifests):
            raise ContractError('Predecessor contract or coverage differs')
        proof_science=science_equivalence(old['revision'])
        if root==OUTPUT:initial_hash=logical_hash(old)
        predecessors.append(dict(root=str(root),control=str(control),plan_hash=logical_hash(old),
            contract_hash=old['contract_hash'],science_equivalence=proof_science))
    plan=dict(schema='szse344-first-stage-plan-v2',revision=revision,contract_hash=contract.contract_hash(),
        input_hash=v4.COLLECTION_SHA,feature_source=collection['feature_source'],manifests=manifests,
        authorization=authorization,native_acceptance=proof,allocator_native_acceptance=arena_proof,
        allocator_environment=dict(MALLOC_ARENA_MAX='2'),capacity=capacity,model_threads=1,cpu_slots=16,
        evaluation_workers=8,cohort_window=8,resident_model_limit=RESIDENT_MODELS,bin_threads=1,memory_stop_bytes=80<<30,
        stopping_rule='D8',stop_after='stage1',next_phase='await_stage2_approval',limit_seconds=LIMIT,reserve_seconds=3600,
        initial_plan_hash=initial_hash,predecessors=predecessors)
    store=Store()
    for m in manifests:store.put(m['horizon']+'/manifest.json',m)
    store.put('plan.json',plan)
    store.put('contract.json',dict(config=contract.config,contract_hash=contract.contract_hash(),approval=authorization))
    print(json.dumps(dict(event='stage1_published',contract_hash=contract.contract_hash(),units=sum(len(training_units(m)) for m in manifests))),flush=True)
    return plan


def run(revision):
    contract=load_contract(V2_CONFIG);store=Store();plan=store.read('plan.json')
    if plan['contract_hash']!=contract.contract_hash() or plan['revision']!=revision:
        raise ContractError('Published execution identity differs')
    require_authorization(plan['authorization'],phase='development-stage1',
        contract_hash=contract.contract_hash(),input_hash=v4.COLLECTION_SHA)
    if not store.absent(store.root/'stage1-summary.json'):
        accepted=store.read('stage1-summary.json')
        if accepted.get('plan_hash')!=logical_hash(plan) or accepted.get('status')!='await_stage2_approval':
            raise ContractError('Completed first-stage identity differs')
        print(json.dumps(dict(event='stage1_already_complete',status=accepted['status'])),flush=True)
        return accepted
    admission()
    if any(os.environ.get(k)!=v for k,v in plan['allocator_environment'].items()):
        raise ContractError('Actual allocator environment differs from the accepted execution')
    group=queue.scope_path()
    quota,period=map(int,(group/'cpu.max').read_text().split())
    if quota!=16*period or int((group/'memory.max').read_text())!=100<<30 or int((group/'memory.swap.max').read_text())!=0:
        raise ContractError('Actual guard does not match 16 cores / 100GiB / swap0')
    pa.set_cpu_count(1);pa.set_io_thread_count(1);v4.sources.HOT=HOT
    (HOT/'reads').mkdir(parents=True,exist_ok=True)
    data,folds,source=v4.prepare(contract);subsets,bound=v4.prepare_subsets(folds)
    expected={f.fold_id:len(f.validation_dates) for f in folds}
    if sum(expected.values())!=104:raise ContractError('First stage must have 104 OOF days')
    cost_model=costs.CostModel(costs.read_json(costs.SOURCES['b5']),__import__('pandas').read_csv(costs.SOURCES['labels'],dtype={'date':str}),
        costs.read_json(costs.SOURCES['v4']),costs.read_json(costs.SOURCES['v5']))
    jobs=[]
    for unit,manifest in dispatch_order(plan['manifests']):
        c=unit['candidates'][0];h=manifest['horizon']
        proxy=sum(costs.b5.profile_cpu(p,p['stop_progress']) for candidate in unit['candidates']
            for p in [cost_model.profile(candidate,h,c,tuple(plan['manifests'][0]['fold_indices']),'v5_transfer')])
        jobs.append(dict(id=unit['unit_id'],unit=unit,folds=folds,block_for=block_lookup(data[h]),manifest=manifest,
            manifest_hash=logical_hash(manifest),subsets=subsets,stopping_rule='D8',horizon=h,family=c['family'],
            cost_group=h+':'+c['family']+':'+c['tree_id'],proxy_cpu_seconds=proxy))
    if len(jobs)!=182:raise ContractError('First-stage unit count differs')
    previous=[];compatible={}
    for bound_prior in plan.get('predecessors',[]):
        prior=Store(root=bound_prior['root'],control=bound_prior['control']);old=prior.read('plan.json')
        if logical_hash(old)!=bound_prior['plan_hash'] or manifest_coverage(old['manifests'])!=manifest_coverage(plan['manifests']):
            raise ContractError('Predecessor plan identity differs')
        science_equivalence(old['revision'])
        by_horizon={m['horizon']:m for m in old['manifests']}
        compatible.update({logical_hash(m):m for m in old['manifests']})
        previous.append((prior,by_horizon))
    for job in jobs:job['compatible_manifests']=compatible
    roots=list(dict.fromkeys([OUTPUT,*(p.root for p,_ in previous),store.root]))
    prior_rounds=[ObjectPublication.for_path(path).read_json(path)
                  for root in roots for path in ObjectPublication.for_path(root).json_paths(root/'rounds')]
    accepted_plans={logical_hash(plan),plan['initial_plan_hash'],*(p['plan_hash'] for p in plan.get('predecessors',[]))}
    if any(r['plan_hash'] not in accepted_plans for r in prior_rounds):
        raise ContractError('Prior round identity differs')
    completed={};results={}
    def restore(job):
        recovered=store.recover(job,expected)
        if recovered:return job,recovered
        for prior,old in previous:
            source_job=dict(job,manifest=old[job['horizon']],manifest_hash=logical_hash(old[job['horizon']]))
            recovered=prior.recover(source_job,expected)
            if recovered:return job,store.adopt(job,source_job,recovered,prior,expected)
        return job,None
    with ThreadPoolExecutor(max_workers=4) as pool:
        for job,recovered in pool.map(restore,jobs):
            if recovered:
                results[job['id']],receipt=recovered;completed[job['id']]=receipt['cost']
    clock=stage_clock(plan)
    started=clock['started_epoch'];elapsed=lambda:time.time()-started
    if elapsed()>=LIMIT:raise ContractError('Cumulative 12-hour clock expired')
    queue.CONTROL=CONTROL;monitor=queue.Monitor();monitor.completed=len(completed);monitor.sample();monitor.thread.start()
    lock=threading.Lock();failure_lock=threading.Lock();round_id=uuid.uuid4().hex[:12]
    durable_json(store.control/'first-error.json',dict(status='running',round=round_id))
    capacity_stop=threading.Event()
    def fail(error, identity=None):
        with failure_lock:
            target=store.control/'errors'/(round_id+'.json')
            if not target.exists():
                record=dict(round=round_id,unit=identity,error_type=type(error).__name__,
                    error=str(error),traceback=traceback.format_exc(),elapsed_seconds=elapsed(),revision=revision)
                durable_json(target,record);durable_json(store.control/'first-error.json',record)
    def check():
        monitor.check()
        if elapsed()>=LIMIT:raise ContractError('Cumulative stage clock expired')
    def watch_capacity():
        while not capacity_stop.wait(60):
            try:
                account=client('wangly').account()
                if max(account['size'],CAPACITY_FLOOR)+PERSISTENT_LIMIT+(1<<30)>account['details']['quota']['quota']:
                    raise ContractError('Runtime S3 capacity projection exceeded quota')
                if subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=revision:
                    raise ContractError('Canonical execution SHA changed during the stage')
                durable_json(CONTROL/'capacity-live.json',dict(account_size=account['size'],
                    quota=account['details']['quota']['quota'],own_uploaded_bytes=store.published_bytes,
                    observed_epoch=time.time(),round=round_id))
            except BaseException as e:
                fail(e);monitor.error=str(e);return
    candidates={c['candidate_id']:j['id'] for j in jobs for c in j['unit']['candidates']}
    ledger=CpuLedger(candidates,check)
    capacity_thread=threading.Thread(target=watch_capacity,daemon=True);capacity_thread.start()
    def observed(identity,index,phase,seconds):
        try:
            if phase=='round':
                with monitor.lock:monitor.rounds+=1
            check()
        except BaseException as e:fail(e,identity);raise
    def complete(job,result,states):
        if result['censored']:return
        try:
            measured=ledger.completed(job['id'],result)
            with lock:
                science,receipt=store.unit(job,result,measured,expected)
                results[job['id']]=science;completed[job['id']]=measured;monitor.completed=len(completed)
                progress=dict(completed=len(completed),expected=len(jobs),elapsed_seconds=elapsed(),last=job['id'],
                    remaining=[j['id'] for j in jobs if j['id'] not in completed],updated_epoch=time.time(),round=round_id)
                durable_json(CONTROL/'progress.json',progress)
                print(json.dumps(dict(event='stage1_unit',**progress)),flush=True)
                observed_groups={j['cost_group'] for j in jobs if j['id'] in completed}
                if len(completed)>=19 and observed_groups=={j['cost_group'] for j in jobs}:
                    scope_cpu=monitor.read_cpu()-monitor.initial_cpu
                    active=time.monotonic()-monitor.started
                    projection=first_stage_projection(jobs,completed,elapsed(),cumulative_cores(prior_rounds,scope_cpu,active))
                    durable_json(CONTROL/'projection.json',projection)
                    if not projection['admitted']:
                        durable_json(CONTROL/'speed-gate-stop.json',projection)
                        raise ContractError('First stage plus 1h reserve exceeds 12h')
        except BaseException as e:fail(e,job['id']);raise
    cache=DatasetCache(HOT/'bins',v4.COLLECTION_SHA,budget_bytes=4<<30,bin_threads=1,
        temporary_root=HOT,temporary_budget=8<<30)
    cache.check_fields=restore_current_weights
    error=None
    try:
        pending=[j for j in jobs if j['id'] not in completed]
        if pending:run_cohort_queue(contract,pending,workers=16,cohort_window=8,path_factory=ledger.path_factory(),
            dataset_cache=cache,deadline=time.monotonic()+LIMIT-elapsed(),retain_metrics=True,on_complete=complete,
            observer=observed,evaluation_workers=8,event=ledger.event)
    except BaseException as e:
        error=e;fail(e)
    finally:
        cache_summary=cache.summary();cache.close();capacity_stop.set();capacity_thread.join(35)
        monitor.stop.set();monitor.thread.join(10);last=monitor.sample(final=True)
        resources=dict(wall_seconds=last['elapsed_seconds'],cpu_seconds=last['cpu_seconds'],
            effective_cores=last['cpu_seconds']/last['elapsed_seconds'],memory_peak_bytes=last['memory_peak_bytes'],
            swap_bytes=last['swap_bytes'],memory_events=last['memory_events'],model_admission=dict(
                resident_limit=RESIDENT_MODELS,peak_models=ledger.peak_models,created_models=ledger.created_models,current_end=ledger.current_models))
        store.put('rounds/'+round_id+'.json',dict(resources=resources,error=None if error is None else str(error),
            completed=len(completed),revision=revision,source=source,cache=cache_summary,plan_hash=logical_hash(plan)))
    if error:raise error
    if monitor.error:raise ContractError(monitor.error)
    if len(completed)!=len(jobs):raise ContractError('First stage has incomplete units')
    resources['current_round']=dict(resources)
    for field in ('cpu_seconds','wall_seconds'):
        resources[field]+=sum(r['resources'][field] for r in prior_rounds)
    resources['effective_cores']=resources['cpu_seconds']/resources['wall_seconds']
    summaries={};methods=[];audits=[];comparisons=[]
    for manifest in plan['manifests']:
        ids=[u['unit_id'] for u in training_units(manifest)]
        grouped={i:results[i] for i in ids}
        summaries[manifest['horizon']]=summarize_development(manifest,grouped,expected_folds=expected)
        ranked=method_results(manifest,grouped);methods.extend(ranked)
        comparisons.extend(ranking_regression_comparison(manifest,grouped,ranked))
        for u in training_units(manifest):
            audits.extend([results[u['unit_id']]['protection_a']]*len(u['candidates']))
    # 逐单元原生/评价/协调线程CPU是实测；scope未归属开销按实测份额分摊。
    raw_total=sum(v['raw_cpu_seconds'] for v in completed.values())
    if resources['cpu_seconds']+1<raw_total:raise ContractError('Measured unit CPU exceeds scope CPU')
    adjustment=resources['cpu_seconds']/raw_total
    table=[];per_unit={};conversion={}
    for horizon in HORIZONS:
        for family in ('regression','ranking'):
            selected=[j for j in jobs if j['horizon']==horizon and j['family']==family]
            total=sum(completed[j['id']]['raw_cpu_seconds']*adjustment for j in selected)
            count=sum(len(j['unit']['candidates']) for j in selected)
            per_unit.setdefault(horizon,{})[family]=total/count
            for tree in sorted({j['unit']['tree_id'] for j in selected}):
                members=[j for j in selected if j['unit']['tree_id']==tree]
                cpu=sum(completed[j['id']]['raw_cpu_seconds']*adjustment for j in members)
                n=sum(len(j['unit']['candidates']) for j in members)
                table.append(dict(horizon=horizon,family=family,tree_id=tree,cpu_seconds=cpu,
                    raw_measured_cpu_seconds=sum(completed[j['id']]['raw_cpu_seconds'] for j in members),
                    method_tree_units=n,cohorts=len(members),cpu_per_method_tree_unit=cpu/n))
    offline=costs.project(cost_model,resources['effective_cores'],'v5_transfer')
    for horizon in HORIZONS:
        for family in ('regression','ranking'):
            conversion.setdefault(horizon,{})[family]=offline['quota']['periods'][horizon]['inputs'][family]['conversion']
    quota_result=allocate_stage2(max(0.,LIMIT-elapsed()-3600),per_unit,resources['effective_cores'],conversion)
    for horizon,summary in summaries.items():
        local=CONTROL/(horizon+'-development.json.gz')
        local.write_bytes(gzip.compress(encoded(summary),compresslevel=1,mtime=0))
        store.publish(local,store.root/(horizon+'/development.json.gz'));local.unlink()
    result=dict(schema='szse344-first-stage-complete-v2',status='await_stage2_approval',stage1_complete=True,
        contract_hash=contract.contract_hash(),input_hash=v4.COLLECTION_SHA,revision=revision,plan_hash=logical_hash(plan),
        units=182,fold_models=980,resources=resources,cost_breakdown=table,unit_costs=completed,
        cpu_overhead_allocation_factor=adjustment,quota=quota_result,methods=methods,ranking_regression_comparison=comparisons,
        protection_a=summarize_audits(audits),protection_a_cohort=summarize_audits([r['protection_a'] for r in results.values()]),
        cumulative_elapsed_seconds=elapsed(),remaining_clock_seconds=LIMIT-elapsed(),
        second_stage_started=False,m10_started=False,selection_started=False,refit_started=False,test_payloads_read=0,
        constituent_source=bound,source=source)
    store.put('stage1-summary.json',result)
    durable_json(CONTROL/'complete.json',dict(status=result['status'],elapsed_seconds=elapsed(),
        remaining_clock_seconds=LIMIT-elapsed(),summary_sha256=sha256(store.control/'stage1-summary.json'),
        summary_path=str(store.root/'stage1-summary.json')))
    print(json.dumps(dict(event='stage1_complete',status=result['status'],elapsed_seconds=elapsed())),flush=True)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase',choices=('publish','run'));parser.add_argument('--revision',required=True)
    parser.add_argument('--authorization',type=Path)
    args=parser.parse_args()
    if os.name!='posix' or os.getuid()!=1007:raise ContractError('First stage runs only on wangly')
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()!=args.revision:
        raise ContractError('Execution SHA differs')
    if subprocess.check_output(['git','status','--porcelain=v1','--untracked-files=all'],cwd=REPO,text=True).strip():
        raise ContractError('Canonical checkout is dirty')
    for path in (CONTROL,HOT):
        if any(p.is_symlink() for p in (path,*path.parents)) or path.exists() and path.stat().st_uid!=os.getuid():
            raise ContractError('Task root ownership or link boundary differs')
        path.mkdir(exist_ok=True)
    with coordination_lock(Path('/home/wangly/hdd-store/scratch/sirui/locks/heavy_task.lock')):
        if args.phase=='publish':
            if args.authorization is None:raise ContractError('Publication requires the explicit approval record')
            publish(args.revision,json.loads(args.authorization.read_text()))
        else:run(args.revision)


if __name__=='__main__':main()
