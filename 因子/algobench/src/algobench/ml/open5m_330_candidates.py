"""Immutable candidate manifest for the 330-factor Open5m LightGBM study.

The tree axes are covered by a deterministic constrained pairwise design, not
by an unconstrained Cartesian product: every legal single value and every legal
value pair appears at least once, while the untested higher-order interactions
that a full product would smuggle in stay out of the preregistered set.  The
emitted tree rows then cross completely with the 133 method rows.
"""

from __future__ import annotations

import hashlib
import itertools
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import yaml

from .contracts import ContractError, canonical_json_bytes, logical_hash
from .open5m_330_contract import (
    Open5m330Contract,
    TreeAxes,
    TreeConstraints,
    max_boost_round_for_learning_rate,
)


AXIS_ORDER = TreeAxes.AXIS_ORDER
INTEGER_AXES = frozenset({"num_leaves", "max_depth", "min_data_in_leaf", "max_bin"})
ROLE_GENERATED = "pairwise_generated"
ROLE_LEGACY_ANCHOR = "legacy_anchor"
ROLE_BASELINE = "naive_baseline"


def _axis_value(name: str, value: Any) -> Any:
    return int(value) if name in INTEGER_AXES else float(value)


def legal_value_pairs(
    axes: TreeAxes, constraints: TreeConstraints,
) -> tuple[tuple[str, str, Any, Any], ...]:
    """Every value pair a legal tree row is allowed to contain."""

    axis_map = axes.as_mapping()
    pairs: list[tuple[str, str, Any, Any]] = []
    for left, right in itertools.combinations(AXIS_ORDER, 2):
        for left_value, right_value in itertools.product(axis_map[left], axis_map[right]):
            if _pair_is_legal(constraints, left, left_value, right, right_value):
                pairs.append((left, right, left_value, right_value))
    return tuple(pairs)


def rejected_value_pairs(
    axes: TreeAxes, constraints: TreeConstraints,
) -> tuple[tuple[str, str, Any, Any], ...]:
    axis_map = axes.as_mapping()
    rejected: list[tuple[str, str, Any, Any]] = []
    for left, right in itertools.combinations(AXIS_ORDER, 2):
        for left_value, right_value in itertools.product(axis_map[left], axis_map[right]):
            if not _pair_is_legal(constraints, left, left_value, right, right_value):
                rejected.append((left, right, left_value, right_value))
    return tuple(rejected)


def _pair_is_legal(
    constraints: TreeConstraints,
    left: str, left_value: Any, right: str, right_value: Any,
) -> bool:
    row = {left: left_value, right: right_value}
    if {"num_leaves", "max_depth"} <= set(row):
        return constraints.is_legal(row)
    return True


def _partial_is_legal(constraints: TreeConstraints, row: Mapping[str, Any]) -> bool:
    if "num_leaves" in row and "max_depth" in row:
        return constraints.is_legal(row)
    return True


def generate_pairwise_rows(
    axes: TreeAxes, constraints: TreeConstraints,
) -> tuple[dict[str, Any], ...]:
    """Greedy in-parameter-order pairwise coverage with a fixed tie-break.

    The traversal order, the scoring function and the tie-break are all fixed,
    so the generator is a pure function of the axes and the constraints.
    """

    axis_map = axes.as_mapping()
    uncovered: set[tuple[str, str, Any, Any]] = set(
        legal_value_pairs(axes, constraints)
    )
    if not uncovered:
        raise ContractError("tree axes admit no legal value pair")
    index_of = {
        name: {value: position for position, value in enumerate(axis_map[name])}
        for name in AXIS_ORDER
    }
    rows: list[dict[str, Any]] = []
    while uncovered:
        row: dict[str, Any] = {}
        for name in AXIS_ORDER:
            best: tuple[int, int, int] | None = None
            chosen: Any = None
            for value in axis_map[name]:
                trial = dict(row)
                trial[name] = value
                if not _partial_is_legal(constraints, trial):
                    continue
                immediate = sum(
                    1 for fixed, fixed_value in row.items()
                    if _pair_key(fixed, fixed_value, name, value) in uncovered
                )
                remaining = sum(
                    1 for pair in uncovered
                    if (pair[0] == name and pair[2] == value)
                    or (pair[1] == name and pair[3] == value)
                )
                score = (immediate, remaining, -index_of[name][value])
                if best is None or score > best:
                    best = score
                    chosen = value
            if best is None:
                raise ContractError(
                    f"pairwise generation reached a dead end on {name}"
                )
            row[name] = chosen
        newly_covered = {
            _pair_key(left, row[left], right, row[right])
            for left, right in itertools.combinations(AXIS_ORDER, 2)
        } & uncovered
        if not newly_covered:
            raise ContractError("pairwise generation stalled without new coverage")
        uncovered -= newly_covered
        rows.append({name: _axis_value(name, row[name]) for name in AXIS_ORDER})
    return tuple(rows)


def _pair_key(
    left: str, left_value: Any, right: str, right_value: Any,
) -> tuple[str, str, Any, Any]:
    if AXIS_ORDER.index(left) < AXIS_ORDER.index(right):
        return (left, right, left_value, right_value)
    return (right, left, right_value, left_value)


def legacy_anchor_rows(contract: Open5m330Contract) -> tuple[dict[str, Any], ...]:
    """Load the 2026-08-19 L01-L16 structures without altering their values."""

    generation = contract.tree_generation
    repository_root = Path(__file__).resolve().parents[5]
    source = repository_root / generation.legacy_anchor_source
    if not source.is_file():
        raise ContractError(f"legacy anchor table is missing: {source}")
    payload = yaml.safe_load(source.read_text(encoding="utf-8"))
    families = [
        item for item in payload["families"]
        if item["family_slug"] == generation.legacy_anchor_family
    ]
    if len(families) != 1:
        raise ContractError(
            f"legacy anchor family is missing or duplicated: {generation.legacy_anchor_family}"
        )
    family = families[0]
    fixed = family["fixed_parameters"]
    if "max_bin" not in fixed:
        raise ContractError("legacy anchor table does not declare max_bin")
    rows: list[dict[str, Any]] = []
    for base in family["base_configs"]:
        row = {
            "learning_rate": float(base["learning_rate"]),
            "num_leaves": int(base["num_leaves"]),
            "max_depth": int(base["max_depth"]),
            "min_data_in_leaf": int(base["min_data_in_leaf"]),
            "max_bin": int(fixed["max_bin"]),
            "feature_fraction": float(base["feature_fraction"]),
            "bagging_fraction": float(base["bagging_fraction"]),
            "lambda_l1": float(base["lambda_l1"]),
            "lambda_l2": float(base["lambda_l2"]),
        }
        if not contract.tree_constraints.is_legal(row):
            raise ContractError(
                f"legacy anchor {base['id']} violates the depth constraint"
            )
        row["legacy_anchor_id"] = str(base["id"])
        rows.append(row)
    if len(rows) != generation.legacy_anchor_count:
        raise ContractError(
            f"legacy anchor count is {len(rows)}, expected {generation.legacy_anchor_count}"
        )
    return tuple(rows)


def _off_axis_fields(axes: TreeAxes, row: Mapping[str, Any]) -> tuple[str, ...]:
    axis_map = axes.as_mapping()
    off_axis = []
    for name in AXIS_ORDER:
        if row[name] not in axis_map[name]:
            off_axis.append(name)
    return tuple(off_axis)


def _tree_signature(row: Mapping[str, Any]) -> tuple[Any, ...]:
    effective = dict(row)
    if effective["max_depth"] >= effective["num_leaves"] - 1:
        effective["max_depth"] = -1
    return tuple(_axis_value(name, effective[name]) for name in AXIS_ORDER)


def build_tree_candidates(contract: Open5m330Contract) -> tuple[dict[str, Any], ...]:
    """Pairwise rows, the named anchors and the naive baseline, deduplicated."""

    axes = contract.tree_axes
    constraints = contract.tree_constraints
    generated = generate_pairwise_rows(axes, constraints)
    named: list[tuple[str, dict[str, Any]]] = []
    for anchor in legacy_anchor_rows(contract):
        named.append((ROLE_LEGACY_ANCHOR, dict(anchor)))
    baseline = {
        name: _axis_value(name, contract.tree_generation.naive_baseline[name])
        for name in AXIS_ORDER
    }
    if not constraints.is_legal(baseline):
        raise ContractError("the naive baseline violates the depth constraint")
    named.append((ROLE_BASELINE, baseline))
    for overrides in contract.tree_generation.regularization_probes:
        if set(overrides) - set(AXIS_ORDER):
            raise ContractError("regularization probe contains an unknown tree parameter")
        probe = {**baseline, **overrides}
        if not constraints.is_legal(probe):
            raise ContractError("regularization probe violates depth constraints")
        named.append(("regularization_probe", probe))

    ordered: list[dict[str, Any]] = []
    by_signature: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in generated:
        _register(ordered, by_signature, axes, constraints, contract, row, ROLE_GENERATED, None)
    for role, row in named:
        anchor_id = row.get("legacy_anchor_id")
        _register(ordered, by_signature, axes, constraints, contract, row, role, anchor_id)
    return tuple(ordered)


def _register(
    ordered: list[dict[str, Any]],
    by_signature: dict[tuple[Any, ...], dict[str, Any]],
    axes: TreeAxes,
    constraints: TreeConstraints,
    contract: Open5m330Contract,
    row: Mapping[str, Any],
    role: str,
    legacy_anchor_id: str | None,
) -> None:
    signature = _tree_signature(row)
    existing = by_signature.get(signature)
    if existing is not None:
        roles = list(existing["roles"])
        if role not in roles:
            roles.append(role)
        existing["roles"] = tuple(roles)
        if legacy_anchor_id and existing["legacy_anchor_id"] is None:
            existing["legacy_anchor_id"] = legacy_anchor_id
        return
    parameters = {name: _axis_value(name, row[name]) for name in AXIS_ORDER}
    candidate = dict(parameters)
    candidate["tree_id"] = "t330-" + logical_hash(parameters)[:16]
    candidate["roles"] = (role,)
    candidate["legacy_anchor_id"] = legacy_anchor_id
    candidate["off_axis_fields"] = _off_axis_fields(axes, parameters)
    candidate["bagging_freq"] = constraints.bagging_freq(parameters["bagging_fraction"])
    candidate["max_boost_round"] = max_boost_round_for_learning_rate(
        parameters["learning_rate"], contract.rounds,
    )
    by_signature[signature] = candidate
    ordered.append(candidate)


def build_formal_candidates(
    contract: Open5m330Contract,
    tree_candidates: Sequence[Mapping[str, Any]],
    method_candidates: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], ...]:
    """Complete cross product of tree rows and the 133 method rows."""

    if not tree_candidates or not method_candidates:
        raise ContractError("formal candidates need both tree and method rows")
    if len(method_candidates) != contract.methods.expected_method_count:
        raise ContractError("method rows differ from the frozen 133")
    query_bagging = contract.tree_constraints.ranker_query_level_bagging_required
    rows: list[dict[str, Any]] = []
    for tree in tree_candidates:
        for method in method_candidates:
            identity = {
                "study_id": contract.study_id,
                "method": {
                    key: method[key] for key in (
                        "method_id", "family", "target_id", "objective",
                        "objective_alpha", "side", "quantile", "date_weight_alpha",
                        "history_id", "history_mode", "history_half_life",
                        "history_window",
                    )
                },
                "tree": {name: tree[name] for name in AXIS_ORDER},
                "seed": contract.execution.seed,
                "device_type": contract.backend_identity.device_type,
            }
            row = dict(identity["method"])
            row.update({name: tree[name] for name in AXIS_ORDER})
            row.update({
                "candidate_id": "c330-" + logical_hash(identity)[:20],
                "tree_id": tree["tree_id"],
                "tree_roles": list(tree["roles"]),
                "bagging_freq": tree["bagging_freq"],
                "max_boost_round": tree["max_boost_round"],
                "bagging_by_query": bool(
                    query_bagging
                    and method["family"] == "ranking"
                    and float(tree["bagging_fraction"]) < 1.0
                ),
                "seed": contract.execution.seed,
                "device_type": contract.backend_identity.device_type,
            })
            rows.append(row)
    if len({row["candidate_id"] for row in rows}) != len(rows):
        raise ContractError("formal candidate ids collided")
    return tuple(rows)


def build_coverage_receipt(
    contract: Open5m330Contract,
    generated: Sequence[Mapping[str, Any]],
    tree_candidates: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    axes = contract.tree_axes
    constraints = contract.tree_constraints
    axis_map = axes.as_mapping()
    required = set(legal_value_pairs(axes, constraints))
    observed: set[tuple[str, str, Any, Any]] = set()
    for row in generated:
        for left, right in itertools.combinations(AXIS_ORDER, 2):
            observed.add(_pair_key(left, row[left], right, row[right]))
    single_complete = all(
        {row[name] for row in generated} == set(axis_map[name]) for name in AXIS_ORDER
    )
    rejected = rejected_value_pairs(axes, constraints)
    named_rows = len(legacy_anchor_rows(contract)) + 1 + len(contract.tree_generation.regularization_probes)
    return {
        "algorithm": contract.tree_generation.algorithm,
        "algorithm_version": contract.tree_generation.algorithm_version,
        "seed": contract.tree_generation.seed,
        "axis_order": list(AXIS_ORDER),
        "axis_values": {name: list(axis_map[name]) for name in AXIS_ORDER},
        "legal_pair_count": len(required),
        "covered_pair_count": len(required & observed),
        "uncovered_pairs": sorted(
            [list(item) for item in (required - observed)], key=repr
        ),
        "pair_coverage_complete": required <= observed,
        "single_value_coverage_complete": single_complete,
        "rejected_pair_count": len(rejected),
        "rejected_pairs": [list(item) for item in rejected],
        "rejection_reason": "num_leaves must not exceed 2 ** max_depth when max_depth > 0",
        "generated_row_count": len(generated),
        "added_named_row_count": named_rows,
        "deduplicated_row_count": len(generated) + named_rows - len(tree_candidates),
        "full_cartesian_product_row_count": _cartesian_size(axis_map),
        "full_cartesian_product_forbidden": (
            contract.tree_generation.full_cartesian_product_forbidden
        ),
    }


def _cartesian_size(axis_map: Mapping[str, Sequence[Any]]) -> int:
    total = 1
    for values in axis_map.values():
        total *= len(values)
    return total


def build_method_groups(contract: Open5m330Contract, methods) -> list[dict]:
    """Training groups: a lone method, or a Long-10/Short-10 pair.

    A joint strategy result needs both rankers scored on the same day at the
    same round, so the pair has to be one training unit.  Grouping does not
    change how many boosters are trained; it only decides which ones share a
    task so their paired portfolio can be formed at all.
    """

    joint = contract.selection.joint_results()
    paired_targets = {
        target for row in joint for target in row.joint_targets
    }
    groups: list[dict] = []
    singles = [row for row in methods if row["target_id"] not in paired_targets]
    for row in singles:
        groups.append({
            "group_id": row["method_id"],
            "kind": "single",
            "method_ids": [row["method_id"]],
            "target_ids": [row["target_id"]],
            "history_id": row["history_id"],
        })
    for result in joint:
        long_target, short_target = result.joint_targets
        by_history = {}
        for row in methods:
            if row["target_id"] in (long_target, short_target):
                by_history.setdefault(row["history_id"], {})[row["target_id"]] = row
        for history_id in sorted(by_history):
            members = by_history[history_id]
            if set(members) != {long_target, short_target}:
                raise ContractError(
                    f"{result.result_id}: history {history_id} has no complete "
                    f"{long_target}/{short_target} pair"
                )
            groups.append({
                "group_id": f"{result.result_id}-{history_id}",
                "kind": "pair",
                "result_id": result.result_id,
                "method_ids": [
                    members[long_target]["method_id"],
                    members[short_target]["method_id"],
                ],
                "target_ids": [long_target, short_target],
                "history_id": history_id,
            })
    return groups


def build_strategy_result_rows(contract: Open5m330Contract, methods) -> list[dict]:
    """Every selection lane that will produce one frozen result.

    A regression method appears twice, once per Sharpe it is judged on, so the
    two lanes can choose different trees and different rounds.  A Long-10 and
    its Short-10 partner appear once, together.
    """

    joint = {
        target for row in contract.selection.joint_results()
        for target in row.joint_targets
    }
    rows: list[dict] = []
    seen_joint: set[tuple[str, str]] = set()
    for method in methods:
        for result in contract.selection.results_for(method["target_id"]):
            if result.is_joint:
                key = (result.result_id, method["history_id"])
                if key in seen_joint:
                    continue
                seen_joint.add(key)
                members = sorted(
                    row["method_id"] for row in methods
                    if row["target_id"] in joint
                    and row["history_id"] == method["history_id"]
                )
                rows.append({
                    "strategy_result_id": (
                        f"{result.result_id}-{method['history_id']}"
                    ),
                    "result_id": result.result_id,
                    "portfolio_id": result.portfolio_id,
                    "sharpe_metric": result.sharpe_metric,
                    "is_joint": True,
                    "history_id": method["history_id"],
                    "method_ids": members,
                    "model_count": len(members),
                })
                continue
            rows.append({
                "strategy_result_id": f"{result.result_id}-{method['method_id']}",
                "result_id": result.result_id,
                "portfolio_id": result.portfolio_id,
                "sharpe_metric": result.sharpe_metric,
                "is_joint": False,
                "history_id": method["history_id"],
                "method_ids": [method["method_id"]],
                "model_count": 1,
            })
    identifiers = [row["strategy_result_id"] for row in rows]
    if len(set(identifiers)) != len(identifiers):
        raise ContractError("strategy result ids are not unique")
    return rows


def build_candidate_manifest(contract: Open5m330Contract) -> dict[str, Any]:
    """The four immutable manifest sections plus their closing counts."""

    methods = [dict(row) for row in contract.methods.method_candidates()]
    generated = generate_pairwise_rows(contract.tree_axes, contract.tree_constraints)
    trees = [_jsonable(row) for row in build_tree_candidates(contract)]
    formal = [_jsonable(row) for row in build_formal_candidates(contract, trees, methods)]
    receipt = build_coverage_receipt(contract, generated, trees)
    groups = build_method_groups(contract, methods)
    strategy_results = build_strategy_result_rows(contract, methods)
    folds = contract.dates.development_fold_count
    model_count = sum(row["model_count"] for row in strategy_results)
    counts = {
        "method_candidate_count": len(methods),
        "tree_candidate_count": len(trees),
        "formal_candidate_count": len(formal),
        "method_group_count": len(groups),
        "pair_group_count": sum(1 for row in groups if row["kind"] == "pair"),
        # One booster per formal candidate per fold, unchanged by grouping.
        "fold_fit_count": len(formal) * folds,
        "development_task_count": len(groups) * len(trees) * folds,
        "strategy_result_count": len(strategy_results),
        "final_refit_count": model_count,
        "test_prediction_task_count": len(strategy_results),
    }
    if counts["formal_candidate_count"] != counts["tree_candidate_count"] * 133:
        raise ContractError("formal candidate count is not tree rows times 133")
    manifest = {
        "schema_version": contract.schema_version,
        "study_id": contract.study_id,
        "contract_hash": contract.contract_hash(),
        "counts": counts,
        "method_candidates": methods,
        "method_groups": groups,
        "strategy_results": strategy_results,
        "tree_candidates": trees,
        "formal_candidates": formal,
        "coverage_receipt": receipt,
        "unapproved_defaults": [
            {"key": row.key, "value": row.value, "status": row.status, "source": row.source}
            for row in contract.unapproved_defaults
        ],
    }
    manifest["manifest_sha256"] = hashlib.sha256(
        canonical_json_bytes(manifest)
    ).hexdigest()
    return manifest


def _jsonable(row: Mapping[str, Any]) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for key, value in row.items():
        output[key] = list(value) if isinstance(value, tuple) else value
    return output


def manifest_bytes(manifest: Mapping[str, Any]) -> bytes:
    return canonical_json_bytes(manifest)


def write_candidate_manifest(
    contract: Open5m330Contract, destination: str | Path,
) -> dict[str, Any]:
    """Write the four manifest artifacts with their own SHA-256 receipts."""

    root = Path(destination)
    root.mkdir(parents=True, exist_ok=True)
    manifest = build_candidate_manifest(contract)
    sections = {
        "method_candidates.json": ("method_candidates",),
        "tree_candidate_manifest.json": ("tree_candidates",),
        "formal_candidate_manifest.json": ("formal_candidates",),
        "coverage_receipt.json": ("coverage_receipt",),
    }
    for filename, keys in sections.items():
        payload: dict[str, Any] = {
            "schema_version": manifest["schema_version"],
            "study_id": manifest["study_id"],
            "contract_hash": manifest["contract_hash"],
            "counts": manifest["counts"],
        }
        for key in keys:
            payload[key] = manifest[key]
        body = canonical_json_bytes(payload)
        payload["sha256"] = hashlib.sha256(body).hexdigest()
        _atomic_write(root / filename, canonical_json_bytes(payload))
    _atomic_write(root / "candidate_manifest.json", manifest_bytes(manifest))
    return manifest


def _atomic_write(path: Path, payload: bytes) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_bytes(payload)
    temporary.replace(path)
