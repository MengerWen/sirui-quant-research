"""完整响应窗口边界查找的固定数组对照。"""
import gc
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(repo / "因子/algobench/src"))
import numpy as np
from algobench.formal_response_batch_arrays import window_bounds

rng = np.random.default_rng(621)
timestamps = np.cumsum(rng.integers(0, 100000, 1000000, dtype=np.int64))
sequences = np.arange(len(timestamps), dtype=np.int64) * 13
lookback, evidence_start = 3110000000, 1000
def reference(ts, seq):
    left = np.searchsorted(timestamps, np.maximum(ts - lookback, evidence_start), side="left")
    right = np.minimum(np.searchsorted(timestamps, ts, side="right"),
        np.searchsorted(sequences, seq, side="left"))
    return left, right

rows = []
for workload, repeat in (("random", 1), ("monotonic", 1), ("repeated_actions", 128)):
    count = 500000
    positions = rng.integers(0, len(timestamps), (count + repeat - 1) // repeat)
    if workload != "random":
        positions.sort()
    ts, seq = (np.repeat(values[positions], repeat)[:count] for values in (timestamps, sequences))
    expected = reference(ts, seq)
    for mode, function in (("numpy_search", reference),
            ("adjacent_reuse", lambda ts,seq: window_bounds(timestamps,sequences,ts,seq,lookback,evidence_start))):
        samples = []
        for iteration in range(5):
            gc.collect()
            started = time.perf_counter()
            result = function(ts, seq)
            samples.append(time.perf_counter() - started)
            for a,b in zip(result, expected):
                np.testing.assert_array_equal(a,b)
        rows.append(dict(workload=workload,mode=mode,actions=len(ts),samples=samples,
            median_seconds=statistics.median(samples[1:]),
            bounds_sha256=hashlib.sha256(b"".join(value.tobytes() for value in result)).hexdigest()))
result = dict(scope="complete synthetic response window boundaries; warmed diagnostic only",exact=True,rows=rows)
Path(sys.argv[1]).write_text(json.dumps(result,indent=2)+"\n")
print(json.dumps(result))
