"""Fail-closed materialization of Freeze-authorized Bridge/Final labels."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
from typing import Any, Mapping

import pandas as pd

from .artifacts import atomic_write_json, sha256_file
from .contracts import ContractError, logical_hash
from .data import LABEL_FAMILY, RETURN_COLUMN, atomic_write_parquet, validate_unique_keys
from .freeze import authorize_label_role


def _read_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ContractError(f"expected JSON object: {path}")
    return payload


def _authorized_dates(dataset: Mapping[str, Any], role: str) -> tuple[str, ...]:
    accepted = tuple(str(item) for item in dataset.get("accepted_dates", ()))
    if role == "bridge":
        dates = tuple(item for item in accepted if "2026-03-30" <= item <= "2026-03-31")
        expected_count = 2
    elif role == "final":
        dates = tuple(
            item for item in accepted if "2026-04-01" <= item <= "2026-06-30"
        )[:55]
        expected_count = 55
    else:
        raise ContractError(f"unsupported restricted label role: {role}")
    if len(dates) != expected_count or len(set(dates)) != expected_count:
        raise ContractError(f"{role} accepted-date inventory differs")
    return dates


def _seal_tree_read_only(root: Path) -> None:
    if os.name == "nt":  # pragma: no cover - the formal capability host is Linux.
        return
    for path in sorted(root.rglob("*"), reverse=True):
        os.chmod(path, 0o555 if path.is_dir() else 0o444)
    os.chmod(root, 0o555)


def _remove_incomplete_capability_root(root: Path) -> None:
    """Remove only an unpublished empty shell left by interrupted publication."""

    if root.is_symlink():
        raise ContractError("restricted-label capability root must not be a symlink")
    entries = tuple(root.rglob("*"))
    if any(path.is_file() or path.is_symlink() for path in entries) or any(
        path.relative_to(root).parts != ("labels",) for path in entries
    ):
        raise ContractError("existing restricted-label capability is not a verified publication")
    if os.name != "nt":
        for path in entries:
            os.chmod(path, 0o755)
        os.chmod(root, 0o755)
    shutil.rmtree(root)


def materialize_restricted_label_capability(
    *,
    role: str,
    study_id: str,
    freeze_path: Path,
    review_path: Path,
    dataset_manifest_path: Path,
    source_root: Path,
    capability_root: Path,
    sealed_prediction_manifest_path: Path | None = None,
) -> dict[str, Any]:
    """Open exactly one authorized restricted-label role and seal its shards.

    All authorization and identity checks happen before any raw label path is
    resolved or opened.  A failed attempt never publishes ``capability_root``.
    """

    freeze = _read_json(freeze_path)
    review = _read_json(review_path)
    dataset = _read_json(dataset_manifest_path)
    if freeze.get("study_id") != study_id:
        raise ContractError("restricted-label freeze study identity differs")
    authorize_label_role(role, freeze=freeze, review=review)
    if review.get("freeze_sha256") != freeze.get("freeze_sha256"):
        raise ContractError("restricted-label review freeze identity differs")
    sealed: dict[str, Any] | None = None
    if role == "final":
        if sealed_prediction_manifest_path is None:
            raise ContractError("Final capability requires sealed predictions")
        sealed = _read_json(sealed_prediction_manifest_path)
        if (
            sealed.get("sealed") is not True
            or sealed.get("freeze_sha256") != freeze.get("freeze_sha256")
            or review.get("sealed_prediction_manifest_sha256")
            != sealed.get("logical_sha256")
        ):
            raise ContractError("Final capability sealed-prediction identity differs")
    elif sealed_prediction_manifest_path is not None:
        raise ContractError("Bridge capability must not receive Final predictions")
    if capability_root.exists():
        manifest_path = capability_root / "CAPABILITY_MANIFEST.json"
        if manifest_path.is_file():
            return verify_restricted_label_capability(capability_root)
        _remove_incomplete_capability_root(capability_root)

    dates = _authorized_dates(dataset, role)
    source_label_root = (
        source_root / "output" / "intraday_labels" / LABEL_FAMILY / "shards"
    )
    # This filesystem does not support atomic directory replacement reliably.
    # Publish shards atomically into a unique root and write the manifest last;
    # only a root with a verified manifest is an open capability.
    capability_root.mkdir(parents=False)
    label_root = capability_root / "labels"
    label_root.mkdir(parents=True)
    shards: list[dict[str, Any]] = []
    opened_at = datetime.now(timezone.utc).isoformat()
    try:
        for value in dates:
            # This is deliberately the first raw restricted-label path access.
            source = source_label_root / f"date={value}.parquet"
            frame = pd.read_parquet(
                source, columns=["date", "code", RETURN_COLUMN]
            ).rename(columns={RETURN_COLUMN: "raw_return"})
            validate_unique_keys(frame, expected_date=value)
            target = label_root / f"date={value}.parquet"
            atomic_write_parquet(frame[["date", "code", "raw_return"]], target)
            shards.append({
                "date": value,
                "path": str((capability_root / "labels" / target.name).resolve()),
                "sha256": sha256_file(target),
                "row_count": int(len(frame)),
            })
        manifest = {
            "schema_version": "intraday_ml_restricted_label_capability_v1",
            "status": "sealed",
            "study_id": study_id,
            "role": role,
            "freeze_path": str(freeze_path.resolve()),
            "freeze_file_sha256": sha256_file(freeze_path),
            "freeze_sha256": freeze["freeze_sha256"],
            "authorization_review_path": str(review_path.resolve()),
            "authorization_review_sha256": sha256_file(review_path),
            "dataset_manifest_path": str(dataset_manifest_path.resolve()),
            "dataset_manifest_sha256": sha256_file(dataset_manifest_path),
            "source_label_family": LABEL_FAMILY,
            "source_return_column": RETURN_COLUMN,
            "opened_at_utc": opened_at,
            "date_count": len(dates),
            "dates": list(dates),
            "shards": shards,
            "all_shards_hash_verified_before_publish": True,
            "read_only_sealed": True,
            "final_predictions_sealed_before_open": role == "final",
            "sealed_prediction_manifest_path": (
                None if sealed_prediction_manifest_path is None
                else str(sealed_prediction_manifest_path.resolve())
            ),
            "sealed_prediction_manifest_file_sha256": (
                None if sealed_prediction_manifest_path is None
                else sha256_file(sealed_prediction_manifest_path)
            ),
            "sealed_prediction_logical_sha256": (
                None if sealed is None else sealed["logical_sha256"]
            ),
        }
        manifest["logical_sha256"] = logical_hash(manifest)
        atomic_write_json(capability_root / "CAPABILITY_MANIFEST.json", manifest)
        _seal_tree_read_only(capability_root)
        return manifest
    except Exception:
        if capability_root.exists():
            if os.name != "nt":
                for path in capability_root.rglob("*"):
                    try:
                        os.chmod(path, 0o755 if path.is_dir() else 0o644)
                    except OSError:
                        pass
                os.chmod(capability_root, 0o755)
            shutil.rmtree(capability_root)
        raise


def verify_restricted_label_capability(capability_root: Path) -> dict[str, Any]:
    manifest_path = capability_root / "CAPABILITY_MANIFEST.json"
    manifest = _read_json(manifest_path)
    logical = dict(manifest)
    declared_logical = str(logical.pop("logical_sha256", ""))
    if (
        manifest.get("schema_version")
        != "intraday_ml_restricted_label_capability_v1"
        or manifest.get("status") != "sealed"
        or manifest.get("read_only_sealed") is not True
        or declared_logical != logical_hash(logical)
    ):
        raise ContractError("restricted-label capability manifest differs")
    dates = tuple(str(item) for item in manifest.get("dates", ()))
    shards = tuple(manifest.get("shards", ()))
    if len(dates) != manifest.get("date_count") or len(shards) != len(dates):
        raise ContractError("restricted-label capability inventory differs")
    for value, item in zip(dates, shards, strict=True):
        path = capability_root / "labels" / f"date={value}.parquet"
        if (
            item.get("date") != value
            or not path.is_file()
            or sha256_file(path) != item.get("sha256")
        ):
            raise ContractError(f"restricted-label shard identity differs: {value}")
    return manifest
