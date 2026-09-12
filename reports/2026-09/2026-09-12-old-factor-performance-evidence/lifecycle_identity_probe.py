"""测量完整账本构造与全部列身份核验，核对每个单元格的 v1 身份。"""
import gc
import json
import os
from pathlib import Path
import statistics
import sys
import time

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(repo / "因子/algobench/src"), str(repo / "因子/algobench/tests")]
import numpy as np
import pandas as pd
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.event_prestate import build_event_prestate
from algobench.formal_lifecycle import build_formal_lifecycle
from algobench.formal_exactness import frame_exactness_identity, frame_exactness_identities, _canonical_cell
from algobench.formal_lifecycle_identity import prepare_lifecycle_identity_kernel
from test_formal_lifecycle_accel import clean_events

frame = clean_events(570, 50000)
frame["price_tick"] *= 100
frame["ts"] = frame.ts.astype("datetime64[ns]")
windows = split_event_windows(canonicalize_event_block(frame))
prestate = build_event_prestate(windows)
assert prepare_lifecycle_identity_kernel()
expected, result, rows = None, None, []
for optimized in (False, True):
    samples = []
    for repeat in range(4):
        gc.collect()
        hashes = {} if optimized else None
        started = time.perf_counter()
        ledger = build_formal_lifecycle(windows, event_prestate=prestate, _column_hashes=hashes)
        built = time.perf_counter()
        identity = frame_exactness_identities(ledger, {"full": tuple(ledger.columns)}, _column_hashes=hashes)["full"]
        ended = time.perf_counter()
        if optimized:
            assert set(hashes) == {"trade_events", "cancel_events"}
            if repeat == 0:
                for name, values in hashes.items():
                    np.testing.assert_array_equal(values, pd.util.hash_array(ledger[name].map(_canonical_cell).to_numpy()))
        if expected is None:
            expected = identity
            result = dict(ledger_rows=len(ledger), ledger_columns=len(ledger.columns),
                trade_children=sum(map(len, ledger.trade_events)), cancel_children=sum(map(len, ledger.cancel_events)))
        assert identity == expected
        samples.append(dict(build_seconds=built-started, identity_seconds=ended-built, total_seconds=ended-started))
        del ledger, hashes
    rows.append(dict(optimized=optimized, samples=samples,
        medians={key:statistics.median(row[key] for row in samples[1:]) for key in samples[0]}))
result.update(scope="complete synthetic ledger construction plus all-column exactness; local warmed diagnostic only",
    event_rows=len(frame), prestate_rows=len(prestate), rows=rows, identity=expected)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2)+"\n")
print(json.dumps(result))
