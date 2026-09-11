"""比较完整候选生成与原向量表达式；不作为整日性能验收。"""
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
import pandas as pd
from algobench import formal_structural_calibration as structural
from algobench.formal_f40_candidates import prepare_f40_candidate_kernel

prepare_f40_candidate_kernel()
rng = np.random.default_rng(910261)
base = pd.Timestamp("2026-01-13 09:30:00")
n, m = 1200, 8000
episodes = pd.DataFrame(dict(episode_id=np.arange(n), end_seq=np.arange(n), end_ts=base,
    side="B", price_tick=100., consumed_qty=15.))
parameters = structural.StructuralCalibrationParameters(theta_wall_seconds=.945, theta_events=10812.,
    theta_price_ticks=.987, theta_qty=.107, p=1., f40_search_wall_seconds=10.,
    f40_search_event_gap=100000, f40_price_upper_ticks=10000.)
compiled = structural.njit
results = []
for spread in (2, 1000):
    orders = pd.DataFrame(dict(order_id=np.arange(m)+10000, submit_seq=np.arange(m)+n+10,
        submit_ts=base+pd.to_timedelta(np.arange(m)+1, unit="ms"), side="B", ord_type="L",
        submit_price_tick=100.+rng.integers(0, spread, m), submit_qty=rng.integers(10, 20, m).astype(float)))
    expected = expected_anchors = None
    timings = []
    for native in (False, True):
        times = []
        structural.njit = compiled if native else None
        for repeat in range(3):
            gc.collect()
            began = time.perf_counter()
            frame, anchors = structural.build_f40_candidates(episodes, orders, parameters, minimum_weight=.034539461103939885)
            elapsed = time.perf_counter() - began
            if expected is None:
                expected, expected_anchors = frame, anchors
            pd.testing.assert_frame_equal(frame, expected, check_exact=True)
            assert frame.attrs == expected.attrs
            for name in anchors:
                np.testing.assert_array_equal(anchors[name], expected_anchors[name])
            if repeat:
                times.append(elapsed)
        timings.append(dict(mode="native_linear_features" if native else "vectorized_features",
            seconds=times, median_seconds=statistics.median(times)))
    digest = hashlib.sha256()
    for name in expected:
        digest.update(expected[name].to_numpy().tobytes())
    results.append(dict(price_spread=spread, raw_pairs=n*m, full_count=expected.attrs["full_candidate_count"],
        positive_edges=len(expected), ordered_column_values_sha256=digest.hexdigest(), timings=timings))
structural.njit = compiled
Path(sys.argv[1]).write_text(json.dumps(dict(scope="synthetic complete candidate preparation; same full counts, graph bits and anchors", results=results), indent=2)+"\n")
print(json.dumps(results))
