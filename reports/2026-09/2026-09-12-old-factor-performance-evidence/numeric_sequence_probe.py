"""对照现行身份合同的重复盘口快照，记录完整身份与耗时。"""
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
import types
for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[key] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(repo / "因子/algobench/src"))
import numpy as np
import pandas as pd
from algobench import formal_exactness as current
source = subprocess.check_output(["git", "show", "d14a8331:因子/algobench/src/algobench/formal_exactness.py"], cwd=repo).decode()
reference = types.ModuleType("identity_reference")
exec(compile(source, "<identity_reference>", "exec"), reference.__dict__)
rng = np.random.default_rng(20260912)
rows = []
for distinct in (100, 10000):
    snapshots = rng.uniform(1., 100000., (distinct, 10)).tolist()
    frame = pd.DataFrame(dict(depth=[snapshots[i % distinct].copy() for i in range(100000)],
        quantities=[list(range(i % 100, i % 100 + 10)) for i in range(100000)]))
    expected = None
    for name, module in (("reference", reference), ("current", current)):
        times = []
        for repeat in range(3):
            started = time.perf_counter()
            identity = module.frame_exactness_identity(frame)
            times.append(time.perf_counter() - started)
            if expected is None:
                expected = identity
            assert identity == expected
        rows.append(dict(distinct=distinct, implementation=name, seconds=times,
            median=statistics.median(times), values_sha256=identity["values_sha256"],
            null_mask_sha256=identity["null_mask_sha256"]))
result = dict(scope="100000 rows of repeated numeric depth lists; exact v1 identity; not full-day acceptance", rows=rows)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2))
print(json.dumps(result))
