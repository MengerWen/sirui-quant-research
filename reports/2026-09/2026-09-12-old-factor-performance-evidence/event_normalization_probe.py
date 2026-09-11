"""用固定版本逐列对照事件标准化及供应商方向连接，并记录完整转换时间。"""
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
import types
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(repo/"因子/algobench/src"), str(repo/"因子/lowlat/src"),
    str(repo/"lv2_snapshot_workspace/src")]
import numpy as np
import pandas as pd
from lowlat import events as current
from algobench.formal_exactness import frame_exactness_identity
source = subprocess.check_output(["git", "show", "433f017f:因子/lowlat/src/lowlat/events.py"], cwd=repo).decode()
reference = types.ModuleType("lowlat._event_normalization_reference")
exec(compile(source, "<event-reference>", "exec"), reference.__dict__)
count = 200000
events = pd.DataFrame(dict(channel_no=np.ones(count, dtype=np.int64),
    seq=np.arange(count, dtype=np.int64), ts=pd.date_range("2026-01-13 09:30", periods=count, freq="ms"),
    etype=pd.Series(np.resize(["order", "trade", "cancel"], count), dtype="string"),
    code=pd.Series([" 000001.sz "] * count, dtype="string"),
    side=pd.Series(np.resize(["b", "s", ""], count), dtype="string"),
    ord_type=pd.Series(np.resize(["limit", "market", ""], count), dtype="string"),
    price_tick=np.full(count, 10000, dtype=np.int64), qty=np.ones(count, dtype=np.int64),
    order_id=np.arange(count, dtype=np.int64), bid_id=np.zeros(count, dtype=np.int64),
    ask_id=np.zeros(count, dtype=np.int64)))
rows = []
for pattern in ("sorted", "shuffled"):
    frame = events if pattern == "sorted" else events.sample(frac=1, random_state=11)
    expected = reference.standardize_events(frame, passthrough_vendor_side=True)
    for name, module in (("reference", reference), ("optimized", current)):
        timings = []
        for repeat in range(4):
            started = time.perf_counter()
            observed = module.standardize_events(frame, passthrough_vendor_side=True)
            elapsed = time.perf_counter()-started
            pd.testing.assert_frame_equal(observed, expected, check_exact=True)
            if repeat: timings.append(elapsed)
        identity = frame_exactness_identity(observed)
        assert identity == frame_exactness_identity(expected)
        rows.append(dict(pattern=pattern, implementation=name, median_seconds=statistics.median(timings),
            values_sha256=identity["values_sha256"], null_mask_sha256=identity["null_mask_sha256"]))
events = events.rename(columns={"etype": "evtype"})
source = events.loc[events.evtype.eq("trade"), ["code", "channel_no", "seq", "side"]]
expected = reference._vendor_side_for_events(events, source, event_kind="trade")
for name, module in (("reference", reference), ("optimized", current)):
    timings = []
    for repeat in range(4):
        started = time.perf_counter()
        observed = module._vendor_side_for_events(events, source, event_kind="trade")
        elapsed = time.perf_counter()-started
        pd.testing.assert_series_equal(observed, expected)
        assert frame_exactness_identity(observed.to_frame()) == frame_exactness_identity(expected.to_frame())
        if repeat: timings.append(elapsed)
    rows.append(dict(pattern="vendor_join", implementation=name, median_seconds=statistics.median(timings)))
result = dict(scope="200000 synthetic event rows; exact frame/null/value identities; not business gate", rows=rows)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2))
print(json.dumps(result))
