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


def support_memory_admission(descriptors,names):
    totals={name:0 for name in names};largest_batch=0
    for entries in descriptors:
        present={}
        for item in entries:
            largest_batch=max(largest_batch,16*(int(item['offset'])+int(item['length'])))
            if item['kind']=='support' and item['name'] in totals:
                if item['name'] in present:raise ValueError('duplicate structural support descriptor')
                present[item['name']]=int(item['length'])
        if set(present)!=set(totals):raise ValueError('structural support descriptor inventory differs')
        for name,count in present.items():totals[name]+=count
    return {name:48*count+2*largest_batch+512*1024**2 for name,count in totals.items()}


def reduce_support(task):
    rows,name,admitted,ledger=task
    from build_open5m_selected_date_calibration_result import _global_support,_support_quality
    from .formal_calibration_quantiles import right_continuous_quantiles
    from .formal_worker_memory import reclaim_worker_memory
    before=time.process_time();start=time.monotonic()
    lease=nullcontext() if ledger is None else None
    while lease is None:
        lease=ledger.acquire(1,admitted,label='sse-global/'+name)
        if lease is None:time.sleep(.01)
    with lease:
        run,coverage=_global_support(rows,name)
        if not run.eligible_observations:raise ValueError('required full-period structural support empty: '+name)
        quantiles=right_continuous_quantiles([run],reduction_probabilities(name))
        quality=_support_quality(run,coverage)
        del run
        reclaim_worker_memory()
    return name,quantiles,quality,dict(admitted_bytes=admitted,cpu_seconds=time.process_time()-before,
        wall_seconds=time.monotonic()-start)


def parallel_support_quantiles(rows,names,*,ledger_root,workers=16):
    import pyarrow as pa
    import pyarrow.ipc as ipc
    from snapshot.resource_ledger import ResourceLedger
    from .formal_f40_stages import _archive_reader
    def descriptors():
        for row in rows:
            with _archive_reader(Path(row['pack_path']),expected_sha256=row.get('sha256')) as handle:
                with pa.memory_map(handle.name,'r') as source:
                    yield json.loads(ipc.open_file(source).schema.metadata[b'support_descriptors'])
    admitted=support_memory_admission(descriptors(),names)
    memory=72*1024**3
    if any(size>memory for size in admitted.values()):raise MemoryError('structural support exceeds shared reduction admission')
    ledger=ResourceLedger(str(ledger_root),16,memory)
    tasks=[(rows,name,admitted[name],ledger) for name in sorted(names,key=lambda name:(-admitted[name],name))]
    with ProcessPoolExecutor(max_workers=min(workers,len(tasks)),mp_context=multiprocessing.get_context('fork')) as pool:
        results=list(pool.map(reduce_support,tasks))
    return {name:quantiles for name,quantiles,quality,timing in results},\
        {name:quality for name,quantiles,quality,timing in results},\
        dict(workers=min(workers,len(tasks)),memory_budget_bytes=memory,
            supports={name:timing for name,quantiles,quality,timing in results})
