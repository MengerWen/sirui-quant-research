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

from algobench.ml.contracts import ContractError, canonical_json_bytes, logical_hash  # noqa: E402
from algobench.ml.open5m_330_candidates import (  # noqa: E402
    build_candidate_manifest,
)
from algobench.ml.open5m_330_contract import (  # noqa: E402
    DEFAULT_CONFIG_PATH,
    load_open5m_330_contract,
    monthly_expanding_folds,
    frozen_test_window,
)
from algobench.ml.open5m_330_ranking import (  # noqa: E402
    assert_lightgbm_supports_contract,
    lightgbm_version,
)
from algobench.ml.open5m_330_runtime import (  # noqa: E402
    backend_identity_string,
    build_runtime_config,
    cpu_snapshot,
    file_sha256,
)


def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--hot-root", type=Path, required=True)
    parser.add_argument("--labels-root", type=Path, required=True)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--topology", default="2x8")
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
    window = frozen_test_window(
        test_days, development_end=boundaries.development_end,
    )
    runtime = build_runtime_config(
        contract, args.topology,
        available_cpus=cpu_snapshot()["effective_cpus"] or 1,
        cache_budget_bytes=args.cache_budget_gib * 1024 ** 3,
    )
    feature_plan = read_json(args.inputs / "feature_mapping_330.json")
    if logical_hash(feature_plan) != input_manifest["feature_plan_hash"]:
        raise ContractError("feature mapping differs from the input manifest")
    label_hashes = {day.isoformat(): file_sha256(args.labels_root / f"date={day.isoformat()}.parquet") for day in days}
    return {
        "contract": contract,
        "manifest": manifest,
        "input_manifest": input_manifest,
        "feature_columns": [row["model_column"] for row in feature_plan["columns"]],
        "trading_days": days,
        "development_days": development_days,
        "test_days": test_days,
        "folds": folds,
        "test_window": window,
        "runtime": runtime,
        "identities": {
            "contract_hash": contract.contract_hash(),
            "input_hash": logical_hash({"factor_input_hash": input_manifest["input_hash"], "label_files": label_hashes}),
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


def work_unit_subset(
    manifest: Mapping[str, Any],
    limit: int | None,
    candidate_ids: Sequence[str] | None,
    group_ids: Sequence[str] | None = None,
    tree_limit: int | None = None,
) -> list[dict[str, Any]]:
    """Development work units: one method group crossed with one tree.

    A single-method unit trains one booster; a pair unit trains two and scores
    the spread between them.  ``limit`` counts units, so a slice never leaves
    half a pair behind.
    """

    by_method: dict[str, list[dict[str, Any]]] = {}
    for row in manifest["formal_candidates"]:
        by_method.setdefault(row["method_id"], []).append(row)

    keep_trees = (
        {row["tree_id"] for row in manifest["tree_candidates"][:tree_limit]}
        if tree_limit else None
    )
    units: list[dict[str, Any]] = []
    for group in manifest["method_groups"]:
        members = [by_method[name] for name in group["method_ids"]]
        for index, lead in enumerate(members[0]):
            candidates = [block[index] for block in members]
            tree_ids = {row["tree_id"] for row in candidates}
            if len(tree_ids) != 1:
                raise ContractError(
                    f"{group['group_id']} crossed trees inside one work unit"
                )
            if keep_trees is not None and lead["tree_id"] not in keep_trees:
                continue
            units.append({
                "task_id": f"{lead['tree_id']}__{group['group_id']}",
                "group_id": group["group_id"],
                "kind": group["kind"],
                "tree_id": lead["tree_id"],
                "candidates": candidates,
            })

    if group_ids:
        wanted = set(group_ids)
        units = [unit for unit in units if unit["group_id"] in wanted]
    if candidate_ids:
        wanted = set(candidate_ids)
        units = [
            unit for unit in units
            if wanted & {row["candidate_id"] for row in unit["candidates"]}
        ]
    if limit is not None:
        units = units[:limit]
    if not units:
        raise ContractError("the work unit subset is empty")
    return units
