#!/usr/bin/env python3
"""Validate, enumerate, and seal the frozen 2026Q2 formal study."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
from typing import Mapping, Sequence

import pandas as pd
import pyarrow.parquet as pq


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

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


DEFAULT_STUDY_CONFIG = (
    REPO_ROOT / "因子" / "algobench" / "configs" / "formal_logic_eval_2026q2.yaml"
)
L2_GATEWAY = REPO_ROOT / "lv2_snapshot_workspace" / "src" / "snapshot" / "io.py"
RESULT_SCHEMA_VERSION = "formal-logic-study-result-v1"
PRE_NOTEBOOK_SCHEMA_VERSION = "formal-logic-study-pre-notebook-v1"
NOTEBOOK_SCHEMA_VERSION = "formal-notebook-execution-v1"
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
) -> tuple[str, ...]:
    config = load_formal_study(study_config)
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
            if config.evaluation.start <= day <= config.evaluation.end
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
    mapping_path = Path(output_root).expanduser().resolve() / LIQUIDITY_DATE_MAPPING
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
) -> dict[str, dict[str, object]]:
    config = load_formal_study(study_config)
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
            date_range.get("start") != config.evaluation.start
            or date_range.get("end") != config.evaluation.end
            or len(observed_days) != payload.get("date_count")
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
) -> dict[str, object]:
    """Validate the immutable source-to-target intraday calibration handoff."""

    config = load_formal_study(study_config)
    root = Path(output_root).expanduser().resolve()
    path = root / "CALIBRATION_HANDOFF.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") == "intraday_calibration_handoff_v2":
        return _runtime_bundle_calibration_handoff_evidence(
            config=config,
            root=root,
            path=path,
            payload=payload,
            revision=revision,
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
        "target_study_inventory": dict(scope_inventory),
        "interday_calibration_artifacts": dict(excluded),
    }


def _runtime_bundle_calibration_handoff_evidence(
    *,
    config,
    root: Path,
    path: Path,
    payload: Mapping[str, object],
    revision: str,
) -> dict[str, object]:
    """Validate the feasibility pipeline's audited open3m-only handoff."""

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
    if (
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
    reference = runtime.get("source_reference")
    target_reference = root / "anchors" / "raw" / "reference"
    if (
        not isinstance(reference, Mapping)
        or not target_reference.is_symlink()
        or target_reference.resolve()
        != Path(str(reference.get("resolved_path", ""))).resolve()
    ):
        raise ValueError("runtime-bundle reference handoff target mismatch")
    reference_artifacts = reference.get("artifacts")
    if not isinstance(reference_artifacts, list) or not reference_artifacts:
        raise ValueError("runtime-bundle reference inventory is missing")
    for record in reference_artifacts:
        if not isinstance(record, Mapping):
            raise ValueError("runtime-bundle reference inventory is invalid")
        artifact = Path(str(record.get("path", ""))).expanduser().resolve()
        if (
            not artifact.is_relative_to(target_reference.resolve())
            or not artifact.is_file()
            or artifact.stat().st_size != record.get("bytes")
            or file_sha256(artifact) != record.get("sha256")
        ):
            raise ValueError(
                f"runtime-bundle reference artifact mismatch: {artifact}"
            )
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

    return {
        "status": "complete",
        "path": str(path),
        "sha256": file_sha256(path),
        "handoff_schema_version": "intraday_calibration_handoff_v2",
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


def intraday_validation_evidence(
    study_config: str | Path,
    output_root: str | Path,
    *,
    revision: str,
) -> dict[str, object] | None:
    config = load_formal_study(study_config)
    if config.evaluation_ids != ("intraday_open3m_vwap0944_0945_v1",):
        return None
    root = Path(output_root).expanduser().resolve()
    path = root / "INTRADAY_VALIDATION.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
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
    ):
        raise ValueError("intraday validation evidence mismatch")
    return {
        "status": "complete",
        "path": str(path),
        "sha256": file_sha256(path),
        "panel": payload.get("panel"),
        "labels": payload.get("labels"),
        "evaluation": payload.get("evaluation"),
        "historical_baselines": payload.get("historical_baselines"),
        "calibration_comparison": payload.get("calibration_comparison"),
        "forbidden_artifacts": payload.get("forbidden_artifacts"),
    }


def prepare_study_result(
    study_config: str | Path,
    output_root: str | Path,
    *,
    revision: str,
    run_dir: str | Path,
    start_epoch: float,
) -> dict[str, object]:
    config = load_formal_study(study_config)
    root = Path(output_root).expanduser().resolve()
    evaluation_evidence = evaluation_manifest_evidence(
        config.source_path,
        root,
        revision=revision,
    )
    dates = completed_panel_dates(config.source_path, root)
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
        )
        if config.evaluation_ids
        == ("intraday_open3m_vwap0944_0945_v1",)
        else None
    )
    validation_evidence = intraday_validation_evidence(
        config.source_path,
        root,
        revision=revision,
    )
    return {
        "schema_version": PRE_NOTEBOOK_SCHEMA_VERSION,
        "status": "pending_notebooks",
        "study_id": config.study_id,
        "revision": revision,
        "output_root": str(root),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "wall_seconds": max(0.0, time.time() - float(start_epoch)),
        "train_artifact_mode": config.evaluation.train_artifact_mode,
        "pair_scoring_mode": config.evaluation.pair_scoring_mode,
        "event_replay_mode": config.evaluation.event_replay_mode,
        "evaluation_dates": list(dates),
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
) -> dict[str, object]:
    config = load_formal_study(study_config)
    return {
        "schema_version": RESULT_SCHEMA_VERSION,
        "status": "failed",
        "study_id": config.study_id,
        "revision": revision,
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
) -> dict[str, object]:
    config = load_formal_study(study_config)
    root = Path(output_root).expanduser().resolve()
    run = Path(run_dir).expanduser().resolve()
    pre_path = Path(pre_notebook_result).expanduser().resolve()
    pre_payload = json.loads(pre_path.read_text(encoding="utf-8"))
    if pre_payload.get("schema_version") != PRE_NOTEBOOK_SCHEMA_VERSION:
        raise ValueError("pre-Notebook result schema mismatch")
    if pre_payload.get("revision") != revision:
        raise ValueError("pre-Notebook result revision mismatch")
    if Path(str(pre_payload.get("output_root", ""))).resolve() != root:
        raise ValueError("pre-Notebook result output root mismatch")
    evaluation_evidence = evaluation_manifest_evidence(
        config.source_path,
        root,
        revision=revision,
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
        )
        if config.evaluation_ids
        == ("intraday_open3m_vwap0944_0945_v1",)
        else None
    )
    if pre_payload.get("calibration_handoff") != handoff_evidence:
        raise ValueError("calibration handoff changed after pre-Notebook result")
    validation_evidence = intraday_validation_evidence(
        config.source_path,
        root,
        revision=revision,
    )
    if pre_payload.get("intraday_validation") != validation_evidence:
        raise ValueError("intraday validation changed after pre-Notebook result")
    dates = completed_panel_dates(config.source_path, root)
    if pre_payload.get("evaluation_dates") != list(dates):
        raise ValueError("pre-Notebook evaluation date inventory mismatch")
    selection = select_study_registry(load_preregister_document(config.registry))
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
    )
    guards = _guard_evidence(
        run,
        output_root=root,
        revision=revision,
        evaluation_dates=dates,
        config=config,
    )
    fallback_distribution = _fallback_distribution(root)
    notebook_path = Path(notebook_manifest).expanduser().resolve()
    result = {
        "schema_version": RESULT_SCHEMA_VERSION,
        "status": "complete",
        "study_id": config.study_id,
        "revision": revision,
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
        },
        "execution_observability": guards["execution_observability"],
    }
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
) -> dict[str, object]:
    manifest_path = Path(path).expanduser().resolve()
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != NOTEBOOK_SCHEMA_VERSION:
        raise ValueError("Notebook execution manifest schema mismatch")
    if payload.get("status") != "complete":
        raise ValueError("Notebook execution manifest is not complete")
    if payload.get("revision") != revision:
        raise ValueError("Notebook execution manifest revision mismatch")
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
        "command", choices=("preflight", "dates", "prepare", "complete", "fail")
    )
    parser.add_argument("--study-config", type=Path, default=DEFAULT_STUDY_CONFIG)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--revision")
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--start-epoch", type=float)
    parser.add_argument("--pre-notebook-result", type=Path)
    parser.add_argument("--notebook-manifest", type=Path)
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
        for day in completed_panel_dates(args.study_config, args.output_root):
            print(day)
        return 0
    if not args.revision or args.revision != git_revision():
        raise ValueError("--revision must match the current checkout")
    if args.run_dir is None or args.start_epoch is None:
        raise ValueError("prepare/complete require --run-dir and --start-epoch")
    if args.command == "fail":
        payload = failed_study_result(
            args.study_config,
            args.output_root,
            revision=args.revision,
            run_dir=args.run_dir,
            start_epoch=args.start_epoch,
            error=args.error or "unspecified runner failure",
        )
        target = args.json_output or (args.output_root / "FORMAL_STUDY_RESULT.json")
    elif args.command == "prepare":
        payload = prepare_study_result(
            args.study_config,
            args.output_root,
            revision=args.revision,
            run_dir=args.run_dir,
            start_epoch=args.start_epoch,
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
            revision=args.revision,
            run_dir=args.run_dir,
            start_epoch=args.start_epoch,
            pre_notebook_result=args.pre_notebook_result,
            notebook_manifest=args.notebook_manifest,
        )
        target = args.json_output or (args.output_root / "FORMAL_STUDY_RESULT.json")
    written = atomic_write_json(payload, target)
    print(json.dumps({"result_path": str(written)}, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
