#!/usr/bin/env python3
"""Build the final fail-closed resume result for an interval extension run."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from typing import Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = Path(__file__).resolve().parent
SRC = REPO_ROOT / "因子" / "algobench" / "src"
for value in (SCRIPTS_ROOT, SRC):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from algobench.formal_study import load_formal_study  # noqa: E402
from intraday_interval_contract import load_interval_contract  # noqa: E402


SCHEMA_VERSION = "intraday-formal-interval-resume-result-v1"
EVALUATION_ID = "intraday_open3m_vwap0944_0945_v1"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load(path: str | Path) -> tuple[Path, dict[str, object]]:
    source = Path(path).expanduser().resolve()
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {source}")
    return source, payload


def _evidence(path: Path) -> dict[str, object]:
    return {
        "path": str(path),
        "sha256": _sha256(path),
        "bytes": path.stat().st_size,
    }


def build_result(
    *,
    output_root: str | Path,
    continuation_root: str | Path,
    study_config: str | Path,
    interval_contract: str | Path,
    business_revision: str,
    execution_revision: str,
    panel_manifest: str | Path,
    evaluation_manifest: str | Path,
    validation_result: str | Path,
    interval_report: str | Path,
    notebook_manifest: str | Path,
    formal_result: str | Path,
    notebook_archive: str | Path,
    notebook_archive_sha256: str | Path,
    template_snapshot_before: str | Path,
    template_snapshot_after: str | Path,
    panel_seed_import: str | Path | None = None,
    panel_resume_validation: str | Path | None = None,
) -> dict[str, object]:
    root = Path(output_root).expanduser().resolve()
    run = Path(continuation_root).expanduser().resolve()
    study = load_formal_study(study_config)
    contract = load_interval_contract(
        interval_contract,
        study_config=study_config,
        evaluation_config=study.evaluation_config,
        registry=study.registry,
        business_revision=business_revision,
    )
    panel_path, panel = _load(panel_manifest)
    evaluation_path, evaluation = _load(evaluation_manifest)
    validation_path, validation = _load(validation_result)
    report_path, report = _load(interval_report)
    notebooks_path, notebooks = _load(notebook_manifest)
    formal_path, formal = _load(formal_result)
    seed_path, seed = _load(panel_seed_import) if panel_seed_import else (None, {})
    resume_path, resume = (
        _load(panel_resume_validation)
        if panel_resume_validation else (None, {})
    )
    before_path = Path(template_snapshot_before).resolve()
    after_path = Path(template_snapshot_after).resolve()
    archive = Path(notebook_archive).resolve()
    archive_sum = Path(notebook_archive_sha256).resolve()
    completeness_end = contract["data_completeness"]["payload"].get(
        "latest_complete_date"
    )
    panel_dates = panel.get("dates", [])
    evaluation_dates = evaluation.get("date_range", {}).get(
        "observed_days", []
    )
    if (
        contract.get("requested_end") != "2026-07-31"
        or contract.get("actual_end") != contract.get("requested_end")
        or completeness_end != contract.get("requested_end")
        or not panel_dates
        or panel_dates[-1] != contract.get("requested_end")
        or not evaluation_dates
        or evaluation_dates[-1] != contract.get("requested_end")
        or panel.get("status") != "complete"
        or panel.get("date_count") != contract["trading_date_count"]
        or panel.get("dates") != contract["trading_dates"]
        or panel.get("factor_count") != 165
        or evaluation.get("evaluation_id") != EVALUATION_ID
        or evaluation.get("business_revision") != business_revision
        or evaluation.get("expected_factors") != 165
        or evaluation.get("failed_factors") != 0
        or evaluation.get("date_count") != contract["trading_date_count"]
        or evaluation.get("date_range", {}).get("observed_days")
        != contract["trading_dates"]
        or validation.get("status") != "complete"
        or validation.get("business_revision") != business_revision
        or validation.get("execution_revision") != execution_revision
        or validation.get(
            "control_revision", validation.get("execution_revision")
        )
        != formal.get("revision_provenance", {}).get("control_revision")
        or validation.get("panel", {}).get("date_count")
        != contract["trading_date_count"]
        or validation.get("labels", {}).get("date_count")
        != contract["trading_date_count"]
        or report.get("status") != "complete"
        or report.get("factor_count") != 165
        or notebooks.get("status") != "complete"
        or any(
            notebooks.get(key) != expected
            for key, expected in (
                ("expected", 165),
                ("generated", 165),
                ("executed", 165),
                ("failed", 0),
            )
        )
        or set(notebooks.get("evaluation_manifest_hashes", {}))
        != {EVALUATION_ID}
        or formal.get("status") != "complete"
        or formal.get("business_revision") != business_revision
        or formal.get("revision_provenance", {}).get("execution_revision")
        != execution_revision
        or formal.get("validations", {}).get("evaluation_bindings")
        != [EVALUATION_ID]
        or formal.get("validations", {}).get("evaluation_dates")
        != contract["trading_dates"]
        or formal.get("validations", {}).get("notebooks", {}).get("executed")
        != 165
    ):
        raise ValueError("interval final-result evidence mismatch")
    recovery_lineage = seed.get("recovery_lineage")
    engine_contract = seed.get("fixed_history_engine_config_contract")
    label_contract = seed.get("label_resume_compatibility_contract")
    label_resume = resume.get("label_resume_compatibility")
    validation_recovery = validation.get("panel_recovery_contract")
    if contract.get("requested_start") == "2025-01-02" and (
        seed_path is None
        or resume_path is None
        or seed.get("source_seed_date_count") != 131
        or seed.get("source_suffix_reused_date_count") != 131
        or seed.get("reused_date_count") != 363
        or seed.get("recovery_seed_date_count") != 232
        or seed.get("newly_processed_prefix_date_count") != 1
        or seed.get("prefix_total_date_count") != 233
        or seed.get("unified_total_date_count") != 364
        or resume.get("processed") != 1
        or resume.get("skipped") != 363
        or resume.get("failed") != 0
        or resume.get("processed_dates") != ["2025-11-26"]
        or not isinstance(recovery_lineage, Mapping)
        or recovery_lineage.get("source_execution_revision")
        != "405cfc8c08a96b544e43badf3b5aec1ea1237bf3"
        or recovery_lineage.get("target_execution_revision")
        != execution_revision
        or recovery_lineage.get("business_revision") != business_revision
        or recovery_lineage.get("business_semantics_changed") is not False
        or recovery_lineage.get("parameter_recalibration") is not False
        or recovery_lineage.get("factor_selection") is not False
        or not isinstance(engine_contract, Mapping)
        or not isinstance(label_contract, Mapping)
        or label_contract.get("compatible_date_count") != 363
        or not isinstance(label_resume, Mapping)
        or label_resume.get("accepted_date_count") != 363
        or label_resume.get("accepted_dates_sha256")
        != label_contract.get("compatible_dates_sha256")
        or not isinstance(validation_recovery, Mapping)
        or validation_recovery.get("processed") != 1
        or validation_recovery.get("skipped") != 363
        or validation_recovery.get("failed") != 0
        or validation_recovery.get("fixed_history_engine_config_contract")
        != engine_contract
        or validation_recovery.get("label_resume_compatibility_contract")
        != label_contract
        or validation_recovery.get("label_resume_compatibility")
        != label_resume
    ):
        raise ValueError("final panel recovery evidence mismatch")
    target_root = Path(
        str(notebooks.get("notebook_target_root", ""))
    ).resolve()
    if target_root != run / "notebooks":
        raise ValueError("formal Notebook target is not the new continuation root")
    notebook_items = notebooks.get("notebooks")
    if not isinstance(notebook_items, list) or len(notebook_items) != 165:
        raise ValueError("formal Notebook inventory mismatch")
    for item in notebook_items:
        if not isinstance(item, Mapping):
            raise ValueError("invalid Notebook declaration")
        path = (target_root / str(item.get("relative_path", ""))).resolve()
        if (
            target_root not in path.parents
            or not path.is_file()
            or _sha256(path) != item.get("sha256")
        ):
            raise ValueError("formal Notebook SHA mismatch")
    sample = sorted(
        notebook_items,
        key=lambda value: str(value.get("record_id", "")),
    )[0]
    sample_path = (
        target_root / str(sample["relative_path"])
    ).resolve()
    sample_notebook = json.loads(sample_path.read_text(encoding="utf-8"))
    plot_cells = [
        cell
        for cell in sample_notebook.get("cells", ())
        if cell.get("cell_type") == "code"
        and "plot_formal_result_bundle" in "".join(cell.get("source", ()))
    ]
    if len(plot_cells) != 1:
        raise ValueError("sample Notebook formal plot cell is missing")
    plot_outputs = [
        output
        for output in plot_cells[0].get("outputs", ())
        if output.get("output_type") == "display_data"
        and "image/png" in output.get("data", {})
    ]
    if len(plot_outputs) != 4:
        raise ValueError("sample Notebook does not contain four formal figures")
    encoded = json.dumps(sample_notebook, ensure_ascii=False)
    if "interday_open1h_formal9_v1" in encoded or "win_0930_1030" in encoded:
        raise ValueError("sample Notebook contains forbidden interday content")
    if (
        _sha256(before_path) != _sha256(after_path)
        or not archive.is_file()
        or not archive_sum.is_file()
    ):
        raise ValueError("template snapshot or Notebook archive mismatch")
    expected_archive_hash = archive_sum.read_text(
        encoding="utf-8"
    ).split()[0]
    if expected_archive_hash != _sha256(archive):
        raise ValueError("Notebook archive SHA-256 mismatch")
    archive_evidence = formal.get("outputs", {}).get("notebook_archive")
    if (
        not isinstance(archive_evidence, Mapping)
        or archive_evidence.get("target_archive") != str(archive)
        or archive_evidence.get("sha256") != expected_archive_hash
        or archive_evidence.get("bytes") != archive.stat().st_size
    ):
        raise ValueError("formal result Notebook archive evidence mismatch")
    payload = {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "business_revision": business_revision,
        "execution_revision": execution_revision,
        "control_revision": formal["revision_provenance"]["control_revision"],
        "validation_revision_provenance": validation.get(
            "validation_revision_provenance"
        ),
        "output_root": str(root),
        "continuation_root": str(run),
        "interval_contract": {
            "path": contract["path"],
            "sha256": contract["sha256"],
            "requested_start": contract["requested_start"],
            "requested_end": contract["requested_end"],
            "actual_start": contract["actual_start"],
            "actual_end": contract["actual_end"],
            "trading_date_count": contract["trading_date_count"],
            "excluded_calendar_dates": contract["excluded_calendar_dates"],
            "precalibration_period_interpretation": contract[
                "precalibration_period_interpretation"
            ],
        },
        "panel": {
            **_evidence(panel_path),
            "date_count": panel["date_count"],
            "rows": panel["panel_rows"],
            "label_rows": panel["label_rows"],
        },
        "evaluation": {
            **_evidence(evaluation_path),
            "factor_count": evaluation["expected_factors"],
            "evaluated_factors": evaluation["evaluated_factors"],
            "no_valid_value_factors": evaluation["no_valid_value_factors"],
            "failed_factors": evaluation["failed_factors"],
        },
        "validation": _evidence(validation_path),
        "interval_report": _evidence(report_path),
        "notebooks": {
            **_evidence(notebooks_path),
            "official_root": str(target_root),
            "local_cache_root": notebooks.get("notebook_local_cache_root"),
            "expected": 165,
            "generated": 165,
            "executed": 165,
            "failed": 0,
            "sample_visual_check": {
                "record_id": sample["record_id"],
                "path": str(sample_path),
                "formal_figure_count": len(plot_outputs),
                "fourth_figure_output_index": 3,
                "plot_contract": (
                    "distribution_top_mean_return_bottom_shared_factor_value_x"
                ),
            },
        },
        "notebook_archive": {
            "path": str(archive),
            "sha256_file": str(archive_sum),
            "bytes": archive.stat().st_size,
            "sha256": expected_archive_hash,
        },
        "formal_result": _evidence(formal_path),
        "template_snapshot": {
            "before": str(before_path),
            "after": str(after_path),
            "sha256": _sha256(before_path),
            "unchanged": True,
        },
        "evaluation_bindings": [EVALUATION_ID],
        "factor_selection_or_parameter_tuning": False,
        "coverage_end": {
            "requested": contract["requested_end"],
            "complete_data": completeness_end,
            "panel": panel_dates[-1],
            "evaluation": evaluation_dates[-1],
            "all_equal": True,
        },
    }
    if seed_path is not None and resume_path is not None:
        payload["panel_recovery"] = {
            "source_imported": 131,
            "recovery_imported": 232,
            "newly_computed": 1,
            "total_prefix_coverage": 233,
            "unified_coverage": 364,
            "processed": 1,
            "skipped": 363,
            "failed": 0,
            "panel_seed_import": _evidence(seed_path),
            "panel_resume_validation": _evidence(resume_path),
            "recovery_lineage": recovery_lineage,
            "fixed_history_engine_config_contract": engine_contract,
        }
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--continuation-root", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--interval-contract", type=Path, required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--execution-revision", required=True)
    parser.add_argument("--panel-manifest", type=Path, required=True)
    parser.add_argument("--evaluation-manifest", type=Path, required=True)
    parser.add_argument("--validation-result", type=Path, required=True)
    parser.add_argument("--interval-report", type=Path, required=True)
    parser.add_argument("--notebook-manifest", type=Path, required=True)
    parser.add_argument("--formal-result", type=Path, required=True)
    parser.add_argument("--notebook-archive", type=Path, required=True)
    parser.add_argument("--notebook-archive-sha256", type=Path, required=True)
    parser.add_argument("--template-snapshot-before", type=Path, required=True)
    parser.add_argument("--template-snapshot-after", type=Path, required=True)
    parser.add_argument("--panel-seed-import", type=Path)
    parser.add_argument("--panel-resume-validation", type=Path)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = build_result(
        output_root=args.output_root,
        continuation_root=args.continuation_root,
        study_config=args.study_config,
        interval_contract=args.interval_contract,
        business_revision=args.business_revision,
        execution_revision=args.execution_revision,
        panel_manifest=args.panel_manifest,
        evaluation_manifest=args.evaluation_manifest,
        validation_result=args.validation_result,
        interval_report=args.interval_report,
        notebook_manifest=args.notebook_manifest,
        formal_result=args.formal_result,
        notebook_archive=args.notebook_archive,
        notebook_archive_sha256=args.notebook_archive_sha256,
        template_snapshot_before=args.template_snapshot_before,
        template_snapshot_after=args.template_snapshot_after,
        panel_seed_import=args.panel_seed_import,
        panel_resume_validation=args.panel_resume_validation,
    )
    target = args.json_output.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(target)
    print(json.dumps({"path": str(target), "sha256": _sha256(target)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
