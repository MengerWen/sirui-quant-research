"""Use the final approved full-day diagnosis before the 76-day PRESSURE acquisition."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from pathlib import Path
import subprocess
import time

import pandas as pd
import pyarrow as pa

import run_factor_candidates_batch3b_pressure_round15 as pressure
from algobench.durable_control import durable_json
from algobench.read_cache import set_read_cache_policy, sha256_file
from snapshot.io import StreamMetrics, build_select_sql, load_table_code_range
from snapshot.query_plan import QueryPlan

COLUMNS = ('code', 'seq', 'channel_no', 'data_time', 'received_time')
CODE = '510050'


def diagnostic_plan():
    return QueryPlan.for_research(pressure.DAY, [CODE], tables=('trade',),
                                 columns_by_table={'trade': COLUMNS})


def summarize(frame):
    clocks = pd.to_datetime(frame.data_time, errors='raise')
    received = pd.to_datetime(frame.received_time, errors='raise')
    if clocks.isna().any():
        raise ValueError('diagnostic data_time contains unknown values')
    delta = (received-clocks).dt.total_seconds().dropna()
    boundaries = list(pd.date_range(pressure.DAY+' 09:15', pressure.DAY+' 14:45', freq='30min'))
    boundaries.append(pd.Timestamp(pressure.DAY+' 15:00'))
    ordered = sorted(clocks)
    return dict(total_rows=len(frame),
        first_two_data_time=[str(t) for t in ordered[:2]],
        last_two_data_time=[str(t) for t in ordered[-2:]],
        opening_window_rows=int((clocks.ge(pressure.DAY+' 09:30') & clocks.lt(pressure.DAY+' 09:35')).sum()),
        half_hour_counts=[dict(start=str(a),end=str(b),rows=int((clocks.ge(a)&clocks.lt(b)).sum()))
                          for a,b in zip(boundaries,boundaries[1:])],
        rows_before_0915=int(clocks.lt(boundaries[0]).sum()),
        rows_at_or_after_1500=int(clocks.ge(boundaries[-1]).sum()),
        received_minus_data_seconds=dict(valid_rows=len(delta),unknown_rows=len(frame)-len(delta),
            median=None if delta.empty else float(delta.median()),
            minimum=None if delta.empty else float(delta.min()),maximum=None if delta.empty else float(delta.max())))


def diagnose(args):
    proof = pressure.require(args)
    previous = Path('/home/wenjie/hdd-store/scratch/sirui/factor-candidates/round15-batch3b/'
                    'fc-pressure-20261105-01a1a776/diagnostic.json')
    if sha256_file(previous) != '06de77d866740c78b086ae57d5fb11d38120a70942b990fe9dc1624b33132d35':
        raise ValueError('prior two-query diagnostic identity differs')
    prior = pressure.read_json(previous)
    if prior['diagnostic_queries'] != 2 or prior['remaining_diagnostic_queries'] != 1:
        raise ValueError('final diagnostic allowance differs')
    intent = args.root/'diagnostic-attempt.json'
    if intent.exists() or (args.root/'diagnostic.json').exists():
        raise ValueError('final full-day diagnostic already attempted; preserve it without requerying')
    spec = diagnostic_plan().code_range_spec('trade', [CODE])
    journal = dict(day=pressure.DAY,code=CODE,columns=list(COLUMNS),sql=build_select_sql(spec),
        logical_diagnostics=1,prior_queries=2,page_attempts=[],raw_l2_persisted=False,
        revision=args.revision,started_at=pressure.common.moment().isoformat())
    durable_json(intent,journal)

    def counted(*a, **kw):
        pressure.identity(args,args.revision)
        journal['page_attempts'].append(dict(page=len(journal['page_attempts'])+1,
            at=pressure.common.moment().isoformat()))
        durable_json(intent,journal)
        return subprocess.Popen(*a, **kw)

    metrics = StreamMetrics()
    wall,cpu = time.perf_counter(),time.process_time()
    parts = load_table_code_range(spec,arrow_threads=1,max_rows=1000000,max_bytes=64 << 20,
                                 query_timeout_seconds=90,metrics=metrics,popen_factory=counted)
    frame = pd.concat(parts.values(),ignore_index=True) if parts else pd.DataFrame(columns=COLUMNS)
    result = summarize(frame)
    result.update(status='window_query_requires_review' if result['opening_window_rows'] else 'confirmed_empty_opening_window',
        date=pressure.DAY,code=CODE,clock_offset_hours=0,raw_l2_persisted=False,
        prior_diagnostic=dict(path=str(previous),sha256=sha256_file(previous)),
        logical_diagnostics_this_round=1,remaining_diagnostic_allowance=0,
        pages=metrics.query_count,page_attempts=len(journal['page_attempts']),telemetry=asdict(metrics),
        sql=journal['sql'],preflight=proof,revision=args.revision,account=args.account,
        wall_seconds=time.perf_counter()-wall,cpu_seconds=time.process_time()-cpu,
        completed_at=pressure.common.moment().isoformat())
    path=args.root/'diagnostic.json'
    durable_json(path,result)
    pressure.native_readback(args.root,[dict(path=str(path),sha256=sha256_file(path))])
    print(__import__('json').dumps(result),flush=True)


if __name__ == '__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=['preflight','diagnose','acquire'])
    p.add_argument('--revision',required=True)
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--attempt',default='r01')
    p.add_argument('--other-growth-bytes',type=int)
    a=p.parse_args();a.account='wenjie';a.workflow_round=16
    set_read_cache_policy(drop_cache=True);pa.set_cpu_count(1);pa.set_io_thread_count(1)
    {'preflight':pressure.preflight,'diagnose':diagnose,'acquire':pressure.acquire}[a.stage](a)
