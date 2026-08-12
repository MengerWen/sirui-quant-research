#!/usr/bin/env python3
"""Validate all typed identities for an intraday ML stage launch."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.orchestration import STAGE_SPECS, verify_runtime_context


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=STAGE_SPECS, required=True)
    parser.add_argument("--stage-context", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(verify_runtime_context(args.stage_context, expected_stage=args.stage), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
