"""计入候选构造、受限内存回放、完整求解与统计的 F40 对照。"""
from dataclasses import replace
import json
import os
from pathlib import Path
import statistics
import sys
import time
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(repo / "因子/algobench/src"), str(repo / "因子/algobench/tests")]
import numpy as np
import pandas as pd
from test_f40_streaming_matching import graph_case
from algobench.formal_f40_stages import match_f40_sources
import algobench.formal_f40_streaming as streaming

rows = []
for size in (300, 2000, 10000):
    episodes, orders, params = graph_case(size, seed=641)
    start = pd.Timestamp("2026-01-13 09:30")
    episodes["end_ts"] = start + pd.to_timedelta(np.arange(size) * 10, unit="ms")
    orders["submit_ts"] = start + pd.to_timedelta(np.arange(size) * 10 + 5, unit="ms")
    episodes["end_seq"], orders["submit_seq"] = np.arange(size) * 2, np.arange(size) * 2 + 1
    params = replace(params, f40_search_wall_seconds=1., f40_search_event_gap=500)
    expected = None
    for mode, budget in (("regenerate", 0), ("memory_replay", 16 * 1024 * 1024)):
        streaming._CANDIDATE_MEMORY_BYTES = budget
        times = []
        for repeat in range(4):
            began = time.perf_counter()
            matches, counts = match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
            elapsed = time.perf_counter() - began
            if expected is None:
                expected = matches, counts
            pd.testing.assert_frame_equal(matches, expected[0], check_exact=True)
            assert counts == expected[1]
            if repeat:
                times.append(elapsed)
        rows.append(dict(nodes_per_axis=size, mode=mode, budget_bytes=budget, candidates=counts["candidates"],
            retained=counts["retained_candidates"], matches=len(matches), seconds=times,
            median_seconds=statistics.median(times)))
result = dict(scope="complete synthetic F40 construction and matching; warmed local diagnostic; not business acceptance",
    all_matches_and_counts_exact=True, rows=rows)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result))
