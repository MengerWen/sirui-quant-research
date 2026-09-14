#!/usr/bin/env python3
"""Inventory or explicitly clean unreferenced F40 matching cache pairs."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.formal_f40_cache import (
    execute_matching_cache_cleanup,
    plan_matching_cache_cleanup,
)
from algobench.ml.artifacts import atomic_write_json


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-root", type=Path, action="append", required=True)
    parser.add_argument("--reference-root", type=Path, action="append", default=[])
    parser.add_argument("--max-age-days", type=float)
    parser.add_argument("--max-total-bytes", type=int)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    if args.max_age_days is None and args.max_total_bytes is None:
        parser.error("one retention limit is required")
    plan = plan_matching_cache_cleanup(
        args.cache_root, reference_roots=args.reference_root,
        max_age_days=args.max_age_days, max_total_bytes=args.max_total_bytes,
    )
    atomic_write_json(args.inventory, plan)
    result = {"mode": "inventory", "plan": str(args.inventory.resolve())}
    if args.execute:
        result = {
            "mode": "execute", "plan": str(args.inventory.resolve()),
            **execute_matching_cache_cleanup(plan, reference_roots=args.reference_root),
        }
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
