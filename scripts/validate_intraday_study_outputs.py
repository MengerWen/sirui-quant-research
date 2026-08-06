#!/usr/bin/env python3
"""Validate the Q2 intraday-only panel, labels, evaluation, and exclusions."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Mapping, Sequence

import pandas as pd
import pyarrow.parquet as pq


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = Path(__file__).resolve().parent
SRC = REPO_ROOT / "因子" / "algobench" / "src"
for value in (SCRIPTS_ROOT, SRC):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from algobench.formal_evaluation_specs import load_formal_evaluation_specs  # noqa: E402
from algobench.formal_naming import render_formal_column_for_window  # noqa: E402
from algobench.formal_preregister_loader import (  # noqa: E402
    load_preregister_document,
    select_study_registry,
)
from algobench.formal_study import (  # noqa: E402
    INTRADAY_ONLY_EVALUATIONS,
    load_formal_study,
)
from algobench.historical_baselines import baseline_kind_statuses  # noqa: E402
from algobench.intraday_label_pipeline import (  # noqa: E402
    intraday_label_code_revision,
)
from algobench.paths import formal_panel_root  # noqa: E402
from intraday_interval_contract import load_interval_contract  # noqa: E402


SCHEMA_VERSION = "formal-intraday-validation-v1"
WINDOW_ID = "open3m_v1"
WINDOW_TOKEN = "win_0930_0933"
LABEL_FAMILY_ID = "intraday_vwap_0944_0945_from_0933_v1"
REQUIRED_BASE_FACTORS = frozenset(
    {"f03", "f10", "f42", "f43", "f44", "f45", "f46", "f47", "ctrl03"}
)
EXCLUDED_BASE_FACTORS = frozenset({"f08", "f09", "f48", "f49", "f50", "f53"})
INTERVAL_V4_EXCLUDED_BASE_FACTORS = frozenset(
    {"ctrl05", "f08", "f09", "f39", "f48", "f49", "f50", "f53"}
)
VALIDATION_CONTROL_PATHS = frozenset(
    {
        "scripts/build_intraday_interval_result.py",
        "scripts/build_intraday_interval_stage_evidence.py",
        "scripts/formal_study_control.py",
        "scripts/validate_intraday_study_outputs.py",
        "因子/algobench/tests/test_intraday_interval_extension.py",
        "因子/algobench/tests/test_formal_study_control.py",
        "因子/algobench/tests/test_validate_intraday_study_outputs.py",
    }
)
EVALUATION_CONTROL_ONLY_ALLOWLIST = [
    "因子/algobench/src/algobench/formal_quote_tick_daily_validation.py",
    "因子/algobench/src/algobench/formal_quote_tick_evidence.py",
]
EVALUATION_CONTROL_ONLY_DIFF_PATHS = [
    *EVALUATION_CONTROL_ONLY_ALLOWLIST,
    "因子/algobench/src/algobench/intraday_labels.py",
]
INTRADAY_LABEL_INPUT_COMPATIBILITY = {
    "business_blob": "dac19d66cc85096d40682261b6ccb23b8db99099",
    "execution_blob": "31a46d2c182af788207d0f7595e9a4d17d905756",
    "path": "因子/algobench/src/algobench/intraday_labels.py",
    "status": "passed",
}


def file_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def git_revision() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return completed.stdout.strip()


def _validation_revision_provenance(
    *, execution_revision: str, control_revision: str
) -> dict[str, object]:
    if execution_revision == control_revision:
        return {
            "mode": "same_revision",
            "execution_revision": execution_revision,
            "control_revision": control_revision,
            "changed_paths": [],
            "validator_patch_sha256": None,
        }
    ancestor = subprocess.run(
        [
            "git",
            "merge-base",
            "--is-ancestor",
            execution_revision,
            control_revision,
        ],
        cwd=REPO_ROOT,
        check=False,
    )
    changed = subprocess.run(
        [
            "git",
            "diff",
            "--name-only",
            "-z",
            execution_revision,
            control_revision,
        ],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
    ).stdout
    changed_paths = tuple(
        sorted(
            value.decode("utf-8")
            for value in changed.split(b"\0")
            if value
        )
    )
    validator_patch = subprocess.run(
        [
            "git",
            "diff",
            "--binary",
            execution_revision,
            control_revision,
            "--",
            "scripts/validate_intraday_study_outputs.py",
        ],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
    ).stdout
    if (
        ancestor.returncode != 0
        or not validator_patch
        or "scripts/validate_intraday_study_outputs.py" not in changed_paths
        or not set(changed_paths).issubset(VALIDATION_CONTROL_PATHS)
    ):
        raise ValueError("validation control revision is not an approved patch")
    return {
        "mode": "validation_control_revision_upgrade",
        "execution_revision": execution_revision,
        "control_revision": control_revision,
        "changed_paths": list(changed_paths),
        "validator_patch_sha256": hashlib.sha256(validator_patch).hexdigest(),
        "business_semantics_changed": False,
        "parameter_recalibration": False,
        "factor_selection": False,
    }


def _label_code_revision_matches(
    *,
    is_seeded: bool,
    imported_label: object,
    manifest_path: Path,
    manifest: Mapping[str, object],
) -> bool:
    if is_seeded:
        return bool(
            isinstance(imported_label, Mapping)
            and imported_label.get("source_sha256")
            == file_sha256(manifest_path)
        )
    return manifest.get("code_revision") == intraday_label_code_revision()


def _evaluation_revision_provenance_matches(
    provenance: object,
    *,
    business_revision: str,
    execution_revision: str,
) -> bool:
    if not isinstance(provenance, Mapping):
        return False
    if business_revision == execution_revision:
        return dict(provenance) == {
            "business_revision": business_revision,
            "execution_revision": execution_revision,
            "semantic_diff_status": "same_revision",
        }
    compatibility = provenance.get("intraday_label_input_compatibility")
    return bool(
        provenance.get("business_revision") == business_revision
        and provenance.get("execution_revision") == execution_revision
        and provenance.get("semantic_diff_status")
        == "empty_for_business_path"
        and provenance.get("algobench_src_diff_empty") is True
        and provenance.get("algobench_src_control_only_allowlist")
        == EVALUATION_CONTROL_ONLY_ALLOWLIST
        and provenance.get("algobench_src_control_only_diff_paths")
        == EVALUATION_CONTROL_ONLY_DIFF_PATHS
        and isinstance(compatibility, Mapping)
        and dict(compatibility) == INTRADAY_LABEL_INPUT_COMPATIBILITY
    )


def _load_json(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path}")
    return value


def validate_outputs(
    *,
    output_root: str | Path,
    study_config: str | Path,
    revision: str,
    execution_revision: str | None = None,
    control_revision: str | None = None,
    interval_contract: str | Path | None = None,
    panel_seed_import: str | Path | None = None,
    panel_resume_validation: str | Path | None = None,
) -> dict[str, object]:
    root = Path(output_root).expanduser().resolve()
    checkout_revision = git_revision()
    artifact_execution_revision = execution_revision or revision
    expected_checkout = control_revision or artifact_execution_revision
    if expected_checkout != checkout_revision:
        raise ValueError("validation revision must match the current checkout")
    if subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout:
        raise ValueError("validation checkout must be clean")
    validation_revision_provenance = _validation_revision_provenance(
        execution_revision=artifact_execution_revision,
        control_revision=expected_checkout,
    )
    config = load_formal_study(study_config)
    interval = (
        load_interval_contract(
            interval_contract,
            study_config=study_config,
            evaluation_config=config.evaluation_config,
            registry=config.registry,
            business_revision=revision,
        )
        if interval_contract is not None
        else None
    )
    if len(config.evaluation_ids) != 1:
        raise ValueError("validation requires the intraday-only study")
    recovery_contract: dict[str, object] | None = None
    seeded_files: dict[str, Mapping[str, object]] = {}
    if (
        interval is not None
        and interval.get("requested_start") == "2025-01-02"
        and config.evaluation_ids == INTRADAY_ONLY_EVALUATIONS
    ):
        seed_path = Path(str(panel_seed_import or "")).resolve()
        resume_path = Path(str(panel_resume_validation or "")).resolve()
        if not seed_path.is_file() or not resume_path.is_file():
            raise ValueError("panel recovery manifests are required")
        seed = _load_json(seed_path)
        resume = _load_json(resume_path)
        lineage = seed.get("recovery_lineage")
        engine_contract = seed.get("fixed_history_engine_config_contract")
        label_contract = seed.get("label_resume_compatibility_contract")
        label_resume = resume.get("label_resume_compatibility")
        if (
            seed.get("source_seed_date_count") != 131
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
            or not isinstance(lineage, Mapping)
            or lineage.get("source_execution_revision")
            != "405cfc8c08a96b544e43badf3b5aec1ea1237bf3"
            or lineage.get("target_execution_revision")
            != artifact_execution_revision
            or lineage.get("business_revision") != revision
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
        ):
            raise ValueError("panel recovery validator contract mismatch")
        artifacts = seed.get("artifacts")
        if not isinstance(artifacts, list) or len(artifacts) != 363:
            raise ValueError("panel recovery artifact inventory mismatch")
        engine_counts: dict[tuple[object, object, object], int] = {}
        for entry in artifacts:
            if not isinstance(entry, Mapping):
                raise ValueError("panel recovery artifact entry is invalid")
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
            raise ValueError("panel recovery engine segment contract mismatch")
        seeded_files = {
            str(entry["date"]): entry["files"]
            for entry in artifacts
            if isinstance(entry, Mapping) and isinstance(entry.get("files"), Mapping)
        }
        if len(seeded_files) != 363:
            raise ValueError("panel recovery artifact dates are duplicated")
        recovery_contract = {
            "source_seed_date_count": 131,
            "recovery_seed_date_count": 232,
            "newly_processed_prefix_date_count": 1,
            "prefix_total_date_count": 233,
            "unified_total_date_count": 364,
            "processed": 1,
            "skipped": 363,
            "failed": 0,
            "panel_seed_import": {
                "path": str(seed_path), "sha256": file_sha256(seed_path)
            },
            "panel_resume_validation": {
                "path": str(resume_path), "sha256": file_sha256(resume_path)
            },
            "recovery_lineage": lineage,
            "fixed_history_engine_config_contract": engine_contract,
            "label_resume_compatibility_contract": label_contract,
            "label_resume_compatibility": label_resume,
        }
    specs = load_formal_evaluation_specs(config.evaluation_config)
    evaluation_id = config.evaluation_ids[0]
    binding = specs.evaluation(evaluation_id)
    window = specs.factor_windows[binding.factor_window_id]
    label = specs.label_families[binding.label_family_id]
    window_id = window.window_id
    window_token = window.output_token
    label_family_id = label.family_id
    if interval is not None and (
        interval.get("evaluation_ids") != [evaluation_id]
        or interval.get("factor_window")
        != {"window_id": window_id, "window_token": window_token}
        or interval.get("label_family_id") != label_family_id
    ):
        raise ValueError("intraday binding identity mismatch")
    document = load_preregister_document(config.registry)
    selection = select_study_registry(document)
    active_records = config.scope_inventory.study_active_records
    active_ids = {str(row["record_id"]) for row in active_records}
    active_base_factors = {str(row["base_factor_id"]) for row in active_records}
    if (
        len(selection.base_active_records) != 177
        or len(selection.excluded_records) != 12
        or set(selection.excluded_base_factor_ids)
        != (
            INTERVAL_V4_EXCLUDED_BASE_FACTORS
            if interval is not None
            else EXCLUDED_BASE_FACTORS
        )
        or len(config.scope_inventory.scope_filtered_records) != 0
        or len(active_records) != 165
        or not REQUIRED_BASE_FACTORS.issubset(active_base_factors)
        or EXCLUDED_BASE_FACTORS.intersection(active_base_factors)
    ):
        raise ValueError("intraday study inventory contract mismatch")
    expected_columns = tuple(
        render_formal_column_for_window(
            str(row["formal_column"]),
            window_token,
        )
        for row in active_records
    )
    expected_column_hash = hashlib.sha256(
        "\n".join(expected_columns).encode("utf-8")
    ).hexdigest()
    if interval is None:
        mapping = pd.read_parquet(
            root
            / "calibration"
            / "liquidity"
            / "liquidity_group_2026q2_dates_v1.parquet",
            columns=["date"],
        )
        expected_dates = tuple(
            sorted(
                pd.to_datetime(mapping["date"], errors="raise")
                .dt.date.astype(str)
                .unique()
            )
        )
    else:
        expected_dates = tuple(str(value) for value in interval["trading_dates"])
    panel_root = (
        formal_panel_root(root, window_token=window_token)
        if interval is not None or window_token != WINDOW_TOKEN
        else root / "panel_win09300933"
    ) / "shards"
    panel_dates = tuple(
        path.stem.removeprefix("date=")
        for path in sorted(panel_root.glob("date=*.parquet"))
    )
    if panel_dates != expected_dates:
        raise ValueError("intraday panel date coverage mismatch")
    panel_rows = 0
    panel_artifacts: list[dict[str, object]] = []
    for day in expected_dates:
        parquet_path = panel_root / f"date={day}.parquet"
        telemetry_path = panel_root / f"date={day}.telemetry.json"
        telemetry = _load_json(telemetry_path)
        schema = pq.read_schema(parquet_path)
        observed_factor_columns = tuple(
            column for column in schema.names if column in set(expected_columns)
        )
        if (
            telemetry.get("status") != "success"
            or telemetry.get("date") != day
            or telemetry.get("factor_window_id") != window_id
            or telemetry.get("factor_window_token") != window_token
            or telemetry.get("factor_window_spec_hash") != window.spec_hash
            or telemetry.get("formal_columns") != list(expected_columns)
            or telemetry.get("formal_columns_hash") != expected_column_hash
            or observed_factor_columns != expected_columns
            or not {"code", "date"}.issubset(schema.names)
            or telemetry.get("panel_parquet_sha256") != file_sha256(parquet_path)
        ):
            raise ValueError(f"intraday panel schema/hash mismatch: {day}")
        rows = pq.ParquetFile(parquet_path).metadata.num_rows
        panel_rows += rows
        panel_artifacts.append(
            {
                "date": day,
                "rows": rows,
                "parquet": str(parquet_path),
                "parquet_sha256": file_sha256(parquet_path),
                "telemetry": str(telemetry_path),
                "telemetry_sha256": file_sha256(telemetry_path),
            }
        )
    label_root = root / "intraday_labels" / label_family_id / "shards"
    label_dates = tuple(
        path.name.removeprefix("date=").removesuffix(".manifest.json")
        for path in sorted(label_root.glob("date=*.manifest.json"))
    )
    if label_dates != expected_dates:
        raise ValueError("intraday label date coverage mismatch")
    label_rows = 0
    for day in expected_dates:
        manifest_path = label_root / f"date={day}.manifest.json"
        parquet_path = label_root / f"date={day}.parquet"
        manifest = _load_json(manifest_path)
        imported = seeded_files.get(day)
        imported_label = imported.get("label_manifest") if imported else None
        code_revision_matches = _label_code_revision_matches(
            is_seeded=imported is not None,
            imported_label=imported_label,
            manifest_path=manifest_path,
            manifest=manifest,
        )
        if (
            manifest.get("status") != "success"
            or manifest.get("date") != day
            or manifest.get("label_family_id") != label_family_id
            or manifest.get("factor_window_id") != window_id
            or manifest.get("label_spec_hash") != label.spec_hash
            or not code_revision_matches
            or manifest.get("parquet_sha256") != file_sha256(parquet_path)
        ):
            raise ValueError(f"intraday label hash mismatch: {day}")
        label_rows += int(manifest.get("output_rows", 0))
    evaluation_manifest_path = (
        root
        / "evaluations"
        / f"evaluation={evaluation_id}"
        / "manifest.json"
    )
    evaluation = _load_json(evaluation_manifest_path)
    bundles = evaluation.get("result_bundles")
    scope_inventory = evaluation.get("study_scope_inventory")
    date_range = evaluation.get("date_range")
    evaluation_provenance = evaluation.get("revision_provenance")
    if (
        evaluation.get("business_revision") != revision
        or evaluation.get("factor_window_id") != window_id
        or evaluation.get("factor_window_token") != window_token
        or evaluation.get("label_family_id") != label_family_id
        or evaluation.get("expected_factors") != len(active_records)
        or evaluation.get("failed_factors") != 0
        or not isinstance(bundles, Mapping)
        or set(bundles) != active_ids
        or not isinstance(scope_inventory, Mapping)
        or scope_inventory.get("final_intraday_study_active_records")
        != len(active_records)
        or scope_inventory.get("final_evaluation_bundle_count")
        != len(active_records)
        or scope_inventory.get("final_notebook_count") != len(active_records)
        or not isinstance(date_range, Mapping)
        or date_range.get("start")
        != (
            interval["actual_start"]
            if interval is not None
            else config.evaluation.start
        )
        or date_range.get("end")
        != (
            interval["actual_end"]
            if interval is not None
            else config.evaluation.end
        )
        or tuple(str(value) for value in date_range.get("observed_days", ()))
        != expected_dates
        or (
            interval is not None
            and not _evaluation_revision_provenance_matches(
                evaluation_provenance,
                business_revision=revision,
                execution_revision=artifact_execution_revision,
            )
        )
    ):
        raise ValueError("intraday evaluator inventory mismatch")
    baseline_manifest_path = (
        root
        / "hist_baselines"
        / "hist_baseline_v1"
        / window_token
        / "frozen"
        / "MANIFEST.json"
    )
    baseline = _load_json(baseline_manifest_path)
    if (
        baseline.get("baseline_kinds") != ["activity"]
        or baseline.get("excluded_baseline_kinds")
        != ["cancel_intensity", "lifetime", "response_latency"]
        or baseline.get("baseline_kind_status")
        != baseline_kind_statuses(("activity",))
        or set(baseline.get("tables", {})) != {"activity"}
    ):
        raise ValueError("intraday historical baseline inventory mismatch")
    forbidden_paths = (
        root / "panel_win09301030",
        root / "labels_d1_1030",
        root / "evaluations" / "evaluation=interday_open1h_formal9_v1",
        root / "calibration" / "open1h_v1",
        root
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / "win_0930_1030",
        root
        / "hist_baselines"
        / "hist_baseline_v1"
        / "win_0930_1030",
    )
    unexpected = [str(path) for path in forbidden_paths if path.exists()]
    if unexpected:
        raise ValueError(f"interday artifacts entered final output: {unexpected}")
    handoff_path = root / "CALIBRATION_HANDOFF.json"
    handoff = _load_json(handoff_path)
    if (
        handoff.get("status") != "complete"
        or handoff.get("imports", {}).get("window_token") != window_token
        or handoff.get("interday_calibration_artifacts", {}).get("imported")
        is not False
    ):
        raise ValueError("calibration handoff comparison evidence mismatch")
    payload = {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "revision": revision,
        "business_revision": revision,
        "execution_revision": artifact_execution_revision,
        "control_revision": expected_checkout,
        "validation_revision_provenance": validation_revision_provenance,
        "output_root": str(root),
        "interval_contract": (
            {
                "path": str(Path(interval_contract).expanduser().resolve()),
                "sha256": file_sha256(interval_contract),
                "actual_start": interval["actual_start"],
                "actual_end": interval["actual_end"],
                "trading_date_count": len(expected_dates),
                "trading_dates_sha256": interval["trading_dates_sha256"],
            }
            if interval is not None
            else None
        ),
        "evaluation_ids": list(config.evaluation_ids),
        "factor_window_ids": [window_id],
        "factor_window_tokens": [window_token],
        "label_family_ids": [label_family_id],
        "inventory": {
            "base_active_records": 177,
            "factor_exclusion_records": 12,
            "interday_scope_filtered_records": 0,
            "interday_scope_filtered_evaluation_bundles": (
                config.scope_inventory.scope_filtered_evaluation_bundles
            ),
            "final_intraday_study_active_records": len(active_records),
            "final_evaluation_bundle_count": len(bundles),
            "final_notebook_count": config.scope_inventory.final_notebook_count,
        },
        "panel": {
            "dates": list(expected_dates),
            "date_count": len(expected_dates),
            "rows": panel_rows,
            "factor_column_count": len(expected_columns),
            "formal_columns_hash": expected_column_hash,
            "artifacts": panel_artifacts,
        },
        "labels": {
            "dates": list(expected_dates),
            "date_count": len(expected_dates),
            "rows": label_rows,
            "formal9_generated": False,
        },
        "evaluation": {
            "manifest": str(evaluation_manifest_path),
            "manifest_sha256": file_sha256(evaluation_manifest_path),
            "result_bundle_count": len(bundles),
            "failed_factors": 0,
        },
        "historical_baselines": {
            "included": ["activity"],
            "omitted": {
                "cancel_intensity": {
                    "status": "omitted",
                    "reason": "no_active_study_consumer",
                },
                "lifetime": {
                    "status": "omitted",
                    "reason": "no_active_study_consumer",
                },
                "response_latency": {
                    "status": "omitted",
                    "reason": "no_active_study_consumer",
                },
            },
            "manifest": str(baseline_manifest_path),
            "manifest_sha256": file_sha256(baseline_manifest_path),
        },
        "calibration_comparison": {
            "status": "exact_import_match",
            "method": "source_manifest_and_per_file_sha256_handoff",
            "handoff_manifest": str(handoff_path),
            "handoff_manifest_sha256": file_sha256(handoff_path),
            "source_window_token": window_token,
            "interday_imported": False,
        },
        "forbidden_artifacts": {"count": 0, "paths": []},
    }
    if recovery_contract is not None:
        payload["panel_recovery_contract"] = recovery_contract
    return payload


def atomic_write_json(payload: Mapping[str, object], path: str | Path) -> Path:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    return target


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--execution-revision")
    parser.add_argument("--control-revision")
    parser.add_argument("--interval-contract", type=Path)
    parser.add_argument("--panel-seed-import", type=Path)
    parser.add_argument("--panel-resume-validation", type=Path)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = validate_outputs(
        output_root=args.output_root,
        study_config=args.study_config,
        revision=args.revision,
        execution_revision=args.execution_revision,
        control_revision=args.control_revision,
        interval_contract=args.interval_contract,
        panel_seed_import=args.panel_seed_import,
        panel_resume_validation=args.panel_resume_validation,
    )
    path = atomic_write_json(payload, args.json_output)
    print(
        json.dumps(
            {
                "status": payload["status"],
                "path": str(path),
                "sha256": file_sha256(path),
            },
            ensure_ascii=True,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
