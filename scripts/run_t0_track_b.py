"""轨道 B（wenjie 双市）端到端 CLI 入口：Phase 1/2 3日速度门与425日封存、Phase 3 沪深双市 v2 实证与 SHA256SUMS 落盘。"""
from __future__ import annotations

import argparse
import ctypes
import gc
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

# 禁用当前进程内透明大页 (THP) 同步整理停顿（NumPy 2.x/PyArrow MADV_HUGEPAGE 在高内存碎片宿主上触发 40x 内核态尖峰）
os.environ.setdefault("NUMPY_MADVISE_HUGEPAGE", "0")
if os.name == "posix":
    try:
        ctypes.CDLL("libc.so.6").prctl(41, 1, 0, 0, 0)  # PR_SET_THP_DISABLE=41
    except OSError:
        pass

REPO_ROOT = Path(__file__).resolve().parent.parent
for p in (str(REPO_ROOT), str(REPO_ROOT / "scripts"), str(REPO_ROOT / "因子" / "algobench" / "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

from research.t0_eval_fixture.dev_catalog import assert_zero_security_codes
from research.t0_track_b.dual_market_eval_v2 import run_xshg_0sql_eval_v2, run_xshe_eval_v2
from research.t0_track_b.xshe_panel_runner import run_xshe_phase1_pipeline, run_xshe_phase2_pipeline


def _git_rev(repo_root: Path) -> str:
    return subprocess.check_output(["git", "-C", str(repo_root), "rev-parse", "HEAD"], text=True).strip()


def write_sha256sums_and_audit_zero_codes(out_dir: Path) -> Path:
    json_files = sorted(p for p in out_dir.glob("*.json") if p.is_file())
    lines: list[str] = []
    for p in json_files:
        doc = json.loads(p.read_text(encoding="utf-8"))
        assert_zero_security_codes(doc)
        digest = sha256(p.read_bytes()).hexdigest()
        lines.append(f"{digest}  {p.name}")
    sums_path = out_dir / "SHA256SUMS.txt"
    sums_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return sums_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage",
        choices=("pilot-phase1", "full-phase1", "pilot-phase2", "full-phase2",
                 "profile-phase3", "benchmark-phase3", "eval-xshe", "eval-xshg", "eval-dual", "full-all"),
    )
    parser.add_argument("--bin-dir", type=Path, default=REPO_ROOT / "lv2_snapshot_workspace/native/t0_stage0/build")
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--spec-path", type=Path, default=None)
    parser.add_argument("--book-json", type=Path, default=None)
    parser.add_argument("--max-horizon-workers", type=int, default=1)
    parser.add_argument("--max-fold-workers", type=int, default=12)
    args = parser.parse_args()

    rev = _git_rev(REPO_ROOT)
    args.work_dir.mkdir(parents=True, exist_ok=True)

    if args.stage in ("pilot-phase1", "full-phase1"):
        mode = "pilot" if args.stage == "pilot-phase1" else "full"
        res = run_xshe_phase1_pipeline(bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=rev, mode=mode)
        print(json.dumps({"stage": args.stage, "status": "ok", "wall_s": res.get("wall_s")}, ensure_ascii=False), flush=True)
    elif args.stage in ("pilot-phase2", "full-phase2"):
        mode = "pilot" if args.stage == "pilot-phase2" else "full"
        res = run_xshe_phase2_pipeline(bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=rev, mode=mode)
        print(json.dumps({"stage": args.stage, "status": "ok", "wall_s": res.get("wall_s")}, ensure_ascii=False), flush=True)
    elif args.stage == "profile-phase3":
        assert args.spec_path is not None and args.book_json is not None
        prof = run_xshe_eval_v2(
            spec_path=args.spec_path,
            book_json_path=args.book_json,
            out_dir=args.work_dir,
            max_horizon_workers=1,
            max_fold_workers=args.max_fold_workers,
            horizons_subset=("5m",),
            benchmark_only=True,
        )
        print(json.dumps(prof, ensure_ascii=False), flush=True)
        return 0
    elif args.stage == "benchmark-phase3":
        assert args.spec_path is not None and args.book_json is not None
        xshe_b = run_xshe_eval_v2(
            spec_path=args.spec_path,
            book_json_path=args.book_json,
            out_dir=args.work_dir,
            max_horizon_workers=args.max_horizon_workers,
            max_fold_workers=args.max_fold_workers,
            horizons_subset=("5m",),
            benchmark_only=True,
        )
        gc.collect()
        xshg_b = run_xshg_0sql_eval_v2(
            book_json_path=args.book_json,
            out_dir=args.work_dir,
            max_horizon_workers=args.max_horizon_workers,
            max_fold_workers=args.max_fold_workers,
            horizons_subset=("30m",),
            benchmark_only=True,
        )
        gc.collect()
        # 单持有期线性外推（深市 6 期限 + 因子海选 SVD 仅算 1 遍故按 2.5x 保守外推；沪市 4 期限），零 SQL，核对 <= 2400s & RSS <= 85 GiB
        proj_xshe_s = float(xshe_b["load_wall_s"]) + 6.0 * float(xshe_b["horizons_wall_s"]) + 2.5 * float(xshe_b["factor_batch_wall_s"])
        proj_xshg_s = float(xshg_b["load_wall_s"]) + 4.0 * float(xshg_b["horizons_wall_s"])
        proj_total_s = proj_xshe_s + proj_xshg_s
        peak_rss_gib = max(float(xshe_b["peak_rss_gib"]), float(xshg_b["peak_rss_gib"]))
        gate = {
            "schema": "t0fp.trackb.phase3_speed_gate_receipt.v1",
            "database_queries": 0,
            "max_horizon_workers": int(args.max_horizon_workers),
            "max_fold_workers": int(args.max_fold_workers),
            "xshe_benchmark": xshe_b,
            "xshg_benchmark": xshg_b,
            "projected_xshe_wall_s": proj_xshe_s,
            "projected_xshg_wall_s": proj_xshg_s,
            "projected_eval_dual_wall_s": proj_total_s,
            "projected_eval_dual_wall_conservative_6xfb_s": float(xshe_b["load_wall_s"]) + 6.0 * float(xshe_b["horizons_wall_s"]) + 6.0 * float(xshe_b["factor_batch_wall_s"]) + proj_xshg_s,
            "wall_budget_s": 2400.0,
            "peak_rss_gib": peak_rss_gib,
            "rss_budget_gib": 85.0,
            "passed": (proj_total_s <= 2400.0) and (peak_rss_gib <= 85.0),
        }
        assert_zero_security_codes(gate)
        gate_path = args.work_dir / "phase3_speed_gate_receipt.json"
        gate_path.write_text(json.dumps(gate, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps(gate, ensure_ascii=False), flush=True)
        if not gate["passed"]:
            raise RuntimeError(f"Phase 3 速度/内存门未通过: proj={proj_total_s:.1f}s, rss={peak_rss_gib:.2f}GiB")
        return 0
    elif args.stage == "eval-xshe":
        assert args.spec_path is not None and args.book_json is not None
        res = run_xshe_eval_v2(
            spec_path=args.spec_path,
            book_json_path=args.book_json,
            out_dir=args.work_dir,
            max_horizon_workers=args.max_horizon_workers,
            max_fold_workers=args.max_fold_workers,
        )
        print(json.dumps({"stage": args.stage, "status": "ok", "wall_s": res.get("wall_s")}, ensure_ascii=False), flush=True)
    elif args.stage == "eval-xshg":
        assert args.book_json is not None
        res = run_xshg_0sql_eval_v2(
            book_json_path=args.book_json,
            out_dir=args.work_dir,
            max_horizon_workers=args.max_horizon_workers,
            max_fold_workers=args.max_fold_workers,
        )
        print(json.dumps({"stage": args.stage, "status": "ok", "wall_s": res.get("wall_s")}, ensure_ascii=False), flush=True)
    elif args.stage == "eval-dual":
        assert args.spec_path is not None and args.book_json is not None
        res_sz = run_xshe_eval_v2(
            spec_path=args.spec_path,
            book_json_path=args.book_json,
            out_dir=args.work_dir,
            max_horizon_workers=args.max_horizon_workers,
            max_fold_workers=args.max_fold_workers,
        )
        gc.collect()
        res_sh = run_xshg_0sql_eval_v2(
            book_json_path=args.book_json,
            out_dir=args.work_dir,
            max_horizon_workers=args.max_horizon_workers,
            max_fold_workers=args.max_fold_workers,
        )
        gc.collect()
        print(json.dumps({
            "stage": args.stage,
            "status": "ok",
            "xshe_wall_s": res_sz.get("wall_s"),
            "xshg_wall_s": res_sh.get("wall_s"),
        }, ensure_ascii=False), flush=True)
    elif args.stage == "full-all":
        assert args.spec_path is not None and args.book_json is not None
        run_xshe_phase1_pipeline(bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=rev, mode="full")
        run_xshe_phase2_pipeline(bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=rev, mode="full")
        run_xshe_eval_v2(spec_path=args.spec_path, book_json_path=args.book_json, out_dir=args.work_dir, max_horizon_workers=args.max_horizon_workers)
        gc.collect()
        run_xshg_0sql_eval_v2(book_json_path=args.book_json, out_dir=args.work_dir, max_horizon_workers=args.max_horizon_workers)

    sums = write_sha256sums_and_audit_zero_codes(args.work_dir)
    print(f"SHA256SUMS written: {sums}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
