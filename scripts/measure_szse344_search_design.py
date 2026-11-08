"""B5正式标签的搜索设计成本试验，不创建已批准搜索清单。"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime,timezone
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

import _bootstrap
import numpy as np
import pyarrow as pa
from sirui_trading_window import active_monotonic

from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.open5m_330_candidates import (AXIS_ORDER,build_formal_candidates,
    generate_pairwise_rows,build_coverage_receipt)
from algobench.ml.szse344_contract import load_contract, immutable_json
from algobench.ml.szse344_evaluation import evaluate_excess_checkpoint as evaluate_checkpoint
from algobench.ml.szse344_inputs import PreparedInputs
from algobench.ml.szse344_dataset_cache import DatasetCache
from algobench.ml.szse344_runtime import NativePath,run_cohort,sha256
from algobench.ml.szse344_search import tree_catalog,training_units
from benchmark_szse344 import coordination_lock,create_dataset_cache,TimeLimit
import prepare_szse344_model_inputs as inputs

PURPOSE='formal_label_capacity_trial_only'
FIVE=(2,5,8,11,14)
FAST='t330-a128af1774384992'
CAPACITY_SNAPSHOT='capacity-20261103T000527491019.json'
CAPACITY_SHA='8d2f9d7c2f1ee1a1d36ddaf376d405b4e8c2e59211dbac5c2be4c1818d8ec409'
INPUT_SHA='58d62d684e50c19cef59b1a6bb043905b081196842b56f075fefdcc1ca0a0b2c'


def restore_current_weights(dataset,training,binding):
    """二进制可能含非均匀权重；显式绑定全1也必须写入原生字段。"""
    dataset.set_field('weight',np.asarray(training['weight'],np.float32))
    DatasetCache.check_fields(dataset,training,binding)


def cost_capacity():
    """成本阶段只写热根和控制根，复用完整B4的本任务S3清单。"""
    if sha256(inputs.HOT/'inputs.json')!=INPUT_SHA:raise ContractError('容量凭证对应的正式输入不同')
    return inputs.capacity(own_snapshot=(inputs.CONTROL/CAPACITY_SNAPSHOT,CAPACITY_SHA))


def check_capacity_proof(proof,*,revision,parent_pid,boot_id,input_sha,now):
    if (proof['purpose']!=PURPOSE or proof['revision']!=revision or proof['parent_pid']!=parent_pid
            or proof['boot_id']!=boot_id or proof['input_sha256']!=input_sha
            or not 0<=now-proof['created_monotonic']<=10800):
        raise ContractError('成本阶段容量凭证的运行身份不同')
    return proof['capacity']


def admission_from_parent(path,expected,revision):
    path=Path(path)
    if path.parent!=inputs.CONTROL or sha256(path)!=expected:raise ContractError('成本阶段容量凭证内容不同')
    report=check_capacity_proof(json.loads(path.read_text()),revision=revision,parent_pid=os.getppid(),
        boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
        input_sha=sha256(inputs.HOT/'inputs.json'),now=time.monotonic())
    account=inputs.client('wangly').account()
    base=report['receiving_existing_floor']+report['imported_bytes']+report['own_kept_bytes']
    projected=max(account['size'],base)+report['own_envelope_bytes']+report['other_pending_bytes']+report['failure_reserve_bytes']
    if projected>account['details']['quota']['quota']:raise ContractError('S3容量准入未通过')
    quota=subprocess.check_output(['quota','-w'],text=True,stderr=subprocess.DEVNULL)
    row=next(line.split() for line in quota.splitlines() if '/dev/' in line)
    if (int(row[3])-int(row[1]))*1024<inputs.SYSTEM_FREE_RESERVE_BYTES+32*1024**2:
        raise ContractError('系统盘余量不足')
    inputs.emit('cost_admission',projected_bytes=projected,proof_sha256=expected,account_bytes=account['size'])


def remaining_budget(path,*,now,boot_id):
    """所有attempt共用同一次开测的单调时钟，不受系统时间校正影响。"""
    if not Path(path).exists():
        immutable_json(path,dict(started_monotonic=now,boot_id=boot_id,limit_seconds=10800))
    identity=json.loads(Path(path).read_text())
    elapsed=now-identity['started_monotonic']
    if identity['boot_id']!=boot_id or identity['limit_seconds']!=10800 or elapsed<0:
        raise ContractError('B5计时身份不同，不能重置累计预算')
    remaining=10800-elapsed
    if remaining<60:raise ContractError('B5三小时累计预算已到')
    return remaining


def design_catalog(contract):
    """取原生成器前12个唯一有效行；覆盖缺口由原收据函数列出。"""
    catalog=tree_catalog(contract)
    generated=generate_pairwise_rows(contract.science.tree_axes,contract.science.tree_constraints)
    def signature(row):
        values={k:row[k] for k in AXIS_ORDER}
        if values['max_depth']>=values['num_leaves']-1:values['max_depth']=-1
        return logical_hash(values)
    by_signature={signature(row):row for row in catalog}
    chosen=[];seen=set()
    for row in generated:
        key=signature(row)
        if key not in seen:
            chosen.append(by_signature[key]);seen.add(key)
        if len(chosen)==12:break
    if len(chosen)!=12:raise ContractError('覆盖生成器未产生12个唯一树')
    return dict(purpose=PURPOSE,approved=False,tree_ids=[r['tree_id'] for r in chosen],trees=chosen,
        selection='first_12_unique_effective_rows_of_existing_pairwise_generator',
        coverage=build_coverage_receipt(contract.science,chosen,chosen),
        full_tree_count=len(catalog),five_fold_indices=list(FIVE))


def cases(contract):
    """方法和树按结构预先指定，试验不按收益挑配置。"""
    plan=[('reg-full-close',FAST,['R1-a0-full_no_decay'],'close',tuple(range(15))),
        ('reg-five-close',FAST,['R1-a0-full_no_decay'],'close',FIVE),
        ('reg-five-morning',FAST,['R1-a0-full_no_decay'],'morning',FIVE),
        ('reg-five-m10',FAST,['R1-a0-full_no_decay'],'m10',FIVE),
        ('rank-five-long20',FAST,['LONG20-full_no_decay'],'close',FIVE),
        ('rank-five-pair10',FAST,['LONG10-full_no_decay','SHORT10-full_no_decay'],'close',FIVE),
        ('r2-five-weighted',FAST,['R2-a1-full_hl20'],'close',FIVE),
        ('r4-five-rolling',FAST,['R4-a0p5-rolling_120'],'close',FIVE),
        ('r5-five-weighted',FAST,['R5-a1-full_hl60'],'close',FIVE)]
    # 树集合按原生成器的固定次序测，不按试验收益挑选。
    for i,tree in enumerate(design_catalog(contract)['trees']):
        plan.append((f'stage2-tree-{i:02}',tree['tree_id'],['R1-a0-full_no_decay'],'close',(0,7,14)))
    return [dict(id=name,tree_id=tree,method_ids=methods,horizon=horizon,fold_indices=list(folds))
        for name,tree,methods,horizon,folds in plan]


def reusable_measurement(case,attempt):
    """重叠发生前已签收的成本项可复用，检测区间内完成的项作废。"""
    for prior in range(attempt-1,0,-1):
        path=inputs.HOT/'b5'/(case['id']+f'-r{prior:02}')/'measurement.json'
        if not path.exists():continue
        invalid=inputs.CONTROL/f'b5-suite-r{prior:02}-invalidation.json'
        exited=inputs.CONTROL/f'b5-suite-r{prior:02}-exit.json'
        value=json.loads(path.read_text())
        if invalid.exists():
            event=json.loads(invalid.read_text())
            safe_before=datetime.fromisoformat(event['utc']).timestamp()-event['interval']-1
            if path.stat().st_mtime>safe_before:continue
        elif not exited.exists():continue
        elif json.loads(exited.read_text())['exit_codes']!=[0]:
            log=inputs.CONTROL/f'b5-suite-r{prior:02}-guard.log'
            events=[]
            if log.exists():
                for line in log.read_text().splitlines():
                    if not line.startswith('{'):continue
                    try:events.append(json.loads(line))
                    except json.JSONDecodeError:continue
            signed=any(e.get('event')=='measurement_complete' and e.get('case')==case['id']
                and e.get('status')==value.get('status') and e.get('cpu')==value.get('cpu_seconds')
                and e.get('wall')==value.get('wall_seconds') for e in events)
            exited_at=datetime.fromisoformat(json.loads(exited.read_text())['utc']).timestamp()
            if not signed or path.stat().st_mtime>exited_at-6:continue
        identity=json.loads((inputs.HOT/'inputs.json').read_text())
        if (value['case']!=case or value.get('purpose')!=PURPOSE
                or value['input_hash']!=identity['input_hash'] or value['contract_hash']!=identity['contract_hash']):
            raise ContractError('恢复成本项身份不同')
        if value.get('status') not in ('completed','time_limit'):continue
        if case['id']=='reg-five-morning' and not value.get('m10_supplement'):continue
        return path,value
    return None


def measure_m10_supplement(contract,folds,paths,data,candidate,subset,*,source_completed):
    """在原源模型当前轮次测跨标签评价，不增加树或选择配置。"""
    import lightgbm as lgb
    transfer=PreparedInputs(contract,inputs.HOT/'inputs.json','m10',cache_days=425)
    t=time.perf_counter();active=active_monotonic();c=time.process_time();daily_count=0;iterations=[];actual_trees=[]
    load_seconds=prediction_seconds=0.
    if len(paths)!=len(folds):raise ContractError('补算评价的源模型不完整')
    for fold,path in zip(folds,paths,strict=True):
        original=[data.block(d) for d in fold.validation_dates]
        alternate=[transfer.block(d) for d in fold.validation_dates]
        if any(not np.array_equal(a.stock_codes,b.stock_codes) for a,b in zip(original,alternate,strict=True)):
            raise ContractError('补算评价的候选股票池不同')
        iteration=path.iteration;trees=path.booster.current_iteration()
        start=active_monotonic();model=lgb.Booster(model_str=path.booster.model_to_string())
        load_seconds+=active_monotonic()-start
        start=active_monotonic()
        scores=[np.asarray(model.predict(block.features,raw_score=True,num_threads=1,num_iteration=trees)) for block in alternate]
        prediction_seconds+=active_monotonic()-start
        _,daily=evaluate_checkpoint(candidate,scores,alternate,subsets=subset)
        daily_count+=len(daily);iterations.append(iteration);actual_trees.append(trees)
        if path.iteration!=iteration:raise ContractError('补算评价改变源模型轮数')
    return dict(wall_seconds=active_monotonic()-active,elapsed_wall_seconds=time.perf_counter()-t,
        cpu_seconds=time.process_time()-c,
        source_configuration='pre_registered_morning_probe',selected_configuration=False,
        source_completed=source_completed,source_iterations=iterations,source_actual_trees=actual_trees,
        model_load_wall_seconds=load_seconds,prediction_wall_seconds=prediction_seconds,
        model_loading='serialized_text_reload_in_memory',records=daily_count)


def measure(case,output,*,deadline,max_seconds=1800):
    contract=load_contract();started=time.perf_counter();active_started=active_monotonic();cpu=time.process_time()
    output.mkdir(parents=True,exist_ok=False)
    data=PreparedInputs(contract,inputs.HOT/'inputs.json',case['horizon'],cache_days=425)
    folds=[contract.folds(data.document['dates'])[i] for i in case['fold_indices']]
    trees=[r for r in tree_catalog(contract) if r['tree_id']==case['tree_id']]
    candidates=[r for r in build_formal_candidates(contract.science,trees,list(contract.science.methods.method_candidates()))
        if r['method_id'] in case['method_ids']]
    manifest=dict(horizon=case['horizon'],stage=1,input_hash=data.document['input_hash'],candidates=candidates)
    units=training_units(manifest)
    if len(units)!=1:raise ContractError('每个实测项须是单模型或Long10/Short10配对单元')
    subset=data.subsets([d for f in folds for d in f.validation_dates])
    timings=[];paths=[];round_progress=[];timelines=[];dimensions=[];validation_rows={}
    setup_cpu=fit_cpu=None
    def factory(*args,**kwargs):
        nonlocal setup_cpu
        counters=defaultdict(float);index=len(timings)
        def observe(phase,elapsed):
            counters[phase]+=elapsed
            if phase=='round':
                counters['rounds']+=1
                if counters['rounds']%100==0:
                    event=dict(path=index,round=int(counters['rounds']),train_seconds=counters['round'])
                    round_progress.append(event);inputs.emit('measurement_round',case=case['id'],**event)
                if time.perf_counter()>=deadline or time.perf_counter()-started>=max_seconds:raise TimeLimit('B5时间上限')
        init_cpu=time.process_time()
        path=NativePath(*args,**kwargs,observer=observe)
        counters['initialization_cpu_seconds']=time.process_time()-init_cpu
        validation=args[3]
        dimensions.append(dict(training_rows=path.training_rows,validation_rows=sum(b.size for b in validation)))
        for block in validation:
            key=str(block.trade_date)
            if key in validation_rows and validation_rows[key]!=block.size:raise ContractError('共同评价池行数不同')
            validation_rows[key]=block.size
        evidence=[];advance=path.advance
        def measured(iteration):
            wall=active_monotonic();thread_cpu=time.thread_time();completed=False
            try:
                scores=advance(iteration);completed=True;return scores
            finally:
                evidence.append(dict(iteration=path.iteration,requested_iteration=iteration,completed=completed,
                    wall_seconds=active_monotonic()-wall,cpu_seconds=time.thread_time()-thread_cpu,cumulative=dict(counters)))
        path.advance=measured;paths.append(path);timings.append(counters);timelines.append(evidence)
        if len(paths)==len(folds)*len(candidates):setup_cpu=time.process_time()-cpu
        return path
    cache=create_dataset_cache(inputs.HOT/'inputs.json',inputs.HOT/'b5-bins',16,
        input_identity=data.document['input_hash'],temporary_root=inputs.HOT)
    cache.check_fields=restore_current_weights
    record=dict(purpose=PURPOSE,case=case,input_hash=data.document['input_hash'],contract_hash=contract.contract_hash(),
        model_threads=1,workers=16,bin_threads=16,approved_search=False,max_seconds=max_seconds,
        folds=[dict(id=f.fold_id,train_start=str(f.train_dates[0]),train_end=str(f.train_dates[-1]),
            validation_start=str(f.validation_dates[0]),validation_end=str(f.validation_dates[-1])) for f in folds])
    result=None
    try:
        result,states=run_cohort(contract,units[0],folds,data.block,manifest_hash=logical_hash(record),
            threads=1,workers=16,path_factory=factory,subsets=subset,dataset_cache=cache)
        fit_cpu=time.process_time()-cpu
        record.update(status='completed',result=result)
        models=[]
        for fold,_,fold_paths in states:
            for i,path in enumerate(fold_paths):
                target=output/(fold.fold_id+'-'+str(i)+'.txt')
                models.append(dict(path=str(target),**path.save(target),sha256=sha256(target)))
        record['models']=models
    except TimeLimit as error:
        fit_cpu=time.process_time()-cpu
        record.update(status='time_limit',message=str(error))
    finally:
        supplement_error=None
        if case['id']=='reg-five-morning' and len(paths)==len(folds):
            try:
                record['m10_supplement']=measure_m10_supplement(contract,folds,paths,data,candidates[0],subset,
                    source_completed=record.get('status')=='completed')
            except Exception as error:
                supplement_error=error
                record.update(status='supplement_error',supplement_error=dict(type=type(error).__name__,message=str(error)))
        record.update(wall_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu,
            active_wall_seconds=active_monotonic()-active_started,
            setup_cpu_seconds=setup_cpu,fit_cpu_seconds=fit_cpu,path_dimensions=dimensions,
            validation_rows_by_day=validation_rows,
            path_timings=[dict(r) for r in timings],path_checkpoints=timelines,
            round_progress=round_progress,dataset_cache=cache.summary(),finished_utc=datetime.now(timezone.utc).isoformat())
        for path in paths:path.close()
        cache.close()
        immutable_json(output/'measurement.json',record)
        if supplement_error is not None:raise ContractError('10分钟补算成本失败，源记录已保留') from supplement_error
    return record


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--revision',required=True)
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--case');group.add_argument('--suite',action='store_true')
    group.add_argument('--native-weight-check',action='store_true')
    parser.add_argument('--max-seconds',type=int,default=1800)
    parser.add_argument('--capacity-proof',nargs=2)
    parser.add_argument('--remeasure',nargs='*',default=[])
    parser.add_argument('--attempt',type=int,default=1);args=parser.parse_args()
    if os.name!='posix' or os.getuid()!=1007 or not 1<=args.attempt<=32:raise ContractError('只能在wangly受限运行实测')
    if not 60<=args.max_seconds<=1800:raise ContractError('单项测量必须在60至1800秒内')
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=inputs.REPO,text=True).strip()!=args.revision:
        raise ContractError('执行版本不同')
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    contract=load_contract()
    if args.remeasure and (not args.suite or set(args.remeasure)-{r['id'] for r in cases(contract)}):
        raise ContractError('只能延长预登记的套件成本项')
    if args.native_weight_check:
        import pytest
        raise SystemExit(pytest.main([str(Path(__file__).parent/'tests/test_measure_szse344_search_design.py')+
            '::test_native_uniform_weight_rebind_matches_fresh_model','-q','--basetemp',
            str(inputs.HOT/'b5-native-weight-check-r01')]))
    if args.suite:
        plan=cases(contract);completed=[]
        with coordination_lock(Path('/home/wangly/hdd-store/scratch/sirui/locks/heavy_task.lock')):
            admitted=cost_capacity()
        proof_path=inputs.CONTROL/f'b5-admission-r{args.attempt:02}.json'
        immutable_json(proof_path,dict(purpose=PURPOSE,revision=args.revision,parent_pid=os.getpid(),
            boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),input_sha256=INPUT_SHA,
            created_monotonic=time.monotonic(),capacity=admitted))
        inputs.emit('measurement_suite',cases=plan,first_four_limit_seconds=600,other_limit_seconds=300,
            per_case_cap_seconds=args.max_seconds)
        for i,row in enumerate(plan):
            reused=None if row['id'] in args.remeasure else reusable_measurement(row,args.attempt)
            if reused is not None:
                measured,value=reused
                completed.append(dict(case=row['id'],status=value['status'],wall_seconds=value['wall_seconds'],
                    measurement=str(measured),sha256=sha256(measured),reused=True))
                inputs.emit('measurement_reused',case=row['id'],path=str(measured))
                continue
            remaining=remaining_budget(inputs.CONTROL/'b5-budget.json',now=time.monotonic(),
                boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
            if remaining<120:
                inputs.emit('measurement_budget_exhausted',remaining=remaining,unmeasured=[r['id'] for r in plan[i:]])
                break
            maximum=min(600 if i<4 else 300,args.max_seconds,int(remaining-60))
            subprocess.run([sys.executable,str(Path(__file__).resolve()),'--revision',args.revision,
                '--case',row['id'],'--attempt',str(args.attempt),'--max-seconds',str(maximum),
                '--capacity-proof',str(proof_path),sha256(proof_path)],check=True)
            measured=inputs.HOT/'b5'/(row['id']+f'-r{args.attempt:02}')/'measurement.json'
            value=json.loads(measured.read_text())
            completed.append(dict(case=row['id'],status=value['status'],wall_seconds=value['wall_seconds'],
                measurement=str(measured),sha256=sha256(measured)))
        immutable_json(inputs.CONTROL/f'b5-suite-r{args.attempt:02}.json',dict(purpose=PURPOSE,
            execution_revision=args.revision,cases=completed,planned_count=len(plan),approved=False))
        inputs.emit('measurement_suite_complete',completed=len(completed),planned=len(plan))
        return
    case=next((r for r in cases(contract) if r['id']==args.case),None)
    if case is None:raise ContractError('未知预先指定测量项')
    with coordination_lock(Path('/home/wangly/hdd-store/scratch/sirui/locks/heavy_task.lock')):
        if args.capacity_proof:admission_from_parent(*args.capacity_proof,args.revision)
        else:cost_capacity()
        kept=sum(p.stat().st_size for p in inputs.HOT.rglob('*') if p.is_file())
        if kept+6*1024**3>16*1024**3:raise ContractError('热暂存没有预留分箱与模型发布峰值')
        remaining=remaining_budget(inputs.CONTROL/'b5-budget.json',now=time.monotonic(),
            boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
        result=measure(case,inputs.HOT/'b5'/(args.case+f'-r{args.attempt:02}'),
            deadline=time.perf_counter()+remaining-30,max_seconds=args.max_seconds)
        inputs.emit('measurement_complete',case=case['id'],status=result['status'],wall=result['wall_seconds'],cpu=result['cpu_seconds'])


if __name__=='__main__':main()
