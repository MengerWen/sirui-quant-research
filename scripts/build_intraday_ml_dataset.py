#!/usr/bin/env python3
"""Preflight or build the frozen Open5m total127 dataset."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_SRC = REPO_ROOT / "因子/algobench/src"
if str(PACKAGE_SRC) not in sys.path:
    sys.path.insert(0, str(PACKAGE_SRC))

from algobench.ml.contracts import ContractError, load_contract_bundle
from algobench.ml.data import build_raw_development_dataset, preflight_source


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("preflight", "build"), required=True)
    parser.add_argument("--config", type=Path, default=REPO_ROOT / "因子/algobench/configs/intraday_ml_open5m_total127_v1.yaml")
    parser.add_argument("--config-dir", type=Path, default=REPO_ROOT / "因子/algobench/configs")
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--preflight-proposal", type=Path)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        bundle = load_contract_bundle(args.config_dir)
        source_root = args.source_root or Path(bundle.main["source"]["source_run_root"])
        registry_path = REPO_ROOT / bundle.main["source"]["registry_path"]
        evidence = preflight_source(source_root, registry_path)
        proposal_path = args.preflight_proposal or args.output_root / "PREFLIGHT_PROPOSAL.json"
        proposal_path.parent.mkdir(parents=True, exist_ok=True)
        proposal_path.write_text(json.dumps(evidence.proposal(), sort_keys=True, indent=2) + "\n", encoding="utf-8")
        if args.mode == "build":
            if args.preflight_proposal is None or not args.preflight_proposal.is_file():
                raise ContractError("dataset build requires an explicit preflight proposal parent")
            build_raw_development_dataset(evidence, args.output_root)
    except (ContractError, OSError, ValueError) as exc:
        print(f"intraday ML dataset {args.mode} failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
