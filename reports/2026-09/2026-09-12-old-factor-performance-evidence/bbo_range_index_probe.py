"""对照完整 BBO 图和来源序号，并记录有界索引的构建与查询成本。"""
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
import types
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(repo/"因子/algobench/src"))
import numpy as np
import pandas as pd
from algobench.formal_bbo_range_index import BboRangeIndex
from algobench import formal_bbo_matching as current
source = subprocess.check_output(["git", "show", "d14a8331:因子/algobench/src/algobench/formal_bbo_matching.py"], cwd=repo).decode()
reference = types.ModuleType("algobench._indexed_probe_reference")
sys.modules[reference.__name__] = reference
exec(compile(source.replace("cache=True", "cache=False"), "<reference>", "exec"), reference.__dict__)
rows = []
for pattern in ("constant", "monotone", "random", "sparse_windows"):
    rng = np.random.default_rng(20260912)
    group_count, new_count, event_count = 1024, 256, 128
    if pattern == "sparse_windows":
        group_count, event_count = 4096, 1024
    size = group_count * new_count
    groups0 = np.repeat(np.arange(group_count, dtype=np.int64), new_count)
    new = np.tile(np.arange(new_count, dtype=np.int64), group_count)
    if pattern == "sparse_windows":
        new += (groups0 // 256) * new_count
    amplitude = rng.uniform(.1, 1., size)
    sources = np.lexsort((amplitude, groups0))
    values = amplitude[sources]
    group_offsets = np.arange(group_count+1, dtype=np.int64)*new_count
    prepared = dict(positions=np.arange(size, dtype=np.int64), buy=np.ones(size, dtype=bool),
        new_id=new+2**54, old_id=groups0+2**53,
        action_ts=groups0*1000+10**18, action_seq=groups0*10,
        new_ts=new+10**18+10**9, new_seq=new+group_count*10)
    groups = np.repeat(np.arange(group_count, dtype=np.int64), event_count)
    events = np.tile(np.arange(event_count, dtype=np.int64), group_count)
    kernels = (np.exp(-(groups % 256)*.0003) * (groups // 256 == events % 16)
        if pattern == "sparse_windows" else np.ones(len(groups)) if pattern == "constant" else
        np.exp(-(groups + events % 10)*.003) if pattern == "monotone" else
        rng.uniform(.1, 1., len(groups)))
    _, _, starts, stops = current._product_ranges(values, group_offsets, groups, kernels, .01)
    expected = None
    for name, module in (("reference", reference), ("adaptive", current)):
        timings = []
        for repeat in range(4):
            accumulator = module.BboEdgeAccumulator()
            started = time.perf_counter()
            if name == "adaptive" and current._ranges_have_monotone_kernels(starts, stops, events,
                    kernels, groups, np.arange(group_count, dtype=np.int64)):
                index = BboRangeIndex.build(values, group_offsets, sources, new[sources]*2,
                    np.arange(group_count, dtype=np.int64))
                built = time.perf_counter()
                accumulator.append_indexed_event_ranges(starts, stops, events, kernels, groups,
                    index, prepared, .01)
            else:
                built = started
                accumulator.append_event_ranges(starts, stops, events, kernels, values, sources, prepared)
            elapsed = time.perf_counter()-started
            frame = accumulator.frame(np.arange(event_count), np.arange(event_count))
            if expected is None:
                expected = frame
            pd.testing.assert_frame_equal(frame, expected, check_exact=True)
            assert accumulator.source_count == int((stops-starts).sum())
            if repeat:
                timings.append(elapsed)
        rows.append(dict(pattern=pattern, implementation=name, seconds=timings,
            median_seconds=statistics.median(timings), last_build_seconds=built-started,
            complete_candidates=accumulator.source_count, graph_edges=len(frame),
            indexed_evaluations=getattr(accumulator,"indexed_candidates_evaluated",None),
            indexed_visits=getattr(accumulator,"indexed_nodes_visited",None),
            retained_graph_bytes=accumulator.retained_bytes()))
result = dict(scope="complete synthetic event/action/replacement graph; index construction included; not business gate", rows=rows)
Path(sys.argv[1]).write_text(json.dumps(result,indent=2))
print(json.dumps(result))
