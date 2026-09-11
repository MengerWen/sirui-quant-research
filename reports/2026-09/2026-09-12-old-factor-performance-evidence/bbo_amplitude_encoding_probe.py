"""测量局部 BBO 查询共享整批幅度行编码的收益，并比较完整图与来源序号。"""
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
from algobench.formal_bbo_matching import BboEdgeAccumulator

rng = np.random.default_rng(20260912)
group_count, new_count, event_count = 4096, 256, 16
size = group_count * new_count
group = np.repeat(np.arange(group_count, dtype=np.int64), new_count)
new = np.tile(np.arange(new_count, dtype=np.int64), group_count)
amplitudes = rng.uniform(.1, 1., size)
sources = np.lexsort((amplitudes, group))
values = amplitudes[sources]
prepared = dict(positions=np.arange(size, dtype=np.int64), buy=np.ones(size, dtype=bool),
    new_id=new, old_id=group, action_ts=group, action_seq=group,
    new_ts=new + group_count, new_seq=new + group_count)
replacement_encoding = pd.factorize(new, sort=False)
results, expected = [], None
for cached in (False, True):
    times = []
    for repeat in range(4):
        accumulator = BboEdgeAccumulator()
        started = time.perf_counter()
        encoding = (replacement_encoding[0][prepared["positions"][sources]] * 2
            + (~prepared["buy"][sources]).astype(np.int64), 2 * new_count) if cached else None
        for block in range(64):
            groups = np.repeat(np.arange(block * 32, block * 32 + 32), event_count)
            starts = groups * new_count
            accumulator.append_event_ranges(starts, starts + new_count,
                np.tile(np.arange(event_count, dtype=np.int64), 32), np.ones(len(groups)),
                values, sources, prepared, replacement_encoding=replacement_encoding,
                amplitude_encoding=encoding)
        elapsed = time.perf_counter() - started
        frame = accumulator.frame(np.arange(event_count), np.arange(event_count))
        if expected is None:
            expected = frame
        pd.testing.assert_frame_equal(frame, expected, check_exact=True)
        assert accumulator.source_count == 64 * 32 * event_count * new_count
        if repeat:
            times.append(elapsed)
    results.append(dict(cached=cached, seconds=times, median_seconds=statistics.median(times),
        complete_candidates=accumulator.source_count, graph_edges=len(frame)))
output = dict(scope="synthetic full graph and source-order comparison; encoding build included; not business gate", rows=results)
Path(sys.argv[1]).write_text(json.dumps(output, indent=2) + "\n")
print(json.dumps(output))
