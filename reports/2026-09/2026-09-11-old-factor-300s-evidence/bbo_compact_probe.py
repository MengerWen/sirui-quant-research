"""完整合成候选对照；不读取行情，不作为单日验收。"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import types

for key in ('NUMBA_NUM_THREADS', 'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
    os.environ[key] = '1'
repo = Path(os.environ.get('SIRUI_REPO_ROOT', Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(repo / '因子/algobench/src'))
import numpy as np
import pandas as pd
from algobench import formal_bbo_matching as current

source = subprocess.check_output(['git', 'show', sys.argv[1]+':因子/algobench/src/algobench/formal_bbo_matching.py'], cwd=repo).decode()
previous = types.ModuleType('algobench._bbo_probe_reference')
sys.modules[previous.__name__] = previous
exec(compile(source.replace('cache=True', 'cache=False'), '<reference>', 'exec'), previous.__dict__)
rows = []
event_count = int(os.environ.get('SIRUI_BBO_PROBE_EVENT_COUNT', '200'))
for replacement_count in (1000, 20000):
    rng = np.random.default_rng(6201)
    size = 40000
    prepared = dict(positions=np.arange(size), buy=rng.integers(0, 2, size).astype(bool),
        new_id=rng.integers(0, replacement_count, size), old_id=rng.integers(0, 1000, size))
    for key in ('action_ts', 'action_seq', 'new_ts', 'new_seq'):
        prepared[key] = rng.integers(0, 1000, size)
    starts = rng.integers(0, size - 256, 20000)
    stops = starts + 256
    events = rng.integers(0, event_count, len(starts))
    kernels = rng.choice([.1, .5, 1.], len(starts))
    values = rng.choice([.1, .5, 1.], size)
    sources = rng.permutation(size)
    frames = []
    for name, module in (('reference', previous), ('current', current)):
        warm = module.BboEdgeAccumulator()
        warm.append_event_ranges(starts[:10], stops[:10], events[:10], kernels[:10], values, sources, prepared)
        accumulator = module.BboEdgeAccumulator()
        started = time.perf_counter()
        accumulator.append_event_ranges(starts, stops, events, kernels, values, sources, prepared)
        seconds = time.perf_counter() - started
        frame = accumulator.frame(np.arange(event_count), np.arange(event_count))
        frames.append(frame)
        occupied = np.flatnonzero(accumulator.slots >= 0)
        selected = occupied[np.linspace(0, len(occupied)-1, min(65536, len(occupied)), dtype=np.int64)]
        mask = len(accumulator.slots) - 1
        displacements = np.asarray([(int(bucket) - module._edge_slot(
            *accumulator.data[:3, accumulator.slots[bucket]], mask)) & mask for bucket in selected])
        rows.append(dict(events=event_count, replacements=replacement_count, implementation=name, seconds=seconds,
            candidates=accumulator.source_count, edges=len(frame), retained_bytes=accumulator.retained_bytes(),
            sampled_probe_displacement_mean=float(displacements.mean()),
            sampled_probe_displacement_max=int(displacements.max()),
            sha256=hashlib.sha256(pd.util.hash_pandas_object(frame, index=False).values.tobytes()).hexdigest()))
    pd.testing.assert_frame_equal(*frames, check_exact=True)
result = dict(scope='complete synthetic BBO candidates, warmed JIT, not business acceptance', rows=rows)
Path(sys.argv[2]).write_text(json.dumps(result, indent=2))
print(json.dumps(result))
