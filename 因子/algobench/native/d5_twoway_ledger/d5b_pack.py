"""Keep D5b-only proof under distinct names, with exact decompressed readback."""
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import sys


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def copy(src, dst):
    with src.open("rb") as source, dst.open("xb") as dest:
        shutil.copyfileobj(source, dest, 4 * 1024 * 1024)
    digest = sha(src)
    assert sha(dst) == digest
    return dict(bytes=dst.stat().st_size, sha256=digest)


def pack(src, dst):
    part = dst.with_name(dst.name + ".part")
    digest = hashlib.sha256()
    assert not dst.exists()
    with src.open("rb") as fin, part.open("xb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=1, mtime=0) as fout:
            while chunk := fin.read(4 * 1024 * 1024):
                digest.update(chunk)
                fout.write(chunk)
    with gzip.open(part, "rb") as f:
        assert hashlib.file_digest(f, "sha256").hexdigest() == digest.hexdigest()
    part.rename(dst)
    return dict(raw_bytes=src.stat().st_size, raw_sha256=digest.hexdigest(), bytes=dst.stat().st_size,
                sha256=sha(dst), decompressed_sha256_exact=True)


def retain(work, prep, out):
    metrics = json.loads((out / "d5b-metrics.json").read_bytes())
    assert metrics["d5a_baseline_profile_parity"]["all_exact"] and metrics["actual_accounts"] == 192
    receipts = {}
    for group in ("A", "B"):
        prefix = f"d5b-{group}-"
        for name in ("daily.csv", "daily.csv.d5.csv", "daily.csv.sales.csv", "daily.csv.cash.csv"):
            target = out / (prefix + name + ".gz")
            receipts[target.name] = pack(work / group / name, target)
            print(target.name, receipts[target.name]["bytes"], flush=True)
        for name in ("daily-attribution.csv.gz", "config.txt", "native.resource", "verify.resource", "trial-design.json"):
            target = out / (prefix + name)
            receipts[target.name] = copy(work / group / name, target)
    for name in ("calendar.txt", "w1-inputs.json", "sources.json", "score-adapter-audit.json", "score-input-contract.json"):
        target = out / ("d5b-" + name)
        receipts[target.name] = copy(prep / name, target)
    for name in ("d5b-design.json", "b0-manifest.json"):
        target = out / (name if name.startswith("d5b-") else "d5b-" + name)
        receipts[target.name] = copy(work / name, target)
    inputs = {name: dict(bytes=(work/name).stat().st_size, sha256=sha(work/name))
              for name in ("d5-ledger", "buy.scores", "b0.scores", "b0-joint.scores")}
    assert inputs["d5-ledger"]["sha256"] == "439f8d9ac1a9fda66f3d7162df3c5c3abf6adb5b455e3ce9f2eece70eccfe98c"
    assert inputs["buy.scores"]["sha256"] == "9385bde409edfd857f6e14cf8b2f10b71c5d38fac934ac42a277487cef1dde17"
    (out / "d5b-pack-receipt.json").write_text(json.dumps(dict(inputs=inputs, artifacts=receipts), indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    retain(*map(Path, sys.argv[1:4]))
