#!/usr/bin/env python3
"""Run the Prompt-12 exact formal-input gate without creating a study."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle
from algobench.ml.formal_inputs import validate_prompt12_formal_inputs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--input-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise ContractError(f"canary output already exists: {args.output}")
    revision = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True,
    ).strip()
    status = subprocess.check_output(
        ["git", "status", "--porcelain=v1"], cwd=ROOT, text=True,
    ).strip()
    if revision != args.business_revision or status:
        raise ContractError("formal-input canary checkout revision/cleanliness differs")
    bundle = load_no_rf_contract_bundle(args.config_dir)
    dag = json.loads(
        (args.input_root / "DEVELOPMENT_DAG.json").read_text(encoding="utf-8")
    )
    dag_hash = dag.get("dag_logical_hash") if isinstance(dag, dict) else None
    if not isinstance(dag_hash, str):
        raise ContractError("formal-input DAG logical hash is absent")
    record = validate_prompt12_formal_inputs(
        args.input_root,
        expected_revision=revision,
        expected_no_rf_contract_hash=bundle.logical_hashes["no_rf_contract"],
        expected_selection_universe_hash=bundle.identity["selection_universe_hash"],
        expected_dag_hash=dag_hash,
        expected_required_families=bundle.required_families,
    )
    payload = {
        "schema_version": "intraday_ml_prompt12_server_preflight_canary_v1",
        "status": "pass",
        "business_revision": revision,
        **record,
        "DEVELOPMENT_STUDY_CREATED": False,
        "REAL_MODEL_FITS_EXECUTED": 0,
        "RF_FITS_EXECUTED": 0,
        "BRIDGE_AUTHORIZED": False,
        "FINAL_AUTHORIZED": False,
        "FORMAL_RESULTS_LINKS": "none",
        "READY_FOR_WORKTREE_CLEANUP": False,
        "server_checkout_clean": True,
    }
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
