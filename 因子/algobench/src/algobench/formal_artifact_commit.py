"""Immutable generation publishing for formal derived artifacts."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import time
from typing import Callable, Mapping, Sequence
from uuid import uuid4


COMMIT_SCHEMA_VERSION_V1 = "formal_artifact_commit_v1"
COMMIT_SCHEMA_VERSION = "formal_artifact_commit_v2"
SUPPORTED_COMMIT_SCHEMA_VERSIONS = frozenset(
    {COMMIT_SCHEMA_VERSION_V1, COMMIT_SCHEMA_VERSION}
)
_COMMITTED_MARKER = ".committed"


@dataclass
class ArtifactCommitTelemetry:
    generation_begin_seconds: float = 0.0
    component_path_prepare_seconds: float = 0.0
    parent_prepare_seconds: float = 0.0
    component_stat_seconds: float = 0.0
    manifest_json_encode_seconds: float = 0.0
    manifest_temp_write_seconds: float = 0.0
    manifest_publish_seconds: float = 0.0
    committed_marker_write_seconds: float = 0.0
    resolve_after_commit_seconds: float = 0.0
    footer_validation_seconds: float = 0.0

    def record(self, phase: str, seconds: float) -> None:
        if phase not in ARTIFACT_COMMIT_PHASE_FIELDS:
            raise KeyError(f"unknown artifact commit phase: {phase}")
        setattr(
            self,
            phase,
            float(getattr(self, phase)) + max(0.0, float(seconds)),
        )


ARTIFACT_COMMIT_PHASE_FIELDS = tuple(
    value.name for value in fields(ArtifactCommitTelemetry)
)


def _record_seconds(
    telemetry: ArtifactCommitTelemetry | None,
    phase: str,
    seconds: float,
) -> None:
    if telemetry is not None:
        telemetry.record(phase, seconds)


def _relative_path(value: str, *, label: str) -> PurePosixPath:
    text = str(value)
    path = PurePosixPath(text)
    windows = PureWindowsPath(text)
    raw_parts = text.split("/")
    if path.is_absolute() or windows.is_absolute() or windows.drive:
        raise ValueError(f"{label} must be a relative path")
    if (
        "\\" in text
        or not path.parts
        or any(part in {"", ".", ".."} for part in raw_parts)
    ):
        raise ValueError(f"{label} may not escape the artifact root")
    return path


def validate_artifact_relative_path(
    value: str,
    *,
    label: str = "artifact relative path",
) -> PurePosixPath:
    """Public lexical validation shared by worker-safe artifact descriptors."""

    return _relative_path(value, label=label)


def _under(root: Path, relative: PurePosixPath, *, label: str) -> Path:
    resolved_root = root.resolve()
    resolved = (root / relative).resolve()
    try:
        resolved.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(f"{label} may not escape the artifact root") from exc
    return resolved


def _atomic_write_json(
    path: Path,
    payload: Mapping[str, object],
    *,
    telemetry: ArtifactCommitTelemetry | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> Path:
    started = clock()
    path.parent.mkdir(parents=True, exist_ok=True)
    _record_seconds(
        telemetry,
        "parent_prepare_seconds",
        clock() - started,
    )
    temporary = path.with_name(f".{path.name}.{uuid4().hex[:8]}.tmp")
    encode_started = clock()
    encoded = (
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n"
    )
    _record_seconds(
        telemetry,
        "manifest_json_encode_seconds",
        clock() - encode_started,
    )
    try:
        write_started = clock()
        try:
            temporary.write_text(encoded, encoding="utf-8")
        finally:
            _record_seconds(
                telemetry,
                "manifest_temp_write_seconds",
                clock() - write_started,
            )
        publish_started = clock()
        try:
            os.replace(temporary, path)
        finally:
            _record_seconds(
                telemetry,
                "manifest_publish_seconds",
                clock() - publish_started,
            )
    finally:
        temporary.unlink(missing_ok=True)
    return path


@dataclass(frozen=True)
class ClosedArtifactComponent:
    name: str
    relative_path: str
    row_count: int
    byte_size: int
    logical_fingerprint: str | None = None
    schema_version: str = ""
    footer_validated: bool = False

    def __post_init__(self) -> None:
        if not self.name or Path(self.name).name != self.name:
            raise ValueError("component name must be a non-empty simple name")
        _relative_path(self.relative_path, label="component relative_path")
        for field_name in ("row_count", "byte_size"):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"component {field_name} must be a non-negative integer")
        if not str(self.schema_version).strip():
            raise ValueError("component schema_version must be non-empty")
        if not isinstance(self.footer_validated, bool):
            raise TypeError("component footer_validated must be boolean")


# Kept as a source-compatible name for downstream readers and type imports.
ArtifactComponent = ClosedArtifactComponent


def close_artifact_component(
    path: str | Path,
    *,
    name: str,
    relative_path: str,
    row_count: int,
    logical_fingerprint: str | None,
    schema_version: str,
    footer_validator: Callable[[Path], None],
    telemetry: ArtifactCommitTelemetry | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> ClosedArtifactComponent:
    """Validate a closed writer once and return the receipt trusted by commit."""

    source = Path(path)
    footer_started = clock()
    try:
        footer_validator(source)
    finally:
        _record_seconds(
            telemetry,
            "footer_validation_seconds",
            clock() - footer_started,
        )
    stat_started = clock()
    try:
        byte_size = int(source.stat().st_size)
    finally:
        _record_seconds(
            telemetry,
            "component_stat_seconds",
            clock() - stat_started,
        )
    return ClosedArtifactComponent(
        name=name,
        relative_path=relative_path,
        row_count=row_count,
        byte_size=byte_size,
        logical_fingerprint=logical_fingerprint,
        schema_version=schema_version,
        footer_validated=True,
    )


@dataclass
class ArtifactGeneration:
    artifact_root: Path
    generation_id: str
    generation_root: Path
    telemetry: ArtifactCommitTelemetry | None = None
    clock: Callable[[], float] = field(
        default=time.perf_counter,
        repr=False,
        compare=False,
    )

    def component_path(self, name: str) -> Path:
        started = self.clock()
        relative = _relative_path(name, label="component path")
        path = self.generation_root.joinpath(*relative.parts)
        _record_seconds(
            self.telemetry,
            "component_path_prepare_seconds",
            self.clock() - started,
        )
        if not path.parent.is_dir():
            raise FileNotFoundError(
                f"component parent must be prepared before writing: {path.parent}"
            )
        return path

    def commit(
        self,
        *,
        artifact_schema_version: str,
        components: Sequence[ClosedArtifactComponent],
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
            prepare_started = self.clock()
            if not isinstance(component, ClosedArtifactComponent):
                raise TypeError("components must contain ClosedArtifactComponent values")
            if not component.footer_validated:
                raise ValueError(
                    f"component footer was not validated: {component.name}"
                )
            if component.name in names:
                raise ValueError(f"duplicate component name: {component.name}")
            if component.relative_path in paths:
                raise ValueError(
                    f"duplicate component relative_path: {component.relative_path}"
                )
            names.add(component.name)
            paths.add(component.relative_path)
            _relative_path(
                component.relative_path,
                label="component relative_path",
            )
            _record_seconds(
                self.telemetry,
                "component_path_prepare_seconds",
                self.clock() - prepare_started,
            )
            component_rows.append(asdict(component))
        payload: dict[str, object] = {
            "commit_schema_version": COMMIT_SCHEMA_VERSION,
            "artifact_schema_version": str(artifact_schema_version),
            "generation_id": self.generation_id,
            "components": component_rows,
            "metadata": dict(metadata),
        }
        manifest = _atomic_write_json(
            self.artifact_root / "manifest.json",
            payload,
            telemetry=self.telemetry,
            clock=self.clock,
        )
        return manifest


def begin_artifact_generation(
    root: str | Path,
    *,
    telemetry: ArtifactCommitTelemetry | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> ArtifactGeneration:
    started = clock()
    artifact_root = Path(root).expanduser().resolve()
    generations = artifact_root / "generations"
    generation_id = uuid4().hex[:12]
    generation_root = generations / generation_id
    _record_seconds(
        telemetry,
        "generation_begin_seconds",
        clock() - started,
    )
    parent_started = clock()
    generations.mkdir(parents=True, exist_ok=True)
    generation_root.mkdir()
    _record_seconds(
        telemetry,
        "parent_prepare_seconds",
        clock() - parent_started,
    )
    return ArtifactGeneration(
        artifact_root=artifact_root,
        generation_id=generation_id,
        generation_root=generation_root,
        telemetry=telemetry,
        clock=clock,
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
    if payload.get("commit_schema_version") not in SUPPORTED_COMMIT_SCHEMA_VERSIONS:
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
        if payload.get("commit_schema_version") in SUPPORTED_COMMIT_SCHEMA_VERSIONS:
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
