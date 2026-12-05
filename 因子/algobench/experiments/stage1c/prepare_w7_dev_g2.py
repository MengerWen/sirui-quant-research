"""Verify signed score containers and materialize only 308 Development dates.

No labels, returns, correlations, or held-out score values are requested.
The input contains only date, code, score. The output is a disposable relay.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pyarrow.parquet as pq


def sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main(source: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    receipt = json.loads((source / "evidence/arm0-prediction-readback.json").read_text(encoding="utf8"))
    result = {}
    for h in ("morning", "close"):
        path = source / "predictions" / h / "arm0_raw.parquet"
        signed = receipt[h]["arm0_raw"]
        assert sha(path) == signed["sha256"] and path.stat().st_size == signed["bytes"]
        table = pq.read_table(path, columns=["date", "code", "score"],
                              filters=[("date", ">=", "2024-07-01"), ("date", "<=", "2025-09-30")])
        date = table["date"].to_pylist()
        assert len(set(date)) == 308 and min(date) == "2024-07-01" and max(date) == "2025-09-30"
        assert table["score"].null_count == 0 and table.num_rows == len(date)
        out = dest / f"dev-g2-{h}.parquet"
        pq.write_table(table,out,compression="zstd")
        result[h] = dict(file=out.name, sha256=sha(out), bytes=out.stat().st_size, rows=table.num_rows,
                         first=min(date), last=max(date), days=len(set(date)), signed_source_sha256=signed["sha256"])
    (dest / "dev-g2-receipt.json").write_text(json.dumps(result, indent=2)+"\n",encoding="utf8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
