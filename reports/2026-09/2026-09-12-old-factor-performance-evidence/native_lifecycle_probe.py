"""对照完整生命周期输出；局部诊断不作为整日性能验收。"""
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
sys.path[:0] = [str(repo / "因子/algobench/src"), str(repo / "因子/algobench/tests")]
import pandas as pd
from test_formal_lifecycle_accel import clean_events
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.event_prestate import build_event_prestate
from algobench.formal_lifecycle import build_formal_lifecycle
from algobench.formal_lifecycle_accel import prepare_lifecycle_kernel
from algobench.formal_exactness import frame_exactness_identity

prepare_lifecycle_kernel()
events = clean_events(116, 20000)
windows = split_event_windows(canonicalize_event_block(events))
prestate = build_event_prestate(windows)
expected = None
rows = []
for mode in (False, True):
    timings = []
    for repeat in range(3):
        gc.collect()
        began = time.perf_counter()
        actual = build_formal_lifecycle(windows, event_prestate=prestate, accelerated=mode)
        elapsed = time.perf_counter() - began
        if expected is None:
            expected = actual
        pd.testing.assert_frame_equal(actual, expected, check_exact=True)
        assert actual.attrs == expected.attrs
        if repeat:
            timings.append(elapsed)
    rows.append(dict(mode="native_clean_ledger" if mode else "scalar_ledger", median_seconds=statistics.median(timings), seconds=timings))
revision = "9afefb369aaa480494ffb14a0ff909465f1f220d"
source = subprocess.check_output(["git", "show", revision + ":因子/algobench/src/algobench/formal_exactness.py"], cwd=repo).decode()
reference = types.ModuleType("algobench._exactness_reference_9afefb36")
sys.modules[reference.__name__] = reference
exec(compile(source, "9afefb36/formal_exactness.py", "exec"), reference.__dict__)
identities = []
expected_identity = None
for mode, function in (("reference", reference.frame_exactness_identity), ("shared_mapping_schema", frame_exactness_identity)):
    times = []
    for repeat in range(3):
        began = time.perf_counter()
        identity = function(expected)
        elapsed = time.perf_counter() - began
        if expected_identity is None:
            expected_identity = identity
        assert identity == expected_identity
        if repeat:
            times.append(elapsed)
    identities.append(dict(mode=mode, median_seconds=statistics.median(times), seconds=times))
result = dict(scope="one complete synthetic stock ledger; prebuilt shared prestate; full clean proof, replay and materialization included; identities measured separately; no business acceptance",
    reference_revision=revision, input_events=len(events), output_orders=len(expected), output_identity=expected_identity,
    rows=rows, identity_rows=identities)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result))
