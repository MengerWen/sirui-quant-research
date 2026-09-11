"""比较完整 BBO 图的排序、求解和结果回填，不省略任何边。"""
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
import pandas as pd
from algobench.formal_bbo_matching import BboEdgeAccumulator, prepare_bbo_node_kernel
from algobench.formal_exactness import frame_exactness_identity

prepare_bbo_node_kernel()
results = []
for nodes in (300, 1000):
    rng = np.random.default_rng(206)
    event = np.repeat(np.arange(nodes, dtype=np.int64), nodes)
    order = np.tile(np.arange(nodes, dtype=np.int64), nodes)
    size = len(event)
    data = np.empty((9, size), dtype=np.int64)
    data[0], data[1], data[2] = event, 0, order + 2**54
    data[3], data[4] = rng.integers(100, 300, (2, size))
    data[5] = rng.integers(1000, 2000, size)
    data[6], data[7], data[8] = order+300, order+400, np.arange(size)
    accumulator = BboEdgeAccumulator()
    accumulator.data, accumulator.scores, accumulator.count = data, rng.uniform(.2, 1., size), size
    ts, seq = np.arange(nodes, dtype=np.int64), np.arange(nodes, dtype=np.int64)
    expected = None
    modes = []
    for name, accelerated in (("stable_edge_sort", False), ("unique_node_sort", True)):
        samples = []
        for repeat in range(4):
            began = time.perf_counter()
            actual = accumulator.match(ts, seq, .1, accelerated=accelerated)
            elapsed = time.perf_counter() - began
            if expected is None:
                expected = actual
            pd.testing.assert_frame_equal(actual, expected, check_exact=True)
            if repeat:
                samples.append(elapsed)
        modes.append(dict(mode=name, seconds=samples, median_seconds=statistics.median(samples)))
    results.append(dict(nodes=nodes, complete_edges=size, matched_edges=len(expected),
        identity=frame_exactness_identity(expected), timings=modes))
Path(sys.argv[1]).write_text(json.dumps(dict(scope="complete synthetic matching; warm JIT; not day acceptance", results=results), indent=2)+"\n")
print(json.dumps(results))
