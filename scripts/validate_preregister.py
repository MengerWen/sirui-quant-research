#!/usr/bin/env python3
"""Validate the frozen PLAN factor preregistration without accessing live data."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
from typing import Any, Mapping, Sequence

import yaml


EXPECTED_LAYER_DIRS = {
    "layer1": "第一层*单订单生命周期",
    "layer2": "第二层*撤单重挂配对",
    "layer3": "第三层_主动成交与流动性获取",
    "layer4": "第四层*订单链与motif",
    "layer5": "第五层*盘口事件响应",
    "layer6": "第六层_非随机校准与闭环",
    "ctrl": "对照_ctrl",
}
ALLOWED_DEPENDENCIES = {
    "lifecycle",
    "prestate",
    "pairing",
    "fifo_queue",
    "chain",
    "market_impact",
    "hist_baseline",
}
ALLOWED_STATUSES = {
    "preregistered",
    "blocked",
    "running",
    "retained",
    "rejected",
    "unsupported",
}
FORMAL_AGGREGATIONS = {"count", "qty", "amount"}
EXPECTED_PERIODS = {
    "train_period": {"start": "2020-01-02", "end": "2022-12-31"},
    "validation_period": {"start": "2023-01-01", "end": "2024-12-31"},
    "holdout_period": {"start": "2025-01-01", "end": "2026-07-01"},
}
EXPECTED_DATA_COVERAGE = {
    "measured_start": "2020-01-02",
    "measured_end": "2026-07-10",
    "trading_days": 1579,
    "market_composition": {
        "szse": {"trading_days": 1579, "present": True},
        "sse": {"trading_days": 1579, "present": True},
    },
    "tables": ["order", "trade", "cancel"],
    "ingest_manifest_units": 9474,
    "ingest_status": "all_loaded",
    "ingest_failures": 0,
    "evidence_sources": ["ingest_manifest", "SHOW PARTITIONS"],
    "evidence_kind": "server_measured",
    "research_use": {
        "market": "mkt_szse",
        "universe_filter": "explicit_szse_code_filter_required",
        "research_start": "2020-01-02",
        "research_end": "2026-07-01",
    },
}
EXPECTED_REFERENCE_DATA_PROVENANCE = {
    "primary_provider": "DorisL1",
    "fallback_provider": "RQData",
    "cache_root": "anchors/raw/reference/",
    "access_stage": "reference_data_fetch_only",
    "l1_access_policy": "select_only",
    "l2_gateway": "lv2_snapshot_workspace/src/snapshot/io.py",
    "naming_invariant": True,
}
EXPECTED_ARTIFACT_REGISTRY = {
    "fifo_queue": {
        "artifact_version": "fifo_queue_v1",
        "producer": "因子/algobench/src/algobench/event_prestate.py",
        "status": "ready",
    },
    "chain": {
        "artifact_version": "chain_v1",
        "producer": "因子/algobench/src/algobench/formal_chains.py",
        "status": "ready",
    },
    "market_impact": {
        "artifact_version": "market_impact_v1",
        "producer": "因子/algobench/src/algobench/formal_impacts.py",
        "status": "ready",
    },
}
REQUIRED_RECORD_FIELDS = {
    "record_id",
    "record_version",
    "base_factor_id",
    "specification_id",
    "formal_column",
    "short_alias",
    "plan_layer",
    "notebook",
    "base_logic",
    "formula_source",
    "logic",
    "market",
    "window",
    "clock",
    "scale",
    "sequence",
    "matching",
    "calibration",
    "decomposition",
    "params_set_id",
    "score_version",
    "aggregation",
    "aggregation_family",
    "calibration_protocol_id",
    "dependencies",
    "train_period",
    "validation_period",
    "holdout_period",
    "decomposition_pair_id",
    "paired_formal_column",
    "status",
    "status_reason",
    "supersedes_record_id",
}
PAIR_INVARIANT_FIELDS = (
    "base_factor_id",
    "base_logic",
    "logic",
    "market",
    "window",
    "clock",
    "scale",
    "sequence",
    "matching",
    "calibration",
    "params_set_id",
    "score_version",
    "aggregation",
)
ALIAS_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_]*$")
WINDOWS_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")
MAX_NOTEBOOK_RELATIVE_PATH_CHARS = 220
MAX_NOTEBOOK_ALIAS_CHARS = 64
ALLOWED_HISTORICAL_BASELINE_KINDS = {
    "activity",
    "cancel_intensity",
    "lifetime",
    "response_latency",
}
UNSUPPORTED_BASE_FACTOR_IDS = {
    "f39",
    "f48",
    "f49",
    "f50",
    "f53",
    "ctrl05",
}
RETIRED_CONTROL_BASE_FACTOR_IDS = frozenset({"ctrl01", "ctrl02", "ctrl03", "ctrl04"})


class PreregisterValidationError(ValueError):
    """Raised when one or more frozen registry invariants fail."""


def resolve_repo_root() -> Path:
    """Resolve the repository from SIRUI_REPO_ROOT or this script's location."""

    configured = os.environ.get("SIRUI_REPO_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parents[1]


def load_registry(path: str | Path) -> dict[str, Any]:
    """Load a YAML registry and reject a non-mapping root."""

    repo_root = resolve_repo_root()
    source = repo_root / "因子" / "algobench" / "src"
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
    from algobench.formal_preregister_loader import load_preregister_document

    try:
        return load_preregister_document(path)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        raise PreregisterValidationError(str(exc)) from exc


def _formal_naming_api(repo_root: Path):
    algobench_src = repo_root / "因子" / "algobench" / "src"
    source_text = str(algobench_src)
    if source_text not in sys.path:
        sys.path.insert(0, source_text)
    from algobench.formal_naming import FormalColumnSpec, make_formal_column_name

    return FormalColumnSpec, make_formal_column_name


def _record_label(record: Mapping[str, Any], index: int) -> str:
    return str(record.get("record_id") or f"records[{index}]")


def _append_error(errors: list[str], label: str, message: str) -> None:
    errors.append(f"{label}: {message}")


def _validate_parameter_sets(document: Mapping[str, Any], errors: list[str]) -> Mapping[str, Any]:
    parameter_sets = document.get("parameter_sets")
    if not isinstance(parameter_sets, Mapping):
        errors.append("parameter_sets must be a mapping")
        return {}
    for params_id, values in parameter_sets.items():
        if not str(params_id).startswith("params_"):
            errors.append(f"parameter_sets.{params_id}: id must start with 'params_'")
        if not isinstance(values, Mapping):
            errors.append(f"parameter_sets.{params_id}: value must be a mapping")
            continue
        theta_keys = [key for key in values if str(key).startswith("theta_")]
        if not theta_keys:
            errors.append(f"parameter_sets.{params_id}: at least one theta_* field is required")
        for key in theta_keys:
            value = values[key]
            if value != "pending_calibration" and not isinstance(value, (int, float)):
                errors.append(
                    f"parameter_sets.{params_id}.{key}: expected pending_calibration or a number"
                )
    return parameter_sets


def _validate_top_level(document: Mapping[str, Any], errors: list[str]) -> None:
    if document.get("mutation_policy") != "append_only_new_version_records":
        errors.append("mutation_policy must be append_only_new_version_records")
    layout = document.get("notebook_layout")
    if not isinstance(layout, Mapping):
        errors.append("notebook_layout must be a mapping")
    elif layout.get("layers") != EXPECTED_LAYER_DIRS:
        errors.append("notebook_layout.layers does not match the frozen layer directory mapping")
    if set(document.get("allowed_dependencies", [])) != ALLOWED_DEPENDENCIES:
        errors.append("allowed_dependencies does not match the frozen dependency vocabulary")
    if set(document.get("allowed_statuses", [])) != ALLOWED_STATUSES:
        errors.append("allowed_statuses does not match the frozen status vocabulary")
    if set(document.get("unsupported_base_factor_ids", [])) != UNSUPPORTED_BASE_FACTOR_IDS:
        errors.append("unsupported_base_factor_ids does not match the retired producer inventory")
    if not str(document.get("unsupported_reason", "")).strip():
        errors.append("unsupported_reason must explain why historical records are inactive")
    if document.get("data_coverage") != EXPECTED_DATA_COVERAGE:
        errors.append("data_coverage does not match the server-measured coverage record")
    if document.get("artifact_registry") != EXPECTED_ARTIFACT_REGISTRY:
        errors.append("artifact_registry does not match the frozen artifact versions")
    if document.get("reference_data_provenance") != EXPECTED_REFERENCE_DATA_PROVENANCE:
        errors.append("reference_data_provenance does not match the approved L1/L2 boundary")


def _validate_record(
    record: Mapping[str, Any],
    *,
    index: int,
    document: Mapping[str, Any],
    repo_root: Path,
    parameter_sets: Mapping[str, Any],
    errors: list[str],
) -> None:
    label = _record_label(record, index)
    missing = sorted(REQUIRED_RECORD_FIELDS - set(record))
    if missing:
        _append_error(errors, label, f"missing fields: {', '.join(missing)}")
        return

    FormalColumnSpec, make_formal_column_name = _formal_naming_api(repo_root)
    try:
        spec = FormalColumnSpec(
            logic=record["logic"],
            market=record["market"],
            window=record["window"],
            clock=record["clock"],
            scale=record["scale"],
            sequence=record["sequence"],
            matching=record["matching"],
            calibration=record["calibration"],
            decomposition=record["decomposition"],
            params=record["params_set_id"],
            score_version=record["score_version"],
            aggregation=record["aggregation"],
        )
        rebuilt = make_formal_column_name(spec)
    except (TypeError, ValueError) as exc:
        _append_error(errors, label, f"formal dimensions are invalid: {exc}")
    else:
        if record["formal_column"] != rebuilt:
            _append_error(errors, label, f"formal_column mismatch; rebuilt {rebuilt!r}")

    alias = str(record["short_alias"])
    if not ALIAS_PATTERN.fullmatch(alias):
        _append_error(errors, label, "short_alias must be a lowercase filename token")
    if len(alias) > MAX_NOTEBOOK_ALIAS_CHARS:
        _append_error(errors, label, "short_alias exceeds the path-safe length limit")
    layer = record["plan_layer"]
    if layer not in EXPECTED_LAYER_DIRS:
        _append_error(errors, label, f"illegal plan_layer {layer!r}")
    else:
        layout = document.get("notebook_layout", {})
        root = layout.get("root") if isinstance(layout, Mapping) else None
        expected_notebook = PurePosixPath(
            str(root), EXPECTED_LAYER_DIRS[layer], f"{alias}.ipynb"
        ).as_posix()
        notebook = str(record["notebook"])
        notebook_path = PurePosixPath(notebook)
        if (
            notebook_path.is_absolute()
            or ".." in notebook_path.parts
            or "\\" in notebook
            or WINDOWS_DRIVE_PATTERN.match(notebook)
        ):
            _append_error(errors, label, "notebook must be a repository-relative POSIX path")
        if notebook != expected_notebook:
            _append_error(errors, label, f"notebook path mismatch; expected {expected_notebook!r}")
        portable_notebook = notebook.replace("*", "_")
        if len(portable_notebook) > MAX_NOTEBOOK_RELATIVE_PATH_CHARS:
            _append_error(errors, label, "notebook path exceeds the portable length limit")

    dependencies = record["dependencies"]
    if not isinstance(dependencies, list):
        _append_error(errors, label, "dependencies must be a list")
    else:
        illegal = sorted(set(dependencies) - ALLOWED_DEPENDENCIES)
        archived = str(record.get("base_factor_id")) in UNSUPPORTED_BASE_FACTOR_IDS
        if illegal and not archived:
            _append_error(errors, label, f"illegal dependencies: {', '.join(illegal)}")

    if record["status"] not in ALLOWED_STATUSES:
        _append_error(errors, label, f"illegal status {record['status']!r}")
    if record["status"] in {"blocked", "rejected"} and not record["status_reason"]:
        _append_error(errors, label, "blocked/rejected records require status_reason")
    if record["params_set_id"] not in parameter_sets:
        _append_error(errors, label, f"unknown params_set_id {record['params_set_id']!r}")
    protocols = document.get("calibration_protocols", {})
    if record["calibration_protocol_id"] not in protocols:
        _append_error(
            errors,
            label,
            f"unknown calibration_protocol_id {record['calibration_protocol_id']!r}",
        )
    if list(record["aggregation_family"]) != ["count", "qty", "amount"]:
        _append_error(errors, label, "aggregation_family must be count/qty/amount in frozen order")
    for field, expected in EXPECTED_PERIODS.items():
        if record[field] != expected:
            _append_error(errors, label, f"{field} does not match the frozen split")


def _validate_unique_values(records: Sequence[Mapping[str, Any]], errors: list[str]) -> None:
    for field, description in (
        ("record_id", "record_id"),
        ("formal_column", "formal_column"),
        ("short_alias", "short_alias"),
        ("notebook", "notebook path"),
    ):
        counts = Counter(record.get(field) for record in records)
        duplicates = sorted(str(value) for value, count in counts.items() if count > 1)
        if duplicates:
            errors.append(f"duplicate {description}: {', '.join(duplicates)}")


def _validate_aggregation_families(
    records: Sequence[Mapping[str, Any]], errors: list[str]
) -> None:
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for record in records:
        grouped[str(record.get("specification_id"))].append(record)
    for specification_id, members in grouped.items():
        aggregations = [member.get("aggregation") for member in members]
        if len(members) != 3 or set(aggregations) != FORMAL_AGGREGATIONS:
            errors.append(
                f"{specification_id}: aggregation family must contain exactly count, qty, amount"
            )
        elif aggregations != ["count", "qty", "amount"]:
            errors.append(
                f"{specification_id}: aggregation family must be ordered count, qty, amount"
            )


def _validate_supersession_graph(
    records: Sequence[Mapping[str, Any]], errors: list[str]
) -> None:
    by_id = {str(record.get("record_id")): record for record in records}
    parent: dict[str, str] = {}
    for index, record in enumerate(records):
        label = _record_label(record, index)
        target_value = record.get("supersedes_record_id")
        if not target_value:
            continue
        target_id = str(target_value)
        target = by_id.get(target_id)
        if target is None:
            _append_error(errors, label, f"supersedes missing record {target_id!r}")
            continue
        if target_id == str(record.get("record_id")):
            _append_error(errors, label, "supersedes_record_id cannot reference itself")
            continue
        for field in ("base_factor_id", "aggregation"):
            if target.get(field) != record.get(field):
                _append_error(errors, label, f"superseded record differs in {field}")
        if target.get("record_version") == record.get("record_version"):
            _append_error(errors, label, "supersession must advance record_version")
        parent[str(record.get("record_id"))] = target_id

    for start in parent:
        seen: set[str] = set()
        current = start
        while current in parent:
            if current in seen:
                errors.append(f"{start}: supersedes_record_id cycle detected")
                break
            seen.add(current)
            current = parent[current]


def _specification_records(
    records: Sequence[Mapping[str, Any]], specification_id: str
) -> list[Mapping[str, Any]]:
    return [
        record
        for record in records
        if str(record.get("specification_id")) == specification_id
    ]


def _validate_decomposition_pairs(
    records: Sequence[Mapping[str, Any]], errors: list[str]
) -> None:
    by_column = {str(record.get("formal_column")): record for record in records}
    pair_groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for index, record in enumerate(records):
        label = _record_label(record, index)
        pair_id = record.get("decomposition_pair_id")
        paired_column = record.get("paired_formal_column")
        if bool(pair_id) != bool(paired_column):
            _append_error(errors, label, "decomposition pair id and counterpart must both be set")
            continue
        if record.get("decomposition") == "decomp_idiosyncratic" and not pair_id:
            _append_error(errors, label, "idiosyncratic decomposition pair is incomplete")
        if record.get("base_factor_id") == "f53" and not pair_id:
            _append_error(errors, label, "factor 53 decomposition pair is incomplete")
        if not pair_id:
            continue
        pair_groups[str(pair_id)].append(record)
        counterpart = by_column.get(str(paired_column))
        if counterpart is None:
            _append_error(errors, label, "decomposition pair counterpart does not exist")
            continue
        if counterpart.get("decomposition_pair_id") != pair_id:
            _append_error(errors, label, "decomposition pair id is not reciprocal")
        if counterpart.get("paired_formal_column") != record.get("formal_column"):
            _append_error(errors, label, "decomposition pair column is not reciprocal")
        for field in PAIR_INVARIANT_FIELDS:
            if counterpart.get(field) != record.get(field):
                _append_error(errors, label, f"decomposition pair differs in {field}")
        decompositions = {record.get("decomposition"), counterpart.get("decomposition")}
        if decompositions != {"decomp_raw", "decomp_idiosyncratic"}:
            _append_error(errors, label, "decomposition pair must contain raw and idiosyncratic")
    for pair_id, members in pair_groups.items():
        if len(members) != 2:
            errors.append(f"{pair_id}: decomposition pair must contain exactly two records")


def _validate_special_variants(records: Sequence[Mapping[str, Any]], errors: list[str]) -> None:
    by_base: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for record in records:
        by_base[str(record.get("base_factor_id"))].append(record)

    expected_sets = {
        "f03": ("clock", {"clock_wall", "clock_event", "clock_hybrid"}),
        "f10": ("sequence", {"seq_cancel_first", "seq_replace_first", "seq_both"}),
        "f42": (
            "logic",
            {"best_quote_response_own_bbo", "best_quote_response_opposite_bbo"},
        ),
        "f45": ("logic", {"spread_narrowing_response", "spread_widening_response"}),
        "f53": ("decomposition", {"decomp_raw", "decomp_idiosyncratic"}),
    }
    for base_factor_id, (field, expected) in expected_sets.items():
        actual = {str(record.get(field)) for record in by_base.get(base_factor_id, [])}
        if actual != expected:
            errors.append(f"{base_factor_id}: frozen {field} variants are incomplete")

    factor4 = by_base.get("f04", [])
    if {record.get("scale") for record in factor4} != {
        "scale_20ms",
        "scale_1s",
        "scale_3s",
    }:
        errors.append(
            "f04: frozen scale variants must be 20ms rejected plus 1s and 3s preregistered"
        )
    for record in factor4:
        expected_status = "rejected" if record.get("scale") == "scale_20ms" else "preregistered"
        if record.get("status") != expected_status:
            errors.append(f"{record.get('record_id')}: factor 4 status does not match scale decision")
        if record.get("scale") == "scale_20ms" and record.get("status_reason") != (
            "data_time 10ms 网格无法分辨 20ms 尺度"
        ):
            errors.append(f"{record.get('record_id')}: factor 4 rejection reason is not frozen")


def _build_stats(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    main_ids = {str(record["base_factor_id"]) for record in records if str(record["base_factor_id"]).startswith("f")}
    ctrl_ids = {str(record["base_factor_id"]) for record in records if str(record["base_factor_id"]).startswith("ctrl")}
    layers: dict[str, dict[str, int]] = {}
    for layer in EXPECTED_LAYER_DIRS:
        members = [record for record in records if record.get("plan_layer") == layer]
        layers[layer] = {
            "base_factors": len({record["base_factor_id"] for record in members}),
            "specifications": len({record["specification_id"] for record in members}),
            "columns": len(members),
        }
    return {
        "main_base_factors": len(main_ids),
        "ctrl_base_factors": len(ctrl_ids),
        "specification_variants": len({record["specification_id"] for record in records}),
        "formal_columns": len(records),
        "statuses": dict(sorted(Counter(str(record["status"]) for record in records).items())),
        "layers": layers,
    }


def _execution_inventory(
    document: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
    *,
    repo_root: Path,
    errors: list[str],
) -> tuple[dict[str, dict[str, int]], dict[str, Any]]:
    algobench_src = repo_root / "因子" / "algobench" / "src"
    source_text = str(algobench_src)
    if source_text not in sys.path:
        sys.path.insert(0, source_text)
    from algobench.formal_engine import PreregisterCatalog
    from algobench.formal_scorers import build_formal_scorer_registry

    try:
        catalog = PreregisterCatalog.from_document(document)
    except (TypeError, ValueError) as exc:
        errors.append(f"producer classification unavailable: {exc}")
        return {}, {}
    stock_registry = build_formal_scorer_registry()
    record_count = Counter(str(record["specification_id"]) for record in records)
    classes: Counter[str] = Counter()
    columns: Counter[str] = Counter()
    stock_mapping: dict[str, list[str]] = defaultdict(list)
    blocked_mapping: dict[str, str] = {}
    rejected_mapping: dict[str, str] = {}
    unsupported_mapping: dict[str, str] = {}
    for specification in catalog.specifications:
        members = _specification_records(records, specification.specification_id)
        base_factor_id = str(members[0].get("base_factor_id", "")) if members else ""
        if base_factor_id in UNSUPPORTED_BASE_FACTOR_IDS | RETIRED_CONTROL_BASE_FACTOR_IDS:
            execution_class = "unsupported"
            unsupported_mapping[specification.specification_id] = (
                "historical control definition has no active scorer"
                if base_factor_id in RETIRED_CONTROL_BASE_FACTOR_IDS
                else str(document["unsupported_reason"])
            )
        elif specification.status == "blocked":
            execution_class = "blocked"
            if not specification.status_reason:
                errors.append(
                    f"{specification.specification_id}: blocked specification requires a concrete reason"
                )
            blocked_mapping[specification.specification_id] = str(
                specification.status_reason or ""
            )
        elif specification.status == "rejected":
            execution_class = "rejected"
            if not specification.status_reason:
                errors.append(
                    f"{specification.specification_id}: rejected specification requires a concrete reason"
                )
            rejected_mapping[specification.specification_id] = str(
                specification.status_reason or ""
            )
        else:
            stock = (
                specification.base_logic in stock_registry
                and stock_registry[specification.base_logic].supports(specification)
            )
            if stock:
                execution_class = "stock_day_scorer"
                registration = stock_registry[specification.base_logic]
                unsupported_baselines = set(registration.baseline_kinds).difference(
                    ALLOWED_HISTORICAL_BASELINE_KINDS
                )
                if unsupported_baselines:
                    errors.append(
                        f"{specification.specification_id}: unsupported baseline kinds "
                        f"{sorted(unsupported_baselines)}"
                    )
                dependencies = set(members[0].get("dependencies", ())) if members else set()
                if registration.baseline_kinds and "hist_baseline" not in dependencies:
                    errors.append(
                        f"{specification.specification_id}: registered baseline kinds require hist_baseline dependency"
                    )
                stock_mapping[specification.base_logic].append(
                    specification.specification_id
                )
            else:
                errors.append(
                    f"{specification.specification_id}: active specification has no registered producer"
                )
                continue
        classes[execution_class] += 1
        columns[execution_class] += int(record_count[specification.specification_id])
    counts = {
        name: {
            "specifications": int(classes[name]),
            "columns": int(columns[name]),
        }
        for name in (
            "stock_day_scorer",
            "blocked",
            "rejected",
            "unsupported",
        )
    }
    mappings = {
        "stock_day_scorer": {
            logic: sorted(specification_ids)
            for logic, specification_ids in sorted(stock_mapping.items())
        },
        "blocked": dict(sorted(blocked_mapping.items())),
        "rejected": dict(sorted(rejected_mapping.items())),
        "unsupported": dict(sorted(unsupported_mapping.items())),
    }
    return counts, mappings


def _validate_inventory(
    document: Mapping[str, Any], records: Sequence[Mapping[str, Any]], stats: Mapping[str, Any], errors: list[str]
) -> None:
    main_ids = {str(record.get("base_factor_id")) for record in records if str(record.get("base_factor_id")).startswith("f")}
    ctrl_ids = {str(record.get("base_factor_id")) for record in records if str(record.get("base_factor_id")).startswith("ctrl")}
    expected_main = {f"f{number:02d}" for number in range(2, 54)}
    expected_ctrl = {f"ctrl{number:02d}" for number in range(1, 6)}
    if main_ids != expected_main:
        errors.append("main factor inventory must contain exactly f02..f53")
    if ctrl_ids != expected_ctrl:
        errors.append("ctrl factor inventory must contain exactly ctrl01..ctrl05")
    expected_inventory = document.get("expected_inventory", {})
    for field in ("main_base_factors", "ctrl_base_factors", "specification_variants", "formal_columns"):
        if expected_inventory.get(field) != stats[field]:
            errors.append(f"expected_inventory.{field} does not match actual registry")


def validate_document(document: Mapping[str, Any], *, repo_root: str | Path) -> dict[str, Any]:
    """Validate all preregistration invariants and return auditable counts."""

    errors: list[str] = []
    _validate_top_level(document, errors)
    parameter_sets = _validate_parameter_sets(document, errors)
    records_value = document.get("records")
    if not isinstance(records_value, list) or not all(
        isinstance(record, Mapping) for record in records_value
    ):
        raise PreregisterValidationError("records must be a list of mappings")
    records: list[Mapping[str, Any]] = records_value
    resolved_root = Path(repo_root).expanduser().resolve()
    for index, record in enumerate(records):
        _validate_record(
            record,
            index=index,
            document=document,
            repo_root=resolved_root,
            parameter_sets=parameter_sets,
            errors=errors,
        )
    _validate_unique_values(records, errors)
    _validate_aggregation_families(records, errors)
    _validate_decomposition_pairs(records, errors)
    _validate_supersession_graph(records, errors)
    _validate_special_variants(records, errors)
    stats = _build_stats(records)
    execution_classes, execution_mappings = _execution_inventory(
        document, records, repo_root=resolved_root, errors=errors
    )
    stats["execution_classes"] = execution_classes
    stats["execution_mappings"] = execution_mappings
    unsupported = {
        str(value)
        for value in document.get("unsupported_base_factor_ids", ())
    }
    exclusions = document.get("study_exclusions", {})
    excluded = (
        {
            str(value)
            for value in exclusions.get("base_factor_ids", ())
        }
        if isinstance(exclusions, Mapping)
        else set()
    )
    active_records = [
        record
        for record in records
        if str(record.get("status")) in {"preregistered", "running", "retained"}
        and str(record.get("base_factor_id")) not in unsupported
        and str(record.get("base_factor_id")) not in excluded
    ]
    stats["valid"] = True
    stats["active_placebo_dependencies"] = sum(
        1
        for record in active_records
        if any(
            "placebo" in str(dependency).casefold()
            for dependency in record.get("dependencies", ())
        )
    )
    stats["active_calib_placebo_records"] = sum(
        str(record.get("calibration", "")).casefold() == "calib_placebo"
        for record in active_records
    )
    _validate_inventory(document, records, stats, errors)
    if errors:
        details = "\n".join(f"- {error}" for error in errors)
        raise PreregisterValidationError(f"preregister validation failed:\n{details}")
    return stats


def validate_registry(path: str | Path, *, repo_root: str | Path | None = None) -> dict[str, Any]:
    """Load and validate one registry file."""

    root = Path(repo_root).resolve() if repo_root is not None else resolve_repo_root()
    source = Path(path)
    if not source.is_absolute():
        source = root / source
    source = source.resolve()
    raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    count_proxy = raw.get("count_proxy_registry") if isinstance(raw, Mapping) else None
    if isinstance(count_proxy, Mapping) and count_proxy.get("schema_version") == (
        "open5m-count-proxy-registry-v4"
    ):
        base_value = raw.get("base_registry")
        if not isinstance(base_value, str) or not base_value.strip():
            raise PreregisterValidationError("v4 count proxy registry requires base_registry")
        base_path = (source.parent / base_value).resolve()
        stats = validate_registry(base_path, repo_root=root)
        try:
            from algobench.formal_preregister_loader import load_count_proxy_registry

            registry = load_count_proxy_registry(source)
        except (ImportError, TypeError, ValueError) as exc:
            raise PreregisterValidationError(
                f"v4 count proxy extension validation failed: {exc}"
            ) from exc
        stats = dict(stats)
        stats["count_proxy_schema_version"] = "open5m-count-proxy-registry-v4"
        stats["count_proxy_scorers"] = len(registry.scorers)
        stats["count_proxy_formal_candidates"] = len(registry.formal_factor_ids)
        stats["count_proxy_total_columns"] = len(registry.factor_ids)
        return stats
    return validate_document(load_registry(source), repo_root=root)


def format_stats(stats: Mapping[str, Any]) -> str:
    """Format stable human-readable inventory counts for RUN_NOTES evidence."""

    lines = [
        "factor_preregister validation passed",
        (
            f"base_factors: main={stats['main_base_factors']} "
            f"ctrl={stats['ctrl_base_factors']}"
        ),
        (
            f"specification_variants={stats['specification_variants']} "
            f"formal_columns={stats['formal_columns']} statuses={stats['statuses']}"
        ),
    ]
    for layer, values in stats["layers"].items():
        lines.append(
            f"{layer}: base_factors={values['base_factors']} "
            f"specifications={values['specifications']} columns={values['columns']}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "registry_path",
        nargs="?",
        help="registry path; relative paths resolve from repository root",
    )
    parser.add_argument("--registry", help="registry path; relative paths resolve from repository root")
    parser.add_argument("--json", action="store_true", help="print machine-readable statistics")
    args = parser.parse_args(argv)

    repo_root = resolve_repo_root()
    if args.registry and args.registry_path:
        parser.error("use either positional registry_path or --registry, not both")
    selected_registry = args.registry or args.registry_path
    registry = (
        Path(selected_registry).expanduser()
        if selected_registry
        else Path("PLAN/factor_preregister.yaml")
    )
    if not registry.is_absolute():
        registry = repo_root / registry
    try:
        stats = validate_registry(registry, repo_root=repo_root)
    except (OSError, yaml.YAMLError, PreregisterValidationError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(json.dumps(stats, ensure_ascii=False, sort_keys=True) if args.json else format_stats(stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
