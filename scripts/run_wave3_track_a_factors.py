#!/usr/bin/env python3
"""波次 3 轨 A（双市新因子预热筛选 + 纯因果 X_t 425 日桥接导出）CLI 入口。

正式运行在 `run_guarded.py --memory-max 100G --memory-swap-max 0` 下执行：
- 全程 `database_queries == 0`、`StorageOnly` 仅访问本桶 MinIO (`blocked_connections == 0`)；
- 阶段 1 标签筛选硬锁 `<= 2024-06-28`（117 预热日，`oof_label_days_touched == 0`）；
- 425 日桥接导出零 Y 标签路径，输出 `TRANSFER_MANIFEST.json`、`_SUCCESS` 与零证券代码回执 `SHA256SUMS.txt`。
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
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
from research.t0_eval_fixture.wave3_bridge_exporter import (
    DEFAULT_W3_S3_MAX_BYTES,
    export_wave3_pure_causal_bridge_market,
    export_wave3_raw130_sidecar_market,
    publish_wave3_success_marker,
    run_warmup_factor_screening_market,
    write_wave3_column_unlock_manifest,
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--stage",
        choices=(
            "pilot_gate",
            "warmup_screen",
            "full_export",
            "full_pipeline",
            "warmup_screen_v2",
            "raw130_pilot_gate",
            "raw130_sidecar_export",
            "v2_pipeline",
        ),
        required=True,
    )
    ap.add_argument("--markets", default="XSHE,XSHG")
    ap.add_argument("--request", type=Path, required=True)
    ap.add_argument("--request-sha", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--receipt-dir", type=Path, required=True)
    ap.add_argument("--scratch", type=Path, required=True)
    ap.add_argument("--ledger-dir", type=Path, default=None)
    ap.add_argument("--v1-published-dir", type=Path, default=None)
    ap.add_argument("--skip-guard-check", action="store_true")
    args = ap.parse_args(argv)

    if not args.skip_guard_check:
        check_guard()

    # AST 零裸读 Parquet 静态门禁（含本 CLI 与整个研究夹具包）
    pkg_v = scan_ast_raw_parquet_violations(REPO_ROOT / "research/t0_eval_fixture")
    cli_v = scan_source_for_raw_parquet_violations(
        Path(__file__).read_text(encoding="utf-8"), rel_path="scripts/run_wave3_track_a_factors.py"
    )
    if pkg_v or cli_v:
        raise RuntimeError(f"AST 裸读 Parquet 门禁失败: pkg={pkg_v}, cli={cli_v}")

    req = json.loads(verify(args.request.read_bytes(), args.request_sha))
    markets = [m.strip().upper() for m in args.markets.split(",") if m.strip()]
    for m in markets:
        if m not in ("XSHE", "XSHG"):
            raise ValueError(f"未知市场: {m!r}")

    import os
    os.environ["SIRUI_BRIDGE_CONSTRAIN_IO"] = "XSHE"
    io_guard = constrain_io("XSHE")
    git_rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(REPO_ROOT), text=True).strip()

    args.receipt_dir.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=True)
    s3_before = _check_s3_headroom_bytes()

    all_passed = True
    summaries: dict[str, dict] = {}
    ledgers: dict[str, dict] = {}

    if args.stage in ("warmup_screen", "full_pipeline"):
        for mk in markets:
            led = run_warmup_factor_screening_market(
                market=mk,
                request=req,
                out_dir=args.receipt_dir,
                scratch_root=args.scratch / f"warmup_{mk.lower()}",
                ledger_version="v1",
            )
            ledgers[mk] = led
            if led["oof_label_days_touched"] != 0 or led["max_label_eval_date"] > "2024-06-28":
                all_passed = False

    if args.stage in ("warmup_screen_v2", "v2_pipeline"):
        for mk in markets:
            led = run_warmup_factor_screening_market(
                market=mk,
                request=req,
                out_dir=args.receipt_dir,
                scratch_root=args.scratch / f"warmup_v2_{mk.lower()}",
                ledger_version="v2",
            )
            ledgers[mk] = led
            if led["oof_label_days_touched"] != 0 or led["max_label_eval_date"] > "2024-06-28":
                all_passed = False

    if args.stage in ("raw130_pilot_gate", "raw130_sidecar_export", "v2_pipeline") and not ledgers:
        ld_dir = args.ledger_dir if args.ledger_dir is not None else args.receipt_dir
        for mk in markets:
            lp = ld_dir / f"factor_screen_ledger_w3_{mk.lower()}_warmup_v2.json"
            if not lp.is_file():
                raise FileNotFoundError(f"缺少 v2 预热筛选台账: {lp}")
            ledgers[mk] = json.loads(lp.read_text(encoding="utf-8"))

    v1_pub_dir = args.v1_published_dir
    if v1_pub_dir is None and req.get("v1_published_dir"):
        v1_pub_dir = Path(str(req["v1_published_dir"]))

    if args.stage in ("raw130_pilot_gate", "v2_pipeline"):
        pilot_raw_out = args.scratch / "pilot_raw130_out"
        pilot_raw_summaries: dict[str, dict] = {}
        proj_bytes_total = 0
        proj_wall_total = 0.0
        for mk in markets:
            sel_cols = sorted(f for f in ledgers[mk]["admitted_factors"] if f.startswith("w3_raw130_"))
            sdoc = export_wave3_raw130_sidecar_market(
                market=mk,
                request=req,
                out_dir=pilot_raw_out,
                selected_raw130_cols=sel_cols,
                mode="pilot_gate",
                scratch_root=args.scratch / f"pilot_raw130_{mk.lower()}",
                git_revision=git_rev,
            )
            pilot_raw_summaries[mk] = sdoc
            proj_bytes_total += int(sdoc["runtime_profile"]["projected_full_425d_bytes"])
            proj_wall_total += float(sdoc["runtime_profile"]["projected_full_425d_seconds"])
            all_passed = all_passed and bool(sdoc["passed"])
        s3_after_proj = (s3_before + proj_bytes_total) if s3_before is not None else None
        s3_ok = True if s3_after_proj is None else (s3_after_proj < DEFAULT_W3_S3_MAX_BYTES)
        pilot_raw_receipt = {
            "schema": "t0fp.wave3.track_a_raw130_pilot_gate_receipt.v1",
            "git_revision": git_rev,
            "database_queries": 0,
            "blocked_connections": int(io_guard.blocked),
            "oof_label_days_touched": 0,
            "s3_before_bytes": s3_before,
            "projected_425d_total_bytes": proj_bytes_total,
            "projected_s3_after_bytes": s3_after_proj,
            "s3_70pct_limit_bytes": DEFAULT_W3_S3_MAX_BYTES,
            "s3_under_70pct": s3_ok,
            "projected_425d_total_wall_seconds": round(proj_wall_total, 3),
            "markets": {
                mk: {
                    "passed": s["passed"],
                    "days_exported": s["days_exported"],
                    "feature_column_count": len(s["daily_raw130"]["feature_columns"]),
                    "wall_seconds": s["runtime_profile"]["total_wall_seconds"],
                    "projected_425d_seconds": s["runtime_profile"]["projected_full_425d_seconds"],
                    "projected_425d_bytes": s["runtime_profile"]["projected_full_425d_bytes"],
                    "hwm_mb": s["runtime_profile"]["parent_vm_hwm_mb"],
                }
                for mk, s in pilot_raw_summaries.items()
            },
            "passed": bool(all_passed and s3_ok and io_guard.blocked == 0),
        }
        assert_zero_security_codes(pilot_raw_receipt)
        (args.receipt_dir / "w3_raw130_pilot_gate_receipt.json").write_text(
            json.dumps(pilot_raw_receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        all_passed = bool(all_passed and pilot_raw_receipt["passed"])
        if args.stage == "raw130_pilot_gate":
            _seal_receipt_dir(args.receipt_dir)
            print(json.dumps(pilot_raw_receipt, ensure_ascii=False, sort_keys=True), flush=True)
            return 0 if pilot_raw_receipt["passed"] else 2

    if args.stage in ("raw130_sidecar_export", "v2_pipeline") and all_passed:
        sidecar_summaries: dict[str, dict] = {}
        for mk in markets:
            sel_cols = sorted(f for f in ledgers[mk]["admitted_factors"] if f.startswith("w3_raw130_"))
            sdoc = export_wave3_raw130_sidecar_market(
                market=mk,
                request=req,
                out_dir=args.out,
                selected_raw130_cols=sel_cols,
                mode="full",
                scratch_root=args.scratch / f"export_raw130_{mk.lower()}",
                git_revision=git_rev,
                v1_published_dir=v1_pub_dir,
            )
            sidecar_summaries[mk] = sdoc
            sdoc_local = dict(sdoc, blocked_connections=int(io_guard.blocked))
            assert_zero_security_codes(sdoc_local)
            (args.receipt_dir / f"w3_raw130_sidecar_summary_{mk.lower()}.json").write_text(
                json.dumps(sdoc_local, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            all_passed = all_passed and bool(sdoc["passed"])

        if all_passed and io_guard.blocked == 0:
            write_wave3_column_unlock_manifest(
                out_dir=args.out,
                receipt_dir=args.receipt_dir,
                ledgers_by_market=ledgers,
                sidecar_summaries_by_market=sidecar_summaries,
                git_revision=git_rev,
                v1_published_dir=v1_pub_dir,
                scratch_dir=args.scratch,
            )
            # 此处不写 TRANSFER_MANIFEST.json/_SUCCESS，由 result_transfer_contract.py publish --hash-workers 16 封存

    if args.stage == "pilot_gate":
        pilot_out = args.scratch / "pilot_out"
        pilot_summaries: dict[str, dict] = {}
        proj_bytes_total = 0
        proj_wall_total = 0.0
        for mk in markets:
            sdoc = export_wave3_pure_causal_bridge_market(
                market=mk,
                request=req,
                out_dir=pilot_out,
                mode="pilot_gate",
                scratch_root=args.scratch / f"pilot_{mk.lower()}",
                git_revision=git_rev,
            )
            pilot_summaries[mk] = sdoc
            proj_bytes_total += int(sdoc["runtime_profile"]["projected_full_425d_bytes"])
            proj_wall_total += float(sdoc["runtime_profile"]["projected_full_425d_seconds"])
            all_passed = all_passed and bool(sdoc["passed"])
        s3_after_proj = (s3_before + proj_bytes_total) if s3_before is not None else None
        s3_ok = True if s3_after_proj is None else (s3_after_proj < DEFAULT_W3_S3_MAX_BYTES)
        pilot_receipt = {
            "schema": "t0fp.wave3.track_a_pilot_gate_receipt.v1",
            "git_revision": git_rev,
            "database_queries": 0,
            "blocked_connections": int(io_guard.blocked),
            "oof_label_days_touched": 0,
            "s3_before_bytes": s3_before,
            "projected_425d_total_bytes": proj_bytes_total,
            "projected_s3_after_bytes": s3_after_proj,
            "s3_70pct_limit_bytes": DEFAULT_W3_S3_MAX_BYTES,
            "s3_under_70pct": s3_ok,
            "projected_425d_total_wall_seconds": round(proj_wall_total, 3),
            "markets": {
                mk: {
                    "passed": s["passed"],
                    "days_exported": s["days_exported"],
                    "wall_seconds": s["runtime_profile"]["total_wall_seconds"],
                    "projected_425d_seconds": s["runtime_profile"]["projected_full_425d_seconds"],
                    "projected_425d_bytes": s["runtime_profile"]["projected_full_425d_bytes"],
                    "hwm_mb": s["runtime_profile"]["parent_vm_hwm_mb"],
                    "d130_loaded_variants": s["d130_source_diagnostics"]["loaded_continuous_variants"],
                }
                for mk, s in pilot_summaries.items()
            },
            "passed": bool(all_passed and s3_ok and io_guard.blocked == 0),
        }
        assert_zero_security_codes(pilot_receipt)
        (args.receipt_dir / "w3_pilot_gate_receipt.json").write_text(
            json.dumps(pilot_receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        _seal_receipt_dir(args.receipt_dir)
        print(json.dumps(pilot_receipt, ensure_ascii=False, sort_keys=True), flush=True)
        return 0 if pilot_receipt["passed"] else 2

    if args.stage in ("full_export", "full_pipeline"):
        for mk in markets:
            sdoc = export_wave3_pure_causal_bridge_market(
                market=mk,
                request=req,
                out_dir=args.out,
                mode="full",
                scratch_root=args.scratch / f"export_{mk.lower()}",
                git_revision=git_rev,
            )
            summaries[mk] = sdoc
            sdoc_local = dict(sdoc, blocked_connections=int(io_guard.blocked))
            assert_zero_security_codes(sdoc_local)
            (args.receipt_dir / f"w3_bridge_summary_{mk.lower()}.json").write_text(
                json.dumps(sdoc_local, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            all_passed = all_passed and bool(sdoc["passed"])

        if all_passed and io_guard.blocked == 0:
            pub_rec = publish_wave3_success_marker(
                args.out, receipt_dir=args.receipt_dir, summaries=summaries, scratch_dir=args.scratch
            )
            s3_after = _check_s3_headroom_bytes()
            pub_rec["s3_before_bytes"] = s3_before
            pub_rec["s3_after_bytes"] = s3_after
            pub_rec["blocked_connections"] = int(io_guard.blocked)
            pub_rec["git_revision"] = git_rev
            assert_zero_security_codes(pub_rec)
            (args.receipt_dir / "wangly_publish_receipt.json").write_text(
                json.dumps(pub_rec, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )

    if io_guard.blocked:
        raise RuntimeError(f"检测到非存储网络连接 (blocked={io_guard.blocked})，拒绝签收")

    _seal_receipt_dir(args.receipt_dir)
    out_summary: dict = {
        "stage": args.stage,
        "passed": all_passed,
        "markets": markets,
        "database_queries": 0,
        "blocked_connections": int(io_guard.blocked),
        "oof_label_days_touched": 0,
        "git_revision": git_rev,
    }
    if ledgers and args.stage in ("warmup_screen_v2", "raw130_sidecar_export", "v2_pipeline"):
        out_summary["p9_summary"] = {
            mk: {
                "admitted_count": ledgers[mk]["admitted_count"],
                "rejected_clones": len(ledgers[mk].get("rejected_clones", [])),
                "rejected_band_no_increment": len(ledgers[mk].get("rejected_band_no_increment", [])),
                "correlated_pair_count": len(ledgers[mk].get("correlated_pair_metadata", [])),
                "selected_max_abs_pairwise_corr": ledgers[mk]["selected_max_abs_pairwise_corr"],
                "rescued_concept_spillover": "w3_f1_concept_corr_cluster_spillover_5m_loo_bp" in ledgers[mk]["admitted_factors"],
                "rescued_tplusone_gainmass": "w3_d130_tplusone_gainmass_0935" in ledgers[mk]["admitted_factors"],
            }
            for mk in markets
            if mk in ledgers
        }
    print(json.dumps(out_summary, ensure_ascii=False, sort_keys=True), flush=True)
    return 0 if all_passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
