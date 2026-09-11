"""比较完整盘口列表身份计算，包含原生哈希构建成本。"""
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
from algobench.formal_exactness import frame_exactness_identities, numeric_sequence_column_hashes

rng = np.random.default_rng(772)
rows = []
for unique_count in (100, 10000):
    dictionary = rng.integers(0, 100000, size=(unique_count, 5), dtype=np.int64)
    arrays = {name: dictionary[rng.integers(0, unique_count, size=100000)]
        for name in ("bid_price", "bid_qty", "ask_price", "ask_qty")}
    lengths = np.full(100000, 5, dtype=np.int64)
    frame = pd.DataFrame({name: values.tolist() for name, values in arrays.items()})
    positions = np.arange(0, len(frame), 3)
    expected = None
    for mode in ("list_reference", "native_buffers"):
        times = []
        for repeat in range(3):
            began = time.perf_counter()
            hashes = {name: numeric_sequence_column_hashes(values, lengths) for name, values in arrays.items()} if mode == "native_buffers" else None
            identity = frame_exactness_identities(frame, {"all": tuple(frame.columns), "orders": tuple(frame.columns)},
                row_positions={"orders": positions}, _column_hashes=hashes)
            elapsed = time.perf_counter() - began
            if expected is None:
                expected = identity
            assert identity == expected
            if repeat:
                times.append(elapsed)
        rows.append(dict(unique_snapshots=unique_count, mode=mode, median_seconds=statistics.median(times), seconds=times,
            values_sha256=identity["all"]["values_sha256"], order_values_sha256=identity["orders"]["values_sha256"]))
result = dict(scope="100000 rows, four depth columns, complete and order-only v1 identities; includes native hash construction; local diagnostic only", rows=rows)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result))
