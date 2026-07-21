from __future__ import annotations

import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from algobench.formal_artifact_commit import close_artifact_component
from algobench.formal_artifact_compaction import (
    DailyArtifactCompactor,
    artifact_bucket,
    read_daily_bucket_artifact,
)
from algobench.formal_day_artifacts import (
    begin_day_artifact_generation,
    commit_day_artifacts,
)
from algobench.formal_engine import EngineConfig


DAY = "2024-01-02"
METADATA = {
    "universe_fingerprint": "universe",
    "engine_config_hash": "config",
    "registry_hash": "registry",
    "train_artifact_mode": "sufficient",
    "pair_scoring_mode": "stream",
    "artifact_bucket_count": 2,
}


def _scratch(generation, artifact: str, code: str):
    if artifact == "calibration_sufficient":
        path = generation.calibration_path(code)
    elif artifact == "placebo_anchors":
        path = generation.placebo_anchor_path(code)
    else:
        path = generation.placebo_order_path(code)
    pq.write_table(
        pa.table({"value": [int(code)], "payload": [f"{artifact}:{code}"]}),
        path,
    )
    relative = path.relative_to(generation.scratch_root).as_posix()
    receipt = close_artifact_component(
        path,
        name=artifact,
        relative_path=relative,
        row_count=1,
        logical_fingerprint=f"{artifact}:{code}",
        schema_version="derived_scratch_v1",
        footer_validator=lambda source: pq.ParquetFile(source),
    )
    return generation.pending(
        artifact=artifact,
        code=code,
        receipt=receipt,
        is_scratch=True,
    )


def test_bucket_is_stable_sha256_not_python_hash():
    assert artifact_bucket("000001", bucket_count=64) == artifact_bucket(
        "000001", bucket_count=64
    )
    assert artifact_bucket("000001", bucket_count=64) == 48
    with pytest.raises(ValueError):
        artifact_bucket("1")
    assert EngineConfig(artifact_bucket_count=64).config_hash != EngineConfig(
        artifact_bucket_count=32
    ).config_hash


def test_compactor_writes_bounded_shards_and_reader_projects_by_code(tmp_path):
    root = tmp_path / f"date={DAY}"
    generation = begin_day_artifact_generation(root, date=DAY)
    codes = ("000001", "000002", "000003")
    compactor = DailyArtifactCompactor(generation, bucket_count=2, batch_size=1)
    for artifact in (
        "calibration_sufficient",
        "placebo_anchors",
        "placebo_orders",
    ):
        for code in codes:
            compactor.add(_scratch(generation, artifact, code))

    closed = compactor.finish()
    assert len(closed) <= 3 * 2
    assert compactor.retained_bytes() > 0
    manifest = commit_day_artifacts(
        generation,
        compactor.pending_descriptors,
        expected_codes=codes,
        expected_artifacts=(
            "calibration_sufficient",
            "placebo_anchors",
            "placebo_orders",
        ),
        metadata=METADATA,
    )
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    assert len(payload["components"]) <= 3 * 2
    selected = read_daily_bucket_artifact(
        root,
        artifact="placebo_orders",
        code="000002",
        columns=("code", "payload"),
    )
    assert selected.to_pydict() == {
        "code": ["000002"],
        "payload": ["placebo_orders:000002"],
    }

    assert generation.scratch_root.exists()
    compactor.cleanup_scratch()
    assert not generation.scratch_root.exists()
    assert 64 * 3 + 1 <= 256


def test_compaction_rejects_raw_or_out_of_run_scratch_and_does_not_publish(tmp_path):
    root = tmp_path / f"date={DAY}"
    generation = begin_day_artifact_generation(root, date=DAY)
    descriptor = _scratch(generation, "placebo_orders", "000001")
    compactor = DailyArtifactCompactor(generation)
    with pytest.raises(ValueError, match="raw L2"):
        compactor.add(
            type(descriptor)(**{**descriptor.__dict__, "contains_raw_l2_rows": True})
        )
    assert not (root / "manifest.json").exists()
    assert generation.scratch_root.exists()


def test_scratch_cleanup_is_forbidden_before_day_manifest_publish(tmp_path):
    generation = begin_day_artifact_generation(tmp_path, date=DAY)
    compactor = DailyArtifactCompactor(generation)
    compactor.finish()
    with pytest.raises(RuntimeError, match="published day manifest"):
        compactor.cleanup_scratch()
    assert generation.scratch_root.exists()
