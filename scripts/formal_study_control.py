#!/usr/bin/env python3
"""Validate, enumerate, and seal the frozen 2026Q2 formal study."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import difflib
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import time
import types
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
from algobench.formal_preregister_loader import (  # noqa: E402
    apply_study_exclusions,
    load_preregister_document,
    select_study_registry,
)
from algobench.formal_derived_fragments import (  # noqa: E402
    HIST_OBSERVATION_FRAME_TO_KIND,
)
from algobench.formal_engine import (  # noqa: E402
    PreregisterCatalog,
    required_historical_baseline_kinds,
)
from algobench.formal_scorers import build_formal_scorer_registry  # noqa: E402
from algobench.formal_parameter_semantics import (  # noqa: E402
    INTRADAY_FEASIBILITY_STUDY_ID,
    load_intraday_feasibility_study_document,
)
from algobench.historical_baselines import (  # noqa: E402
    BASELINE_KINDS,
    baseline_kind_statuses,
)
from algobench.formal_study import (  # noqa: E402
    load_formal_study,
)
from algobench.paths import formal_panel_root  # noqa: E402
from intraday_interval_contract import (  # noqa: E402
    dates_sha256,
    load_interval_contract,
)


DEFAULT_STUDY_CONFIG = (
    REPO_ROOT / "因子" / "algobench" / "configs" / "formal_logic_eval_2026q2.yaml"
)
L2_GATEWAY = REPO_ROOT / "lv2_snapshot_workspace" / "src" / "snapshot" / "io.py"
RESULT_SCHEMA_VERSION = "formal-logic-study-result-v1"
PRE_NOTEBOOK_SCHEMA_VERSION = "formal-logic-study-pre-notebook-v1"
NOTEBOOK_SCHEMA_VERSION = "formal-notebook-execution-v1"
CONTROL_PROVENANCE_SCHEMA_VERSION = "formal-control-provenance-v1"
RESUME_STAGE_EVIDENCE_SCHEMA_VERSION = "formal-resume-stage-evidence-v1"
RESUME_VALIDATION_COMPATIBILITY_SCHEMA_VERSION = (
    "intraday-v4-validation-control-compatibility-v2"
)
RESUME_VALIDATION_SOURCE_PATCH_SCHEMA_VERSION = (
    "intraday-v4-validator-source-patch-v1"
)
INTRADAY_LABEL_COMPATIBILITY_PATH = (
    "因子/algobench/src/algobench/intraday_labels.py"
)
INTRADAY_LABEL_COMPATIBILITY_BLOBS = {
    "business": "dac19d66cc85096d40682261b6ccb23b8db99099",
    "execution": "31a46d2c182af788207d0f7595e9a4d17d905756",
}
RESUME_V4_EXCLUDED_BASE_FACTORS = frozenset(
    {"f08", "f09", "f39", "f48", "f49", "f50", "f53", "ctrl05"}
)
LEGACY_VALIDATOR_EXCLUDED_BASE_FACTORS = frozenset(
    {"f08", "f09", "f48", "f49", "f50", "f53"}
)
LIQUIDITY_DATE_MAPPING = (
    "calibration/liquidity/liquidity_group_2026q2_dates_v1.parquet"
)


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


def _git_status() -> str:
    completed = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return completed.stdout


def _control_patch_sha256(
    execution_revision: str, control_revision: str
) -> str:
    completed = subprocess.run(
        [
            "git",
            "diff",
            "--binary",
            execution_revision,
            control_revision,
            "--",
            "scripts/formal_study_control.py",
        ],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
    )
    return hashlib.sha256(completed.stdout).hexdigest()


def _control_provenance_compatible(
    artifact: object, current: Mapping[str, object]
) -> bool:
    if artifact == dict(current):
        return True
    if not isinstance(artifact, Mapping):
        return False
    compatibility = current.get("compatibility")
    return bool(
        isinstance(compatibility, Mapping)
        and compatibility.get("mode") == "control_revision_upgrade"
        and artifact.get("schema_version")
        == current.get("schema_version")
        and artifact.get("business_revision")
        == current.get("business_revision")
        and artifact.get("execution_revision")
        == current.get("execution_revision")
        and artifact.get("control_revision")
        == artifact.get("execution_revision")
        and current.get("control_revision")
        != current.get("execution_revision")
        and artifact.get("checkout_clean") is True
        and current.get("checkout_clean") is True
    )


def _revision_provenance(
    *,
    business_revision: str,
    execution_revision: str,
    control_revision: str,
    expected_control_script_sha256: str,
    compatibility_schema_version: str,
    compatibility_patch_sha256: str | None,
) -> dict[str, object]:
    actual_control_sha = file_sha256(Path(__file__).resolve())
    split_control_revision = control_revision != execution_revision
    expected_checkout_revision = (
        control_revision if split_control_revision else execution_revision
    )
    control_patch_matches = True
    if split_control_revision:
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
        control_patch_matches = bool(
            compatibility_patch_sha256
            and ancestor.returncode == 0
            and compatibility_patch_sha256
            == _control_patch_sha256(
                execution_revision, control_revision
            )
        )
    if (
        git_revision() != expected_checkout_revision
        or actual_control_sha != expected_control_script_sha256
        or _git_status()
        or not control_patch_matches
    ):
        raise ValueError(
            "control layer must run from the declared clean execution checkout"
        )
    if compatibility_schema_version != CONTROL_PROVENANCE_SCHEMA_VERSION:
        raise ValueError("control compatibility schema mismatch")
    if compatibility_patch_sha256 is not None and (
        len(compatibility_patch_sha256) != 64
        or any(
            value not in "0123456789abcdef"
            for value in compatibility_patch_sha256
        )
    ):
        raise ValueError("compatibility patch SHA-256 is invalid")
    return {
        "schema_version": CONTROL_PROVENANCE_SCHEMA_VERSION,
        "business_revision": business_revision,
        "execution_revision": execution_revision,
        "control_revision": control_revision,
        "control_script": {
            "path": str(Path(__file__).resolve()),
            "sha256": actual_control_sha,
        },
        "compatibility": {
            "schema_version": compatibility_schema_version,
            "patch_sha256": compatibility_patch_sha256,
            "mode": (
                "control_revision_upgrade"
                if split_control_revision
                else "declared_compatibility_patch"
            ),
        },
        "checkout_clean": True,
    }


def _historical_dependency_inventory(
    registry: str | Path,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    included = required_historical_baseline_kinds(
        PreregisterCatalog.from_path(
            registry,
            frozen_parameters_path=None,
        ),
        build_formal_scorer_registry(),
    )
    return included, tuple(
        kind for kind in BASELINE_KINDS if kind not in included
    )


def preflight_payload(
    study_config: str | Path,
    output_root: str | Path,
    *,
    phase: str = "calibration",
) -> dict[str, object]:
    config = load_formal_study(study_config)
    feasibility_contract = (
        load_intraday_feasibility_study_document(
            config.source_path,
            phase=phase,
        )
        if config.study_id == INTRADAY_FEASIBILITY_STUDY_ID
        else None
    )
    document = load_preregister_document(config.registry)
    selection = select_study_registry(document)
    document = apply_study_exclusions(document)
    records = document.get("records")
    if not isinstance(records, list) or not records:
        raise ValueError("effective Q2 preregister has no factor records")
    if not L2_GATEWAY.is_file():
        raise FileNotFoundError(L2_GATEWAY)
    root = Path(output_root).expanduser().resolve()
    if root == REPO_ROOT or REPO_ROOT in root.parents:
        raise ValueError("study output root must be outside the repository")
    effective_registry = json.dumps(
        document, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    specs = load_formal_evaluation_specs(config.evaluation_config)
    baseline_kinds, excluded_baseline_kinds = (
        _historical_dependency_inventory(config.registry)
    )
    dirty = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.splitlines()
    payload = {
        "schema_version": "formal-logic-study-preflight-v1",
        "study_id": config.study_id,
        "revision": git_revision(),
        "dirty": dirty,
        "run_id": root.parent.name,
        "utc_started_at": datetime.now(timezone.utc).isoformat(),
        "output_root": str(root),
        "scratch_root": os.environ.get("SIRUI_STUDY_SCRATCH_ROOT"),
        "notebook_target_root": os.environ.get("SIRUI_NOTEBOOK_TARGET_ROOT"),
        "study_config": str(config.source_path),
        "study_config_hash": config.config_hash,
        "evaluation_config_hash": file_sha256(config.evaluation_config),
        "formal_label_config_hash": (
            file_sha256(config.formal_label_config)
            if config.formal_label_config is not None
            else None
        ),
        "registry_overlay_hash": file_sha256(config.registry),
        "effective_registry_hash": hashlib.sha256(effective_registry).hexdigest(),
        "factor_records": len(records),
        "base_active_factor_records": len(selection.base_active_records),
        "study_active_factor_records": len(selection.active_records),
        "study_excluded_factor_records": len(selection.excluded_records),
        "interday_scope_filtered_factor_records": len(
            config.scope_inventory.scope_filtered_records
        ),
        "interday_scope_filtered_evaluation_bundles": (
            config.scope_inventory.scope_filtered_evaluation_bundles
        ),
        "final_intraday_study_active_records": (
            config.scope_inventory.final_study_active_records
        ),
        "final_evaluation_bundle_count": (
            config.scope_inventory.final_evaluation_bundle_count
        ),
        "final_notebook_count": config.scope_inventory.final_notebook_count,
        "study_exclusions": {
            "base_factor_ids": list(selection.excluded_base_factor_ids),
            "record_ids": list(selection.excluded_record_ids),
            "reason": selection.exclusion_reason,
        },
        "historical_calibration": {
            "baseline_kinds": list(baseline_kinds),
            "excluded_baseline_kinds": list(excluded_baseline_kinds),
            "baseline_kind_status": baseline_kind_statuses(baseline_kinds),
            "dependency_source": "study_active_scorer_registry",
        },
        "evaluation_ids": list(config.evaluation_ids),
        "factor_windows": {
            key: {
                "output_token": value.output_token,
                "spec_hash": value.spec_hash,
            }
            for key, value in specs.factor_windows.items()
        },
        "label_families": {
            key: {"spec_hash": value.spec_hash}
            for key, value in specs.label_families.items()
        },
        "python": {
            "version": platform.python_version(),
            "executable": sys.executable,
            "pandas": pd.__version__,
        },
        "resource_configuration": dict(config.resources),
        "data_identity": {
            "l2_database": os.environ.get("SIRUI_DB_NAME"),
            "l1_database": os.environ.get("SIRUI_L1_DB_NAME"),
            "reference_output_root": os.environ.get("SIRUI_REFERENCE_OUTPUT_ROOT"),
        },
        "l2_gateway": str(L2_GATEWAY),
        "automatic_retain_reject": False,
        "return_labels_read_during_calibration": False,
    }
    if feasibility_contract is not None:
        payload.update(
            {
                "candidate_pairing": feasibility_contract["candidate_pairing"],
                "response": feasibility_contract["response"],
                "execution_phase": phase,
            }
        )
    return payload


def completed_panel_dates(
    study_config: str | Path,
    output_root: str | Path,
    *,
    interval_contract: str | Path | None = None,
) -> tuple[str, ...]:
    config = load_formal_study(study_config)
    interval = (
        load_interval_contract(
            interval_contract,
            study_config=study_config,
            evaluation_config=config.evaluation_config,
            registry=config.registry,
        )
        if interval_contract is not None
        else None
    )
    evaluation_start = (
        str(interval["actual_start"])
        if interval is not None
        else config.evaluation.start
    )
    evaluation_end = (
        str(interval["actual_end"])
        if interval is not None
        else config.evaluation.end
    )
    specs = load_formal_evaluation_specs(config.evaluation_config)
    dates_by_window: dict[str, set[str]] = {}
    for evaluation_id in config.evaluation_ids:
        binding = specs.evaluation(evaluation_id)
        window = specs.factor_windows[binding.factor_window_id]
        shard_root = formal_panel_root(
            output_root, window_token=window.output_token
        ) / "shards"
        dates = {
            path.stem.removeprefix("date=")
            for path in shard_root.glob("date=*.parquet")
        }
        dates = {
            day
            for day in dates
            if evaluation_start <= day <= evaluation_end
        }
        if not dates:
            raise FileNotFoundError(
                f"no completed evaluation panel shards for {window.window_id}"
            )
        dates_by_window[window.window_id] = dates
    values = tuple(dates_by_window.values())
    if any(value != values[0] for value in values[1:]):
        detail = {key: sorted(value) for key, value in dates_by_window.items()}
        raise ValueError(f"formal windows have different completed dates: {detail}")
    completed = tuple(sorted(values[0]))
    if interval is not None:
        expected = tuple(str(value) for value in interval["trading_dates"])
    else:
        mapping_path = (
            Path(output_root).expanduser().resolve() / LIQUIDITY_DATE_MAPPING
        )
        if not mapping_path.is_file():
            raise FileNotFoundError(mapping_path)
        mapping = pd.read_parquet(mapping_path, columns=["date"])
        expected = tuple(
            sorted(
                pd.to_datetime(mapping["date"], errors="raise")
                .dt.date.astype(str)
                .unique()
            )
        )
    if not expected:
        raise ValueError("frozen Q2 liquidity mapping contains no dates")
    if completed != expected:
        raise ValueError(
            "formal panel dates differ from the frozen Q2 calendar: "
            f"completed={completed}, expected={expected}"
        )
    return completed


def evaluation_manifest_evidence(
    study_config: str | Path,
    output_root: str | Path,
    *,
    revision: str,
    interval_contract: str | Path | None = None,
) -> dict[str, dict[str, object]]:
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
    evaluation_start = (
        str(interval["actual_start"])
        if interval is not None
        else config.evaluation.start
    )
    evaluation_end = (
        str(interval["actual_end"])
        if interval is not None
        else config.evaluation.end
    )
    root = Path(output_root).expanduser().resolve()
    specs = load_formal_evaluation_specs(config.evaluation_config)
    selection = select_study_registry(load_preregister_document(config.registry))
    expected_record_ids = {
        str(row["record_id"])
        for row in config.scope_inventory.study_active_records
    }
    evidence: dict[str, dict[str, object]] = {}
    for evaluation_id in config.evaluation_ids:
        path = (
            root / "evaluations" / f"evaluation={evaluation_id}" / "manifest.json"
        )
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("evaluation_id") != evaluation_id:
            raise ValueError(f"evaluation manifest identity mismatch: {path}")
        binding = specs.evaluation(evaluation_id)
        window = specs.factor_windows[binding.factor_window_id]
        label = specs.label_families[binding.label_family_id]
        for key, expected in (
            ("factor_window_id", binding.factor_window_id),
            ("factor_window_token", window.output_token),
            ("factor_window_spec_hash", window.spec_hash),
            ("label_family_id", binding.label_family_id),
            ("label_spec_hash", label.spec_hash),
            ("evaluation_config_hash", specs.config_hash),
        ):
            if payload.get(key) != expected:
                raise ValueError(
                    f"evaluation manifest {key} mismatch: {path}"
                )
        if payload.get("business_revision") != revision:
            raise ValueError(f"evaluation manifest revision mismatch: {path}")
        if interval is not None:
            provenance = payload.get("revision_provenance")
            if (
                not isinstance(provenance, Mapping)
                or provenance.get("business_revision") != revision
                or provenance.get("semantic_diff_status")
                != "empty_for_business_path"
                or provenance.get("algobench_src_diff_empty") is not True
                or provenance.get("algobench_src_control_only_diff_paths")
                != [
                    "因子/algobench/src/algobench/"
                    "formal_quote_tick_daily_validation.py",
                    "因子/algobench/src/algobench/"
                    "formal_quote_tick_evidence.py",
                    INTRADAY_LABEL_COMPATIBILITY_PATH,
                ]
                or provenance.get("intraday_label_input_compatibility")
                != {
                    "path": INTRADAY_LABEL_COMPATIBILITY_PATH,
                    "status": "passed",
                    "business_blob": INTRADAY_LABEL_COMPATIBILITY_BLOBS[
                        "business"
                    ],
                    "execution_blob": INTRADAY_LABEL_COMPATIBILITY_BLOBS[
                        "execution"
                    ],
                }
            ):
                raise ValueError(
                    f"evaluation manifest semantic provenance mismatch: {path}"
                )
        if Path(str(payload.get("output_root", ""))).resolve() != root:
            raise ValueError(f"evaluation manifest output root mismatch: {path}")
        if payload.get("research_result_thresholds_applied") is not False:
            raise ValueError(f"evaluation manifest contains research thresholds: {path}")
        expected_factors = config.scope_inventory.final_study_active_records
        expected_excluded = selection.expected_excluded_records
        if payload.get("expected_factors") != expected_factors:
            raise ValueError(f"evaluation manifest factor count mismatch: {path}")
        counts = (
            int(payload.get("evaluated_factors", -1))
            + int(payload.get("no_valid_value_factors", -1))
            + int(payload.get("failed_factors", -1))
        )
        if counts != expected_factors or payload.get("failed_factors") != 0:
            raise ValueError(f"evaluation manifest completion counts mismatch: {path}")
        exclusions = payload.get("study_exclusions")
        if not isinstance(exclusions, Mapping) or exclusions.get(
            "excluded_records"
        ) != expected_excluded:
            raise ValueError(f"evaluation manifest exclusions mismatch: {path}")
        if set(exclusions.get("record_ids", ())) != set(
            selection.excluded_record_ids
        ):
            raise ValueError(
                f"evaluation manifest exclusion inventory mismatch: {path}"
            )
        bundles = payload.get("result_bundles")
        if not isinstance(bundles, Mapping) or set(bundles) != expected_record_ids:
            raise ValueError(f"evaluation result bundle count mismatch: {path}")
        date_range = payload.get("date_range")
        if not isinstance(date_range, Mapping):
            raise ValueError(f"evaluation manifest date range is missing: {path}")
        observed_days = tuple(str(value) for value in date_range.get("observed_days", ()))
        if (
            date_range.get("start") != evaluation_start
            or date_range.get("end") != evaluation_end
            or len(observed_days) != payload.get("date_count")
            or (
                interval is not None
                and observed_days
                != tuple(str(value) for value in interval["trading_dates"])
            )
        ):
            raise ValueError(f"evaluation manifest date coverage mismatch: {path}")
        evidence[evaluation_id] = {
            "path": str(path),
            "sha256": file_sha256(path),
            "factor_window_id": payload.get("factor_window_id"),
            "factor_window_spec_hash": payload.get("factor_window_spec_hash"),
            "label_family_id": payload.get("label_family_id"),
            "label_spec_hash": payload.get("label_spec_hash"),
            "date_count": payload.get("date_count"),
            "panel_rows": payload.get("panel_rows"),
            "label_rows": payload.get("label_rows"),
            "evaluated_factors": payload.get("evaluated_factors"),
            "no_valid_value_factors": payload.get("no_valid_value_factors"),
            "failed_factors": payload.get("failed_factors"),
            "observed_days": list(observed_days),
        }
    if tuple(evidence) != config.evaluation_ids:
        raise ValueError("formal evaluation evidence binding order mismatch")
    return evidence


def historical_calibration_evidence(
    study_config: str | Path,
    output_root: str | Path,
) -> dict[str, object]:
    """Prove the Q2 calibration published only the study-required baselines."""

    config = load_formal_study(study_config)
    root = Path(output_root).expanduser().resolve()
    specs = load_formal_evaluation_specs(config.evaluation_config)
    selection = select_study_registry(
        load_preregister_document(config.registry)
    )
    baseline_kinds, excluded_kinds = _historical_dependency_inventory(
        config.registry
    )
    expected_kind_status = baseline_kind_statuses(baseline_kinds)
    expected_fragments = {
        HIST_OBSERVATION_FRAME_TO_KIND[kind] for kind in baseline_kinds
    }
    excluded_fragments = {
        HIST_OBSERVATION_FRAME_TO_KIND[kind] for kind in excluded_kinds
    }
    expected_dates = tuple(
        day.date().isoformat()
        for day in pd.date_range(
            config.calibration.start, config.calibration.end, freq="D"
        )
    )
    windows: dict[str, object] = {}
    window_ids = tuple(
        dict.fromkeys(
            specs.evaluation(value).factor_window_id
            for value in config.evaluation_ids
        )
    )
    for window_id in window_ids:
        window = specs.factor_windows[window_id]
        observation_root = (
            root / "calibration" / window_id / "historical" / "observations"
        )
        observation_manifest = observation_root / "MANIFEST.json"
        observation_payload = json.loads(
            observation_manifest.read_text(encoding="utf-8")
        )
        observation_tables = observation_payload.get("tables")
        if (
            observation_payload.get("status") != "complete"
            or observation_payload.get("baseline_kinds")
            != list(baseline_kinds)
            or observation_payload.get("excluded_baseline_kinds")
            != list(excluded_kinds)
            or observation_payload.get("baseline_kind_status")
            != expected_kind_status
            or not isinstance(observation_tables, Mapping)
            or set(observation_tables) != set(baseline_kinds)
        ):
            raise ValueError(
                f"historical observation inventory mismatch: {observation_manifest}"
            )
        observation_rows: dict[str, int] = {}
        for kind in baseline_kinds:
            entry = observation_tables[kind]
            path = observation_root / str(entry.get("path", ""))
            rows = int(entry.get("row_count", 0))
            if (
                rows <= 0
                or not path.is_file()
                or file_sha256(path) != entry.get("sha256")
            ):
                raise ValueError(
                    f"historical observation artifact mismatch: {path}"
                )
            observation_rows[kind] = rows
        for kind in excluded_kinds:
            if (observation_root / f"{kind}.parquet").exists():
                raise ValueError(
                    f"excluded historical observation exists: {kind}/{window_id}"
                )

        frozen_root = (
            root
            / "hist_baselines"
            / "hist_baseline_v1"
            / window.output_token
            / "frozen"
        )
        frozen_manifest = frozen_root / "MANIFEST.json"
        frozen_payload = json.loads(
            frozen_manifest.read_text(encoding="utf-8")
        )
        frozen_tables = frozen_payload.get("tables")
        if (
            frozen_payload.get("status") != "complete"
            or frozen_payload.get("baseline_kinds") != list(baseline_kinds)
            or frozen_payload.get("excluded_baseline_kinds")
            != list(excluded_kinds)
            or frozen_payload.get("baseline_kind_status")
            != expected_kind_status
            or not isinstance(frozen_tables, Mapping)
            or set(frozen_tables) != set(baseline_kinds)
        ):
            raise ValueError(
                f"frozen historical baseline inventory mismatch: {frozen_manifest}"
            )
        baseline_rows: dict[str, int] = {}
        for kind in baseline_kinds:
            entry = frozen_tables[kind]
            baseline_path = frozen_root / str(
                entry.get("baseline_file", "")
            )
            reference_path = frozen_root / str(
                entry.get("size_reference_file", "")
            )
            rows = int(entry.get("baseline_rows", 0))
            if (
                rows <= 0
                or not baseline_path.is_file()
                or not reference_path.is_file()
                or file_sha256(baseline_path)
                != entry.get("baseline_sha256")
                or file_sha256(reference_path)
                != entry.get("size_reference_sha256")
            ):
                raise ValueError(
                    f"frozen historical baseline artifact mismatch: {kind}/{window_id}"
                )
            baseline_rows[kind] = rows
        for kind in excluded_kinds:
            for suffix in (".parquet", "_size_references.parquet"):
                if (frozen_root / f"{kind}{suffix}").exists():
                    raise ValueError(
                        f"excluded frozen historical baseline exists: {kind}/{window_id}"
                    )

        bucket_root = (
            root
            / "derived_day_buckets"
            / "formal_derived_day_buckets_v1"
            / window.output_token
        )
        bucket_manifests = sorted(bucket_root.glob("date=*/manifest.json"))
        day_bucket_source = "target_output"
        declared_day_bucket_evidence: list[dict[str, object]] = []
        if not bucket_manifests:
            runtime_manifest = root / "RUNTIME_BUNDLE.json"
            if runtime_manifest.is_file():
                runtime_payload = json.loads(
                    runtime_manifest.read_text(encoding="utf-8")
                )
                declared_days = runtime_payload.get("source_day_manifests")
                source_root = Path(
                    str(runtime_payload.get("source_output_root", ""))
                ).expanduser().resolve()
                if (
                    runtime_payload.get("schema_version")
                    != "formal_response_runtime_bundle_v1"
                    or runtime_payload.get("status") != "complete"
                    or runtime_payload.get("contains_derived_day_buckets")
                    is not False
                    or runtime_payload.get("copied_source_day_bucket_files")
                    != 0
                    or runtime_payload.get("factor_window_id") != window_id
                    or runtime_payload.get("factor_window_token")
                    != window.output_token
                    or runtime_payload.get("required_baseline_kinds")
                    != list(baseline_kinds)
                    or runtime_payload.get("source_dates")
                    != list(expected_dates)
                    or not isinstance(declared_days, list)
                    or len(declared_days) != len(expected_dates)
                    or not source_root.is_dir()
                ):
                    raise ValueError(
                        "runtime-bundle historical day-bucket contract mismatch: "
                        f"{window_id}"
                    )
                selected_kinds = expected_fragments | {"calibration_sufficient"}
                for day, record in zip(
                    expected_dates, declared_days, strict=True
                ):
                    if not isinstance(record, Mapping):
                        raise ValueError(
                            "runtime-bundle historical day-bucket record "
                            f"is invalid: {day}"
                        )
                    expected_path = (
                        source_root
                        / "derived_day_buckets"
                        / "formal_derived_day_buckets_v1"
                        / window.output_token
                        / f"date={day}"
                        / "manifest.json"
                    ).resolve()
                    declared_path = Path(
                        str(record.get("manifest_path", ""))
                    ).expanduser().resolve()
                    if (
                        record.get("date") != day
                        or declared_path != expected_path
                        or not declared_path.is_file()
                        or file_sha256(declared_path)
                        != record.get("manifest_sha256")
                        or set(record.get("selected_component_kinds", ()))
                        != selected_kinds
                    ):
                        raise ValueError(
                            "runtime-bundle historical day-bucket identity "
                            f"mismatch: {day}"
                        )
                    bucket_manifests.append(declared_path)
                    declared_day_bucket_evidence.append(
                        {
                            "date": day,
                            "path": str(declared_path),
                            "sha256": file_sha256(declared_path),
                        }
                    )
                day_bucket_source = "runtime_bundle_source_manifests"
        observed_dates = tuple(
            path.parent.name.removeprefix("date=")
            for path in bucket_manifests
        )
        if observed_dates != expected_dates:
            raise ValueError(
                f"historical day-bucket date inventory mismatch: {window_id}"
            )
        for path in bucket_manifests:
            payload = json.loads(path.read_text(encoding="utf-8"))
            metadata = payload.get("metadata")
            if not isinstance(metadata, Mapping):
                raise ValueError(f"day-bucket metadata is missing: {path}")
            kinds = set(metadata.get("kinds", ()))
            entries = metadata.get("entries")
            if (
                not isinstance(entries, Mapping)
                or not expected_fragments.issubset(kinds)
                or not expected_fragments.issubset(entries)
                or excluded_fragments.intersection(kinds)
                or excluded_fragments.intersection(entries)
            ):
                raise ValueError(
                    f"historical day-bucket observation inventory mismatch: {path}"
                )
        for fragment_kind in excluded_fragments:
            if any(bucket_root.rglob(fragment_kind)):
                raise ValueError(
                    f"excluded historical fragment directory exists: "
                    f"{fragment_kind}/{window_id}"
                )
        windows[window_id] = {
            "factor_window_token": window.output_token,
            "observation_manifest": str(observation_manifest),
            "observation_manifest_sha256": file_sha256(observation_manifest),
            "observation_rows": observation_rows,
            "frozen_manifest": str(frozen_manifest),
            "frozen_manifest_sha256": file_sha256(frozen_manifest),
            "baseline_rows": baseline_rows,
            "day_bucket_dates": list(observed_dates),
            "day_bucket_source": day_bucket_source,
            "declared_day_bucket_manifests": declared_day_bucket_evidence,
        }
    return {
        "status": "complete",
        "baseline_kinds": list(baseline_kinds),
        "excluded_baseline_kinds": list(excluded_kinds),
        "baseline_kind_status": expected_kind_status,
        "dependency_source": "study_active_scorer_registry",
        "cancel_observations_generated": False,
        "lifetime_observations_generated": False,
        "response_observations_generated": False,
        "cancel_intensity_baseline_generated": False,
        "lifetime_baseline_generated": False,
        "response_latency_baseline_generated": False,
        "windows": windows,
    }


def calibration_handoff_evidence(
    study_config: str | Path,
    output_root: str | Path,
    *,
    revision: str,
    execution_revision: str | None = None,
) -> dict[str, object]:
    """Validate the immutable source-to-target intraday calibration handoff."""

    config = load_formal_study(study_config)
    root = Path(output_root).expanduser().resolve()
    path = root / "CALIBRATION_HANDOFF.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") in (
        "intraday_calibration_handoff_v2",
        "intraday_interval_calibration_handoff_v3",
        "intraday_interval_calibration_handoff_v4",
    ):
        return _runtime_bundle_calibration_handoff_evidence(
            config=config,
            root=root,
            path=path,
            payload=payload,
            revision=revision,
            execution_revision=execution_revision,
        )
    if (
        payload.get("schema_version") != "formal-calibration-handoff-v1"
        or payload.get("status") != "complete"
        or payload.get("scope_change_reason")
        != "scope_narrowed_to_intraday_only_without_interrupting_calibration"
        or payload.get("calibration_execution_scope")
        != "dual_window_already_in_progress"
        or payload.get("formal_result_scope") != "intraday_only"
    ):
        raise ValueError("calibration handoff scope contract mismatch")
    source = payload.get("source")
    target = payload.get("target")
    imports = payload.get("imports")
    excluded = payload.get("interday_calibration_artifacts")
    if not all(
        isinstance(value, Mapping)
        for value in (source, target, imports, excluded)
    ):
        raise ValueError("calibration handoff sections are missing")
    guard = source.get("guard")
    if (
        not isinstance(guard, Mapping)
        or guard.get("natural_completion") is not True
        or guard.get("exit_code") != 0
        or guard.get("termination_reason") is not None
        or guard.get("guard_error") is not None
    ):
        raise ValueError("source calibration did not finish naturally")
    if (
        target.get("revision") != revision
        or target.get("business_revision", target.get("revision"))
        != revision
        or target.get("execution_revision", target.get("revision"))
        != (execution_revision or revision)
        or Path(str(target.get("output_root", ""))).resolve() != root
        or target.get("study_config_hash") != config.config_hash
    ):
        raise ValueError("calibration handoff target identity mismatch")
    scope_inventory = target.get("study_inventory")
    if not isinstance(scope_inventory, Mapping) or dict(
        scope_inventory
    ) != _scope_inventory_payload(config):
        raise ValueError("calibration handoff study inventory mismatch")
    if (
        imports.get("window_id") != "open3m_v1"
        or imports.get("window_token") != "win_0930_0933"
        or int(imports.get("artifact_count", 0)) <= 0
        or excluded.get("status") != "excluded"
        or excluded.get("reason") != "not_selected_by_final_study_scope"
        or excluded.get("imported") is not False
    ):
        raise ValueError("calibration handoff imported an invalid window scope")
    expected_dates = tuple(
        day.date().isoformat()
        for day in pd.date_range(
            config.calibration.start,
            config.calibration.end,
            freq="D",
        )
    )
    dates = imports.get("dates")
    if not isinstance(dates, list) or tuple(
        str(value.get("date")) for value in dates if isinstance(value, Mapping)
    ) != expected_dates:
        raise ValueError("calibration handoff date coverage mismatch")
    intraday_link = (
        root
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / "win_0930_0933"
    )
    interday_path = (
        root
        / "derived_day_buckets"
        / "formal_derived_day_buckets_v1"
        / "win_0930_1030"
    )
    if not intraday_link.is_symlink() or interday_path.exists():
        raise ValueError("calibration handoff symlink scope mismatch")
    if not (root / "calibration" / "liquidity").is_symlink():
        raise ValueError("calibration liquidity handoff is not an audited symlink")
    return {
        "status": "complete",
        "path": str(path),
        "sha256": file_sha256(path),
        "source_run_id": source.get("run_id"),
        "source_revision": source.get("revision"),
        "source_registry_hash": source.get("effective_registry_hash"),
        "source_config_hash": source.get("study_config_hash"),
        "source_window_id": source.get("window_id"),
        "source_window_token": source.get("window_token"),
        "source_date_coverage": list(expected_dates),
        "source_calibration_natural_completion": True,
        "source_scope_boundary": {
            "path": source.get("scope_boundary_path"),
            "sha256": source.get("scope_boundary_sha256"),
        },
        "imported_artifact_count": imports.get("artifact_count"),
        "target_revision": target.get("revision"),
        "target_execution_revision": target.get(
            "execution_revision", target.get("revision")
        ),
        "target_study_inventory": dict(scope_inventory),
        "interday_calibration_artifacts": dict(excluded),
    }


def _interval_liquidity_projection_evidence(
    *,
    root: Path,
    source_liquidity: Path,
    payload: Mapping[str, object],
    revision: str,
) -> dict[str, object]:
    container = payload.get("liquidity_projection")
    if not isinstance(container, Mapping):
        raise ValueError("interval liquidity projection evidence is missing")
    target_root = root / "calibration" / "liquidity"
    manifest_path = Path(
        str(container.get("manifest", ""))
    ).expanduser().resolve()
    if (
        target_root.is_symlink()
        or not target_root.is_dir()
        or manifest_path != (target_root / "MANIFEST.json").resolve()
        or not manifest_path.is_file()
        or file_sha256(manifest_path) != container.get("manifest_sha256")
    ):
        raise ValueError("interval liquidity projection manifest mismatch")
    evidence = json.loads(manifest_path.read_text(encoding="utf-8"))
    if container.get("evidence") != evidence:
        raise ValueError("interval liquidity projection evidence changed")

    contract_record = evidence.get("interval_contract")
    if not isinstance(contract_record, Mapping):
        raise ValueError("interval liquidity projection contract is missing")
    contract_path = Path(
        str(contract_record.get("path", ""))
    ).expanduser().resolve()
    if (
        not contract_path.is_file()
        or file_sha256(contract_path) != contract_record.get("sha256")
    ):
        raise ValueError("interval liquidity projection contract changed")
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    dates = tuple(str(value) for value in contract.get("trading_dates", ()))
    if (
        evidence.get("schema_version")
        != "intraday_interval_liquidity_projection_v1"
        or evidence.get("status") != "complete"
        or evidence.get("projection_rule")
        != "repeat_frozen_calibration_week_membership_by_accepted_date"
        or evidence.get("business_semantics_changed") is not False
        or evidence.get("parameter_recalibration") is not False
        or evidence.get("return_labels_read") is not False
        or contract.get("schema_version")
        not in {
            "formal-intraday-interval-extension-v1",
            "formal-intraday-interval-extension-v2",
        }
        or contract.get("status") != "accepted"
        or contract.get("business_revision") != revision
        or contract.get("business_semantics_changed") is not False
        or contract.get("parameter_recalibration") is not False
        or contract.get("factor_selection") is not False
        or not dates
        or dates != tuple(sorted(set(dates)))
        or contract.get("trading_date_count") != len(dates)
        or contract.get("trading_dates_sha256") != dates_sha256(dates)
        or evidence.get("trading_date_count") != len(dates)
        or evidence.get("trading_dates_sha256") != dates_sha256(dates)
        or Path(
            str(evidence.get("source_liquidity_root", ""))
        ).expanduser().resolve()
        != source_liquidity
        or Path(
            str(evidence.get("target_liquidity_root", ""))
        ).expanduser().resolve()
        != target_root.resolve()
    ):
        raise ValueError("interval liquidity projection identity mismatch")

    source_manifest_path = source_liquidity / "MANIFEST.json"
    source_membership_path = (
        source_liquidity
        / "liquidity_group_2026q2_calibweek_v1.parquet"
    )
    source_mapping_path = (
        source_liquidity / "liquidity_group_2026q2_dates_v1.parquet"
    )
    target_membership_path = (
        target_root / "liquidity_group_2026q2_calibweek_v1.parquet"
    )
    target_mapping_path = (
        target_root / "liquidity_group_2026q2_dates_v1.parquet"
    )

    def validate_record(
        key: str,
        expected: Path,
        *,
        require_symlink: bool = False,
    ) -> Mapping[str, object]:
        record = evidence.get(key)
        if not isinstance(record, Mapping):
            raise ValueError(
                f"interval liquidity projection {key} is missing"
            )
        recorded_path = Path(
            str(record.get("path", ""))
        ).expanduser().absolute()
        if (
            recorded_path != expected.absolute()
            or not expected.is_file()
            or expected.stat().st_size != record.get("bytes")
            or file_sha256(expected) != record.get("sha256")
            or (require_symlink and not expected.is_symlink())
        ):
            raise ValueError(
                f"interval liquidity projection artifact mismatch: {key}"
            )
        return record

    source_manifest_record = validate_record(
        "source_manifest", source_manifest_path
    )
    source_membership_record = validate_record(
        "source_membership", source_membership_path
    )
    source_mapping_record = validate_record(
        "source_mapping", source_mapping_path
    )
    target_membership_record = validate_record(
        "target_membership",
        target_membership_path,
        require_symlink=True,
    )
    target_mapping_record = validate_record(
        "target_mapping", target_mapping_path
    )
    if (
        target_membership_path.resolve() != source_membership_path.resolve()
        or Path(
            str(target_membership_record.get("resolved_path", ""))
        ).expanduser().resolve()
        != source_membership_path.resolve()
    ):
        raise ValueError("interval liquidity membership link mismatch")

    source_manifest = json.loads(
        source_manifest_path.read_text(encoding="utf-8")
    )
    if (
        source_manifest.get("schema_version")
        != "liquidity-group-2026q2-calibweek-v1"
        or source_manifest.get("return_labels_read") is not False
        or source_manifest.get("membership_file_sha256")
        != source_membership_record.get("sha256")
        or source_manifest.get("evaluation_mapping_file_sha256")
        != source_mapping_record.get("sha256")
        or evidence.get("frozen_group_counts")
        != source_manifest.get("group_counts")
        or evidence.get("frozen_q1") != source_manifest.get("q1")
        or evidence.get("frozen_q2") != source_manifest.get("q2")
    ):
        raise ValueError("interval liquidity frozen provenance mismatch")

    columns = [
        "date",
        "code",
        "liquidity_group",
        "turnover_rate_median",
        "n_valid_dates",
        "unobservable_reason",
    ]
    membership_columns = columns[1:]
    membership = pd.read_parquet(source_membership_path)
    source_mapping = pd.read_parquet(source_mapping_path)
    target_mapping = pd.read_parquet(target_mapping_path)
    if (
        not set(membership_columns).issubset(membership.columns)
        or list(source_mapping.columns) != columns
        or list(target_mapping.columns) != columns
        or membership.empty
        or membership["code"].duplicated().any()
        or source_mapping.duplicated(["date", "code"]).any()
        or target_mapping.duplicated(["date", "code"]).any()
    ):
        raise ValueError("interval liquidity projection table is invalid")
    membership = membership.copy()
    membership["code"] = membership["code"].astype(str).str.zfill(6)
    membership = membership.sort_values(
        "code", kind="mergesort"
    ).reset_index(drop=True)
    source_mapping = source_mapping.copy()
    target_mapping = target_mapping.copy()
    for frame in (source_mapping, target_mapping):
        frame["date"] = frame["date"].astype(str)
        frame["code"] = frame["code"].astype(str).str.zfill(6)
        frame.sort_values(
            ["date", "code"], kind="mergesort", inplace=True
        )
        frame.reset_index(drop=True, inplace=True)
    source_dates = tuple(sorted(source_mapping["date"].unique()))
    target_dates = tuple(sorted(target_mapping["date"].unique()))
    overlap_dates = tuple(value for value in source_dates if value in dates)
    if (
        target_dates != dates
        or not overlap_dates
        or source_membership_record.get("row_count") != len(membership)
        or target_membership_record.get("row_count") != len(membership)
        or source_mapping_record.get("row_count") != len(source_mapping)
        or source_mapping_record.get("date_count") != len(source_dates)
        or target_mapping_record.get("row_count") != len(target_mapping)
        or target_mapping_record.get("date_count") != len(dates)
        or len(target_mapping) != len(dates) * len(membership)
        or evidence.get("source_overlap_date_count") != len(overlap_dates)
        or evidence.get("source_overlap_dates_sha256")
        != dates_sha256(overlap_dates)
        or evidence.get("source_overlap_rows_identical") is not True
    ):
        raise ValueError("interval liquidity projection coverage mismatch")

    expected = pd.MultiIndex.from_product(
        [dates, membership["code"].astype(str)],
        names=["date", "code"],
    ).to_frame(index=False)
    expected = expected.merge(
        membership[membership_columns],
        on="code",
        how="left",
        validate="many_to_one",
    ).sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)
    expected = expected[columns]
    source_overlap = source_mapping.loc[
        source_mapping["date"].isin(overlap_dates)
    ].reset_index(drop=True)
    target_overlap = target_mapping.loc[
        target_mapping["date"].isin(overlap_dates)
    ].reset_index(drop=True)
    try:
        pd.testing.assert_frame_equal(
            target_mapping,
            expected,
            check_dtype=True,
            check_like=False,
        )
        pd.testing.assert_frame_equal(
            target_overlap,
            source_overlap,
            check_dtype=True,
            check_like=False,
        )
    except AssertionError as exc:
        raise ValueError(
            "interval liquidity projection changes frozen values"
        ) from exc
    return {
        "schema_version": evidence["schema_version"],
        "status": "complete",
        "manifest": str(manifest_path),
        "manifest_sha256": file_sha256(manifest_path),
        "interval_contract": {
            "path": str(contract_path),
            "sha256": file_sha256(contract_path),
        },
        "source_membership": dict(source_membership_record),
        "source_mapping": dict(source_mapping_record),
        "target_mapping": dict(target_mapping_record),
        "trading_date_count": len(dates),
        "trading_dates_sha256": dates_sha256(dates),
        "source_overlap_date_count": len(overlap_dates),
        "source_overlap_rows_identical": True,
        "parameter_recalibration": False,
        "return_labels_read": False,
    }


def _interval_reference_publication_contract(
    *,
    declaration: Mapping[str, object],
    target_reference: Path,
    output_root: Path,
) -> dict[str, object]:
    mode = declaration.get("mode")
    declared_root = Path(
        str(declaration.get("root", ""))
    ).expanduser().resolve()
    if mode == "fresh_interval_reference":
        if (
            target_reference.is_symlink()
            or not target_reference.is_dir()
            or declared_root != target_reference.resolve()
        ):
            raise ValueError("fresh interval reference publication mismatch")
        return {
            "mode": mode,
            "expected_guard_script": "scripts/run_l1_fetch.py",
            "reference_seed_import": None,
            "source_artifacts_immutable": False,
        }
    if mode != "immutable_completed_interval_reference_seed":
        raise ValueError("interval reference publication mode mismatch")
    seed_declaration = declaration.get("reference_seed_import")
    seed_path = Path(
        str(
            seed_declaration.get("path", "")
            if isinstance(seed_declaration, Mapping)
            else ""
        )
    ).expanduser().resolve()
    if not isinstance(seed_declaration, Mapping) or not seed_path.is_file():
        raise ValueError("immutable reference seed declaration is missing")
    seed = json.loads(seed_path.read_text(encoding="utf-8"))
    source_output_root = Path(
        str(seed_declaration.get("source_output_root", ""))
    ).expanduser().resolve()
    declared_source_root = source_output_root / "anchors" / "raw" / "reference"
    coverage = seed.get("coverage")
    links = seed.get("links")
    reference_links = (
        [
            record
            for record in links
            if isinstance(record, Mapping)
            and record.get("kind") == "directory"
            and Path(str(record.get("target", ""))).resolve()
            == target_reference.resolve(strict=False)
        ]
        if isinstance(links, list)
        else []
    )
    expected_seed_path = output_root / "REFERENCE_SEED_IMPORT.json"
    if (
        not target_reference.is_symlink()
        or not target_reference.is_dir()
        or declared_root != target_reference.resolve()
        or declared_root != declared_source_root.resolve()
        or seed_path != expected_seed_path.resolve()
        or file_sha256(seed_path) != seed_declaration.get("sha256")
        or seed_declaration.get("publication_mode")
        != "absolute_symlink_no_clobber"
        or seed.get("schema_version")
        != "intraday-reference-seed-import-v1"
        or seed.get("status") != "complete"
        or seed.get("publication_mode")
        != "absolute_symlink_no_clobber"
        or Path(str(seed.get("source_output_root", ""))).resolve()
        != source_output_root
        or Path(str(seed.get("target_output_root", ""))).resolve()
        != output_root.resolve()
        or source_output_root == output_root.resolve()
        or source_output_root in output_root.resolve().parents
        or output_root.resolve() in source_output_root.parents
        or not isinstance(coverage, Mapping)
        or coverage.get("requested_start") != "2025-01-02"
        or coverage.get("requested_end")
        != declaration.get("latest_complete_date")
        or len(reference_links) != 1
        or Path(str(reference_links[0].get("source", ""))).resolve()
        != declared_root
        or reference_links[0].get("target_is_absolute_symlink") is not True
    ):
        raise ValueError("immutable reference seed publication mismatch")
    return {
        "mode": mode,
        "expected_guard_script": "scripts/import_intraday_reference_seed.py",
        "reference_seed_import": {
            "path": str(seed_path),
            "sha256": file_sha256(seed_path),
            "source_output_root": str(source_output_root),
            "publication_mode": "absolute_symlink_no_clobber",
        },
        "source_artifacts_immutable": True,
    }


def _runtime_bundle_calibration_handoff_evidence(
    *,
    config,
    root: Path,
    path: Path,
    payload: Mapping[str, object],
    revision: str,
    execution_revision: str | None = None,
) -> dict[str, object]:
    """Validate the feasibility pipeline's audited open3m-only handoff."""

    schema_version = payload.get("schema_version")
    interval_mode = schema_version in (
        "intraday_interval_calibration_handoff_v3",
        "intraday_interval_calibration_handoff_v4",
    )
    liquidity_projection_mode = (
        schema_version == "intraday_interval_calibration_handoff_v4"
    )
    if schema_version not in (
        "intraday_calibration_handoff_v2",
        "intraday_interval_calibration_handoff_v3",
        "intraday_interval_calibration_handoff_v4",
    ):
        raise ValueError("runtime-bundle calibration handoff schema mismatch")
    source = payload.get("source")
    imports = payload.get("imports")
    excluded = payload.get("interday_calibration_artifacts")
    if not all(
        isinstance(value, Mapping)
        for value in (source, imports, excluded)
    ):
        raise ValueError("runtime-bundle calibration handoff sections are missing")
    if (
        payload.get("status") != "complete"
        or payload.get("revision") != revision
        or (
            interval_mode
            and payload.get("business_revision") != revision
        )
        or (
            interval_mode
            and payload.get("execution_revision")
            != (execution_revision or revision)
        )
        or payload.get("return_labels_read") is not False
        or imports.get("window_id") != "open3m_v1"
        or imports.get("window_token") != "win_0930_0933"
        or excluded.get("imported") is not False
    ):
        raise ValueError("runtime-bundle calibration handoff contract mismatch")

    source_run_id = str(source.get("run_id", ""))
    source_revision = str(source.get("revision", ""))
    source_root = Path(str(source.get("output_root", ""))).expanduser().resolve()
    if (
        not source_run_id
        or len(source_revision) != 40
        or any(value not in "0123456789abcdef" for value in source_revision)
        or not source_root.is_dir()
    ):
        raise ValueError("runtime-bundle calibration source identity mismatch")

    runtime_root = Path(
        str(imports.get("runtime_bundle", ""))
    ).expanduser().resolve()
    runtime_manifest_path = runtime_root / "RUNTIME_BUNDLE.json"
    if (
        not runtime_manifest_path.is_file()
        or file_sha256(runtime_manifest_path)
        != imports.get("runtime_manifest_sha256")
    ):
        raise ValueError("runtime-bundle calibration manifest hash mismatch")
    runtime = json.loads(runtime_manifest_path.read_text(encoding="utf-8"))
    runtime_files = runtime.get("runtime_files")
    if (
        runtime.get("schema_version") != "formal_response_runtime_bundle_v1"
        or runtime.get("status") != "complete"
        or runtime.get("target_revision") != revision
        or runtime.get("source_run_id") != source_run_id
        or runtime.get("source_revision") != source_revision
        or Path(str(runtime.get("source_output_root", ""))).resolve()
        != source_root
        or runtime.get("pending_parameter_set_count") != 0
        or runtime.get("pending_calibration_specification_count") != 0
        or not isinstance(runtime_files, list)
        or runtime.get("runtime_file_count") != len(runtime_files)
        or len(runtime_files) != 5
    ):
        raise ValueError("runtime-bundle calibration identity mismatch")
    runtime_bytes = 0
    for record in runtime_files:
        if not isinstance(record, Mapping):
            raise ValueError("runtime-bundle file inventory is invalid")
        relative = Path(str(record.get("relative_path", "")))
        artifact = (runtime_root / relative).resolve()
        if (
            relative.is_absolute()
            or not artifact.is_relative_to(runtime_root)
            or not artifact.is_file()
            or artifact.stat().st_size != record.get("bytes")
            or file_sha256(artifact) != record.get("sha256")
        ):
            raise ValueError(f"runtime-bundle artifact mismatch: {artifact}")
        runtime_bytes += artifact.stat().st_size
    if runtime_bytes != runtime.get("runtime_bytes"):
        raise ValueError("runtime-bundle byte count mismatch")

    frozen = runtime.get("source_frozen_parameters")
    frozen_path = Path(
        str(frozen.get("path", ""))
        if isinstance(frozen, Mapping)
        else ""
    ).expanduser().resolve()
    if (
        not isinstance(frozen, Mapping)
        or frozen.get("sha256") != payload.get("frozen_parameter_sha256")
        or not frozen_path.is_file()
        or file_sha256(frozen_path) != frozen.get("sha256")
        or frozen_path.parent
        != Path(
            str(payload.get("frozen_parameters_root", ""))
        ).expanduser().resolve()
    ):
        raise ValueError("runtime-bundle frozen parameter identity mismatch")
    source_run_root = source_root.parent
    run_manifest_path = source_run_root / "RUN_MANIFEST.json"
    task_result_path = source_run_root / "SERVER_TASK_RESULT.json"
    pointer = source_run_root / "guards" / "formal.manifest_path"
    run_manifest = json.loads(run_manifest_path.read_text(encoding="utf-8"))
    task_result = json.loads(task_result_path.read_text(encoding="utf-8"))
    guard_manifest_path = Path(
        pointer.read_text(encoding="utf-8").strip()
    ).expanduser().resolve()
    guard = json.loads(guard_manifest_path.read_text(encoding="utf-8"))
    watchdog = guard.get("watchdog")
    if (
        run_manifest.get("task") != "five_day_kernel_calibration"
        or run_manifest.get("business_revision") != source_revision
        or Path(str(run_manifest.get("output_root", ""))).resolve()
        != source_run_root
        or task_result.get("status") != "complete"
        or task_result.get("task") != "five_day_kernel_calibration"
        or task_result.get("revision") != source_revision
        or guard.get("git_revision") != source_revision
        or guard.get("exit_code") != 0
        or guard.get("termination_reason") is not None
        or guard.get("guard_error") not in (None, "")
        or not isinstance(watchdog, Mapping)
        or watchdog.get("triggered") is not False
    ):
        raise ValueError("runtime-bundle source calibration did not finish naturally")

    liquidity_link = root / "calibration" / "liquidity"
    source_liquidity = source_root / "calibration" / "liquidity"
    liquidity_projection_evidence: dict[str, object] | None = None
    if not liquidity_projection_mode and (
        not liquidity_link.is_symlink()
        or liquidity_link.resolve() != source_liquidity.resolve()
    ):
        raise ValueError("runtime-bundle liquidity handoff target mismatch")
    liquidity_artifacts = runtime.get("source_liquidity_artifacts")
    if not isinstance(liquidity_artifacts, list) or not liquidity_artifacts:
        raise ValueError("runtime-bundle liquidity inventory is missing")
    for record in liquidity_artifacts:
        if not isinstance(record, Mapping):
            raise ValueError("runtime-bundle liquidity inventory is invalid")
        artifact = Path(str(record.get("path", ""))).expanduser().resolve()
        if (
            not artifact.is_relative_to(source_liquidity.resolve())
            or not artifact.is_file()
            or artifact.stat().st_size != record.get("bytes")
            or file_sha256(artifact) != record.get("sha256")
        ):
            raise ValueError(
                f"runtime-bundle liquidity artifact mismatch: {artifact}"
            )
    if liquidity_projection_mode:
        liquidity_projection_evidence = (
            _interval_liquidity_projection_evidence(
                root=root,
                source_liquidity=source_liquidity.resolve(),
                payload=payload,
                revision=revision,
            )
        )
    reference = runtime.get("source_reference")
    target_reference = root / "anchors" / "raw" / "reference"
    if not isinstance(reference, Mapping):
        raise ValueError("runtime-bundle reference inventory is missing")
    reference_artifacts = reference.get("artifacts")
    if not isinstance(reference_artifacts, list) or not reference_artifacts:
        raise ValueError("runtime-bundle reference inventory is missing")
    inherited_reference_root = Path(
        str(reference.get("resolved_path", ""))
    ).resolve()
    for record in reference_artifacts:
        if not isinstance(record, Mapping):
            raise ValueError("runtime-bundle reference inventory is invalid")
        artifact = Path(str(record.get("path", ""))).expanduser().resolve()
        if (
            not artifact.is_relative_to(inherited_reference_root)
            or not artifact.is_file()
            or artifact.stat().st_size != record.get("bytes")
            or file_sha256(artifact) != record.get("sha256")
        ):
            raise ValueError(
                f"runtime-bundle reference artifact mismatch: {artifact}"
            )
    target_reference_evidence: dict[str, object]
    inherited_handoff_evidence: dict[str, object] | None = None
    if interval_mode:
        reference_latest_complete_date = str(
            payload.get("reference_latest_complete_date", "")
        )
        panel_ready_end = str(payload.get("panel_ready_end", ""))
        try:
            reference_latest_timestamp = pd.Timestamp(
                reference_latest_complete_date
            )
            panel_ready_timestamp = pd.Timestamp(panel_ready_end)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "interval handoff date provenance is invalid"
            ) from exc
        if (
            not reference_latest_complete_date
            or not panel_ready_end
            or panel_ready_timestamp > reference_latest_timestamp
        ):
            raise ValueError("interval handoff date provenance mismatch")
        inherited = payload.get("inherited_handoff")
        if not isinstance(inherited, Mapping):
            raise ValueError("interval inherited handoff evidence is missing")
        inherited_path = Path(
            str(inherited.get("path", ""))
        ).expanduser().resolve()
        if (
            not inherited_path.is_file()
            or file_sha256(inherited_path) != inherited.get("sha256")
            or inherited.get("schema_version")
            != "intraday_calibration_handoff_v2"
        ):
            raise ValueError("interval inherited handoff changed")
        inherited_payload = json.loads(
            inherited_path.read_text(encoding="utf-8")
        )
        inherited_handoff_evidence = (
            _runtime_bundle_calibration_handoff_evidence(
                config=config,
                root=inherited_path.parent,
                path=inherited_path,
                payload=inherited_payload,
                revision=revision,
            )
        )
        if inherited.get("evidence") != inherited_handoff_evidence:
            raise ValueError("interval inherited handoff evidence mismatch")
        fresh = payload.get("target_reference")
        if not isinstance(fresh, Mapping):
            raise ValueError("fresh interval reference evidence is missing")
        publication = _interval_reference_publication_contract(
            declaration=fresh,
            target_reference=target_reference,
            output_root=root,
        )
        validation_path = Path(
            str(fresh.get("validation_path", ""))
        ).expanduser().resolve()
        guard = fresh.get("guard")
        artifacts = fresh.get("artifacts")
        if (
            not validation_path.is_file()
            or file_sha256(validation_path)
            != fresh.get("validation_sha256")
            or not isinstance(guard, Mapping)
            or not isinstance(artifacts, list)
            or len(artifacts) != 3
            or fresh.get("latest_complete_date")
            != reference_latest_complete_date
        ):
            raise ValueError("fresh interval reference identity mismatch")
        validation = json.loads(validation_path.read_text(encoding="utf-8"))
        if (
            validation.get("passed") is not True
            or validation.get("generation_count") != 1
            or Path(str(validation.get("output_root", ""))).resolve()
            != root
            or Path(str(validation.get("reference_root", ""))).resolve()
            != target_reference.resolve()
        ):
            raise ValueError("fresh interval reference validation mismatch")
        validation_datasets = validation.get("datasets")
        if not isinstance(validation_datasets, Mapping) or any(
            not isinstance(validation_datasets.get(name), Mapping)
            or validation_datasets[name].get("date_max")
            != reference_latest_complete_date
            for name in (
                "daily_price",
                "daily_price_adjusted",
                "st_status",
            )
        ):
            raise ValueError("fresh interval reference date coverage mismatch")
        guard_pointer = Path(
            str(guard.get("pointer", ""))
        ).expanduser().resolve()
        guard_manifest = Path(
            str(guard.get("manifest", ""))
        ).expanduser().resolve()
        if (
            not guard_pointer.is_file()
            or file_sha256(guard_pointer) != guard.get("pointer_sha256")
            or not guard_manifest.is_file()
            or file_sha256(guard_manifest) != guard.get("manifest_sha256")
        ):
            raise ValueError("fresh interval reference guard changed")
        guard_payload = json.loads(
            guard_manifest.read_text(encoding="utf-8")
        )
        guard_argv = guard_payload.get("argv")
        watchdog = guard_payload.get("watchdog")
        if (
            not isinstance(guard_argv, list)
            or publication["expected_guard_script"] not in guard_argv
            or guard_payload.get("git_revision")
            != (execution_revision or revision)
            or guard_payload.get("exit_code") != 0
            or guard_payload.get("termination_reason") is not None
            or guard_payload.get("guard_error") not in (None, "")
            or not isinstance(watchdog, Mapping)
            or watchdog.get("triggered") is not False
        ):
            raise ValueError("fresh interval reference guard mismatch")
        seed_import = publication.get("reference_seed_import")
        if publication["source_artifacts_immutable"] and (
            not isinstance(seed_import, Mapping)
            or _argv_option(guard_argv, "--target-output-root")
            != str(root)
            or Path(
                str(_argv_option(guard_argv, "--json-output") or "")
            ).resolve()
            != Path(str(seed_import["path"])).resolve()
            or _argv_option(guard_argv, "--requested-start")
            != "2025-01-02"
            or _argv_option(guard_argv, "--requested-end")
            != reference_latest_complete_date
        ):
            raise ValueError("immutable reference seed guard mismatch")
        observed_names: set[str] = set()
        for record in artifacts:
            if not isinstance(record, Mapping):
                raise ValueError("fresh interval reference inventory is invalid")
            name = str(record.get("name", ""))
            artifact = target_reference / name
            if (
                name not in {
                    "manifest.md",
                    "batch_manifest.jsonl",
                    "preflight.parquet",
                }
                or not artifact.is_file()
                or Path(str(record.get("path", ""))).resolve()
                != artifact.resolve()
                or artifact.stat().st_size != record.get("bytes")
                or file_sha256(artifact) != record.get("sha256")
            ):
                raise ValueError(
                    f"fresh interval reference artifact mismatch: {artifact}"
                )
            observed_names.add(name)
        if observed_names != {
            "manifest.md",
            "batch_manifest.jsonl",
            "preflight.parquet",
        }:
            raise ValueError("fresh interval reference inventory mismatch")
        target_reference_evidence = {
            "mode": publication["mode"],
            "root": str(target_reference.resolve()),
            "validation_path": str(validation_path),
            "validation_sha256": file_sha256(validation_path),
            "latest_complete_date": fresh.get("latest_complete_date"),
            "guard_pointer": str(guard_pointer),
            "guard_pointer_sha256": file_sha256(guard_pointer),
            "guard_manifest": str(guard_manifest),
            "guard_manifest_sha256": file_sha256(guard_manifest),
            "artifacts": list(artifacts),
            "source_artifacts_immutable": publication[
                "source_artifacts_immutable"
            ],
        }
        if isinstance(seed_import, Mapping):
            target_reference_evidence["reference_seed_import"] = dict(
                seed_import
            )
    else:
        if (
            not target_reference.is_symlink()
            or target_reference.resolve() != inherited_reference_root
        ):
            raise ValueError("runtime-bundle reference handoff target mismatch")
        target_reference_evidence = {
            "mode": "inherited_calibration_reference",
            "root": str(target_reference.resolve()),
            "artifacts": list(reference_artifacts),
        }
    baseline = runtime.get("baseline_manifest")
    if not isinstance(baseline, Mapping):
        raise ValueError("runtime-bundle baseline manifest is missing")
    baseline_path = runtime_root / str(baseline.get("relative_path", ""))
    if (
        not baseline_path.is_file()
        or file_sha256(baseline_path) != baseline.get("sha256")
    ):
        raise ValueError("runtime-bundle baseline manifest hash mismatch")
    target_baseline = (
        root
        / "hist_baselines"
        / "hist_baseline_v1"
        / "win_0930_0933"
        / "frozen"
    )
    target_runtime_manifest = root / "RUNTIME_BUNDLE.json"
    if (
        not target_baseline.is_symlink()
        or target_baseline.resolve() != baseline_path.parent.resolve()
        or not target_runtime_manifest.is_symlink()
        or target_runtime_manifest.resolve() != runtime_manifest_path.resolve()
    ):
        raise ValueError("runtime-bundle target links mismatch")
    if interval_mode:
        links = payload.get("target_links")
        target_historical = (
            root / "calibration" / "open3m_v1" / "historical"
        )
        inherited_output_root = inherited_path.parent
        source_historical = (
            inherited_output_root
            / "calibration"
            / "open3m_v1"
            / "historical"
        ).resolve()
        expected_links = {
            "liquidity": str(root / "calibration" / "liquidity"),
            "baseline": str(target_baseline),
            "runtime_manifest": str(target_runtime_manifest),
            "historical": str(target_historical),
        }
        if (
            not isinstance(links, Mapping)
            or dict(links) != expected_links
            or not target_historical.is_symlink()
            or target_historical.resolve() != source_historical
        ):
            raise ValueError("interval runtime target links mismatch")
    excluded_paths = (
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
    if any(value.exists() for value in excluded_paths):
        raise ValueError("runtime-bundle handoff imported interday calibration")

    evidence = {
        "status": "complete",
        "path": str(path),
        "sha256": file_sha256(path),
        "handoff_schema_version": schema_version,
        "import_mode": "audited_runtime_bundle",
        "source_run_id": source_run_id,
        "source_revision": source_revision,
        "source_output_root": str(source_root),
        "source_calibration_natural_completion": True,
        "source_guard": {
            "pointer": str(pointer),
            "pointer_sha256": file_sha256(pointer),
            "manifest": str(guard_manifest_path),
            "manifest_sha256": file_sha256(guard_manifest_path),
            "exit_code": 0,
            "termination_reason": None,
            "guard_error": None,
            "watchdog_triggered": False,
        },
        "source_window_id": "open3m_v1",
        "source_window_token": "win_0930_0933",
        "business_revision": revision,
        "execution_revision": (
            payload.get("execution_revision")
            if interval_mode
            else revision
        ),
        "target_reference": target_reference_evidence,
        "runtime_manifest": {
            "path": str(runtime_manifest_path),
            "sha256": file_sha256(runtime_manifest_path),
            "artifact_count": len(runtime_files),
            "bytes": runtime_bytes,
        },
        "target_revision": revision,
        "target_study_inventory": _scope_inventory_payload(config),
        "interday_calibration_artifacts": dict(excluded),
    }
    if interval_mode:
        evidence["interval_dates"] = {
            "reference_latest_complete_date": (
                reference_latest_complete_date
            ),
            "panel_ready_end": panel_ready_end,
        }
    if liquidity_projection_evidence is not None:
        evidence["liquidity_projection"] = liquidity_projection_evidence
    if inherited_handoff_evidence is not None:
        evidence["inherited_handoff"] = inherited_handoff_evidence
    return evidence


def _resume_validation_exclusion_compatibility(
    *,
    validator_exclusions: object,
    observed_exclusions: object,
) -> dict[str, object]:
    legacy = frozenset(str(value) for value in validator_exclusions)
    observed = frozenset(str(value) for value in observed_exclusions)
    if (
        legacy != LEGACY_VALIDATOR_EXCLUDED_BASE_FACTORS
        or observed != RESUME_V4_EXCLUDED_BASE_FACTORS
        or observed - legacy != {"f39", "ctrl05"}
        or legacy - observed
    ):
        raise ValueError(
            "resume validation exclusion compatibility is not the "
            "approved exact v4 delta"
        )
    return {
        "schema_version": RESUME_VALIDATION_COMPATIBILITY_SCHEMA_VERSION,
        "status": "applied",
        "legacy_validator_excluded_base_factors": sorted(legacy),
        "v4_registry_excluded_base_factors": sorted(observed),
        "approved_added_base_factors": ["ctrl05", "f39"],
        "business_semantics_changed": False,
        "reason": "frozen_validator_contract_lagged_v4_registry_and_panel_path",
    }


def _resume_validation_source_compatibility(
    source: str,
) -> tuple[str, dict[str, object]]:
    original = 'root / "panel_win09300933" / "shards"'
    replacement = 'root / "panel_win0930_0933" / "shards"'
    if source.count(original) != 1 or replacement in source:
        raise ValueError(
            "frozen validator panel path compatibility is not the "
            "approved exact single-token delta"
        )
    patched = source.replace(original, replacement, 1)
    patch = "".join(
        difflib.unified_diff(
            source.splitlines(keepends=True),
            patched.splitlines(keepends=True),
            fromfile="a/scripts/validate_intraday_study_outputs.py",
            tofile="b/scripts/validate_intraday_study_outputs.py",
        )
    )
    if not patch:
        raise ValueError("frozen validator compatibility patch is empty")
    return patched, {
        "schema_version": RESUME_VALIDATION_SOURCE_PATCH_SCHEMA_VERSION,
        "status": "applied",
        "original_source_sha256": hashlib.sha256(
            source.encode("utf-8")
        ).hexdigest(),
        "patched_source_sha256": hashlib.sha256(
            patched.encode("utf-8")
        ).hexdigest(),
        "patch_sha256": hashlib.sha256(patch.encode("utf-8")).hexdigest(),
        "patch_bytes": len(patch.encode("utf-8")),
        "transformations": [
            {
                "kind": "exact_path_token_correction",
                "from": "panel_win09300933",
                "to": "panel_win0930_0933",
                "occurrences": 1,
                "business_semantics_changed": False,
            }
        ],
    }


def validate_resume_intraday_outputs(
    study_config: str | Path,
    output_root: str | Path,
    *,
    business_revision: str,
    business_validator: str | Path,
    run_dir: str | Path,
    revision_provenance: Mapping[str, object],
) -> dict[str, object]:
    validator_path = Path(business_validator).expanduser().resolve()
    if not validator_path.is_file():
        raise FileNotFoundError(validator_path)
    business_checkout = validator_path.parents[1]
    expected_relative = Path("scripts") / "validate_intraday_study_outputs.py"
    config_path = Path(study_config).expanduser().resolve()
    expected_config = (
        business_checkout
        / "因子"
        / "algobench"
        / "configs"
        / "formal_logic_intraday_feasibility_2026q2_v4.yaml"
    ).resolve()
    continuation_root = Path(run_dir).expanduser().resolve()
    if (
        validator_path.relative_to(business_checkout) != expected_relative
        or config_path != expected_config
        or not continuation_root.is_dir()
        or subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=business_checkout,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        ).stdout.strip()
        != business_revision
        or subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=business_checkout,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        ).stdout
    ):
        raise ValueError(
            "resume validation requires the clean frozen business validator"
        )
    committed = subprocess.run(
        ["git", "show", f"{business_revision}:{expected_relative.as_posix()}"],
        cwd=business_checkout,
        check=True,
        capture_output=True,
    ).stdout
    validator_sha = file_sha256(validator_path)
    if hashlib.sha256(committed).hexdigest() != validator_sha:
        raise ValueError("frozen business validator content changed")
    validator_source = validator_path.read_bytes().decode("utf-8")
    patched_source, source_patch = _resume_validation_source_compatibility(
        validator_source
    )
    if source_patch["original_source_sha256"] != validator_sha:
        raise ValueError("frozen validator source patch identity mismatch")
    validator = types.ModuleType(
        f"_sirui_business_validator_{business_revision[:12]}"
    )
    validator.__file__ = str(validator_path)
    previous_dont_write_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        exec(
            compile(patched_source, str(validator_path), "exec"),
            validator.__dict__,
        )
    finally:
        sys.dont_write_bytecode = previous_dont_write_bytecode
    config = load_formal_study(study_config)
    selection = select_study_registry(
        load_preregister_document(config.registry)
    )
    compatibility = _resume_validation_exclusion_compatibility(
        validator_exclusions=validator.EXCLUDED_BASE_FACTORS,
        observed_exclusions=selection.excluded_base_factor_ids,
    )
    validator.EXCLUDED_BASE_FACTORS = RESUME_V4_EXCLUDED_BASE_FACTORS
    payload = validator.validate_outputs(
        output_root=output_root,
        study_config=study_config,
        revision=business_revision,
    )
    if subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=business_checkout,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout:
        raise ValueError("frozen business validator checkout became dirty")
    if (
        payload.get("status") != "complete"
        or payload.get("revision") != business_revision
    ):
        raise ValueError("resume intraday validation did not complete")
    effective_provenance = {
        **dict(revision_provenance),
        "compatibility": {
            **dict(
                revision_provenance.get("compatibility", {})
                if isinstance(
                    revision_provenance.get("compatibility"), Mapping
                )
                else {}
            ),
            "patch_sha256": source_patch["patch_sha256"],
        },
    }
    payload["control_compatibility"] = {
        **compatibility,
        "source_patch": source_patch,
        "business_validator": {
            "path": str(validator_path),
            "sha256": validator_sha,
            "business_revision": business_revision,
            "checkout_root": str(business_checkout),
            "checkout_clean": True,
        },
        "continuation_root": str(continuation_root),
        "revision_provenance": effective_provenance,
    }
    return payload


def _resolve_intraday_validation_path(
    root: Path,
) -> tuple[Path, str]:
    primary_path = root / "INTRADAY_VALIDATION.json"
    run_root_path = root.parent / "INTRADAY_VALIDATION.json"
    candidates = [primary_path]
    if root.name == "algobench":
        candidates.append(run_root_path)
    existing = [candidate for candidate in candidates if candidate.is_file()]
    if len(existing) != 1:
        raise ValueError(
            "intraday validation evidence path is missing or ambiguous"
        )
    path = existing[0]
    location_contract = (
        "algobench_output_root"
        if path == primary_path
        else "feasibility_run_root_for_algobench_output"
    )
    return path, location_contract


def intraday_validation_evidence(
    study_config: str | Path,
    output_root: str | Path,
    *,
    revision: str,
    expected_revision_provenance: Mapping[str, object] | None = None,
    interval_contract: str | Path | None = None,
) -> dict[str, object] | None:
    config = load_formal_study(study_config)
    if config.evaluation_ids != ("intraday_open3m_vwap0944_0945_v1",):
        return None
    root = Path(output_root).expanduser().resolve()
    path, location_contract = _resolve_intraday_validation_path(root)
    payload = json.loads(path.read_text(encoding="utf-8"))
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
    compatibility = payload.get("control_compatibility")
    require_compatibility = expected_revision_provenance is not None
    interval_provenance_valid = bool(
        interval is not None
        and expected_revision_provenance is not None
        and compatibility is None
        and payload.get("business_revision") == revision
        and payload.get("execution_revision")
        == expected_revision_provenance.get("execution_revision")
        and payload.get(
            "control_revision", payload.get("execution_revision")
        )
        == expected_revision_provenance.get(
            "control_revision",
            expected_revision_provenance.get("execution_revision"),
        )
        and isinstance(payload.get("interval_contract"), Mapping)
        and payload["interval_contract"].get("sha256") == interval["sha256"]
    )
    compatibility_valid = (
        compatibility is None and not require_compatibility
    ) or interval_provenance_valid
    if isinstance(compatibility, Mapping):
        validator = compatibility.get("business_validator")
        validator_path = (
            Path(str(validator.get("path", ""))).expanduser().resolve()
            if isinstance(validator, Mapping)
            else None
        )
        expected_source_patch = None
        if isinstance(validator_path, Path) and validator_path.is_file():
            _, expected_source_patch = (
                _resume_validation_source_compatibility(
                    validator_path.read_bytes().decode("utf-8")
                )
            )
        compatibility_valid = (
            compatibility.get("schema_version")
            == RESUME_VALIDATION_COMPATIBILITY_SCHEMA_VERSION
            and compatibility.get("status") == "applied"
            and compatibility.get(
                "legacy_validator_excluded_base_factors"
            )
            == sorted(LEGACY_VALIDATOR_EXCLUDED_BASE_FACTORS)
            and compatibility.get(
                "v4_registry_excluded_base_factors"
            )
            == sorted(RESUME_V4_EXCLUDED_BASE_FACTORS)
            and compatibility.get("approved_added_base_factors")
            == ["ctrl05", "f39"]
            and compatibility.get("business_semantics_changed") is False
            and compatibility.get("reason")
            == "frozen_validator_contract_lagged_v4_registry_and_panel_path"
            and compatibility.get("source_patch") == expected_source_patch
            and isinstance(validator, Mapping)
            and validator.get("business_revision") == revision
            and validator.get("checkout_clean") is True
            and isinstance(validator_path, Path)
            and validator_path.is_file()
            and Path(
                str(validator.get("checkout_root", ""))
            ).expanduser().resolve()
            == validator_path.parents[1]
            and validator.get("sha256") == file_sha256(validator_path)
            and (
                expected_revision_provenance is None
                or compatibility.get("revision_provenance")
                == dict(expected_revision_provenance)
            )
        )
    if (
        payload.get("schema_version") != "formal-intraday-validation-v1"
        or payload.get("status") != "complete"
        or payload.get("revision") != revision
        or Path(str(payload.get("output_root", ""))).resolve() != root
        or payload.get("evaluation_ids") != list(config.evaluation_ids)
        or payload.get("inventory") != _scope_inventory_payload(config)
        or payload.get("forbidden_artifacts") != {"count": 0, "paths": []}
        or payload.get("calibration_comparison", {}).get("status")
        != "exact_import_match"
        or not compatibility_valid
    ):
        raise ValueError("intraday validation evidence mismatch")
    evidence = {
        "status": "complete",
        "path": str(path),
        "sha256": file_sha256(path),
        "location_contract": location_contract,
        "panel": payload.get("panel"),
        "labels": payload.get("labels"),
        "evaluation": payload.get("evaluation"),
        "historical_baselines": payload.get("historical_baselines"),
        "calibration_comparison": payload.get("calibration_comparison"),
        "forbidden_artifacts": payload.get("forbidden_artifacts"),
        "interval_contract": payload.get("interval_contract"),
    }
    if isinstance(compatibility, Mapping):
        evidence["control_compatibility"] = dict(compatibility)
    return evidence


def prepare_study_result(
    study_config: str | Path,
    output_root: str | Path,
    *,
    revision: str,
    run_dir: str | Path,
    start_epoch: float,
    revision_provenance: Mapping[str, object] | None = None,
    interval_contract: str | Path | None = None,
) -> dict[str, object]:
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
    root = Path(output_root).expanduser().resolve()
    evaluation_evidence = evaluation_manifest_evidence(
        config.source_path,
        root,
        revision=revision,
        interval_contract=interval_contract,
    )
    dates = completed_panel_dates(
        config.source_path,
        root,
        interval_contract=interval_contract,
    )
    if any(
        tuple(value["observed_days"]) != dates
        for value in evaluation_evidence.values()
    ):
        raise ValueError("evaluation manifests do not cover every frozen panel date")
    selection = select_study_registry(load_preregister_document(config.registry))
    historical_evidence = historical_calibration_evidence(
        config.source_path, root
    )
    handoff_evidence = (
        calibration_handoff_evidence(
            config.source_path,
            root,
            revision=revision,
            execution_revision=(
                str(revision_provenance["execution_revision"])
                if revision_provenance is not None
                else None
            ),
        )
        if config.evaluation_ids
        == ("intraday_open3m_vwap0944_0945_v1",)
        else None
    )
    if interval is not None:
        interval_dates = (
            handoff_evidence.get("interval_dates")
            if isinstance(handoff_evidence, Mapping)
            else None
        )
        if interval_dates != {
            "reference_latest_complete_date": interval["requested_end"],
            "panel_ready_end": interval["actual_end"],
        }:
            raise ValueError(
                "calibration handoff interval date provenance mismatch"
            )
    validation_evidence = intraday_validation_evidence(
        config.source_path,
        root,
        revision=revision,
        expected_revision_provenance=(
            revision_provenance
            if revision_provenance
            and revision_provenance.get("business_revision")
            != revision_provenance.get("execution_revision")
            else None
        ),
        interval_contract=interval_contract,
    )
    return {
        "schema_version": PRE_NOTEBOOK_SCHEMA_VERSION,
        "status": "pending_notebooks",
        "study_id": config.study_id,
        "revision": revision,
        "business_revision": revision,
        "revision_provenance": dict(revision_provenance or {}),
        "output_root": str(root),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "wall_seconds": max(0.0, time.time() - float(start_epoch)),
        "train_artifact_mode": config.evaluation.train_artifact_mode,
        "pair_scoring_mode": config.evaluation.pair_scoring_mode,
        "event_replay_mode": config.evaluation.event_replay_mode,
        "evaluation_dates": list(dates),
        "interval_contract": (
            {
                "path": str(Path(interval_contract).expanduser().resolve()),
                "sha256": interval["sha256"],
                "actual_start": interval["actual_start"],
                "actual_end": interval["actual_end"],
                "trading_date_count": interval["trading_date_count"],
                "trading_dates_sha256": interval["trading_dates_sha256"],
                "precalibration_period_interpretation": interval[
                    "precalibration_period_interpretation"
                ],
            }
            if interval is not None
            else None
        ),
        "evaluation_manifests": evaluation_evidence,
        "study_exclusions": _study_exclusion_payload(selection),
        "study_scope_inventory": _scope_inventory_payload(config),
        "calibration_handoff": handoff_evidence,
        "intraday_validation": validation_evidence,
        "historical_calibration": historical_evidence,
        "run_dir": str(Path(run_dir).expanduser().resolve()),
        "automatic_retain_reject": False,
        "research_result_thresholds_applied": False,
    }


def failed_study_result(
    study_config: str | Path,
    output_root: str | Path,
    *,
    revision: str,
    run_dir: str | Path,
    start_epoch: float,
    error: str,
    revision_provenance: Mapping[str, object] | None = None,
) -> dict[str, object]:
    config = load_formal_study(study_config)
    return {
        "schema_version": RESULT_SCHEMA_VERSION,
        "status": "failed",
        "study_id": config.study_id,
        "revision": revision,
        "business_revision": revision,
        "revision_provenance": dict(revision_provenance or {}),
        "output_root": str(Path(output_root).expanduser().resolve()),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "wall_seconds": max(0.0, time.time() - float(start_epoch)),
        "train_artifact_mode": "sufficient",
        "pair_scoring_mode": "stream",
        "event_replay_mode": "fused",
        "resource_usage": {},
        "outputs": {},
        "validations": {"error": str(error)},
        "performance_comparisons": {"used_for_status": False},
        "execution_observability": {
            "run_dir": str(Path(run_dir).expanduser().resolve())
        },
    }


def complete_study_result(
    study_config: str | Path,
    output_root: str | Path,
    *,
    revision: str,
    run_dir: str | Path,
    start_epoch: float,
    pre_notebook_result: str | Path,
    notebook_manifest: str | Path,
    revision_provenance: Mapping[str, object] | None = None,
    canonical_panel_evidence: str | Path | None = None,
    factor_continuation_root: str | Path | None = None,
    current_stage_ledger: str | Path | None = None,
    current_guard_pointer: str | Path | None = None,
    notebook_guard_pointer: str | Path | None = None,
    notebook_local_cache_root: str | Path | None = None,
    notebook_archive: str | Path | None = None,
    notebook_archive_target: str | Path | None = None,
    notebook_archive_sha256_target: str | Path | None = None,
    interval_contract: str | Path | None = None,
    interval_stage_evidence: str | Path | None = None,
) -> dict[str, object]:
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
    root = Path(output_root).expanduser().resolve()
    run = Path(run_dir).expanduser().resolve()
    pre_path = Path(pre_notebook_result).expanduser().resolve()
    pre_payload = json.loads(pre_path.read_text(encoding="utf-8"))
    if pre_payload.get("schema_version") != PRE_NOTEBOOK_SCHEMA_VERSION:
        raise ValueError("pre-Notebook result schema mismatch")
    if pre_payload.get("revision") != revision:
        raise ValueError("pre-Notebook result revision mismatch")
    artifact_revision_provenance = pre_payload.get("revision_provenance")
    if revision_provenance and not _control_provenance_compatible(
        artifact_revision_provenance, revision_provenance
    ):
        raise ValueError("pre-Notebook control provenance mismatch")
    if Path(str(pre_payload.get("output_root", ""))).resolve() != root:
        raise ValueError("pre-Notebook result output root mismatch")
    expected_interval_evidence = (
        {
            "path": str(Path(interval_contract).expanduser().resolve()),
            "sha256": interval["sha256"],
            "actual_start": interval["actual_start"],
            "actual_end": interval["actual_end"],
            "trading_date_count": interval["trading_date_count"],
            "trading_dates_sha256": interval["trading_dates_sha256"],
            "precalibration_period_interpretation": interval[
                "precalibration_period_interpretation"
            ],
        }
        if interval is not None
        else None
    )
    if pre_payload.get("interval_contract") != expected_interval_evidence:
        raise ValueError("pre-Notebook interval contract mismatch")
    evaluation_evidence = evaluation_manifest_evidence(
        config.source_path,
        root,
        revision=revision,
        interval_contract=interval_contract,
    )
    expected_hashes = {
        evaluation_id: str(value["sha256"])
        for evaluation_id, value in evaluation_evidence.items()
    }
    if pre_payload.get("status") != "pending_notebooks":
        raise ValueError("pre-Notebook result status mismatch")
    if pre_payload.get("evaluation_manifests") != evaluation_evidence:
        raise ValueError("evaluation evidence changed after pre-Notebook result")
    historical_evidence = historical_calibration_evidence(
        config.source_path, root
    )
    if pre_payload.get("historical_calibration") != historical_evidence:
        raise ValueError(
            "historical calibration evidence changed after pre-Notebook result"
        )
    handoff_evidence = (
        calibration_handoff_evidence(
            config.source_path,
            root,
            revision=revision,
            execution_revision=(
                str(revision_provenance["execution_revision"])
                if revision_provenance is not None
                else None
            ),
        )
        if config.evaluation_ids
        == ("intraday_open3m_vwap0944_0945_v1",)
        else None
    )
    if interval is not None:
        interval_dates = (
            handoff_evidence.get("interval_dates")
            if isinstance(handoff_evidence, Mapping)
            else None
        )
        if interval_dates != {
            "reference_latest_complete_date": interval["requested_end"],
            "panel_ready_end": interval["actual_end"],
        }:
            raise ValueError(
                "calibration handoff interval date provenance mismatch"
            )
    if pre_payload.get("calibration_handoff") != handoff_evidence:
        raise ValueError("calibration handoff changed after pre-Notebook result")
    validation_evidence = intraday_validation_evidence(
        config.source_path,
        root,
        revision=revision,
        expected_revision_provenance=(
            artifact_revision_provenance
            if isinstance(artifact_revision_provenance, Mapping)
            and artifact_revision_provenance.get("business_revision")
            != artifact_revision_provenance.get("execution_revision")
            else None
        ),
        interval_contract=interval_contract,
    )
    if pre_payload.get("intraday_validation") != validation_evidence:
        raise ValueError("intraday validation changed after pre-Notebook result")
    dates = completed_panel_dates(
        config.source_path,
        root,
        interval_contract=interval_contract,
    )
    if pre_payload.get("evaluation_dates") != list(dates):
        raise ValueError("pre-Notebook evaluation date inventory mismatch")
    selection = select_study_registry(load_preregister_document(config.registry))
    notebook_validation_started_at = datetime.now(timezone.utc)
    notebook_validation_started = time.perf_counter()
    notebook = _validate_notebook_manifest(
        notebook_manifest,
        output_root=root,
        revision=revision,
        expected_evaluation_hashes=expected_hashes,
        expected_record_ids={
            str(row["record_id"])
            for row in config.scope_inventory.study_active_records
        },
        expected_excluded_ids=set(selection.excluded_record_ids),
        expected_evaluation_ids=config.evaluation_ids,
        expected_pre_result={
            "path": str(pre_path),
            "sha256": file_sha256(pre_path),
        },
        expected_revision_provenance=(
            dict(artifact_revision_provenance)
            if isinstance(artifact_revision_provenance, Mapping)
            else {}
        ),
    )
    notebook_validation_seconds = (
        time.perf_counter() - notebook_validation_started
    )
    notebook_validation_ended_at = datetime.now(timezone.utc)
    resume_arguments = (
        canonical_panel_evidence,
        factor_continuation_root,
        current_stage_ledger,
        current_guard_pointer,
        notebook_guard_pointer,
    )
    if interval is not None:
        if any(value is not None for value in resume_arguments):
            raise ValueError(
                "interval and historical resume stage evidence are mutually exclusive"
            )
        if interval_stage_evidence is None:
            raise ValueError("interval complete requires interval stage evidence")
        guards = _interval_guard_evidence(
            interval_stage_evidence,
            run_dir=run,
            output_root=root,
            business_revision=revision,
            revision_provenance=dict(revision_provenance or {}),
            interval=interval,
        )
    elif any(value is not None for value in resume_arguments):
        if not all(value is not None for value in resume_arguments):
            raise ValueError("resume stage evidence arguments are incomplete")
        if Path(str(notebook["target_root"])).resolve() != run / "notebooks":
            raise ValueError(
                "resume Notebook target must be the continuation notebook root"
            )
        guards = _resume_guard_evidence(
            run_dir=run,
            output_root=root,
            business_revision=revision,
            revision_provenance=dict(revision_provenance or {}),
            canonical_panel_evidence=Path(
                str(canonical_panel_evidence)
            ),
            factor_continuation_root=Path(
                str(factor_continuation_root)
            ),
            current_stage_ledger=Path(str(current_stage_ledger)),
            current_guard_pointer=Path(str(current_guard_pointer)),
            notebook_guard_pointer=Path(str(notebook_guard_pointer)),
        )
    else:
        guards = _guard_evidence(
            run,
            output_root=root,
            revision=revision,
            evaluation_dates=dates,
            config=config,
        )
    archive_evidence = None
    archive_arguments = (
        notebook_local_cache_root,
        notebook_archive,
        notebook_archive_target,
        notebook_archive_sha256_target,
    )
    if any(value is not None for value in archive_arguments):
        if not all(value is not None for value in archive_arguments):
            raise ValueError("Notebook archive arguments are incomplete")
        archive_evidence = _build_and_publish_notebook_archive(
            notebook_manifest=Path(notebook_manifest),
            local_cache_root=Path(str(notebook_local_cache_root)),
            local_archive=Path(str(notebook_archive)),
            target_archive=Path(str(notebook_archive_target)),
            target_sha256=Path(str(notebook_archive_sha256_target)),
        )
    fallback_distribution = _fallback_distribution(root)
    notebook_path = Path(notebook_manifest).expanduser().resolve()
    result = {
        "schema_version": RESULT_SCHEMA_VERSION,
        "status": "complete",
        "study_id": config.study_id,
        "revision": revision,
        "business_revision": revision,
        "revision_provenance": dict(revision_provenance or {}),
        "output_root": str(root),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "wall_seconds": max(0.0, time.time() - float(start_epoch)),
        "train_artifact_mode": "sufficient",
        "pair_scoring_mode": "stream",
        "event_replay_mode": "fused",
        "resource_usage": guards["resource_usage"],
        "outputs": {
            "evaluation_manifests": evaluation_evidence,
            "notebook_manifest": {
                "path": str(notebook_path),
                "sha256": file_sha256(notebook_path),
            },
            "pre_notebook_result": {
                "path": str(pre_path),
                "sha256": file_sha256(pre_path),
            },
            "calibration_handoff": handoff_evidence,
            "intraday_validation": validation_evidence,
            "notebook_archive": archive_evidence,
            "interval_contract": expected_interval_evidence,
        },
        "validations": {
            "evaluation_bindings": list(evaluation_evidence),
            "evaluation_binding_count": len(evaluation_evidence),
            "factor_windows": {
                evaluation_id: {
                    "factor_window_id": value["factor_window_id"],
                    "factor_window_spec_hash": value["factor_window_spec_hash"],
                }
                for evaluation_id, value in evaluation_evidence.items()
            },
            "label_families": {
                evaluation_id: {
                    "label_family_id": value["label_family_id"],
                    "label_spec_hash": value["label_spec_hash"],
                }
                for evaluation_id, value in evaluation_evidence.items()
            },
            "evaluation_dates": list(dates),
            "interval_contract": expected_interval_evidence,
            "notebooks": notebook,
            "study_exclusions": _study_exclusion_payload(selection),
            "study_scope_inventory": _scope_inventory_payload(config),
            "calibration_handoff": handoff_evidence,
            "intraday_validation": validation_evidence,
            "historical_calibration": historical_evidence,
            "fallback_distribution": fallback_distribution,
            "unapproved_default_values": {"count": 0, "items": []},
            "not_executed": [
                "f08_cancel_burst_membership",
                "f09_conditional_lifetime_surprise",
                "f48_nonrandom_repost",
                "f49_nonrandom_run",
                "f50_unexpected_response",
                "f53_idiosyncratic_active_raw",
                "f53_idiosyncratic_active_idio",
                "nonrandom_placebo_v1",
                "idiosyncratic_active_v1",
                "hist_cancel_observations",
                "hist_lifetime_observations",
                "hist_response_observations",
                "cancel_intensity_baseline",
                "lifetime_baseline",
                "response_latency_baseline",
                "full_pair_candidate_store",
                *(
                    [
                        "interday_open1h_formal9_v1",
                        "win_0930_1030_formal_parameter_consumption",
                        "formal9_labels",
                        "interday_formal_panel",
                        "interday_evaluator_bundles",
                        "interday_comparison_validation",
                        "interday_notebooks",
                    ]
                    if config.evaluation_ids
                    == ("intraday_open3m_vwap0944_0945_v1",)
                    else []
                ),
            ],
            "mechanical_extrapolation": {"applied": False, "items": []},
            "research_result_thresholds_applied": False,
            "automatic_retain_reject": False,
        },
        "performance_comparisons": {
            "used_for_status": False,
            "correctness_comparison": None,
            "resource_observations": [],
            "notebook_phases": {
                **(
                    notebook.get("performance")
                    if isinstance(notebook.get("performance"), Mapping)
                    else {}
                ),
                "formal_complete_official_notebook_validation": {
                    "started_at": notebook_validation_started_at.isoformat(),
                    "ended_at": notebook_validation_ended_at.isoformat(),
                    "wall_seconds": notebook_validation_seconds,
                    "file_count": notebook.get("executed"),
                    "total_bytes": sum(
                        int(value.get("bytes", 0))
                        for value in json.loads(
                            notebook_path.read_text(encoding="utf-8")
                        ).get("notebooks", ())
                        if isinstance(value, Mapping)
                    ),
                    "source_fstype": _filesystem_type(
                        Path(str(notebook["target_root"]))
                    ),
                    "target_fstype": _filesystem_type(
                        Path(str(notebook["target_root"]))
                    ),
                    "errors": 0,
                    "retries": 0,
                },
            },
        },
        "execution_observability": guards["execution_observability"],
    }
    if archive_evidence is not None:
        result["performance_comparisons"]["notebook_phases"].update(
            archive_evidence["performance"]
        )
    return result


def _study_exclusion_payload(selection) -> dict[str, object]:
    return {
        "base_active_records": len(selection.base_active_records),
        "study_active_records": len(selection.active_records),
        "excluded_records": len(selection.excluded_records),
        "excluded_base_factor_ids": list(selection.excluded_base_factor_ids),
        "excluded_record_ids": list(selection.excluded_record_ids),
        "reason": selection.exclusion_reason,
    }


def _scope_inventory_payload(config) -> dict[str, object]:
    inventory = config.scope_inventory
    return {
        "base_active_records": inventory.base_active_records,
        "factor_exclusion_records": inventory.factor_exclusion_records,
        "interday_scope_filtered_records": len(
            inventory.scope_filtered_records
        ),
        "interday_scope_filtered_evaluation_bundles": (
            inventory.scope_filtered_evaluation_bundles
        ),
        "final_intraday_study_active_records": (
            inventory.final_study_active_records
        ),
        "final_evaluation_bundle_count": (
            inventory.final_evaluation_bundle_count
        ),
        "final_notebook_count": inventory.final_notebook_count,
    }


def _guard_manifest_from_pointer(
    pointer_path: Path,
    *,
    expected_execution_revision: str,
    allow_nonzero_exit: bool,
) -> dict[str, object]:
    pointer = pointer_path.expanduser().resolve()
    if not pointer.is_file():
        raise FileNotFoundError(pointer)
    manifest_path = Path(
        pointer.read_text(encoding="utf-8").strip()
    ).expanduser().resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    argv = manifest.get("argv")
    watchdog = manifest.get("watchdog")
    scope = manifest.get("scope")
    parent = manifest.get("parent_slice")
    scope_delta = (
        scope.get("events_delta", {}) if isinstance(scope, Mapping) else {}
    )
    parent_delta = (
        parent.get("events_delta", {}) if isinstance(parent, Mapping) else {}
    )
    exit_code = manifest.get("exit_code")
    termination_reason = manifest.get("termination_reason")
    allowed_termination_reasons = (
        (None, "command_nonzero_exit")
        if allow_nonzero_exit
        else (None,)
    )
    if (
        not isinstance(argv, list)
        or not argv
        or manifest.get("git_revision") != expected_execution_revision
        or (not allow_nonzero_exit and exit_code != 0)
        or not isinstance(exit_code, int)
        or termination_reason not in allowed_termination_reasons
        or (
            termination_reason == "command_nonzero_exit"
            and exit_code == 0
        )
        or manifest.get("guard_error") not in (None, "")
        or manifest.get("memory_max") != "100G"
        or not isinstance(watchdog, Mapping)
        or watchdog.get("enabled") is not True
        or watchdog.get("triggered") is not False
        or any(
            int(scope_delta.get(key, 0))
            for key in ("max", "oom", "oom_kill")
        )
        or int(parent_delta.get("oom_kill", 0))
    ):
        raise ValueError(f"guard execution evidence is invalid: {manifest_path}")
    return {
        "name": str(manifest.get("name", "")),
        "pointer": str(pointer),
        "pointer_sha256": file_sha256(pointer),
        "manifest_path": str(manifest_path),
        "manifest_sha256": file_sha256(manifest_path),
        "git_revision": expected_execution_revision,
        "argv": [str(value) for value in argv],
        "exit_code": exit_code,
        "termination_reason": termination_reason,
        "memory_max": "100G",
        "memory_peak_bytes": int(
            manifest.get("scope_memory_peak_bytes", 0)
        ),
        "scope_events_delta": dict(scope_delta),
        "parent_events_delta": dict(parent_delta),
        "watchdog": dict(watchdog),
        "start_ts": manifest.get("start_ts"),
        "end_ts": manifest.get("end_ts"),
        "mode": manifest.get("mode"),
    }


def _argv_option(argv: Sequence[object], option: str) -> str | None:
    values = [str(value) for value in argv]
    positions = [
        index for index, value in enumerate(values) if value == option
    ]
    if len(positions) != 1 or positions[0] + 1 >= len(values):
        return None
    return values[positions[0] + 1]


def _require_resume_wrapper_argv(
    guard: Mapping[str, object],
    *,
    continuation_root: Path,
    business_revision: str,
    execution_revision: str,
    factor_recovery: bool,
    output_validation_recovery: bool,
) -> None:
    argv = [str(value) for value in guard.get("argv", ())]
    if (
        argv[:2]
        != ["bash", "scripts/run_intraday_feasibility_resume_server_task.sh"]
        or _argv_option(argv, "--task") != "evaluation_full_resume"
        or _argv_option(argv, "--business-revision") != business_revision
        or _argv_option(argv, "--execution-revision") != execution_revision
        or Path(
            str(_argv_option(argv, "--continuation-root") or "")
        ).resolve()
        != continuation_root.resolve()
        or ("--resume-from-factor-evaluation" in argv) != factor_recovery
        or ("--resume-from-output-validation" in argv)
        != output_validation_recovery
        or "--resume" not in argv
    ):
        raise ValueError("resume guard argv does not match its declared stage")


def _continuation_identity(
    continuation_root: Path,
    *,
    business_revision: str,
) -> dict[str, object]:
    root = continuation_root.expanduser().resolve()
    result_path = root / "INTRADAY_FEASIBILITY_RESUME_RESULT.json"
    ledger_path = root / "EVALUATION_CONTINUATION_STAGES.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    if (
        result.get("continuation_id") != root.name
        or Path(str(result.get("continuation_root", ""))).resolve() != root
        or result.get("business_revision") != business_revision
        or not isinstance(result.get("execution_revision"), str)
    ):
        raise ValueError(f"continuation identity mismatch: {root}")
    return {
        "continuation_id": root.name,
        "continuation_root": str(root),
        "business_revision": business_revision,
        "execution_revision": result["execution_revision"],
        "result": {
            "path": str(result_path),
            "sha256": file_sha256(result_path),
        },
        "stage_ledger": {
            "path": str(ledger_path),
            "sha256": file_sha256(ledger_path),
        },
    }


def _completed_stage(
    ledger_path: Path,
    stage: str,
    *,
    expected_guard_pointer: Path,
    business_revision: str,
) -> dict[str, object]:
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    record = ledger.get("stages", {}).get(stage)
    identity = (
        record.get("input_identity", {})
        if isinstance(record, Mapping)
        else {}
    )
    if (
        ledger.get("schema_version") != "intraday_evaluation_stages_v1"
        or not isinstance(record, Mapping)
        or record.get("status") != "completed"
        or record.get("exit_code") != 0
        or record.get("failures") != []
        or identity.get("business_revision") != business_revision
        or Path(str(record.get("guard_pointer", ""))).resolve()
        != expected_guard_pointer.resolve()
        or not isinstance(record.get("output_manifest_sha256"), str)
        or len(str(record.get("output_manifest_sha256"))) != 64
    ):
        raise ValueError(f"stage ledger evidence is invalid: {stage}")
    return {
        "stage": stage,
        "status": "completed",
        "exit_code": 0,
        "output_manifest_sha256": record["output_manifest_sha256"],
        "started_at": record.get("started_at"),
        "ended_at": record.get("ended_at"),
    }


def _supported_guard_pointer(root: Path) -> Path:
    candidates = (
        root / "evidence" / "execution_guard" / "formal.manifest_path",
        root / "guards" / "formal.manifest_path",
    )
    observed = [path.resolve() for path in candidates if path.is_file()]
    if len(observed) != 1:
        raise ValueError(
            f"continuation must have exactly one outer guard pointer: {root}"
        )
    return observed[0]


def _resume_guard_evidence(
    *,
    run_dir: Path,
    output_root: Path,
    business_revision: str,
    revision_provenance: Mapping[str, object],
    canonical_panel_evidence: Path,
    factor_continuation_root: Path,
    current_stage_ledger: Path,
    current_guard_pointer: Path,
    notebook_guard_pointer: Path,
) -> dict[str, object]:
    run = run_dir.expanduser().resolve()
    provenance = dict(revision_provenance)
    execution_revision = str(provenance.get("execution_revision", ""))
    canonical_path = canonical_panel_evidence.expanduser().resolve()
    canonical = json.loads(canonical_path.read_text(encoding="utf-8"))
    owner = canonical.get("owner")
    panel = canonical.get("panel")
    chain = canonical.get("inheritance_chain")
    if (
        canonical.get("schema_version")
        != "canonical_intraday_panel_evidence_v1"
        or canonical.get("status") != "passed"
        or not isinstance(owner, Mapping)
        or Path(str(owner.get("continuation_root", ""))).resolve() != run
        or not isinstance(panel, Mapping)
        or panel.get("summary")
        != (
            "formal-multiwindow dates=60 windows=1 "
            "processed=19 skipped=41 failed=0"
        )
        or not isinstance(chain, list)
        or not chain
    ):
        raise ValueError("canonical panel evidence identity mismatch")
    panel_root = Path(
        str(panel.get("panel_continuation_root", ""))
    ).resolve()
    panel_guard_decl = panel.get("guard")
    panel_ledger_decl = panel.get("stage_ledger")
    if (
        not isinstance(panel_guard_decl, Mapping)
        or not isinstance(panel_ledger_decl, Mapping)
    ):
        raise ValueError("canonical panel provenance is incomplete")
    panel_pointer = Path(str(panel_guard_decl.get("pointer_path", ""))).resolve()
    panel_guard = _guard_manifest_from_pointer(
        panel_pointer,
        expected_execution_revision=str(panel.get("execution_revision", "")),
        allow_nonzero_exit=True,
    )
    if (
        panel_guard["pointer_sha256"]
        != panel_guard_decl.get("pointer_sha256")
        or panel_guard["manifest_sha256"]
        != panel_guard_decl.get("manifest_sha256")
        or panel_guard["argv"] != panel_guard_decl.get("argv")
    ):
        raise ValueError("canonical panel guard changed")
    _require_resume_wrapper_argv(
        panel_guard,
        continuation_root=panel_root,
        business_revision=business_revision,
        execution_revision=str(panel.get("execution_revision", "")),
        factor_recovery=False,
        output_validation_recovery=False,
    )
    panel_ledger_path = Path(
        str(panel_ledger_decl.get("path", ""))
    ).resolve()
    if file_sha256(panel_ledger_path) != panel_ledger_decl.get("sha256"):
        raise ValueError("canonical panel ledger changed")
    panel_stage = _completed_stage(
        panel_ledger_path,
        "panel_labels",
        expected_guard_pointer=panel_pointer,
        business_revision=business_revision,
    )

    factor_identity = _continuation_identity(
        factor_continuation_root,
        business_revision=business_revision,
    )
    factor_root = Path(
        str(factor_identity["continuation_root"])
    ).resolve()
    factor_pointer = _supported_guard_pointer(factor_root)
    factor_guard = _guard_manifest_from_pointer(
        factor_pointer,
        expected_execution_revision=str(
            factor_identity["execution_revision"]
        ),
        allow_nonzero_exit=True,
    )
    _require_resume_wrapper_argv(
        factor_guard,
        continuation_root=factor_root,
        business_revision=business_revision,
        execution_revision=str(factor_identity["execution_revision"]),
        factor_recovery=True,
        output_validation_recovery=False,
    )
    factor_stage = _completed_stage(
        Path(str(factor_identity["stage_ledger"]["path"])),
        "factor_evaluation",
        expected_guard_pointer=factor_pointer,
        business_revision=business_revision,
    )

    current_pointer = current_guard_pointer.expanduser().resolve()
    if current_pointer != _supported_guard_pointer(run):
        raise ValueError("current continuation guard pointer mismatch")
    current_guard = _guard_manifest_from_pointer(
        current_pointer,
        expected_execution_revision=execution_revision,
        allow_nonzero_exit=False,
    )
    _require_resume_wrapper_argv(
        current_guard,
        continuation_root=run,
        business_revision=business_revision,
        execution_revision=execution_revision,
        factor_recovery=True,
        output_validation_recovery=True,
    )
    current_ledger = current_stage_ledger.expanduser().resolve()
    if current_ledger != run / "EVALUATION_CONTINUATION_STAGES.json":
        raise ValueError("current stage ledger path mismatch")
    validation_stage = _completed_stage(
        current_ledger,
        "output_validation",
        expected_guard_pointer=current_pointer,
        business_revision=business_revision,
    )

    notebook_pointer = notebook_guard_pointer.expanduser().resolve()
    if run not in notebook_pointer.parents:
        raise ValueError("Notebook guard pointer escapes continuation root")
    notebook_guard = _guard_manifest_from_pointer(
        notebook_pointer,
        expected_execution_revision=execution_revision,
        allow_nonzero_exit=False,
    )
    notebook_argv = [str(value) for value in notebook_guard["argv"]]
    if (
        "scripts/build_formal_notebooks.py" not in notebook_argv
        or "--execute" not in notebook_argv
        or _argv_option(notebook_argv, "--registry")
        != "PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml"
        or _argv_option(notebook_argv, "--evaluation-config")
        != (
            "因子/algobench/configs/"
            "formal_evaluation_intraday_2026q2_v1.yaml"
        )
        or Path(
            str(_argv_option(notebook_argv, "--output-root") or "")
        ).resolve()
        != run / "notebooks"
        or any(
            value in " ".join(notebook_argv)
            for value in (
                "interday_open1h_formal9_v1",
                "win_0930_1030",
                "formal_study_control.py",
            )
        )
    ):
        raise ValueError("Notebook guard argv does not execute the frozen builder")

    guard_records = {
        str(value["manifest_path"]): value
        for value in (
            panel_guard,
            factor_guard,
            current_guard,
            notebook_guard,
        )
    }
    if len(guard_records) != 4:
        raise ValueError("resume stage guards must be four distinct executions")
    guard_ids = {
        path: f"guard_{index + 1}"
        for index, path in enumerate(sorted(guard_records))
    }
    for path, value in guard_records.items():
        value["guard_id"] = guard_ids[path]
    inherited = [
        {
            **panel_stage,
            "source_continuation_id": panel_root.name,
            "source_continuation_root": str(panel_root),
            "guard_id": panel_guard["guard_id"],
            "guard_manifest_sha256": panel_guard["manifest_sha256"],
            "outer_guard_exit_code": panel_guard["exit_code"],
            "provenance_mode": "inherited_stage_evidence",
        },
        {
            **factor_stage,
            "source_continuation_id": factor_root.name,
            "source_continuation_root": str(factor_root),
            "guard_id": factor_guard["guard_id"],
            "guard_manifest_sha256": factor_guard["manifest_sha256"],
            "outer_guard_exit_code": factor_guard["exit_code"],
            "provenance_mode": "inherited_stage_evidence",
        },
    ]
    current = [
        {
            "stage": "calibration_handoff_and_historical_observations",
            "status": "completed",
            "source_continuation_id": run.name,
            "source_continuation_root": str(run),
            "guard_id": current_guard["guard_id"],
            "guard_manifest_sha256": current_guard["manifest_sha256"],
            "outer_guard_exit_code": current_guard["exit_code"],
            "provenance_mode": "current_stage_evidence",
        },
        {
            **validation_stage,
            "source_continuation_id": run.name,
            "source_continuation_root": str(run),
            "guard_id": current_guard["guard_id"],
            "guard_manifest_sha256": current_guard["manifest_sha256"],
            "outer_guard_exit_code": current_guard["exit_code"],
            "provenance_mode": "current_stage_evidence",
        },
        {
            "stage": "notebooks",
            "status": "completed",
            "source_continuation_id": run.name,
            "source_continuation_root": str(run),
            "guard_id": notebook_guard["guard_id"],
            "guard_manifest_sha256": notebook_guard["manifest_sha256"],
            "outer_guard_exit_code": notebook_guard["exit_code"],
            "provenance_mode": "current_stage_evidence",
        },
    ]
    entries = [guard_records[path] for path in sorted(guard_records)]
    return {
        "resource_usage": {
            "guard_execution_count": len(entries),
            "memory_max": "100G",
            "max_scope_memory_peak_bytes": max(
                int(value["memory_peak_bytes"]) for value in entries
            ),
            "guard_memory_peaks": {
                str(value["guard_id"]): value["memory_peak_bytes"]
                for value in entries
            },
            "resource_values_are_unique_guard_executions": True,
        },
        "execution_observability": {
            "schema_version": RESUME_STAGE_EVIDENCE_SCHEMA_VERSION,
            "run_dir": str(run),
            "canonical_panel_evidence": {
                "path": str(canonical_path),
                "sha256": file_sha256(canonical_path),
            },
            "factor_continuation": factor_identity,
            "inherited_stage_evidence": inherited,
            "current_stage_evidence": current,
            "guard_executions": entries,
            "business_log_root": str(run / "logs"),
            "output_root": str(output_root),
        },
    }


def _filesystem_type(path: Path) -> str:
    resolved = path.expanduser().resolve()
    if os.name == "nt":
        return "windows"
    best = Path("/")
    observed = "unknown"
    for line in Path("/proc/self/mountinfo").read_text(
        encoding="utf-8"
    ).splitlines():
        before, after = line.split(" - ", 1)
        fields = before.split()
        mount = Path(fields[4].replace("\\040", " ")).resolve()
        if (
            (resolved == mount or mount in resolved.parents)
            and len(mount.parts) >= len(best.parts)
        ):
            best = mount
            observed = after.split()[0]
    return observed


def _interval_guard_evidence(
    path: str | Path,
    *,
    run_dir: Path,
    output_root: Path,
    business_revision: str,
    revision_provenance: Mapping[str, object],
    interval: Mapping[str, object],
) -> dict[str, object]:
    """Validate true guarded commands for a date-extended formal run."""

    evidence_path = Path(path).expanduser().resolve()
    payload = json.loads(evidence_path.read_text(encoding="utf-8"))
    execution_revision = str(revision_provenance.get("execution_revision", ""))
    control_revision = str(
        revision_provenance.get("control_revision", execution_revision)
    )
    stage_schema = payload.get("schema_version")
    history_backfill = (
        stage_schema
        == "formal-intraday-history-backfill-stage-evidence-v1"
    )
    if (
        stage_schema
        not in {
            "formal-intraday-interval-stage-evidence-v1",
            "formal-intraday-history-backfill-stage-evidence-v1",
        }
        or payload.get("status") != "complete"
        or payload.get("business_revision") != business_revision
        or payload.get("execution_revision") != execution_revision
        or payload.get("control_revision", execution_revision)
        != control_revision
        or Path(str(payload.get("continuation_root", ""))).resolve()
        != run_dir.resolve()
        or Path(str(payload.get("output_root", ""))).resolve()
        != output_root.resolve()
        or payload.get("interval_contract_sha256") != interval.get("sha256")
    ):
        raise ValueError("interval stage evidence identity mismatch")
    stages = payload.get("stages")
    if not isinstance(stages, Mapping):
        raise ValueError("interval stage evidence stages are missing")
    expected_tokens = {
        "l1_reference": ("scripts/run_l1_fetch.py",),
        "data_completeness_requested": (
            "scripts/audit_intraday_interval_completeness.py",
            "--requested-end",
        ),
        "data_completeness_accepted": (
            "scripts/audit_intraday_interval_completeness.py",
            "--requested-end",
        ),
        "quote_tick_audit": (
            "scripts/audit_intraday_interval_quote_ticks.py",
            "--end",
            str(interval["requested_end"]),
        ),
        "stock_day_absence_audit": (
            "scripts/audit_intraday_stock_day_absences.py",
            "--quote-audit",
            "--business-revision",
            business_revision,
            "--execution-revision",
            execution_revision,
        ),
        "panel_readiness": (
            "scripts/audit_intraday_interval_panel_readiness.py",
            "--accepted-end",
            str(interval["requested_end"]),
            "--frozen-historical-baseline-manifest",
        ),
        "calibration_handoff": (
            "scripts/import_intraday_interval_runtime_handoff.py",
        ),
        "panel_seed_import": (
            "scripts/import_intraday_interval_panel_seed.py",
        ),
        "panel_labels": (
            "scripts/run_formal_panel.py",
            "--interval-contract",
            "--build-labels",
        ),
        "factor_evaluation": (
            "scripts/evaluate_formal_factors.py",
            "--business-revision",
            business_revision,
        ),
        "interval_report": (
            "scripts/build_intraday_interval_report.py",
            "--interval-contract",
        ),
        "output_validation": (
            "scripts/validate_intraday_study_outputs.py",
            "--interval-contract",
        ),
        "notebooks": (
            "scripts/build_formal_notebooks.py",
            "--execute",
        ),
    }
    if history_backfill:
        expected_tokens = {
            "reference_seed_import": (
                "scripts/import_intraday_reference_seed.py",
                "--source-continuation-root",
            ),
            "reference_validation": (
                "scripts/validate_reference_cache.py",
                "--json-output",
            ),
            "prefix_data_completeness": (
                "scripts/audit_intraday_interval_completeness.py",
                "--requested-start",
                "2025-01-02",
            ),
            "prefix_quote_tick_audit": (
                "scripts/audit_intraday_interval_quote_ticks.py",
                "--start",
                "2025-01-02",
            ),
            "prefix_stock_day_absence_audit": (
                "scripts/audit_intraday_stock_day_absences.py",
                "--business-revision",
                business_revision,
                "--execution-revision",
                execution_revision,
            ),
            "prefix_panel_readiness": (
                "scripts/audit_intraday_interval_panel_readiness.py",
                "--requested-start",
                "2025-01-02",
            ),
            "unified_evidence": (
                "scripts/compose_intraday_history_backfill_evidence.py",
                "scripts/build_intraday_interval_contract.py",
            ),
            "runtime_handoff": (
                "scripts/import_intraday_interval_runtime_handoff.py",
                "--reference-seed-import",
            ),
            "panel_seed_import": (
                "scripts/import_intraday_interval_panel_seed.py",
                "--source-seed-start",
                "2026-01-05",
            ),
            "panel_labels": (
                "scripts/run_formal_panel.py",
                "--interval-contract",
                "--build-labels",
                "--resume",
            ),
            "factor_evaluation": (
                "scripts/evaluate_formal_factors.py",
                "--business-revision",
                business_revision,
            ),
            "interval_report": (
                "scripts/build_intraday_interval_report.py",
                "--interval-contract",
            ),
            "output_validation": (
                "scripts/validate_intraday_study_outputs.py",
                "--interval-contract",
            ),
            "notebooks": (
                "scripts/build_formal_notebooks.py",
                "--execute",
            ),
        }
    if set(stages) != set(expected_tokens):
        raise ValueError("interval stage evidence inventory mismatch")
    if payload.get("stage_order") not in (
        None,
        list(expected_tokens),
    ):
        raise ValueError("interval stage evidence order mismatch")
    if history_backfill and payload.get("stage_order") != list(expected_tokens):
        raise ValueError("history backfill stage order is missing")
    records: list[dict[str, object]] = []
    manifest_paths: set[str] = set()
    for stage, tokens in expected_tokens.items():
        declaration = stages.get(stage)
        if not isinstance(declaration, Mapping):
            raise ValueError(f"interval stage declaration is invalid: {stage}")
        pointer = Path(str(declaration.get("guard_pointer", ""))).resolve()
        if run_dir.resolve() not in pointer.parents:
            raise ValueError(f"interval guard pointer escapes run root: {stage}")
        expected_guard_revision = (
            control_revision
            if stage in {"output_validation", "notebooks"}
            else execution_revision
        )
        guard = _guard_manifest_from_pointer(
            pointer,
            expected_execution_revision=expected_guard_revision,
            allow_nonzero_exit=False,
        )
        if (
            declaration.get("guard_pointer_sha256") != file_sha256(pointer)
            or Path(
                str(declaration.get("guard_manifest", ""))
            ).resolve()
            != Path(str(guard["manifest_path"])).resolve()
            or declaration.get("guard_manifest_sha256")
            != guard["manifest_sha256"]
        ):
            raise ValueError(f"interval guard declaration changed: {stage}")
        argv = [str(value) for value in guard["argv"]]
        joined = "\n".join(argv)
        if any(token not in joined for token in tokens):
            raise ValueError(f"interval guard argv mismatch: {stage}")
        if stage in {"panel_labels", "factor_evaluation"}:
            if (
                _argv_option(argv, "--start") != interval["actual_start"]
                or _argv_option(argv, "--end") != interval["actual_end"]
            ):
                raise ValueError(f"interval stage date argv mismatch: {stage}")
        if stage == "panel_labels":
            if (
                _argv_option(argv, "--evaluation-id")
                != "intraday_open3m_vwap0944_0945_v1"
                or "interday_open1h_formal9_v1" in joined
                or "win_0930_1030" in joined
            ):
                raise ValueError("interval panel binding argv mismatch")
        if stage == "output_validation" and (
            _argv_option(argv, "--execution-revision")
            != execution_revision
            or (
                control_revision != execution_revision
                and _argv_option(argv, "--control-revision")
                != control_revision
            )
        ):
            raise ValueError("interval validation revision argv mismatch")
        if stage == "notebooks":
            if (
                _argv_option(argv, "--registry")
                != "PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml"
                or _argv_option(argv, "--evaluation-config")
                != (
                    "因子/algobench/configs/"
                    "formal_evaluation_intraday_2026q2_v1.yaml"
                )
                or "interday_open1h_formal9_v1" in joined
                or "win_0930_1030" in joined
            ):
                raise ValueError("interval Notebook guard argv mismatch")
        manifest_path = str(guard["manifest_path"])
        if manifest_path in manifest_paths:
            raise ValueError("interval stages must use distinct real guards")
        manifest_paths.add(manifest_path)
        output_manifest = declaration.get("output_manifest")
        if not isinstance(output_manifest, Mapping):
            raise ValueError(f"interval stage output manifest missing: {stage}")
        output_path = Path(str(output_manifest.get("path", ""))).resolve()
        if (
            not output_path.is_file()
            or output_manifest.get("sha256") != file_sha256(output_path)
            or output_manifest.get("bytes") != output_path.stat().st_size
        ):
            raise ValueError(f"interval stage output evidence changed: {stage}")
        if stage in {
            "data_completeness_requested",
            "data_completeness_accepted",
        }:
            requested_payload = json.loads(
                output_path.read_text(encoding="utf-8")
            )
            requested_start = str(
                requested_payload.get("requested_start", "")
            )
            requested_end = str(requested_payload.get("requested_end", ""))
            latest_complete_date = str(
                requested_payload.get("latest_complete_date", "")
            )
            json_output = _argv_option(argv, "--json-output")
            if (
                requested_payload.get("status") != "complete"
                or not requested_start
                or not requested_end
                or _argv_option(argv, "--requested-start")
                != requested_start
                or _argv_option(argv, "--requested-end") != requested_end
                or not json_output
                or Path(json_output).resolve() != output_path
                or (
                    interval.get("requested_end")
                    and latest_complete_date != interval["requested_end"]
                )
                or (
                    stage == "data_completeness_accepted"
                    and requested_end != interval.get("requested_end")
                )
            ):
                raise ValueError(
                    f"interval completeness argv mismatch: {stage}"
                )
        if stage == "quote_tick_audit":
            quote_payload = json.loads(
                output_path.read_text(encoding="utf-8")
            )
            if (
                quote_payload.get("status")
                not in {"passed", "complete", "diagnostic_failures_observed"}
                or quote_payload.get("start") != interval["requested_start"]
                or quote_payload.get("end") != interval["requested_end"]
                or _argv_option(argv, "--start")
                != quote_payload.get("start")
                or _argv_option(argv, "--end") != quote_payload.get("end")
                or not _argv_option(argv, "--json-output")
                or Path(_argv_option(argv, "--json-output")).resolve()
                != output_path
            ):
                raise ValueError("interval quote audit argv mismatch")
        if stage == "stock_day_absence_audit":
            absence_payload = json.loads(
                output_path.read_text(encoding="utf-8")
            )
            absence_binding = interval.get("stock_day_absence_evidence")
            if (
                not isinstance(absence_binding, Mapping)
                or absence_payload.get("schema_version")
                != "intraday-stock-day-absence-evidence-v1"
                or absence_payload.get("status") != "complete"
                or absence_payload.get("business_revision")
                != business_revision
                or absence_payload.get("execution_revision")
                != execution_revision
                or absence_payload.get("requested_start")
                != interval["requested_start"]
                or absence_payload.get("requested_end")
                != interval["requested_end"]
                or absence_binding.get("path") != str(output_path)
                or absence_binding.get("sha256") != file_sha256(output_path)
                or absence_binding.get("identity_count")
                != absence_payload.get("identity_count")
                or absence_binding.get("identities_sha256")
                != absence_payload.get("identities_sha256")
                or _argv_option(argv, "--requested-start")
                != interval["requested_start"]
                or _argv_option(argv, "--requested-end")
                != interval["requested_end"]
                or Path(_argv_option(argv, "--quote-audit")).resolve()
                != Path(
                    str(absence_payload.get("quote_audit", {}).get("path", ""))
                ).resolve()
                or Path(_argv_option(argv, "--json-output")).resolve()
                != output_path
            ):
                raise ValueError("interval stock-day absence argv mismatch")
        if history_backfill and stage == "prefix_data_completeness":
            prefix_payload = json.loads(output_path.read_text(encoding="utf-8"))
            if (
                prefix_payload.get("status") != "complete"
                or prefix_payload.get("requested_start") != "2025-01-02"
                or not str(prefix_payload.get("latest_complete_date", "")).startswith("2025-")
                or _argv_option(argv, "--requested-end")
                != prefix_payload.get("requested_end")
            ):
                raise ValueError("history backfill prefix completeness mismatch")
        if history_backfill and stage == "prefix_quote_tick_audit":
            prefix_quote = json.loads(output_path.read_text(encoding="utf-8"))
            if (
                prefix_quote.get("start") != "2025-01-02"
                or not str(prefix_quote.get("end", "")).startswith("2025-")
                or _argv_option(argv, "--start") != prefix_quote.get("start")
                or _argv_option(argv, "--end") != prefix_quote.get("end")
            ):
                raise ValueError("history backfill prefix quote audit mismatch")
        if stage == "panel_readiness":
            readiness_payload = json.loads(
                output_path.read_text(encoding="utf-8")
            )
            if (
                readiness_payload.get("status")
                not in {"complete", "accepted_dates_with_rejections"}
                or readiness_payload.get("requested_start")
                != interval["requested_start"]
                or readiness_payload.get("requested_end")
                != interval["requested_end"]
                or readiness_payload.get("latest_panel_ready_date")
                != interval["actual_end"]
                or _argv_option(argv, "--requested-start")
                != readiness_payload.get("requested_start")
                or _argv_option(argv, "--requested-end")
                != readiness_payload.get("requested_end")
                or _argv_option(argv, "--accepted-end")
                != interval["requested_end"]
                or _argv_option(argv, "--stock-day-absence-evidence")
                != str(
                    interval.get("stock_day_absence_evidence", {}).get(
                        "path", ""
                    )
                )
                or _argv_option(argv, "--business-revision")
                != business_revision
                or _argv_option(argv, "--execution-revision")
                != execution_revision
                or not _argv_option(argv, "--json-output")
                or Path(_argv_option(argv, "--json-output")).resolve()
                != output_path
            ):
                raise ValueError("interval panel readiness argv mismatch")
        records.append(
            {
                "stage": stage,
                "provenance_mode": "current_stage_evidence",
                "output_manifest": dict(output_manifest),
                **guard,
            }
        )
    return {
        "resource_usage": {
            "guard_execution_count": len(records),
            "memory_max": "100G",
            "max_scope_memory_peak_bytes": max(
                int(value["memory_peak_bytes"]) for value in records
            ),
            "guard_memory_peaks": {
                str(value["stage"]): value["memory_peak_bytes"]
                for value in records
            },
            "resource_values_are_unique_guard_executions": True,
        },
        "execution_observability": {
            "schema_version": (
                stage_schema
            ),
            "path": str(evidence_path),
            "sha256": file_sha256(evidence_path),
            "run_dir": str(run_dir),
            "current_stage_evidence": records,
            "inherited_stage_evidence": [],
            "business_log_root": str(run_dir / "logs"),
            "output_root": str(output_root),
        },
    }


def _copy_file_no_clobber(source: Path, target: Path) -> None:
    if target.exists():
        raise FileExistsError(target)
    created = False
    try:
        with source.open("rb") as input_stream, target.open("xb") as output_stream:
            created = True
            shutil.copyfileobj(input_stream, output_stream, 1024 * 1024)
            output_stream.flush()
            os.fsync(output_stream.fileno())
    except BaseException:
        if created and target.exists():
            target.unlink()
        raise


def _build_and_publish_notebook_archive(
    *,
    notebook_manifest: Path,
    local_cache_root: Path,
    local_archive: Path,
    target_archive: Path,
    target_sha256: Path,
) -> dict[str, object]:
    manifest_path = notebook_manifest.expanduser().resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    cache = local_cache_root.expanduser().resolve()
    archive = local_archive.expanduser().resolve()
    target = target_archive.expanduser().resolve()
    sha_target = target_sha256.expanduser().resolve()
    if (
        str(manifest.get("notebook_local_cache_root", ""))
        != str(cache)
        or not cache.is_dir()
        or _filesystem_type(cache).lower().startswith("fuse")
        or archive.parent != cache
        or archive.exists()
        or target.exists()
        or sha_target.exists()
        or target.parent != sha_target.parent
    ):
        raise ValueError("Notebook archive publication contract mismatch")
    notebooks = manifest.get("notebooks")
    if not isinstance(notebooks, list) or len(notebooks) != 165:
        raise ValueError("Notebook archive inventory must contain 165 files")
    hash_lines: list[str] = []
    local_files: list[tuple[Path, str]] = []
    total_bytes = 0
    for value in notebooks:
        if not isinstance(value, Mapping):
            raise ValueError("Notebook archive record is invalid")
        relative = Path(str(value.get("relative_path", "")))
        path = (cache / relative).resolve()
        if (
            relative.is_absolute()
            or cache not in path.parents
            or not path.is_file()
            or file_sha256(path) != value.get("sha256")
            or path.stat().st_size != value.get("bytes")
        ):
            raise ValueError(f"local Notebook cache mismatch: {relative}")
        local_files.append((path, relative.as_posix()))
        total_bytes += path.stat().st_size
        hash_lines.append(f"{value['sha256']}  notebooks/{relative.as_posix()}")
    cache_manifest = cache / notebook_manifest.name
    if (
        not cache_manifest.is_file()
        or file_sha256(cache_manifest) != file_sha256(manifest_path)
    ):
        raise ValueError("local and official Notebook manifests differ")
    sums_path = cache / "NOTEBOOK_SHA256SUMS"
    if sums_path.exists():
        raise FileExistsError(sums_path)
    sums_path.write_text("\n".join(hash_lines) + "\n", encoding="utf-8")

    archive_started_at = datetime.now(timezone.utc)
    archive_started = time.perf_counter()
    with tarfile.open(archive, "w:gz") as bundle:
        for path, relative in local_files:
            bundle.add(path, arcname=f"notebooks/{relative}", recursive=False)
        bundle.add(
            cache_manifest,
            arcname=f"notebooks/{notebook_manifest.name}",
            recursive=False,
        )
        bundle.add(
            sums_path,
            arcname="notebooks/NOTEBOOK_SHA256SUMS",
            recursive=False,
        )
    archive_seconds = time.perf_counter() - archive_started
    archive_ended_at = datetime.now(timezone.utc)
    archive_hash = file_sha256(archive)
    archive_bytes = archive.stat().st_size

    upload_started_at = datetime.now(timezone.utc)
    upload_started = time.perf_counter()
    _copy_file_no_clobber(archive, target)
    upload_seconds = time.perf_counter() - upload_started
    upload_ended_at = datetime.now(timezone.utc)
    verify_started_at = datetime.now(timezone.utc)
    verify_started = time.perf_counter()
    if target.stat().st_size != archive_bytes or file_sha256(target) != archive_hash:
        raise ValueError("published Notebook archive verification failed")
    verify_seconds = time.perf_counter() - verify_started
    verify_ended_at = datetime.now(timezone.utc)
    local_sha = cache / "FORMAL_NOTEBOOKS_SHA256SUMS"
    local_sha.write_text(
        f"{archive_hash}  {target.name}\n",
        encoding="utf-8",
    )
    _copy_file_no_clobber(local_sha, sha_target)
    return {
        "local_cache_root": str(cache),
        "local_archive": str(archive),
        "target_archive": str(target),
        "target_sha256": str(sha_target),
        "bytes": archive_bytes,
        "sha256": archive_hash,
        "notebook_count": len(local_files),
        "performance": {
            "local_tar_gz": {
                "started_at": archive_started_at.isoformat(),
                "ended_at": archive_ended_at.isoformat(),
                "wall_seconds": archive_seconds,
                "file_count": len(local_files) + 2,
                "total_bytes": archive_bytes,
                "source_fstype": _filesystem_type(cache),
                "target_fstype": _filesystem_type(cache),
                "errors": 0,
                "retries": 0,
            },
            "tar_gz_upload": {
                "started_at": upload_started_at.isoformat(),
                "ended_at": upload_ended_at.isoformat(),
                "wall_seconds": upload_seconds,
                "file_count": 1,
                "total_bytes": archive_bytes,
                "source_fstype": _filesystem_type(cache),
                "target_fstype": _filesystem_type(target.parent),
                "errors": 0,
                "retries": 0,
            },
            "remote_tar_gz_sha256": {
                "started_at": verify_started_at.isoformat(),
                "ended_at": verify_ended_at.isoformat(),
                "wall_seconds": verify_seconds,
                "file_count": 1,
                "total_bytes": archive_bytes,
                "source_fstype": _filesystem_type(target.parent),
                "target_fstype": _filesystem_type(target.parent),
                "errors": 0,
                "retries": 0,
            },
        },
    }


def _validate_notebook_manifest(
    path: str | Path,
    *,
    output_root: Path,
    revision: str,
    expected_evaluation_hashes: Mapping[str, str],
    expected_record_ids: set[str],
    expected_excluded_ids: set[str],
    expected_evaluation_ids: Sequence[str],
    expected_pre_result: Mapping[str, str],
    expected_revision_provenance: Mapping[str, object],
) -> dict[str, object]:
    manifest_path = Path(path).expanduser().resolve()
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != NOTEBOOK_SCHEMA_VERSION:
        raise ValueError("Notebook execution manifest schema mismatch")
    if payload.get("status") != "complete":
        raise ValueError("Notebook execution manifest is not complete")
    if payload.get("revision") != revision:
        raise ValueError("Notebook execution manifest revision mismatch")
    if expected_revision_provenance and payload.get(
        "revision_provenance"
    ) != dict(expected_revision_provenance):
        raise ValueError("Notebook control provenance mismatch")
    if Path(str(payload.get("output_root", ""))).resolve() != output_root:
        raise ValueError("Notebook execution manifest output root mismatch")
    expected_count = len(expected_record_ids)
    excluded_count = len(expected_excluded_ids)
    for key, expected in (
        ("expected", expected_count),
        ("generated", expected_count),
        ("executed", expected_count),
        ("failed", 0),
        ("excluded", excluded_count),
    ):
        if payload.get(key) != expected:
            raise ValueError(f"Notebook execution count mismatch: {key}")
    if set(payload.get("excluded_record_ids", ())) != expected_excluded_ids:
        raise ValueError("Notebook execution exclusion inventory mismatch")
    if payload.get("evaluation_manifest_hashes") != dict(
        expected_evaluation_hashes
    ):
        raise ValueError("Notebook evaluation manifest hashes mismatch")
    if payload.get("formal_study_result") != dict(expected_pre_result):
        raise ValueError("Notebook pre-result backreference mismatch")
    target_root = Path(str(payload.get("notebook_target_root", ""))).resolve()
    notebooks = payload.get("notebooks")
    if not isinstance(notebooks, list) or len(notebooks) != expected_count:
        raise ValueError("Notebook artifact inventory mismatch")
    observed_record_ids: set[str] = set()
    for item in notebooks:
        if not isinstance(item, Mapping):
            raise ValueError("Notebook artifact declaration must be a mapping")
        record_id = str(item.get("record_id", ""))
        if record_id in observed_record_ids:
            raise ValueError(f"duplicate Notebook record_id: {record_id}")
        observed_record_ids.add(record_id)
        relative = Path(str(item.get("relative_path", "")))
        if relative.is_absolute() or not relative.parts:
            raise ValueError(f"invalid Notebook relative path: {record_id}")
        notebook_path = (target_root / relative).resolve()
        if target_root not in notebook_path.parents:
            raise ValueError(f"Notebook path escapes target root: {record_id}")
        if file_sha256(notebook_path) != item.get("sha256"):
            raise ValueError(f"Notebook hash mismatch: {record_id}")
        if (
            expected_revision_provenance
            and notebook_path.stat().st_size != item.get("bytes")
        ):
            raise ValueError(f"Notebook byte size mismatch: {record_id}")
        notebook = json.loads(notebook_path.read_text(encoding="utf-8"))
        metadata = notebook.get("metadata", {}).get("sirui", {})
        if metadata.get("record_id") != record_id:
            raise ValueError(f"Notebook metadata record mismatch: {record_id}")
        if metadata.get("template_state") != "executed":
            raise ValueError(f"Notebook was not fully executed: {record_id}")
        if tuple(expected_evaluation_ids) == (
            "intraday_open3m_vwap0944_0945_v1",
        ):
            encoded_notebook = json.dumps(notebook, ensure_ascii=False)
            forbidden_tokens = (
                "interday_open1h_formal9_v1",
                "formal9_d1_1030_v1",
                "win_0930_1030",
            )
            if any(token in encoded_notebook for token in forbidden_tokens):
                raise ValueError(
                    f"Notebook contains excluded interday content: {record_id}"
                )
        evaluations = metadata.get("evaluations")
        if not isinstance(evaluations, list) or tuple(
            value.get("evaluation_id") for value in evaluations
        ) != tuple(expected_evaluation_ids):
            raise ValueError(f"Notebook binding inventory mismatch: {record_id}")
        code_cells = [
            cell for cell in notebook.get("cells", ()) if cell.get("cell_type") == "code"
        ]
        if not code_cells or any(
            cell.get("execution_count") is None for cell in code_cells
        ):
            raise ValueError(f"Notebook has unexecuted code cells: {record_id}")
        if any(
            output.get("output_type") == "error"
            for cell in code_cells
            for output in cell.get("outputs", ())
        ):
            raise ValueError(f"Notebook has error output: {record_id}")
    if observed_record_ids != expected_record_ids:
        raise ValueError("Notebook study-active record inventory mismatch")
    return {
        "status": "complete",
        "expected": expected_count,
        "generated": expected_count,
        "executed": expected_count,
        "failed": 0,
        "excluded": excluded_count,
        "manifest_path": str(manifest_path),
        "manifest_sha256": file_sha256(manifest_path),
        "target_root": str(target_root),
        "local_cache_root": payload.get("notebook_local_cache_root"),
        "publication": payload.get("publication"),
        "performance": payload.get("performance"),
        "pre_result_backreference_valid": True,
    }


def _guard_evidence(
    run_dir: Path,
    *,
    output_root: Path,
    revision: str,
    evaluation_dates: Sequence[str],
    config,
) -> dict[str, object]:
    pointer_root = run_dir / "guards"
    pointers = sorted(pointer_root.glob("*.manifest_path"))
    if not pointers:
        raise FileNotFoundError(f"no guard manifest pointers under {pointer_root}")
    short_revision = revision[:8]
    if config.evaluation_ids == ("intraday_open3m_vwap0944_0945_v1",):
        expected_names = {
            f"q2_intraday_handoff_{short_revision}",
            f"q2_observations_open3m_v1_{short_revision}",
            f"q2_theta_open3m_v1_{short_revision}",
            f"q2_baseline_open3m_v1_{short_revision}",
            f"q2_intraday_evaluation_panel_{short_revision}",
            f"q2_intraday_factor_evaluation_{short_revision}",
            f"q2_intraday_validation_{short_revision}",
            f"q2_intraday_notebooks_{short_revision}",
        }
    else:
        expected_names = {
            f"q2_l1_turnover_{short_revision}",
            f"q2_liquidity_groups_{short_revision}",
            f"q2_calibration_panel_{short_revision}",
            f"q2_evaluation_panel_{short_revision}",
            f"q2_factor_evaluation_{short_revision}",
            f"q2_notebooks_{short_revision}",
        }
        for window_id in ("open1h_v1", "open3m_v1"):
            expected_names.update(
                {
                    f"q2_observations_{window_id}_{short_revision}",
                    f"q2_theta_{window_id}_{short_revision}",
                    f"q2_baseline_{window_id}_{short_revision}",
                }
            )
    entries: list[dict[str, object]] = []
    peaks: list[int] = []
    observed_names: set[str] = set()
    for pointer in pointers:
        manifest_path = Path(pointer.read_text(encoding="utf-8").strip()).resolve()
        if output_root not in manifest_path.parents:
            raise ValueError(f"guard manifest is outside output root: {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        name = str(manifest.get("name", ""))
        if not name or name in observed_names:
            raise ValueError(f"duplicate or missing guard name: {manifest_path}")
        observed_names.add(name)
        if manifest.get("git_revision") != revision:
            raise ValueError(f"guard revision mismatch: {manifest_path}")
        if manifest.get("exit_code") != 0:
            raise ValueError(f"guard manifest is not successful: {manifest_path}")
        if manifest.get("termination_reason") is not None or manifest.get(
            "guard_error"
        ) not in (None, ""):
            raise ValueError(f"guard terminated abnormally: {manifest_path}")
        if manifest.get("memory_max") != "100G":
            raise ValueError(f"guard memory limit mismatch: {manifest_path}")
        watchdog = manifest.get("watchdog")
        if (
            not isinstance(watchdog, Mapping)
            or watchdog.get("enabled") is not True
            or watchdog.get("triggered") is not False
        ):
            raise ValueError(f"guard watchdog is missing: {manifest_path}")
        log_path = run_dir / "logs" / f"{name}.log"
        if not log_path.is_file():
            raise FileNotFoundError(log_path)
        scope = manifest.get("scope")
        parent = manifest.get("parent_slice")
        scope_delta = (
            scope.get("events_delta", {}) if isinstance(scope, Mapping) else {}
        )
        parent_delta = (
            parent.get("events_delta", {}) if isinstance(parent, Mapping) else {}
        )
        if any(int(scope_delta.get(key, 0)) for key in ("max", "oom", "oom_kill")):
            raise ValueError(f"guard scope recorded a memory event: {manifest_path}")
        if int(parent_delta.get("oom_kill", 0)):
            raise ValueError(f"guard parent recorded an OOM kill: {manifest_path}")
        peak = int(manifest.get("scope_memory_peak_bytes", 0))
        peaks.append(peak)
        entries.append(
            {
                "name": name,
                "pointer": str(pointer),
                "manifest_path": str(manifest_path),
                "manifest_sha256": file_sha256(manifest_path),
                "log": str(log_path),
                "memory_peak_bytes": peak,
                "mode": manifest.get("mode"),
                "start_ts": manifest.get("start_ts"),
                "end_ts": manifest.get("end_ts"),
                "scope_events_delta": dict(scope_delta),
                "parent_events_delta": dict(parent_delta),
                "psi_memory": manifest.get("psi_memory"),
                "watchdog": dict(watchdog),
            }
        )
    if observed_names != expected_names:
        raise ValueError(
            "guard task inventory mismatch: "
            f"missing={sorted(expected_names - observed_names)}, "
            f"unexpected={sorted(observed_names - expected_names)}"
        )
    return {
        "resource_usage": {
            "guarded_stage_count": len(entries),
            "memory_max": "100G",
            "max_scope_memory_peak_bytes": max(peaks, default=0),
            "stage_memory_peaks": {
                str(item["name"]): item["memory_peak_bytes"] for item in entries
            },
        },
        "execution_observability": {
            "run_dir": str(run_dir),
            "guard_manifests": entries,
            "guard_pointer_count": len(entries),
            "business_log_root": str(run_dir / "logs"),
        },
    }


def _fallback_distribution(output_root: Path) -> dict[str, object]:
    root = output_root / "hist_baselines" / "hist_baseline_v1"
    counts: dict[str, int] = {}
    files = 0
    for path in sorted(root.rglob("*.parquet")):
        if "fallback_level" not in pq.read_schema(path).names:
            continue
        frame = pd.read_parquet(path, columns=["fallback_level"])
        files += 1
        for value, count in frame["fallback_level"].value_counts(
            dropna=False
        ).items():
            key = "null" if pd.isna(value) else str(int(value))
            counts[key] = counts.get(key, 0) + int(count)
    return {
        "source_root": str(root),
        "artifact_files": files,
        "fallback_level_counts": counts,
    }


def atomic_write_json(payload: Mapping[str, object], path: str | Path) -> Path:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(target)
    return target


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "preflight",
            "dates",
            "validate-resume",
            "prepare",
            "complete",
            "fail",
        ),
    )
    parser.add_argument("--study-config", type=Path, default=DEFAULT_STUDY_CONFIG)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--revision")
    parser.add_argument("--business-revision")
    parser.add_argument("--execution-revision")
    parser.add_argument("--control-revision")
    parser.add_argument("--control-script-sha256")
    parser.add_argument(
        "--compatibility-schema-version",
        default=CONTROL_PROVENANCE_SCHEMA_VERSION,
    )
    parser.add_argument("--compatibility-patch-sha256")
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--start-epoch", type=float)
    parser.add_argument("--pre-notebook-result", type=Path)
    parser.add_argument("--notebook-manifest", type=Path)
    parser.add_argument("--canonical-panel-evidence", type=Path)
    parser.add_argument("--factor-continuation-root", type=Path)
    parser.add_argument("--current-stage-ledger", type=Path)
    parser.add_argument("--current-guard-pointer", type=Path)
    parser.add_argument("--notebook-guard-pointer", type=Path)
    parser.add_argument("--notebook-local-cache-root", type=Path)
    parser.add_argument("--notebook-archive", type=Path)
    parser.add_argument("--notebook-archive-target", type=Path)
    parser.add_argument("--notebook-archive-sha256-target", type=Path)
    parser.add_argument("--interval-contract", type=Path)
    parser.add_argument("--interval-stage-evidence", type=Path)
    parser.add_argument("--business-validator", type=Path)
    parser.add_argument("--error")
    parser.add_argument(
        "--phase",
        choices=("calibration", "evaluation"),
        default="calibration",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "preflight":
        payload = preflight_payload(
            args.study_config,
            args.output_root,
            phase=args.phase,
        )
        if args.json_output is not None:
            atomic_write_json(payload, args.json_output)
        print(json.dumps(payload, ensure_ascii=True, sort_keys=True))
        return 0
    if args.command == "dates":
        for day in completed_panel_dates(
            args.study_config,
            args.output_root,
            interval_contract=args.interval_contract,
        ):
            print(day)
        return 0
    if args.revision and args.business_revision:
        raise ValueError("--revision and --business-revision are mutually exclusive")
    if args.business_revision:
        if not all(
            (
                args.execution_revision,
                args.control_revision,
                args.control_script_sha256,
            )
        ):
            raise ValueError(
                "split revision mode requires execution/control revisions "
                "and the control script SHA-256"
            )
        revision = args.business_revision
        revision_provenance = _revision_provenance(
            business_revision=revision,
            execution_revision=str(args.execution_revision),
            control_revision=str(args.control_revision),
            expected_control_script_sha256=str(
                args.control_script_sha256
            ),
            compatibility_schema_version=(
                args.compatibility_schema_version
            ),
            compatibility_patch_sha256=args.compatibility_patch_sha256,
        )
    else:
        if not args.revision or args.revision != git_revision():
            raise ValueError("--revision must match the current checkout")
        revision = args.revision
        revision_provenance = _revision_provenance(
            business_revision=revision,
            execution_revision=revision,
            control_revision=revision,
            expected_control_script_sha256=file_sha256(
                Path(__file__).resolve()
            ),
            compatibility_schema_version=(
                CONTROL_PROVENANCE_SCHEMA_VERSION
            ),
            compatibility_patch_sha256=None,
        )
    if args.command == "validate-resume":
        if (
            not args.business_revision
            or args.business_validator is None
            or args.run_dir is None
            or args.json_output is None
        ):
            raise ValueError(
                "validate-resume requires split revisions, --run-dir, "
                "--business-validator, and --json-output"
            )
        expected_output = (
            args.output_root.expanduser().resolve().parent
            / "INTRADAY_VALIDATION.json"
        )
        if args.json_output.expanduser().resolve() != expected_output:
            raise ValueError(
                "validate-resume JSON output must be the source validation path"
            )
        payload = validate_resume_intraday_outputs(
            args.study_config,
            args.output_root,
            business_revision=revision,
            business_validator=args.business_validator,
            run_dir=args.run_dir,
            revision_provenance=revision_provenance,
        )
        written = atomic_write_json(payload, args.json_output)
        print(json.dumps({"result_path": str(written)}, ensure_ascii=True))
        return 0
    if args.run_dir is None:
        raise ValueError("prepare/complete/fail require --run-dir")
    start_epoch = (
        float(args.start_epoch)
        if args.start_epoch is not None
        else time.time()
    )
    if args.command == "fail":
        payload = failed_study_result(
            args.study_config,
            args.output_root,
            revision=revision,
            run_dir=args.run_dir,
            start_epoch=start_epoch,
            error=args.error or "unspecified runner failure",
            revision_provenance=revision_provenance,
        )
        target = args.json_output or (args.output_root / "FORMAL_STUDY_RESULT.json")
    elif args.command == "prepare":
        payload = prepare_study_result(
            args.study_config,
            args.output_root,
            revision=revision,
            run_dir=args.run_dir,
            start_epoch=start_epoch,
            revision_provenance=revision_provenance,
            interval_contract=args.interval_contract,
        )
        target = args.json_output or (
            args.output_root / "FORMAL_STUDY_RESULT_PRE_NOTEBOOK.json"
        )
    else:
        if args.pre_notebook_result is None or args.notebook_manifest is None:
            raise ValueError(
                "complete requires --pre-notebook-result and --notebook-manifest"
            )
        payload = complete_study_result(
            args.study_config,
            args.output_root,
            revision=revision,
            run_dir=args.run_dir,
            start_epoch=start_epoch,
            pre_notebook_result=args.pre_notebook_result,
            notebook_manifest=args.notebook_manifest,
            revision_provenance=revision_provenance,
            canonical_panel_evidence=args.canonical_panel_evidence,
            factor_continuation_root=args.factor_continuation_root,
            current_stage_ledger=args.current_stage_ledger,
            current_guard_pointer=args.current_guard_pointer,
            notebook_guard_pointer=args.notebook_guard_pointer,
            notebook_local_cache_root=args.notebook_local_cache_root,
            notebook_archive=args.notebook_archive,
            notebook_archive_target=args.notebook_archive_target,
            notebook_archive_sha256_target=(
                args.notebook_archive_sha256_target
            ),
            interval_contract=args.interval_contract,
            interval_stage_evidence=args.interval_stage_evidence,
        )
        target = args.json_output or (args.output_root / "FORMAL_STUDY_RESULT.json")
    written = atomic_write_json(payload, target)
    print(json.dumps({"result_path": str(written)}, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
