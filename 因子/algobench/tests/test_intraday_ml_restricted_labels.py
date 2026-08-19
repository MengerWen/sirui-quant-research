from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd
import pytest

from algobench.ml.artifacts import atomic_write_json
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.data import LABEL_FAMILY, RETURN_COLUMN
from algobench.ml.freeze import CapabilityError
from algobench.ml.restricted_labels import (
    materialize_restricted_label_capability,
    verify_restricted_label_capability,
)


STUDY_ID = "mlnorf-test"


def _write_json(path: Path, payload: dict[str, object]) -> Path:
    atomic_write_json(path, payload)
    return path


def _inputs(tmp_path: Path) -> dict[str, Path]:
    accepted = ["2026-03-30", "2026-03-31"] + [
        value.strftime("%Y-%m-%d")
        for value in pd.bdate_range("2026-04-01", "2026-06-30")[:60]
    ]
    freeze = _write_json(tmp_path / "freeze.json", {
        "study_id": STUDY_ID, "freeze_sha256": "f" * 64,
    })
    dataset = _write_json(tmp_path / "dataset.json", {
        "accepted_dates": accepted,
    })
    source = tmp_path / "source"
    shards = source / "output" / "intraday_labels" / LABEL_FAMILY / "shards"
    shards.mkdir(parents=True)
    for value in accepted:
        pd.DataFrame({
            "date": [value, value], "code": ["000001", "000002"],
            RETURN_COLUMN: [0.1, -0.2],
        }).to_parquet(shards / f"date={value}.parquet", index=False)
    return {"freeze": freeze, "dataset": dataset, "source": source}


def test_bridge_authorization_is_checked_before_raw_label_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _inputs(tmp_path)
    review = _write_json(tmp_path / "review.json", {
        "step_id": "bridge_access", "verdict": "stop_failed",
        "freeze_sha256": "f" * 64,
    })
    calls = 0

    def forbidden_read(*args: object, **kwargs: object) -> pd.DataFrame:
        nonlocal calls
        calls += 1
        raise AssertionError("raw label read occurred before authorization")

    monkeypatch.setattr(pd, "read_parquet", forbidden_read)
    with pytest.raises(CapabilityError):
        materialize_restricted_label_capability(
            role="bridge", study_id=STUDY_ID,
            freeze_path=inputs["freeze"], review_path=review,
            dataset_manifest_path=inputs["dataset"],
            source_root=inputs["source"],
            capability_root=tmp_path / "bridge_capability",
        )
    assert calls == 0
    assert not (tmp_path / "bridge_capability").exists()


def test_bridge_capability_is_complete_hash_verified_and_read_only(
    tmp_path: Path,
) -> None:
    inputs = _inputs(tmp_path)
    review = _write_json(tmp_path / "review.json", {
        "step_id": "bridge_access", "verdict": "advance",
        "freeze_sha256": "f" * 64,
    })
    root = tmp_path / "bridge_capability"
    manifest = materialize_restricted_label_capability(
        role="bridge", study_id=STUDY_ID,
        freeze_path=inputs["freeze"], review_path=review,
        dataset_manifest_path=inputs["dataset"], source_root=inputs["source"],
        capability_root=root,
    )
    assert manifest["date_count"] == 2
    assert manifest["dates"] == ["2026-03-30", "2026-03-31"]
    assert verify_restricted_label_capability(root) == manifest
    restored = pd.read_parquet(root / "labels/date=2026-03-30.parquet")
    assert list(restored) == ["date", "code", "raw_return"]
    if os.name != "nt":
        assert (root.stat().st_mode & 0o222) == 0
        assert all((path.stat().st_mode & 0o222) == 0 for path in root.rglob("*"))


def test_bridge_capability_recovers_only_empty_unpublished_shell(
    tmp_path: Path,
) -> None:
    inputs = _inputs(tmp_path)
    review = _write_json(tmp_path / "review.json", {
        "step_id": "bridge_access", "verdict": "advance",
        "freeze_sha256": "f" * 64,
    })
    root = tmp_path / "bridge_capability"
    (root / "labels").mkdir(parents=True)
    if os.name != "nt":
        os.chmod(root / "labels", 0o555)
        os.chmod(root, 0o555)
    first = materialize_restricted_label_capability(
        role="bridge", study_id=STUDY_ID,
        freeze_path=inputs["freeze"], review_path=review,
        dataset_manifest_path=inputs["dataset"], source_root=inputs["source"],
        capability_root=root,
    )
    second = materialize_restricted_label_capability(
        role="bridge", study_id=STUDY_ID,
        freeze_path=inputs["freeze"], review_path=review,
        dataset_manifest_path=inputs["dataset"], source_root=inputs["source"],
        capability_root=root,
    )
    assert first == second
    assert verify_restricted_label_capability(root)["date_count"] == 2


def test_final_capability_requires_matching_sealed_prediction_identity(
    tmp_path: Path,
) -> None:
    inputs = _inputs(tmp_path)
    sealed_payload: dict[str, object] = {
        "sealed": True, "freeze_sha256": "f" * 64,
        "pipelines": [{"pipeline_id": "p"}],
    }
    sealed_payload["logical_sha256"] = logical_hash(sealed_payload)
    sealed = _write_json(tmp_path / "sealed.json", sealed_payload)
    bad_review = _write_json(tmp_path / "bad_review.json", {
        "step_id": "final_label_access", "verdict": "advance",
        "freeze_sha256": "f" * 64,
        "sealed_prediction_manifest_sha256": "0" * 64,
    })
    with pytest.raises(ContractError, match="sealed-prediction identity"):
        materialize_restricted_label_capability(
            role="final", study_id=STUDY_ID,
            freeze_path=inputs["freeze"], review_path=bad_review,
            dataset_manifest_path=inputs["dataset"],
            source_root=inputs["source"], capability_root=tmp_path / "bad_final",
            sealed_prediction_manifest_path=sealed,
        )

    review = _write_json(tmp_path / "review.json", {
        "step_id": "final_label_access", "verdict": "advance",
        "freeze_sha256": "f" * 64,
        "sealed_prediction_manifest_sha256": sealed_payload["logical_sha256"],
    })
    root = tmp_path / "final_capability"
    manifest = materialize_restricted_label_capability(
        role="final", study_id=STUDY_ID,
        freeze_path=inputs["freeze"], review_path=review,
        dataset_manifest_path=inputs["dataset"], source_root=inputs["source"],
        capability_root=root, sealed_prediction_manifest_path=sealed,
    )
    assert manifest["date_count"] == 55
    assert manifest["final_predictions_sealed_before_open"] is True
    accepted = json.loads(inputs["dataset"].read_text(encoding="utf-8"))["accepted_dates"]
    assert manifest["dates"] == accepted[2:57]
    assert verify_restricted_label_capability(root)["logical_sha256"] == manifest["logical_sha256"]
