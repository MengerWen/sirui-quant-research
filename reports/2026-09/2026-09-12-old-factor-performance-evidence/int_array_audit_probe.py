"""完整响应审计准备中比较触发订单数组的 v1 身份计算。"""
import ast
import gc
import hashlib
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
import algobench.formal_response_audit as current
from algobench.formal_derived_fragments import prepare_raw_bank_audit, OwnedRawBankAuditInput
from algobench.formal_numeric_cell_hash import prepare_numeric_cell_hash_kernel
from test_formal_response_audit import example

revision = "1c2b2bd1600f9a5d91dbd1a48447393fa31d11ae"
source = subprocess.check_output(["git", "show", revision + ":因子/algobench/src/algobench/formal_response_audit.py"], cwd=repo).decode()
reference = types.ModuleType("algobench._response_audit_reference_1c2b2bd1")
sys.modules[reference.__name__] = reference
reference.np, reference.pd = np, pd
function = next(node for node in ast.parse(source).body
    if isinstance(node, ast.FunctionDef) and node.name == "_gather_trigger_hashes")
exec(compile(ast.Module(body=[function], type_ignores=[]), "1c2b2bd1/formal_response_audit.py", "exec"), reference.__dict__)
assert prepare_numeric_cell_hash_kernel()
rng = np.random.default_rng(8907)
event_count, row_count = 100000, 600000
lengths = rng.integers(0, 5, event_count)
offsets = np.r_[0, lengths.cumsum()].astype(np.int64)
values = rng.integers(2**54, 2**62, offsets[-1], dtype=np.int64)
events = types.SimpleNamespace(trigger_offsets=offsets, trigger_values=values)
selected = rng.integers(0, event_count, row_count, dtype=np.int64)
triggers = pa.ListArray.from_arrays(pa.array(offsets, type=pa.int32()), pa.array(values)).take(pa.array(selected))
frame, _ = example()
frame = frame.iloc[np.arange(row_count) % len(frame)].reset_index(drop=True)
frame["response_order_id"] = np.arange(row_count, dtype=np.int64) + 1000000
schema = pa.schema([field for field in current.RESPONSE_WINNER_SCHEMA if field.name not in ("date", "code")])
table = pa.Table.from_pandas(frame, schema=schema, preserve_index=False)
table = table.set_column(table.column_names.index("trigger_order_ids"), "trigger_order_ids", triggers)
expected, rows = None, []
for name, function in [("canonical_reference", reference._gather_trigger_hashes), ("native_bytes", current._gather_trigger_hashes)]:
    records = []
    for repeat in range(4):
        began = time.perf_counter()
        hashes = function(events, selected)
        hashed = time.perf_counter()
        prepared, canonical, identity = prepare_raw_bank_audit("response_template_winners",
            OwnedRawBankAuditInput("response_template_winners", table, {"trigger_order_ids": hashes}), date="2026-01-13", code="002195")
        elapsed = time.perf_counter() - began
        signature = (hashlib.sha256(hashes.tobytes()).hexdigest(), prepared.logical_fingerprint, identity)
        if expected is None:
            expected = signature
        assert signature == expected
        if repeat:
            records.append(dict(hash_seconds=hashed-began, complete_prepare_seconds=elapsed))
        del prepared, canonical, hashes
        gc.collect()
    rows.append(dict(mode=name, samples=records,
        median_hash_seconds=statistics.median(row["hash_seconds"] for row in records),
        median_complete_prepare_seconds=statistics.median(row["complete_prepare_seconds"] for row in records)))
result = dict(scope="600000 full response audit rows, 100000 trigger events; complete preparation and both identities; local diagnostic",
    reference_revision=revision, rows=rows, trigger_hash_sha256=expected[0], logical_fingerprint=expected[1], identity=expected[2])
Path(sys.argv[1]).write_text(json.dumps(result, indent=2)+"\n")
print(json.dumps(result))
