#!/usr/bin/env python3
"""Materialize a Freeze-authorized Bridge or Final label capability."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.restricted_labels import (  # noqa: E402
    materialize_restricted_label_capability,
    verify_restricted_label_capability,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=("bridge", "final"), required=True)
    parser.add_argument("--study-id", required=True)
    parser.add_argument("--freeze", type=Path, required=True)
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--capability-root", type=Path, required=True)
    parser.add_argument("--sealed-prediction-manifest", type=Path)
    args = parser.parse_args()
    try:
        materialize_restricted_label_capability(
            role=args.role,
            study_id=args.study_id,
            freeze_path=args.freeze,
            review_path=args.review,
            dataset_manifest_path=args.dataset_manifest,
            source_root=args.source_root,
            capability_root=args.capability_root,
            sealed_prediction_manifest_path=args.sealed_prediction_manifest,
        )
        verified = verify_restricted_label_capability(args.capability_root)
        print(json.dumps({
            "status": "pass",
            "role": args.role,
            "capability_root": str(args.capability_root.resolve()),
            "manifest_path": str(
                (args.capability_root / "CAPABILITY_MANIFEST.json").resolve()
            ),
            "logical_sha256": verified["logical_sha256"],
            "date_count": verified["date_count"],
            "opened_at_utc": verified["opened_at_utc"],
        }, sort_keys=True))
        return 0
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
