"""以已签收的多个历史日期回归校验读取的页缓存驻留。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO/"因子/algobench/src"))

from algobench.anchors.rqdata_fetch import _sha256_file as minute_hash
from algobench.durable_control import durable_json
from algobench.read_cache import release_read_cache, set_read_cache_policy
from result_transfer_contract import _sha256_file as contract_hash


def memory():
    root = Path("/sys/fs/cgroup")/Path("/proc/self/cgroup").read_text().strip().split("::")[-1].lstrip("/")
    stat = dict(line.split() for line in (root/"memory.stat").read_text().splitlines())
    return dict(current_bytes=int((root/"memory.current").read_text()),
                file_bytes=int(stat["file"]), anon_bytes=int(stat["anon"]))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--manifest-sha256", required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--drop-cache", action="store_true")
    a = p.parse_args()
    if a.root != Path("/home/wenjie/hdd-store/outputs/sirui/published/rqdata-1m/rq1m-szse-signal-20261029-r01"):
        p.error("probe is restricted to the task's sealed historical source")
    raw = (a.root/"manifest.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != a.manifest_sha256 or not (a.root/"_SUCCESS").exists():
        raise ValueError("sealed probe source identity differs")
    records = {r["path"]: r for r in json.loads(raw)["files"]}
    days = json.loads((a.root/"dates.json").read_text())[:8]
    selected = [a.root/"stocks"/(day+".parquet") for day in days]
    set_read_cache_policy(drop_cache=True)
    for path in selected:
        release_read_cache(path)
    time.sleep(.2)
    before = memory()
    set_read_cache_policy(drop_cache=a.drop_cache)
    samples = []
    for number, path in enumerate(selected):
        expected = records[path.relative_to(a.root).as_posix()]["sha256"]
        digest = (minute_hash if number % 2 else contract_hash)(path)
        if digest != expected:
            raise ValueError("probe source content differs")
        time.sleep(.1)
        sample = dict(date=days[number], **memory())
        samples.append(sample)
        print(json.dumps(sample), flush=True)
    growth = samples[-1]["file_bytes"]-before["file_bytes"]
    result = dict(drop_cache=a.drop_cache, dates=days, before=before, samples=samples,
        file_growth_bytes=growth, file_growth_limit_bytes=8*1024**2, passed=growth < 8*1024**2,
        source_manifest_sha256=a.manifest_sha256)
    durable_json(a.out, result)
    print(json.dumps(result), flush=True)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
