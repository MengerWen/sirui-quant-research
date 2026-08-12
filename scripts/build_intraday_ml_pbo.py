#!/usr/bin/env python3
"""Build PBO from manifest-declared aligned Development Outer-OOF artifacts."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json
from algobench.ml.pbo import compute_pbo, cpcv_status
from algobench.ml.stage_runtime import Progress, add_common_stage_arguments, configure_stage_runtime, load_virtual_stage_context, parent_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_stage_arguments(parser)
    args = parser.parse_args()
    progress = None
    try:
        context = load_virtual_stage_context(args.stage_context, stage="pbo")
        configure_stage_runtime(args, stage="pbo")
        progress = Progress(context, total_units=1)
        matrix = np.load(parent_path(context, "pbo_daily_rankic_matrix"))
        order = json.loads(parent_path(context, "pbo_pipeline_order").read_text(encoding="utf-8"))
        result = {"pbo": compute_pbo(matrix, order), "cpcv": cpcv_status()}
        path = args.output_root / "PBO_RESULT.json"
        atomic_write_json(path, result)
        progress.update(status="complete", completed_units=1, last_completed_artifact=str(path))
        return 0
    except Exception as exc:
        if progress is not None:
            progress.update(status="failed", completed_units=0, error_code=type(exc).__name__)
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
