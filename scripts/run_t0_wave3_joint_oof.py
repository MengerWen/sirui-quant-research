#!/usr/bin/env python3
"""CLI 入口：波次 3 Step 4 四轨正交合流、117 日真实预热曲线锁拐点与唯一 308 日联合 OOF 终考。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
ALGOBENCH_SRC = REPO_ROOT / "因子" / "algobench" / "src"
if ALGOBENCH_SRC.is_dir() and str(ALGOBENCH_SRC) not in sys.path:
    sys.path.insert(0, str(ALGOBENCH_SRC))

from research.t0_wave3_joint_oof.contracts import verify_wave3_joint_contracts
from research.t0_wave3_joint_oof.orchestrator import _execute_stage


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate-contracts", help="校验 4 冻结哈希、AST 零裸读、解锁清单、成本表与继承台账")
    p_val.add_argument("--inputs-dir", type=Path, required=True)

    for cmd_name in ("step4-0-speed-gate", "step4-a-warmup-curves", "step4-b-joint-oof"):
        sp = sub.add_parser(cmd_name)
        sp.add_argument("--inputs-dir", type=Path, required=True)
        sp.add_argument("--out-dir", type=Path, required=True)
        sp.add_argument("--cache-dir", type=Path, default=Path("/tmp/wenjie-t0fp-w3-joint-oof-cache"))
        sp.add_argument("--num-threads", type=int, default=16)
        sp.add_argument("--loco-max-core-rows", type=int, default=150_000)
        sp.add_argument("--loco-max-val-rows", type=int, default=75_000)

    args = parser.parse_args()
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    os.environ.setdefault("MKL_NUM_THREADS", "1")
    os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")
    if hasattr(args, "num_threads"):
        os.environ.setdefault("OMP_NUM_THREADS", str(max(1, int(args.num_threads))))
    else:
        os.environ.setdefault("OMP_NUM_THREADS", "1")

    if args.cmd == "validate-contracts":
        d = args.inputs_dir
        res = verify_wave3_joint_contracts(
            contracts_json_path=d / "wave3_four_track_contracts.json",
            unlock_manifest_path=d / "column_unlock_manifest.json",
            xshe_screen_ledger_path=d / "factor_screen_ledger_w3_xshe_warmup_v2.json",
            xshg_screen_ledger_path=d / "factor_screen_ledger_w3_xshg_warmup_v2.json",
            track_b_cost_table_path=d / "asymmetric_exec_cost_table_warmup117d.json",
            book_json_path=d / "book.json",
            events_json_path=d / "events.json",
            clock_json_path=d / "clock.json",
            trial_ledger_xshe_path=d / "trial_ledger_xshe_wave2.json",
            trial_ledger_xshg_path=d / "trial_ledger_xshg.json",
        )
        print(json.dumps(res, ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    res = _execute_stage(
        stage=args.cmd,
        inputs_dir=args.inputs_dir,
        out_dir=args.out_dir,
        cache_dir=args.cache_dir,
        num_threads=max(1, int(args.num_threads)),
        loco_max_core_rows=max(10_000, int(args.loco_max_core_rows)),
        loco_max_val_rows=max(5_000, int(args.loco_max_val_rows)),
    )
    print(json.dumps({
        "stage": args.cmd,
        "passed": res.get("passed", True),
        "wall_seconds": res.get("wall_seconds"),
        "peak_rss_gib": res.get("peak_rss_gib"),
        "max_conservation_err_rmb": res.get("max_conservation_err_rmb"),
        "max_four_col_reconciliation_err_rmb": res.get("max_four_col_reconciliation_err_rmb"),
        "max_unbilled_overnight_margin_rmb": res.get("max_unbilled_overnight_margin_rmb"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
