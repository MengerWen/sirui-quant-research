"""B5b：结构分层、原M10共同停止、共享16路队列，只发布成本。"""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import _bootstrap
import pyarrow as pa
import psutil

from algobench.artifact_io import ObjectPublication
from algobench.ml.cohort_scheduler import run_cohort_queue
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.open5m_330_candidates import build_formal_candidates
from algobench.ml.szse344_contract import load_contract, immutable_json
from algobench.ml.szse344_inputs import PreparedInputs
from algobench.ml.szse344_runtime import sha256
from algobench.ml.szse344_search import tree_catalog, training_units
from benchmark_szse344 import coordination_lock, create_dataset_cache
import measure_szse344_search_design as design

HOT = Path('/tmp/wangly-szse344-b5b-20261103-01a19f6f')
CONTROL = Path('/home/wangly/.local/state/sirui/szse344-b5b-20261103-01a19f6f')
OUTPUT = design.inputs.PARENT/'b5b-20261103'
PURPOSE = 'bounded_common_stop_and_scheduling_cost_only'
LIMIT = 7200


def subset(contract):
    methods = [m for m in contract.science.methods.method_candidates() if m['family']=='regression']
    targets = list(dict.fromkeys(m['target_id'] for m in methods))
    weights = list(dict.fromkeys(m['date_weight_alpha'] for m in methods))
    histories = list(dict.fromkeys(m['history_id'] for m in methods))
    wanted = {(target, weight, histories[(i*len(weights)+j)%len(histories)])
        for i,target in enumerate(targets) for j,weight in enumerate(weights)}
    selected = [m for m in methods if (m['target_id'],m['date_weight_alpha'],m['history_id']) in wanted]
    rows = [dict(id=f'{horizon}:{method["method_id"]}', horizon=horizon, method_id=method['method_id'],
        target_id=method['target_id'],date_weight_alpha=method['date_weight_alpha'],history_id=method['history_id'])
        for method in selected for horizon in ('morning','close')]
    return dict(purpose=PURPOSE,approved=False,selection='catalog_target_weight_order_with_cyclic_history_strata',
        tree_id=design.FAST,fold_indices=list(design.FIVE),model_threads=1,workers=16,cohort_window=16,
        rows=rows,limit_seconds=LIMIT,contract_hash=contract.contract_hash(),input_sha256=design.INPUT_SHA)


def scope_path():
    cgroup=next(line.split(':',2)[2].strip() for line in Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0::'))
    if '.scope' not in cgroup or 'guard-' not in cgroup:raise ContractError('B5b必须在正式guard scope内')
    return Path('/sys/fs/cgroup')/cgroup.lstrip('/')


class Monitor:
    def __init__(self):
        self.group=scope_path();self.stop=threading.Event();self.error=None
        self.started=time.monotonic();self.last=self.started;self.cpu=self.read_cpu()
        self.initial_cpu=self.cpu;self.samples=[];self.external={};self.lock=threading.Lock()
        self.rounds=0;self.completed=0
        self.thread=threading.Thread(target=self.watch,daemon=True)

    def read_cpu(self):
        return int(dict(line.split() for line in (self.group/'cpu.stat').read_text().splitlines())['usage_usec'])/1e6

    def sample(self,final=False):
        now=time.monotonic();cpu=self.read_cpu()
        row=dict(elapsed_seconds=now-self.started,interval_seconds=now-self.last,
            scope=str(self.group),
            cpu_seconds=cpu-self.initial_cpu,effective_cores=(cpu-self.cpu)/max(1e-9,now-self.last),
            memory_current_bytes=int((self.group/'memory.current').read_text()),
            memory_peak_bytes=int((self.group/'memory.peak').read_text()),
            swap_bytes=int((self.group/'memory.swap.current').read_text()),final=final,
            memory_events=dict((k,int(v)) for k,v in (line.split() for line in (self.group/'memory.events').read_text().splitlines())),
            model_rounds=self.rounds,completed_units=self.completed,
            utc=datetime.now(timezone.utc).isoformat())
        self.samples.append(row);self.last=now;self.cpu=cpu
        with (CONTROL/'minute.jsonl').open('a') as stream:stream.write(json.dumps(row)+'\n')
        if final or not self.samples[:-1] or int(row['elapsed_seconds']//1800)>int(self.samples[-2]['elapsed_seconds']//1800):
            with (CONTROL/'halfhour.jsonl').open('a') as stream:stream.write(json.dumps(row)+'\n')
        print(json.dumps(dict(event='b5b_minute',**row)),flush=True)
        return row

    def check(self):
        if self.error is not None:raise ContractError(self.error)

    def watch(self):
        previous={};last=time.monotonic()
        try:
            while not self.stop.wait(5):
                now=time.monotonic();current={};external=0.;details=[]
                for process in psutil.process_iter(['pid','uids','cpu_times','cmdline']):
                    try:
                        if process.info['uids'].real!=os.getuid():continue
                        ticks=process.info['cpu_times'];value=ticks.user+ticks.system
                        identity=(process.pid,process.create_time());current[identity]=value
                        cg=Path(f'/proc/{process.pid}/cgroup').read_text()
                        if str(self.group).removeprefix('/sys/fs/cgroup') not in cg:
                            delta=max(0.,value-previous.get(identity,value));external+=delta
                            if delta:details.append(dict(pid=process.pid,cpu_seconds=delta,command=process.info['cmdline']))
                    except (psutil.NoSuchProcess,psutil.AccessDenied,FileNotFoundError):continue
                if previous and external/(now-last)>.5:
                    self.error='B5b出现外部CPU重叠，本轮成本不可签收'
                    immutable_json(CONTROL/'invalidation.json',dict(reason=self.error,external=details,interval=now-last))
                previous=current;last=now
                if int((self.group/'memory.current').read_text())>=80*1024**3:
                    self.error='B5b达到80GiB驻留停止线'
                if now-self.last>=60:self.sample()
        except BaseException as error:
            self.error=f'B5b监控失效：{type(error).__name__}: {error}'

    def finish(self):
        self.stop.set();self.thread.join(10);row=self.sample(final=True);self.check()
        return dict(wall_seconds=row['elapsed_seconds'],cpu_seconds=row['cpu_seconds'],
            effective_cores=row['cpu_seconds']/row['elapsed_seconds'],memory_peak_bytes=row['memory_peak_bytes'],
            minute_count=len(self.samples),memory_events=row['memory_events'],swap_bytes=row['swap_bytes'])


def prepare(revision, *, reuse_hot=False):
    contract=load_contract()
    capacity=design.cost_capacity()
    projected=capacity['projected_bytes']+64*1024**2
    if projected>capacity['account']['details']['quota']['quota']:raise ContractError('新增成本证据超出S3容量')
    if sha256(design.inputs.HOT/'inputs.json')!=design.INPUT_SHA:raise ContractError('正式输入不同')
    if CONTROL.exists() or HOT.exists() and not reuse_hot:raise ContractError('B5b必须使用新登记目录，不覆盖历史')
    if HOT.exists() and (HOT.is_symlink() or HOT.stat().st_uid!=os.getuid()):
        raise ContractError('复用热根的属主或链接身份不同')
    HOT.mkdir(exist_ok=reuse_hot);CONTROL.mkdir()
    document=subset(contract)
    immutable_json(CONTROL/'subset.json',document)
    import lightgbm as lgb
    immutable_json(CONTROL/'admission.json',dict(revision=revision,capacity=capacity,projected_bytes=projected,
        new_persistent_budget_bytes=64*1024**2,hot_budget_bytes=8*1024**3,
        interpreter=sys.executable,lightgbm_version=lgb.__version__,library_path=lgb.basic._LIB._name,
        library_sha256=sha256(lgb.basic._LIB._name),subset_sha256=sha256(CONTROL/'subset.json'),
        utc=datetime.now(timezone.utc).isoformat(),temporary_filesystem=subprocess.check_output(['df','-T',str(HOT)],text=True),
        input_sha256=design.INPUT_SHA,contract_hash=contract.contract_hash()))
    design.inputs.emit('b5b_prepared',subset_sha256=sha256(CONTROL/'subset.json'),projected_bytes=projected)


def load_queue_jobs(contract, plan):
    """测量与逐位核对复用同一正式输入、折和单元构造。"""
    data={h:PreparedInputs(contract,design.inputs.HOT/'inputs.json',h,cache_days=425) for h in ('morning','close')}
    dates=[d for d in data['close'].document['dates'] if d<='2025-09-30']
    for horizon in data:
        with ThreadPoolExecutor(max_workers=16) as pool:list(pool.map(data[horizon].block,dates))
    trees=[r for r in tree_catalog(contract) if r['tree_id']==design.FAST]
    candidates={r['method_id']:r for r in build_formal_candidates(contract.science,trees,list(contract.science.methods.method_candidates()))}
    all_folds=contract.folds(data['close'].document['dates']);folds=[all_folds[i] for i in design.FIVE]
    subsets=data['close'].subsets([d for f in folds for d in f.validation_dates])
    jobs=[]
    for row in plan['rows']:
        unit=training_units(dict(horizon=row['horizon'],stage=1,input_hash=data['close'].document['input_hash'],
            candidates=[candidates[row['method_id']]]))[0]
        jobs.append(dict(id=row['id'],unit=unit,folds=folds,block_for=data[row['horizon']].block,
            manifest_hash=logical_hash(plan),subsets=subsets))
    return data, trees, jobs


def measure(revision, *, evaluation_workers=0, queue_event=None):
    admission=json.loads((CONTROL/'admission.json').read_text())
    plan=json.loads((CONTROL/'subset.json').read_text());contract=load_contract()
    if (subprocess.run(['git','merge-base','--is-ancestor',admission['revision'],revision],cwd=design.inputs.REPO).returncode
            or plan!=subset(contract)):raise ContractError('冻结子集或版本不同')
    if sha256(CONTROL/'subset.json')!=admission['subset_sha256']:raise ContractError('冻结子集SHA不同')
    if sha256(design.inputs.HOT/'inputs.json')!=admission['input_sha256']:raise ContractError('正式输入改变')
    import lightgbm as lgb
    if sha256(lgb.basic._LIB._name)!=admission['library_sha256']:raise ContractError('原LightGBM库改变')
    with coordination_lock(Path('/home/wangly/hdd-store/scratch/sirui/locks/heavy_task.lock')):
        budget_path=CONTROL/'budget.json';boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        if not budget_path.exists():
            immutable_json(budget_path,dict(started_monotonic=time.monotonic(),limit_seconds=LIMIT,boot_id=boot_id))
        budget=json.loads(budget_path.read_text());started=budget['started_monotonic']
        if budget['boot_id']!=boot_id or budget['limit_seconds']!=LIMIT or not 0<=time.monotonic()-started<LIMIT-60:
            raise ContractError('B5b累计预算不可恢复或已到上限')
        monitor=Monitor();monitor.sample();monitor.thread.start()
        data, trees, jobs=load_queue_jobs(contract, plan)
        cache=create_dataset_cache(design.inputs.HOT/'inputs.json',HOT/'bins',1,
            input_identity=data['close'].document['input_hash'],temporary_root=HOT)
        cache.check_fields=design.restore_current_weights
        output_lock=threading.Lock()
        def observed(unit,index,phase,seconds):
            if phase=='round':
                with monitor.lock:monitor.rounds+=1
            monitor.check()
        def complete(job,result,states):
            if not result['censored']:result['stop_fraction']=result['stopped_iteration']/trees[0]['max_boost_round']
            else:result['stop_fraction']=None
            with output_lock:
                with (CONTROL/'units.jsonl').open('a') as stream:stream.write(json.dumps(result)+'\n')
                monitor.completed+=1
            design.inputs.emit('b5b_unit',id=job['id'],status=result['status'],iteration=result['stopped_iteration'])
        try:
            results=run_cohort_queue(contract,jobs,workers=16,cohort_window=8,dataset_cache=cache,
                deadline=started+LIMIT-30,retain_metrics=False,on_complete=complete,observer=observed,
                evaluation_workers=evaluation_workers,event=queue_event)
            resources=monitor.finish()
            if time.monotonic()-started>LIMIT:raise ContractError('B5b超出两小时总墙钟')
            rounds=sum(r['model_rounds'] for r in results)
            immutable_json(CONTROL/'measurement.json',dict(schema='szse344-b5b-cost-v1',purpose=PURPOSE,
                approved=False,execution_revision=revision,input_hash=data['close'].document['input_hash'],
                contract_hash=contract.contract_hash(),subset_sha256=admission['subset_sha256'],
                measurements=results,resources=resources,model_rounds=rounds,
                model_rounds_per_second=rounds/resources['wall_seconds'],cache=cache.summary(),
                elapsed_seconds=time.monotonic()-started,model_artifacts_created=0,execution_cohort_window=8,
                execution_evaluation_workers=evaluation_workers,
                utc=datetime.now(timezone.utc).isoformat()))
        finally:
            monitor.stop.set();monitor.thread.join(10);cache.close()


def publish():
    value=json.loads((CONTROL/'measurement.json').read_text())
    if value['elapsed_seconds']>LIMIT or (CONTROL/'invalidation.json').exists():raise ContractError('B5b成本不能签收')
    publication=ObjectPublication.for_path(OUTPUT)
    rows=[]
    for name in ('subset.json','admission.json','budget.json','measurement.json','minute.jsonl','units.jsonl',
                 'operator-minute.jsonl','halfhour.jsonl','resource-admission-stop.json','resource-stop-operation.json'):
        path=CONTROL/name;target=OUTPUT/name
        publication.upload(path,target)
        if publication.readback_sha256(target)!=sha256(path):raise ContractError('B5b成本发布回读不同')
        rows.append(dict(path=str(target),sha256=sha256(path),bytes=path.stat().st_size))
    immutable_json(CONTROL/'publication.json',dict(files=rows,bytes=sum(r['bytes'] for r in rows)))
    design.inputs.emit('b5b_published',files=len(rows),bytes=sum(r['bytes'] for r in rows))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase',choices=('prepare','measure','publish'));parser.add_argument('--revision',required=True)
    args=parser.parse_args()
    if os.name!='posix' or os.getuid()!=1007:raise ContractError('B5b只能在wangly运行')
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=design.inputs.REPO,text=True).strip()!=args.revision:
        raise ContractError('B5b执行版本不同')
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    if args.phase=='prepare':prepare(args.revision)
    elif args.phase=='measure':measure(args.revision)
    else:publish()


if __name__=='__main__':main()
