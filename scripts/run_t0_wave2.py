"""波次 2 双底座零 SQL 融合与正交机制阶梯 CLI 入口。

提供四类子命令：
- validate-contracts：静态核验冻结文件 SHA-256、AST 零裸读 Parquet、波次 2 规格卡与跨机桥接契约；
- benchmark-warmup-0oof：仅在前 <=117 个预热开发日（<=2024-06-28，0 个 OOF 日、零试验消耗）验证全链路速度与 Beta 对冲守恒；
- benchmark-wave2：2 期限全量速度门外推与内存预算门禁（0 试验消耗）；
- eval-wave2：全 6 期限正式主检验 Arm W0 vs W1（TrialLedger 默认读取 spec.inherited_trial_count 6->7）+ 五阶正交消融 + 308 维逐日净收益序列 + SHA256SUMS 落盘。
"""
from __future__ import annotations

import os

# 在导入 numpy / scipy / sklearn 前默认封顶单线程 BLAS/OpenMP，防止月折级并发下 16 核自旋锁争用
for _env_var in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
):
    os.environ.setdefault(_env_var, "1")

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
for p in (str(REPO_ROOT), str(REPO_ROOT / "scripts"), str(REPO_ROOT / "因子" / "algobench" / "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

from research.t0_eval_fixture.dev_catalog import DEV_MAX_DATE, DevSealedCatalog, assert_zero_security_codes
from research.t0_track_b.panel_v2_schema import HORIZON_NAMES_V2
from research.t0_wave2.dual_base_synthesis_v1 import (
    TrackCBridgeReader,
    run_wave2_eval,
    run_wave2_warmup_0oof_benchmark,
    verify_wave2_frozen_contracts,
)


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


def _parse_horizons(raw: str | None) -> tuple[str, ...] | None:
    if raw is None or not raw.strip():
        return None
    hs = tuple(x.strip() for x in raw.split(",") if x.strip())
    bad = [h for h in hs if h not in HORIZON_NAMES_V2]
    if bad:
        raise ValueError(f"非法期限 {bad}，合法列表为 {HORIZON_NAMES_V2}")
    return hs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def _add_common(sp: argparse.ArgumentParser, *, require_work_dir: bool, require_bridge_root: bool) -> None:
        sp.add_argument("--spec-path", type=Path, required=True, help="波次 2 规格卡 JSON 路径")
        sp.add_argument("--bridge-contract", type=Path, required=True, help="跨机桥接契约 JSON 路径")
        sp.add_argument("--book-json", type=Path, required=True, help="冻结 Stage0 book.json 路径")
        sp.add_argument("--bridge-root", type=Path, required=require_bridge_root, default=None, help="轨道 C 跨机桥接目录")
        sp.add_argument("--panel-root", type=Path, default=None, help="可选本地面板目录（未指定时在 wenjie 读取 S3 封存）")
        sp.add_argument("--work-dir", type=Path, required=require_work_dir, default=None, help="回执输出目录")

    p_val = sub.add_parser("validate-contracts", help="静态核验冻结哈希、AST 零裸读、规格卡与桥接契约")
    _add_common(p_val, require_work_dir=False, require_bridge_root=False)

    p_warm = sub.add_parser("benchmark-warmup-0oof", help="仅在前<=117预热日(<=2024-06-28, 0 OOF日)跑全链路速度与配平守恒基准")
    _add_common(p_warm, require_work_dir=True, require_bridge_root=True)
    p_warm.add_argument("--horizons", type=str, default="5m", help="逗号分隔测试期限，默认 5m")
    p_warm.add_argument("--max-horizon-workers", type=int, default=1)
    p_warm.add_argument("--n-fold-workers", type=int, default=8, help="单持有期内月折并发线程数，默认 8")

    p_bench = sub.add_parser("benchmark-wave2", help="波次 2 双期限全量速度门外推（零试验消耗）")
    _add_common(p_bench, require_work_dir=True, require_bridge_root=True)
    p_bench.add_argument("--horizons", type=str, default="3m,5m", help="逗号分隔测速期限，默认 3m,5m")
    p_bench.add_argument("--max-horizon-workers", type=int, default=1)
    p_bench.add_argument("--n-fold-workers", type=int, default=8, help="单持有期内月折并发线程数，默认 8")

    p_eval = sub.add_parser("eval-wave2", help="波次 2 全 6 期限正式主检验 Arm W0 vs W1 + 正交消融 + TrialLedger (默认取 spec 6->7)")
    _add_common(p_eval, require_work_dir=True, require_bridge_root=True)
    p_eval.add_argument("--horizons", type=str, default=None, help="可选逗号分隔期限子集；默认全 6 期限")
    p_eval.add_argument("--max-horizon-workers", type=int, default=1)
    p_eval.add_argument("--n-fold-workers", type=int, default=8, help="单持有期内月折并发线程数，默认 8")
    p_eval.add_argument(
        "--initial-inherited-trials",
        type=int,
        default=None,
        help="可选覆盖历史继承试验数；默认 None 自动读取 spec.inherited_trial_count（深市波次 2 为 6 -> 7）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cli_path = Path(__file__).resolve()

    if args.command == "validate-contracts":
        _, _, summary = verify_wave2_frozen_contracts(
            args.spec_path,
            args.bridge_contract,
            args.book_json,
            extra_ast_scan_paths=(cli_path,),
        )
        bridge_probe: dict[str, object] | None = None
        if args.bridge_root is not None:
            cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
            reader = TrackCBridgeReader(args.bridge_root, catalog=cat)
            dp_idx = reader.load_daily_priors()
            mf_dir = args.bridge_root / "minute_features"
            mf_files = sorted(mf_dir.glob("*.parquet")) if mf_dir.is_dir() else []
            if mf_files:
                reader.load_minute_features_day(mf_files[0].stem)
                if len(mf_files) > 1:
                    reader.load_minute_features_day(mf_files[-1].stem)
            bridge_probe = {
                "daily_priors_rows": dp_idx.total_rows,
                "daily_priors_unique_days": dp_idx.unique_days,
                "minute_features_day_files": len(mf_files),
            }
        payload = {
            "schema": "t0fp.wave2.contracts_validation_receipt.v1",
            "database_queries": 0,
            "contracts": summary,
            "bridge_probe": bridge_probe,
            "status": "ok",
        }
        assert_zero_security_codes(payload)
        if args.work_dir is not None:
            args.work_dir.mkdir(parents=True, exist_ok=True)
            (args.work_dir / "contracts_validation_receipt.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            write_sha256sums_and_audit_zero_codes(args.work_dir)
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True), flush=True)
        return 0

    if args.command == "benchmark-warmup-0oof":
        hs = _parse_horizons(args.horizons) or ("5m",)
        res = run_wave2_warmup_0oof_benchmark(
            spec_path=args.spec_path,
            bridge_contract_path=args.bridge_contract,
            book_json_path=args.book_json,
            bridge_root=args.bridge_root,
            out_dir=args.work_dir,
            panel_root=args.panel_root,
            horizons_subset=hs,
            max_horizon_workers=args.max_horizon_workers,
            n_fold_workers=args.n_fold_workers,
        )
        write_sha256sums_and_audit_zero_codes(args.work_dir)
        print(json.dumps({
            "command": "benchmark-warmup-0oof",
            "status": "ok",
            "warmup_days": res["warmup_days"],
            "oof_days_touched": res["oof_days_touched"],
            "trial_budget_consumed": res["trial_budget_consumed"],
            "total_wall_s": res["total_wall_s"],
            "projected_425d_6h_wall_s": res["projected_425d_6h_wall_s"],
        }, ensure_ascii=False), flush=True)
        return 0

    if args.command == "benchmark-wave2":
        hs = _parse_horizons(args.horizons) or ("3m", "5m")
        gate = run_wave2_eval(
            spec_path=args.spec_path,
            bridge_contract_path=args.bridge_contract,
            book_json_path=args.book_json,
            bridge_root=args.bridge_root,
            out_dir=args.work_dir,
            panel_root=args.panel_root,
            max_horizon_workers=args.max_horizon_workers,
            n_fold_workers=args.n_fold_workers,
            horizons_subset=hs,
            benchmark_only=True,
            extra_ast_scan_paths=(cli_path,),
        )
        write_sha256sums_and_audit_zero_codes(args.work_dir)
        print(json.dumps(gate, ensure_ascii=False), flush=True)
        if not gate["passed"]:
            raise RuntimeError(
                f"波次 2 速度/内存门未通过: proj_6h={gate['projected_6h_wall_s']:.1f}s, rss={gate['peak_rss_gib']:.2f}GiB"
            )
        return 0

    if args.command == "eval-wave2":
        hs = _parse_horizons(args.horizons)
        rep = run_wave2_eval(
            spec_path=args.spec_path,
            bridge_contract_path=args.bridge_contract,
            book_json_path=args.book_json,
            bridge_root=args.bridge_root,
            out_dir=args.work_dir,
            panel_root=args.panel_root,
            max_horizon_workers=args.max_horizon_workers,
            n_fold_workers=args.n_fold_workers,
            horizons_subset=hs,
            benchmark_only=False,
            initial_inherited_trials=args.initial_inherited_trials,
            extra_ast_scan_paths=(cli_path,),
        )
        sums = write_sha256sums_and_audit_zero_codes(args.work_dir)
        print(json.dumps({
            "command": "eval-wave2",
            "status": "ok",
            "oof_days": rep["oof_days"],
            "trial_count_before": rep["trial_count_before"],
            "trial_count_after": rep["trial_count_after"],
            "wall_s": rep["wall_s"],
            "sha256sums": str(sums),
        }, ensure_ascii=False), flush=True)
        return 0

    raise ValueError(f"未知子命令: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
