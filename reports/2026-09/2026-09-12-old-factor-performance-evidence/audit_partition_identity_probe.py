"""完整审计身份对照，日期和股票列由构造过程保证为常量。"""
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
import pyarrow as pa
from algobench.formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
from algobench.formal_exactness import table_exactness_identities, constant_string_column_hashes

rows = 1000000
table = pa.Table.from_pydict(dict(date=pa.repeat("2026-01-13", rows), code=pa.repeat("002195", rows),
    mechanism_group=np.zeros(rows, dtype=np.int8), order_id=np.arange(rows, dtype=np.int64),
    side_code=np.zeros(rows, dtype=np.int8), tied_member_bits=np.ones(rows, dtype=np.uint64),
    maximum=np.full(rows,.7), runner_up=np.zeros(rows), observed_member_count=np.ones(rows,dtype=np.int16)),
    schema=RAW_BANK_AUDIT_SCHEMAS["raw_consensus_orders"])
results = []
expected = None
for mode in ("normalize_complete_strings", "constructed_partition_hashes"):
    samples = []
    for iteration in range(4):
        started = time.perf_counter()
        hashes = None if mode == "normalize_complete_strings" else dict(
            date=constant_string_column_hashes("2026-01-13", rows), code=constant_string_column_hashes("002195", rows))
        _, identities = table_exactness_identities(table, {"persisted": tuple(table.column_names)}, column_hashes=hashes)
        elapsed = time.perf_counter() - started
        if expected is None:
            expected = identities
        assert identities == expected
        if iteration:
            samples.append(elapsed)
    results.append(dict(mode=mode, seconds=samples, median_seconds=statistics.median(samples)))
Path(sys.argv[1]).write_text(json.dumps(dict(scope="complete synthetic audit identity including pandas view and hash construction",
    rows=rows, identity=expected, results=results), indent=2)+"\n")
print(json.dumps(results))
