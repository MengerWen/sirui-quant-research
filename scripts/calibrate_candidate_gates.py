#!/usr/bin/env python3
"""Calibrate open3m candidate gates without labels, returns, or placebo data."""

from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
from typing import Mapping, Sequence

import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_candidate_gate_calibration import (  # noqa: E402
    DEFAULT_PRICE_GRID,
    DEFAULT_QUANTITY_GRID,
    DEFAULT_SELECTION_DATES,
    DEFAULT_STABILITY_DATES,
    GateCalibrationConfig,
    calibrate_candidate_gate_parquet,
    write_candidate_gate_outputs,
)
from algobench.paths import formal_candidate_gate_calibration_root  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study-config", required=True)
    parser.add_argument("--candidate-root", required=True)
    parser.add_argument(
        "--selection-dates",
        default=",".join(DEFAULT_SELECTION_DATES),
        help="three comma-separated dates",
    )
    parser.add_argument(
        "--stability-dates",
        default=",".join(DEFAULT_STABILITY_DATES),
        help="two comma-separated dates",
    )
    parser.add_argument(
        "--quantity-grid",
        default=",".join(str(value) for value in DEFAULT_QUANTITY_GRID),
        help="six comma-separated non-negative fractions",
    )
    parser.add_argument(
        "--price-grid",
        default=",".join(str(value) for value in DEFAULT_PRICE_GRID),
        help="six comma-separated non-negative tick distances",
    )
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--report-output")
    parser.add_argument("--matrix-output")
    parser.add_argument("--json-output")
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="bounded parquet-bucket process workers",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    study_path = Path(args.study_config).expanduser().resolve()
    study = _load_study(study_path)
    config = GateCalibrationConfig(
        selection_dates=_csv_strings(args.selection_dates),
        stability_dates=_csv_strings(args.stability_dates),
        quantity_grid=tuple(float(value) for value in _csv_strings(args.quantity_grid)),
        price_grid=tuple(int(value) for value in _csv_strings(args.price_grid)),
    )
    result = calibrate_candidate_gate_parquet(
        args.candidate_root,
        config=config,
        process_workers=args.workers,
        require_source_identity=(
            study.get("candidate_gate_schema")
            == "candidate_gate_calibration_v2"
        ),
        progress_callback=_print_progress,
    )
    output_root = formal_candidate_gate_calibration_root(args.output_root)
    matrix_output = Path(args.matrix_output or output_root / "candidate_gate_matrix.parquet")
    json_output = Path(args.json_output or output_root / "candidate_gate_summary.json")
    report_output = Path(args.report_output or output_root / "candidate_gate_report.md")
    study_hash = hashlib.sha256(study_path.read_bytes()).hexdigest()
    summary = {
        **dict(result.summary),
        "study_id": str(study["study_id"]),
        "study_config": str(study_path),
        "study_config_sha256": study_hash,
    }
    report = result.report_markdown.replace(
        "- Schema:",
        f"- Study: `{summary['study_id']}`\n"
        f"- Study config SHA-256: `{study_hash}`\n"
        "- Schema:",
        1,
    )
    contextual = replace(result, summary=summary, report_markdown=report)
    hashes = write_candidate_gate_outputs(
        contextual,
        matrix_output=matrix_output,
        json_output=json_output,
        report_output=report_output,
    )
    print(
        json.dumps(
            {
                "status": (
                    "complete"
                    if summary["recommendation_status"] == "freezable"
                    else "not_freezable"
                ),
                "recommendation_status": summary["recommendation_status"],
                "recommended_quantity_gate_fraction": summary[
                    "recommended_quantity_gate_fraction"
                ],
                "recommended_limit_price_gate_ticks": summary[
                    "recommended_limit_price_gate_ticks"
                ],
                "outputs": {
                    "matrix": str(matrix_output.resolve()),
                    "summary": str(json_output.resolve()),
                    "report": str(report_output.resolve()),
                },
                "sha256": hashes,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0 if summary["recommendation_status"] == "freezable" else 2


def _load_study(path: Path) -> dict[str, object]:
    if not path.is_file():
        raise FileNotFoundError(f"study config does not exist: {path}")
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("study config root must be a mapping")
    calibration = payload.get("calibration")
    pairing = payload.get("candidate_pairing")
    if not str(payload.get("study_id", "")).strip():
        raise ValueError("study config is missing study_id")
    if not isinstance(calibration, dict):
        raise ValueError("study config is missing calibration")
    if calibration.get("return_labels_read") is not False:
        raise ValueError("candidate-gate calibration requires return_labels_read=false")
    if calibration.get("placebo_enabled") is not False:
        raise ValueError("candidate-gate calibration requires placebo_enabled=false")
    if not isinstance(pairing, dict):
        raise ValueError("study config is missing candidate_pairing")
    if float(pairing.get("pair_candidate_window_seconds", 0.0)) != 3.0:
        raise ValueError("candidate-gate calibration requires a three-second horizon")
    if pairing.get("pair_candidate_window_events") is not None:
        raise ValueError("candidate-gate calibration requires no event cap")
    if payload.get("study_id") == "formal_logic_intraday_feasibility_2026q2_v3":
        expected = {
            "pair_schema": "pair_candidates_v4",
            "candidate_gate_schema": "candidate_gate_calibration_v2",
            "frozen_parameter_schema": "formal_kernel_params_intraday_gate_v3",
            "price_unit_semantics": "normalized_quote_tick_v1",
        }
        if any(payload.get(key) != value for key, value in expected.items()):
            raise ValueError("v3 study schema/price-unit contract mismatch")
    return payload


def _csv_strings(value: str) -> tuple[str, ...]:
    parsed = tuple(part.strip() for part in str(value).split(",") if part.strip())
    if not parsed:
        raise ValueError("comma-separated argument must not be empty")
    return parsed


def _print_progress(value: Mapping[str, object]) -> None:
    print(
        "[candidate-gate-calibration] "
        f"files={value['files_completed']}/{value['files_total']} "
        f"partitions={value['partitions_completed']} "
        f"rows={value['candidate_rows_seen']} "
        f"elapsed={float(value['elapsed_seconds']):.3f}s "
        f"worker_peak_rss={value['peak_worker_rss_bytes']} "
        f"file={value['file']}",
        file=sys.stderr,
        flush=True,
    )


if __name__ == "__main__":
    raise SystemExit(main())
