#!/usr/bin/env python3
"""Build the fail-closed result for the open5m cold single-day benchmark."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Mapping, Sequence

import yaml


SCHEMA_VERSION = "open5m-single-day-performance-v1"
RESULT_SCHEMA_VERSION = "open5m-single-day-performance-result-v1"


@dataclass(frozen=True)
class PerformanceContract:
    benchmark_date: str
    study_id: str
    evaluation_id: str
    window_id: str
    window_token: str
    label_family_id: str
    required_stage_ids: tuple[str, ...]
    stage_groups: Mapping[str, tuple[str, ...]]
    total_wall_seconds: float
    audit_readiness_wall_seconds: float
    panel_labels_wall_seconds: float
    evaluation_validation_report_wall_seconds: float
    peak_rss_bytes: int
    l2_queries_per_table: Mapping[str, int]
    immutable_tree_scan_count: int
    source_path: Path


def _mapping(value: object, *, name: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a mapping")
    return dict(value)


def load_performance_contract(path: str | Path) -> PerformanceContract:
    source = Path(path).expanduser().resolve()
    raw = _mapping(
        yaml.safe_load(source.read_text(encoding="utf-8")),
        name="performance contract",
    )
    if raw.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("unsupported performance contract schema")
    required = tuple(str(value) for value in raw.get("required_stage_ids", ()))
    expected = (
        "data_completeness",
        "quote_tick_audit",
        "panel_readiness",
        "runtime_binding_validation",
        "panel_labels",
        "factor_evaluation",
        "output_validation",
        "interval_report_hash",
    )
    if required != expected or any("notebook" in value.casefold() for value in required):
        raise ValueError("performance stage inventory is not frozen")
    if (
        raw.get("benchmark_date") != "2026-04-01"
        or raw.get("study_id")
        != "formal_logic_intraday_open5m_2025_2026h1_v1"
        or raw.get("evaluation_id") != "intraday_open5m_vwap0944_0945_v1"
        or raw.get("window_id") != "open5m_v1"
        or raw.get("window_token") != "win_0930_0935"
        or raw.get("label_family_id")
        != "intraday_vwap_0944_0945_from_0935_v1"
        or raw.get("fresh_output_root_required") is not True
        or raw.get("resume_allowed") is not False
        or raw.get("notebook_included") is not False
    ):
        raise ValueError("performance identity is not frozen")
    groups_raw = _mapping(raw.get("stage_groups"), name="stage_groups")
    stage_groups = {
        str(name): tuple(str(value) for value in values)
        for name, values in groups_raw.items()
        if isinstance(values, list)
    }
    expected_groups = {
        "audit_readiness": expected[:4],
        "panel_labels": ("panel_labels",),
        "evaluation_validation_report": expected[5:],
    }
    if stage_groups != expected_groups:
        raise ValueError("performance stage groups are not frozen")
    gates = _mapping(raw.get("gates"), name="gates")
    query_gate = _mapping(
        gates.get("l2_queries_per_table"),
        name="l2_queries_per_table",
    )
    expected_queries = {"order": 1, "trade": 1, "cancel": 1}
    if query_gate != expected_queries:
        raise ValueError("L2 query performance gate is not frozen")
    values = (
        float(gates.get("total_wall_seconds", -1)),
        float(gates.get("audit_readiness_wall_seconds", -1)),
        float(gates.get("panel_labels_wall_seconds", -1)),
        float(gates.get("evaluation_validation_report_wall_seconds", -1)),
        int(gates.get("peak_rss_bytes", -1)),
        int(gates.get("immutable_tree_scan_count", -1)),
    )
    if values != (600.0, 180.0, 120.0, 180.0, 70 * 1024**3, 0):
        raise ValueError("performance thresholds are not frozen")
    return PerformanceContract(
        benchmark_date=str(raw["benchmark_date"]),
        study_id=str(raw["study_id"]),
        evaluation_id=str(raw["evaluation_id"]),
        window_id=str(raw["window_id"]),
        window_token=str(raw["window_token"]),
        label_family_id=str(raw["label_family_id"]),
        required_stage_ids=required,
        stage_groups=stage_groups,
        total_wall_seconds=values[0],
        audit_readiness_wall_seconds=values[1],
        panel_labels_wall_seconds=values[2],
        evaluation_validation_report_wall_seconds=values[3],
        peak_rss_bytes=values[4],
        l2_queries_per_table=expected_queries,
        immutable_tree_scan_count=values[5],
        source_path=source,
    )


def _load_json(path: str | Path) -> dict[str, object]:
    source = Path(path).expanduser().resolve()
    return _mapping(json.loads(source.read_text(encoding="utf-8")), name=str(source))


def build_performance_result(
    *,
    contract_path: str | Path,
    runner_result: str | Path,
    panel_telemetry: str | Path,
    validation_result: str | Path,
    interval_report: str | Path,
) -> dict[str, object]:
    contract = load_performance_contract(contract_path)
    runner = _load_json(runner_result)
    panel = _load_json(panel_telemetry)
    validation = _load_json(validation_result)
    report = _load_json(interval_report)
    stages_value = runner.get("stages")
    stages = stages_value if isinstance(stages_value, list) else []
    stage_ids = tuple(
        str(value.get("stage_id", ""))
        for value in stages
        if isinstance(value, Mapping)
    )
    stage_walls = {
        str(value.get("stage_id", "")): float(value.get("wall_seconds", -1))
        for value in stages
        if isinstance(value, Mapping)
    }
    group_walls = {
        group: sum(stage_walls.get(stage_id, float("inf")) for stage_id in ids)
        for group, ids in contract.stage_groups.items()
    }
    stage_success = (
        stage_ids == contract.required_stage_ids
        and all(
            isinstance(value, Mapping) and value.get("status") == "success"
            for value in stages
        )
    )
    identity = (
        runner.get("schema_version") == "open5m-single-day-runner-v1"
        and runner.get("status") == "complete"
        and runner.get("benchmark_date") == contract.benchmark_date
        and runner.get("fresh_output_root") is True
        and runner.get("notebook_stages") == []
    )
    correctness = (
        validation.get("status") == "complete"
        and validation.get("evaluation_ids") == [contract.evaluation_id]
        and report.get("status") == "complete"
        and panel.get("date") == contract.benchmark_date
        and panel.get("factor_window_id") == contract.window_id
        and panel.get("factor_window_token") == contract.window_token
        and isinstance(runner.get("canonical_artifacts"), Mapping)
        and bool(runner.get("canonical_artifacts"))
    )
    query_gate = (
        panel.get("l2_queries_per_table") == dict(contract.l2_queries_per_table)
        and panel.get("l2_query_count") == sum(contract.l2_queries_per_table.values())
    )
    gates = {
        "identity": bool(identity),
        "stage_inventory": bool(stage_success),
        "correctness": bool(correctness),
        "audit_readiness_wall": (
            group_walls.get("audit_readiness", float("inf"))
            <= contract.audit_readiness_wall_seconds
        ),
        "panel_labels_wall": (
            group_walls.get("panel_labels", float("inf"))
            <= contract.panel_labels_wall_seconds
        ),
        "evaluation_validation_report_wall": (
            group_walls.get("evaluation_validation_report", float("inf"))
            <= contract.evaluation_validation_report_wall_seconds
        ),
        "total_wall": float(runner.get("total_wall_seconds", float("inf")))
        <= contract.total_wall_seconds,
        "peak_rss": int(runner.get("peak_rss_bytes", -1))
        <= contract.peak_rss_bytes,
        "l2_query_uniqueness": bool(query_gate),
        "immutable_tree_scans": int(runner.get("immutable_tree_scan_count", -1))
        <= contract.immutable_tree_scan_count,
    }
    return {
        "schema_version": RESULT_SCHEMA_VERSION,
        "status": "pass" if all(gates.values()) else "fail",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "benchmark_date": contract.benchmark_date,
        "output_root": runner.get("output_root"),
        "gates": gates,
        "stage_wall_seconds": stage_walls,
        "stage_group_wall_seconds": group_walls,
        "total_wall_seconds": runner.get("total_wall_seconds"),
        "peak_rss_bytes": runner.get("peak_rss_bytes"),
        "canonical_artifacts": dict(runner.get("canonical_artifacts", {})),
    }


def _atomic_write(payload: Mapping[str, object], path: str | Path) -> Path:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    return target


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--runner-result", type=Path, required=True)
    parser.add_argument("--panel-telemetry", type=Path, required=True)
    parser.add_argument("--validation-result", type=Path, required=True)
    parser.add_argument("--interval-report", type=Path, required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    args = parser.parse_args(argv)
    result = build_performance_result(
        contract_path=args.contract,
        runner_result=args.runner_result,
        panel_telemetry=args.panel_telemetry,
        validation_result=args.validation_result,
        interval_report=args.interval_report,
    )
    _atomic_write(result, args.json_output)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
