#!/usr/bin/env python3
"""Evaluate sealed predictions after first authorized Final-label access."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.data import atomic_write_parquet
from algobench.ml.runner import evaluate_sealed_prediction_parquets
from algobench.ml.stage_runtime import (
    Progress, add_common_stage_arguments, capability_path,
    configure_stage_runtime, load_virtual_stage_context, parent_path,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_stage_arguments(parser)
    args = parser.parse_args()
    progress = None
    try:
        context = load_virtual_stage_context(args.stage_context, stage="final_evaluation")
        configure_stage_runtime(args, stage="final_evaluation")
        progress = Progress(context, total_units=1)
        freeze = json.loads(parent_path(context, "design_freeze").read_text(encoding="utf-8"))
        sealed = json.loads(parent_path(context, "sealed_prediction_manifest").read_text(encoding="utf-8"))
        access_review = json.loads(parent_path(context, "final_label_access_review").read_text(encoding="utf-8"))
        result = evaluate_sealed_prediction_parquets(
            freeze, sealed, access_review,
            prediction_root=capability_path(context, "sealed_predictions"),
            final_label_root=capability_path(context, "final_labels"),
            access_log=args.output_root / "final_access_log.jsonl",
        )
        joined = result.pop("joined_frame")
        joined_path = args.output_root / "evaluation_joined/FINAL_EVALUATION_JOINED.parquet"
        daily_path = args.output_root / "evaluation/FINAL_DAILY_RANKIC.parquet"
        atomic_write_parquet(joined, joined_path)
        records = [
            {"pipeline_id": pipeline, "date_index": index, "daily_rankic": value}
            for pipeline, values in result["daily_rankic"].items()
            for index, value in enumerate(values)
        ]
        import pandas as pd
        atomic_write_parquet(pd.DataFrame(records), daily_path)
        result.update({
            "joined_path": str(joined_path.resolve()), "joined_sha256": sha256_file(joined_path),
            "daily_path": str(daily_path.resolve()), "daily_sha256": sha256_file(daily_path),
            "evaluation_metric": "RankIC", "FINAL_EVALUATION_COUNT": 1,
            "BRIDGE_EXECUTED": False, "REFIT_SCOPE": "development_only",
        })
        result_path = args.output_root / "FINAL_EVALUATION_RESULT.json"
        atomic_write_json(result_path, result)
        progress.update(status="complete", completed_units=1, last_completed_artifact=str(result_path))
        return 0
    except Exception as exc:
        if progress is not None:
            progress.update(status="failed", completed_units=0, error_code=type(exc).__name__)
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
