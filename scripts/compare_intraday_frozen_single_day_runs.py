#!/usr/bin/env python3
"""Fail-closed exact comparison of two frozen intraday single-day runs."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence
import uuid

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_exactness import frame_exactness_identity  # noqa: E402


SCHEMA_VERSION = "intraday_frozen_single_day_comparison_v1"
WINDOW_TOKEN = "win_0930_0933"
PANEL_DIRECTORY = "panel_win0930_0933"
FUNNEL_FIELDS = (
    "raw_enumerated_pair_count",
    "basic_rejected_count",
    "segment_rejected_count",
    "missing_segment_rejected_count",
    "quantity_gate_rejected_count",
    "limit_price_gate_rejected_count",
    "special_price_unobservable_rejected_count",
    "gate_accepted_count",
    "overlap_checked_count",
    "overlap_rejected_count",
    "candidate_accepted_count",
    "candidate_rows",
    "upstream_conserved",
    "candidate_conserved",
    "all_sink_rows_conserved",
)


def _json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _algobench_root(root: Path) -> Path:
    nested = root / "algobench"
    return nested if nested.is_dir() else root


def _single_path(values: Sequence[Path], *, label: str) -> Path:
    if len(values) != 1:
        raise ValueError(f"expected exactly one {label}, found {len(values)}")
    return values[0]


def _forbidden_pair_artifacts(root: Path) -> list[str]:
    forbidden: list[str] = []
    pair_root = _algobench_root(root) / "pair_candidates"
    if pair_root.exists():
        forbidden.append(str(pair_root))
    forbidden.extend(
        str(path)
        for path in root.rglob(".pair-candidate-staging")
    )
    return sorted(forbidden)


def _collect(root: str | Path, *, date: str) -> dict[str, Any]:
    run_root = Path(root).expanduser().resolve()
    result_path = run_root / "INTRADAY_FEASIBILITY_RESULT.json"
    result = _json(result_path)
    if (
        result.get("task") != "frozen_single_day"
        or result.get("status") != "completed"
        or result.get("business_status") != "completed"
        or result.get("acceptance_status") != "passed"
        or result.get("start") != date
        or result.get("end") != date
    ):
        raise ValueError(f"frozen run result contract failed: {run_root}")
    algobench = _algobench_root(run_root)
    telemetry_path = _single_path(
        tuple(
            algobench.glob(
                f"{PANEL_DIRECTORY}/shards/date={date}.telemetry.json"
            )
        ),
        label="day telemetry",
    )
    panel_path = telemetry_path.with_name(f"date={date}.parquet")
    telemetry = _json(telemetry_path)
    if (
        telemetry.get("status") != "success"
        or telemetry.get("date") != date
        or telemetry.get("factor_window_token") != WINDOW_TOKEN
        or telemetry.get("panel_parquet_sha256") != _sha256(panel_path)
    ):
        raise ValueError(f"panel telemetry contract failed: {telemetry_path}")
    panel = pd.read_parquet(panel_path)
    if not {"date", "code"}.issubset(panel.columns):
        raise ValueError("panel primary key columns are missing")
    panel = panel.sort_values(["date", "code"], kind="mergesort").reset_index(
        drop=True
    )
    if panel.duplicated(["date", "code"]).any():
        raise ValueError("panel contains duplicate (date, code)")
    funnel = result.get("funnel_reconciliation")
    if not isinstance(funnel, Mapping):
        raise ValueError("funnel reconciliation is missing")
    forbidden = _forbidden_pair_artifacts(run_root)
    if forbidden:
        raise ValueError(f"full pair artifacts are forbidden: {forbidden}")
    exactness = frame_exactness_identity(panel)
    return {
        "root": str(run_root),
        "result_path": str(result_path),
        "result_sha256": _sha256(result_path),
        "telemetry_path": str(telemetry_path),
        "telemetry_sha256": _sha256(telemetry_path),
        "panel_path": str(panel_path),
        "panel_sha256": _sha256(panel_path),
        "business_revision": result.get("business_revision"),
        "study_config_sha256": result.get("study_config_sha256"),
        "frozen_parameters_sha256": result.get(
            "frozen_parameters_sha256"
        ),
        "frozen_parameter_identity": result.get(
            "frozen_parameter_identity"
        ),
        "pair_schema": result.get("pair_schema"),
        "candidate_gate": result.get("candidate_gate"),
        "universe": {
            name: result.get("universe_reconciliation", {}).get(name)
            for name in (
                "expected_stock_count",
                "available_stock_count",
                "no_evidence_stock_count",
                "stock_day_progress_count",
                "stock_day_progress_unique_count",
            )
        },
        "universe_codes": {
            name: telemetry.get(name)
            for name in (
                "expected_codes",
                "available_codes",
                "no_evidence_codes",
            )
        },
        "input_identity": {
            name: telemetry.get(name)
            for name in (
                "universe_version",
                "universe_fingerprint",
                "expected_codes_hash",
                "l2_data_time_upper_bound",
                "l2_data_time_intervals",
                "l2_data_time_interval_fingerprints",
                "query_plan_hash",
            )
        },
        "funnel": {name: funnel.get(name) for name in FUNNEL_FIELDS},
        "sink_reconciliation": result.get("sink_reconciliation"),
        "candidate_identity": {
            "logical_fingerprints": telemetry.get(
                "pair_candidate_logical_fingerprints"
            ),
            "logical_fingerprints_hash": telemetry.get(
                "pair_candidate_logical_fingerprints_hash"
            ),
            "replacement_order_ids": telemetry.get(
                "pair_candidate_replacement_order_ids"
            ),
            "replacement_order_ids_hash": telemetry.get(
                "pair_candidate_replacement_order_ids_hash"
            ),
        },
        "quote_tick_contract": result.get("quote_tick_contract"),
        "quote_tick_daily_validation": result.get(
            "quote_tick_daily_validation"
        ),
        "price_distance_histograms": result.get(
            "price_distance_histograms"
        ),
        "formal_columns": telemetry.get("formal_columns"),
        "formal_columns_hash": telemetry.get("formal_columns_hash"),
        "panel_exactness": exactness,
        "stock_response_identity": telemetry.get(
            "stock_day_exactness_evidence"
        ),
        "forbidden_pair_artifacts": forbidden,
        "resource_usage": result.get("resource_usage"),
        "wall_seconds": result.get("wall_seconds"),
    }


def compare_runs(
    left_root: str | Path,
    right_root: str | Path,
    *,
    date: str,
) -> dict[str, Any]:
    left = _collect(left_root, date=date)
    right = _collect(right_root, date=date)
    fields = (
        "business_revision",
        "study_config_sha256",
        "frozen_parameters_sha256",
        "frozen_parameter_identity",
        "pair_schema",
        "candidate_gate",
        "universe",
        "universe_codes",
        "input_identity",
        "funnel",
        "sink_reconciliation",
        "candidate_identity",
        "quote_tick_contract",
        "quote_tick_daily_validation",
        "price_distance_histograms",
        "formal_columns",
        "formal_columns_hash",
        "panel_exactness",
        "stock_response_identity",
        "forbidden_pair_artifacts",
    )
    comparisons = {
        field: {
            "left": left[field],
            "right": right[field],
            "exact": left[field] == right[field],
        }
        for field in fields
    }
    mismatches = sorted(
        field
        for field, value in comparisons.items()
        if not value["exact"]
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "passed" if not mismatches else "failed",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "date": date,
        "left_root": left["root"],
        "right_root": right["root"],
        "mismatches": mismatches,
        "comparisons": comparisons,
        "left_artifacts": {
            name: left[name]
            for name in (
                "result_path",
                "result_sha256",
                "telemetry_path",
                "telemetry_sha256",
                "panel_path",
                "panel_sha256",
            )
        },
        "right_artifacts": {
            name: right[name]
            for name in (
                "result_path",
                "result_sha256",
                "telemetry_path",
                "telemetry_sha256",
                "panel_path",
                "panel_sha256",
            )
        },
        "performance_observations": {
            "left": {
                "wall_seconds": left["wall_seconds"],
                "resource_usage": left["resource_usage"],
            },
            "right": {
                "wall_seconds": right["wall_seconds"],
                "resource_usage": right["resource_usage"],
            },
            "exactness_required": False,
        },
    }


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--left-root", type=Path, required=True)
    parser.add_argument("--right-root", type=Path, required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = compare_runs(
        args.left_root,
        args.right_root,
        date=args.date,
    )
    _atomic_json(args.json_output.expanduser().resolve(), payload)
    print(json.dumps(payload, ensure_ascii=True, sort_keys=True))
    return 0 if payload["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
