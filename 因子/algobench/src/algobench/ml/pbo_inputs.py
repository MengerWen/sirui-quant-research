"""Deterministic Development-only producer for aligned PBO input artifacts."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from .artifacts import atomic_write_bytes, atomic_write_json, sha256_file
from .contracts import ContractError, logical_hash
from .no_rf_contract import NO_RF_FAMILY


HEX40 = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")
PBO_DAILY_PARENT_FAMILIES: Mapping[str, frozenset[str]] = {
    "raw_linear_daily_rankic": frozenset(("raw_ridge", "raw_lasso", "raw_elastic_net")),
    "structural_predictive_daily_rankic": frozenset(("pcr_ridge", "weighted_pls")),
    "nonlinear_daily_rankic": frozenset((
        "regression_tree", "pspline_gam", "adaboost", "hist_gbrt",
        "lightgbm", "xgboost",
    )),
    "advanced_sparse_daily_rankic": frozenset(("adaptive_lasso", "sparse_group_lasso")),
    "autoencoder_daily_rankic": frozenset(("ae_ridge", "raw_plus_ae_ridge")),
}
REQUIRED_COLUMNS = {"date", "fold_id", "family", "candidate_id", "daily_rankic"}


def _atomic_write_npy(path: Path, values: np.ndarray) -> str:
    buffer = BytesIO()
    np.save(buffer, np.asarray(values, dtype="<f8"), allow_pickle=False)
    atomic_write_bytes(path, buffer.getvalue())
    return sha256_file(path)


def _validated_daily_frames(
    daily_rankic_paths: Mapping[str, Path], required_families: tuple[str, ...],
) -> tuple[pd.DataFrame, dict[str, str], dict[str, int]]:
    if set(daily_rankic_paths) != set(PBO_DAILY_PARENT_FAMILIES):
        raise ContractError("PBO daily RankIC parent role inventory differs")
    frames: list[pd.DataFrame] = []
    hashes: dict[str, str] = {}
    counts: dict[str, int] = {}
    for role, allowed_families in PBO_DAILY_PARENT_FAMILIES.items():
        path = Path(daily_rankic_paths[role])
        if not path.is_file():
            raise ContractError(f"PBO daily RankIC parent is absent: {role}")
        frame = pd.read_parquet(path)
        if REQUIRED_COLUMNS - set(frame):
            raise ContractError(f"PBO daily RankIC schema differs: {role}")
        frame = frame.loc[:, sorted(REQUIRED_COLUMNS)].copy()
        frame["date"] = frame["date"].astype(str)
        frame["fold_id"] = frame["fold_id"].astype(str)
        frame["family"] = frame["family"].astype(str)
        frame["candidate_id"] = frame["candidate_id"].astype(str)
        try:
            parsed = pd.to_datetime(frame["date"], format="%Y-%m-%d", errors="raise")
        except (TypeError, ValueError) as exc:
            raise ContractError(f"PBO daily RankIC date is invalid: {role}") from exc
        expected_families = set(allowed_families).intersection(required_families)
        if (
            frame.empty
            or frame[["date", "fold_id", "family", "candidate_id"]].eq("").any().any()
            or frame.duplicated(["date", "fold_id", "family"]).any()
            or frame.duplicated(["date", "family"]).any()
            or not expected_families
            or set(frame["family"]) != expected_families
            or not set(frame["family"]).issubset(required_families)
            or NO_RF_FAMILY in set(frame["family"])
        ):
            raise ContractError(f"PBO daily RankIC key/family inventory differs: {role}")
        numeric = pd.to_numeric(frame["daily_rankic"], errors="coerce").to_numpy(dtype=np.float64)
        if not np.isfinite(numeric).all():
            raise ContractError(f"PBO daily RankIC values must be finite: {role}")
        frame["daily_rankic"] = numeric
        frame["__parsed_date"] = parsed
        frames.append(frame)
        hashes[role] = sha256_file(path)
        counts[role] = len(frame)
    combined = pd.concat(frames, ignore_index=True)
    if set(combined["family"]) != set(required_families):
        raise ContractError("PBO required pipeline family universe is incomplete")
    if combined.groupby("date")["fold_id"].nunique().max() != 1:
        raise ContractError("PBO date/fold identity differs across pipelines")
    return combined, hashes, counts


def build_pbo_inputs(
    daily_rankic_paths: Mapping[str, Path],
    output_root: Path,
    *,
    required_families: Sequence[str],
    selection_universe_hash: str,
    no_rf_contract_hash: str,
    producer_revision: str,
    study_id: str,
    study_identity: str,
    input_parent_producer_run_ids: Mapping[str, str],
) -> dict[str, Any]:
    """Build a T×S matrix using the complete common date intersection."""

    families = tuple(str(item) for item in required_families)
    known = set().union(*PBO_DAILY_PARENT_FAMILIES.values())
    if (
        not families or len(families) != len(set(families))
        or not set(families).issubset(known) or NO_RF_FAMILY in families
        or any(
            not set(values).intersection(families)
            for values in PBO_DAILY_PARENT_FAMILIES.values()
        )
        or HEX64.fullmatch(selection_universe_hash) is None
        or HEX64.fullmatch(no_rf_contract_hash) is None
        or HEX40.fullmatch(producer_revision) is None
        or not study_id or HEX64.fullmatch(study_identity) is None
        or set(input_parent_producer_run_ids) != set(PBO_DAILY_PARENT_FAMILIES)
        or any(not str(value) for value in input_parent_producer_run_ids.values())
    ):
        raise ContractError("PBO input producer identity/family contract differs")
    combined, input_hashes, input_counts = _validated_daily_frames(
        daily_rankic_paths, families,
    )
    dates_by_family = {
        family: set(combined.loc[combined["family"] == family, "date"])
        for family in families
    }
    common_dates = sorted(set.intersection(*(dates_by_family[family] for family in families)))
    if not common_dates:
        raise ContractError("PBO complete common date intersection is empty")
    pivot = combined.pivot(index="date", columns="family", values="daily_rankic")
    pivot = pivot.reindex(index=common_dates, columns=list(families))
    matrix = pivot.to_numpy(dtype=np.float64)
    if matrix.shape != (len(common_dates), len(families)) or not np.isfinite(matrix).all():
        raise ContractError("PBO aligned matrix is incomplete or nonfinite")

    output = Path(output_root)
    output.mkdir(parents=True, exist_ok=True)
    matrix_path = output / "PBO_DAILY_RANKIC_MATRIX.npy"
    order_path = output / "PBO_PIPELINE_ORDER.json"
    manifest_path = output / "PBO_INPUT_MANIFEST.json"
    if any(path.exists() for path in (matrix_path, order_path, manifest_path)):
        raise ContractError("PBO input artifacts are immutable and must not be overwritten")
    matrix_sha256 = _atomic_write_npy(matrix_path, matrix)
    order_logical_hash = logical_hash({
        "pipeline_order": list(families),
        "pipeline_families": list(families),
        "date_order": common_dates,
    })
    order_payload = {
        "schema_version": "intraday_ml_pbo_pipeline_order_v1",
        "pipeline_order": list(families),
        "pipeline_families": list(families),
        "date_order": common_dates,
        "selection_universe_hash": selection_universe_hash,
        "no_rf_contract_hash": no_rf_contract_hash,
        "input_parent_hashes": input_hashes,
        "input_parent_producer_run_ids": dict(input_parent_producer_run_ids),
        "matrix_sha256": matrix_sha256,
        "pipeline_order_sha256": order_logical_hash,
        "pipeline_order_hash_semantics": "canonical_pipeline_family_date_inventory",
        "pipeline_order_tie_break": "frozen_required_family_inventory_order",
        "producer_revision": producer_revision,
        "study_id": study_id,
        "study_identity": study_identity,
        "random_forest_artifact_count": 0,
        "restricted_label_roles_opened": [],
    }
    atomic_write_json(order_path, order_payload)
    manifest = {
        "schema_version": "intraday_ml_pbo_input_manifest_v1",
        "status": "complete",
        "producer_stage": "pbo_inputs",
        "producer_revision": producer_revision,
        "study_id": study_id,
        "study_identity": study_identity,
        "selection_universe_hash": selection_universe_hash,
        "no_rf_contract_hash": no_rf_contract_hash,
        "input_parent_hashes": input_hashes,
        "input_parent_producer_run_ids": dict(input_parent_producer_run_ids),
        "input_row_counts": input_counts,
        "pipeline_order": list(families),
        "pipeline_families": list(families),
        "date_order": common_dates,
        "common_date_count": len(common_dates),
        "pipeline_count": len(families),
        "matrix_path": str(matrix_path.resolve()),
        "matrix_sha256": matrix_sha256,
        "pipeline_order_path": str(order_path.resolve()),
        "pipeline_order_file_sha256": sha256_file(order_path),
        "pipeline_order_sha256": order_logical_hash,
        "pipeline_order_tie_break": "frozen_required_family_inventory_order",
        "common_complete_date_intersection": True,
        "missing_value_imputation_used": False,
        "pipelines_silently_dropped": False,
        "random_forest_artifact_count": 0,
        "restricted_label_roles_opened": [],
    }
    atomic_write_json(manifest_path, manifest)
    return manifest


def validate_pbo_input_bundle(
    matrix_path: Path,
    order_path: Path,
    manifest_path: Path,
    *,
    selection_universe_hash: str,
    no_rf_contract_hash: str,
    producer_revision: str,
    study_id: str,
    study_identity: str,
) -> dict[str, Any]:
    try:
        order = json.loads(Path(order_path).read_text(encoding="utf-8"))
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        matrix = np.load(Path(matrix_path), allow_pickle=False)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ContractError("cannot load PBO input bundle") from exc
    required_order = {
        "schema_version", "pipeline_order", "pipeline_families", "date_order",
        "selection_universe_hash", "no_rf_contract_hash", "input_parent_hashes",
        "input_parent_producer_run_ids",
        "matrix_sha256", "pipeline_order_sha256", "pipeline_order_hash_semantics",
        "pipeline_order_tie_break", "producer_revision", "study_id", "study_identity",
        "random_forest_artifact_count",
        "restricted_label_roles_opened",
    }
    if not isinstance(order, dict) or set(order) != required_order:
        raise ContractError("PBO pipeline order metadata schema differs")
    families = list(order["pipeline_families"])
    pipelines = list(order["pipeline_order"])
    dates = list(order["date_order"])
    observed_order_hash = logical_hash({
        "pipeline_order": pipelines, "pipeline_families": families, "date_order": dates,
    })
    if (
        order["schema_version"] != "intraday_ml_pbo_pipeline_order_v1"
        or order["selection_universe_hash"] != selection_universe_hash
        or order["no_rf_contract_hash"] != no_rf_contract_hash
        or order["producer_revision"] != producer_revision
        or order["study_id"] != study_id or order["study_identity"] != study_identity
        or order["matrix_sha256"] != sha256_file(Path(matrix_path))
        or order["pipeline_order_sha256"] != observed_order_hash
        or order["pipeline_order_tie_break"] != "frozen_required_family_inventory_order"
        or pipelines != families or not pipelines or len(pipelines) != len(set(pipelines))
        or NO_RF_FAMILY in families or dates != sorted(dates) or len(dates) != len(set(dates))
        or matrix.shape != (len(dates), len(pipelines)) or not np.isfinite(matrix).all()
        or order["random_forest_artifact_count"] != 0
        or order["restricted_label_roles_opened"] != []
    ):
        raise ContractError("PBO input bundle identity/alignment differs")
    if (
        manifest.get("schema_version") != "intraday_ml_pbo_input_manifest_v1"
        or manifest.get("status") != "complete"
        or manifest.get("producer_stage") != "pbo_inputs"
        or manifest.get("producer_revision") != producer_revision
        or manifest.get("study_id") != study_id
        or manifest.get("study_identity") != study_identity
        or manifest.get("selection_universe_hash") != selection_universe_hash
        or manifest.get("no_rf_contract_hash") != no_rf_contract_hash
        or manifest.get("matrix_sha256") != order["matrix_sha256"]
        or manifest.get("pipeline_order_file_sha256") != sha256_file(Path(order_path))
        or manifest.get("pipeline_order_sha256") != observed_order_hash
        or manifest.get("pipeline_order") != pipelines
        or manifest.get("pipeline_families") != families
        or manifest.get("date_order") != dates
        or manifest.get("random_forest_artifact_count") != 0
        or manifest.get("restricted_label_roles_opened") != []
        or manifest.get("input_parent_producer_run_ids")
        != order["input_parent_producer_run_ids"]
    ):
        raise ContractError("PBO input manifest differs from matrix/order artifacts")
    return order
