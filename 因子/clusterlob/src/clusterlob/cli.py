from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import load_config
from .events import audit_order_types, load_raw_day_slice
from .run import run_single_day, run_train_test


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="clusterlob")
    parser.add_argument("--config", default="configs/default.yaml")
    sub = parser.add_subparsers(dest="cmd", required=True)

    audit = sub.add_parser("audit-types", help="Audit ord_type and price=0 share for one code-date.")
    audit.add_argument("--code", required=True)
    audit.add_argument("--date", required=True)

    extract = sub.add_parser("single-day", help="Run one code-date ClusterLOB smoke pipeline.")
    extract.add_argument("--code", required=True)
    extract.add_argument("--date", required=True)
    extract.add_argument("--save", action="store_true")
    extract.add_argument("--require-sklearn", action="store_true", help="Fail fast if sklearn KMeans is unavailable.")

    experiment = sub.add_parser("mvp", help="Run configured train/test MVP pipeline.")
    experiment.add_argument("--save", action="store_true")
    experiment.add_argument("--require-sklearn", action="store_true", help="Fail fast if sklearn KMeans is unavailable.")
    experiment.add_argument("--extract-workers", type=int, default=None)
    experiment.add_argument("--compute-workers", type=int, default=None)

    args = parser.parse_args(argv)
    cfg = load_config(Path(args.config))

    if args.cmd == "audit-types":
        raw = load_raw_day_slice(cfg.snapshot_engine_root, args.date, [args.code])
        order, _, _ = raw.for_code(args.code)
        print(json.dumps(audit_order_types(order, args.date, args.code), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "single-day":
        result = run_single_day(cfg, code=args.code, date=args.date, save=args.save, require_sklearn=args.require_sklearn)
        fit = result["fit"]
        payload = {
            "quality": result["quality"],
            "order_type_audit": result["order_type_audit"],
            "centroid_hash": fit.centroid_hash if fit else None,
            "used_sklearn": fit.used_sklearn if fit else None,
            "cluster_names": result["cluster_names"],
            "report": str(result["report"]) if result["report"] else None,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0
    if args.cmd == "mvp":
        result = run_train_test(
            cfg,
            save=args.save,
            require_sklearn=args.require_sklearn,
            extract_workers=args.extract_workers,
            compute_workers=args.compute_workers,
        )
        fits = result["fits"]
        ref = result["reference_stock"]
        payload = {
            "reference_stock": ref,
            "centroid_hash": fits[ref].centroid_hash,
            "used_sklearn": fits[ref].used_sklearn,
            "cluster_names": result["cluster_names"],
            "cluster_health_rows": len(result["cluster_health"]),
            "train_corr_rows": len(result["train_correlation"]),
            "test_corr_rows": len(result["test_correlation"]),
            "synthetic_recovery_rows": len(result["synthetic_recovery"]["summary"]),
            "synthetic_recovery": result["synthetic_recovery"]["summary"].to_dict(orient="records")
            if len(result["synthetic_recovery"]["summary"])
            else [],
            "figures": result["figures"],
            "artifacts": {k: str(v) if v else None for k, v in result["artifacts"].items()},
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0
    raise AssertionError(args.cmd)


if __name__ == "__main__":
    raise SystemExit(main())
