"""Retain just the signed Dev output and independently read back all gzip bytes."""
import gzip
import hashlib
import json
from pathlib import Path
import sys

work, out = map(Path,sys.argv[1:3])
metrics = json.loads((out/"d5a-metrics.json").read_bytes())
assert metrics["audit"]["dev_only_verified"] and metrics["audit"]["W5_parity"]["all_exact"]
receipts={}
for name in ("daily.csv", "daily.csv.d5.csv", "daily.csv.sales.csv", "daily.csv.cash.csv"):
    src=work/name;dst=out/(name+".gz");part=out/(name+".gz.part")
    if dst.exists() or part.exists():raise FileExistsError(dst)
    digest=hashlib.sha256()
    with src.open("rb") as fin, part.open("wb") as raw:
        with gzip.GzipFile(filename="",mode="wb",fileobj=raw,compresslevel=1,mtime=0) as fout:
            while chunk:=fin.read(4*1024*1024):digest.update(chunk);fout.write(chunk)
    with gzip.open(part,"rb") as f: check=hashlib.file_digest(f,"sha256").hexdigest()
    if check!=digest.hexdigest():raise ValueError("decompressed proof SHA mismatch: "+name)
    part.replace(dst)
    with dst.open("rb") as f:packed=hashlib.file_digest(f,"sha256").hexdigest()
    receipts[dst.name]={"raw_bytes":src.stat().st_size,"compressed_bytes":dst.stat().st_size,
                        "raw_sha256":check,"compressed_sha256":packed,"decompressed_sha256_exact":True}
(out/"pack-evidence.json").write_text(json.dumps(receipts,indent=2)+"\n",encoding="utf-8")
print(json.dumps({k:v["compressed_bytes"] for k,v in receipts.items()},indent=2))
