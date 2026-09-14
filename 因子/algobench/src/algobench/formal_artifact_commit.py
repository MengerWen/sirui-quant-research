"""Immutable generation publishing for formal derived artifacts."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
from typing import Mapping, Sequence
from uuid import uuid4

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq


COMMIT_SCHEMA_VERSION = "formal_artifact_commit_v1"
FACTOR_BLOCK_SCHEMA_VERSION = "open5m_factor_blocks_v2"
_COMMITTED_MARKER = ".committed"


def _relative_path(value: str, *, label: str) -> Path:
    path = Path(str(value))
    if path.is_absolute() or path.drive:
        raise ValueError(f"{label} must be a relative path")
    if not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError(f"{label} may not escape the artifact root")
    return path


def _under(root: Path, relative: Path, *, label: str) -> Path:
    resolved_root = root.resolve()
    resolved = (root / relative).resolve()
    try:
        resolved.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(f"{label} may not escape the artifact root") from exc
    return resolved


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


@dataclass(frozen=True)
class ArtifactComponent:
    name: str
    relative_path: str
    row_count: int
    byte_size: int
    logical_fingerprint: str | None = None

    def __post_init__(self) -> None:
        if not self.name or Path(self.name).name != self.name:
            raise ValueError("component name must be a non-empty simple name")
        _relative_path(self.relative_path, label="component relative_path")
        for field_name in ("row_count", "byte_size"):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"component {field_name} must be a non-negative integer")


@dataclass
class ArtifactGeneration:
    artifact_root: Path
    generation_id: str
    generation_root: Path

    def component_path(self, name: str, *, new_object: bool = False) -> Path:
        relative = _relative_path(name, label="component path")
        if new_object:
            parent = _under(self.generation_root, relative.parent, label="component parent")
            parent.mkdir(parents=True, exist_ok=True)
            # This generation is private and new. Looking up its absent leaf
            # would cache ENOENT in FUSE before the direct object PUT.
            return parent / relative.name
        path = _under(self.generation_root, relative, label="component path")
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def commit(
        self,
        *,
        artifact_schema_version: str,
        components: Sequence[ArtifactComponent],
        metadata: Mapping[str, object],
    ) -> Path:
        if not str(artifact_schema_version).strip():
            raise ValueError("artifact_schema_version must be non-empty")
        if not isinstance(metadata, Mapping):
            raise TypeError("metadata must be a mapping")
        names: set[str] = set()
        paths: set[str] = set()
        component_rows: list[dict[str, object]] = []
        for component in components:
            if not isinstance(component, ArtifactComponent):
                raise TypeError("components must contain ArtifactComponent values")
            if component.name in names:
                raise ValueError(f"duplicate component name: {component.name}")
            if component.relative_path in paths:
                raise ValueError(
                    f"duplicate component relative_path: {component.relative_path}"
                )
            names.add(component.name)
            paths.add(component.relative_path)
            path = _under(
                self.generation_root,
                _relative_path(
                    component.relative_path,
                    label="component relative_path",
                ),
                label="component relative_path",
            )
            if not path.is_file():
                raise FileNotFoundError(path)
            actual_size = int(path.stat().st_size)
            if actual_size != component.byte_size:
                raise ValueError(
                    f"component byte size mismatch for {component.name}: "
                    f"expected {component.byte_size}, found {actual_size}"
                )
            component_rows.append(asdict(component))
        payload: dict[str, object] = {
            "commit_schema_version": COMMIT_SCHEMA_VERSION,
            "artifact_schema_version": str(artifact_schema_version),
            "generation_id": self.generation_id,
            "components": component_rows,
            "metadata": dict(metadata),
        }
        manifest = _atomic_write_json(self.artifact_root / "manifest.json", payload)
        try:
            (self.generation_root / _COMMITTED_MARKER).write_text(
                self.generation_id + "\n",
                encoding="utf-8",
            )
        except OSError:
            # Visibility is defined only by the canonical manifest.  The marker
            # is advisory for orphan listing and must not invalidate a commit.
            pass
        return manifest


def begin_artifact_generation(root: str | Path) -> ArtifactGeneration:
    artifact_root = Path(root).expanduser().resolve()
    generations = artifact_root / "generations"
    generations.mkdir(parents=True, exist_ok=True)
    generation_id = uuid4().hex[:12]
    generation_root = generations / generation_id
    generation_root.mkdir()
    return ArtifactGeneration(
        artifact_root=artifact_root,
        generation_id=generation_id,
        generation_root=generation_root,
    )


def _read_manifest(root: Path) -> dict[str, object]:
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"no committed manifest at {manifest_path}")
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"invalid artifact commit manifest: {manifest_path}") from exc
    if not isinstance(payload, dict):
        raise ValueError("artifact commit manifest must be an object")
    return payload


def resolve_artifact_components(
    root: str | Path,
    *,
    expected_artifact_schema: str | None = None,
    legacy_components: Mapping[str, str] | None = None,
) -> Mapping[str, Path]:
    source = Path(root).expanduser().resolve()
    if source.is_file():
        return {"data": source}
    manifest_path = source / "manifest.json"
    if not manifest_path.is_file() and legacy_components is not None:
        resolved: dict[str, Path] = {}
        for name, relative_text in legacy_components.items():
            if not name:
                raise ValueError("legacy component names must be non-empty")
            relative = _relative_path(
                relative_text,
                label=f"legacy component {name}",
            )
            path = _under(source, relative, label=f"legacy component {name}")
            if not path.is_file():
                raise FileNotFoundError(path)
            resolved[str(name)] = path
        return resolved

    payload = _read_manifest(source)
    if payload.get("commit_schema_version") != COMMIT_SCHEMA_VERSION:
        raise ValueError("unsupported artifact commit schema")
    artifact_schema = payload.get("artifact_schema_version")
    if not isinstance(artifact_schema, str) or not artifact_schema:
        raise ValueError("artifact schema version is missing")
    if (
        expected_artifact_schema is not None
        and artifact_schema != expected_artifact_schema
    ):
        raise ValueError(
            f"artifact schema mismatch: expected {expected_artifact_schema!r}, "
            f"found {artifact_schema!r}"
        )
    generation_id = payload.get("generation_id")
    if not isinstance(generation_id, str):
        raise ValueError("generation_id is missing")
    generation_relative = _relative_path(
        generation_id,
        label="generation_id",
    )
    if len(generation_relative.parts) != 1:
        raise ValueError("generation_id must be a single relative path segment")
    generation_root = _under(
        source / "generations",
        generation_relative,
        label="generation_id",
    )
    rows = payload.get("components")
    if not isinstance(rows, list):
        raise ValueError("manifest components must be a list")
    resolved_components: dict[str, Path] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("manifest component entries must be objects")
        name = row.get("name")
        relative_text = row.get("relative_path")
        if not isinstance(name, str) or not name or name in resolved_components:
            raise ValueError("manifest component names must be unique strings")
        if not isinstance(relative_text, str):
            raise ValueError("manifest component relative_path must be a string")
        relative = _relative_path(
            relative_text,
            label=f"component {name}",
        )
        path = _under(generation_root, relative, label=f"component {name}")
        if not path.is_file():
            raise FileNotFoundError(path)
        byte_size = row.get("byte_size")
        if (
            isinstance(byte_size, bool)
            or not isinstance(byte_size, int)
            or byte_size < 0
            or int(path.stat().st_size) != byte_size
        ):
            raise ValueError(f"component byte size mismatch for {name}")
        resolved_components[name] = path
    return resolved_components


def list_uncommitted_generations(root: str | Path) -> tuple[Path, ...]:
    artifact_root = Path(root).expanduser().resolve()
    generations = artifact_root / "generations"
    if not generations.is_dir():
        return ()
    current_id: str | None = None
    try:
        payload = _read_manifest(artifact_root)
        if payload.get("commit_schema_version") == COMMIT_SCHEMA_VERSION:
            value = payload.get("generation_id")
            current_id = value if isinstance(value, str) else None
    except (FileNotFoundError, ValueError):
        current_id = None
    return tuple(
        path
        for path in sorted(generations.iterdir(), key=lambda value: value.name)
        if path.is_dir()
        and path.name != current_id
        and not (path / _COMMITTED_MARKER).is_file()
    )


def write_factor_block_generation(
    root: str | Path,
    panel: pd.DataFrame,
    *,
    factor_columns: Sequence[str],
    registry_hash: str,
    window_hash: str,
    denominator_schema_hash: str,
    context_schema_hash: str,
    block_columns: int = 64,
    source_panel_sha256: str | None = None,
    expires_at: str | None = None,
) -> Path:
    """Atomically publish independently readable fixed-width factor blocks."""

    columns = tuple(str(value) for value in factor_columns)
    if len(columns) != len(set(columns)) or not columns:
        raise ValueError("factor block columns must be non-empty and unique")
    missing = sorted(set(("date", "code", *columns)).difference(panel.columns))
    if missing:
        raise KeyError(f"panel is missing factor block columns: {missing}")
    width = int(block_columns)
    if width <= 0:
        raise ValueError("block_columns must be positive")
    generation = begin_artifact_generation(root)
    components: list[ArtifactComponent] = []
    block_manifest: list[dict[str, object]] = []
    parquet_metadata = {
        b"artifact_schema_version": FACTOR_BLOCK_SCHEMA_VERSION.encode("utf-8"),
        b"registry_hash": str(registry_hash).encode("utf-8"),
        b"window_hash": str(window_hash).encode("utf-8"),
        b"denominator_schema_hash": str(denominator_schema_hash).encode("utf-8"),
        b"context_schema_hash": str(context_schema_hash).encode("utf-8"),
    }
    for start in range(0, len(columns), width):
        block_number = start // width
        block_id = f"block_{block_number:03d}"
        block_factors = columns[start : start + width]
        relative_path = f"{block_id}.parquet"
        path = generation.component_path(relative_path)
        frame = panel.loc[:, ["date", "code", *block_factors]]
        table = pa.Table.from_pandas(frame, preserve_index=False)
        table = table.replace_schema_metadata(
            {**(table.schema.metadata or {}), **parquet_metadata}
        )
        pq.write_table(table, path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        components.append(
            ArtifactComponent(
                name=block_id,
                relative_path=relative_path,
                row_count=int(len(frame)),
                byte_size=int(path.stat().st_size),
                logical_fingerprint=digest,
            )
        )
        block_manifest.append(
            {
                "block_id": block_id,
                "factor_ids": list(block_factors),
                "factor_count": len(block_factors),
                "sha256": digest,
            }
        )
    return generation.commit(
        artifact_schema_version=FACTOR_BLOCK_SCHEMA_VERSION,
        components=components,
        metadata={
            "registry_hash": str(registry_hash),
            "window_hash": str(window_hash),
            "denominator_schema_hash": str(denominator_schema_hash),
            "context_schema_hash": str(context_schema_hash),
            "block_columns": width,
            "factor_count": len(columns),
            "block_count": len(components),
            "blocks": block_manifest,
            **(
                {"source_panel_sha256": source_panel_sha256}
                if source_panel_sha256 is not None
                else {}
            ),
            **({"expires_at": expires_at} if expires_at is not None else {}),
        },
    )


def verify_factor_blocks_against_panel(
    root: str | Path,
    panel_path: str | Path,
    *,
    require_source_binding: bool = True,
) -> dict[str, object]:
    """Prove temporary blocks preserve panel keys, dtypes, masks, and values."""
    artifact_root = Path(root).resolve()
    panel_path = Path(panel_path).resolve()
    manifest = _read_manifest(artifact_root)
    if manifest.get("artifact_schema_version") != FACTOR_BLOCK_SCHEMA_VERSION:
        raise ValueError("factor block schema differs")
    panel_sha256 = hashlib.sha256(panel_path.read_bytes()).hexdigest()
    metadata = manifest.get("metadata")
    if not isinstance(metadata, Mapping):
        raise ValueError("factor block metadata is missing")
    if require_source_binding and metadata.get("source_panel_sha256") != panel_sha256:
        raise ValueError("factor blocks are not bound to the source panel")
    if metadata.get("source_panel_sha256") not in {None, panel_sha256}:
        raise ValueError("factor block source panel identity differs")
    components = resolve_artifact_components(
        artifact_root, expected_artifact_schema=FACTOR_BLOCK_SCHEMA_VERSION
    )
    blocks = metadata.get("blocks")
    if not isinstance(blocks, list) or len(blocks) != len(components):
        raise ValueError("factor block inventory differs")
    factor_ids = [
        str(factor_id)
        for block in blocks
        for factor_id in block.get("factor_ids", ())
    ]
    panel = pd.read_parquet(panel_path, columns=["date", "code", *factor_ids])
    for block in blocks:
        name = str(block["block_id"])
        columns = ["date", "code", *(str(value) for value in block["factor_ids"])]
        observed = pd.read_parquet(components[name], columns=columns)
        pd.testing.assert_frame_equal(
            observed.reset_index(drop=True),
            panel.loc[:, columns].reset_index(drop=True),
            check_dtype=True,
            check_exact=True,
        )
    return {
        "schema_version": "factor-block-panel-equivalence-v1",
        "panel_sha256": panel_sha256,
        "factor_count": len(factor_ids),
        "row_count": len(panel),
        "block_count": len(blocks),
    }


def export_factor_blocks_from_panel(
    panel_path: str | Path,
    root: str | Path,
    *,
    registry_path: str | Path,
    window_hash: str,
    denominator_schema_hash: str,
    context_schema_hash: str,
    expires_at: str,
    block_columns: int = 64,
) -> tuple[Path, dict[str, object]]:
    """Create an explicitly expiring compatibility export from a wide panel."""
    from .formal_preregister_loader import (
        COUNT_PROXY_RAW_BANK_SCHEMA_VERSION,
        load_count_proxy_registry,
    )

    registry = load_count_proxy_registry(registry_path)
    if registry.schema_version != COUNT_PROXY_RAW_BANK_SCHEMA_VERSION:
        raise ValueError("temporary raw-bank export requires registry v5")
    panel_path = Path(panel_path).resolve()
    panel = pd.read_parquet(
        panel_path, columns=["date", "code", *registry.factor_ids]
    )
    manifest = write_factor_block_generation(
        root, panel, factor_columns=registry.factor_ids,
        registry_hash=registry.registry_hash, window_hash=window_hash,
        denominator_schema_hash=denominator_schema_hash,
        context_schema_hash=context_schema_hash, block_columns=block_columns,
        source_panel_sha256=hashlib.sha256(panel_path.read_bytes()).hexdigest(),
        expires_at=str(expires_at),
    )
    return manifest, verify_factor_blocks_against_panel(root, panel_path)
