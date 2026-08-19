#!/usr/bin/env python3
"""Freeze the automatically selected manifest-declared design."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.runner import freeze_design
from algobench.ml.stage_runtime import (
    Progress, add_common_stage_arguments, capability_path,
    configure_stage_runtime, load_virtual_stage_context,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_stage_arguments(parser)
    args = parser.parse_args()
    progress = None
    try:
        context = load_virtual_stage_context(args.stage_context, stage="freeze")
        configure_stage_runtime(args, stage="freeze")
        progress = Progress(context, total_units=1)
        payload = json.loads(
            capability_path(context, "design_freeze_payload").read_text(
                encoding="utf-8"
            )
        )
        review = json.loads(Path("/app/study/PREVIOUS_STEP_REVIEW.json").read_text(encoding="utf-8"))
        path = args.output_root / "DESIGN_FREEZE.json"
        freeze_design(payload, review, path)
        progress.update(status="complete", completed_units=1, last_completed_artifact=str(path))
        return 0
    except Exception as exc:
        if progress is not None:
            progress.update(status="failed", completed_units=0, error_code=type(exc).__name__)
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
