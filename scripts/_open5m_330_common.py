"""Shared loading helpers for the 330-factor study entry points.

Every runner resolves the same four identities — contract, input, candidate and
runtime — so a resumed stage can only reuse work that matches all four.
"""

from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "因子/algobench/src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "因子/algobench/src"))

from algobench.ml.contracts import ContractError, canonical_json_bytes  # noqa: E402
from algobench.ml.open5m_330_candidates import (  # noqa: E402
    build_candidate_manifest,
)
from algobench.ml.open5m_330_contract import (  # noqa: E402
    DEFAULT_CONFIG_PATH,
    load_open5m_330_contract,
    monthly_expanding_folds,
    monthly_test_refit_schedule,
)
from algobench.ml.open5m_330_ranking import (  # noqa: E402
    assert_lightgbm_supports_contract,
    lightgbm_version,
)
from algobench.ml.open5m_330_runtime import (  # noqa: E402
    backend_identity_string,
    build_runtime_config,
    cpu_snapshot,
)


def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--hot-root", type=Path, required=True)
    parser.add_argument("--labels-root", type=Path, required=True)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--topology", default="4x4")
    parser.add_argument("--cache-budget-gib", type=int, default=16)


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(f".{path.name}.tmp")
    staging.write_bytes(canonical_json_bytes(dict(payload)))
    staging.replace(path)


def trading_days(inputs: Path) -> list[date]:
    manifest = read_json(inputs / "input_manifest.json")
    return [date.fromisoformat(row["trade_date"]) for row in manifest["days"]]


def load_study(args: argparse.Namespace) -> dict[str, Any]:
    """Resolve the contract, manifest, folds and the four run identities."""

    contract = load_open5m_330_contract(args.config)
    assert_lightgbm_supports_contract(contract)
    manifest = build_candidate_manifest(contract)
    input_manifest = read_json(args.inputs / "input_manifest.json")
    if input_manifest["contract_hash"] != contract.contract_hash():
        raise ContractError(
            "the input manifest was built against a different contract"
        )
    days = [date.fromisoformat(row["trade_date"]) for row in input_manifest["days"]]
    boundaries = contract.dates
    development_days = [day for day in days if day <= boundaries.development_end]
    test_days = [day for day in days if day >= boundaries.test_start]
    folds = monthly_expanding_folds(
        development_days, initial_train_end=boundaries.initial_train_end,
    )
    months = monthly_test_refit_schedule(test_days)
    runtime = build_runtime_config(
        contract, args.topology,
        available_cpus=cpu_snapshot()["effective_cpus"] or 1,
        cache_budget_bytes=args.cache_budget_gib * 1024 ** 3,
    )
    feature_plan = read_json(args.inputs / "feature_mapping_330.json")
    return {
        "contract": contract,
        "manifest": manifest,
        "input_manifest": input_manifest,
        "feature_columns": [row["model_column"] for row in feature_plan["columns"]],
        "trading_days": days,
        "development_days": development_days,
        "test_days": test_days,
        "folds": folds,
        "test_months": months,
        "runtime": runtime,
        "identities": {
            "contract_hash": contract.contract_hash(),
            "input_hash": input_manifest["input_hash"],
            "candidate_hash": manifest["manifest_sha256"],
            "runtime_hash": json.dumps(runtime.payload(), sort_keys=True),
            "backend_identity": backend_identity_string(contract, lightgbm_version()),
            "lightgbm_version": lightgbm_version(),
        },
    }


def candidate_subset(
    manifest: Mapping[str, Any], limit: int | None, candidate_ids: Sequence[str] | None,
) -> list[dict[str, Any]]:
    """Canary and calibration runs take a named slice, never a silent one."""

    rows = list(manifest["formal_candidates"])
    if candidate_ids:
        wanted = set(candidate_ids)
        rows = [row for row in rows if row["candidate_id"] in wanted]
        if len(rows) != len(wanted):
            raise ContractError("some requested candidate ids are not in the manifest")
    if limit is not None:
        rows = rows[:limit]
    if not rows:
        raise ContractError("the candidate subset is empty")
    return rows
