#!/usr/bin/env python3
"""Build resumable daily shards for the nine PLAN §7 formal labels."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_ROOT = REPO_ROOT / "因子" / "algobench"
SRC = ALGOBENCH_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_label_pipeline import (  # noqa: E402
    load_formal_label_config,
    load_rqdata_price_batch,
    read_rqdata_vwap_audit,
    run_formal_label_build,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build D1-10:30 close to D2/D3/D4 open/close/VWAP labels."
    )
    parser.add_argument("--start", default="2020-01-01")
    parser.add_argument("--end", default="2026-07-01")
    parser.add_argument(
        "--config",
        default=str(ALGOBENCH_ROOT / "configs" / "labels_d1_1030.yaml"),
    )
    parser.add_argument("--output-root")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--extract-workers", type=int, default=4)
    parser.add_argument("--compute-workers", type=int, default=8)
    parser.add_argument("--parser-threads", type=int, default=8)
    parser.add_argument(
        "--stock-day-progress",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    args = parser.parse_args(argv)

    cfg = load_formal_label_config(args.config, output_root=args.output_root)
    batch = load_rqdata_price_batch(cfg)
    audit = (
        read_rqdata_vwap_audit(cfg.output_root)
        if cfg.vwap_source == "rqdata"
        else None
    )
    result = run_formal_label_build(
        price_batch=batch,
        output_root=cfg.output_root,
        start=args.start,
        end=args.end,
        vwap_source=cfg.vwap_source,
        config_hash=cfg.config_hash,
        audit_report=audit,
        force=args.force,
        extract_workers=args.extract_workers,
        compute_workers=args.compute_workers,
        parser_threads_per_stream=args.parser_threads,
        emit_stock_day_progress=args.stock_day_progress,
    )
    print(
        f"formal9 dates={len(result.dates)} processed={len(result.processed_dates)} "
        f"skipped={len(result.skipped_dates)} scheduler_dates={len(result.scheduler_dates)}"
    )
    print(
        f"vwap_source={cfg.vwap_source} price_batch={batch.fingerprint} "
        f"anchor={batch.anchor_date.date().isoformat()} config_hash={cfg.config_hash}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
