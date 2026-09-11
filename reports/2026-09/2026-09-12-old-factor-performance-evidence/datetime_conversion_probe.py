"""对照已解析时间列的完整转换；局部计时不作整日验收。"""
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
import pandas as pd
from algobench.formal_datetime import to_datetime

values = pd.Series(pd.date_range("2026-01-13 09:30:00", periods=10000, freq="ms"))
expected = pd.to_datetime(values)
results = []
for name, convert in (("pandas_default", pd.to_datetime), ("typed_datetime", to_datetime)):
    times = []
    for repeat in range(4):
        began = time.perf_counter()
        for _ in range(100):
            actual = convert(values)
        elapsed = time.perf_counter() - began
        pd.testing.assert_series_equal(actual, expected)
        if repeat:
            times.append(elapsed)
    results.append(dict(mode=name, calls=100, rows=len(values), seconds=times, median_seconds=statistics.median(times)))
Path(sys.argv[1]).write_text(json.dumps(dict(scope="native timestamp conversion including validation", results=results), indent=2)+"\n")
print(json.dumps(results))
