"""Wenjie 波次 1 沪市全天因果快照面板提取与 XSHG 双锚点实证受控入口 (run_guarded.py --trading-window freeze)。"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import _bootstrap  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from research.t0_eval_fixture.dev_catalog import assert_zero_security_codes
from research.t0_eval_fixture.eval_kernel import eval_kernel_sha256
from research.t0_wave1_xshg.features_and_models import (
    EXPECTED_KERNEL_SHA256,
    run_xshg_wave1_empirical_evaluation,
    verify_frozen_contracts,
)
from research.t0_wave1_xshg.panel_runner import (
    FIXED_ACCOUNT_SQL_LIMIT,
    FIXED_DAY_LANES,
    FIXED_SQL_WORKERS,
    check_cgroup_zero_swap,
    run_panel_pilot_and_scan,
)

CHECKOUT = Path("/tmp/wenjie-t0fp-stage0")


def _write_json(path: Path, doc: dict) -> None:
    assert_zero_security_codes(doc)
    raw = (json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)
    if sha256(path.read_bytes()).hexdigest() != sha256(raw).hexdigest():
        raise RuntimeError(f"写入回读 SHA-256 校验失败: {path}")


def _sanitize_guard_manifest(guard_doc: dict) -> dict:
    keep_keys = (
        "name",
        "git_revision",
        "scope_unit",
        "mode",
        "lock_name",
        "memory_max",
        "memory_swap_max",
        "scope_memory_peak_bytes",
        "peak_source",
        "cpu_quota",
        "exit_code",
        "killed_by_guard",
        "scope_empty_after_cleanup",
        "resource_usage",
        "scope",
        "trading_window",
    )
    out = {}
    for k in keep_keys:
        if k in guard_doc:
            out[k] = guard_doc[k]
    if isinstance(out.get("trading_window"), dict):
        tw = out["trading_window"]
        out["trading_window"] = {
            tk: tw[tk]
            for tk in (
                "policy",
                "test_override",
                "frozen_seconds",
                "active_wall_seconds",
                "freeze_intervals",
            )
            if tk in tw
        }
    if isinstance(out.get("scope_unit"), str):
        su = out["scope_unit"]
        if re.search(r"(?<![0-9A-Za-z])[036]\d{5}(?![0-9A-Za-z])", su):
            out["scope_unit"] = su.replace("-", "_unit_")
    assert_zero_security_codes(out)
    return out


def _seal_sha256sums(export_dir: Path, filenames: list[str]) -> None:
    lines = []
    for name in sorted(filenames):
        p = export_dir / name
        if not p.is_file():
            raise FileNotFoundError(f"导出文件缺失: {p}")
        assert_zero_security_codes(json.loads(p.read_text(encoding="utf-8")))
        lines.append(f"{sha256(p.read_bytes()).hexdigest()}  {name}\n")
    sums_path = export_dir / "SHA256SUMS.txt"
    sums_path.write_text("".join(lines), encoding="utf-8", newline="\n")
    subprocess.run(["sha256sum", "--check", "SHA256SUMS.txt"], cwd=export_dir, check=True)


def _worker_entry(args: argparse.Namespace, git_rev: str) -> None:
    from snapshot.account_sql import account_sql_limit

    check_cgroup_zero_swap()
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"worker 内账户共享 SQL 工位不为 2: {account_sql_limit()}")
    if eval_kernel_sha256() != EXPECTED_KERNEL_SHA256:
        raise RuntimeError("worker 内检测到 eval_kernel.py SHA-256 偏离冻结值")
    verify_frozen_contracts(args.spec, args.book_json)

    work = args.work.resolve()
    export_dir = work / "export"
    export_dir.mkdir(parents=True, exist_ok=True)

    if args.phase in ("pilot", "scan", "all"):
        panel_mode = "pilot" if args.phase == "pilot" else ("full" if args.phase == "all" else "scan")
        panel_summary = run_panel_pilot_and_scan(
            repo_root=REPO_ROOT,
            bin_dir=args.bin_dir.resolve(),
            work_dir=work,
            git_revision=git_rev,
            mode=panel_mode,
            day_lanes=args.day_lanes,
            sql_workers=args.sql_workers,
        )
        _write_json(work / "panel_summary_internal.json", panel_summary)
        if args.phase != "pilot":
            _write_json(export_dir / "panel_speed_and_ledger.json", panel_summary)

    if args.phase in ("eval", "all"):
        eval_res = run_xshg_wave1_empirical_evaluation(
            spec_path=args.spec.resolve(),
            book_json_path=args.book_json.resolve(),
            sealed_dir=(work / "dev_sealed_inputs").resolve(),
            out_dir=export_dir,
            num_threads=16,
        )
        _write_json(export_dir / "arm1a_xshg_baseline.json", eval_res["arm1a"])
        _write_json(export_dir / "arm1b_xshg_fullday.json", eval_res["arm1b"])
        _write_json(export_dir / "paired_delta_attribution.json", eval_res["paired_delta"])
        _write_json(export_dir / "causal_invariance_proof.json", eval_res["causal_proof"])
        assert_zero_security_codes(json.loads((export_dir / "trial_ledger.json").read_text(encoding="utf-8")))


def main() -> int:
    parser = argparse.ArgumentParser(description="波次 1 沪市全天快照面板与 XSHG 双锚点实证受控执行器")
    parser.add_argument("phase", choices=("pilot", "scan", "eval", "all"))
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--bin-dir", type=Path, default=CHECKOUT / "build-stage0")
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--book-json", type=Path, required=True)
    parser.add_argument("--day-lanes", type=int, choices=(FIXED_DAY_LANES,), default=FIXED_DAY_LANES)
    parser.add_argument("--sql-workers", type=int, choices=(FIXED_SQL_WORKERS,), default=FIXED_SQL_WORKERS)
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args()

    if sys.platform != "linux":
        raise RuntimeError("正式上机运行仅限 wenjie Linux 环境")

    from snapshot.account_sql import account_sql_limit

    if os.getuid() != 1005 or Path.home() != Path("/home/wenjie"):
        raise RuntimeError("必须在 wenjie 账户下运行")
    if REPO_ROOT.resolve() != CHECKOUT:
        raise RuntimeError(f"仅允许在独立热区检出 {CHECKOUT} 运行，当前={REPO_ROOT}")
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"启动前账户共享 SQL 工位不为 2: {account_sql_limit()}")

    git_rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True).strip()
    branch = subprocess.check_output(["git", "branch", "--show-current"], cwd=REPO_ROOT, text=True).strip()
    if branch != "wip/t0fp-stage0-wenjie":
        raise RuntimeError(f"分支不符: {branch}")

    verify_frozen_contracts(args.spec, args.book_json)

    if args.worker:
        _worker_entry(args, git_rev)
        return 0

    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    guard_raw_path = work / f"guard_raw_{args.phase}.json"
    guard_raw_path.unlink(missing_ok=True)
    worker_log_path = work / f"worker_{args.phase}.log"

    pp_entries = [str(REPO_ROOT), str(REPO_ROOT / "scripts"), str(REPO_ROOT / "因子/algobench/src")]
    existing_pp = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    for item in reversed(pp_entries):
        if item not in existing_pp:
            existing_pp.insert(0, item)
    env = dict(
        os.environ,
        SIRUI_GUARD_RUNTIME_ROOT=f"/run/user/{os.getuid()}/sirui-guard",
        PYTHONPATH=os.pathsep.join(existing_pp),
    )
    cmd = [
        sys.executable,
        str(REPO_ROOT / "scripts/run_guarded.py"),
        "--repo-root", str(CHECKOUT),
        "--name", f"t0fp-w1-{args.phase}",
        "--lock-name", "heavy_task",
        "--trading-window", "freeze",
        "--cpu-quota", "1600%",
        "--memory-max", "100G",
        "--memory-swap-max", "0",
        "--manifest-out", str(guard_raw_path),
        "--log", str(worker_log_path),
        "--",
        sys.executable,
        "-B",
        str(Path(__file__).resolve()),
        *sys.argv[1:],
        "--worker",
    ]
    subprocess.run(cmd, cwd=REPO_ROOT, env=env, check=True)

    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"外层守护退出后共享 SQL 工位不为 2: {account_sql_limit()}")

    guard_raw = json.loads(guard_raw_path.read_text(encoding="utf-8"))
    if (
        guard_raw.get("exit_code") != 0
        or guard_raw.get("killed_by_guard")
        or guard_raw.get("memory_swap_max") != "0"
        or int(guard_raw.get("resource_usage", {}).get("swap_peak_bytes", 0)) != 0
    ):
        raise RuntimeError("run_guarded.py 资源或退出码验收未通过")

    export_dir = work / "export"
    export_dir.mkdir(parents=True, exist_ok=True)

    phases_guards = {}
    panel_sealed_present = (export_dir / "panel_speed_and_ledger.json").is_file()
    for gp in sorted(work.glob("guard_raw_*.json")):
        ph_name = gp.stem.removeprefix("guard_raw_")
        sanitized = _sanitize_guard_manifest(json.loads(gp.read_text(encoding="utf-8")))
        if (
            ph_name == "all"
            and args.phase == "eval"
            and sanitized.get("exit_code") != 0
            and panel_sealed_present
        ):
            # 保留 425 日 scan 阶段的原始资源遥测事实，显式标明 scan 已封存且后续 eval 阶段独立成功闭环
            sanitized["phase_role"] = "scan_425d_panel_extraction_and_s3_sealing"
            sanitized["scan_sealed"] = True
            sanitized["eval_superseded_by_phase"] = "eval"
            phases_guards["scan_425d_history"] = sanitized
        else:
            phases_guards[ph_name] = sanitized

    guard_export = {
        "schema": "t0fp.wave1.guard_manifest.v1",
        "kernel_sha256": eval_kernel_sha256(),
        "git_revision": git_rev,
        "account_sql_limit": account_sql_limit(),
        "swap_bytes": 0,
        "current_phase": args.phase,
        "current_phase_exit_code": 0,
        "panel_sealed_present": panel_sealed_present,
        "phases": phases_guards,
    }
    _write_json(export_dir / "guard_manifest.json", guard_export)

    required_jsons = [
        "panel_speed_and_ledger.json",
        "arm1a_xshg_baseline.json",
        "arm1b_xshg_fullday.json",
        "paired_delta_attribution.json",
        "causal_invariance_proof.json",
        "trial_ledger.json",
        "guard_manifest.json",
    ]
    if all((export_dir / fn).is_file() for fn in required_jsons):
        _seal_sha256sums(export_dir, required_jsons)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
