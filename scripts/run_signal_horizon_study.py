#!/usr/bin/env python3
"""执行已登记的信号周期数据与测量阶段。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import subprocess

import pyarrow as pa

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "因子/algobench/src"))
sys.path.insert(0, str(REPO / "lv2_snapshot_workspace/src"))

from algobench.signal_horizon_study import analyze, check_k1, download, probe_minute_source
from sirui_trading_window import is_trading_day


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("pilot", "download", "k1", "probe", "analyze"))
    parser.add_argument("--signal", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--reference-cache", type=Path, action="append", default=[])
    parser.add_argument("--stock-batch-size", type=int, default=256)
    parser.add_argument("--opening-amount-unavailable", action="store_true",
                        help="首根集合竞价额无法拆出时，将严格连续交易开盘成交额记为缺失")
    args = parser.parse_args(argv)
    actual_revision = subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True).strip()
    if args.revision != actual_revision:
        parser.error("--revision must equal the executing checkout HEAD")
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    if args.phase in {"pilot", "download"}:
        result = download(signal=args.signal, root=args.root, revision=args.revision, phase=args.phase,
                          is_trading_day=is_trading_day, cache_files=tuple(args.reference_cache),
                          stock_batch_size=args.stock_batch_size)
        print(json.dumps({k: v for k, v in result.items() if k != "files"}, default=str), flush=True)
    elif args.phase == "probe":
        result = probe_minute_source(signal=args.signal, root=args.root, output=args.output, is_trading_day=is_trading_day)
        print(json.dumps(result, default=str), flush=True)
    elif args.phase == "k1":
        result = check_k1(signal=args.signal, root=args.root, output=args.output)
        print(json.dumps(result), flush=True)
        return 0 if result["passed"] else 2
    else:
        result = analyze(signal=args.signal, root=args.root, output=args.output, revision=args.revision,
                         opening_amount_available=not args.opening_amount_unavailable)
        print(json.dumps(result, default=str), flush=True)
        return 0 if result["K3_passed"] else 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
