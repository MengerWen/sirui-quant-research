#!/usr/bin/env python3
"""Build the shell-free command plan for the open5m single-day benchmark."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_VERSION = "open5m-single-day-command-plan-v1"
BENCHMARK_DATE = "2026-04-01"
EVALUATION_ID = "intraday_open5m_vwap0944_0945_v1"
LABEL_FAMILY_ID = "intraday_vwap_0944_0945_from_0935_v1"
WINDOW_TOKEN = "win_0930_0935"


def _atomic_json(path: str | Path, payload: Mapping[str, object]) -> Path:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    return target


def build_plan(
    *,
    run_config: str | Path,
    runtime_bundle_root: str | Path,
    study_config: str | Path,
    evaluation_config: str | Path,
    registry: str | Path,
    revision: str,
    derived_scratch_root: str | Path,
) -> dict[str, object]:
    config_path = Path(run_config).expanduser().resolve()
    runtime_root = Path(runtime_bundle_root).expanduser().resolve()
    study_path = Path(study_config).expanduser().resolve()
    evaluation_path = Path(evaluation_config).expanduser().resolve()
    registry_path = Path(registry).expanduser().resolve()
    scratch_root = Path(derived_scratch_root).expanduser().resolve()
    for path in (config_path, study_path, evaluation_path, registry_path):
        if not path.is_file():
            raise FileNotFoundError(path)
    if not (runtime_root / "RUNTIME_BUNDLE.json").is_file():
        raise FileNotFoundError(runtime_root / "RUNTIME_BUNDLE.json")
    if scratch_root.exists():
        raise FileExistsError(f"benchmark scratch root must be fresh: {scratch_root}")
    if len(revision) != 40 or any(value not in "0123456789abcdef" for value in revision):
        raise ValueError("benchmark revision must be a full lowercase git SHA")

    python = sys.executable
    output = "{output_root}"
    algobench = f"{output}/algobench"
    evidence = f"{output}/evidence"
    completeness = f"{evidence}/DATA_COMPLETENESS.json"
    quote_audit = f"{evidence}/QUOTE_TICK_ACCEPTED.json"
    readiness = f"{evidence}/PANEL_READINESS.json"
    interval_contract = f"{output}/INTERVAL_CONTRACT.json"
    runtime_validation = f"{output}/RUNTIME_BINDING_VALIDATION.json"
    validation = f"{output}/INTRADAY_VALIDATION.json"
    interval_report = f"{output}/INTERVAL_REPORT_RESULT.json"
    baseline_manifest = (
        runtime_root
        / "hist_baselines"
        / "hist_baseline_v1"
        / WINDOW_TOKEN
        / "frozen"
        / "MANIFEST.json"
    )
    if not baseline_manifest.is_file():
        raise FileNotFoundError(baseline_manifest)

    shared_identity = [
        "--study-config",
        str(study_path),
        "--evaluation-config",
        str(evaluation_path),
        "--registry",
        str(registry_path),
    ]
    stages = [
        {
            "stage_id": "data_completeness",
            "argv": [
                python,
                "-u",
                "scripts/audit_intraday_interval_completeness.py",
                "--config",
                str(config_path),
                "--requested-start",
                BENCHMARK_DATE,
                "--requested-end",
                BENCHMARK_DATE,
                "--tail-dates",
                "3",
                "--json-output",
                completeness,
            ],
        },
        {
            "stage_id": "quote_tick_audit",
            "argv": [
                python,
                "-u",
                "scripts/audit_intraday_interval_quote_ticks.py",
                "--config",
                str(config_path),
                "--start",
                BENCHMARK_DATE,
                "--end",
                BENCHMARK_DATE,
                "--json-output",
                quote_audit,
            ],
        },
        {
            "stage_id": "panel_readiness",
            "argv": [
                python,
                "-u",
                "scripts/audit_intraday_interval_panel_readiness.py",
                "--config",
                str(config_path),
                "--evaluation-mode",
                "fixed_parameter_historical",
                "--requested-start",
                BENCHMARK_DATE,
                "--requested-end",
                BENCHMARK_DATE,
                "--accepted-end",
                BENCHMARK_DATE,
                "--calibration-exclude-start",
                "2026-03-23",
                "--calibration-exclude-end",
                "2026-03-27",
                "--accepted-quote-audit",
                quote_audit,
                "--business-revision",
                revision,
                "--execution-revision",
                revision,
                "--frozen-historical-baseline-manifest",
                str(baseline_manifest),
                "--evaluation-config",
                str(evaluation_path),
                "--json-output",
                readiness,
            ],
        },
        {
            "stage_id": "runtime_binding_validation",
            "argv": [
                python,
                "-u",
                "scripts/validate_open5m_benchmark_runtime.py",
                "--config",
                str(config_path),
                *shared_identity,
                "--business-revision",
                revision,
                "--runtime-bundle-root",
                str(runtime_root),
                "--output-root",
                algobench,
                "--data-completeness",
                completeness,
                "--panel-readiness",
                readiness,
                "--interval-contract-output",
                interval_contract,
                "--json-output",
                runtime_validation,
            ],
        },
        {
            "stage_id": "panel_labels",
            "argv": [
                python,
                "-u",
                "scripts/run_formal_panel.py",
                "--start",
                BENCHMARK_DATE,
                "--end",
                BENCHMARK_DATE,
                "--phase",
                "evaluation",
                "--workers",
                "2",
                "--compute-workers",
                "16",
                "--compute-queue-depth",
                "32",
                "--parser-threads",
                "4",
                "--materialized-day-limit",
                "2",
                "--worker-internal-threads",
                "1",
                "--train-artifact-mode",
                "sufficient",
                "--pair-scoring-mode",
                "stream",
                "--event-replay-mode",
                "fused",
                "--response-execution-mode",
                "optimized",
                "--config",
                str(config_path),
                *shared_identity,
                "--interval-contract",
                interval_contract,
                "--evaluation-id",
                EVALUATION_ID,
                "--frozen-parameters-root",
                str(runtime_root),
                "--build-labels",
                "--output-root",
                algobench,
                "--derived-scratch-root",
                str(scratch_root),
                "--stock-day-progress",
                "--study-date-subset",
            ],
        },
        {
            "stage_id": "factor_evaluation",
            "argv": [
                python,
                "-u",
                "scripts/evaluate_formal_factors.py",
                "--start",
                BENCHMARK_DATE,
                "--end",
                BENCHMARK_DATE,
                "--output-root",
                algobench,
                "--evaluation-config",
                str(evaluation_path),
                "--registry",
                str(registry_path),
                "--business-revision",
                revision,
                "--execution-revision",
                revision,
                "--write-workers",
                "16",
                "--fresh-output",
            ],
        },
        {
            "stage_id": "output_validation",
            "argv": [
                python,
                "-u",
                "scripts/validate_intraday_study_outputs.py",
                "--output-root",
                algobench,
                "--study-config",
                str(study_path),
                "--revision",
                revision,
                "--execution-revision",
                revision,
                "--interval-contract",
                interval_contract,
                "--json-output",
                validation,
            ],
        },
        {
            "stage_id": "interval_report_hash",
            "argv": [
                python,
                "-u",
                "scripts/build_intraday_interval_report.py",
                "--output-root",
                algobench,
                "--report-root",
                f"{output}/interval-report",
                "--interval-contract",
                interval_contract,
                "--read-workers",
                "16",
                "--json-output",
                interval_report,
            ],
        },
    ]
    for stage in stages:
        stage["cwd"] = str(REPO_ROOT)
        stage["env"] = {
            "SIRUI_DERIVED_SCRATCH_ROOT": str(scratch_root),
            "OMP_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "NUMEXPR_NUM_THREADS": "1",
        }
    return {
        "schema_version": SCHEMA_VERSION,
        "benchmark_date": BENCHMARK_DATE,
        "business_revision": revision,
        "study_id": "formal_logic_intraday_open5m_2025_2026h1_v1",
        "evaluation_id": EVALUATION_ID,
        "factor_window_token": WINDOW_TOKEN,
        "label_family_id": LABEL_FAMILY_ID,
        "runtime_bundle_root": str(runtime_root),
        "derived_scratch_root": str(scratch_root),
        "fresh_output_root_required": True,
        "resume_allowed": False,
        "notebook_included": False,
        "immutable_tree_scan_count": 0,
        "stages": stages,
        "canonical_artifacts": {
            "data_completeness": completeness,
            "quote_tick_audit": quote_audit,
            "panel_readiness": readiness,
            "runtime_binding_validation": runtime_validation,
            "interval_contract": interval_contract,
            "panel_telemetry": (
                f"{algobench}/panel_win0930_0935/shards/"
                f"date={BENCHMARK_DATE}.telemetry.json"
            ),
            "panel_shard": (
                f"{algobench}/panel_win0930_0935/shards/"
                f"date={BENCHMARK_DATE}.parquet"
            ),
            "label_manifest": (
                f"{algobench}/intraday_labels/{LABEL_FAMILY_ID}/shards/"
                f"date={BENCHMARK_DATE}.manifest.json"
            ),
            "evaluation_manifest": (
                f"{algobench}/evaluations/evaluation={EVALUATION_ID}/manifest.json"
            ),
            "validation": validation,
            "interval_report": interval_report,
        },
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-config", type=Path, required=True)
    parser.add_argument("--runtime-bundle-root", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--evaluation-config", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--derived-scratch-root", type=Path, required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = build_plan(
        run_config=args.run_config,
        runtime_bundle_root=args.runtime_bundle_root,
        study_config=args.study_config,
        evaluation_config=args.evaluation_config,
        registry=args.registry,
        revision=args.revision,
        derived_scratch_root=args.derived_scratch_root,
    )
    target = _atomic_json(args.json_output, payload)
    print(json.dumps({"path": str(target), "stage_count": len(payload["stages"])}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
