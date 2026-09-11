"""比较候选规则常量列的展开与广播表示，包含构造和完整行哈希成本。"""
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
from algobench.formal_numeric_hash import combined_array_hashes

rng = np.random.default_rng(20260912)
count = 500000
numeric = [rng.normal(size=count) if index % 2 else rng.integers(0, 10**9, count, dtype=np.int64)
    for index in range(32)]
constants = ["a" * 64, "fixed-candidate-policy-v1", "b" * 64, "c" * 64]
labels = [rng.choice(["B", "S"], count), rng.choice(["cancel_first", "replace_first"], count)]
expected, rows = None, []
for broadcast in (False, True):
    timings = []
    for repeat in range(4):
        started = time.perf_counter()
        policy = [np.broadcast_to(np.asarray(value), (count,)) if broadcast else np.repeat(value, count)
            for value in constants]
        actual = combined_array_hashes(iter([*numeric, *labels, *policy]), len(numeric) + len(labels) + len(policy))
        elapsed = time.perf_counter() - started
        if expected is None:
            expected = actual
        np.testing.assert_array_equal(actual, expected)
        if repeat:
            timings.append(elapsed)
    rows.append(dict(broadcast=broadcast, median_seconds=statistics.median(timings), seconds=timings,
        constant_physical_value_bytes=sum(np.asarray(value).nbytes for value in constants)
            if broadcast else sum(value.nbytes for value in policy)))
result = dict(scope="500000 rows, 38 columns; construction and exact complete row hashes; not business gate",
    row_hash_sha256=hashlib.sha256(expected.tobytes()).hexdigest(), rows=rows)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result))
