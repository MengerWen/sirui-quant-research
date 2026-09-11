"""比较同一完整响应审计表的准备、身份计算与发布前快照成本。"""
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
import numpy as np
import pandas as pd
import pyarrow as pa
from test_formal_response_audit import example
from algobench.formal_derived_fragments import prepare_raw_bank_audit, OwnedRawBankAuditInput
from algobench.formal_response_audit import RESPONSE_WINNER_SCHEMA
from algobench.formal_response_audit import _gather_trigger_hashes

revision = "c6929c117379adef176bb14709ece2d439783475"
source = subprocess.check_output(["git", "show", revision + ":因子/algobench/src/algobench/formal_derived_fragments.py"], cwd=repo).decode()
reference = types.ModuleType("algobench._audit_reference_c6929c11")
sys.modules[reference.__name__] = reference
exec(compile(source, "c6929c11/formal_derived_fragments.py", "exec"), reference.__dict__)
frame, _ = example()
frame = frame.iloc[np.arange(200000) % len(frame)].reset_index(drop=True)
frame["response_order_id"] = np.arange(len(frame), dtype=np.int64) + 1000000
schema = pa.schema([field for field in RESPONSE_WINNER_SCHEMA if field.name not in ("date", "code")])
owned = OwnedRawBankAuditInput("response_template_winners", pa.Table.from_pandas(frame, schema=schema, preserve_index=False))
began = time.perf_counter()
trigger_hashes = _gather_trigger_hashes(types.SimpleNamespace(trigger_offsets=np.array([0, 1], dtype=np.int32),
    trigger_values=np.array([99], dtype=np.int64)), np.zeros(len(frame), dtype=np.int64))
hash_seconds = time.perf_counter() - began
hashed = OwnedRawBankAuditInput(owned.kind, owned.table, {"trigger_order_ids": trigger_hashes})
expected, rows = None, []
for mode, function, data in [("dataframe_reference", reference.prepare_raw_bank_audit, frame),
        ("owned_arrow", prepare_raw_bank_audit, owned),
        ("owned_arrow_event_hashes", prepare_raw_bank_audit, hashed)]:
    timings = []
    for repeat in range(3):
        began = time.perf_counter()
        prepared, canonical, identity = function("response_template_winners", data, date="2026-04-22", code="1")
        elapsed = time.perf_counter() - began
        fingerprint = prepared.logical_fingerprint
        if expected is None:
            expected = fingerprint, identity
        assert (fingerprint, identity) == expected
        if repeat:
            timings.append(elapsed)
        del prepared, canonical
        gc.collect()
    rows.append(dict(mode=mode, median_seconds=statistics.median(timings), seconds=timings))
result = dict(scope="200000 complete response audit rows; preparation and exact identities; prebuilt input; local diagnostic only",
    reference_revision=revision, trigger_event_hash_construction_seconds=hash_seconds,
    persisted_fingerprint=expected[0], rows=rows)
Path(sys.argv[1]).write_text(json.dumps(result, indent=2)+"\n")
print(json.dumps(result))
