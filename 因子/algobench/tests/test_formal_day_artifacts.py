from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from algobench.formal_artifact_commit import close_artifact_component
from algobench.formal_day_artifacts import (
    DAY_ARTIFACT_SCHEMA_VERSION,
    PendingArtifactDescriptor,
    begin_day_artifact_generation,
    commit_day_artifacts,
    day_artifact_manifest_matches,
    resolve_day_artifact_paths,
)


DAY = "2024-01-02"
METADATA = {
    "universe_fingerprint": "universe",
    "engine_config_hash": "config",
    "registry_hash": "registry",
    "train_artifact_mode": "full",
    "pair_scoring_mode": "store",
}


def _pending(generation, code: str, *, artifact: str = "pairs"):
    path = generation.pair_path(code)
    path.write_bytes(code.encode("ascii"))
    relative = path.relative_to(generation.generation_root).as_posix()
    receipt = close_artifact_component(
        path,
        name="component",
        relative_path=relative,
        row_count=1,
        logical_fingerprint=f"fp:{code}",
        schema_version="pair_candidates_v2",
        footer_validator=lambda source: None,
    )
    return generation.pending(artifact=artifact, code=code, receipt=receipt)


def test_stock_completion_is_invisible_until_parent_commits_complete_day(tmp_path):
    root = tmp_path / "date=2024-01-02"
    generation = begin_day_artifact_generation(root, date=DAY)
    first = _pending(generation, "000001")

    assert first.relative_path == "pairs/code=000001.parquet"
    assert not (root / "manifest.json").exists()


def test_2195_of_2196_descriptors_cannot_publish_but_complete_set_commits_once(
    tmp_path,
):
    root = tmp_path / "date=2024-01-02"
    generation = begin_day_artifact_generation(root, date=DAY)
    codes = tuple(f"{value:06d}" for value in range(1, 2_197))
    pending = [_pending(generation, code) for code in codes]

    with pytest.raises(ValueError, match="coverage mismatch"):
        commit_day_artifacts(
            generation,
            pending[:-1],
            expected_codes=codes,
            expected_artifacts=("pairs",),
            metadata=METADATA,
        )
    assert not (root / "manifest.json").exists()

    manifest = commit_day_artifacts(
        generation,
        pending,
        expected_codes=codes,
        expected_artifacts=("pairs",),
        metadata=METADATA,
    )
    payload = json.loads(manifest.read_text(encoding="utf-8"))

    assert payload["artifact_schema_version"] == DAY_ARTIFACT_SCHEMA_VERSION
    assert len(payload["components"]) == 2_196
    assert payload["metadata"]["contains_raw_l2_rows"] is False
    assert len(list(root.glob("manifest.json"))) == 1


def test_manifest_publish_failure_preserves_previous_day_generation(tmp_path, monkeypatch):
    root = tmp_path / "date=2024-01-02"
    first = begin_day_artifact_generation(root, date=DAY)
    commit_day_artifacts(
        first,
        [_pending(first, "000001")],
        expected_codes=("000001",),
        expected_artifacts=("pairs",),
        metadata=METADATA,
    )
    visible = resolve_day_artifact_paths(root)
    second = begin_day_artifact_generation(root, date=DAY)
    second_pending = [_pending(second, "000001")]
    real_replace = os.replace

    def fail_manifest_publish(source, target):
        if Path(target) == root / "manifest.json":
            raise OSError("synthetic publish failure")
        return real_replace(source, target)

    monkeypatch.setattr(os, "replace", fail_manifest_publish)
    with pytest.raises(OSError, match="synthetic"):
        commit_day_artifacts(
            second,
            second_pending,
            expected_codes=("000001",),
            expected_artifacts=("pairs",),
            metadata=METADATA,
        )

    assert resolve_day_artifact_paths(root) == visible


def test_resume_requires_date_codes_and_all_control_hashes(tmp_path):
    root = tmp_path / "date=2024-01-02"
    generation = begin_day_artifact_generation(root, date=DAY)
    commit_day_artifacts(
        generation,
        [_pending(generation, "000001")],
        expected_codes=("000001",),
        expected_artifacts=("pairs",),
        metadata=METADATA,
    )

    assert day_artifact_manifest_matches(
        root,
        date=DAY,
        expected_codes=("000001",),
        expected_metadata=METADATA,
    )
    for key in ("universe_fingerprint", "engine_config_hash", "registry_hash"):
        changed = {**METADATA, key: "changed"}
        assert not day_artifact_manifest_matches(
            root,
            date=DAY,
            expected_codes=("000001",),
            expected_metadata=changed,
        )
    assert not day_artifact_manifest_matches(
        root,
        date=DAY,
        expected_codes=("000002",),
        expected_metadata=METADATA,
    )


def test_raw_l2_descriptor_is_rejected_before_visibility(tmp_path):
    root = tmp_path / "date=2024-01-02"
    generation = begin_day_artifact_generation(root, date=DAY)
    clean = _pending(generation, "000001")
    raw = PendingArtifactDescriptor(
        **{**clean.__dict__, "contains_raw_l2_rows": True}
    )

    with pytest.raises(ValueError, match="raw L2"):
        commit_day_artifacts(
            generation,
            [raw],
            expected_codes=("000001",),
            expected_artifacts=("pairs",),
            metadata=METADATA,
        )
    assert not (root / "manifest.json").exists()


@pytest.mark.parametrize("code", ("1", "600000", "000001.SZ"))
def test_day_paths_reject_noncanonical_or_non_szse_codes(tmp_path, code):
    generation = begin_day_artifact_generation(tmp_path, date=DAY)
    with pytest.raises(ValueError):
        generation.pair_path(code)
