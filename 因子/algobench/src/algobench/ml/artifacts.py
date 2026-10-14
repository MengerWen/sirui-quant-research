"""Atomic, hash-addressed artifact and study-manifest operations."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence

from .contracts import ContractError, canonical_json_bytes
from .registry import _exclusive_lock


def _replace_with_transient_retry(source: Path, target: Path) -> None:
    """Atomically replace a file, tolerating only short-lived Windows readers."""

    for attempt in range(6):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.02 * (attempt + 1))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def atomic_write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content); handle.flush(); os.fsync(handle.fileno())
        _replace_with_transient_retry(temporary, path)
        if os.name != "nt":
            directory = os.open(path.parent, os.O_RDONLY)
            try: os.fsync(directory)
            finally: os.close(directory)
    finally:
        if temporary.exists():
            temporary.unlink()


def atomic_write_json(path: Path, payload: Mapping[str, Any], *, object_publication=None, staging_root=None) -> str:
    from ..prescreen_runtime import publication_staging
    content = canonical_json_bytes(payload) + b"\n"
    with publication_staging(path, object_publication=object_publication, staging_root=staging_root) as local:
        atomic_write_bytes(local, content)
    return hashlib.sha256(content).hexdigest()


def atomic_write_npz(path: Path, **arrays: Any) -> str:
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".npz", dir=path.parent)
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        np.savez_compressed(temporary, **arrays)
        with temporary.open("r+b") as handle:
            os.fsync(handle.fileno())
        _replace_with_transient_retry(temporary, path)
        return sha256_file(path)
    finally:
        if temporary.exists():
            temporary.unlink()


def create_study_manifest(study_root: Path, *, study_id: str, identities: Mapping[str, str]) -> str:
    if study_root.exists():
        raise ContractError("STUDY_ROOT must not exist before the unique study is created")
    study_root.mkdir(parents=True)
    (study_root / "runs").mkdir()
    manifest = {
        "schema_version": "intraday_ml_study_manifest_v1", "study_id": study_id,
        "study_root": str(study_root.resolve()), "identities": dict(identities), "runs": [], "active_artifacts": {},
    }
    digest = atomic_write_json(study_root / "STUDY_MANIFEST.json", manifest)
    registry = study_root / "registry.jsonl"
    with registry.open("xb") as handle:
        handle.flush()
        os.fsync(handle.fileno())
    return digest


def create_screened_study_manifest(
    study_root: Path, *, study_id: str, identities: Mapping[str, str],
) -> str:
    """Create a study manifest that cannot accept exact-contract-v1 parents."""

    required = {
        "candidate_table_logical_hash", "design_contract_logical_hash",
        "protocol_contract_logical_hash", "screening_contract_logical_hash",
        "selection_universe_hash", "study_identity", "producer_revision",
    }
    if required - set(identities):
        raise ContractError("screened study manifest identity is incomplete")
    for key in required - {"producer_revision"}:
        value = str(identities[key])
        if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
            raise ContractError(f"screened study manifest {key} is not SHA-256")
    revision = str(identities["producer_revision"])
    if len(revision) != 40 or any(character not in "0123456789abcdef" for character in revision):
        raise ContractError("screened study manifest producer revision differs")
    if study_root.exists():
        raise ContractError("STUDY_ROOT must not exist before the unique study is created")
    study_root.mkdir(parents=True)
    (study_root / "runs").mkdir()
    manifest = {
        "schema_version": "intraday_ml_screened_study_manifest_v1",
        "study_id": study_id,
        "study_root": str(study_root.resolve()),
        "identities": dict(identities),
        "compatible_with_intraday_ml_exact_contract_v1": False,
        "legacy_parent_reuse": "forbidden",
        "runs": [],
        "active_artifacts": {},
    }
    digest = atomic_write_json(study_root / "STUDY_MANIFEST.json", manifest)
    registry = study_root / "registry.jsonl"
    with registry.open("xb") as handle:
        handle.flush()
        os.fsync(handle.fileno())
    return digest


def create_no_rf_study_manifest(
    study_root: Path,
    study_id: str,
    producer_revision: str,
    *,
    no_rf_contract: Mapping[str, Any],
    identity: Mapping[str, str],
    required_families: Sequence[str],
    excluded_families: Sequence[str],
) -> dict[str, Any]:
    """Create the new study identity; historical RF parents are never accepted."""

    from .no_rf_contract import NO_RF_FAMILY, validate_no_rf_contract

    validate_no_rf_contract(no_rf_contract)
    required_identity = {
        "candidate_table_logical_hash", "design_logical_hash",
        "protocol_logical_hash", "manifest_hash", "selection_universe_hash",
        "study_identity",
    }
    if set(identity) != required_identity or any(
        len(str(value)) != 64
        or any(character not in "0123456789abcdef" for character in str(value))
        for value in identity.values()
    ):
        raise ContractError("no-RF study identity is incomplete or invalid")
    if len(producer_revision) != 40 or any(
        character not in "0123456789abcdef" for character in producer_revision
    ):
        raise ContractError("no-RF study producer revision is invalid")
    required = tuple(str(value) for value in required_families)
    excluded = tuple(str(value) for value in excluded_families)
    if required != tuple(no_rf_contract["required_family_inventory"]):
        raise ContractError("no-RF manifest required-family inventory differs")
    if excluded not in ((NO_RF_FAMILY,), (NO_RF_FAMILY, "adaboost")):
        raise ContractError("no-RF manifest excluded-family inventory differs")
    if study_root.exists():
        raise ContractError("STUDY_ROOT must not exist before the unique study is created")
    study_root.mkdir(parents=True)
    (study_root / "runs").mkdir()
    manifest = {
        "schema_version": "intraday_ml_no_rf_study_manifest_v1",
        "study_id": study_id,
        "study_root": str(study_root.resolve()),
        "producer_revision": producer_revision,
        "identities": dict(identity),
        "required_family_inventory": list(required),
        "excluded_family_inventory": list(excluded),
        "compatible_with_intraday_ml_exact_contract_v1": False,
        "compatible_with_intraday_ml_rf_screening_contract_v1": False,
        "legacy_parent_reuse": "forbidden",
        "two_stage_rf_parent_reuse": "forbidden",
        "random_forest_missing_semantics": "excluded_not_failed",
        "adaboost_missing_semantics": (
            "excluded_not_failed" if "adaboost" in excluded else "required"
        ),
        "old_random_forest_artifacts_parent_eligible": False,
        "conclusion_scope": "no_rf_universe_only",
        "final_label_capability_open": False,
        "runs": [],
        "active_artifacts": {},
    }
    atomic_write_json(study_root / "STUDY_MANIFEST.json", manifest)
    registry = study_root / "registry.jsonl"
    with registry.open("xb") as handle:
        handle.flush()
        os.fsync(handle.fileno())
    return manifest


def update_study_manifest(study_root: Path, *, expected_sha256: str, mutate: Callable[[dict[str, Any]], None]) -> str:
    manifest_path = study_root / "STUDY_MANIFEST.json"
    with _exclusive_lock(study_root / ".study.lock"):
        if sha256_file(manifest_path) != expected_sha256:
            raise ContractError("study manifest compare-and-swap hash mismatch")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        mutate(manifest)
        return atomic_write_json(manifest_path, manifest)


SEALED_ARTIFACT_FIELDS = {
    "size_bytes", "mtime_ns", "mode", "sha256_verification",
}


def seal_declared_artifact(
    path: Path, *, role: str, producer_run_id: str,
) -> dict[str, Any]:
    """Hash a completed artifact once, then seal and bind its file identity."""

    target = Path(path).resolve()
    if not target.is_file() or target.stat().st_size <= 0:
        raise ContractError(f"artifact is absent or empty: {target}")
    digest = sha256_file(target)
    target.chmod(0o444)
    observed = target.stat()
    mode = observed.st_mode & 0o777
    if mode & 0o222:
        raise ContractError(f"artifact read-only seal failed: {target}")
    return {
        "role": role,
        "producer_run_id": producer_run_id,
        "path": str(target),
        "sha256": digest,
        "size_bytes": int(observed.st_size),
        "mtime_ns": int(observed.st_mtime_ns),
        "mode": mode,
        "sha256_verification": "streamed_once_then_read_only_stat_sealed_v1",
    }


def verify_declared_artifact(
    item: Mapping[str, Any], *, path_override: Path | None = None,
) -> None:
    required = {"role", "producer_run_id", "path", "sha256"}
    if required - set(item):
        raise ContractError("declared artifact identity is incomplete")
    path = Path(str(item["path"])) if path_override is None else Path(path_override)
    sealed_fields = SEALED_ARTIFACT_FIELDS.intersection(item)
    if sealed_fields:
        if sealed_fields != SEALED_ARTIFACT_FIELDS or not path.is_file():
            raise ContractError(f"sealed artifact identity is incomplete: {path}")
        observed = path.stat()
        mode = observed.st_mode & 0o777
        valid = (
            item.get("sha256_verification")
            == "streamed_once_then_read_only_stat_sealed_v1"
            and isinstance(item.get("sha256"), str)
            and len(str(item["sha256"])) == 64
            and int(item["size_bytes"]) == int(observed.st_size)
            and int(item["mtime_ns"]) == int(observed.st_mtime_ns)
            and int(item["mode"]) == mode
            and mode & 0o222 == 0
        )
        if not valid:
            raise ContractError(f"sealed artifact stat identity changed: {path}")
        return
    if not path.is_file() or sha256_file(path) != item["sha256"]:
        raise ContractError(f"declared artifact is missing or changed: {path}")
