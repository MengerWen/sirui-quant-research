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

from algobench.signal_horizon_study import (analyze, analyze_overnight, fetch_overnight_limits, audit_overnight_inputs,
    fetch_overnight_delistings, check_k1, check_k2, check_k3, download, probe_minute_source)
from sirui_trading_window import is_trading_day


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("pilot", "download", "k1", "k2", "k3", "probe", "analyze", "overnight", "overnight-limits", "overnight-audit", "overnight-d12"))
    parser.add_argument("--signal", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--reference-cache", type=Path, action="append", default=[])
    parser.add_argument("--stock-batch-size", type=int, default=256)
    parser.add_argument("--reuse-k1", type=Path, help="复用与数据 manifest 绑定的首轮根数、覆盖和停牌检查")
    parser.add_argument("--source", type=Path, help="已通过检查的10-29价格及完整精度指标目录")
    parser.add_argument("--limits", type=Path, help="跌停价离线参考；缺少时D4受阻，其余测量继续")
    parser.add_argument("--reuse-study", type=Path, help="复用已验收K1/K2、175天当日对照和换手的结果根")
    parser.add_argument("--d12-resolution", type=Path, help="逐笔核对退市信息及D12处理清单")
    args = parser.parse_args(argv)
    actual_revision = subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True).strip()
    if args.revision != actual_revision:
        parser.error("--revision must equal the executing checkout HEAD")
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    if args.phase == "overnight-d12":
        if args.reuse_study is None:
            parser.error("overnight-d12 requires --reuse-study")
        result = fetch_overnight_delistings(root=args.root, reuse=args.reuse_study, output=args.output,
            revision=args.revision, is_trading_day=is_trading_day)
        print(json.dumps(result, default=str), flush=True)
    elif args.phase == "overnight-limits":
        result = fetch_overnight_limits(signal=args.signal, output=args.output, revision=args.revision,
                                        is_trading_day=is_trading_day)
        print(json.dumps(result, default=str), flush=True)
    elif args.phase in {"overnight", "overnight-audit"}:
        if args.source is None:
            parser.error("overnight requires --source")
        if args.phase == "overnight-audit":
            result = audit_overnight_inputs(signal=args.signal, root=args.root, source=args.source,
                                            output=args.output, revision=args.revision)
            print(json.dumps(result, default=str), flush=True)
            return 0 if result["K2_passed"] else 2
        result = analyze_overnight(signal=args.signal, root=args.root, source=args.source, output=args.output,
                                  revision=args.revision, limits=args.limits, reuse=args.reuse_study,
                                  d12_resolution=args.d12_resolution, is_trading_day=is_trading_day)
        print(json.dumps(result, default=str), flush=True)
        return 0 if all(result[k] for k in ("K1", "K2", "K3")) else 2
    elif args.phase in {"pilot", "download"}:
        result = download(signal=args.signal, root=args.root, revision=args.revision, phase=args.phase,
                          is_trading_day=is_trading_day, cache_files=tuple(args.reference_cache),
                          stock_batch_size=args.stock_batch_size)
        print(json.dumps({k: v for k, v in result.items() if k != "files"}, default=str), flush=True)
    elif args.phase == "probe":
        result = probe_minute_source(signal=args.signal, root=args.root, output=args.output, is_trading_day=is_trading_day)
        print(json.dumps(result, default=str), flush=True)
    elif args.phase == "k1":
        result = check_k1(signal=args.signal, root=args.root, output=args.output, reuse=args.reuse_k1)
        print(json.dumps(result), flush=True)
        return 0 if result["passed"] else 2
    elif args.phase in {"k2", "k3"}:
        function = check_k2 if args.phase == "k2" else check_k3
        result = function(signal=args.signal, root=args.root, output=args.output, revision=args.revision)
        print(json.dumps(result, default=str), flush=True)
        return 0 if result.get("passed", True) else 2
    else:
        result = analyze(signal=args.signal, root=args.root, output=args.output, revision=args.revision)
        print(json.dumps(result, default=str), flush=True)
        return 0 if result["K3_passed"] else 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
