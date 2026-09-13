#!/usr/bin/env python3
"""按完整日清单校验并释放明细，保留持久化恢复收据。"""

import argparse
import gzip
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.formal_audit_retention import retire_day
from algobench.formal_day_buckets import formal_day_bucket_root
from algobench.paths import formal_panel_telemetry_path
from algobench.prescreen_runtime import ObjectPublication


def run(args):
    import subprocess
    args.outbox_root.mkdir(parents=True, exist_ok=True)
    filesystem = subprocess.check_output(["findmnt", "-T", str(args.outbox_root), "-n", "-o", "FSTYPE"], text=True).strip()
    if filesystem not in {"ext4", "xfs", "btrfs", "zfs"}:
        raise ValueError("审计恢复包必须保存在持久化本地文件系统")
    identity = json.loads((args.run_root/"run_identity.json").read_text())
    publication = ObjectPublication(str(args.object_publication_mount), args.object_publication_prefix)
    count, released, pending = 0, 0, []
    for day in identity["dates"]:
        path = formal_panel_telemetry_path(args.run_root, day, window_token="win_0930_0935").with_suffix(".json.gz")
        if not path.exists():
            continue
        root = formal_day_bucket_root(args.run_root, day, window_token="win_0930_0935")
        if (root/"release.json").exists():
            continue
        if sum(p.stat().st_size for p in args.outbox_root.glob("*/*") if p.is_file()) > 256 * 1024**2:
            raise RuntimeError("持久化恢复包达到 256 MiB 上限；已验证结果和收据均保留")
        started = time.perf_counter()
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            manifest = json.load(stream)
        if manifest["date"] != day or manifest.get("pending_calibration_count", 0):
            raise ValueError("日清单身份或参数状态不合格")
        receipt = retire_day(args.run_root, manifest, outbox_root=args.outbox_root,
            object_publication=publication, bootstrap=args.bootstrap, workers=args.workers)
        if receipt.get("publication_pending"):
            pending.append(path)
        count += 1
        released += sum(row["byte_size"] for row in receipt["components"])
        print(json.dumps(dict(event="historical_audit_released", date=day, completed_days=count,
              released_bytes=released, publication_pending=bool(receipt.get("publication_pending")),
              wall_seconds=time.perf_counter()-started)), flush=True)
        if args.limit and count >= args.limit and not receipt.get("publication_pending"):
            break
    deadline = time.monotonic() + 1800
    while pending:
        still_pending = []
        for path in pending:
            with gzip.open(path, "rt", encoding="utf-8") as stream:
                manifest = json.load(stream)
            receipt = retire_day(args.run_root, manifest, outbox_root=args.outbox_root,
                object_publication=publication, bootstrap=True)
            if receipt.get("publication_pending"):
                still_pending.append(path)
        pending = still_pending
        print(json.dumps(dict(event="retention_publication", pending_days=len(pending))), flush=True)
        if pending:
            if time.monotonic() >= deadline:
                raise RuntimeError("恢复包已保存在本地，但对象存储仍拒绝发布")
            time.sleep(30)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--outbox-root", type=Path, required=True)
    parser.add_argument("--object-publication-prefix", required=True)
    parser.add_argument("--object-publication-mount", type=Path, required=True)
    parser.add_argument("--bootstrap", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=4)
    raise SystemExit(run(parser.parse_args()))
