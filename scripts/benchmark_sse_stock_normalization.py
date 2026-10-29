"""用已登记单股比较完整事件排序与保持网关次序的规范化。"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import gc
import json
import os
from pathlib import Path
import re
import subprocess
import time

import _bootstrap
import numpy as np
import pandas as pd
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_sse_inputs import FIELDS,stock_event_stream
from benchmark_production_pair_stock import read_matching_stock_input
from benchmark_sse_h2_h3_speed import CONTROL,persist
from run_sse_public340_calibration import signed
from snapshot.events import build_event_stream
from snapshot.query_plan import QueryPlan


def complete_sort(*frames,day):
    events=build_event_stream(*frames)
    events=events.loc[events.ts.lt(day+' 09:35:00')].copy()
    events=events.drop_duplicates([name for name in events if name!='received_ts'])
    events=events.sort_values(['channel_no','seq'],kind='stable').reset_index(drop=True)
    events['event_pos']=np.arange(len(events),dtype=np.int64)
    if events.channel_no.nunique()!=1:raise ValueError('stock requires one certified channel')
    return events


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--label',required=True)
    parser.add_argument('--date',default='2026-06-30')
    parser.add_argument('--codes',nargs='+',default=['600584','600839'])
    args=parser.parse_args()
    if (not re.fullmatch('[a-z0-9-]{1,64}',args.label) or not 1<=len(args.codes)<=2
            or any(not re.fullmatch('(?:60|68)[0-9]{4}',code) for code in args.codes)):
        parser.error('normalization requires one or two SSE stocks and a bounded label')
    revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    resources=observe_scope_resources()
    if (revision!=args.expected_revision or os.getuid()!=1005 or resources['cpu_cores']!=16
            or resources['memory_max_bytes']!=100*1024**3):
        raise ValueError('normalization execution revision or wenjie resource boundary differs')
    if args.date not in json.loads((CONTROL/'cold-read-ledger.json').read_text()):
        raise ValueError('normalization may reuse only a registered date')
    if (CONTROL/(args.label+'.json')).exists():raise FileExistsError(args.label)
    from algobench.audits.server_inputs import Budget
    from snapshot.account_sql import configure_account_sql
    configure_account_sql(3)
    budget=Budget(CONTROL/args.label/'query-budget')
    budget.value['XSHG'].update(max_queries=24,max_bytes=512*1024**2)
    budget.install('sse-single-stock-normalization')
    records=[];queries=[]
    enabled=gc.isenabled();gc.disable()
    try:
        for code in args.codes:
            plan=QueryPlan.for_research(args.date,[code],tables=tuple(FIELDS),columns_by_table=FIELDS,
                data_time_upper_bound=args.date+' 09:35:00')
            item=read_matching_stock_input(plan,code=code,telemetry_sink=lambda row:queries.append(asdict(row)))
            frames=[getattr(item,name).copy() for name in FIELDS]
            for frame in frames:frame['data_time']=pd.to_datetime(frame.data_time,format='mixed')
            expected=complete_sort(*frames,day=args.date)
            for repeat in range(5):
                modes=[('complete_sort',complete_sort),('gateway_order',stock_event_stream)]
                if repeat%2:modes.reverse()
                for name,function in modes:
                    start,cpu=time.perf_counter(),time.process_time()
                    current=function(*frames,day=args.date)
                    timing=dict(wall_seconds=time.perf_counter()-start,cpu_seconds=time.process_time()-cpu)
                    pd.testing.assert_frame_equal(current,expected,check_exact=True)
                    records.append(dict(code=code,repeat=repeat,mode=name,events=len(current),**timing))
    finally:
        if enabled:gc.enable()
    result=signed(dict(revision=revision,date=args.date,records=records,queries=queries,resources=resources,
        passed=len(records)==10*len(args.codes),raw_data_persisted=False,formal_601_days_started=False,
        purpose='single_stock_normalization_selection_excluded_from_speed_projection'))
    persist(args.label+'.json',result)
    print(json.dumps(dict(passed=result['passed'],records=len(records),content_sha256=result['content_sha256'])),flush=True)


if __name__=='__main__':main()
