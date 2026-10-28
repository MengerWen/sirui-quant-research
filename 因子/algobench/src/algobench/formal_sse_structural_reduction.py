"""Memory-admitted independent SSE full-period support reductions."""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
import json
import multiprocessing
from pathlib import Path
import time


def reduction_probabilities(name):
    return ((.01,.05,.1) if name.startswith('lambda42') else
        (.5,.75,.9) if name.startswith('f31') else (.1,) if name=='lambda_RV.v32' else (.5,))


def support_memory_admission(descriptors,names,*,include_depth=False):
    """Reserve source runs, exact merge scratch, decoded batches and stock metadata."""
    totals={name:0 for name in names};largest_batch=0
    depth_items=depth_days=largest_depth_day=0
    for entries in descriptors:
        present={};depth_day=0
        for item in entries:
            largest_batch=max(largest_batch,16*(int(item['offset'])+int(item['length'])))
            if include_depth and item['kind']=='stock' and item['name']=='f85.two_sided_best_depth':
                depth_day+=int(item['length']);depth_days+=1
            if item['kind']=='support' and item['name'] in totals:
                if item['name'] in present:raise ValueError('duplicate structural support descriptor')
                present[item['name']]=int(item['length'])
        if set(present)!=set(totals):raise ValueError('structural support descriptor inventory differs')
        for name,count in present.items():totals[name]+=count
        depth_items+=depth_day;largest_depth_day=max(largest_depth_day,depth_day)
    result={name:48*count+2*largest_batch+512*1024**2 for name,count in totals.items()}
    if include_depth:
        result['__depth__']=128*depth_items+96*largest_depth_day+512*depth_days+2*largest_batch+512*1024**2
    return result


def reduce_support(task):
    rows,name,admitted,ledger=task
    from build_open5m_selected_date_calibration_result import _global_support,_support_quality
    from .formal_calibration_quantiles import right_continuous_quantiles
    from .formal_worker_memory import reclaim_worker_memory
    import pyarrow as pa
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    before=time.process_time();start=time.monotonic()
    lease=nullcontext() if ledger is None else None
    while lease is None:
        lease=ledger.acquire(1,admitted,label='sse-global/'+name)
        if lease is None:time.sleep(.01)
    with lease:
        if name=='__depth__':
            from build_open5m_selected_date_calibration_result import _depth_statistics
            quantiles=None
            quality=_depth_statistics(rows,'f85.two_sided_best_depth',include_stock_scales=False)
        else:
            run,coverage=_global_support(rows,name)
            if not run.eligible_observations:raise ValueError('required full-period structural support empty: '+name)
            quantiles=right_continuous_quantiles([run],reduction_probabilities(name))
            quality=_support_quality(run,coverage)
            del run
        reclaim_worker_memory()
    return name,quantiles,quality,dict(admitted_bytes=admitted,cpu_seconds=time.process_time()-before,
        wall_seconds=time.monotonic()-start)


def parallel_support_quantiles(rows,names,*,ledger_root,workers=16,with_depth=False):
    import pyarrow as pa
    import pyarrow.ipc as ipc
    from snapshot.resource_ledger import ResourceLedger
    from .formal_f40_stages import _archive_reader
    def descriptors():
        for row in rows:
            with _archive_reader(Path(row['pack_path']),expected_sha256=row.get('sha256')) as handle:
                with pa.memory_map(handle.name,'r') as source:
                    metadata=ipc.open_file(source).schema.metadata
                    if with_depth:
                        stocks=json.loads(metadata[b'day_pack_metadata'])['stock_metadata']
                        if any(row['exchange']!='XSHG' or row['liquidity']!='global' or row['board'] not in ('Main','STAR')
                                for row in stocks.values()):
                            raise ValueError('parallel depth admission requires the fixed SSE grouping contract')
                    yield json.loads(metadata[b'support_descriptors'])
    admitted=support_memory_admission(descriptors(),names,include_depth=with_depth)
    memory=72*1024**3
    if any(size>memory for size in admitted.values()):raise MemoryError('structural support exceeds shared reduction admission')
    ledger=ResourceLedger(str(ledger_root),16,memory)
    tasks=[(rows,name,admitted[name],ledger) for name in sorted(admitted,key=lambda name:(-admitted[name],name))]
    with ProcessPoolExecutor(max_workers=min(workers,len(tasks)),mp_context=multiprocessing.get_context('fork')) as pool:
        results=list(pool.map(reduce_support,tasks))
    output=({name:quantiles for name,quantiles,quality,timing in results if name!='__depth__'},
        {name:quality for name,quantiles,quality,timing in results if name!='__depth__'},
        dict(workers=min(workers,len(tasks)),memory_budget_bytes=memory,
            supports={name:timing for name,quantiles,quality,timing in results}))
    return (*output,next(quality for name,quantiles,quality,timing in results if name=='__depth__')) if with_depth else output
