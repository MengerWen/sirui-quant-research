"""比较完整配对枚举的候选顺序、审计计数和端到端生成耗时。"""
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time
from types import SimpleNamespace

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(repo / "因子/algobench/src"))
import numpy as np
import algobench.formal_pairing as pairing
from algobench.formal_pair_counts import prepare_pair_count_kernel


class Orders(SimpleNamespace):
    def __len__(self):
        return len(self.order_id)


class Cancels(SimpleNamespace):
    def __len__(self):
        return len(self.cancel_seq)


def inputs(monotone, n=30000, count=9000):
    rng = np.random.default_rng(517)
    index = np.arange(n, dtype=np.int64)
    times = index * 1000
    if not monotone:
        times = times + rng.integers(-500000, 500000, n, dtype=np.int64)
    orders = Orders(order_id=index+2**54, submit_seq=index*2, submit_ts_ns=times,
        side_code=rng.choice(np.array([-1,1],dtype=np.int8),n), submit_qty=rng.choice([10.,100.],n))
    position = rng.integers(10000,n,count,dtype=np.int64)
    cancels = Cancels(cancel_seq=position*2+1, cancel_ts_ns=times[position]+1,
        cancel_old_position=np.maximum(position-9000,0),cancel_event_qty=np.full(count,100.),
        remaining_before=np.full(count,100.))
    return orders,cancels,rng.integers(-1,4,n,dtype=np.int32),rng.integers(-1,4,count,dtype=np.int32)


def measure(args):
    orders,cancels,segments,cancel_segments=args
    counts=np.zeros(7,dtype=np.int64)
    def audit(record):
        counts[:] += np.fromiter(vars(record).values(),dtype=np.int64)
    digest=hashlib.sha256()
    output_rows=batches=0
    started=time.perf_counter()
    for a,b in pairing._iter_candidate_pair_windows(orders,cancels,wall_limit_ns=5000000,event_limit=10000,
            batch_config=pairing.PairCandidateBatchConfig(cancel_batch_size=1024,max_pairs_per_batch=250000),
            cancel_segments=cancel_segments,order_segments=segments,quantity_gate_fraction=.1,audit_sink=audit):
        digest.update(a.tobytes());digest.update(b.tobytes());output_rows+=len(a);batches+=1
    return dict(seconds=time.perf_counter()-started,counts=counts.tolist(),candidate_rows=output_rows,
        batches=batches,candidate_axis_sha256=digest.hexdigest())


if __name__ == "__main__":
    prepare_pair_count_kernel()
    enabled=pairing.complete_enumeration_counts
    results=[]
    for monotone in (True,False):
        args=inputs(monotone)
        row=dict(monotone_time=monotone)
        for name,function in (("general",lambda *args:None),("indexed",enabled)):
            pairing.complete_enumeration_counts=function
            samples=[measure(args) for _ in range(3)]
            row[name]=dict(median_seconds=statistics.median(x['seconds'] for x in samples),samples=samples)
        a,b=row['general']['samples'][0],row['indexed']['samples'][0]
        assert {k:v for k,v in a.items() if k!='seconds'}=={k:v for k,v in b.items() if k!='seconds'}
        results.append(row)
    pairing.complete_enumeration_counts=enabled
    Path(sys.argv[1]).write_text(json.dumps(dict(scope="complete synthetic pair enumeration including all audit classes and candidate emission",results=results),indent=2)+'\n')
    print(json.dumps(results))
