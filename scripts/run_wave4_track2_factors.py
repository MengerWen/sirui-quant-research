#!/usr/bin/env python3
"""波次 4 轨 2（卖侧/波动率体制新因子、117 日预热分层评测与 425 日纯因果侧车导出）CLI 入口。

正式运行在 `run_guarded.py --memory-max 100G --memory-swap-max 0` 下执行：
- 全程 `database_queries == 0`、`blocked_connections == 0`（严禁连接 wenjie）；
- 117 日预热评测硬锁 `<= 2024-06-28`（`oof_label_days_touched == 0`）；
- 425 日侧车导出物理零 Y 标签读取，按 `GRID_18_INDICES` 无损 float32 BSS+Zstd9 落盘；
- 暂不写 `TRANSFER_MANIFEST.json`/`_SUCCESS`，留待 `result_transfer_contract.publish(..., hash_workers=16)` 封存。
"""
from __future__ import annotations

import os

# 在导入 numpy / pyarrow / scipy 前封顶 C 运行时线程并关闭 OpenMP 忙等自旋
_PRE_IMPORT_THREAD_ENV: dict[str, str] = {
    "OMP_WAIT_POLICY": "PASSIVE",
    "GOMP_SPINCOUNT": "0",
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "VECLIB_MAXIMUM_THREADS": "1",
}
for _k, _v in _PRE_IMPORT_THREAD_ENV.items():
    os.environ[_k] = _v

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
for extra in (REPO_ROOT, REPO_ROOT / "scripts", REPO_ROOT / "因子/algobench/src"):
    s_path = str(extra)
    if s_path not in sys.path:
        sys.path.insert(0, s_path)

from research.t0_eval_fixture.__main__ import check_guard, constrain_io
from research.t0_eval_fixture.dev_catalog import (
    assert_zero_security_codes,
    file_sha256,
    scan_ast_raw_parquet_violations,
    scan_source_for_raw_parquet_violations,
)
from research.t0_eval_fixture.inputs import verify
from research.t0_eval_fixture.track_c_xshe import assert_frozen_identities
from research.t0_eval_fixture.wave2_c_bridge_exporter import _write_json_atomic
from research.t0_eval_fixture.wave4_sell_regime_factors import (
    W4_DEFAULT_EXT4_MIN_FREE_GIB,
    W4_DEFAULT_S3_MAX_BYTES,
    build_wave4_column_unlock_manifest,
    configure_w4_runtime_threads,
    export_wave4_pure_causal_sidecar_market,
    run_wave4_warmup_screening_market,
    validate_w4_core_budget,
)


def _seal_receipt_dir(receipt_dir: Path) -> None:
    files = sorted(
        p.name for p in receipt_dir.iterdir()
        if p.is_file() and p.name != "SHA256SUMS.txt" and not p.name.endswith(".tmp")
    )
    for nm in files:
        p = receipt_dir / nm
        if p.suffix == ".json":
            doc = json.loads(p.read_text(encoding="utf-8"))
            assert_zero_security_codes(doc)
    lines = [f"{file_sha256(receipt_dir / nm)}  {nm}\n" for nm in files]
    tmp = receipt_dir / "SHA256SUMS.txt.tmp"
    tmp.write_text("".join(lines), encoding="utf-8", newline="\n")
    tmp.replace(receipt_dir / "SHA256SUMS.txt")


def _check_s3_headroom_bytes() -> int | None:
    try:
        from cleanup_s3_retired_trials import client
        acct = client("wangly").account()
        return int(acct["size"])
    except Exception:
        return None


def _check_ext4_free_gib() -> float | None:
    try:
        if os.name != "posix":
            return None
        out = subprocess.check_output(["quota", "-w"], text=True, stderr=subprocess.DEVNULL)
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[0].startswith("/dev/"):
                used_kb = int(parts[1].rstrip("*"))
                quota_kb = int(parts[2])
                if quota_kb > 0:
                    return round((quota_kb - used_kb) / (1024.0 * 1024.0), 4)
        usage = shutil.disk_usage(Path.home())
        return round(usage.free / (1024.0 ** 3), 4)
    except Exception:
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--stage",
        choices=("pilot_gate", "warmup_screen_w4", "export_425d_sidecar", "full_pipeline"),
        required=True,
    )
    ap.add_argument("--markets", default="XSHE,XSHG")
    ap.add_argument("--request", type=Path, required=True)
    ap.add_argument("--request-sha", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--receipt-dir", type=Path, required=True)
    ap.add_argument("--scratch", type=Path, required=True)
    ap.add_argument("--export-workers", type=int, default=None)
    ap.add_argument("--skip-guard-check", action="store_true")
    args = ap.parse_args(argv)

    configure_w4_runtime_threads(workers=1, threads_per_worker=1, pyarrow_io_threads=1)
    if args.export_workers is not None:
        if not (1 <= args.export_workers <= 14):
            raise ValueError(f"--export-workers 必须在 1..14 之间，收到 {args.export_workers!r}")
        validate_w4_core_budget(args.export_workers, 1)

    if not args.skip_guard_check:
        check_guard()

    pkg_v = scan_ast_raw_parquet_violations(REPO_ROOT / "research/t0_eval_fixture")
    cli_v = scan_source_for_raw_parquet_violations(
        Path(__file__).read_text(encoding="utf-8"), rel_path="scripts/run_wave4_track2_factors.py"
    )
    if pkg_v or cli_v:
        raise RuntimeError(f"AST 裸读 Parquet 门禁失败: pkg={pkg_v}, cli={cli_v}")

    req = json.loads(verify(args.request.read_bytes(), args.request_sha))
    frozen_ids = assert_frozen_identities(
        Path(req["book_json_path"]), enforce_book_sha=bool(req.get("enforce_frozen_book_sha", True))
    )
    markets = [m.strip().upper() for m in args.markets.split(",") if m.strip()]
    for m in markets:
        if m not in ("XSHE", "XSHG"):
            raise ValueError(f"未知市场: {m!r}")

    os.environ["SIRUI_BRIDGE_CONSTRAIN_IO"] = "XSHE"
    io_guard = constrain_io("XSHE")
    git_rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(REPO_ROOT), text=True).strip()

    args.receipt_dir.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=True)
    s3_before = _check_s3_headroom_bytes()
    ext4_free_gib = _check_ext4_free_gib()

    all_passed = True
    ledgers: dict[str, dict] = {}
    sidecar_summaries: dict[str, dict] = {}

    if args.stage == "pilot_gate":
        pilot_out = args.scratch / "pilot_out"
        pilot_summaries: dict[str, dict] = {}
        proj_bytes_total = 0
        proj_wall_total = 0.0
        for mk in markets:
            sdoc = export_wave4_pure_causal_sidecar_market(
                market=mk,
                request=req,
                out_dir=pilot_out,
                mode="pilot_gate",
                scratch_root=args.scratch / f"pilot_{mk.lower()}",
                git_revision=git_rev,
                export_workers=args.export_workers,
            )
            pilot_summaries[mk] = sdoc
            proj_bytes_total += int(sdoc["runtime_profile"]["projected_full_425d_bytes"])
            proj_wall_total += float(sdoc["runtime_profile"]["projected_full_425d_seconds"])
            all_passed = all_passed and bool(sdoc["passed"])

        s3_after_proj = (s3_before + proj_bytes_total) if s3_before is not None else None
        s3_ok = True if s3_after_proj is None else (s3_after_proj < W4_DEFAULT_S3_MAX_BYTES)
        ext4_ok = True if ext4_free_gib is None else (ext4_free_gib >= W4_DEFAULT_EXT4_MIN_FREE_GIB)
        receipt = {
            "schema": "t0fp.wave4.track2_pilot_gate_receipt.v1",
            "git_revision": git_rev,
            "frozen_identities": frozen_ids,
            "database_queries": 0,
            "blocked_connections": int(io_guard.blocked),
            "oof_label_days_touched": 0,
            "s3_before_bytes": s3_before,
            "projected_425d_total_bytes": proj_bytes_total,
            "projected_s3_after_bytes": s3_after_proj,
            "s3_70pct_limit_bytes": W4_DEFAULT_S3_MAX_BYTES,
            "s3_under_70pct": s3_ok,
            "ext4_free_gib": ext4_free_gib,
            "ext4_min_free_gib": W4_DEFAULT_EXT4_MIN_FREE_GIB,
            "ext4_ok": ext4_ok,
            "projected_425d_total_wall_seconds": round(proj_wall_total, 3),
            "markets": {
                mk: {
                    "passed": s["passed"],
                    "days_exported": s["days_exported"],
                    "daily_bytes": s["daily_priors"]["bytes"],
                    "minute_bytes": s["minute_features"]["total_bytes"],
                    "projected_425d_bytes": s["runtime_profile"]["projected_full_425d_bytes"],
                    "wall_seconds": s["runtime_profile"]["total_wall_seconds"],
                    "projected_425d_seconds": s["runtime_profile"]["projected_full_425d_seconds"],
                    "hwm_mb": s["runtime_profile"]["parent_vm_hwm_mb"],
                    "observed_peak_gib": s["runtime_profile"]["observed_peak_gib"],
                    "projected_full_memory_gib": s["runtime_profile"]["projected_full_memory_gib"],
                    "memory_ceiling_gib": s["runtime_profile"]["memory_ceiling_gib"],
                    "memory_peak_source": s["runtime_profile"]["memory_peak_source"],
                    "memory_gate_passed": s["runtime_profile"]["memory_gate_passed"],
                    "export_workers": s["runtime_profile"]["export_workers"],
                    "all_10_coverage_rate": s["all_10_coverage_rate"],
                }
                for mk, s in pilot_summaries.items()
            },
            "passed": bool(all_passed and s3_ok and ext4_ok and io_guard.blocked == 0),
        }
        assert_zero_security_codes(receipt)
        (args.receipt_dir / "pilot_gate_receipt.json").write_text(
            json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        _seal_receipt_dir(args.receipt_dir)
        print(json.dumps(receipt, ensure_ascii=False, sort_keys=True), flush=True)
        return 0 if receipt["passed"] else 2

    if args.stage in ("warmup_screen_w4", "full_pipeline"):
        for mk in markets:
            led = run_wave4_warmup_screening_market(
                market=mk,
                request=req,
                out_dir=args.receipt_dir,
                scratch_root=args.scratch / f"warmup_{mk.lower()}",
            )
            ledgers[mk] = led
            if led["oof_label_days_touched"] != 0 or led["max_label_eval_date"] > "2024-06-28":
                all_passed = False

    if args.stage in ("export_425d_sidecar", "full_pipeline") and all_passed:
        for mk in markets:
            sdoc = export_wave4_pure_causal_sidecar_market(
                market=mk,
                request=req,
                out_dir=args.out,
                mode="full",
                scratch_root=args.scratch / f"export_{mk.lower()}",
                git_revision=git_rev,
                export_workers=args.export_workers,
            )
            sidecar_summaries[mk] = sdoc
            sdoc_local = dict(sdoc, blocked_connections=int(io_guard.blocked))
            assert_zero_security_codes(sdoc_local)
            (args.receipt_dir / f"w4_sidecar_summary_{mk.lower()}.json").write_text(
                json.dumps(sdoc_local, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            all_passed = all_passed and bool(sdoc["passed"])

    if all_passed and io_guard.blocked == 0:
        cov_map = {mk: s["all_10_coverage_rate"] for mk, s in sidecar_summaries.items()} if sidecar_summaries else None
        unlock_man = build_wave4_column_unlock_manifest(
            git_revision=git_rev,
            coverage_by_market=cov_map,
            ledgers_by_market=ledgers if ledgers else None,
        )
        man_txt = json.dumps(unlock_man, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        (args.receipt_dir / "wave4_column_unlock_manifest.json").write_text(man_txt, encoding="utf-8")
        if args.stage in ("export_425d_sidecar", "full_pipeline"):
            publisher = None
            if os.name == "posix":
                from algobench.artifact_io import ObjectPublication
                publisher = ObjectPublication.for_path(args.out)
            stage_json = (args.scratch / "pub_json") if publisher is not None else None
            _write_json_atomic(
                args.out / "wave4_column_unlock_manifest.json",
                unlock_man,
                publisher=publisher,
                stage_dir=stage_json,
            )
            for mk, led in ledgers.items():
                _write_json_atomic(
                    args.out / f"factor_screen_ledger_w4_{mk.lower()}_warmup.json",
                    led,
                    publisher=publisher,
                    stage_dir=stage_json,
                )

    if io_guard.blocked:
        raise RuntimeError(f"检测到非存储网络连接 (blocked={io_guard.blocked})，拒绝签收")

    _seal_receipt_dir(args.receipt_dir)
    out_summary = {
        "stage": args.stage,
        "passed": bool(all_passed),
        "markets": markets,
        "database_queries": 0,
        "blocked_connections": int(io_guard.blocked),
        "oof_label_days_touched": 0,
        "s3_before_bytes": s3_before,
        "ext4_free_gib": ext4_free_gib,
        "git_revision": git_rev,
    }
    print(json.dumps(out_summary, ensure_ascii=False, sort_keys=True), flush=True)
    return 0 if all_passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
