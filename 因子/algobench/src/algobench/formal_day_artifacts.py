"""Day-level visibility control for formal derived artifacts."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
from stat import S_ISREG
from typing import Mapping, Sequence
from zoneinfo import ZoneInfo

from .formal_artifact_commit import (
    ArtifactCommitTelemetry,
    ArtifactGeneration,
    ClosedArtifactComponent,
    SUPPORTED_COMMIT_SCHEMA_VERSIONS,
    begin_artifact_generation,
    resolve_artifact_components,
    validate_artifact_relative_path,
)


DAY_ARTIFACT_SCHEMA_VERSION = "formal_day_artifacts_v2"
_COMPONENT_DIRECTORIES = (
    "pairs",
    "calibration",
    "placebo/anchors",
    "placebo/orders",
)


def _normalise_date(value: str) -> str:
    text = str(value).strip()
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise ValueError(f"invalid formal artifact date: {value!r}") from exc
    if parsed != text:
        raise ValueError(f"formal artifact date must be canonical: {value!r}")
    return parsed


def _normalise_code(value: str) -> str:
    text = str(value).strip()
    canonical = text.zfill(6)
    if text != canonical or len(canonical) != 6 or not canonical.isdigit():
        raise ValueError(f"formal artifact code must be six digits: {value!r}")
    if canonical[0] not in {"0", "3"}:
        raise ValueError(f"formal artifact code must be SZSE: {value!r}")
    return canonical


def expected_codes_hash(codes: Sequence[str]) -> str:
    canonical = tuple(sorted(dict.fromkeys(_normalise_code(code) for code in codes)))
    return hashlib.sha256("\n".join(canonical).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PendingArtifactDescriptor:
    artifact: str
    date: str
    code: str
    generation_id: str
    relative_path: str
    row_count: int
    byte_size: int
    logical_fingerprint: str | None
    contains_raw_l2_rows: bool = False
    schema_version: str = ""
    footer_validated: bool = True

    def __post_init__(self) -> None:
        if not str(self.artifact).strip():
            raise ValueError("pending artifact name must be non-empty")
        object.__setattr__(self, "date", _normalise_date(self.date))
        object.__setattr__(self, "code", _normalise_code(self.code))
        generation = validate_artifact_relative_path(
            self.generation_id,
            label="pending generation_id",
        )
        if len(generation.parts) != 1:
            raise ValueError("pending generation_id must be one path segment")
        validate_artifact_relative_path(
            self.relative_path,
            label="pending relative_path",
        )
        for name in ("row_count", "byte_size"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"pending {name} must be a non-negative integer")
        if not str(self.schema_version).strip():
            raise ValueError("pending schema_version must be non-empty")
        if not isinstance(self.footer_validated, bool):
            raise TypeError("pending footer_validated must be boolean")


@dataclass(frozen=True)
class DayArtifactGeneration:
    date: str
    generation_id: str
    generation_root: Path
    artifact_root: Path
    telemetry: ArtifactCommitTelemetry | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "date", _normalise_date(self.date))
        generation = validate_artifact_relative_path(
            self.generation_id,
            label="day generation_id",
        )
        if len(generation.parts) != 1:
            raise ValueError("day generation_id must be one path segment")
        object.__setattr__(self, "generation_root", Path(self.generation_root))
        object.__setattr__(self, "artifact_root", Path(self.artifact_root))

    def _path(self, relative_path: str) -> Path:
        relative = validate_artifact_relative_path(relative_path)
        path = self.generation_root.joinpath(*relative.parts)
        if not path.parent.is_dir():
            raise FileNotFoundError(f"day component parent is not prepared: {path.parent}")
        return path

    def pair_path(self, code: str) -> Path:
        return self._path(f"pairs/code={_normalise_code(code)}.parquet")

    def calibration_path(self, code: str) -> Path:
        return self._path(f"calibration/code={_normalise_code(code)}.parquet")

    def placebo_anchor_path(self, code: str) -> Path:
        return self._path(f"placebo/anchors/code={_normalise_code(code)}.parquet")

    def placebo_order_path(self, code: str) -> Path:
        return self._path(f"placebo/orders/code={_normalise_code(code)}.parquet")

    def pending(
        self,
        *,
        artifact: str,
        code: str,
        receipt: ClosedArtifactComponent,
    ) -> PendingArtifactDescriptor:
        return PendingArtifactDescriptor(
            artifact=artifact,
            date=self.date,
            code=code,
            generation_id=self.generation_id,
            relative_path=receipt.relative_path,
            row_count=receipt.row_count,
            byte_size=receipt.byte_size,
            logical_fingerprint=receipt.logical_fingerprint,
            contains_raw_l2_rows=False,
            schema_version=receipt.schema_version,
            footer_validated=receipt.footer_validated,
        )


def begin_day_artifact_generation(
    artifact_root: str | Path,
    *,
    date: str,
    telemetry: ArtifactCommitTelemetry | None = None,
) -> DayArtifactGeneration:
    generation = begin_artifact_generation(artifact_root, telemetry=telemetry)
    for relative in _COMPONENT_DIRECTORIES:
        generation.generation_root.joinpath(*relative.split("/")).mkdir(
            parents=True,
            exist_ok=False,
        )
    return DayArtifactGeneration(
        date=date,
        generation_id=generation.generation_id,
        generation_root=generation.generation_root,
        artifact_root=generation.artifact_root,
        telemetry=telemetry,
    )


def commit_day_artifacts(
    generation: DayArtifactGeneration,
    descriptors: Sequence[PendingArtifactDescriptor],
    *,
    expected_codes: Sequence[str],
    expected_artifacts: Sequence[str],
    metadata: Mapping[str, object],
) -> Path:
    codes = tuple(sorted(dict.fromkeys(_normalise_code(code) for code in expected_codes)))
    artifacts = tuple(sorted(dict.fromkeys(str(value) for value in expected_artifacts)))
    if any(not value for value in artifacts):
        raise ValueError("expected artifact names must be non-empty")
    required_metadata = {
        "universe_fingerprint",
        "engine_config_hash",
        "registry_hash",
        "train_artifact_mode",
        "pair_scoring_mode",
    }
    missing_metadata = sorted(required_metadata.difference(metadata))
    if missing_metadata:
        raise ValueError(f"day artifact metadata missing fields: {missing_metadata}")

    ordered = tuple(
        sorted(
            descriptors,
            key=lambda value: (value.artifact, value.code, value.relative_path),
        )
    )
    actual_keys: set[tuple[str, str]] = set()
    closed: list[ClosedArtifactComponent] = []
    for descriptor in ordered:
        if not isinstance(descriptor, PendingArtifactDescriptor):
            raise TypeError("day descriptors must be PendingArtifactDescriptor values")
        if descriptor.date != generation.date:
            raise ValueError("pending artifact date does not match day generation")
        if descriptor.generation_id != generation.generation_id:
            raise ValueError("pending artifact generation_id mismatch")
        if descriptor.contains_raw_l2_rows:
            raise ValueError("formal day artifacts may not contain raw L2 rows")
        if not descriptor.footer_validated:
            raise ValueError("pending artifact footer was not validated")
        key = (descriptor.artifact, descriptor.code)
        if key in actual_keys:
            raise ValueError(f"duplicate pending artifact: {key}")
        actual_keys.add(key)
        relative = validate_artifact_relative_path(descriptor.relative_path)
        path = generation.generation_root.joinpath(*relative.parts)
        try:
            component_stat = path.stat()
        except FileNotFoundError:
            raise FileNotFoundError(path) from None
        if not S_ISREG(component_stat.st_mode):
            raise FileNotFoundError(path)
        actual_size = int(component_stat.st_size)
        if actual_size != descriptor.byte_size:
            raise ValueError(
                f"pending artifact byte size mismatch for {descriptor.relative_path}"
            )
        closed.append(
            ClosedArtifactComponent(
                name=f"{descriptor.artifact}__{descriptor.code}",
                relative_path=descriptor.relative_path,
                row_count=descriptor.row_count,
                byte_size=descriptor.byte_size,
                logical_fingerprint=descriptor.logical_fingerprint,
                schema_version=descriptor.schema_version,
                footer_validated=True,
            )
        )
    expected_keys = {(artifact, code) for artifact in artifacts for code in codes}
    if actual_keys != expected_keys:
        missing = sorted(expected_keys.difference(actual_keys))
        extra = sorted(actual_keys.difference(expected_keys))
        raise ValueError(f"day descriptor coverage mismatch; missing={missing} extra={extra}")

    generation_commit = ArtifactGeneration(
        artifact_root=generation.artifact_root,
        generation_id=generation.generation_id,
        generation_root=generation.generation_root,
        telemetry=generation.telemetry,
    )
    manifest_metadata = {
        **dict(metadata),
        "date": generation.date,
        "expected_codes_hash": expected_codes_hash(codes),
        "expected_code_count": len(codes),
        "contains_raw_l2_rows": False,
        "pending_artifacts": [asdict(value) for value in ordered],
        "created_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
    }
    return generation_commit.commit(
        artifact_schema_version=DAY_ARTIFACT_SCHEMA_VERSION,
        components=closed,
        metadata=manifest_metadata,
    )


def day_artifact_manifest_matches(
    artifact_root: str | Path,
    *,
    date: str,
    expected_codes: Sequence[str],
    expected_metadata: Mapping[str, object],
) -> bool:
    root = Path(artifact_root)
    try:
        payload = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        if payload.get("commit_schema_version") not in SUPPORTED_COMMIT_SCHEMA_VERSIONS:
            return False
        if payload.get("artifact_schema_version") != DAY_ARTIFACT_SCHEMA_VERSION:
            return False
        metadata = payload.get("metadata")
        if not isinstance(metadata, dict):
            return False
        if metadata.get("date") != _normalise_date(date):
            return False
        if metadata.get("expected_codes_hash") != expected_codes_hash(expected_codes):
            return False
        if metadata.get("contains_raw_l2_rows") is not False:
            return False
        if any(metadata.get(key) != value for key, value in expected_metadata.items()):
            return False
        resolve_artifact_components(
            root,
            expected_artifact_schema=DAY_ARTIFACT_SCHEMA_VERSION,
        )
    except (FileNotFoundError, OSError, TypeError, ValueError, json.JSONDecodeError):
        return False
    return True


def resolve_day_artifact_paths(
    artifact_root: str | Path,
) -> Mapping[tuple[str, str], Path]:
    root = Path(artifact_root)
    payload = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    metadata = payload.get("metadata")
    if not isinstance(metadata, dict) or not isinstance(
        metadata.get("pending_artifacts"), list
    ):
        raise ValueError("day artifact manifest is missing pending descriptors")
    resolved = resolve_artifact_components(
        root,
        expected_artifact_schema=DAY_ARTIFACT_SCHEMA_VERSION,
    )
    result: dict[tuple[str, str], Path] = {}
    for row in metadata["pending_artifacts"]:
        descriptor = PendingArtifactDescriptor(**row)
        name = f"{descriptor.artifact}__{descriptor.code}"
        path = resolved.get(name)
        if path is None:
            raise ValueError(f"day manifest is missing component {name}")
        result[(descriptor.artifact, descriptor.code)] = path
    return result
