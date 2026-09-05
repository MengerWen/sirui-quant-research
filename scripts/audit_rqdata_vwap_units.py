#!/usr/bin/env python3
"""Audit cached RQData turnover/volume units before formal-label construction."""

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
    write_rqdata_vwap_audit,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit RQData total_turnover/volume against raw daily price ranges."
    )
    parser.add_argument(
        "--config",
        default=str(ALGOBENCH_ROOT / "configs" / "labels_d1_1030.yaml"),
    )
    parser.add_argument("--output-root")
    args = parser.parse_args(argv)
    cfg = load_formal_label_config(args.config, output_root=args.output_root)
    batch = load_rqdata_price_batch(cfg)
    path, report = write_rqdata_vwap_audit(cfg, batch)
    print(
        f"rqdata-vwap-audit passed={report['passed']} "
        f"eligible={report['eligible_rows']} valid={report['valid_vwap_rows']} "
        f"coverage={report['coverage']:.6f} out_of_range={report['out_of_price_range_rows']}"
    )
    print(f"price-batch={batch.fingerprint} anchor={batch.anchor_date.date().isoformat()}")
    print(f"report={path}")
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
