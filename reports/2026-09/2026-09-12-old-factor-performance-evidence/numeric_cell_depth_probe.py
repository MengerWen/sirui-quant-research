"""比较完整盘口身份，包含数值缓冲区编码和全部列哈希。"""
import gc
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
sys.path.insert(0, str(repo / "因子/algobench/src"))
import numpy as np
import pandas as pd
from algobench.formal_exactness import frame_exactness_identities, numeric_sequence_column_hashes
from algobench.formal_numeric_cell_hash import prepare_numeric_cell_hash_kernel

revision = "1c2b2bd1600f9a5d91dbd1a48447393fa31d11ae"
source = subprocess.check_output(["git", "show", revision + ":因子/algobench/src/algobench/formal_exactness.py"], cwd=repo).decode()
reference = types.ModuleType("algobench._exactness_reference_1c2b2bd1")
sys.modules[reference.__name__] = reference
exec(compile(source, "1c2b2bd1/formal_exactness.py", "exec"), reference.__dict__)
assert prepare_numeric_cell_hash_kernel()
rng = np.random.default_rng(7812)
rows = []
for unique_count in (100, 10000, 100000):
    raw = rng.integers(0, 100000, (unique_count, 5), dtype=np.int64)
    dictionary = raw / 100.
    dictionary[:3, :2] = [[0., -0.], [np.nan, np.inf], [-np.inf, np.nextafter(0., 1.)]]
    arrays = {name: data[rng.integers(0, unique_count, size=100000)]
        for name, data in (("bid_price", dictionary), ("bid_qty", raw), ("ask_price", dictionary), ("ask_qty", raw))}
    lengths = np.full(100000, 5, dtype=np.int64)
    frame = pd.DataFrame({name: values.tolist() for name, values in arrays.items()})
    positions = np.arange(0, len(frame), 3)
    expected = frame_exactness_identities(frame, {"all": tuple(frame.columns), "orders": tuple(frame.columns)}, row_positions={"orders": positions})
    for mode, function in (("canonical_reference", reference.numeric_sequence_column_hashes), ("native_bytes", numeric_sequence_column_hashes)):
        times = []
        for repeat in range(4):
            began = time.perf_counter()
            hashes = {name: function(values, lengths) for name, values in arrays.items()}
            actual = frame_exactness_identities(frame, {"all": tuple(frame.columns), "orders": tuple(frame.columns)},
                row_positions={"orders": positions}, _column_hashes=hashes)
            elapsed = time.perf_counter() - began
            assert actual == expected
            if repeat:
                times.append(elapsed)
            del hashes
            gc.collect()
        rows.append(dict(unique_snapshots=unique_count, mode=mode, median_seconds=statistics.median(times), seconds=times,
            values_sha256=actual["all"]["values_sha256"], order_values_sha256=actual["orders"]["values_sha256"]))
result = dict(scope="100000 rows, four int64/float64 depth columns, complete and order-only identities; includes hash construction; local diagnostic",
    reference_revision=revision, rows=rows)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2)+"\n")
print(json.dumps(result))
