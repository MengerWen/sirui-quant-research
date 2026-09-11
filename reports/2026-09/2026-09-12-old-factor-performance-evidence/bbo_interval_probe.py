"""以百万唯一边和跨批重复候选测量完整 BBO 图累加器。"""
import gc
import hashlib
import json
import os
from pathlib import Path
import sys
import time

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(repo / "因子/algobench/src"))
import numpy as np
from algobench.formal_bbo_matching import BboEdgeAccumulator
from algobench.formal_bbo_interval import BboIntervalAccumulator

rng = np.random.default_rng(20260912)
orders, event_count, repeats = 16384, 128, 12
ids = np.arange(orders, dtype=np.int64) + 2**54
sources = np.arange(orders, dtype=np.int64)
prepared = dict(positions=sources, buy=np.ones(orders, dtype=bool), new_id=ids,
    old_id=rng.integers(0, 100000, orders, dtype=np.int64), action_ts=sources,
    action_seq=sources, new_ts=sources, new_seq=sources)
events = np.arange(event_count, dtype=np.int64)
starts = np.zeros(event_count, dtype=np.int64)
stops = np.full(event_count, orders, dtype=np.int64)
kernels = rng.uniform(.5, 1., event_count)
values = rng.uniform(.1, 1., orders)
expected, rows = None, []
for interval in (False, True):
    # 独立小图预热，业务图的分配、扩容和候选遍历均计入。
    factory = lambda: BboIntervalAccumulator(ids, np.zeros(orders, dtype=np.int64),
        np.full(orders, event_count, dtype=np.int64), np.zeros(event_count, dtype=np.int8)) if interval else BboEdgeAccumulator()
    warm = factory()
    warm.append_event_ranges(starts[:1], stops[:1], events[:1], kernels[:1], values, sources, prepared)
    del warm
    gc.collect()
    began = time.perf_counter()
    accumulator = factory()
    for repeat in range(repeats):
        # 较高分、较低分和完全同分重复均经过同一完整图。
        amplitude = values * (1. if repeat % 3 == 0 else .9 if repeat % 3 == 1 else 1.1)
        accumulator.append_event_ranges(starts, stops, events, kernels, amplitude, sources, prepared)
    elapsed = time.perf_counter() - began
    frame = accumulator.frame(events, events)
    digest = hashlib.sha256(frame.to_records(index=False).tobytes()).hexdigest()
    if expected is None:
        expected = digest
    assert digest == expected
    assert accumulator.count == orders * event_count
    assert accumulator.source_count == orders * event_count * repeats
    rows.append(dict(interval=interval, seconds=elapsed, graph_edges=accumulator.count,
        candidates=accumulator.source_count, retained_bytes=accumulator.retained_bytes(), graph_sha256=digest))
    del accumulator, frame
    gc.collect()
result = dict(scope="complete synthetic 2097152-edge graph; 25165824 candidates; warmed local diagnostic only", rows=rows)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result))
