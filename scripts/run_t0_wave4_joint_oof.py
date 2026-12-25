#!/usr/bin/env python3
"""CLI 入口：波次 4 阶段 A（轨 2 wenjie 零 SQL 挂载、4 日速度门、117 日预热就绪与压测）及受门控 Step 4.B。"""
from __future__ import annotations

import os
import sys


def _preinit_c_runtime_thread_caps(argv: list[str]) -> int:
    """早于 numpy/pyarrow/scipy/lightgbm 导入写入 C 运行时线程上限并禁用进程级 THP。"""
    tpw = 4
    for idx, tok in enumerate(argv):
        if tok == "--threads-per-worker" and idx + 1 < len(argv):
            try:
                tpw = int(argv[idx + 1])
            except ValueError:
                pass
        elif tok.startswith("--threads-per-worker="):
            try:
                tpw = int(tok.split("=", 1)[1])
            except ValueError:
                pass
    tpw = max(1, min(16, tpw))
    os.environ["OMP_WAIT_POLICY"] = "PASSIVE"
    os.environ["GOMP_SPINCOUNT"] = "0"
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["MKL_NUM_THREADS"] = "1"
    os.environ["NUMEXPR_NUM_THREADS"] = "1"
    os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
    os.environ["OMP_NUM_THREADS"] = str(tpw)
    if sys.platform.startswith("linux"):
        try:
            import ctypes as _ctypes

            _ctypes.CDLL("libc.so.6").prctl(41, 1, 0, 0, 0)  # PR_SET_THP_DISABLE
        except Exception:
            pass
    try:
        import pyarrow as _pa

        _pa.set_cpu_count(1)
        _pa.set_io_thread_count(2)
    except Exception:
        pass
    return tpw


_preinit_c_runtime_thread_caps(sys.argv[1:])

import argparse
import json
from pathlib import Path
import subprocess
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
ALGOBENCH_SRC = REPO_ROOT / "因子" / "algobench" / "src"
if ALGOBENCH_SRC.is_dir() and str(ALGOBENCH_SRC) not in sys.path:
    sys.path.insert(0, str(ALGOBENCH_SRC))

from research.t0_wave3_synth.split_regime_lgbm import (
    DEFAULT_THREADS_PER_WORKER,
    DEFAULT_WORKERS,
    MAX_ACCOUNT_CORES,
    configure_worker_thread_env,
    validate_core_budget,
)
from research.t0_wave4_joint_oof.orchestrator import (
    MIN_STEP4B_WATCH_MAX_HOURS,
    execute_wave4_stage,
    verify_v4_and_unlock_step4b,
)
from scripts.verify_guard_efficiency import verify_guard_efficiency


def _detect_git_revision() -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
            text=True,
            timeout=5,
        ).strip()
    except Exception:
        return "unknown"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate-contracts", help="校验 4 冻结哈希、AST 零裸读、零 SQL 与继承 TrialLedger (8/3)")
    p_val.add_argument("--inputs-dir", type=Path, required=True)

    for cmd_name in (
        "mount-track2-warmup",
        "phase-a-speed-gate",
        "phase-a-mem-point-60d",
        "phase-a-mem-point-90d",
        "phase-a-warmup-readiness",
        "phase-a-w3-warmup-parity",
        "step1-opening-anchor-warmup",
        "step4-b-joint-oof",
    ):
        sp = sub.add_parser(cmd_name)
        sp.add_argument("--inputs-dir", type=Path, required=True)
        sp.add_argument("--out-dir", type=Path, required=True)
        sp.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
        sp.add_argument("--threads-per-worker", type=int, default=DEFAULT_THREADS_PER_WORKER)
        sp.add_argument("--prefetch-workers", type=int, default=8)
        sp.add_argument("--git-revision", type=str, default=None)
        sp.add_argument(
            "--local-s3-root",
            type=Path,
            default=None,
            help="只读本地 S3 目录镜像根路径（供无 wenjie 凭据节点执行 signals-only / 离线演练）",
        )
        sp.add_argument(
            "--regime-mode",
            choices=("opening_anchor_only", "intraday_rolling_only", "dual_specialist", "legacy_unified"),
            default="opening_anchor_only",
        )
        sp.add_argument("--enable-market-drift-head", action="store_true", default=False)
        sp.add_argument("--allow-formal-trial-ledger-burn", action="store_true", default=False)
        sp.add_argument("--szse344-s3-prefix", type=str, default="outputs/sirui/imported/wangly/t0fp-anchor/szse344-dev425-20261225")
        if cmd_name == "step4-b-joint-oof":
            sp.add_argument("--authorize-step4b-exam", action="store_true", default=False)
            sp.add_argument("--watch-max-hours", type=float, default=MIN_STEP4B_WATCH_MAX_HOURS)
            sp.add_argument(
                "--step4b-phase",
                choices=("all", "signals-only", "ledgers-only"),
                default="all",
            )
            sp.add_argument(
                "--markets",
                choices=("all", "XSHE", "XSHG"),
                default="all",
            )
            sp.add_argument(
                "--w3-markets",
                choices=("all", "XSHE", "XSHG"),
                default="all",
            )
            w3_sig_grp = sp.add_mutually_exclusive_group()
            w3_sig_grp.add_argument(
                "--include-w3-signals",
                dest="include_w3_signals",
                action="store_true",
                default=True,
            )
            w3_sig_grp.add_argument(
                "--skip-w3-signals",
                dest="include_w3_signals",
                action="store_false",
            )
        if cmd_name == "phase-a-mem-point-60d":
            sp.add_argument("--max-warmup-days", type=int, default=60)
        if cmd_name == "phase-a-mem-point-90d":
            sp.add_argument("--max-warmup-days", type=int, default=90)

    p_unlock = sub.add_parser(
        "verify-v4-and-unlock-step4b",
        help="无二次 LLM 盲审确定性验收解锁门：全绿即写 v4_deterministic_unlock_receipt.json (step4b_unlocked=true)",
    )
    p_unlock.add_argument("--inputs-dir", type=Path, required=True)
    p_unlock.add_argument("--out-dir", type=Path, required=True)
    p_unlock.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    p_unlock.add_argument("--readiness-receipt", type=Path, default=None)
    p_unlock.add_argument("--warmup-curves", type=Path, default=None)
    p_unlock.add_argument("--w3-parity-receipt", type=Path, default=None)
    p_unlock.add_argument("--cgroup-shmem-bytes", type=int, default=None)
    p_unlock.add_argument("--cgroup-peak-anon-bytes", type=int, default=None)
    p_unlock.add_argument("--gate-days", type=int, default=117)
    p_unlock.add_argument("--full-days", type=int, default=425)
    p_unlock.add_argument("--limit-gib", type=float, default=85.0)
    p_unlock.add_argument("--max-w3-parity-diff-bp", type=float, default=0.05)

    p_guard = sub.add_parser("verify-guard", help="调用 verify_guard_efficiency 自检 guard_*.json")
    p_guard.add_argument("--guard-json", type=Path, required=True)
    p_guard.add_argument("--mode", choices=("pure_cpu", "doris_io"), default="pure_cpu")
    p_guard.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    p_guard.add_argument("--threads-per-worker", type=int, default=DEFAULT_THREADS_PER_WORKER)
    p_guard.add_argument("--target-wall-seconds", type=float, default=None)
    p_guard.add_argument("--projected-full-wall-seconds", type=float, default=None)
    p_guard.add_argument("--max-memory-gib", type=float, default=85.0)
    p_guard.add_argument(
        "--memory-scaling",
        choices=("resident_linear", "streaming_bounded", "cgroup_component"),
        default="resident_linear",
    )
    p_guard.add_argument("--gate-memory-units", type=float, default=None)
    p_guard.add_argument("--full-memory-units", type=float, default=None)
    p_guard.add_argument("--second-gate-memory-bytes", type=float, default=None)
    p_guard.add_argument("--second-gate-memory-units", type=float, default=None)
    p_guard.add_argument("--cgroup-shmem-bytes", type=float, default=None)
    p_guard.add_argument("--cgroup-peak-anon-bytes", type=float, default=None)
    p_guard.add_argument("--fixed-memory-bytes", type=float, default=0.0)
    p_guard.add_argument("--watch-max-hours", type=float, default=None)
    p_guard.add_argument("--out-json", type=Path, default=None)

    args = parser.parse_args(argv)
    if hasattr(args, "workers") and hasattr(args, "threads_per_worker"):
        eff_w, eff_tpw = validate_core_budget(args.workers, args.threads_per_worker)
        configure_worker_thread_env(eff_tpw)
    else:
        eff_w, eff_tpw = 1, 1
        configure_worker_thread_env(1)

    if args.cmd == "verify-guard":
        gd = json.loads(args.guard_json.read_text(encoding="utf-8"))
        rep = verify_guard_efficiency(
            gd,
            mode=args.mode,
            workers=eff_w,
            threads_per_worker=eff_tpw,
            max_cores_quota=MAX_ACCOUNT_CORES,
            projected_full_wall_seconds=args.projected_full_wall_seconds,
            target_wall_seconds=args.target_wall_seconds,
            max_memory_gib=args.max_memory_gib,
            memory_scaling=args.memory_scaling,
            gate_memory_units=args.gate_memory_units,
            full_memory_units=args.full_memory_units,
            second_gate_memory_bytes=args.second_gate_memory_bytes,
            second_gate_memory_units=args.second_gate_memory_units,
            cgroup_shmem_bytes=args.cgroup_shmem_bytes,
            cgroup_peak_anon_bytes=args.cgroup_peak_anon_bytes,
            fixed_memory_bytes=args.fixed_memory_bytes,
            watch_max_hours=args.watch_max_hours,
            has_stage_checkpoint=True,
        )
        txt = json.dumps(rep, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if args.out_json is not None:
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            args.out_json.write_text(txt, encoding="utf-8")
        print(txt)
        return 0 if rep["passed"] else 2

    if args.cmd == "verify-v4-and-unlock-step4b":
        res_u = verify_v4_and_unlock_step4b(
            inputs_dir=args.inputs_dir,
            out_dir=args.out_dir,
            repo_root=args.repo_root,
            readiness_receipt_path=args.readiness_receipt,
            warmup_curves_path=args.warmup_curves,
            w3_parity_receipt_path=args.w3_parity_receipt,
            cgroup_shmem_bytes=args.cgroup_shmem_bytes,
            cgroup_peak_anon_bytes=args.cgroup_peak_anon_bytes,
            gate_days=int(args.gate_days),
            full_days=int(args.full_days),
            limit_gib=float(args.limit_gib),
            max_w3_parity_diff_bp=float(args.max_w3_parity_diff_bp),
        )
        print(json.dumps(res_u, ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if res_u["step4b_unlocked"] else 2

    if args.cmd == "validate-contracts":
        res = execute_wave4_stage(
            stage="validate-contracts",
            inputs_dir=args.inputs_dir,
            out_dir=Path("."),
            workers=1,
            threads_per_worker=1,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    git_rev = args.git_revision or _detect_git_revision()
    res = execute_wave4_stage(
        stage=args.cmd,
        inputs_dir=args.inputs_dir,
        out_dir=args.out_dir,
        workers=eff_w,
        threads_per_worker=eff_tpw,
        git_revision=git_rev,
        authorize_step4b_exam=bool(getattr(args, "authorize_step4b_exam", False)),
        watch_max_hours=getattr(args, "watch_max_hours", None),
        prefetch_workers=int(args.prefetch_workers),
        max_warmup_days=getattr(args, "max_warmup_days", None),
        step4b_phase=str(getattr(args, "step4b_phase", "all")),
        step4b_markets=str(getattr(args, "markets", "all")),
        include_w3_signals=bool(getattr(args, "include_w3_signals", True)),
        step4b_w3_markets=str(getattr(args, "w3_markets", "all")),
        local_s3_root=getattr(args, "local_s3_root", None),
        regime_mode=str(getattr(args, "regime_mode", "opening_anchor_only")),
        enable_market_drift_head=bool(getattr(args, "enable_market_drift_head", False)),
        allow_formal_trial_ledger_burn=bool(getattr(args, "allow_formal_trial_ledger_burn", False)),
        szse344_s3_prefix=str(getattr(args, "szse344_s3_prefix", "outputs/sirui/imported/wangly/t0fp-anchor/szse344-dev425-20261225")),
    )
    print(json.dumps({
        "stage": args.cmd,
        "git_revision": git_rev,
        "passed": bool(res.get("passed", False)),
        "oof_days_touched": int(res.get("oof_days_touched", 0)),
        "database_queries": int(res.get("database_queries", 0)),
        "wall_seconds": res.get("wall_seconds"),
        "peak_rss_gib": res.get("peak_rss_gib"),
    }, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if res.get("passed", False) else 2


if __name__ == "__main__":
    raise SystemExit(main())
