"""B2/B3 有界实测：只消费 Development 的已签收因子和 atlas 收益。"""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import contextmanager
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import date
from functools import lru_cache
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import time
import math

import _bootstrap
import numpy as np
import pandas as pd

from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.open5m_330_candidates import build_formal_candidates
from algobench.ml.open5m_330_runtime import DayBlock
from algobench.ml.open5m_330_data import history_policy_from_method,training_dates_for_policy
from algobench.ml.open5m_330_evaluation import select_quantile_group, QuantileGroup
from algobench.ml.szse344_contract import load_contract, checkpoints, immutable_json
from algobench.ml.szse344_data import preprocess_features
from algobench.ml.szse344_evaluation import CohortStopper, checkpoint_summary, evaluate_checkpoint, tracked_lanes
from algobench.ml.szse344_runtime import NativePath, sha256, run_cohort
from algobench.ml.szse344_search import tree_catalog

COLLECTION_SHA = '3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6'
PURPOSE = 'timing_and_equivalence_only'
FORMAL_TRIAL_PURPOSE = 'formal_label_capacity_trial_only'


@contextmanager
def coordination_lock(path):
    """与仍使用既有scratch的阶段互斥，不修改其运行配置。"""
    lock=None
    if path is not None:
        path=Path(path)
        if (not path.is_absolute() or path.name!='heavy_task.lock' or path.is_symlink()
                or not path.is_file()):
            raise ContractError('协调锁必须是已核对的现有heavy_task文件')
        from run_guarded import _acquire_lock
        lock=_acquire_lock(path)
    try:
        yield
    finally:
        if lock is not None:lock.close()


def partition_selector(scores, *, quantile, tail):
    """有限截面上只求门槛次序统计量，保留门槛全部并列。"""
    score=np.asarray(scores,dtype=np.float64)
    if score.ndim!=1 or not score.size or not 0<quantile<1 or tail not in ('top','bottom'):
        raise ContractError('分位选择参数无效')
    if not np.isfinite(score).all():
        return select_quantile_group(score,quantile=quantile,tail=tail)
    depth=math.ceil(quantile*score.size)
    oriented=-score if tail=='top' else score
    cutoff=np.partition(oriented,depth-1)[depth-1]
    members=oriented<=cutoff
    return QuantileGroup(members,depth,int(members.sum())-depth)


class SortedSelector:
    """同一截面复用排序；最多保留两条腿，并核对分数未变。"""
    def __init__(self):
        self.cache=[]

    def __call__(self,scores,*,quantile,tail):
        score=np.asarray(scores,dtype=np.float64)
        if score.ndim!=1 or not score.size or not 0<quantile<1 or tail not in ('top','bottom'):
            raise ContractError('分位选择参数无效')
        if not np.isfinite(score).all():
            return select_quantile_group(score,quantile=quantile,tail=tail)
        previous=next((r for r in self.cache if r[0] is score and np.array_equal(r[1],score)),None)
        if previous is None:
            previous=(score,score.copy(),np.sort(score))
            self.cache=[r for r in self.cache if r[0] is not score][-1:]+[previous]
        depth=math.ceil(quantile*score.size)
        cutoff=previous[2][-depth if tail=='top' else depth-1]
        members=score>=cutoff if tail=='top' else score<=cutoff
        return QuantileGroup(members,depth,int(members.sum())-depth)


def digest(values):
    return hashlib.sha256(values.tobytes()).hexdigest()


def selected_keys(candidate, scores, blocks, selector=select_quantile_group):
    result=[]
    for values,block in zip(scores,blocks,strict=True):
        groups={}
        for q in ((.01,.05,.1,.2) if candidate['family']=='regression' else (candidate['quantile'],)):
            for side in ('L','S'):
                tail='top' if side=='L' or candidate['family']=='ranking' and candidate['side']=='short' else 'bottom'
                mask=selector(values,quantile=q,tail=tail).members
                mask &= ~(block.no_long if side=='L' else block.no_short)
                groups[f'{side}:{q}']=logical_hash(block.stock_codes[mask].tolist())
        result.append(dict(date=str(block.trade_date),groups=groups))
    return result


def prepare(collection_path, atlas, prices, output):
    """复用 atlas 原生因子缓存，逐日回到生产 COMMIT/receipt 核对绑定。"""
    from build_factor_result_collection import load_collection
    import pyarrow as pa
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    if sha256(collection_path) != COLLECTION_SHA:
        raise ContractError('683日集合身份不符')
    collection = load_collection(collection_path, hot_root=output/'collection-hot')
    identity = json.loads((atlas/'identity.json').read_text())
    labels = json.loads((prices/'labels.json').read_text())
    transfer = json.loads((prices/'ATLAS_TRANSFER.json').read_text())
    transferred = {r['path']: r for r in transfer['files']}
    if transferred['labels.json']['sha256'] != sha256(prices/'labels.json'):
        raise ContractError('atlas标签清单未通过传输核对')
    if (identity['collection_sha256'] != COLLECTION_SHA or identity['columns'] != collection.columns
            or identity['dates'] != collection.dates or len(collection.dates) != 683):
        raise ContractError('atlas因子缓存与原生集合不同')
    dates = [d for d in collection.dates if d <= '2025-09-30']
    load_contract().folds(dates)
    by_day = {r['date']: r for r in labels['days']}
    raw_matrix = np.load(atlas/'matrix.npy', mmap_mode='r')
    slots = identity['slots']
    output.mkdir(parents=True, exist_ok=False)
    started = time.perf_counter()

    def one(day):
        t = time.perf_counter()
        i = identity['dates'].index(day)
        cached = json.loads((atlas/'matrix-days'/f'{day}.json').read_text())
        store = collection.store_for(day)
        base = store._base(day, 'model328')
        marker = store.read_json(base/'COMMIT.json')
        receipt, receipt_sha = store.publisher.read_json(store.root/base/'receipt.json', with_sha256=True)
        panel, = [r for r in receipt['artifacts'] if r['role'] == 'panel']
        if (receipt_sha != marker['receipt_sha256'] or receipt_sha != cached['receipt_sha256']
                or marker['run_identity_sha256'] != store.identity_hash
                or receipt['run_identity_sha256'] != store.identity_hash
                or receipt['status'] != 'accepted' or receipt['date'] != day
                or receipt['columns'] != collection.columns or not receipt['business_correctness_passed']
                or not receipt['resource_passed'] or panel['sha256'] != cached['panel_sha256']):
            raise ContractError('生产签收与因子缓存绑定不同：'+day)
        x = np.array(raw_matrix[i*slots:i*slots+cached['rows']])
        key_path = atlas/'keys'/f'{day}.parquet'
        if digest(x) != cached['matrix_sha256'] or sha256(key_path) != cached['keys_sha256']:
            raise ContractError('因子缓存字节不同：'+day)
        keys = pd.read_parquet(key_path)
        label_path = prices/'labels'/f'{day}.parquet'
        if (sha256(label_path) != by_day[day]['sha256']
                or transferred[f'labels/{day}.parquet']['sha256'] != by_day[day]['sha256']):
            raise ContractError('测速收益未签收：'+day)
        frame = keys.merge(pd.read_parquet(label_path), on=['date','code'], how='left', validate='one_to_one')
        read_seconds = time.perf_counter()-t
        t = time.perf_counter()
        panel = pd.concat([keys,pd.DataFrame(x,columns=collection.columns)],axis=1)
        scaled = preprocess_features(panel, dict.fromkeys(collection.columns,'stock'))
        scale_seconds = time.perf_counter()-t
        t = time.perf_counter()
        destination = output/f'{day}.npz'
        np.savez(destination, x=scaled[collection.columns].to_numpy(float), codes=keys['code'].to_numpy(dtype='U6'),
            m10=frame['ret_10m'].to_numpy(float), morning=frame['ret_lunch'].to_numpy(float), close=frame['ret_close'].to_numpy(float))
        return dict(date=day,path=str(destination),sha256=sha256(destination),rows=len(keys),read_seconds=read_seconds,
            scale_seconds=scale_seconds,write_seconds=time.perf_counter()-t,source=cached,label_sha256=by_day[day]['sha256'])

    rows=[]
    with ThreadPoolExecutor(max_workers=16) as pool:
        for row in pool.map(one, dates):
            rows.append(row)
            if len(rows)%25==0 or len(rows)==len(dates):
                print(json.dumps(dict(phase='prepare',completed=len(rows),total=len(dates),seconds=time.perf_counter()-started)),flush=True)
    result=dict(schema='szse344-benchmark-input-v1',purpose=PURPOSE,collection_sha256=COLLECTION_SHA,
        atlas_labels_sha256=sha256(prices/'labels.json'),columns=collection.columns,dates=dates,days=rows,
        wall_seconds=time.perf_counter()-started,execution_filters=False)
    immutable_json(output/'inputs.json',result)
    return result


class Inputs:
    def __init__(self,path,horizon='close',feature_order='native'):
        self.doc=json.loads(Path(path).read_text())
        if self.doc['schema']!='szse344-benchmark-input-v1' or self.doc['purpose']!=PURPOSE:
            raise ContractError('不是测速输入')
        self.horizon=horizon
        if feature_order not in ('native','C'):raise ContractError('未知特征内存布局')
        self.feature_order=feature_order
        self.rows={r['date']:r for r in self.doc['days']}
        self.cache={}

    def block(self,day):
        key=str(day)
        if key not in self.cache:
            self.cache[key]=self.load(key)
        return self.cache[key]

    def load(self,day):
        key=str(day)
        row=self.rows[key]
        if sha256(row['path'])!=row['sha256']:
            raise ContractError('测速输入字节不同')
        with np.load(row['path']) as z:
            y=z[self.horizon]
            x=z['x']
            if self.feature_order=='C':x=np.ascontiguousarray(x)
            # atlas无执行参考字段；所有实验均只用于成本和等价核对。
            return DayBlock(date.fromisoformat(key),x,y,np.isfinite(y),
                np.zeros(len(y),bool),np.zeros(len(y),bool),z['codes'])


def representative_cases(contract):
    trees=tree_catalog(contract)
    criteria=[lambda t:t['learning_rate']==.1,
        lambda t:t['learning_rate']==.01 and t['num_leaves']==max(x['num_leaves'] for x in trees),
        lambda t:t['num_leaves']==3,
        lambda t:t['learning_rate']==.03,
        lambda t:t['max_bin']==63 and t['feature_fraction']<1,
        lambda t:t['max_bin']==255 and t['bagging_fraction']<1]
    selected=[]
    for predicate in criteria:
        options=[t for t in trees if predicate(t) and t['tree_id'] not in {x['tree_id'] for x in selected}]
        if not options:
            raise ContractError('代表树覆盖不足')
        selected.append(options[0])
    methods=list(contract.science.methods.method_candidates())
    regression=next(m for m in methods if m['target_id']=='R1' and m['history_id']=='full_no_decay' and m['date_weight_alpha']==0)
    ranker=next(m for m in methods if m['family']=='ranking' and m['history_id']=='full_no_decay')
    rolling=next(m for m in methods if m['target_id']=='R1' and m['history_id']=='rolling_120' and m['date_weight_alpha']==0)
    cases=[]
    for i,t in enumerate(selected):
        for fold in (0,7,14):
            method=regression if (i+fold)%2==0 else ranker
            candidate=next(c for c in build_formal_candidates(contract.science,[t],methods) if c['method_id']==method['method_id'])
            cases.append(dict(id=f'tree{i}-fold{fold}',candidate=candidate,fold=fold))
    c=next(c for c in build_formal_candidates(contract.science,[selected[0]],methods) if c['method_id']==rolling['method_id'])
    cases.append(dict(id='rolling120-last',candidate=c,fold=14))
    # 先完成跨度覆盖，再补齐每套树的首、中、末折。
    priority=[f'tree{i}-fold{(0,7,14)[i%3]}' for i in range(6)]+['rolling120-last']
    return sorted(cases,key=lambda c:(priority.index(c['id']) if c['id'] in priority else len(priority),c['id']))


def registered_case(case_id,*,method_id=None,tree_id=None):
    contract=load_contract()
    case=next((c for c in representative_cases(contract) if c['id']==case_id),None)
    if case is None:raise ContractError('未知代表组合')
    if method_id is None and tree_id is None:return case
    tree=next((t for t in tree_catalog(contract) if t['tree_id']==(tree_id or case['candidate']['tree_id'])),None)
    methods=list(contract.science.methods.method_candidates())
    if tree is None or (method_id or case['candidate']['method_id']) not in {m['method_id'] for m in methods}:
        raise ContractError('实测只能使用合同已登记的树与方法')
    selected=next(c for c in build_formal_candidates(contract.science,[tree],methods)
        if c['method_id']==(method_id or case['candidate']['method_id']))
    return {**case,'candidate':selected}


class TimeLimit(Exception):
    pass


def create_dataset_cache(inputs_path,root,bin_threads,*,input_identity=None,temporary_root=None):
    if root is None:
        if bin_threads is not None:raise ContractError('独立分箱线程需要显式分箱缓存')
        return None
    from algobench.ml.szse344_dataset_cache import DatasetCache
    return DatasetCache(root,input_identity or sha256(inputs_path)+':close',bin_threads=bin_threads,
        temporary_root=Path(temporary_root).resolve() if temporary_root else Path(inputs_path).resolve().parents[1])


def fit_case(inputs_path,case,output,*,threads=1,ceiling=None,seconds=1800,selector='reference',dataset_cache=None,bin_threads=None):
    """单折成本诊断；停止指标与正式路径相同，OOF范围明确记录为本折。"""
    import pyarrow as pa
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    output=Path(output)
    output.mkdir(parents=True,exist_ok=False)
    contract=load_contract()
    from algobench.ml import szse344_evaluation as evaluation
    if selector not in ('reference','partition','sorted'):
        raise ContractError('未知测速选择器')
    evaluation.select_quantile_group={'reference':select_quantile_group,'partition':partition_selector,
        'sorted':SortedSelector()}[selector]
    data=Inputs(inputs_path)
    fold=contract.folds(data.doc['dates'])[case['fold']]
    c=case['candidate']
    started,cpu=time.perf_counter(),time.process_time()
    timing=defaultdict(float)
    round_seconds=[]
    def observe(phase,elapsed):
        timing[phase]+=elapsed
        if phase=='round':
            round_seconds.append(elapsed)
            if len(round_seconds)%10==0:
                with (output/'rounds.jsonl').open('a') as f:
                    f.write(json.dumps(dict(round=len(round_seconds),last_10=round_seconds[-10:]))+'\n')
            if time.perf_counter()-started>=seconds:
                raise TimeLimit()
    t=time.perf_counter()
    train=[data.block(d) for d in fold.train_dates]
    validation=[data.block(d) for d in fold.validation_dates]
    timing['input_read']=time.perf_counter()-t
    path=None
    curve=[]
    stopper=CohortStopper(c['learning_rate'],tracked_lanes(c))
    status='round_ceiling'
    bins=None
    try:
        bins=create_dataset_cache(inputs_path,dataset_cache,bin_threads)
        path=NativePath(contract,c,train,validation,threads=threads,observer=observe,
            **({'dataset_cache':bins} if bins else {}))
        for iteration in checkpoints(c['learning_rate'],min(c['max_boost_round'],ceiling or c['max_boost_round'])):
            scores=path.advance(iteration)
            t=time.perf_counter()
            records,_=evaluate_checkpoint(c,scores,validation)
            summary=checkpoint_summary(records)
            tracked={(r['strategy'],r['q']):r for r in summary if (r['strategy'],r['q']) in stopper.lanes}
            stop=stopper.update(iteration,tracked)
            timing['evaluation']+=time.perf_counter()-t
            t=time.perf_counter()
            curve.append(dict(iteration=iteration,records=records,prediction_sha256=[digest(s) for s in scores],
                selected=selected_keys(c,scores,validation,evaluation.select_quantile_group)))
            timing['audit']+=time.perf_counter()-t
            if stop:
                status='patience'
                break
    except TimeLimit:
        status='censored_30_minutes' if seconds==1800 else 'censored_time_limit'
    finally:
        metadata={}
        try:
            if path is not None:
                try:
                    t=time.perf_counter()
                    metadata=path.save(output/'model.txt')
                    scores=path.advance(path.iteration)
                    np.savez(output/'predictions.npz',**{str(i):s for i,s in enumerate(scores)})
                    timing['write']=time.perf_counter()-t
                finally:path.close()
        finally:
            if bins:bins.close()
    result=dict(schema='szse344-benchmark-case-v1',purpose=PURPOSE,case=case,threads=threads,selector=selector,
        status=status,stop_scope='single_validation_fold',rounds=len(round_seconds),timing=dict(timing),
        curve=curve,model=metadata,wall_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu,
        train_days=len(train),train_rows=sum(b.size for b in train),validation_days=len(validation),
        admitted_train_days=len(training_dates_for_policy([b.trade_date for b in train],history_policy_from_method(c))),
        admitted_train_rows=path.training_rows if path is not None else None,
        dataset_cache=bins.summary() if bins else None,
        prediction_sha256=sha256(output/'predictions.npz') if path is not None else None,
        model_sha256=sha256(output/'model.txt') if path is not None else None)
    immutable_json(output/'result.json',result)
    print(json.dumps(dict(id=case['id'],status=status,rounds=result['rounds'],seconds=result['wall_seconds'])),flush=True)
    return result


def suite(inputs,output,seconds=7200,completed_root=None):
    output=Path(output)
    output.mkdir(parents=True,exist_ok=False)
    contract=load_contract()
    cases=representative_cases(contract)
    immutable_json(output/'cases.json',dict(purpose=PURPOSE,cases=cases))
    started=time.perf_counter()
    rows=[]
    reused=[]
    for case in cases:
        previous=Path(completed_root)/case['id'] if completed_root else None
        if previous is not None and (previous/'result.json').exists():
            row=json.loads((previous/'result.json').read_text())
            if (row['case']!=case or row['purpose']!=PURPOSE or row['threads']!=16
                    or row.get('selector','reference')!='reference'
                    or sha256(previous/'model.txt')!=row['model_sha256']
                    or sha256(previous/'predictions.npz')!=row['prediction_sha256']):
                raise ContractError('已完成测速单元的身份或载荷不同')
            rows.append(row)
            reused.append(dict(case=case['id'],root=str(previous),result_sha256=sha256(previous/'result.json')))
            continue
        remaining=seconds-(time.perf_counter()-started)
        if remaining<5:
            break
        rows.append(fit_case(inputs,case,output/case['id'],threads=16,seconds=min(1800,remaining)))
    immutable_json(output/'summary.json',dict(purpose=PURPOSE,completed=len(rows),planned=len(cases),
        wall_seconds=time.perf_counter()-started,results=rows,reused=reused))


def inventory(inputs_path,output):
    """只读取标签小数组，列出历史窗口实际纳入的行数。"""
    data=Inputs(inputs_path)
    days=[]
    for day,row in sorted(data.rows.items()):
        if sha256(row['path'])!=row['sha256']:
            raise ContractError('测速输入字节不同')
        with np.load(row['path']) as z:
            count=len(z['codes'])
            valid={h:int(np.isfinite(z[h]).sum()) for h in ('m10','morning','close')}
            if any(len(z[h])!=count for h in valid):
                raise ContractError('标签与股票键行数不同')
        days.append(dict(date=day,rows=count,valid=valid))
    by_day={r['date']:r for r in days}
    contract=load_contract()
    folds=contract.folds(data.doc['dates'])
    cases=[]
    for case in representative_cases(contract):
        fold=folds[case['fold']]
        admitted=training_dates_for_policy(fold.train_dates,history_policy_from_method(case['candidate']))
        cases.append(dict(id=case['id'],fold_id=fold.fold_id,provided_days=len(fold.train_dates),
            provided_rows=sum(by_day[str(d)]['rows'] for d in fold.train_dates),
            admitted_days=len(admitted),
            admitted_rows={h:sum(by_day[str(d)]['valid'][h] for d in admitted) for h in ('m10','morning','close')}))
    report=dict(purpose=PURPOSE,inputs_sha256=sha256(inputs_path),days=days,cases=cases)
    immutable_json(output,report)
    return report


def topology(inputs,output,rounds=100):
    """同一8任务包，独立进程，完整模型和预测留给逐位核对。"""
    output=Path(output)
    output.mkdir(parents=True,exist_ok=False)
    case=representative_cases(load_contract())[0]
    rows=[]
    for workers,threads in ((1,16),(2,8),(4,4),(8,2)):
        t=time.perf_counter()
        with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('spawn')) as pool:
            futures=[pool.submit(fit_case,inputs,{**case,'id':f'replica{i}'},output/f'{workers}x{threads}'/str(i),
                threads=threads,ceiling=rounds) for i in range(8)]
            results=[f.result() for f in futures]
        rows.append(dict(workers=workers,threads=threads,wall_seconds=time.perf_counter()-t,
            cpu_seconds=sum(r['cpu_seconds'] for r in results),tasks=8,rounds=rounds))
        immutable_json(output/f'{workers}x{threads}.json',rows[-1])
    immutable_json(output/'summary.json',dict(purpose=PURPOSE,topologies=rows))


def evaluation_probe(inputs_path,baseline,output):
    """同一正式评价函数交错计时，读取实际模型预测并精确核对累计量。"""
    from algobench.ml import szse344_evaluation as evaluation
    contract=load_contract()
    data=Inputs(inputs_path)
    source=json.loads((baseline/'result.json').read_text())
    c=source['case']['candidate']
    fold=contract.folds(data.doc['dates'])[source['case']['fold']]
    blocks=[data.block(d) for d in fold.validation_dates]
    with np.load(baseline/'predictions.npz') as z:scores=[z[str(i)] for i in range(len(blocks))]
    samples=defaultdict(list)
    original=evaluation.select_quantile_group
    reference=None
    try:
        for _ in range(10):
            for name in ('reference','partition','sorted','sorted','partition','reference'):
                selector={'reference':select_quantile_group,'partition':partition_selector,'sorted':SortedSelector()}[name]
                evaluation.select_quantile_group=selector
                start=time.perf_counter()
                result=evaluate_checkpoint(c,scores,blocks)
                elapsed=time.perf_counter()-start
                if reference is None:reference=result
                if json.dumps(result,sort_keys=True)!=json.dumps(reference,sort_keys=True):
                    raise ContractError('评价累计量或日结果不等价')
                if selected_keys(c,scores,blocks,selector)!=selected_keys(c,scores,blocks):
                    raise ContractError('检查点入选股票集合不等价')
                samples[name].append(elapsed)
    finally:
        evaluation.select_quantile_group=original
    report=dict(purpose=PURPOSE,case=source['case'],inputs_sha256=sha256(inputs_path),
        baseline_model_sha256=source['model_sha256'],samples=dict(samples),passed=True)
    immutable_json(output,report)
    print(json.dumps({k:float(np.median(v)) for k,v in samples.items()}),flush=True)


def cohort_probe(inputs_path,case,output,*,threads=1,workers=16,cache_days=8,fold_indices=(0,7,14),dataset_cache=None,bin_threads=None,
                 feature_order='native',formal_horizon=None,temporary_root=None):
    """使用正式共同检查点函数测量折初始化、缓存和训练调度。"""
    output.mkdir(parents=True,exist_ok=False)
    contract=load_contract()
    purpose=FORMAL_TRIAL_PURPOSE if formal_horizon else PURPOSE
    prepared=None
    if formal_horizon:
        if feature_order!='native':raise ContractError('正式标签实测使用正式日块布局')
        if dataset_cache is not None and temporary_root is None:
            raise ContractError('正式标签分箱实测需要已登记热目录')
        from types import SimpleNamespace
        from algobench.ml.szse344_inputs import PreparedInputs
        prepared=PreparedInputs(contract,inputs_path,formal_horizon,cache_days=cache_days)
        data=SimpleNamespace(doc=prepared.document,load=prepared.load)
        case={**case,'horizon':formal_horizon}
    else:data=Inputs(inputs_path) if feature_order=='native' else Inputs(inputs_path,feature_order=feature_order)
    folds=contract.folds(data.doc['dates'])
    if not fold_indices or len(set(fold_indices))!=len(fold_indices) or any(i<0 or i>=len(folds) for i in fold_indices):
        raise ContractError('实测折必须唯一且在正式折集合内')
    folds=[folds[i] for i in fold_indices]
    subsets=prepared.subsets([d for f in folds for d in f.validation_dates]) if prepared is not None else None
    bins=None
    counters=defaultdict(float)
    def load(day):
        t=time.perf_counter()
        block=data.load(day)
        counters['input_read']+=time.perf_counter()-t
        counters['day_loads']+=1
        return block
    block_for=lru_cache(maxsize=cache_days)(load)
    paths=[]
    def factory(*args,**kwargs):
        timing=defaultdict(float)
        path_index=len(paths)
        def observe(phase,seconds):
            timing[phase]+=seconds
            if phase=='round':
                timing['rounds']+=1
                if timing['rounds']%100==0:
                    print(json.dumps(dict(phase='cohort',path=path_index,rounds=timing['rounds'],
                        train_seconds=timing['round'])),flush=True)
        path=NativePath(*args,**kwargs,observer=observe)
        advance=path.advance
        evidence=[]
        def measured(iteration):
            scores=advance(iteration)
            t=time.perf_counter()
            evidence.append(dict(iteration=iteration,prediction_sha256=[digest(s) for s in scores],
                selected=selected_keys(case['candidate'],scores,path.validation)))
            timing['audit']+=time.perf_counter()-t
            return scores
        path.advance=measured
        paths.append((path,timing,evidence))
        return path
    unit=dict(unit_id='benchmark-'+case['id'],candidates=[case['candidate']])
    try:
        bins=(create_dataset_cache(inputs_path,dataset_cache,bin_threads,input_identity=data.doc['input_hash'],temporary_root=temporary_root)
            if prepared is not None else create_dataset_cache(inputs_path,dataset_cache,bin_threads))
        result,states=run_cohort(contract,unit,folds,block_for,manifest_hash=logical_hash(dict(purpose=purpose,case=case)),
            threads=threads,workers=workers,path_factory=factory,dataset_cache=bins,subsets=subsets)
        for (fold,_,fold_paths),(path,timing,evidence) in zip(states,paths,strict=True):
            target=output/fold.fold_id
            target.mkdir()
            detail=path.save(target/'model.txt')
            curve=[]
            for item in evidence:
                records=[{k:v for k,v in r.items() if k not in ('iteration','fold_id')} for r in result['records']
                    if r['fold_id']==fold.fold_id and r['iteration']==item['iteration']]
                curve.append(dict(**item,records=records))
            scores=NativePath.advance(path,result['stopped_iteration'])
            np.savez(target/'predictions.npz',**{str(i):s for i,s in enumerate(scores)})
            immutable_json(target/'result.json',dict(status=result['stop_reason'],rounds=result['stopped_iteration'],
                threads=threads,curve=curve,model=detail,model_sha256=sha256(target/'model.txt'),
                prediction_sha256=sha256(target/'predictions.npz')))
        report=dict(purpose=purpose,case=case,threads=threads,workers=workers,cache_days=cache_days,
            stop_scope='complete_development_oof' if tuple(fold_indices)==tuple(range(15)) else 'representative_folds',
            feature_order=feature_order,
            folds=[f.fold_id for f in folds],inputs_sha256=sha256(inputs_path),
            counters=dict(counters),path_timings=[dict(t) for _,t,_ in paths],
            admitted_train_rows=[getattr(p,'training_rows',None) for p,_,_ in paths],
            cache=block_for.cache_info()._asdict(),result=result)
        report['dataset_cache']=bins.summary() if bins else None
        immutable_json(output/'cohort.json',report)
        print(json.dumps(dict(case=case['id'],threads=threads,workers=workers,cache_days=cache_days,
            stopped=result['stopped_iteration'],wall=result['wall_seconds'],counters=dict(counters))),flush=True)
    finally:
        try:
            for path,_,_ in paths:path.close()
        finally:
            if bins:bins.close()


def compare_runs(left,right):
    left,right=Path(left),Path(right)
    a,b=[json.loads((p/'result.json').read_text()) for p in (left,right)]
    def model(path):
        return '\n'.join(line for line in (path/'model.txt').read_text().splitlines()
            if not line.startswith('[num_threads:'))
    differences=[]
    for path,row in ((left,a),(right,b)):
        if sha256(path/'model.txt')!=row['model_sha256']:differences.append('model_artifact_sha256')
        if row.get('prediction_sha256') and sha256(path/'predictions.npz')!=row['prediction_sha256']:
            differences.append('prediction_artifact_sha256')
    if a.get('case') and b.get('case') and any(a['case'][k]!=b['case'][k] for k in ('candidate','fold')):
        differences.append('scientific_configuration')
    if model(left)!=model(right):differences.append('model_export_except_num_threads')
    if (a['status'],a['rounds'])!=(b['status'],b['rounds']):differences.append('stopping')
    if len(a['curve'])!=len(b['curve']):differences.append('checkpoint_count')
    if best_checkpoints(a['curve'])!=best_checkpoints(b['curve']):differences.append('best_checkpoints')
    maximum=0.
    for x,y in zip(a['curve'],b['curve']):
        if (x['iteration'],x['selected'])!=(y['iteration'],y['selected']):differences.append('checkpoint_selection')
        if len(x['records'])!=len(y['records']):differences.append('checkpoint_record_count')
        for xr,yr in zip(x['records'],y['records']):
            if {k:v for k,v in xr.items() if k not in ('total','long','short')}!={k:v for k,v in yr.items() if k not in ('total','long','short')}:
                differences.append('checkpoint_discrete')
            for key in ('total','long','short'):
                for field in ('n','sum','sum_sq'):
                    v,w=xr[key][field],yr[key][field]
                    if abs(v-w)>1e-12*max(abs(v),abs(w)):
                        differences.append('checkpoint_accumulator')
    with np.load(left/'predictions.npz') as x,np.load(right/'predictions.npz') as y:
        if x.files!=y.files:differences.append('prediction_keys')
        for k in x.files:
            if k not in y.files:continue
            v,w=x[k],y[k]
            if v.shape!=w.shape:
                differences.append('prediction_shape')
                continue
            denominator=np.maximum(np.abs(v),np.abs(w))
            relative=np.divide(np.abs(v-w),denominator,out=np.zeros_like(v),where=denominator!=0)
            maximum=max(maximum,float(relative.max(initial=0)))
            if maximum>1e-12:differences.append('prediction_relative_error')
    return dict(passed=not differences,differences=sorted(set(differences)),maximum_relative_error=maximum,
        raw_model_identical=a['model_sha256']==b['model_sha256'],threads=[a['threads'],b['threads']])


def best_checkpoints(curve):
    best={}
    for checkpoint in curve:
        rows=checkpoint.get('metrics')
        if rows is None:rows=checkpoint_summary(checkpoint['records'])
        for row in rows:
            value=row['mean_bp']
            if value is None:continue
            key=json.dumps([row['subset'],row['strategy'],row['q']])
            if key not in best or value>best[key][0]:best[key]=(value,[checkpoint['iteration']])
            elif value==best[key][0]:best[key][1].append(checkpoint['iteration'])
    return {k:v[1] for k,v in best.items()}


def equivalent_payload(left,right):
    if isinstance(left,dict) and isinstance(right,dict):
        return left.keys()==right.keys() and all(equivalent_payload(left[k],right[k]) for k in left)
    if isinstance(left,list) and isinstance(right,list):
        return len(left)==len(right) and all(equivalent_payload(a,b) for a,b in zip(left,right))
    if isinstance(left,float) and isinstance(right,float):
        if not math.isfinite(left) or not math.isfinite(right):
            return left==right or math.isnan(left) and math.isnan(right)
        return abs(left-right)<=1e-12*max(abs(left),abs(right))
    return type(left) is type(right) and left==right


def compare_cohorts(left,right):
    a,b=[json.loads((Path(p)/'cohort.json').read_text()) for p in (left,right)]
    differences=[]
    for key in ('purpose','case','folds','inputs_sha256'):
        if a[key]!=b[key]:differences.append(key)
    if best_checkpoints(a['result']['checkpoint_curve'])!=best_checkpoints(b['result']['checkpoint_curve']):
        differences.append('pooled_best_checkpoints')
    excluded={'wall_seconds','cpu_seconds','effective_cores'}
    if not equivalent_payload({k:v for k,v in a['result'].items() if k not in excluded},
            {k:v for k,v in b['result'].items() if k not in excluded}):
        differences.append('pooled_metrics_or_stopping')
    folds={fold:compare_runs(Path(left)/fold,Path(right)/fold) for fold in a['folds'] if fold in b['folds']}
    if not all(r['passed'] for r in folds.values()):differences.append('fold_models_predictions_or_selection')
    return dict(passed=not differences,differences=differences,folds=folds)


def execute(a):
    if a.phase=='prepare':prepare(a.collection,a.atlas,a.prices,a.output)
    elif a.phase=='suite':suite(a.inputs,a.output,min(a.seconds,7200),a.completed_root)
    elif a.phase=='topology':topology(a.inputs,a.output,a.rounds or 100)
    elif a.phase=='evaluation-probe':evaluation_probe(a.inputs,a.baseline,a.output)
    elif a.phase=='inventory':inventory(a.inputs,a.output)
    elif a.phase=='cohort':
        case=registered_case(a.case_id,method_id=a.method_id,tree_id=a.tree_id)
        cohort_probe(a.inputs,case,a.output,threads=a.threads,workers=a.workers,cache_days=a.cache_days,
            fold_indices=tuple(int(i) for i in a.folds.split(',')),dataset_cache=a.dataset_cache,bin_threads=a.bin_threads,
            feature_order=a.feature_order,formal_horizon=a.formal_horizon,temporary_root=a.temporary_root)
    else:
        case=registered_case(a.case_id,method_id=a.method_id,tree_id=a.tree_id)
        fit_case(a.inputs,case,a.output,threads=a.threads,ceiling=a.rounds,seconds=min(a.seconds,1800),selector=a.selector,
            dataset_cache=a.dataset_cache,bin_threads=a.bin_threads)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('phase',choices=('prepare','suite','topology','case','evaluation-probe','cohort','inventory'))
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--inputs',type=Path)
    p.add_argument('--collection',type=Path)
    p.add_argument('--atlas',type=Path)
    p.add_argument('--prices',type=Path)
    p.add_argument('--seconds',type=float,default=7200)
    p.add_argument('--case-id')
    p.add_argument('--threads',type=int,default=16)
    p.add_argument('--rounds',type=int)
    p.add_argument('--baseline',type=Path)
    p.add_argument('--completed-root',type=Path)
    p.add_argument('--workers',type=int,default=16)
    p.add_argument('--cache-days',type=int,default=8)
    p.add_argument('--folds',default='0,7,14')
    p.add_argument('--dataset-cache',type=Path)
    p.add_argument('--bin-threads',type=int)
    p.add_argument('--feature-order',choices=('native','C'),default='native')
    p.add_argument('--method-id')
    p.add_argument('--tree-id')
    p.add_argument('--formal-horizon',choices=('m10','morning','close'))
    p.add_argument('--temporary-root',type=Path)
    p.add_argument('--coordination-lock',type=Path)
    p.add_argument('--selector',choices=('reference','partition','sorted'),default='reference')
    a=p.parse_args()
    if a.formal_horizon and a.phase!='cohort':p.error('正式标签容量实测只使用cohort入口')
    with coordination_lock(a.coordination_lock):
        execute(a)


if __name__=='__main__':
    main()
