"""复用真实订单页，对照固定参考版本与有界 CPU 并发的结果和耗时。"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor

for name in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS'):
    os.environ[name]='1'

import numpy as np
import pandas as pd
import psutil
import pyarrow as pa
import pyarrow.parquet as pq

REPO=Path(__file__).resolve().parents[1]
SOURCE=REPO/'因子/algobench/src'
sys.path.insert(0,str(SOURCE))
from algobench.sse_original_v2 import OriginalV2,write_order_page
from algobench.sse_order_validation import score_estimates
from algobench.sse_order_research import FEATURES
from algobench.sse_censored_tick_model import likelihood_gradient


def reference_modules(revision):
    package=types.ModuleType('_sse_performance_reference')
    package.__path__=[str(SOURCE/'algobench')]
    sys.modules[package.__name__]=package
    result={}
    for name in ('sse_censored_tick_model','sse_hidden_remainder_model','sse_original_v2','sse_order_validation'):
        qualified=package.__name__+'.'+name
        module=types.ModuleType(qualified);module.__package__=package.__name__
        module.__file__=str(SOURCE/'algobench'/f'{name}.py')
        sys.modules[qualified]=module
        source=subprocess.check_output(['git','show',f'{revision}:因子/algobench/src/algobench/{name}.py'],cwd=REPO)
        exec(compile(source,module.__file__,'exec'),module.__dict__)
        result[name]=module
    return result


def measure(function):
    gc.collect();process=psutil.Process();initial=process.memory_info().rss;peak=[initial]
    stop=threading.Event()
    def observe():
        while not stop.wait(.02):peak[0]=max(peak[0],process.memory_info().rss)
    observer=threading.Thread(target=observe,daemon=True);observer.start()
    wall,cpu=time.perf_counter(),time.process_time()
    try:result=function()
    finally:
        elapsed=time.perf_counter()-wall;cpu_seconds=time.process_time()-cpu
        peak[0]=max(peak[0],process.memory_info().rss);stop.set();observer.join()
    return result,dict(seconds=elapsed,cpu_seconds=cpu_seconds,effective_cores=cpu_seconds/elapsed,
                       rss_start_bytes=initial,rss_peak_bytes=peak[0],rss_extra_bytes=max(0,peak[0]-initial))


def comparison_array(series):
    array=pa.array(series)
    return array.combine_chunks() if isinstance(array,pa.ChunkedArray) else array


def assert_frames(expected,actual):
    if list(expected.columns)!=list(actual.columns):raise AssertionError('output columns differ')
    float_columns=list(expected.select_dtypes(include=['floating']).columns)
    lists=[c for c in ('type_probability_lower','type_probability_upper') if c in expected]
    sequence_columns=[c for c in expected if c not in lists and len(expected) and
                      isinstance(expected[c].iloc[0],(list,tuple,np.ndarray))]
    exact=[c for c in expected if c not in float_columns+lists+sequence_columns]
    pd.testing.assert_frame_equal(expected[exact],actual[exact],check_exact=True)
    for name in sequence_columns:
        first=comparison_array(expected[name]);second=comparison_array(actual[name])
        if pa.types.is_fixed_size_list(first.type):first=first.cast(pa.list_(first.type.value_type))
        if pa.types.is_fixed_size_list(second.type):second=second.cast(pa.list_(second.type.value_type))
        second=second.cast(first.type)
        if not first.equals(second):raise AssertionError(f'discrete list values differ: {name}')
    for name in float_columns+lists:
        if name in lists:
            first=comparison_array(expected[name]).flatten().to_numpy(zero_copy_only=False)
            second=comparison_array(actual[name]).flatten().to_numpy(zero_copy_only=False)
        else:
            first=expected[name].to_numpy();second=actual[name].to_numpy()
        np.testing.assert_allclose(first,second,rtol=1e-12,atol=1e-12,equal_nan=True)


def assert_scores(expected,actual):
    if expected.keys()!=actual.keys():raise AssertionError('score fields differ')
    for key,value in expected.items():
        other=actual[key]
        if isinstance(value,float):np.testing.assert_allclose(value,other,rtol=1e-11,atol=1e-9,equal_nan=True)
        elif key=='hidden_calibration':
            if len(value)!=len(other):raise AssertionError('calibration bins differ')
            for a,b in zip(value,other):assert_scores(a,b)
        elif value!=other:raise AssertionError(f'score differs: {key}')


def read_rows(path,rows):
    parts=[];remaining=rows
    for batch in pq.ParquetFile(path).iter_batches(batch_size=min(rows,65536)):
        part=batch.to_pandas().iloc[:remaining];parts.append(part);remaining-=len(part)
        if remaining<=0:break
    return pd.concat(parts,ignore_index=True)


def gradient_total(function,parameter,x,lower,upper,support_lower,support_upper,workers,batch_rows=65536):
    def evaluate(start):
        sl=slice(start,start+batch_rows)
        loss,gradient=function(parameter['values'],x[sl],lower[sl],upper[sl],parameter['knots'])
        normalization,derivative=function(parameter['values'],x[sl],support_lower[sl],support_upper[sl],parameter['knots'])
        return loss-normalization,gradient-derivative
    starts=range(0,len(x),batch_rows)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        parts=(evaluate(i) for i in starts) if workers==1 else pool.map(evaluate,starts)
        total,gradient=0.,np.zeros_like(parameter['values'])
        for loss,derivative in parts:total+=loss;gradient+=derivative
    return total,gradient


def run(args):
    source,model_path=Path(args.source),Path(args.model)
    reference=reference_modules(args.baseline)
    value=json.loads(model_path.read_text())
    current=OriginalV2.from_dict(value);before=reference['sse_original_v2'].OriginalV2.from_dict(value)
    frame,read_timing=measure(lambda:read_rows(source,args.rows))
    tail_value=json.loads(Path(args.reference_model).read_text()) if args.reference_model else None
    tail=OriginalV2.from_dict(tail_value) if tail_value else None
    old_tail=reference['sse_original_v2'].OriginalV2.from_dict(tail_value) if tail_value else None
    with source.open('rb') as stream:source_hash=hashlib.file_digest(stream,'sha256').hexdigest()
    result=dict(schema='sse-original-v2-performance-v1',source_sha256=source_hash,
                baseline=args.baseline,revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip(),
                rows=len(frame),parameter_sha256=current.parameter_hash,read=read_timing,comparisons=[],
                tolerance=dict(discrete='exact',probability_rtol=1e-12,probability_atol=1e-12,score_rtol=1e-11,score_atol=1e-9))
    expected,timing=measure(lambda:before.estimate(frame,reference=old_tail))
    result['reference_estimate']=timing
    scores,score_timing=measure(lambda:reference['sse_order_validation'].score_estimates(expected,before))
    result['reference_score']=score_timing
    Path(args.output).parent.mkdir(parents=True,exist_ok=True)
    baseline_path=Path(args.output).with_name('reference-page.parquet')
    def reference_persist():
        expected.to_parquet(baseline_path,index=False,compression='zstd')
        with baseline_path.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
        assert_frames(expected,pd.read_parquet(baseline_path));return digest
    _,reference_publication=measure(reference_persist);baseline_path.unlink()
    result['reference_persistence']=reference_publication
    result['reference_page_seconds']=sum(t['seconds'] for t in (read_timing,timing,score_timing,reference_publication))
    for workers in args.workers:
        for repeat in range(args.repeats):
            estimated,timing=measure(lambda:current.estimate(frame,reference=tail,workers=workers,batch_rows=args.batch_rows,columnar=True))
            assert_frames(expected,estimated)
            actual,scoring=measure(lambda:score_estimates(estimated,current));assert_scores(scores,actual)
            target=Path(args.output).with_name(f'page-{workers}-{repeat}.parquet')
            def persist():
                write_order_page(estimated,target)
                with target.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
                loaded=pd.read_parquet(target);assert_frames(estimated,loaded);return digest
            digest,publication=measure(persist)
            record=dict(workers=workers,repeat=repeat,estimate=timing,score=scoring,persistence=publication,
                        estimate_speedup=result['reference_estimate']['seconds']/timing['seconds'],
                        score_speedup=score_timing['seconds']/scoring['seconds'],output_sha256=digest,
                        exact_discrete_equal=True,probability_equal=True,score_equal=True)
            record['page_seconds']=sum(t['seconds'] for t in (read_timing,timing,scoring,publication))
            record['page_speedup']=result['reference_page_seconds']/record['page_seconds']
            result['comparisons'].append(record);Path(args.output).write_text(json.dumps(result,indent=2,allow_nan=False))
            print(json.dumps(record),flush=True);target.unlink();del estimated;gc.collect()
    admitted=frame.active&frame.lower_k.ge(0)&frame.upper_k.ge(frame.lower_k)&frame.support_lower.ge(0)
    part=frame.loc[admitted]
    if len(part):
        indices=np.arange(args.gradient_rows)%len(part)
        x=current.limit.standardize(part[list(FEATURES)].to_numpy(float))[indices]
        lower,upper=part.lower_k.to_numpy()[indices],part.upper_k.to_numpy()[indices]
        support_lower,support_upper=part.support_lower.to_numpy()[indices],part.support_upper.to_numpy()[indices]
        parameter=dict(values=np.r_[current.limit.intercept,current.limit.coefficient],knots=current.limit.knots)
        expected_gradient,timing=measure(lambda:gradient_total(reference['sse_censored_tick_model'].likelihood_gradient,
                    parameter,x,lower,upper,support_lower,support_upper,1))
        result['gradient']=dict(original_rows=len(part),benchmark_rows=len(x),reference=timing,comparisons=[])
        for workers in args.workers:
            actual,timing=measure(lambda:gradient_total(likelihood_gradient,parameter,x,lower,upper,support_lower,support_upper,workers))
            np.testing.assert_allclose(actual[0],expected_gradient[0],rtol=1e-12,atol=1e-9)
            np.testing.assert_allclose(actual[1],expected_gradient[1],rtol=1e-12,atol=1e-9)
            result['gradient']['comparisons'].append(dict(workers=workers,**timing,equal=True))
    Path(args.output).write_text(json.dumps(result,indent=2,allow_nan=False));return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True);parser.add_argument('--model',type=Path,required=True)
    parser.add_argument('--reference-model',type=Path);parser.add_argument('--baseline',required=True)
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--rows',type=int,default=500000)
    parser.add_argument('--workers',type=int,nargs='+',default=[1,4,8,16]);parser.add_argument('--repeats',type=int,default=2)
    parser.add_argument('--batch-rows',type=int,default=32768);parser.add_argument('--gradient-rows',type=int,default=2097152)
    run(parser.parse_args())
