#!/usr/bin/env python3
"""Render an auditable guarded launcher from a typed stage context."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_bytes
from algobench.ml.orchestration import STAGE_SPECS, load_stage_context, render_launcher


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=STAGE_SPECS, required=True)
    parser.add_argument("--stage-context", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    context = load_stage_context(args.stage_context, expected_stage=args.stage)
    text = render_launcher(context, context_path=args.stage_context)
    atomic_write_bytes(args.output, text.encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
