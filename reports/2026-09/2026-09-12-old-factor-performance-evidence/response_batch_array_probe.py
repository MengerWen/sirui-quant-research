"""比较完整触发排除和全部动作通道准备，保留原浮点位与输出行轴。"""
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
from algobench.formal_response_batch_arrays import batch_action_consistencies
import algobench.formal_response_engine as engine

rng = np.random.default_rng(20260912)
lengths = rng.integers(0, 9, 100000)
offsets = np.r_[0, np.cumsum(lengths)].astype(np.int64)
triggers = rng.integers(0, 10000, offsets[-1], dtype=np.int64) + 2**54
selected = rng.integers(-1, len(lengths), 600000, dtype=np.int64)
cancel, replacement = rng.integers(0, 10000, (2, len(selected)), dtype=np.int64) + 2**54
owner = SimpleNamespace(context=SimpleNamespace(response=SimpleNamespace(trigger_offsets=offsets, trigger_order_ids=triggers)))
arguments = dict(selected_positions=selected, cancel_ids=cancel, replacement_ids=replacement)
original_njit = engine.njit
rows = []
expected = None
for name, compiled in (("vector_trigger_scan", False), ("csr_trigger_scan", True)):
    engine.njit = original_njit if compiled else None
    times = []
    for repeat in range(4):
        begin = time.perf_counter()
        result = engine.ResponseBatchEvaluator._batch_trigger_excluded(owner, **arguments)
        duration = time.perf_counter() - begin
        if expected is None:
            expected = result
        np.testing.assert_array_equal(result, expected)
        if repeat:
            times.append(duration)
    rows.append(dict(stage="trigger_exclusion", mode=name, rows=len(selected), seconds=times,
        median_seconds=statistics.median(times)))
engine.njit = original_njit

links = rng.uniform(-.1, 1.1, 300000)
profiles = {key: tuple(rng.uniform(-.1, 1.1, len(links)) for _ in range(3)) for key in ("a", "b")}
modes = {"aggressive": 0, "retreat": 1, "queue": 2}
groups = [SimpleNamespace(action_profile_signature="a" if i < 14 else "b",
    rule_specs=tuple(SimpleNamespace(action_mode=mode) for mode in
        (("aggressive", "retreat") if i % 3 else ("queue",)))) for i in range(21)]
expected = None
for name in ("independent_channels", "shared_channels"):
    times = []
    for repeat in range(4):
        begin = time.perf_counter()
        if name == "shared_channels":
            result = batch_action_consistencies(groups, range(len(groups)), profiles, links)
        else:
            result = {i: tuple(np.minimum(np.maximum(np.multiply(links,
                profiles[group.action_profile_signature][modes[rule.action_mode]]), 0.), 1.)
                for rule in group.rule_specs) for i, group in enumerate(groups)}
        duration = time.perf_counter() - begin
        if expected is None:
            expected = result
        for i in result:
            for a, b in zip(result[i], expected[i]):
                np.testing.assert_array_equal(a.view(np.uint64), b.view(np.uint64))
        if repeat:
            times.append(duration)
    unique_arrays = {id(value): value for row in result.values() for value in row}
    rows.append(dict(stage="complete_action_channels", mode=name, rows=len(links), groups=len(groups),
        retained_bytes=sum(value.nbytes for value in unique_arrays.values()), seconds=times,
        median_seconds=statistics.median(times)))
output = dict(scope="complete synthetic batch arrays; warmed local diagnostic; not business acceptance", exact=True, rows=rows)
Path(sys.argv[1]).write_text(json.dumps(output, indent=2) + "\n")
print(json.dumps(output))
