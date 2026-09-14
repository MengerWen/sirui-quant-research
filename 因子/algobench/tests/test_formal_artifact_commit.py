from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.formal_artifact_commit import (
    ArtifactComponent,
    begin_artifact_generation,
    export_factor_blocks_from_panel,
    list_uncommitted_generations,
    resolve_artifact_components,
)

REPO = Path(__file__).resolve().parents[3]
RAW_BANK_REGISTRY = REPO / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"


def _component(generation, name: str = "data.parquet") -> ArtifactComponent:
    path = generation.component_path(name)
    path.write_bytes(b"derived")
    return ArtifactComponent(
        name="data",
        relative_path=name,
        row_count=3,
        byte_size=path.stat().st_size,
        logical_fingerprint="abc",
    )


def test_generation_is_invisible_until_small_manifest_commit(tmp_path: Path) -> None:
    generation = begin_artifact_generation(tmp_path)
    component = _component(generation)

    with pytest.raises(FileNotFoundError, match="committed manifest"):
        resolve_artifact_components(tmp_path)
    manifest = generation.commit(
        artifact_schema_version="test_artifact_v1",
        components=[component],
        metadata={"date": "2024-01-02"},
    )

    assert manifest == tmp_path / "manifest.json"
    assert resolve_artifact_components(
        tmp_path,
        expected_artifact_schema="test_artifact_v1",
    ) == {"data": generation.generation_root / "data.parquet"}


def test_failed_new_commit_preserves_previous_generation_visibility(
    tmp_path: Path,
) -> None:
    first = begin_artifact_generation(tmp_path)
    first.commit(
        artifact_schema_version="test_artifact_v1",
        components=[_component(first)],
        metadata={},
    )
    visible = resolve_artifact_components(tmp_path)
    second = begin_artifact_generation(tmp_path)
    missing = ArtifactComponent("data", "missing.parquet", 0, 0)

    with pytest.raises(FileNotFoundError):
        second.commit(
            artifact_schema_version="test_artifact_v1",
            components=[missing],
            metadata={},
        )

    assert resolve_artifact_components(tmp_path) == visible


@pytest.mark.parametrize("new_object", [False, True])
def test_component_paths_are_relative_and_cannot_escape_root(tmp_path: Path, new_object) -> None:
    generation = begin_artifact_generation(tmp_path)

    with pytest.raises(ValueError, match="relative"):
        generation.component_path(str(tmp_path / "absolute.parquet"), new_object=new_object)
    with pytest.raises(ValueError, match="escape"):
        generation.component_path("../escape.parquet", new_object=new_object)


def test_manifest_schema_mismatch_fails_closed(tmp_path: Path) -> None:
    generation = begin_artifact_generation(tmp_path)
    generation.commit(
        artifact_schema_version="test_artifact_v1",
        components=[_component(generation)],
        metadata={},
    )
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    manifest["commit_schema_version"] = "unknown"
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="commit schema"):
        resolve_artifact_components(tmp_path)


def test_legacy_direct_file_and_component_layout_remain_readable(
    tmp_path: Path,
) -> None:
    direct = tmp_path / "pair.parquet"
    direct.write_bytes(b"legacy")
    assert resolve_artifact_components(direct) == {"data": direct}
    legacy_root = tmp_path / "legacy-placebo"
    legacy_root.mkdir()
    (legacy_root / "anchors.parquet").write_bytes(b"anchors")
    (legacy_root / "orders.parquet").write_bytes(b"orders")
    assert resolve_artifact_components(
        legacy_root,
        legacy_components={
            "anchors": "anchors.parquet",
            "orders": "orders.parquet",
        },
    ) == {
        "anchors": legacy_root / "anchors.parquet",
        "orders": legacy_root / "orders.parquet",
    }


def test_commit_never_renames_a_large_component(tmp_path: Path, monkeypatch) -> None:
    generation = begin_artifact_generation(tmp_path)
    component = _component(generation)
    replaced: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def observed_replace(source, target):
        replaced.append((Path(source), Path(target)))
        return real_replace(source, target)

    monkeypatch.setattr(os, "replace", observed_replace)
    generation.commit(
        artifact_schema_version="test_artifact_v1",
        components=[component],
        metadata={},
    )

    assert replaced
    assert all(source != generation.component_path("data.parquet") for source, _ in replaced)
    assert replaced[-1][1] == tmp_path / "manifest.json"


def test_resume_resolution_is_stable_and_orphan_listing_is_read_only(
    tmp_path: Path,
) -> None:
    committed = begin_artifact_generation(tmp_path)
    committed.commit(
        artifact_schema_version="test_artifact_v1",
        components=[_component(committed)],
        metadata={},
    )
    orphan = begin_artifact_generation(tmp_path)
    orphan_component = orphan.component_path("partial.parquet")
    orphan_component.write_bytes(b"partial")

    first = resolve_artifact_components(tmp_path)
    second = resolve_artifact_components(tmp_path)
    listed = list_uncommitted_generations(tmp_path)

    assert first == second
    assert orphan.generation_root in listed
    assert orphan_component.read_bytes() == b"partial"
    assert committed.generation_root not in listed


def test_temporary_factor_block_export_is_exact_and_expiring(tmp_path: Path) -> None:
    from algobench.formal_preregister_loader import load_count_proxy_registry

    registry = load_count_proxy_registry(RAW_BANK_REGISTRY)
    panel = pd.DataFrame({
        "date": ["2024-01-02"], "code": ["000001"],
        **{
            factor_id: [np.nan if index == 0 else float(index)]
            for index, factor_id in enumerate(registry.factor_ids)
        },
    })
    panel_path = tmp_path / "panel.parquet"
    panel.to_parquet(panel_path, index=False)
    manifest, evidence = export_factor_blocks_from_panel(
        panel_path, tmp_path / "temporary-blocks",
        registry_path=RAW_BANK_REGISTRY, window_hash="window",
        denominator_schema_hash="denominator", context_schema_hash="context",
        expires_at="2026-09-15T00:00:00+08:00", block_columns=64,
    )
    assert manifest.is_file()
    assert evidence == {
        "schema_version": "factor-block-panel-equivalence-v1",
        "panel_sha256": __import__("hashlib").sha256(panel_path.read_bytes()).hexdigest(),
        "factor_count": len(registry.factor_ids), "row_count": 1,
        "block_count": 5,
    }
    payload = json.loads(manifest.read_text())
    assert payload["metadata"]["expires_at"] == "2026-09-15T00:00:00+08:00"
