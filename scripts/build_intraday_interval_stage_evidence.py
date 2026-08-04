#!/usr/bin/env python3
"""Assemble immutable pointers to the interval run's real guarded stages."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Mapping, Sequence


SCHEMA_VERSION = "formal-intraday-interval-stage-evidence-v1"
HISTORY_BACKFILL_SCHEMA_VERSION = (
    "formal-intraday-history-backfill-stage-evidence-v1"
)
STAGES = (
    "l1_reference",
    "data_completeness_requested",
    "data_completeness_accepted",
    "quote_tick_audit",
    "stock_day_absence_audit",
    "panel_readiness",
    "calibration_handoff",
    "panel_seed_import",
    "panel_labels",
    "factor_evaluation",
    "interval_report",
    "output_validation",
    "notebooks",
)
HISTORY_BACKFILL_STAGES = (
    "reference_seed_import",
    "reference_validation",
    "prefix_data_completeness",
    "prefix_quote_tick_audit",
    "prefix_stock_day_absence_audit",
    "prefix_panel_readiness",
    "unified_evidence",
    "runtime_handoff",
    "panel_seed_import",
    "panel_labels",
    "factor_evaluation",
    "interval_report",
    "output_validation",
    "notebooks",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build(
    *,
    continuation_root: str | Path,
    output_root: str | Path,
    business_revision: str,
    execution_revision: str,
    control_revision: str | None = None,
    interval_contract: str | Path,
    declarations: Mapping[str, tuple[str | Path, str | Path]],
    stage_names: Sequence[str] = STAGES,
    panel_resume_validation: str | Path | None = None,
) -> dict[str, object]:
    run = Path(continuation_root).expanduser().resolve()
    root = Path(output_root).expanduser().resolve()
    contract = Path(interval_contract).expanduser().resolve()
    stages: dict[str, object] = {}
    for stage in stage_names:
        pointer_value, output_value = declarations[stage]
        pointer = Path(pointer_value).expanduser().resolve()
        output = Path(output_value).expanduser().resolve()
        if run not in pointer.parents or not pointer.is_file():
            raise ValueError(f"guard pointer is outside continuation: {stage}")
        manifest = Path(pointer.read_text(encoding="utf-8").strip()).resolve()
        if not manifest.is_file() or not output.is_file():
            raise FileNotFoundError(stage)
        stages[stage] = {
            "guard_pointer": str(pointer),
            "guard_pointer_sha256": _sha256(pointer),
            "guard_manifest": str(manifest),
            "guard_manifest_sha256": _sha256(manifest),
            "output_manifest": {
                "path": str(output),
                "sha256": _sha256(output),
                "bytes": output.stat().st_size,
            },
        }
    payload = {
        "schema_version": (
            HISTORY_BACKFILL_SCHEMA_VERSION
            if tuple(stage_names) == HISTORY_BACKFILL_STAGES
            else SCHEMA_VERSION
        ),
        "stage_order": list(stage_names),
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "continuation_root": str(run),
        "output_root": str(root),
        "business_revision": business_revision,
        "execution_revision": execution_revision,
        "control_revision": control_revision or execution_revision,
        "interval_contract": str(contract),
        "interval_contract_sha256": _sha256(contract),
        "stages": stages,
    }
    if tuple(stage_names) == HISTORY_BACKFILL_STAGES:
        seed_path = Path(declarations["panel_seed_import"][1]).resolve()
        seed = json.loads(seed_path.read_text(encoding="utf-8"))
        resume_path = Path(str(panel_resume_validation or "")).resolve()
        if not resume_path.is_file():
            raise ValueError("panel resume validation is required for recovery")
        resume = json.loads(resume_path.read_text(encoding="utf-8"))
        lineage = seed.get("recovery_lineage")
        engine_contract = seed.get("fixed_history_engine_config_contract")
        label_contract = seed.get("label_resume_compatibility_contract")
        label_resume = resume.get("label_resume_compatibility")
        if (
            seed.get("schema_version") != "intraday-interval-panel-seed-import-v2"
            or seed.get("source_seed_date_count") != 131
            or seed.get("source_suffix_reused_date_count") != 131
            or seed.get("reused_date_count") != 363
            or seed.get("recovery_seed_date_count") != 232
            or seed.get("newly_processed_prefix_date_count") != 1
            or seed.get("prefix_total_date_count") != 233
            or seed.get("unified_total_date_count") != 364
            or not isinstance(lineage, Mapping)
            or lineage.get("source_execution_revision")
            != "405cfc8c08a96b544e43badf3b5aec1ea1237bf3"
            or lineage.get("target_execution_revision") != execution_revision
            or lineage.get("business_revision") != business_revision
            or lineage.get("business_semantics_changed") is not False
            or lineage.get("parameter_recalibration") is not False
            or lineage.get("factor_selection") is not False
            or not isinstance(engine_contract, Mapping)
            or not isinstance(label_contract, Mapping)
            or label_contract.get("compatible_date_count") != 363
            or label_contract.get("legacy_label_code_revision")
            != "d7ed4783220da03bee66ff8ad3ac8671e4924c3c544481331c7ee0cfaaf22ee0"
            or label_contract.get("target_label_code_revision")
            != "4596ed4304b49ec1888de4bdc1072ec9b00a2c47f5a957af1a8f9911eff5cbd7"
            or not isinstance(label_resume, Mapping)
            or label_resume.get("accepted_date_count") != 363
            or label_resume.get("accepted_dates_sha256")
            != label_contract.get("compatible_dates_sha256")
            or label_resume.get("legacy_label_code_revision")
            != label_contract.get("legacy_label_code_revision")
            or label_resume.get("target_label_code_revision")
            != label_contract.get("target_label_code_revision")
            or resume.get("processed") != 1
            or resume.get("skipped") != 363
            or resume.get("failed") != 0
            or resume.get("source_seed_date_count") != 131
            or resume.get("recovery_seed_date_count") != 232
            or resume.get("newly_processed_prefix_date_count") != 1
            or resume.get("prefix_total_date_count") != 233
            or resume.get("unified_total_date_count") != 364
        ):
            raise ValueError("panel recovery stage contract mismatch")
        artifacts = seed.get("artifacts")
        engine_counts: dict[tuple[object, object, object], int] = {}
        if not isinstance(artifacts, list) or len(artifacts) != 363:
            raise ValueError("panel recovery stage artifact inventory mismatch")
        for entry in artifacts:
            if not isinstance(entry, Mapping):
                raise ValueError("panel recovery stage artifact entry is invalid")
            key = (
                entry.get("category"),
                entry.get("engine_segment"),
                entry.get("engine_config_hash"),
            )
            engine_counts[key] = engine_counts.get(key, 0) + 1
        if engine_counts != {
            (
                "source_seed",
                "precalibration_frozen_replay",
                "f6c3cfdc0100a3fc4dc2b19957895b788a5b6f7832ee1237000ae0cdba66972a",
            ): 48,
            (
                "source_seed",
                "postcalibration_no_replay",
                "0fb27b4681d182b004c23277676eb25bef1afe7af1cff642597b43d2aba180b6",
            ): 83,
            (
                "recovery_seed",
                "precalibration_frozen_replay",
                "f6c3cfdc0100a3fc4dc2b19957895b788a5b6f7832ee1237000ae0cdba66972a",
            ): 232,
        }:
            raise ValueError("panel recovery stage engine contract mismatch")
        payload["panel_recovery_contract"] = {
            "source_seed_date_count": 131,
            "recovery_seed_date_count": 232,
            "newly_processed_prefix_date_count": 1,
            "prefix_total_date_count": 233,
            "unified_total_date_count": 364,
            "processed": 1,
            "skipped": 363,
            "failed": 0,
            "seed_import": {
                "path": str(seed_path), "sha256": _sha256(seed_path)
            },
            "resume_validation": {
                "path": str(resume_path), "sha256": _sha256(resume_path)
            },
            "recovery_lineage": lineage,
            "fixed_history_engine_config_contract": engine_contract,
            "label_resume_compatibility_contract": label_contract,
            "label_resume_compatibility": label_resume,
        }
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--continuation-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--execution-revision", required=True)
    parser.add_argument("--control-revision")
    parser.add_argument("--interval-contract", type=Path, required=True)
    parser.add_argument("--history-backfill", action="store_true")
    parser.add_argument("--panel-resume-validation", type=Path)
    for stage in tuple(dict.fromkeys((*STAGES, *HISTORY_BACKFILL_STAGES))):
        parser.add_argument(f"--{stage.replace('_', '-')}-guard", type=Path)
        parser.add_argument(f"--{stage.replace('_', '-')}-output", type=Path)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    stage_names = HISTORY_BACKFILL_STAGES if args.history_backfill else STAGES
    declarations = {
        stage: (
            getattr(args, f"{stage}_guard"),
            getattr(args, f"{stage}_output"),
        )
        for stage in stage_names
    }
    payload = build(
        continuation_root=args.continuation_root,
        output_root=args.output_root,
        business_revision=args.business_revision,
        execution_revision=args.execution_revision,
        control_revision=args.control_revision,
        interval_contract=args.interval_contract,
        declarations=declarations,
        stage_names=stage_names,
        panel_resume_validation=args.panel_resume_validation,
    )
    target = args.json_output.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    print(json.dumps({"path": str(target), "sha256": _sha256(target)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
