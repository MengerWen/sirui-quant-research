#!/usr/bin/env python3
"""Generate all frozen Final predictions without Final-label capability."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.final_pipeline import fit_bridge_and_generate_final_predictions
from algobench.ml.contracts import load_no_rf_contract_bundle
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
        context = load_virtual_stage_context(args.stage_context, stage="final_prediction")
        configure_stage_runtime(args, stage="final_prediction")
        bundle = load_no_rf_contract_bundle(args.config.parent)
        runtime = bundle.stages["runtime_compute"]
        pspline = bundle.numerical["numerical_contract"]["pspline_chunked_gram"]
        progress = Progress(context, total_units=1)
        freeze = json.loads(parent_path(context, "design_freeze").read_text(encoding="utf-8"))
        bridge_review = json.loads(parent_path(context, "bridge_access_review").read_text(encoding="utf-8"))
        result = fit_bridge_and_generate_final_predictions(
            freeze, bridge_review, parent_path(context, "dataset_manifest"),
            development_feature_root=capability_path(context, "development_features"),
            development_label_root=capability_path(context, "development_labels"),
            bridge_feature_root=capability_path(context, "bridge_features"),
            bridge_label_root=capability_path(context, "bridge_labels"),
            final_feature_root=capability_path(context, "final_features"),
            output_root=args.output_root,
            ae_device=runtime["gpu"]["device"],
            pspline_gram_row_block_size=int(pspline["row_block_size"]),
        )
        progress.update(
            status="complete", completed_units=1,
            last_completed_artifact=result["sealed_prediction_manifest_path"],
        )
        return 0
    except Exception as exc:
        if progress is not None:
            progress.update(status="failed", completed_units=0, error_code=type(exc).__name__)
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
