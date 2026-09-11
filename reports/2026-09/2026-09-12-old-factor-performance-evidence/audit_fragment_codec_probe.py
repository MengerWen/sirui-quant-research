"""比较派生审计临时分片编码，最终交付仍为完整 Parquet 桶。"""
import gc
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
repo = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(repo / "因子/algobench/src"))
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from algobench.formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
from algobench.formal_exactness import frame_exactness_identity

pa.set_cpu_count(1)
rng = np.random.default_rng(120911)
rows = 500000
schema = RAW_BANK_AUDIT_SCHEMAS["raw_consensus_orders"]
tables = []
for code in ("002195", "002202", "301175", "300058"):
    table = pa.Table.from_pydict(dict(date=np.repeat("2026-01-13", rows), code=np.repeat(code, rows),
        mechanism_group=np.repeat(np.arange(10, dtype=np.int8), rows//10),
        order_id=np.tile(np.arange(rows//10, dtype=np.int64),10), side_code=rng.choice(np.array([-1,1],dtype=np.int8), rows),
        tied_member_bits=rng.integers(1,128,rows,dtype=np.uint64), maximum=rng.uniform(0,1,rows),
        runner_up=rng.uniform(0,.5,rows), observed_member_count=rng.integers(0,14,rows,dtype=np.int16)),schema=schema)
    tables.append(table)
expected = frame_exactness_identity(pa.concat_tables(tables).to_pandas())
results = []
temporary_parent = repo / ".cache" / "audit-fragment-probe"
temporary_parent.mkdir(parents=True, exist_ok=True)
for codec in ("parquet_snappy", "ipc_lz4", "ipc_zstd"):
    samples = []
    for repeat in range(3):
        gc.collect()
        with tempfile.TemporaryDirectory(dir=temporary_parent, prefix=codec+"-") as temporary:
            root = Path(temporary).resolve()
            assert root.parent == temporary_parent.resolve()
            began = time.perf_counter()
            files = []
            for i, table in enumerate(tables):
                path = root / str(i)
                if codec == "parquet_snappy":
                    pq.write_table(table, path, compression="snappy")
                else:
                    options = pa.ipc.IpcWriteOptions(compression=codec.removeprefix("ipc_"), use_threads=False)
                    with pa.OSFile(str(path), "wb") as handle, pa.ipc.new_file(handle, table.schema, options=options) as writer:
                        writer.write_table(table, max_chunksize=65536)
                files.append(path)
            write_finished = time.perf_counter()
            read = []
            for path in files:
                if codec == "parquet_snappy":
                    read.append(pq.ParquetFile(path).read(use_threads=False))
                else:
                    with pa.OSFile(str(path), "rb") as handle:
                        read.append(pa.ipc.open_file(handle).read_all())
            combined = pa.concat_tables(read)
            read_finished = time.perf_counter()
            pq.write_table(combined, root/"final.parquet", compression="zstd")
            finished = time.perf_counter()
            restored = pq.ParquetFile(root/"final.parquet").read(use_threads=False)
            assert frame_exactness_identity(restored.to_pandas()) == expected
            if repeat:
                samples.append(dict(fragment_write_seconds=write_finished-began,
                    fragment_read_seconds=read_finished-write_finished, final_parquet_seconds=finished-read_finished,
                    total_seconds=finished-began, fragment_bytes=sum(p.stat().st_size for p in files),
                    final_bytes=(root/"final.parquet").stat().st_size))
    results.append(dict(codec=codec, rows=rows*len(tables), samples=samples,
        median_seconds=statistics.median(s["total_seconds"] for s in samples)))
Path(sys.argv[1]).write_text(json.dumps(dict(scope="synthetic complete consensus audit fragments and final bucket; includes both encoding passes",results=results,identity=expected),indent=2)+"\n")
print(json.dumps(results))
