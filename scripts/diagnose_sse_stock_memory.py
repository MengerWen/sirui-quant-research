"""隔离沪市单股的非 BBO 内存峰值；结果只进入诊断命名空间。"""
import json
import os
from pathlib import Path
import time
from unittest.mock import patch
from contextlib import ExitStack

import run_sse_public340_factor_production as production


class PreparedF40(BaseException):
    pass


def prepare_f40_inputs(args, preflight, episodes, orders, parameters, *, raw_units_per_tick):
    from dataclasses import asdict
    import pandas as pd
    import pyarrow.parquet as pq
    from algobench.formal_f40_cache import matching_identity, EPISODE_COLUMNS, ORDER_COLUMNS
    from algobench.formal_f40_execution import current_f40_execution
    from algobench.artifact_io import publish_file
    identity=matching_identity(episodes,orders,parameters,raw_units_per_tick,current_f40_execution())
    local=args.hot/'prepared-f40'
    local.mkdir(exist_ok=True)
    members={}
    restored={}
    for name,frame,columns in [('episodes',episodes,EPISODE_COLUMNS),('orders',orders,ORDER_COLUMNS)]:
        selected=pd.DataFrame(frame,copy=False).loc[:,list(columns)]
        path=local/(name+'.parquet')
        selected.to_parquet(path,index=False,compression='zstd')
        if path.stat().st_size>128*1024**2:
            raise ValueError('F40 派生输入超过有界准备预算')
        target=args.output/'prepared-f40'/path.name
        digest=publish_file(path,target,object_publication=production.publication(),prepare_parent=False)
        members[name]=dict(path=str(target),sha256=digest,bytes=path.stat().st_size,rows=len(selected))
        restored[name]=pq.ParquetFile(path).read().to_pandas()
    if matching_identity(restored['episodes'],restored['orders'],parameters,raw_units_per_tick,current_f40_execution())!=identity:
        raise ValueError('F40 派生输入往返改变匹配身份')
    production.save(args,Path('prepared-f40/manifest.json'),dict(schema_version='sse-stock-f40-prepared-v1',
        diagnostic=True,factor_production_accepted=False,identity=identity,members=members,
        parameters=asdict(parameters),raw_units_per_tick=raw_units_per_tick,
        revision=args.expected_revision,preflight_sha256=preflight['content_sha256']))
    print(json.dumps(dict(event='f40_prepared',identity=identity,members=members)),flush=True)
    raise PreparedF40()


class MemoryStages:
    def __init__(self):
        self.last = None

    def update(self, *, event_type, immediate, details):
        key = (os.getpid(),details.get('phase'),details.get('specification_id'),details.get('side'))
        if key == self.last: return
        self.last = key
        from algobench.formal_worker_memory import _resident_bytes
        print(json.dumps({**details,'event':'sse_memory_stage','epoch':time.time(),
            'pid':os.getpid(),'resident_bytes':_resident_bytes()}),flush=True)

    def phase(self, name, **details):
        self.update(event_type='memory',immediate=True,details=dict(phase=name,**details))


def diagnostic_summary(value, *, matching_memo):
    return dict(diagnostic=True,factor_production_accepted=False,
        bbo_response_evaluated=False,matching_memo=matching_memo,
        records=[dict(code=row['code'],input_rows=row['input_rows'],
            timing={key:row['candidate'].get(key) for key in
                ('wall_seconds','cpu_seconds','phases','scorers','auxiliary_seconds','audit_seconds')})
            for row in value['records']],queries=value['queries'])


def main(argv=None):
    parser=production.parser(commands=('stock',))
    parser.add_argument('--matching-memo',action='store_true')
    parser.add_argument('--prepare-f40-only',action='store_true')
    args=parser.parse_args(argv)
    production.dates(args.date)
    if len(args.date)!=1 or len(args.code or [])!=1 or args.stock_mode!='candidate' or args.stock_baseline_output:
        parser.error('内存诊断要求单日单股 candidate，不能进入正确性或基准对照')
    production.revision(args.expected_revision)
    preflight=production.load_preflight(args)
    telemetry=args.control/'f40-telemetry'
    telemetry.mkdir(exist_ok=True)
    os.environ['SIRUI_F40_TELEMETRY_DIR']=str(telemetry)
    from algobench.formal_bbo_matching import BboResponseCollector
    from algobench.formal_f40_cache import F40MatchingMemo
    from snapshot.scheduler import _ACTIVE_WORKER_PROGRESS
    stages=MemoryStages()
    score,save=production.score_stock,production.save

    def measured(*positional,**keywords):
        return score(*positional,**keywords,on_phase=stages.phase,
            f40_memo=F40MatchingMemo() if args.matching_memo else None)

    def diagnostic_save(arguments,name,value):
        if Path(name).parts[0]!='probes':
            return save(arguments,name,value)
        return save(arguments,Path('memory_diagnostics')/(args.attempt+'.json'),
            diagnostic_summary(value,matching_memo=args.matching_memo))

    token=_ACTIVE_WORKER_PROGRESS.set(stages)
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.object(BboResponseCollector,'consume',lambda *a,**k:None))
            stack.enter_context(patch.object(production,'score_stock',measured))
            stack.enter_context(patch.object(production,'save',diagnostic_save))
            if args.prepare_f40_only:
                from algobench import formal_f40_stages
                stack.enter_context(patch.object(formal_f40_stages,'match_f40_sources',
                    lambda *p,**k:prepare_f40_inputs(args,preflight,*p,**k)))
            try:
                return production.stock_probe(args,preflight)
            except PreparedF40:
                if not args.prepare_f40_only: raise
                return dict(prepared=True,factor_production_accepted=False)
    finally:
        _ACTIVE_WORKER_PROGRESS.reset(token)


if __name__=='__main__':
    main()
