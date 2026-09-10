#!/usr/bin/env python3
"""逐日独立验收并归档全历史日包；不修改原业务状态或封存标记。"""
from __future__ import annotations
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import time

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from run_cancel_phase_prescreen import (ROOT, read_json, write_json, file_hash, load_contract,
    audit_inputs, validate_history_day, compare_baseline)
from verify_cancel_phase_prescreen import verify_reference, check_guard
from algobench.cancel_phase_prescreen import descriptor_names, DIRECTIONS


def copy_verified_tree(source, target):
    """复制普通文件并核对内容；允许继续补齐已开始的归档，禁止覆盖不同内容。"""
    source=Path(source);target=Path(target)
    target.mkdir(parents=True,exist_ok=True)
    receipt={}
    for path in sorted(source.rglob('*')):
        relative=path.relative_to(source);out=target/relative
        if path.is_symlink():raise ValueError('source archive contains symlink')
        if path.is_dir():out.mkdir(parents=True,exist_ok=True);continue
        if not path.is_file():raise ValueError('source archive contains nonregular file')
        out.parent.mkdir(parents=True,exist_ok=True)
        if out.exists():
            if out.is_symlink() or file_hash(out)!=file_hash(path):raise ValueError('archive content differs')
        else:
            fd,name=tempfile.mkstemp(prefix=out.name+'.',suffix='.copy',dir=out.parent)
            temp=Path(name);digest=hashlib.sha256()
            try:
                with path.open('rb') as src,os.fdopen(fd,'wb') as dst:
                    while data:=src.read(8*1024*1024):digest.update(data);dst.write(data)
                if file_hash(temp)!=digest.hexdigest():raise ValueError('archive persistence mismatch')
                os.replace(temp,out)
            finally:temp.unlink(missing_ok=True)
        receipt[str(relative)]=file_hash(out)
    actual={str(p.relative_to(target)) for p in target.rglob('*') if p.is_file()}
    if actual!=set(receipt):raise ValueError('archive inventory differs')
    return receipt


def verify_blocks(blocks,factors):
    """按股票、方向、块长归并稀疏直方图，独立检查分母和事件守恒。"""
    keys=pd.MultiIndex.from_frame(factors[['code','direction']])
    idx=keys.get_indexer(pd.MultiIndex.from_frame(blocks[['code','direction']]))
    seconds=pd.Index([5,10,20]).get_indexer(blocks.block_seconds)
    if np.any(idx<0) or np.any(seconds<0) or not blocks.direction.isin(['buy','sell']).all():raise ValueError('unknown block key')
    group=idx*3+seconds
    lengths=np.fromiter((len(v) for v in blocks.age_bin_index),dtype=np.int64,count=len(blocks))
    if not np.array_equal(lengths,[len(v) for v in blocks.age_bin_count]):raise ValueError('sparse block lengths differ')
    bins=np.concatenate(blocks.age_bin_index.to_list()).astype(np.int64,copy=False)
    counts=np.concatenate(blocks.age_bin_count.to_list()).astype(np.int64,copy=False)
    if np.any((bins<0)|(bins>=900)) or np.any(counts<=0):raise ValueError('invalid sparse age block')
    sparse_keys=np.repeat(np.arange(len(blocks),dtype=np.int64),lengths)*900+bins
    if len(np.unique(sparse_keys))!=len(sparse_keys):raise ValueError('duplicate sparse age bin')
    hist=np.zeros((len(factors)*3,900),np.int64)
    np.add.at(hist.ravel(),np.repeat(group,lengths)*900+bins,counts)
    orders=np.zeros(len(factors)*3,np.int64)
    np.add.at(orders,group,blocks.eligible_orders.to_numpy(np.int64))
    hist=hist.reshape(len(factors),3,900);orders=orders.reshape(len(factors),3)
    total=np.flatnonzero(factors.direction.eq('total').to_numpy())
    codes=factors.code.to_numpy()[total]
    buy=keys.get_indexer(pd.MultiIndex.from_arrays([codes,np.repeat('buy',len(codes))]))
    sell=keys.get_indexer(pd.MultiIndex.from_arrays([codes,np.repeat('sell',len(codes))]))
    if np.any(buy<0) or np.any(sell<0):raise ValueError('missing order direction')
    # 分块只存原始订单买卖侧，Total 的计数和分母从两侧合并后独立核对。
    hist[total]=hist[buy]+hist[sell];orders[total]=orders[buy]+orders[sell]
    expected=np.stack(factors.age_histogram)
    np.testing.assert_array_equal(hist,np.repeat(expected[:,None,:],3,axis=1))
    np.testing.assert_array_equal(orders,np.repeat(factors.eligible_orders.to_numpy()[:,None],3,axis=1))


def verify_rv(markets):
    mid=np.stack(markets.quote_mid_grid);mask=np.stack(markets.quote_valid_grid).astype(bool)
    pair=mask[:,1:]&mask[:,:-1];coverage=pair.mean(axis=1)
    np.testing.assert_allclose(coverage,markets.rv_pair_coverage,rtol=1e-12,atol=1e-12)
    if np.any(~np.isfinite(mid[mask])) or np.any(mid[mask]<=0):raise ValueError('invalid observable mid')
    delta=np.zeros_like(mid[:,1:],dtype=float)
    delta[pair]=np.log(mid[:,1:][pair])-np.log(mid[:,:-1][pair])
    squared=np.sum(delta*delta,axis=1);valid=coverage>=.8
    np.testing.assert_allclose(markets.rv_squared.to_numpy()[valid],squared[valid],rtol=1e-12,atol=1e-12)
    np.testing.assert_allclose(markets.rv.to_numpy()[valid],np.sqrt(squared[valid]),rtol=1e-12,atol=1e-12)
    if np.isfinite(markets.rv.to_numpy()[~valid]).any():raise ValueError('RV below required coverage')


def verify_uncertainty(path,codes,day):
    names=descriptor_names();seen=np.zeros(len(codes)*3*3*len(names),np.uint32);maximum=0
    probabilities=[f'group_{i}_probability' for i in range(1,6)]
    columns=['date','code','direction','descriptor','block_seconds','valid_repeats',*probabilities]
    for batch in pq.ParquetFile(path).iter_batches(batch_size=65536,columns=columns):
        frame=batch.to_pandas()
        if not frame.date.eq(day).all():raise ValueError('uncertainty date mismatch')
        indices=[pd.Index(values).get_indexer(frame[column]) for column,values in
                 [('code',codes),('direction',DIRECTIONS),('block_seconds',[5,10,20]),('descriptor',names)]]
        if any(np.any(v<0) for v in indices):raise ValueError('uncertainty identity mismatch')
        code,side,seconds,name=indices
        np.add.at(seen,((code*3+side)*3+seconds)*len(names)+name,1)
        repeats=frame.valid_repeats.to_numpy()
        if np.any(~np.isfinite(repeats)) or np.any((repeats<0)|(repeats>128)):raise ValueError('invalid replicate inventory')
        maximum=max(maximum,int(repeats.max()))
        p=frame[probabilities]
        finite=p.to_numpy()[np.isfinite(p.to_numpy())]
        if np.any((finite<0)|(finite>1)):raise ValueError('invalid group probability')
        np.testing.assert_allclose(p.sum(axis=1,min_count=1).dropna(),1,atol=1e-12)
    if maximum!=128 or not np.all(seen==1):raise ValueError('uncertainty workload incomplete')
    return len(seen)


def audit_day(task):
    record,root,c,base,revision=task
    root=Path(root);day=record['date'];source=Path(record['run_root']);started=time.monotonic()
    original=read_json(source/'run_manifest.json')
    identity=audit_inputs(c,day,global_identity=base)
    business_revision=record.get('revision',original['revision'])
    validate_history_day(source,day,c,identity,business_revision)
    archive=None;artifact=source
    if record.get('reused'):
        artifact=root/'reused_days'/day
        archive=copy_verified_tree(source,artifact)
    day_root=artifact/'output'/('day='+day)
    completion=read_json(day_root/'completion.json')
    actual={str(p.relative_to(day_root)) for p in day_root.rglob('*') if p.is_file() and p.name!='completion.json'}
    if actual!=set(completion['files']):raise ValueError('unexpected day artifact inventory')
    factors=pd.read_parquet(day_root/'factor_diagnostics.parquet')
    expected=pd.MultiIndex.from_product([[day],identity['codes'],DIRECTIONS],names=['date','code','direction'])
    actual=pd.MultiIndex.from_frame(factors[['date','code','direction']])
    if actual.has_duplicates or len(actual)!=len(expected) or len(expected.difference(actual)):
        raise ValueError('factor stock and direction coverage mismatch')
    correct=compare_baseline(factors,c,day)
    blocks=pd.read_parquet(day_root/'age_block_statistics.parquet')
    if not blocks.date.eq(day).all():raise ValueError('block date mismatch')
    verify_blocks(blocks,factors);del blocks
    rows=verify_uncertainty(day_root/'uncertainty.parquet',identity['codes'],day)
    markets=pd.read_parquet(day_root/'market_states.parquet')
    if not markets.date.eq(day).all() or markets.code.duplicated().any() or set(markets.code)!=set(identity['codes']):
        raise ValueError('market stock coverage mismatch')
    verify_rv(markets)
    returns=pd.read_parquet(day_root/'return_diagnostics.parquet')
    if not returns.date.eq(day).all():raise ValueError('return date mismatch')
    for side in DIRECTIONS:
        if set(returns.loc[returns.direction.eq(side),'descriptor'])!=set(descriptor_names()):raise ValueError('missing return family')
    groups=returns.loc[returns.analysis.eq('conditional_groups')&returns.status.eq('valid')]
    np.testing.assert_allclose(groups.mean_return,groups.up_contribution-groups.down_loss_contribution,atol=1e-15)
    references=verify_reference(day_root/'reference')
    research=[]
    for side in DIRECTIONS:
        part=factors.loc[factors.direction.eq(side)];hist=np.stack(part.age_histogram).astype(float);total=hist.sum(axis=1)
        valid=total>0
        research.append(dict(direction=side,stocks=len(part),positive_cancel_stocks=int(valid.sum()),
            event_histogram=hist.sum(axis=0).tolist(),stock_equal_histogram=np.divide(hist,total[:,None],out=np.zeros_like(hist),where=valid[:,None]).sum(axis=0).tolist(),
            descriptor_means={name:(float(part[name].mean()) if part[name].notna().any() else None) for name in descriptor_names()},
            support_counts={str(k):int(v) for k,v in part.support_layer.value_counts().items()}))
    scratch=Path(original['scratch'])
    if not scratch.is_dir() or any(scratch.iterdir()):raise ValueError('unexpected scratch artifacts')
    proof=dict(date=day,passed=True,stocks=len(identity['codes']),uncertainty_rows=rows,business_revision=business_revision,
        audit_revision=revision,contract_hash=c['contract_hash'],execution_root=str(source),artifact_root=str(artifact.relative_to(root)),
        completion_sha256=file_hash(day_root/'completion.json'),archive_files=archive,baseline=correct,references=references,
        block_histograms_conserved=True,rv_reference=True,return_decomposition=True,seconds=time.monotonic()-started)
    write_json(root/'acceptance/days'/f'{day}.json',proof)
    write_json(root/'acceptance/research'/f'{day}.json',research)
    return proof


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-root',type=Path,required=True);p.add_argument('--expected-revision',required=True)
    p.add_argument('--progress-hot-path',type=Path,required=True);p.add_argument('--workers',type=int,default=2)
    args=p.parse_args();root=args.run_root.resolve();started=time.monotonic()
    if (root/'_SUCCESS').exists() or (root/'RUN_SEAL.json').exists():raise ValueError('sealed result is immutable')
    if args.workers not in (1,2):raise ValueError('audit supports one or two workers')
    head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if head!=args.expected_revision or subprocess.check_output(['git','status','--porcelain=v1'],cwd=ROOT,text=True).strip():
        raise ValueError('audit checkout identity mismatch')
    c=load_contract(ROOT/'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml')
    records=read_json(root/'output/completed_days.json');base=read_json(root/'input_identities.json')
    complete=read_json(root/'output/history_completion.json')
    from run_open5m_cancel_phase_panel import digest
    if (len(records)!=601 or [r['date'] for r in records]!=base['dates'] or complete['dates']!=base['dates']
            or digest(base['dates'])!=c['dates_hash'] or complete['contract_hash']!=c['contract_hash'] or complete['status']!='complete'):
        raise ValueError('history completion identity mismatch')
    check_guard(read_json(root/'guard_manifest.json'))
    approval=read_json(root/'history_approval.json')
    for record in records:
        source=Path(approval['reuse_history_root']) if record.get('reused') else root
        if Path(record['run_root']).resolve()!=(source/'output/runs'/record['date']).resolve():
            raise ValueError('unexpected execution source')
    for name,expected in complete['summary_files'].items():
        if file_hash(root/'output'/name)!=expected:raise ValueError('history summary hash mismatch')
    write_json(args.progress_hot_path,dict(stage='independent_day_audit',completed=0,total=601))
    results=[]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures={pool.submit(audit_day,(record,str(root),c,base,head)):record['date'] for record in records}
        try:
            for future in as_completed(futures):
                proof=future.result();results.append(proof)
                write_json(args.progress_hot_path,dict(stage='independent_day_audit',completed=len(results),total=601,last=proof['date']))
                print(f"AUDITED {len(results)}/601 {proof['date']}",flush=True)
        except BaseException:
            for future in futures:future.cancel()
            raise
    results.sort(key=lambda r:r['date'])
    write_json(root/'acceptance/day_inventory.json',[{k:r[k] for k in
        ('date','stocks','business_revision','audit_revision','execution_root','artifact_root','completion_sha256')} for r in results])
    write_json(root/'acceptance/day_acceptance.json',dict(passed=True,days=len(results),stocks=sum(r['stocks'] for r in results),
        seconds=time.monotonic()-started,audit_revision=head,contract_hash=c['contract_hash'],
        reference_comparisons=sum(x['bootstrap_comparisons'] for r in results for x in r['references']),
        next_stage='cross_day_independent_validation_and_research_report'))
    write_json(args.progress_hot_path,dict(stage='independent_day_audit_complete',completed=601,total=601))


if __name__=='__main__':main()
