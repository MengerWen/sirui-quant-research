"""对照 pandas 数值列及行组合哈希，记录相同输入的完整哈希耗时。"""
import json
import os
from pathlib import Path
import statistics
import sys
import time
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(repo/"因子/algobench/src"))
import numpy as np
import pandas as pd
from pandas.core.util.hashing import combine_hash_arrays
from algobench import formal_numeric_hash as optimized
from algobench import formal_exactness
rng = np.random.default_rng(20260912)
size = 500000
arrays = [rng.normal(size=size) if index % 2 else rng.integers(0, 10**9, size, dtype=np.int64)
    for index in range(32)]
arrays += [np.full(size, text, dtype=object) for text in ("pair_candidates_v5", "2026-01-13", "002202")]
compiled_arrays = [*arrays[:32], *(optimized.ConstantObjectArray(text, size)
    for text in ("pair_candidates_v5", "2026-01-13", "002202"))]
rows = []
expected = None
for name, function in (("pandas", lambda: combine_hash_arrays((pd.util.hash_array(value) for value in arrays), len(arrays))),
        ("compiled", lambda: optimized.combined_array_hashes(iter(compiled_arrays), len(arrays)))):
    timings = []
    for repeat in range(5):
        started = time.perf_counter()
        observed = function()
        elapsed = time.perf_counter() - started
        if expected is None: expected = observed
        np.testing.assert_array_equal(observed, expected)
        if repeat: timings.append(elapsed)
    rows.append(dict(phase="pair_row_hash", implementation=name, median_seconds=statistics.median(timings)))
frame = pd.DataFrame({str(index): value for index, value in enumerate(arrays)})
expected = None
original = formal_exactness.hash_array
for name, function in (("pandas", lambda values: pd.util.hash_array(values, categorize=True)),
        ("compiled", optimized.hash_array)):
    formal_exactness.hash_array = function
    timings = []
    for repeat in range(4):
        started = time.perf_counter()
        observed = formal_exactness.frame_exactness_identity(frame)
        elapsed = time.perf_counter() - started
        if expected is None: expected = observed
        assert observed == expected
        if repeat: timings.append(elapsed)
    rows.append(dict(phase="frame_identity", implementation=name, median_seconds=statistics.median(timings),
        values_sha256=observed["values_sha256"], null_mask_sha256=observed["null_mask_sha256"]))
formal_exactness.hash_array = original
result = dict(scope="500000 rows and 35 columns; exact pandas hashes; not business gate", rows=rows)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2))
print(json.dumps(result))
