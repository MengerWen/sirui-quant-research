"""用一个已登记日期的最重频道定位 Q_equity 组件开销。"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from types import ModuleType

import _bootstrap
import numpy as np
import pyarrow as pa

from algobench.artifact_io import ObjectPublication
from algobench.audits.server_inputs import Budget,cfg
from algobench.anchors.sse_reference import reference_root,load_reference
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_model328_manifest import content_hash
from algobench.formal_sse_inputs import load_memory_day,workload_page_hints,FIELDS
from algobench.sse_channel_sequence import build_channel_index,EQUITY_CLOCK
from benchmark_sse_h2_h3_speed import OUTPUT,CONTROL,persist
from profile_sse_public_inputs import profile_call
from run_sse_public340_calibration import check_signed,signed,record_day_read
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES


def reference_builder(revision):
    if not re.fullmatch('[0-9a-f]{40}',revision):raise ValueError('reference requires an exact Git commit')
    subprocess.run(['git','merge-base','--is-ancestor',revision,'HEAD'],check=True)
    path='因子/algobench/src/algobench/sse_channel_sequence.py'
    source=subprocess.check_output(['git','show',revision+':'+path])
    module=ModuleType('algobench._clock_profile_reference')
    module.__package__='algobench';module.__file__=str(Path(path).absolute())
    sys.modules[module.__name__]=module
    exec(compile(source,revision+':'+path,'exec'),module.__dict__)
    return module.build_channel_index,hashlib.sha256(source).hexdigest()


def same_index(left,right):
    if any(not np.array_equal(getattr(left,name),getattr(right,name)) for name in ('births','residuals','observed')):
        raise ValueError('channel index arrays differ')
    a,b=left.identity.copy(),right.identity.copy()
    for value in (a,b):
        value.pop('code_version');value.pop('content_sha256')
    if a!=b:raise ValueError('channel index scientific identity differs')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--reference-revision')
    parser.add_argument('--date',default='2025-02-10')
    parser.add_argument('--label',required=True)
    parser.add_argument('--capacity-proof',type=Path,required=True)
    args=parser.parse_args()
    if not re.fullmatch('[a-z0-9-]{1,64}',args.label):parser.error('label must be a bounded task name')
    revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    if revision!=args.expected_revision:raise ValueError('clock profile execution revision differs')
    resources=observe_scope_resources()
    if os.getuid()!=1005 or resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3:
        raise ValueError('clock profile requires the wenjie sixteen-core/100-GiB guard')
    recorded=json.loads((CONTROL/'cold-read-ledger.json').read_text())
    if args.date not in recorded or record_day_read(CONTROL/'cold-read-ledger.json',args.date):
        raise ValueError('clock component profile must use an already recorded date')
    if (CONTROL/(args.label+'.json')).exists():raise FileExistsError(args.label)
    from snapshot.account_sql import configure_account_sql
    configure_account_sql(3)
    budget=Budget(CONTROL/args.label/'query-budget')
    budget.value['XSHG'].update(max_queries=300,max_bytes=8_000_000_000)
    budget.install('sse-channel-clock-component-profile')
    pub=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    if not str(args.capacity_proof).startswith(str(OUTPUT)+'/'):
        raise ValueError('clock capacity proof must belong to the timing task')
    capacity,capacity_sha=pub.read_json(args.capacity_proof,with_sha256=True)
    from cleanup_s3_retired_trials import client
    from release_factor_computation_h0 import quota
    from _open5m_t1_storage import local_bytes
    account=client('wenjie').account();system=quota()
    control_bytes=local_bytes(CONTROL)
    required=SYSTEM_FREE_RESERVE_BYTES+max(0,64*1024**2-control_bytes)
    peak=account['size']+capacity['conservative_peak_bytes']-capacity['account']['size']
    if (capacity['known_write_bytes']+1024**2>capacity['envelope_bytes']
            or peak>min(644_245_094_400,account['details']['quota']['quota'])
            or system['available_bytes']<required or control_bytes>64*1024**2):
        raise ValueError('bounded clock profile capacity admission failed')
    admission=dict(capacity_proof=str(args.capacity_proof),capacity_sha256=capacity_sha,
        current_account=account,system=system,control_bytes=control_bytes,planned_metadata_bytes=1024**2,
        conservative_peak_bytes=peak)
    model,model_sha=pub.read_json(OUTPUT/'r11-page-workload-model.json',with_sha256=True)
    model=check_signed(model)
    if model_sha!='4f96d9567f05a2b84aa8551cea79f5c32619e8999c785a0c80dc29eb9ded9e40':
        raise ValueError('clock page model changed')
    reference=load_reference(reference_root(cfg()),[args.date])
    if reference.attrs['xshg_reference_identity']!=model['reference_identity']:
        raise ValueError('clock profile reference differs')
    raw,telemetry=load_memory_day(args.date,maximum_bytes=16*1024**3,
        page_density_history_path=CONTROL/args.label/'paging-density.json',
        workload_by_code=workload_page_hints(reference,model),workload_target=1.)
    import pandas as pd
    tables={name:pd.concat(list(frames.values()),ignore_index=True) for name,frames in raw.table_frames.items() if name in FIELDS}
    counts={}
    for frame in tables.values():
        for channel,count in frame.channel_no.value_counts().items():
            counts[int(channel)]=counts.get(int(channel),0)+int(count)
    channel=min(counts,key=lambda key:(-counts[key],key))
    input_sha=content_hash(dict(date=args.date,tables=telemetry['tables']))
    kwargs=dict(day=args.date,channel_no=channel,clock=EQUITY_CLOCK,input_sha256=input_sha)
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    frames=[tables[name] for name in ('trade','order','cancel')]
    runs=[]
    enabled=gc.isenabled()
    try:
        baseline=None
        if args.reference_revision:
            function,source_sha=reference_builder(args.reference_revision)
            gc.disable()
            start,cpu=time.perf_counter(),time.process_time()
            baseline=function(*frames,**kwargs,code_version=source_sha)
            runs.append(dict(mode='reference',revision=args.reference_revision,wall_seconds=time.perf_counter()-start,
                cpu_seconds=time.process_time()-cpu,identity=baseline.identity))
        for mode in ('gc-enabled','gc-disabled','profile'):
            (gc.enable if mode=='gc-enabled' else gc.disable)()
            start,cpu=time.perf_counter(),time.process_time()
            index,cost=profile_call(build_channel_index,*frames,**kwargs) if mode=='profile' else (build_channel_index(*frames,**kwargs),{})
            measured=dict(wall_seconds=time.perf_counter()-start,cpu_seconds=time.process_time()-cpu)
            if baseline is None:baseline=index
            else:same_index(baseline,index)
            runs.append(dict(mode=mode,revision=revision,**measured,identity=index.identity,**cost))
    finally:
        (gc.enable if enabled else gc.disable)()
    result=signed(dict(revision=revision,reference_revision=args.reference_revision,date=args.date,channel=channel,
        channel_source_rows=counts,queries=telemetry,resources=resources,admission=admission,runs=runs,passed=True,
        raw_data_persisted=False,clock_arrays_persisted=False,formal_601_days_started=False,
        purpose='single_channel_call_attribution_excluded_from_speed_projection'))
    if len(json.dumps(result).encode())>1024**2:raise ValueError('clock profile metadata exceeds its budget')
    persist(args.label+'.json',result)
    print(json.dumps(dict(passed=True,channel=channel,content_sha256=result['content_sha256'],
        timings=[{k:v for k,v in run.items() if k in ('mode','wall_seconds','cpu_seconds')} for run in runs])),flush=True)


if __name__=='__main__':main()
