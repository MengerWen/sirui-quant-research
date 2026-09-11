"""逐桶读取完整已发布审计，核对逐股票 IPC 压缩体积；不改动源工件。"""
import hashlib
import json
from pathlib import Path
import sys
import time
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

pa.set_cpu_count(1)
root, output = map(Path, sys.argv[1:])
manifest_path = root / "derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0935/date=2026-01-13/manifest.json"
raw = manifest_path.read_bytes()
manifest = json.loads(raw)
identity = hashlib.sha256(raw).hexdigest()
del raw
entries = manifest["metadata"]["entries"]
generation = manifest_path.parent / "generations" / manifest["generation_id"]
options = {"lz4": pa.ipc.IpcWriteOptions(compression="lz4", use_threads=False),
    "zstd1": pa.ipc.IpcWriteOptions(compression=pa.Codec("zstd", compression_level=1), use_threads=False)}
started = time.perf_counter()
components = []
for component in manifest["components"]:
    kind, bucket_text = component["name"].rsplit("__", 1)
    bucket = int(bucket_text)
    table = pq.ParquetFile(generation / component["relative_path"]).read(use_threads=False)
    assert table.num_rows == component["row_count"]
    record = dict(kind=kind, bucket=bucket, rows=table.num_rows, lz4_bytes=0, zstd1_bytes=0,
        lz4_seconds=0., zstd1_seconds=0., stocks=0)
    offset = 0
    for code, entry in sorted(entries[kind].items()):
        if entry["bucket"] != bucket:
            continue
        part = table.slice(offset, entry["row_count"])
        assert not part.num_rows or pc.all(pc.equal(part["code"], code)).as_py()
        offset += part.num_rows
        record["stocks"] += 1
        descriptor = dict(kind=kind, date="2026-01-13", code=code, schema_version=entry["schema_version"],
            path="/tmp/sirui-audit-codec-probe/derived/" + code + "/" + kind + ".arrow",
            row_count=part.num_rows, logical_fingerprint=entry["logical_fingerprint"],
            run_id="complete-codec-diagnostic", metadata=entry["metadata"])
        metadata = {**dict(part.schema.metadata or {}), b"sirui_derived_fragment":
            json.dumps(descriptor, ensure_ascii=False, sort_keys=True, default=str).encode()}
        part = part.replace_schema_metadata(metadata)
        for codec, option in options.items():
            began = time.perf_counter()
            with pa.BufferOutputStream() as sink:
                with pa.ipc.new_file(sink, part.schema, options=option) as writer:
                    writer.write_table(part, max_chunksize=65536)
                buffer = sink.getvalue()
                record[codec + "_bytes"] += buffer.size
                record[codec + "_seconds"] += time.perf_counter() - began
                del buffer
    assert offset == table.num_rows
    components.append(record)
    print(json.dumps(record), flush=True)
    del table, part
result = dict(scope="all published audit rows re-encoded as per-stock IPC fragments; descriptor paths and prior chunk boundaries differ from business fragments",
    source_root=str(root), source_manifest_sha256=identity,
    original_business_fragment_bytes=manifest["metadata"]["source_fragment_bytes"],
    total_seconds=time.perf_counter()-started, components=components,
    totals={name: sum(row[name] for row in components) for name in
        ["rows", "stocks", "lz4_bytes", "zstd1_bytes", "lz4_seconds", "zstd1_seconds"]})
output.write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps({k: v for k, v in result.items() if k != "components"}), flush=True)
