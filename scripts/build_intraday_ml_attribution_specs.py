#!/usr/bin/env python3
"""Resolve frozen Outer-OOF selections into attribution unit specs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json
from algobench.ml.contracts import load_no_rf_contract_bundle
from algobench.ml.selection import build_attribution_unit_specs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--nested-folds", type=Path, required=True)
    parser.add_argument("--inner-selection", type=Path, action="append", required=True)
    parser.add_argument("--correlation-clusters", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        bundle = load_no_rf_contract_bundle(args.config_dir)
        dataset = json.loads(args.dataset_manifest.read_text(encoding="utf-8"))
        folds = json.loads(args.nested_folds.read_text(encoding="utf-8"))
        selections = [json.loads(path.read_text(encoding="utf-8")) for path in args.inner_selection]
        cluster_payload = json.loads(args.correlation_clusters.read_text(encoding="utf-8"))
        clusters = cluster_payload.get("folds", cluster_payload)
        specs = build_attribution_unit_specs(
            folds, selections, bundle.candidates,
            feature_hash=dataset["feature_inventory_logical_hash"],
            feature_names=dataset["feature_ids"], feature_metadata=dataset["feature_metadata"],
            correlation_clusters=clusters,
            family_priority=bundle.required_families,
            no_rf_contract=bundle.no_rf,
        )
        atomic_write_json(args.output, specs)
        return 0
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
