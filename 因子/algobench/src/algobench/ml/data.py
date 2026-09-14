"""Read-only source preflight and physically separated total127 datasets."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import json
import os
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .contracts import ContractError, derive_total127_inventory, logical_hash, sha256_file
from .preprocessing import telemetry_record, transform_feature_day, transform_target_day
from algobench.formal_preregister_loader import load_count_proxy_registry


LABEL_FAMILY = "intraday_vwap_0944_0945_from_0935_v1"
RETURN_COLUMN = "ret_intraday_vwap_0944_0945_from_d1_0935_last"
SOURCE_SCHEMA = "open5m_factor_blocks_v2"
RAW_BANK_SOURCE_SCHEMA = "open5m_raw_bank_wide_panel_v1"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot read JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ContractError(f"JSON root must be mapping: {path}")
    return value


def phase_for_date(value: str) -> str:
    day = date.fromisoformat(value)
    if day <= date(2026, 3, 20):
        return "precalibration_backcast"
    if day in {date(2026, 3, 30), date(2026, 3, 31)}:
        return "postcalibration_pre_evaluation"
    if date(2026, 4, 1) <= day <= date(2026, 6, 30):
        return "formal_evaluation"
    raise ContractError(f"date has no approved history phase: {value}")


@dataclass(frozen=True)
class SourcePreflight:
    source_run_root: str
    source_business_revision: str
    formal_study_result_sha256: str
    interval_contract_sha256: str
    source_schema_version: str
    registry_sha256: str
    registry_file_sha256: str
    accepted_dates: tuple[str, ...]
    factor_manifest_logical_hash: str
    label_manifest_logical_hashes: Mapping[str, str]
    factor_rows_by_date: Mapping[str, int]
    label_rows_by_development_date: Mapping[str, int]
    selected_factor_ids: tuple[str, ...]
    selected_factor_metadata: tuple[Mapping[str, Any], ...]

    def proposal(self) -> dict[str, Any]:
        return {
            "schema_version": "intraday_ml_preflight_proposal_v1",
            "source_run_root": self.source_run_root,
            "formal_study_result_sha256": self.formal_study_result_sha256,
            "interval_contract_sha256": self.interval_contract_sha256,
            "source_business_revision": self.source_business_revision,
            "source_schema_version": self.source_schema_version,
            "registry_sha256": self.registry_sha256,
            "registry_file_sha256": self.registry_file_sha256,
            "accepted_date_count": len(self.accepted_dates),
            "accepted_dates_logical_hash": logical_hash(list(self.accepted_dates)),
            "factor_manifest_logical_hash": self.factor_manifest_logical_hash,
            "label_manifest_logical_hashes": dict(self.label_manifest_logical_hashes),
            "selected_factor_count": len(self.selected_factor_ids),
            "selected_factor_inventory_logical_hash": logical_hash(list(self.selected_factor_ids)),
            "development_label_values_opened": True,
            "bridge_final_label_values_opened": False,
            "verdict_proposal": "advance",
        }


def _manifest_factor_ids(manifest: Mapping[str, Any]) -> tuple[str, ...]:
    metadata = manifest.get("metadata")
    if not isinstance(metadata, Mapping):
        raise ContractError("factor manifest metadata missing")
    blocks = metadata.get("blocks")
    if not isinstance(blocks, list):
        raise ContractError("factor manifest blocks missing")
    ids: list[str] = []
    for index, block in enumerate(blocks):
        if not isinstance(block, Mapping) or block.get("block_id") != f"block_{index:03d}":
            raise ContractError("factor block order/ID drift")
        block_ids = block.get("factor_ids")
        if not isinstance(block_ids, list) or block.get("factor_count") != len(block_ids):
            raise ContractError("factor block count differs")
        ids.extend(str(item) for item in block_ids)
    if metadata.get("block_count") != len(blocks):
        raise ContractError("factor block_count differs")
    return tuple(ids)


def preflight_source(
    source_root: str | Path,
    registry_path: str | Path,
    *,
    expected_date_count: int = 354,
    validate_development_values: bool = True,
) -> SourcePreflight:
    """Audit an exact source root without following latest/mtime heuristics."""

    root = Path(source_root).resolve()
    result_path = root / "FORMAL_STUDY_RESULT.json"
    interval_path = root / "run/history_contract/INTERVAL_CONTRACT.json"
    result = _read_json(result_path)
    interval = _read_json(interval_path)
    if result.get("status") != "complete":
        raise ContractError("formal source is not complete")
    if result.get("schema_version") != "open5m-count-proxy-study-result-v3":
        raise ContractError("formal result schema differs")
    if result.get("start") != "2025-01-02" or result.get("end") != "2026-06-30":
        raise ContractError("formal source interval differs")
    contract = result.get("factor_contract")
    if contract != {"formal_candidates": 490, "diagnostics": 5, "total_columns": 495}:
        raise ContractError("formal factor contract differs")
    validations = result.get("validations")
    required_true = {
        "date_contract_matches", "evaluation_complete", "evaluation_guard_success",
        "factor_contract_matches", "factor_ids_match_registry", "fixed_10pct_quantity_gate_bound",
        "forbidden_pair_artifacts_absent", "formal_guard_success", "frozen_gate_bundle_hash_matches",
        "oom_events_clear", "quantity_gate_observed_rejecting_pairs", "registry_hash_matches",
        "revision_matches", "watchdogs_clear",
    }
    if not isinstance(validations, Mapping) or any(validations.get(key) is not True for key in required_true):
        raise ContractError("formal result required validation failed")
    revision = str(result.get("revision", ""))
    if len(revision) != 40:
        raise ContractError("source business revision missing")
    if interval.get("status") != "accepted" or interval.get("requested_start") != "2025-01-02" or interval.get("requested_end") != "2026-06-30":
        raise ContractError("interval contract differs")
    if interval.get("calibration_exclusion") != {"start": "2026-03-23", "end": "2026-03-27"}:
        raise ContractError("calibration exclusion differs")
    dates = interval.get("trading_dates")
    if not isinstance(dates, list) or len(dates) != expected_date_count or interval.get("trading_date_count") != len(dates):
        raise ContractError("accepted trading date count differs")
    accepted_dates = tuple(str(item) for item in dates)
    if accepted_dates != tuple(sorted(set(accepted_dates))):
        raise ContractError("accepted dates are not unique and ordered")
    for value in accepted_dates:
        phase_for_date(value)
    registry = load_count_proxy_registry(registry_path)
    inventory = derive_total127_inventory(registry_path)
    registry_record = interval.get("registry")
    if not isinstance(registry_record, Mapping) or registry_record.get("sha256") != sha256_file(registry_path):
        raise ContractError("interval registry file hash differs")
    factor_identities: list[dict[str, Any]] = []
    factor_rows: dict[str, int] = {}
    label_identities = {"development": [], "bridge": [], "final": []}
    label_rows: dict[str, int] = {}
    expected_ids = registry.factor_ids
    panel_root = root / "output/panel_win0930_0935/factor_blocks"
    label_root = root / f"output/intraday_labels/{LABEL_FAMILY}/shards"
    for value in accepted_dates:
        factor_manifest_path = panel_root / f"date={value}/manifest.json"
        manifest = _read_json(factor_manifest_path)
        if manifest.get("artifact_schema_version") != SOURCE_SCHEMA:
            raise ContractError(f"factor manifest schema drift on {value}")
        observed_ids = _manifest_factor_ids(manifest)
        if observed_ids != expected_ids:
            raise ContractError(f"495 factor order differs on {value}")
        generation = str(manifest.get("generation_id", ""))
        components = manifest.get("components")
        if not generation or not isinstance(components, list) or len(components) != 8:
            raise ContractError(f"factor generation/components incomplete on {value}")
        row_counts = {int(item.get("row_count", -1)) for item in components if isinstance(item, Mapping)}
        if len(row_counts) != 1 or min(row_counts) < 0:
            raise ContractError(f"factor block row counts differ on {value}")
        for item in components:
            relative = str(item.get("relative_path", ""))
            if not relative or Path(relative).name != relative:
                raise ContractError(f"invalid factor component path on {value}")
            component_path = factor_manifest_path.parent / "generations" / generation / relative
            if not component_path.is_file() or component_path.stat().st_size != int(item.get("byte_size", -1)):
                raise ContractError(f"missing/truncated factor component on {value}: {relative}")
        factor_rows[value] = row_counts.pop()
        factor_identities.append({"date": value, "manifest_sha256": sha256_file(factor_manifest_path), "generation_id": generation})
        label_manifest_path = label_root / f"date={value}.manifest.json"
        label_manifest = _read_json(label_manifest_path)
        if label_manifest.get("status") != "success" or label_manifest.get("label_family_id") != LABEL_FAMILY:
            raise ContractError(f"label manifest identity differs on {value}")
        if RETURN_COLUMN not in label_manifest.get("return_columns", []):
            raise ContractError(f"formal return column missing on {value}")
        identity = {"date": value, "manifest_sha256": sha256_file(label_manifest_path), "parquet_sha256": label_manifest.get("parquet_sha256")}
        phase = phase_for_date(value)
        role = "development" if phase == "precalibration_backcast" else "bridge" if phase == "postcalibration_pre_evaluation" else "final"
        label_identities[role].append(identity)
        if role == "development" and validate_development_values:
            parquet_path = label_root / f"date={value}.parquet"
            frame = pd.read_parquet(parquet_path, columns=["date", "code", RETURN_COLUMN])
            validate_unique_keys(frame, expected_date=value)
            if len(frame) != int(label_manifest.get("output_rows", -1)):
                raise ContractError(f"Development label row count differs on {value}")
            label_rows[value] = len(frame)
    return SourcePreflight(
        source_run_root=str(root), source_business_revision=revision,
        formal_study_result_sha256=sha256_file(result_path), interval_contract_sha256=sha256_file(interval_path),
        source_schema_version=SOURCE_SCHEMA, registry_sha256=registry.registry_hash,
        registry_file_sha256=sha256_file(registry_path), accepted_dates=accepted_dates,
        factor_manifest_logical_hash=logical_hash(factor_identities),
        label_manifest_logical_hashes={key: logical_hash(value) for key, value in label_identities.items()},
        factor_rows_by_date=factor_rows, label_rows_by_development_date=label_rows,
        selected_factor_ids=tuple(str(row["factor_id"]) for row in inventory),
        selected_factor_metadata=tuple(dict(row) for row in inventory),
    )


def validate_unique_keys(frame: pd.DataFrame, *, expected_date: str | None = None) -> None:
    if not {"date", "code"}.issubset(frame.columns):
        raise ContractError("date/code key columns missing")
    dates = pd.to_datetime(frame["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    if dates.isna().any() or (expected_date is not None and not dates.eq(expected_date).all()):
        raise ContractError("date key differs")
    if frame["code"].isna().any() or frame.duplicated(["date", "code"]).any():
        raise ContractError("duplicate/null (date,code) key")


def read_factor_day(source_root: str | Path, value: str, selected_factor_ids: Sequence[str]) -> pd.DataFrame:
    base = Path(source_root) / f"output/panel_win0930_0935/factor_blocks/date={value}"
    manifest = _read_json(base / "manifest.json")
    generation = str(manifest["generation_id"])
    selected = set(selected_factor_ids)
    pieces: list[pd.DataFrame] = []
    for block, component in zip(manifest["metadata"]["blocks"], manifest["components"], strict=True):
        columns = [item for item in block["factor_ids"] if item in selected]
        if not columns:
            continue
        path = base / "generations" / generation / component["relative_path"]
        piece = pd.read_parquet(path, columns=["date", "code", *columns])
        validate_unique_keys(piece, expected_date=value)
        pieces.append(piece)
    if not pieces:
        raise ContractError(f"no selected factors found on {value}")
    key_columns = ["date", "code"]
    base_keys = pd.MultiIndex.from_frame(pieces[0][key_columns])
    columns = [pieces[0][key_columns].reset_index(drop=True)]
    for piece in pieces:
        keys = pd.MultiIndex.from_frame(piece[key_columns])
        if keys.equals(base_keys):
            aligned = piece
        else:
            indexer = keys.get_indexer(base_keys)
            if len(keys) != len(base_keys) or (indexer < 0).any():
                raise ContractError(f"factor block key drift on {value}")
            aligned = piece.iloc[indexer]
        columns.append(aligned.drop(columns=key_columns).reset_index(drop=True))
    merged = pd.concat(columns, axis=1, copy=False)
    if list(merged.columns[2:]) != list(selected_factor_ids):
        raise ContractError(f"selected factor order differs on {value}")
    return merged


def read_raw_bank_factor_day(
    source_root: str | Path,
    value: str,
    selected_factor_ids: Sequence[str],
    *,
    registry_path: str | Path,
    window_token: str = "win_0930_1030",
    expected_panel_sha256: str | None = None,
) -> pd.DataFrame:
    """Read the v5 raw-bank protocol directly from its authoritative wide panel."""
    from algobench.formal_preregister_loader import COUNT_PROXY_RAW_BANK_SCHEMA_VERSION
    from algobench.paths import formal_panel_shard_path

    registry = load_count_proxy_registry(registry_path)
    if registry.schema_version != COUNT_PROXY_RAW_BANK_SCHEMA_VERSION:
        raise ContractError("raw-bank wide-panel reader requires registry v5")
    selected = tuple(str(value) for value in selected_factor_ids)
    if not selected or len(selected) != len(set(selected)):
        raise ContractError("raw-bank selected factors must be non-empty and unique")
    if not set(selected).issubset(registry.factor_ids):
        raise ContractError("raw-bank selected factors differ from registry v5")
    path = formal_panel_shard_path(source_root, value, window_token=window_token)
    if expected_panel_sha256 is not None and sha256_file(path) != expected_panel_sha256:
        raise ContractError(f"raw-bank panel hash differs on {value}")
    frame = pd.read_parquet(path, columns=["date", "code", *selected])
    validate_unique_keys(frame, expected_date=value)
    if list(frame.columns) != ["date", "code", *selected]:
        raise ContractError(f"raw-bank selected factor order differs on {value}")
    return frame


def read_development_label_day(source_root: str | Path, value: str) -> pd.DataFrame:
    if phase_for_date(value) != "precalibration_backcast":
        raise ContractError("Development builder cannot open Bridge/Final labels")
    path = Path(source_root) / f"output/intraday_labels/{LABEL_FAMILY}/shards/date={value}.parquet"
    frame = pd.read_parquet(path, columns=["date", "code", RETURN_COLUMN]).rename(columns={RETURN_COLUMN: "raw_return"})
    validate_unique_keys(frame, expected_date=value)
    return frame


def join_development_day(features: pd.DataFrame, labels: pd.DataFrame, *, value: str) -> tuple[pd.DataFrame, dict[str, int]]:
    validate_unique_keys(features, expected_date=value)
    validate_unique_keys(labels, expected_date=value)
    key_columns = ["date", "code"]
    feature_keys = pd.MultiIndex.from_frame(features[key_columns])
    label_keys = pd.MultiIndex.from_frame(labels[key_columns])
    indexer = label_keys.get_indexer(feature_keys)
    exact = len(feature_keys) == len(label_keys) and not (indexer < 0).any()
    audit = {
        "inner": int((indexer >= 0).sum()),
        "left_only": int((indexer < 0).sum()),
        "right_only": int(max(0, len(label_keys) - (indexer >= 0).sum())),
    }
    if not exact:
        raise ContractError(f"Development join mismatch on {value}: {audit}")
    aligned_labels = labels.iloc[indexer].drop(columns=key_columns).reset_index(drop=True)
    return pd.concat(
        [features.reset_index(drop=True), aligned_labels], axis=1, copy=False,
    ), audit


def atomic_write_parquet(frame: pd.DataFrame, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.tmp-{os.getpid()}")
    frame.to_parquet(temp, index=False)
    with temp.open("r+b") as handle:
        os.fsync(handle.fileno())
    os.replace(temp, target)


def build_raw_development_dataset(
    preflight: SourcePreflight,
    output_root: str | Path,
) -> dict[str, Any]:
    root = Path(output_root)
    joins: list[dict[str, Any]] = []
    feature_source_references: list[dict[str, Any]] = []
    transformed_feature_shards: list[dict[str, Any]] = []
    development_label_shards: list[dict[str, Any]] = []
    feature_telemetry: list[dict[str, Any]] = []
    target_telemetry: list[dict[str, Any]] = []
    for value in preflight.accepted_dates:
        features = read_factor_day(preflight.source_run_root, value, preflight.selected_factor_ids)
        phase = phase_for_date(value)
        source_manifest = (
            Path(preflight.source_run_root)
            / f"output/panel_win0930_0935/factor_blocks/date={value}/manifest.json"
        )
        feature_source_references.append({
            "date": value, "manifest_path": str(source_manifest.resolve()),
            "manifest_sha256": sha256_file(source_manifest), "rows": len(features),
        })
        raw_x = features.loc[:, list(preflight.selected_factor_ids)].to_numpy(dtype=np.float64, copy=True)
        transformed = transform_feature_day(raw_x)
        transformed_frame = pd.concat(
            [
                features.loc[:, ["date", "code"]].reset_index(drop=True),
                pd.DataFrame(transformed.values, columns=list(preflight.selected_factor_ids)),
                pd.DataFrame({
                    "alpha_feature_valid_count": np.isfinite(raw_x).sum(axis=1).astype(np.int16),
                    "all_alpha_features_missing": ~np.isfinite(raw_x).any(axis=1),
                    "feature_cross_section_valid": not transformed.invalid_feature_cross_section,
                    "source_date_status": "accepted",
                    "history_phase": phase,
                }),
            ],
            axis=1,
        )
        transformed_path = root / f"dataset/features_same_day_robust_z_clip10/date={value}.parquet"
        atomic_write_parquet(transformed_frame, transformed_path)
        transformed_feature_shards.append({
            "date": value, "path": str(transformed_path.resolve()), "sha256": sha256_file(transformed_path),
            "rows": len(transformed_frame), "invalid_feature_cross_section": transformed.invalid_feature_cross_section,
        })
        for factor_id, item in zip(preflight.selected_factor_ids, transformed.factor_telemetry, strict=True):
            feature_telemetry.append({"date": value, "factor_id": factor_id, **telemetry_record(item)})
        if phase == "precalibration_backcast":
            labels = read_development_label_day(preflight.source_run_root, value)
            _, audit = join_development_day(features, labels, value=value)
            target = transform_target_day(labels["raw_return"].to_numpy(dtype=np.float64), n_source_x_rows=len(features))
            labels = labels.assign(
                target_mad_z=target.values,
                label_valid=np.isfinite(pd.to_numeric(labels["raw_return"], errors="coerce")),
                target_cross_section_valid=not target.telemetry.insufficient_flag,
                history_phase=phase,
            )
            label_path = root / f"dataset/labels_development/date={value}.parquet"
            atomic_write_parquet(labels, label_path)
            development_label_shards.append({"date": value, "path": str(label_path.resolve()), "sha256": sha256_file(label_path), "rows": len(labels)})
            target_telemetry.append({"date": value, **telemetry_record(target.telemetry)})
            joins.append({"date": value, **audit})
    pointer = {
        "schema_version": "sealed_final_label_pointer_manifest_v1",
        "label_family": LABEL_FAMILY,
        "source_root": preflight.source_run_root,
        "bridge_manifest_logical_hash": preflight.label_manifest_logical_hashes["bridge"],
        "final_manifest_logical_hash": preflight.label_manifest_logical_hashes["final"],
        "contains_label_values": False,
        "contains_value_derived_statistics": False,
    }
    pointer_path = root / "dataset/sealed_final_label_pointer_manifest.json"
    pointer_path.parent.mkdir(parents=True, exist_ok=True)
    pointer_path.write_text(json.dumps(pointer, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    telemetry_root = root / "dataset/telemetry"
    telemetry_root.mkdir(parents=True, exist_ok=True)
    atomic_write_parquet(pd.DataFrame(feature_telemetry), telemetry_root / "feature_transform.parquet")
    atomic_write_parquet(pd.DataFrame(target_telemetry), telemetry_root / "target_transform.parquet")
    manifest = {
        "schema_version": "intraday_ml_dataset_manifest_v1",
        "source_run_root": preflight.source_run_root,
        "source_business_revision": preflight.source_business_revision,
        "accepted_date_count": len(preflight.accepted_dates),
        "accepted_dates": list(preflight.accepted_dates),
        "development_dates": [item["date"] for item in development_label_shards],
        "feature_count": len(preflight.selected_factor_ids),
        "feature_ids": list(preflight.selected_factor_ids),
        "feature_metadata": [dict(row) for row in preflight.selected_factor_metadata],
        "feature_inventory_logical_hash": logical_hash(list(preflight.selected_factor_ids)),
        "factor_manifest_logical_hash": preflight.factor_manifest_logical_hash,
        "label_manifest_logical_hashes": dict(preflight.label_manifest_logical_hashes),
        "development_join_audit": joins,
        "raw_feature_payload_materialized": False,
        "feature_source_references": feature_source_references,
        "transformed_feature_shards": transformed_feature_shards,
        "development_label_shards": development_label_shards,
        "feature_transform_telemetry": {
            "path": str((telemetry_root / "feature_transform.parquet").resolve()),
            "sha256": sha256_file(telemetry_root / "feature_transform.parquet"),
            "rows": len(feature_telemetry),
        },
        "target_transform_telemetry": {
            "path": str((telemetry_root / "target_transform.parquet").resolve()),
            "sha256": sha256_file(telemetry_root / "target_transform.parquet"),
            "rows": len(target_telemetry),
        },
        "final_label_values_materialized": False,
    }
    manifest_path = root / "dataset/MANIFEST.json"
    manifest_path.write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return manifest
