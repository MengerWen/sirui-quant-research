"""以一个完整沪市股票池逐笔核对原生A方向规则，只发布等价凭证。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor,wait,FIRST_COMPLETED
from dataclasses import asdict
import json
import multiprocessing
from pathlib import Path
import subprocess
import time

import _bootstrap
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_model328_manifest import content_hash
from algobench.formal_sse_inputs import context_plan,FIELDS
from algobench.formal_sse_incremental import validate_inputs
from algobench.sse_trade_side_recovery import derive_trade_directions,missing_sides,algorithm_sha256,validate_policy,POLICY,DATES
from snapshot.query_plan import QueryPlan,iter_raw_day_by_code

ROOT=Path(__file__).resolve().parents[1]


def compare_stock(item):
    source=item.trade.side.astype('string').str.strip().str.upper()
    missing=int(missing_sides(item.trade.side).sum())
    try:
        inferred=derive_trade_directions(item.order,item.trade)
        mismatches=int((source.fillna('').to_numpy()!=inferred.to_numpy()).sum())
        return dict(code=item.code,trades=len(source),source_missing=missing,mismatches=mismatches,unresolved=0)
    except ValueError as error:
        return dict(code=item.code,trades=len(source),source_missing=missing,mismatches=None,
            unresolved=None,error=str(error))


def warm_worker():
    return True


def validate(args):
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()!=args.expected_revision:
        raise ValueError('方向验证执行版本不一致')
    branch=subprocess.check_output(['git','branch','--show-current'],cwd=ROOT,text=True).strip()
    if branch!='main' and not (not branch and args.allow_detached_validation):
        raise ValueError('隔离检出只允许显式的只读验证')
    resources=observe_scope_resources()
    if resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3:
        raise ValueError('全池方向对照需要16核/100GiB正式guard')
    publisher=ObjectPublication.for_path(args.inputs)
    inputs,digest=publisher.read_json(args.inputs,with_sha256=True)
    if digest!=args.expected_inputs_sha256:raise ValueError('方向对照输入原始凭证改变')
    validate_inputs(inputs,runtime_sha256=inputs['runtime_sha256'],scope_sha256=inputs['scope_sha256'])
    if args.date not in inputs['dates'] or args.date in DATES:raise ValueError('须选择输入内方向已知的正常日期')
    expected=set(inputs['phase_catalog']['days'][args.date]['requested_codes'])
    for path in (args.output,args.policy_output):
        if path.exists():raise ValueError('方向对照必须使用独立输出路径')
    base=context_plan(args.date)
    plan=QueryPlan.for_research(args.date,base.codes,tables=('order','trade'),
        columns_by_table={name:FIELDS[name] for name in ('order','trade')},
        data_time_upper_bound=args.date+' 09:35:00')
    records=[];seen=set();queries=[];started=time.perf_counter()
    # 两个共享SQL页各用一个解析线程，14个工作进程处理独立股票。
    with ProcessPoolExecutor(max_workers=14,mp_context=multiprocessing.get_context('fork')) as pool:
        for future in [pool.submit(warm_worker) for _ in range(14)]:future.result()
        pending=set()
        def receive(done):
            for future in done:
                row=future.result();records.append(row)
                if row.get('error') or row['source_missing'] or row['mismatches']:
                    raise ValueError('正常日方向不等价：'+json.dumps(row,ensure_ascii=False))
        for item in iter_raw_day_by_code(plan,arrow_threads=1,telemetry_sink=lambda row:queries.append(asdict(row))):
            if item.code in expected:seen.add(item.code)
            if not len(item.trade):continue
            pending.add(pool.submit(compare_stock,item))
            if len(pending)>=28:
                done,pending=wait(pending,return_when=FIRST_COMPLETED);receive(done)
        while pending:
            done,pending=wait(pending,return_when=FIRST_COMPLETED);receive(done)
    if seen!=expected:raise ValueError('正常日完整时点股票池未覆盖')
    if not records:raise ValueError('正常日方向对照没有成交记录')
    summary=dict(status='accepted',date=args.date,scope='all_PIT_and_equity_context_before_0935',
        stocks_expected=len(expected),stocks_checked=len(seen),context_stocks_with_trades=len(records),
        trades=sum(r['trades'] for r in records),source_missing=0,mismatches=0,unresolved=0,
        universe_sha256=content_hash(sorted(expected)),elapsed_seconds=time.perf_counter()-started)
    value=dict(schema_version='sse-trade-side-normal-validation-v1',execution_revision=args.expected_revision,
        inputs=dict(path=str(args.inputs),sha256=digest),algorithm_sha256=algorithm_sha256(),
        summary=summary,stocks=sorted(records,key=lambda r:r['code']),queries=queries,
        raw_pages_persisted=False,parameters_reestimated=False,labels_or_returns_read=False)
    value['content_sha256']=content_hash(value);durable_json(args.output,value)
    policy=dict(schema_version='sse-trade-side-recovery-policy-v1',policy=POLICY,allowed_dates=list(DATES),
        algorithm_sha256=algorithm_sha256(),requires_all_source_sides_missing=True,normal_validation=summary,
        normal_validation_reference=dict(path=str(args.output),content_sha256=value['content_sha256']))
    policy['content_sha256']=content_hash(policy);validate_policy(policy);durable_json(args.policy_output,policy)
    print(json.dumps(dict(event='sse_trade_side_normal_validation',**summary)),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--inputs',type=Path,required=True)
    parser.add_argument('--expected-inputs-sha256',required=True)
    parser.add_argument('--date',default='2026-07-15')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--policy-output',type=Path,required=True)
    parser.add_argument('--allow-detached-validation',action='store_true')
    args=parser.parse_args()
    try:validate(args)
    except Exception as error:
        if not args.output.exists():
            durable_json(args.output,dict(schema_version='sse-trade-side-normal-validation-v1',status='failed',
                execution_revision=args.expected_revision,date=args.date,error_type=type(error).__name__,error=str(error)))
        raise


if __name__=='__main__':main()
