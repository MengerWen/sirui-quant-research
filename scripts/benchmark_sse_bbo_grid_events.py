"""对同一完整合成图核对原生事件并发的浮点位、获胜字段和实际吞吐。"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

sys.path.insert(0,str(Path.cwd()/'scripts'))
import _bootstrap
sys.path.insert(0,str(Path(__file__).resolve().parent))
import numpy as np
from sse_bbo_grid import BboTimeGrid


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--helper-revision',required=True)
    p.add_argument('--native-build',required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--orders',type=int,default=300000)
    p.add_argument('--events',type=int,default=128)
    p.add_argument('--prefault-grid',action='store_true')
    p.add_argument('--event-workers',type=int,nargs='+',default=[1,16])
    p.add_argument('--events-per-call',type=int,default=128)
    a=p.parse_args()
    if not 1<=a.orders<=300000 or not 1<=a.events<=128:
        raise ValueError('事件并发试验超出有界规模')
    if not 1<=a.events_per_call<=128:
        raise ValueError('事件调用批次超出有界规模')
    if a.event_workers[0]!=1 or len(set(a.event_workers))!=len(a.event_workers) or any(w<1 or w>16 for w in a.event_workers):
        raise ValueError('并发试验要求以1worker为基线及互异的1至16worker')
    for name in ('benchmark_sse_bbo_grid_events.py','sse_bbo_grid.py'):
        raw=subprocess.check_output(['git','show',a.helper_revision+':scripts/'+name])
        if hashlib.sha256(raw).digest()!=hashlib.sha256(Path(__file__).with_name(name).read_bytes()).digest():
            raise ValueError('并发试验源码与已发布Git对象不符')
    old=np.arange(1,5,dtype=np.int64);new=np.arange(1000,1000+a.orders,dtype=np.int64)
    n,g,e=a.orders,4,a.events
    submit=np.r_[np.zeros(g,np.int64),np.full(n,10000000000,np.int64)]
    sequence=np.r_[np.zeros(g,np.int64),np.arange(n,dtype=np.int64)+1000]
    orders=SimpleNamespace(order_id=np.r_[old,new],submit_ts_ns=submit,submit_seq=sequence,
        side_code=np.full(n+g,-1,np.int64))
    action_ts=np.array([8000000000,8500000000,9000000000,8500000000])
    action_seq=np.array([80,85,90,85])
    cancels=SimpleNamespace(cancel_ts_ns=action_ts,cancel_seq=action_seq)
    ts=7000000000+np.arange(e,dtype=np.int64)*1000;seq=np.arange(e,dtype=np.int64)+1
    grids=[BboTimeGrid(orders,cancels,ts,seq,np.zeros(e,bool),own=True,side=1,
        max_wall_seconds=3.11,native_manifest=a.native_build,event_workers=w) for w in a.event_workers]
    prepared=dict(positions=np.arange(g*n,dtype=np.int64),buy=np.zeros(g*n,bool),
        new_id=np.tile(new,g),old_id=np.repeat(old,n),action_ts=np.repeat(action_ts,n),
        action_seq=np.repeat(action_seq,n),new_ts=np.full(g*n,10000000000,np.int64),
        new_seq=np.tile(sequence[g:],g))
    values=np.tile(np.linspace(.5,1.,n),g);sources=np.arange(g*n,dtype=np.int64)
    starts=np.tile(np.arange(g,dtype=np.int64)*n,e);stops=starts+n
    events=np.repeat(np.arange(e,dtype=np.int64),g)
    kernels=np.tile(np.array([.5,1.,.8,.6]),e)
    preparations=[]
    for grid in grids:
        started=time.perf_counter()
        if a.prefault_grid:
            for name in ('scores','times','sequences','cancels','ordinals'):
                getattr(grid,name).fill(0)
        preparations.append(time.perf_counter()-started)
        grid.append_event_ranges(np.array([0]),np.array([1]),np.array([0]),np.array([.1]),
            values,sources,prepared)
    measures=[]
    for grid,preparation in zip(grids,preparations):
        started,cpu=time.perf_counter(),time.process_time()
        for begin in range(0,len(events),g*a.events_per_call):
            end=begin+g*a.events_per_call
            grid.append_event_ranges(starts[begin:end],stops[begin:end],events[begin:end],
                kernels[begin:end],values,sources,prepared)
        wall,used=time.perf_counter()-started,time.process_time()-cpu
        measures.append(dict(workers=grid.event_workers,wall_seconds=wall,cpu_seconds=used,
            prefault_seconds=preparation,end_to_end_seconds=wall+preparation,
            effective_cores=used/wall,candidate_products=grid.source_count-1,graph_edges=grid.count,
            products_per_second=(grid.source_count-1)/wall))
        print(json.dumps(dict(event='event_concurrency_measurement',**measures[-1])),flush=True)
    for candidate in grids[1:]:
        for name in ('scores','times','sequences','cancels','ordinals'):
            left,right=getattr(grids[0],name),getattr(candidate,name)
            for start in range(0,len(left),1000000):
                if not np.array_equal(left[start:start+1000000].view(np.uint8),right[start:start+1000000].view(np.uint8)):
                    raise ValueError('事件并发改变完整图字段：'+name)
    if any(grid.count!=n*e or grid.source_count!=g*n*e+1 for grid in grids):
        raise ValueError('事件并发改变完整覆盖计数')
    best=min(measures,key=lambda m:m['wall_seconds'])
    result=dict(passed=True,synthetic=True,prefault_grid=a.prefault_grid,events_per_call=a.events_per_call,
        full_grid_fields_bitwise_equal=True,rows=n,events=e,
        measurements=measures,best_workers=best['workers'],speedup=measures[0]['wall_seconds']/best['wall_seconds'])
    a.output.parent.mkdir(parents=True,exist_ok=True)
    a.output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()
