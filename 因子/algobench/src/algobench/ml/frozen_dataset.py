"""Verification and zero-rebuild adoption of an admitted Development dataset."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
from typing import Any

from .artifacts import sha256_file
from .contracts import ContractError


def verify_admitted_frozen_dataset(
    frozen_root: Path,
    admission_path: Path,
) -> tuple[Path, dict[str, Any]]:
    """Verify the exact full-real dataset identity admitted for Development."""
    frozen_manifest = frozen_root / "dataset/MANIFEST.json"
    if not admission_path.is_file():
        raise ContractError("dataset adoption lacks performance admission")
    admission = json.loads(admission_path.read_text(encoding="utf-8"))
    frozen_identity = admission.get("frozen_real_data", {}).get(
        "dataset_manifest", {},
    )
    if (
        admission.get("status") != "pass"
        or admission.get("verdict") != "pass"
        or admission.get("synthetic_or_sampled_data_used") is not False
        or not frozen_manifest.is_file()
        or sha256_file(frozen_manifest) != frozen_identity.get("sha256")
    ):
        raise ContractError(
            "frozen full-real dataset is not bound by the admission"
        )
    payload = json.loads(frozen_manifest.read_text(encoding="utf-8"))
    feature_root = frozen_root / "dataset/features_same_day_robust_z_clip10"
    label_root = frozen_root / "dataset/labels_development"
    if (
        payload.get("final_label_values_materialized") is not False
        or int(payload.get("feature_count", 0)) != 127
        or len(payload.get("development_dates", ())) != 292
        or not feature_root.is_dir()
        or not label_root.is_dir()
    ):
        raise ContractError("frozen Development dataset capability differs")
    return frozen_manifest, payload


def adopt_admitted_frozen_dataset(
    frozen_root: Path,
    admission_path: Path,
    output_manifest: Path,
) -> dict[str, Any]:
    """Copy only the manifest; immutable feature/label payload stays shared."""
    frozen_manifest, payload = verify_admitted_frozen_dataset(
        frozen_root, admission_path,
    )
    output_manifest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(frozen_manifest, output_manifest)
    copied_sha256 = sha256_file(output_manifest)
    source_sha256 = sha256_file(frozen_manifest)
    if copied_sha256 != source_sha256:
        raise ContractError("adopted dataset manifest identity differs")
    return {
        "source_manifest_path": str(frozen_manifest.resolve()),
        "source_manifest_sha256": source_sha256,
        "adopted_manifest_path": str(output_manifest.resolve()),
        "adopted_manifest_sha256": copied_sha256,
        "feature_count": int(payload["feature_count"]),
        "development_date_count": len(payload["development_dates"]),
        "feature_and_label_payload_rebuilt": False,
        "storage_mode": "hash_verified_frozen_full_real_dataset_adoption",
    }
