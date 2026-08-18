#!/usr/bin/env python3
"""Preflight or build the frozen Open5m total127 dataset."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_SRC = REPO_ROOT / "因子/algobench/src"
if str(PACKAGE_SRC) not in sys.path:
    sys.path.insert(0, str(PACKAGE_SRC))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle
from algobench.ml.data import preflight_source
from algobench.ml.frozen_dataset import adopt_admitted_frozen_dataset
from algobench.ml.stage_runtime import (
    Progress,
    add_common_stage_arguments,
    capability_path,
    configure_runtime_compute,
    load_virtual_stage_context,
    parent_path,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("preflight", "build"), required=True)
    add_common_stage_arguments(parser)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    stage = "source_preflight" if args.mode == "preflight" else "dataset_build"
    progress = None
    try:
        context = load_virtual_stage_context(args.stage_context, stage=stage)
        progress = Progress(context, total_units=1)
        bundle = load_no_rf_contract_bundle(args.config.parent)
        configure_runtime_compute(bundle.stages, stage=stage, output_root=args.output_root)
        source_root = capability_path(context, "source_root")
        registry_path = REPO_ROOT / bundle.main["source"]["registry_path"]
        evidence = preflight_source(source_root, registry_path)
        proposal_path = args.output_root / "PREFLIGHT_PROPOSAL.json"
        proposal_path.parent.mkdir(parents=True, exist_ok=True)
        proposal_path.write_text(json.dumps(evidence.proposal(), sort_keys=True, indent=2) + "\n", encoding="utf-8")
        if args.mode == "build":
            declared_proposal = parent_path(context, "source_preflight_proposal")
            if json.loads(declared_proposal.read_text(encoding="utf-8")) != evidence.proposal():
                raise ContractError("declared preflight proposal differs from fresh source evidence")
            frozen_root = capability_path(context, "frozen_development_dataset")
            admission_path = Path(os.environ.get(
                "ALGOBENCH_ML_PERFORMANCE_ADMISSION", "",
            ))
            manifest_path = args.output_root / "dataset/MANIFEST.json"
            adoption = adopt_admitted_frozen_dataset(
                frozen_root, admission_path, manifest_path,
            )
            atomic_write_json(args.output_root / "DATASET_BUILD_RESULT.json", {
                "schema_version": "intraday_ml_dataset_build_result_v1",
                "status": "complete",
                "stage": "dataset_build",
                "dataset_manifest_path": str(manifest_path.resolve()),
                "dataset_manifest_sha256": sha256_file(manifest_path),
                "source_preflight_proposal_sha256": sha256_file(declared_proposal),
                "business_revision": context["expected_revision"],
                "dataset_storage_mode": (
                    "hash_verified_frozen_full_real_dataset_adoption"
                ),
                "feature_and_label_payload_rebuilt": adoption[
                    "feature_and_label_payload_rebuilt"
                ],
                "random_forest_artifact_count": 0,
                "restricted_label_roles_opened": [],
            })
        progress.update(status="complete", completed_units=1, last_completed_artifact=str(proposal_path))
    except (ContractError, OSError, ValueError) as exc:
        if progress is not None:
            progress.update(status="failed", completed_units=0, error_code=type(exc).__name__)
        print(f"intraday ML dataset {args.mode} failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
