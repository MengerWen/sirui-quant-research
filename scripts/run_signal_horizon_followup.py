"""执行信号周期的中性化、分组分半及 K5/K6 验收。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

import pyarrow as pa

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "因子/algobench/src"))
sys.path.insert(0, str(REPO / "lv2_snapshot_workspace/src"))

from algobench.signal_horizon_followup import check_k6, run_n1, run_n2
from algobench.durable_control import durable_json


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("phase", choices=("n2", "n1a", "n1b", "industry", "industry-fill", "checks"))
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--revision", required=True)
    p.add_argument("--signal", type=Path)
    p.add_argument("--root", type=Path)
    p.add_argument("--industry-root", type=Path)
    args = p.parse_args(argv)
    if subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True).strip() != args.revision:
        p.error("revision must equal executing checkout HEAD")
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    if args.phase in {"industry", "industry-fill"}:
        from algobench.anchors.rqdata_industry_dataset import download_industries, complete_industry_coverage
        from algobench.signal_horizon_study import read_signal, SIGNAL_SHA
        from sirui_trading_window import is_trading_day
        if args.signal is None or args.industry_root is None:
            p.error("industry requires signal and industry-root")
        if args.phase == "industry-fill":
            result = complete_industry_coverage(root=args.industry_root, revision=args.revision, is_trading_day=is_trading_day)
        else:
            result = download_industries(panel=read_signal(args.signal), root=args.industry_root,
                revision=args.revision, signal_sha256=SIGNAL_SHA, is_trading_day=is_trading_day)
        result = {k: v for k, v in result.items() if k not in {"files", "requests"}}
    elif args.phase == "n2":
        result = run_n2(source=args.source, output=args.output, revision=args.revision)
    elif args.phase == "checks":
        import pandas as pd
        result = check_k6(pd.read_csv(args.output / "n2-summary.csv", dtype={"group": str}),
                          pd.read_csv(args.source / "stock_groups.csv", dtype={"group": str}),
                          pd.read_csv(args.source / "market_states.csv", dtype={"group": str}))
        durable_json(args.output / "k6.json", result)
        for variant in ("n1a", "n1b"):
            path = args.output / f"{variant}-k5.json"
            if path.exists():
                result[variant + "_K5_passed"] = json.loads(path.read_text())["passed"]
        result["passed"] = result["passed"] and all(v for k, v in result.items() if k.endswith("_K5_passed"))
    else:
        if args.signal is None or args.root is None:
            p.error("N1 requires signal and root")
        result = run_n1(signal=args.signal, root=args.root, source=args.source, output=args.output,
                        revision=args.revision, variant=args.phase, industry_root=args.industry_root)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result.get("passed", True) and result.get("K5_passed", True) else 2


if __name__ == "__main__":
    raise SystemExit(main())
