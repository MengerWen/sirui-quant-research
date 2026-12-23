#!/usr/bin/env python3
"""CLI 入口：波次 3 Step 4 四轨正交合流、117 日真实预热曲线锁拐点与唯一 308 日联合 OOF 终考。"""
from __future__ import annotations

import os
import sys


def _preinit_c_runtime_thread_caps(argv: list[str]) -> int:
    """早于 numpy/pyarrow/scipy/lightgbm 导入写入 C 运行时线程上限，避免 libgomp 默认 128 线程自旋。"""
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
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
ALGOBENCH_SRC = REPO_ROOT / "因子" / "algobench" / "src"
if ALGOBENCH_SRC.is_dir() and str(ALGOBENCH_SRC) not in sys.path:
    sys.path.insert(0, str(ALGOBENCH_SRC))

from research.t0_wave3_joint_oof.contracts import verify_wave3_joint_contracts
from research.t0_wave3_joint_oof.orchestrator import (
    MIN_STEP4B_WATCH_MAX_HOURS,
    _execute_stage,
    validate_step4b_watch_max_hours,
)
from research.t0_wave3_synth.split_regime_lgbm import (
    DEFAULT_THREADS_PER_WORKER,
    DEFAULT_WORKERS,
    MAX_ACCOUNT_CORES,
    configure_worker_thread_env,
    validate_core_budget,
)
from scripts.verify_guard_efficiency import verify_guard_efficiency


def run_guard_self_check(
    guard_json_path: Path,
    *,
    stage: str,
    mode: str = "pure_cpu",
    workers: int = DEFAULT_WORKERS,
    threads_per_worker: int = DEFAULT_THREADS_PER_WORKER,
    watch_max_hours: float | None = None,
    projected_full_wall_seconds: float | None = None,
    speed_gate_receipt_path: Path | None = None,
    has_stage_checkpoint: bool = True,
    max_memory_gib: float = 85.0,
    gate_memory_units: float | None = None,
    full_memory_units: float | None = None,
    fixed_memory_bytes: float = 0.0,
    io_load_seconds: float = 0.0,
    max_serial_io_wall_ratio: float = 0.35,
) -> dict[str, Any]:
    """校验核心预算与监听护栏，并调用 verify_guard_efficiency 对 guard_*.json 做 6 道硬件效率与内存准入自检。"""
    eff_w, eff_tpw = validate_core_budget(workers, threads_per_worker)
    nl_proj_s = projected_full_wall_seconds
    if nl_proj_s is None and speed_gate_receipt_path is not None and speed_gate_receipt_path.is_file():
        sg = json.loads(speed_gate_receipt_path.read_text(encoding="utf-8"))
        raw_proj = sg.get("nonlinear_projected_308d_oof_seconds", sg.get("projected_308d_oof_seconds"))
        if raw_proj is not None:
            nl_proj_s = float(raw_proj)

    eff_watch_h = watch_max_hours
    if stage == "step4-b-joint-oof":
        eff_watch_h = validate_step4b_watch_max_hours(
            MIN_STEP4B_WATCH_MAX_HOURS if watch_max_hours is None else watch_max_hours,
            nonlinear_projected_seconds=nl_proj_s,
        )

    guard_data = json.loads(guard_json_path.read_text(encoding="utf-8"))
    return verify_guard_efficiency(
        guard_data,
        mode=mode,
        workers=eff_w,
        threads_per_worker=eff_tpw,
        max_cores_quota=MAX_ACCOUNT_CORES,
        projected_full_wall_seconds=nl_proj_s,
        has_stage_checkpoint=has_stage_checkpoint,
        watch_max_hours=eff_watch_h,
        max_memory_gib=max_memory_gib,
        gate_memory_units=gate_memory_units,
        full_memory_units=full_memory_units,
        fixed_memory_bytes=fixed_memory_bytes,
        io_load_seconds=io_load_seconds,
        max_serial_io_wall_ratio=max_serial_io_wall_ratio,
    )


def build_step4b_launch_plan(
    *,
    inputs_dir: Path,
    out_dir: Path,
    cache_dir: Path = Path("/tmp/wenjie-t0fp-w3-joint-oof-cache"),
    workers: int = DEFAULT_WORKERS,
    threads_per_worker: int = DEFAULT_THREADS_PER_WORKER,
    watch_max_hours: float = MIN_STEP4B_WATCH_MAX_HOURS,
    speed_gate_receipt_path: Path | None = None,
    guard_json_path: Path | None = None,
    remote_python: str = "python",
    watch_script: str = "~/.agents/bin/lody-flow/watch_remote_exit.py",
) -> dict[str, Any]:
    """生成经 16 核配额、非线性外推与 >=6.0h 监听上限硬校验的 Step 4.B 远端启动参数。"""
    eff_w, eff_tpw = validate_core_budget(workers, threads_per_worker)
    nl_proj_s: float | None = None
    if speed_gate_receipt_path is not None and speed_gate_receipt_path.is_file():
        sg = json.loads(speed_gate_receipt_path.read_text(encoding="utf-8"))
        raw_proj = sg.get("nonlinear_projected_308d_oof_seconds", sg.get("projected_308d_oof_seconds"))
        if raw_proj is not None:
            nl_proj_s = float(raw_proj)
    eff_watch_h = validate_step4b_watch_max_hours(
        watch_max_hours,
        nonlinear_projected_seconds=nl_proj_s,
    )
    step4b_cmd = [
        remote_python,
        "scripts/run_t0_wave3_joint_oof.py",
        "step4-b-joint-oof",
        "--inputs-dir", str(inputs_dir),
        "--out-dir", str(out_dir),
        "--cache-dir", str(cache_dir),
        "--workers", str(eff_w),
        "--threads-per-worker", str(eff_tpw),
        "--watch-max-hours", f"{eff_watch_h:.1f}",
    ]
    watch_cmd = [
        remote_python,
        watch_script,
        "--max-hours", f"{eff_watch_h:.1f}",
    ]
    guard_report: dict[str, Any] | None = None
    if guard_json_path is not None:
        guard_report = run_guard_self_check(
            guard_json_path,
            stage="step4-b-joint-oof",
            workers=eff_w,
            threads_per_worker=eff_tpw,
            watch_max_hours=eff_watch_h,
            projected_full_wall_seconds=nl_proj_s,
            has_stage_checkpoint=True,
        )
    return {
        "schema": "t0fp.wave3.step4b_launch_plan.v1",
        "workers": eff_w,
        "threads_per_worker": eff_tpw,
        "total_cores": eff_w * eff_tpw,
        "max_cores_quota": MAX_ACCOUNT_CORES,
        "watch_max_hours": eff_watch_h,
        "nonlinear_projected_308d_oof_seconds": nl_proj_s,
        "thread_env": {
            "OMP_NUM_THREADS": str(eff_tpw),
            "OPENBLAS_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "NUMEXPR_NUM_THREADS": "1",
            "OMP_WAIT_POLICY": "PASSIVE",
        },
        "step4b_command": step4b_cmd,
        "watch_command": watch_cmd,
        "guard_efficiency": guard_report,
        "passed": True if guard_report is None else bool(guard_report["passed"]),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate-contracts", help="校验 4 冻结哈希、AST 零裸读、解锁清单、成本表与继承台账")
    p_val.add_argument("--inputs-dir", type=Path, required=True)

    for cmd_name in ("step4-0-speed-gate", "step4-a-warmup-curves", "step4-b-joint-oof"):
        sp = sub.add_parser(cmd_name)
        sp.add_argument("--inputs-dir", type=Path, required=True)
        sp.add_argument("--out-dir", type=Path, required=True)
        sp.add_argument("--cache-dir", type=Path, default=Path("/tmp/wenjie-t0fp-w3-joint-oof-cache"))
        sp.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
        sp.add_argument("--threads-per-worker", type=int, default=DEFAULT_THREADS_PER_WORKER)
        sp.add_argument(
            "--watch-max-hours",
            type=float,
            default=(MIN_STEP4B_WATCH_MAX_HOURS if cmd_name == "step4-b-joint-oof" else None),
        )
        sp.add_argument("--guard-json", type=Path, default=None)
        sp.add_argument("--loco-max-core-rows", type=int, default=150_000)
        sp.add_argument("--loco-max-val-rows", type=int, default=75_000)

    p_plan = sub.add_parser(
        "build-step4b-launch-plan",
        help="校验 16 核预算与 >=6.0h 监听上限并输出合规 Step 4.B 远端启动参数",
    )
    p_plan.add_argument("--inputs-dir", type=Path, required=True)
    p_plan.add_argument("--out-dir", type=Path, required=True)
    p_plan.add_argument("--cache-dir", type=Path, default=Path("/tmp/wenjie-t0fp-w3-joint-oof-cache"))
    p_plan.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    p_plan.add_argument("--threads-per-worker", type=int, default=DEFAULT_THREADS_PER_WORKER)
    p_plan.add_argument("--watch-max-hours", type=float, default=MIN_STEP4B_WATCH_MAX_HOURS)
    p_plan.add_argument("--speed-gate-receipt", type=Path, default=None)
    p_plan.add_argument("--guard-json", type=Path, default=None)
    p_plan.add_argument("--remote-python", type=str, default="python")
    p_plan.add_argument("--watch-script", type=str, default="~/.agents/bin/lody-flow/watch_remote_exit.py")

    p_guard = sub.add_parser("verify-guard", help="调用 verify_guard_efficiency 自检 guard_*.json")
    p_guard.add_argument("--guard-json", type=Path, required=True)
    p_guard.add_argument(
        "--stage",
        choices=("step4-0-speed-gate", "step4-a-warmup-curves", "step4-b-joint-oof"),
        default="step4-b-joint-oof",
    )
    p_guard.add_argument("--mode", choices=("pure_cpu", "doris_io"), default="pure_cpu")
    p_guard.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    p_guard.add_argument("--threads-per-worker", type=int, default=DEFAULT_THREADS_PER_WORKER)
    p_guard.add_argument("--watch-max-hours", type=float, default=None)
    p_guard.add_argument("--projected-full-wall-seconds", type=float, default=None)
    p_guard.add_argument("--speed-gate-receipt", type=Path, default=None)
    p_guard.add_argument("--max-memory-gib", type=float, default=85.0)
    p_guard.add_argument("--gate-memory-units", type=float, default=None)
    p_guard.add_argument("--full-memory-units", type=float, default=None)
    p_guard.add_argument("--fixed-memory-bytes", type=float, default=0.0)
    p_guard.add_argument("--io-load-seconds", type=float, default=0.0)
    p_guard.add_argument("--max-serial-io-wall-ratio", type=float, default=0.35)
    ckpt_grp = p_guard.add_mutually_exclusive_group()
    ckpt_grp.add_argument("--has-stage-checkpoint", dest="has_stage_checkpoint", action="store_true", default=True)
    ckpt_grp.add_argument("--no-stage-checkpoint", dest="has_stage_checkpoint", action="store_false")

    args = parser.parse_args(argv)
    if hasattr(args, "workers") and hasattr(args, "threads_per_worker"):
        eff_w, eff_tpw = validate_core_budget(args.workers, args.threads_per_worker)
        configure_worker_thread_env(eff_tpw)
    else:
        eff_w, eff_tpw = 1, 1
        configure_worker_thread_env(1)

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

    if args.cmd == "build-step4b-launch-plan":
        plan = build_step4b_launch_plan(
            inputs_dir=args.inputs_dir,
            out_dir=args.out_dir,
            cache_dir=args.cache_dir,
            workers=eff_w,
            threads_per_worker=eff_tpw,
            watch_max_hours=args.watch_max_hours,
            speed_gate_receipt_path=args.speed_gate_receipt,
            guard_json_path=args.guard_json,
            remote_python=args.remote_python,
            watch_script=args.watch_script,
        )
        print(json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if plan["passed"] else 2

    if args.cmd == "verify-guard":
        report = run_guard_self_check(
            args.guard_json,
            stage=args.stage,
            mode=args.mode,
            workers=eff_w,
            threads_per_worker=eff_tpw,
            watch_max_hours=args.watch_max_hours,
            projected_full_wall_seconds=args.projected_full_wall_seconds,
            speed_gate_receipt_path=args.speed_gate_receipt,
            has_stage_checkpoint=args.has_stage_checkpoint,
            max_memory_gib=args.max_memory_gib,
            gate_memory_units=args.gate_memory_units,
            full_memory_units=args.full_memory_units,
            fixed_memory_bytes=args.fixed_memory_bytes,
            io_load_seconds=args.io_load_seconds,
            max_serial_io_wall_ratio=args.max_serial_io_wall_ratio,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if report["passed"] else 2

    if args.cmd == "step4-b-joint-oof":
        validate_step4b_watch_max_hours(args.watch_max_hours)

    res = _execute_stage(
        stage=args.cmd,
        inputs_dir=args.inputs_dir,
        out_dir=args.out_dir,
        cache_dir=args.cache_dir,
        workers=eff_w,
        threads_per_worker=eff_tpw,
        watch_max_hours=args.watch_max_hours,
        loco_max_core_rows=max(10_000, int(args.loco_max_core_rows)),
        loco_max_val_rows=max(5_000, int(args.loco_max_val_rows)),
    )
    guard_report = None
    if args.guard_json is not None:
        sg_p = (args.out_dir / "wave3_joint_oof_speed_gate_receipt.json") if args.cmd == "step4-0-speed-gate" else None
        guard_report = run_guard_self_check(
            args.guard_json,
            stage=args.cmd,
            workers=eff_w,
            threads_per_worker=eff_tpw,
            watch_max_hours=args.watch_max_hours,
            speed_gate_receipt_path=sg_p,
            has_stage_checkpoint=True,
        )
    print(json.dumps({
        "stage": args.cmd,
        "workers": eff_w,
        "threads_per_worker": eff_tpw,
        "total_cores": eff_w * eff_tpw,
        "passed": res.get("passed", True) if guard_report is None else bool(res.get("passed", True) and guard_report["passed"]),
        "wall_seconds": res.get("wall_seconds"),
        "peak_rss_gib": res.get("peak_rss_gib"),
        "max_conservation_err_rmb": res.get("max_conservation_err_rmb"),
        "max_four_col_reconciliation_err_rmb": res.get("max_four_col_reconciliation_err_rmb"),
        "max_unbilled_overnight_margin_rmb": res.get("max_unbilled_overnight_margin_rmb"),
        "nonlinear_projected_308d_oof_seconds": res.get("nonlinear_projected_308d_oof_seconds"),
        "recommended_watch_max_hours": res.get("recommended_watch_max_hours"),
        "guard_efficiency": guard_report,
    }, ensure_ascii=False, indent=2))
    return 0 if (guard_report is None or guard_report["passed"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
