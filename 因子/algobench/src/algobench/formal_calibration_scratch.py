"""Manifest-bound scorer-code scratch for two-stage real-data calibration."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
from types import MappingProxyType
from typing import Mapping, Sequence
from uuid import uuid4

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .formal_calibration_statistics import (
    WeightedDistributionStatistic,
    WeightedTailMomentStatistic,
)
from .formal_consensus import DependencyGroup


STAGE_A_SCHEMA_VERSION = "open5m-calibration-scorer-code-v2"
STAGE_A_MANIFEST_SCHEMA_VERSION = "open5m-calibration-stage-a-manifest-v2"
UNOBSERVABLE_CODE = 0
OBSERVED_ZERO_CODE = 1
FORBIDDEN_COLUMN_TOKENS = ("return", "label", "forward", "target", "synthetic")
FAMILY_ORDER = ("L", "P", "C", "R")
DEPENDENCE_TAIL_THRESHOLD = 0.8


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def canonical_sha256(value: object) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


_VERIFIED_FILE_HASHES: dict[tuple[str, int, int], str] = {}
_OPEN_PARQUET_FILES: dict[tuple[str, int, int], pq.ParquetFile] = {}
_OPEN_PARQUET_TABLES: dict[tuple[str, int, int], pa.Table] = {}


def _verified_file_sha256(path: Path) -> str:
    stat = path.stat()
    key = (str(path), int(stat.st_size), int(stat.st_mtime_ns))
    cached = _VERIFIED_FILE_HASHES.get(key)
    if cached is not None:
        return cached
    digest = file_sha256(path)
    if len(_VERIFIED_FILE_HASHES) >= 128:
        _VERIFIED_FILE_HASHES.clear()
    _VERIFIED_FILE_HASHES[key] = digest
    return digest


def _open_parquet_file(path: Path | str) -> pq.ParquetFile:
    source = Path(path).resolve()
    stat = source.stat()
    key = (str(source), int(stat.st_size), int(stat.st_mtime_ns))
    cached = _OPEN_PARQUET_FILES.get(key)
    if cached is not None:
        return cached
    if len(_OPEN_PARQUET_FILES) >= 16:
        _OPEN_PARQUET_FILES.clear()
    opened = pq.ParquetFile(source)
    _OPEN_PARQUET_FILES[key] = opened
    return opened


def _read_parquet_table(path: Path | str) -> pa.Table:
    source = Path(path).resolve()
    stat = source.stat()
    key = (str(source), int(stat.st_size), int(stat.st_mtime_ns))
    cached = _OPEN_PARQUET_TABLES.get(key)
    if cached is not None:
        return cached
    if len(_OPEN_PARQUET_TABLES) >= 16:
        _OPEN_PARQUET_TABLES.clear()
    table = _open_parquet_file(source).read()
    _OPEN_PARQUET_TABLES[key] = table
    return table


def _cache_parquet_table(path: Path | str, table: pa.Table) -> None:
    source = Path(path).resolve()
    stat = source.stat()
    key = (str(source), int(stat.st_size), int(stat.st_mtime_ns))
    if len(_OPEN_PARQUET_TABLES) >= 16:
        _OPEN_PARQUET_TABLES.clear()
    _OPEN_PARQUET_TABLES[key] = table


@dataclass(frozen=True)
class ScorerCodebook:
    bins: int
    member_order: tuple[str, ...]

    def __post_init__(self) -> None:
        bins = int(self.bins)
        members = tuple(str(value) for value in self.member_order)
        if bins < 2 or bins > 65_536:
            raise ValueError("scorer codebook bins must be in [2, 65536]")
        if not members or len(members) != len(set(members)):
            raise ValueError("scorer codebook members must be unique and non-empty")
        object.__setattr__(self, "bins", bins)
        object.__setattr__(self, "member_order", members)

    @property
    def dtype(self) -> np.dtype:
        return np.dtype(np.uint16 if self.bins <= 65_534 else np.uint32)

    @property
    def quantization_max_absolute_error(self) -> float:
        return 1.0 / self.bins

    @property
    def identity(self) -> dict[str, object]:
        return {
            "schema_version": STAGE_A_SCHEMA_VERSION,
            "bins": self.bins,
            "dtype": self.dtype.name,
            "unobservable_code": UNOBSERVABLE_CODE,
            "observed_zero_code": OBSERVED_ZERO_CODE,
            "positive_code_min": 2,
            "positive_code_max": self.bins + 1,
            "decode": "right_bin_edge_v1",
            "quantization_max_absolute_error": self.quantization_max_absolute_error,
            "member_order": list(self.member_order),
        }

    @property
    def identity_hash(self) -> str:
        return canonical_sha256(self.identity)

    def encode(self, values: Sequence[float]) -> np.ndarray:
        source = np.asarray(values, dtype=np.float64)
        if source.ndim != 1:
            raise ValueError("scorer values must be one-dimensional")
        observed = np.isfinite(source)
        if np.any(observed & ((source < 0.0) | (source > 1.0))):
            raise ValueError("observed scorer values must be inside [0, 1]")
        result = np.zeros(len(source), dtype=self.dtype)
        result[observed & (source == 0.0)] = OBSERVED_ZERO_CODE
        positive = observed & (source > 0.0)
        result[positive] = (
            np.ceil(source[positive] * self.bins).astype(self.dtype)
            + OBSERVED_ZERO_CODE
        )
        return result

    def decode(self, codes: Sequence[int]) -> np.ndarray:
        source = np.asarray(codes)
        if source.ndim != 1 or source.dtype.kind not in "iu":
            raise ValueError("scorer codes must be a one-dimensional integer array")
        if np.any(source < 0) or np.any(source > self.bins + 1):
            raise ValueError("scorer code is outside the codebook")
        result = np.full(len(source), np.nan, dtype=np.float64)
        result[source == OBSERVED_ZERO_CODE] = 0.0
        positive = source >= 2
        result[positive] = (source[positive].astype(np.float64) - 1.0) / self.bins
        return result


@dataclass(frozen=True)
class StageAFragmentManifest:
    path: Path
    payload: Mapping[str, object]

    @property
    def manifest_sha256(self) -> str:
        return canonical_sha256(dict(self.payload))

    @property
    def row_count(self) -> int:
        return int(self.payload["row_count"])


@dataclass(frozen=True)
class EncodedStageAStock:
    """In-memory stock-day codes ready for a sequential day-pack write."""

    date: str
    code: str
    order_ids: np.ndarray
    scorer_codes: np.ndarray
    primitive_samples: Mapping[str, np.ndarray]
    identity: Mapping[str, object]


def encode_stage_a_stock(
    *,
    date: str,
    code: str,
    order_ids: Sequence[int],
    scorer_scores: Mapping[str, Sequence[float]],
    scorer_observable: Mapping[str, Sequence[bool]],
    codebook: ScorerCodebook,
    primitive_samples: Mapping[str, Sequence[float]] | None,
    identity: Mapping[str, object],
) -> EncodedStageAStock:
    """Encode a stock-day without touching scratch storage."""

    order_array = np.asarray(order_ids, dtype=np.int64)
    if order_array.ndim != 1 or len(order_array) == 0:
        raise ValueError("Stage A requires a non-empty order axis")
    if not pd.Index(order_array).is_unique:
        raise ValueError("Stage A order ids must be unique")
    if tuple(scorer_scores) != codebook.member_order:
        raise ValueError("Stage A scorer order differs from the codebook")
    if tuple(scorer_observable) != codebook.member_order:
        raise ValueError("Stage A observability order differs from the codebook")
    matrix = np.empty(
        (len(order_array), len(codebook.member_order)), dtype=codebook.dtype
    )
    for position, member in enumerate(codebook.member_order):
        values = np.asarray(scorer_scores[member], dtype=np.float64)
        observable = np.asarray(scorer_observable[member], dtype=bool)
        if values.shape != order_array.shape or observable.shape != order_array.shape:
            raise ValueError(f"Stage A scorer length differs for {member}")
        if np.any(observable & (~np.isfinite(values) | (values < 0.0) | (values > 1.0))):
            raise ValueError(f"observed scorer values are invalid for {member}")
        column = matrix[:, position]
        column.fill(UNOBSERVABLE_CODE)
        zero = observable & (values == 0.0)
        column[zero] = OBSERVED_ZERO_CODE
        positive = observable & (values > 0.0)
        column[positive] = (
            np.ceil(values[positive] * codebook.bins).astype(codebook.dtype)
            + OBSERVED_ZERO_CODE
        )
    cleaned_samples: dict[str, np.ndarray] = {}
    for name, raw in sorted((primitive_samples or {}).items()):
        normalized = str(name)
        if not normalized or any(
            token in normalized.casefold() for token in FORBIDDEN_COLUMN_TOKENS
        ):
            raise ValueError(f"forbidden Stage A primitive sample: {name}")
        values = np.asarray(raw, dtype=np.float64)
        if values.ndim != 1:
            raise ValueError(
                f"Stage A primitive sample must be one-dimensional: {name}"
            )
        values = values[np.isfinite(values)]
        if np.any(values < 0.0):
            raise ValueError(f"Stage A primitive sample must be non-negative: {name}")
        if len(values):
            cleaned_samples[normalized] = values
    return EncodedStageAStock(
        date=str(date),
        code=str(code).zfill(6),
        order_ids=order_array,
        scorer_codes=matrix,
        primitive_samples=cleaned_samples,
        identity=dict(identity),
    )


@dataclass(frozen=True)
class StageBReductionResult:
    daily_distributions: Mapping[str, Mapping[str, WeightedDistributionStatistic]]
    daily_tail_moments: Mapping[str, Mapping[str, WeightedTailMomentStatistic]]
    within_family_beta: Mapping[str, float]
    cross_family_alpha: float
    group_manifests_by_date: Mapping[str, tuple[StageAFragmentManifest, ...]]
    family_manifests_by_date: Mapping[str, tuple[StageAFragmentManifest, ...]]
    stage_a_manifest_hash: str
    marginal_cdf_hash: str
    family_cdf_hash: str


def write_stage_a_fragment(
    path: Path,
    *,
    date: str,
    code: str,
    order_ids: Sequence[int],
    scorer_values: Mapping[str, Sequence[float]],
    codebook: ScorerCodebook,
    primitives: pd.DataFrame | None,
    identity: Mapping[str, object],
    primitive_samples: Mapping[str, Sequence[float]] | None = None,
) -> StageAFragmentManifest:
    destination = Path(path).expanduser().resolve()
    order_array = np.asarray(order_ids, dtype=np.int64)
    if order_array.ndim != 1 or len(order_array) == 0:
        raise ValueError("Stage A requires a non-empty order axis")
    if not pd.Index(order_array).is_unique:
        raise ValueError("Stage A order ids must be unique")
    if tuple(scorer_values) != codebook.member_order:
        raise ValueError("Stage A scorer order differs from the codebook")
    columns: dict[str, object] = {"order_id": order_array}
    marginal_histograms: dict[str, dict[str, object]] = {}
    observable_counts: dict[str, int] = {}
    for member in codebook.member_order:
        codes = codebook.encode(scorer_values[member])
        if len(codes) != len(order_array):
            raise ValueError(f"Stage A scorer length differs for {member}")
        columns[member] = codes
        unobservable_count = int(np.count_nonzero(codes == UNOBSERVABLE_CODE))
        zero_count = int(np.count_nonzero(codes == OBSERVED_ZERO_CODE))
        code_counts = np.bincount(
            codes.astype(np.int64, copy=False),
            minlength=codebook.bins + 2,
        )
        populated = np.flatnonzero(code_counts[2:])
        positive_counts = code_counts[populated + 2]
        marginal_histograms[member] = {
            "unobservable": unobservable_count,
            "zero": zero_count,
            "positive_bin_indices": [int(value) for value in populated],
            "positive_counts": [int(value) for value in positive_counts],
        }
        observable_counts[member] = int(len(codes) - unobservable_count)
    primitive_frame = primitives if primitives is not None else pd.DataFrame(index=range(len(order_array)))
    if len(primitive_frame) != len(order_array):
        raise ValueError("Stage A primitives differ from the order axis")
    for name in primitive_frame.columns:
        normalized = str(name).strip()
        if not normalized.startswith("primitive__") or any(
            token in normalized.casefold() for token in FORBIDDEN_COLUMN_TOKENS
        ):
            raise ValueError(f"forbidden Stage A primitive column: {name}")
        values = pd.to_numeric(primitive_frame[name], errors="coerce").to_numpy(dtype=np.float64)
        columns[normalized] = values
    table = pa.table(columns)
    metadata = {
        **{str(key): value for key, value in identity.items()},
        "schema_version": STAGE_A_SCHEMA_VERSION,
        "date": str(date),
        "code": str(code).zfill(6),
        "codebook": codebook.identity,
        "return_labels_read": False,
        "synthetic_data_used": False,
    }
    table = table.replace_schema_metadata(
        {b"stage_a_identity": _canonical_bytes(metadata)}
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.tmp")
    pq.write_table(
        table,
        temporary,
        compression="zstd",
        use_dictionary=False,
        write_statistics=False,
        row_group_size=min(max(len(order_array), 1), 262_144),
    )
    os.replace(temporary, destination)
    physical_hash = file_sha256(destination)
    primitive_sample_path: Path | None = None
    primitive_sample_sha256 = ""
    primitive_sample_counts: dict[str, int] = {}
    if primitive_samples:
        primitive_ids: list[np.ndarray] = []
        primitive_values: list[np.ndarray] = []
        primitive_names = tuple(sorted(str(name) for name in primitive_samples))
        for primitive_id, name in enumerate(primitive_names):
            if not name or any(token in name.casefold() for token in FORBIDDEN_COLUMN_TOKENS):
                raise ValueError(f"forbidden Stage A primitive sample: {name}")
            values = np.asarray(primitive_samples[name], dtype=np.float64)
            if values.ndim != 1:
                raise ValueError(f"Stage A primitive sample must be one-dimensional: {name}")
            values = values[np.isfinite(values)]
            if np.any(values < 0.0):
                raise ValueError(f"Stage A primitive sample must be non-negative: {name}")
            if len(values) == 0:
                continue
            primitive_ids.append(np.full(len(values), primitive_id, dtype=np.uint16))
            primitive_values.append(values)
            primitive_sample_counts[name] = len(values)
        if primitive_values:
            primitive_sample_path = destination.with_suffix(
                destination.suffix + ".primitives.parquet"
            )
            primitive_table = pa.table(
                {
                    "primitive_id": np.concatenate(primitive_ids),
                    "value": np.concatenate(primitive_values),
                }
            ).replace_schema_metadata(
                {
                    b"primitive_names": _canonical_bytes(
                        {str(index): name for index, name in enumerate(primitive_names)}
                    )
                }
            )
            primitive_temporary = primitive_sample_path.with_name(
                f".{primitive_sample_path.name}.{uuid4().hex}.tmp"
            )
            pq.write_table(
                primitive_table,
                primitive_temporary,
                compression="zstd",
                use_dictionary=False,
                write_statistics=False,
                row_group_size=262_144,
            )
            os.replace(primitive_temporary, primitive_sample_path)
            primitive_sample_sha256 = file_sha256(primitive_sample_path)
    logical_hash = canonical_sha256(
        {
            "order_id_sha256": hashlib.sha256(order_array.tobytes()).hexdigest(),
            "scorer_code_sha256": {
                member: hashlib.sha256(
                    np.asarray(columns[member], dtype=codebook.dtype).tobytes()
                ).hexdigest()
                for member in codebook.member_order
            },
            "primitive_sha256": {
                name: hashlib.sha256(
                    np.asarray(columns[name], dtype=np.float64).tobytes()
                ).hexdigest()
                for name in columns
                if name.startswith("primitive__")
            },
        }
    )
    manifest_payload: dict[str, object] = {
        "schema_version": STAGE_A_MANIFEST_SCHEMA_VERSION,
        "stage_a_schema_version": STAGE_A_SCHEMA_VERSION,
        "date": str(date),
        "code": str(code).zfill(6),
        "fragment_path": str(destination),
        "row_count": len(order_array),
        "column_count": len(columns),
        "codebook_identity_hash": codebook.identity_hash,
        "logical_sha256": logical_hash,
        "physical_sha256": physical_hash,
        "compressed_bytes": destination.stat().st_size,
        "uncompressed_bytes": int(table.nbytes),
        "marginal_histograms": marginal_histograms,
        "observable_counts": observable_counts,
        "primitive_columns": [
            name for name in columns if name.startswith("primitive__")
        ],
        "primitive_sample_path": (
            str(primitive_sample_path) if primitive_sample_path is not None else ""
        ),
        "primitive_sample_sha256": primitive_sample_sha256,
        "primitive_sample_counts": primitive_sample_counts,
        "identity": metadata,
    }
    manifest_path = destination.with_suffix(destination.suffix + ".manifest.json")
    _atomic_write_json(manifest_path, manifest_payload)
    return StageAFragmentManifest(
        path=manifest_path,
        payload=MappingProxyType(manifest_payload),
    )


def _encoded_marginals(
    codes: np.ndarray, codebook: ScorerCodebook
) -> tuple[dict[str, dict[str, object]], dict[str, int]]:
    histograms: dict[str, dict[str, object]] = {}
    observable_counts: dict[str, int] = {}
    for position, member in enumerate(codebook.member_order):
        column = codes[:, position]
        counts = np.bincount(
            column.astype(np.int64, copy=False), minlength=codebook.bins + 2
        )
        populated = np.flatnonzero(counts[2:])
        histograms[member] = {
            "unobservable": int(counts[UNOBSERVABLE_CODE]),
            "zero": int(counts[OBSERVED_ZERO_CODE]),
            "positive_bin_indices": [int(value) for value in populated],
            "positive_counts": [int(value) for value in counts[populated + 2]],
        }
        observable_counts[member] = int(
            len(column) - counts[UNOBSERVABLE_CODE]
        )
    return histograms, observable_counts


def write_stage_a_day_pack(
    path: Path,
    *,
    date: str,
    stocks: Sequence[EncodedStageAStock],
    codebook: ScorerCodebook,
) -> tuple[StageAFragmentManifest, ...]:
    """Write all stock-day fragments into one ordered Parquet table.

    The pack is published atomically and has one physical hash. Each stock-day
    keeps its own logical hash, identity, and row-offset address. The equal-
    stock-day marginal distribution is stored once in a compact sidecar.
    """

    destination = Path(path).expanduser().resolve()
    ordered = tuple(sorted(stocks, key=lambda item: item.code))
    if not ordered:
        raise ValueError("Stage A day pack requires stock-day payloads")
    if len({item.code for item in ordered}) != len(ordered):
        raise ValueError("Stage A day pack contains duplicate stock codes")
    if any(item.date != str(date) for item in ordered):
        raise ValueError("Stage A day pack contains a different date")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.tmp")
    primitive_destination = destination.with_suffix(
        destination.suffix + ".primitives.parquet"
    )
    primitive_temporary = primitive_destination.with_name(
        f".{primitive_destination.name}.{uuid4().hex}.tmp"
    )
    tables: list[pa.Table] = []
    primitive_tables: list[pa.Table] = []
    fragments: list[dict[str, object]] = []
    row_offset = 0
    primitive_row_offset = 0
    primitive_names = tuple(
        sorted(
            {
                name
                for stock in ordered
                for name in stock.primitive_samples
            }
        )
    )
    primitive_id_by_name = {
        name: position for position, name in enumerate(primitive_names)
    }
    marginal_positive = np.zeros(
        (len(codebook.member_order), codebook.bins), dtype=np.float64
    )
    marginal_zero = np.zeros(len(codebook.member_order), dtype=np.float64)
    try:
        for stock in ordered:
            if len(stock.order_ids) == 0:
                raise ValueError(f"Stage A encoded stock has no orders: {stock.code}")
            if stock.scorer_codes.shape != (
                len(stock.order_ids),
                len(codebook.member_order),
            ) or stock.scorer_codes.dtype != codebook.dtype:
                raise ValueError(f"Stage A encoded matrix is invalid: {stock.code}")
            columns: dict[str, object] = {"order_id": stock.order_ids}
            columns.update(
                {
                    member: stock.scorer_codes[:, position]
                    for position, member in enumerate(codebook.member_order)
                }
            )
            table = pa.table(columns)
            metadata = {
                **{str(key): value for key, value in stock.identity.items()},
                "schema_version": STAGE_A_SCHEMA_VERSION,
                "date": str(date),
                "code": stock.code,
                "codebook": codebook.identity,
                "return_labels_read": False,
                "synthetic_data_used": False,
            }
            table = table.replace_schema_metadata(
                {b"stage_a_identity": _canonical_bytes(metadata)}
            )
            tables.append(table)
            sample_counts = {
                name: int(len(values))
                for name, values in stock.primitive_samples.items()
            }
            sample_offset = -1
            sample_row_count = 0
            if sample_counts:
                primitive_table = pa.table(
                    {
                        "primitive_id": np.concatenate(
                            [
                                np.full(
                                    len(stock.primitive_samples[name]),
                                    primitive_id_by_name[name],
                                    dtype=np.uint16,
                                )
                                for name in sorted(stock.primitive_samples)
                            ]
                        ),
                        "value": np.concatenate(
                            [
                                stock.primitive_samples[name]
                                for name in sorted(stock.primitive_samples)
                            ]
                        ),
                    }
                ).replace_schema_metadata(
                    {
                        b"primitive_names": _canonical_bytes(
                            {
                                str(position): name
                                for position, name in enumerate(primitive_names)
                            }
                        )
                    }
                )
                primitive_tables.append(primitive_table)
                sample_offset = primitive_row_offset
                sample_row_count = len(primitive_table)
                primitive_row_offset += sample_row_count
            observable_counts: dict[str, int] = {}
            stock_weight = 1.0 / (len(ordered) * len(stock.order_ids))
            for position, member in enumerate(codebook.member_order):
                counts = np.bincount(
                    stock.scorer_codes[:, position].astype(
                        np.int64, copy=False
                    ),
                    minlength=codebook.bins + 2,
                )
                marginal_positive[position] += counts[2:] * stock_weight
                marginal_zero[position] += (
                    counts[OBSERVED_ZERO_CODE] * stock_weight
                )
                observable_counts[member] = int(
                    len(stock.order_ids) - counts[UNOBSERVABLE_CODE]
                )
            fragments.append(
                {
                    "schema_version": STAGE_A_MANIFEST_SCHEMA_VERSION,
                    "stage_a_schema_version": STAGE_A_SCHEMA_VERSION,
                    "date": str(date),
                    "code": stock.code,
                    "fragment_path": str(destination),
                    "pack_row_offset": row_offset,
                    "row_count": len(stock.order_ids),
                    "column_count": len(columns),
                    "codebook_identity_hash": codebook.identity_hash,
                    "logical_sha256": canonical_sha256(
                        {
                            "order_id_sha256": hashlib.sha256(
                                stock.order_ids.tobytes()
                            ).hexdigest(),
                            "scorer_code_sha256": {
                                member: hashlib.sha256(
                                    stock.scorer_codes[:, position].tobytes()
                                ).hexdigest()
                                for position, member in enumerate(
                                    codebook.member_order
                                )
                            },
                            "primitive_sha256": {},
                        }
                    ),
                    "observable_counts": observable_counts,
                    "primitive_columns": [],
                    "primitive_sample_path": (
                        str(primitive_destination) if sample_offset >= 0 else ""
                    ),
                    "primitive_sample_row_offset": sample_offset,
                    "primitive_sample_row_count": sample_row_count,
                    "primitive_sample_counts": sample_counts,
                    "identity": metadata,
                    "uncompressed_bytes": int(table.nbytes),
                }
            )
            row_offset += len(stock.order_ids)
        packed_table = pa.concat_tables(tables)
        pq.write_table(
            packed_table,
            temporary,
            compression="zstd",
            compression_level=1,
            use_dictionary=False,
            write_statistics=False,
            row_group_size=262_144,
        )
        os.replace(temporary, destination)
        _cache_parquet_table(destination, packed_table)
        if primitive_tables:
            packed_primitives = pa.concat_tables(primitive_tables)
            pq.write_table(
                packed_primitives,
                primitive_temporary,
                compression="zstd",
                compression_level=1,
                use_dictionary=False,
                write_statistics=False,
                row_group_size=262_144,
            )
            os.replace(primitive_temporary, primitive_destination)
            _cache_parquet_table(primitive_destination, packed_primitives)
    except BaseException:
        temporary.unlink(missing_ok=True)
        primitive_temporary.unlink(missing_ok=True)
        raise
    physical_hash = file_sha256(destination)
    primitive_hash = (
        file_sha256(primitive_destination)
        if primitive_destination.is_file()
        else ""
    )
    marginal_destination = destination.with_suffix(
        destination.suffix + ".marginals.parquet"
    )
    marginal_temporary = marginal_destination.with_name(
        f".{marginal_destination.name}.{uuid4().hex}.tmp"
    )
    marginal_table = pa.table(
        {
            "bin_index": np.arange(codebook.bins, dtype=np.uint16),
            **{
                member: marginal_positive[position]
                for position, member in enumerate(codebook.member_order)
            },
        }
    ).replace_schema_metadata(
        {
            b"stage_a_date_marginal": _canonical_bytes(
                {
                    "date": str(date),
                    "codebook_identity_hash": codebook.identity_hash,
                    "stock_day_count": len(ordered),
                    "zero_weight": {
                        member: float(marginal_zero[position])
                        for position, member in enumerate(codebook.member_order)
                    },
                }
            )
        }
    )
    pq.write_table(
        marginal_table,
        marginal_temporary,
        compression="zstd",
        use_dictionary=False,
        write_statistics=False,
    )
    os.replace(marginal_temporary, marginal_destination)
    _cache_parquet_table(marginal_destination, marginal_table)
    marginal_hash = file_sha256(marginal_destination)
    pack_compressed_bytes = int(destination.stat().st_size)
    for fragment in fragments:
        fragment["physical_sha256"] = physical_hash
        fragment["compressed_bytes"] = pack_compressed_bytes
        fragment["primitive_sample_sha256"] = (
            primitive_hash if fragment["primitive_sample_path"] else ""
        )
        fragment["marginal_histogram_path"] = str(marginal_destination)
        fragment["marginal_histogram_sha256"] = marginal_hash
    manifest_payload = {
        "schema_version": "open5m-calibration-stage-a-day-pack-manifest-v1",
        "date": str(date),
        "fragment_path": str(destination),
        "physical_sha256": physical_hash,
        "primitive_sample_path": (
            str(primitive_destination) if primitive_destination.is_file() else ""
        ),
        "primitive_sample_sha256": primitive_hash,
        "marginal_histogram_path": str(marginal_destination),
        "marginal_histogram_sha256": marginal_hash,
        "fragments": fragments,
    }
    manifest_path = destination.with_suffix(destination.suffix + ".manifest.json")
    _atomic_write_json(manifest_path, manifest_payload)
    return tuple(
        StageAFragmentManifest(
            path=manifest_path,
            payload=MappingProxyType(fragment),
        )
        for fragment in fragments
    )


def read_stage_a_fragment(
    manifest_path: Path | StageAFragmentManifest, *, codebook: ScorerCodebook
) -> tuple[StageAFragmentManifest, pa.Table]:
    if isinstance(manifest_path, StageAFragmentManifest):
        source = manifest_path.path.expanduser().resolve()
        payload = dict(manifest_path.payload)
    else:
        source = Path(manifest_path).expanduser().resolve()
        payload = json.loads(source.read_text(encoding="utf-8"))
        if "fragments" in payload:
            raise ValueError(
                "a day-pack manifest requires a logical StageAFragmentManifest"
            )
    if payload.get("schema_version") != STAGE_A_MANIFEST_SCHEMA_VERSION:
        raise ValueError("Stage A manifest schema mismatch")
    if payload.get("codebook_identity_hash") != codebook.identity_hash:
        raise ValueError("Stage A codebook identity mismatch")
    fragment = Path(str(payload.get("fragment_path", ""))).resolve()
    if not fragment.is_file() or _verified_file_sha256(fragment) != payload.get("physical_sha256"):
        raise ValueError("Stage A fragment physical hash mismatch")
    row_offset = payload.get("pack_row_offset")
    row_group = payload.get("pack_row_group")
    if row_offset is not None:
        table = _read_parquet_table(fragment).slice(
            int(row_offset), int(payload["row_count"])
        )
    elif row_group is not None:
        table = _open_parquet_file(fragment).read_row_group(int(row_group))
    else:
        table = pq.read_table(fragment)
    expected_columns = ("order_id", *codebook.member_order, *payload.get("primitive_columns", ()))
    if tuple(table.column_names) != expected_columns or table.num_rows != int(payload["row_count"]):
        raise ValueError("Stage A fragment schema or row count mismatch")
    for member in codebook.member_order:
        values = table[member].combine_chunks().to_numpy(zero_copy_only=False)
        if values.dtype != codebook.dtype or np.any(values > codebook.bins + 1):
            raise ValueError(f"Stage A scorer code is invalid: {member}")
    primitive_sample_path = str(payload.get("primitive_sample_path", "")).strip()
    if primitive_sample_path:
        primitive_source = Path(primitive_sample_path).resolve()
        if (
            not primitive_source.is_file()
            or _verified_file_sha256(primitive_source)
            != payload.get("primitive_sample_sha256")
        ):
            raise ValueError("Stage A primitive sample physical hash mismatch")
    marginal_path = str(payload.get("marginal_histogram_path", "")).strip()
    if marginal_path:
        marginal_source = Path(marginal_path).resolve()
        if (
            not marginal_source.is_file()
            or _verified_file_sha256(marginal_source)
            != payload.get("marginal_histogram_sha256")
        ):
            raise ValueError("Stage A marginal histogram physical hash mismatch")
    return (
        StageAFragmentManifest(source, MappingProxyType(dict(payload))),
        table,
    )


def merge_stage_a_marginal_histograms(
    manifests_by_date: Mapping[str, Sequence[StageAFragmentManifest]],
    *,
    codebook: ScorerCodebook,
) -> dict[str, WeightedDistributionStatistic]:
    if not manifests_by_date:
        raise ValueError("marginal merge requires Stage A manifests")
    positive = {
        member: np.zeros(codebook.bins, dtype=np.float64)
        for member in codebook.member_order
    }
    zero = {member: 0.0 for member in codebook.member_order}
    date_weight = 1.0 / len(manifests_by_date)
    for day, manifests in sorted(manifests_by_date.items()):
        if not manifests:
            raise ValueError(f"Stage A date has no fragments: {day}")
        marginal_paths = {
            str(manifest.payload.get("marginal_histogram_path", "")).strip()
            for manifest in manifests
        }
        if marginal_paths != {""}:
            if "" in marginal_paths or len(marginal_paths) != 1:
                raise ValueError(
                    f"Stage A date has inconsistent marginal sidecars: {day}"
                )
            marginal_path = Path(next(iter(marginal_paths))).resolve()
            hashes = {
                str(manifest.payload.get("marginal_histogram_sha256", ""))
                for manifest in manifests
            }
            if (
                len(hashes) != 1
                or not marginal_path.is_file()
                or _verified_file_sha256(marginal_path) != next(iter(hashes))
            ):
                raise ValueError("Stage A marginal sidecar hash mismatch")
            marginal_table = _open_parquet_file(marginal_path).read()
            metadata = marginal_table.schema.metadata or {}
            marginal_identity = json.loads(
                metadata[b"stage_a_date_marginal"].decode("utf-8")
            )
            if (
                marginal_identity.get("date") != str(day)
                or marginal_identity.get("codebook_identity_hash")
                != codebook.identity_hash
                or int(marginal_identity.get("stock_day_count", -1))
                != len(manifests)
                or marginal_table.num_rows != codebook.bins
            ):
                raise ValueError("Stage A marginal sidecar identity mismatch")
            zero_weight = marginal_identity.get("zero_weight")
            if not isinstance(zero_weight, Mapping):
                raise ValueError("Stage A marginal sidecar has no zero mass")
            for member in codebook.member_order:
                values = marginal_table[member].combine_chunks().to_numpy(
                    zero_copy_only=False
                )
                if (
                    values.shape != (codebook.bins,)
                    or not np.isfinite(values).all()
                    or np.any(values < 0.0)
                ):
                    raise ValueError(
                        f"Stage A marginal sidecar is invalid: {member}"
                    )
                positive[member] += values * date_weight
                zero[member] += float(zero_weight[member]) * date_weight
            continue
        stock_weight = date_weight / len(manifests)
        for manifest in manifests:
            if str(manifest.payload.get("date")) != str(day):
                raise ValueError("Stage A manifest date differs from its merge bucket")
            row_count = manifest.row_count
            if row_count <= 0:
                raise ValueError("Stage A fragment has no orders")
            order_weight = stock_weight / row_count
            histograms = manifest.payload.get("marginal_histograms")
            if not isinstance(histograms, Mapping):
                raise ValueError("Stage A marginal histogram is missing")
            for member in codebook.member_order:
                histogram = histograms.get(member)
                if not isinstance(histogram, Mapping):
                    raise ValueError(f"Stage A marginal histogram is missing {member}")
                if "positive" in histogram:
                    counts = np.asarray(histogram.get("positive"), dtype=np.float64)
                    if counts.shape != (codebook.bins,):
                        raise ValueError(
                            f"Stage A marginal histogram has wrong bins: {member}"
                        )
                    positive[member] += counts * order_weight
                else:
                    indices = np.asarray(
                        histogram.get("positive_bin_indices"), dtype=np.int64
                    )
                    counts = np.asarray(
                        histogram.get("positive_counts"), dtype=np.float64
                    )
                    if (
                        indices.ndim != 1
                        or counts.shape != indices.shape
                        or np.any(indices < 0)
                        or np.any(indices >= codebook.bins)
                        or np.any(counts <= 0)
                        or len(np.unique(indices)) != len(indices)
                    ):
                        raise ValueError(
                            f"Stage A sparse marginal histogram is invalid: {member}"
                        )
                    positive[member][indices] += counts * order_weight
                zero[member] += float(histogram.get("zero", 0)) * order_weight
    edges = tuple(float(value) / codebook.bins for value in range(codebook.bins + 1))
    return {
        member: WeightedDistributionStatistic(
            mode="histogram",
            support=edges[1:],
            weight=tuple(float(value) for value in positive[member]),
            zero_weight=float(zero[member]),
            histogram_edges=edges,
        )
        for member in codebook.member_order
    }


def _code_cdf_lookup(
    statistic: WeightedDistributionStatistic,
    *,
    codebook: ScorerCodebook,
    positive_conditional: bool,
) -> np.ndarray:
    weights = np.asarray(statistic.weight, dtype=np.float64)
    if weights.shape != (codebook.bins,):
        raise ValueError("code CDF lookup differs from the codebook")
    positive_mass = float(weights.sum())
    if positive_mass <= 0.0:
        raise ValueError("code CDF lookup requires positive samples")
    lookup = np.empty(codebook.bins + 2, dtype=np.float64)
    lookup[UNOBSERVABLE_CODE] = np.nan
    lookup[OBSERVED_ZERO_CODE] = 0.0
    cumulative = np.cumsum(weights, dtype=np.float64)
    if positive_conditional:
        lookup[2:] = cumulative / positive_mass
    else:
        total = positive_mass + float(statistic.zero_weight)
        if total <= 0.0:
            raise ValueError("full code CDF lookup has no sample mass")
        lookup[2:] = (float(statistic.zero_weight) + cumulative) / total
    lookup[-1] = 1.0
    lookup.setflags(write=False)
    return lookup


def _code_value_lookup(codebook: ScorerCodebook) -> np.ndarray:
    lookup = np.empty(codebook.bins + 2, dtype=np.float64)
    lookup[UNOBSERVABLE_CODE] = np.nan
    lookup[OBSERVED_ZERO_CODE] = 0.0
    lookup[2:] = (
        np.arange(1, codebook.bins + 1, dtype=np.float64) / codebook.bins
    )
    lookup.setflags(write=False)
    return lookup


def _reduce_contiguous_stage_a_day(
    manifests: Sequence[StageAFragmentManifest],
    *,
    date: str,
    scorer_codebook: ScorerCodebook,
    family_groups: Mapping[str, Sequence[DependencyGroup]],
    scorer_h: Mapping[str, np.ndarray],
    identity: Mapping[str, object],
    marginal_cdf_hash: str,
    tail_threshold: float,
) -> tuple[
    dict[str, WeightedDistributionStatistic],
    dict[str, WeightedTailMomentStatistic],
    list[EncodedStageAStock],
] | None:
    """Reduce one contiguous day pack in bulk with exact stock-day weights."""

    if not manifests or any(
        item.payload.get("pack_row_offset") is None for item in manifests
    ):
        return None
    ordered = tuple(
        sorted(manifests, key=lambda item: int(item.payload["pack_row_offset"]))
    )
    fragment_paths = {
        str(Path(str(item.payload["fragment_path"])).resolve()) for item in ordered
    }
    physical_hashes = {
        str(item.payload.get("physical_sha256", "")) for item in ordered
    }
    if len(fragment_paths) != 1 or len(physical_hashes) != 1:
        raise ValueError("contiguous Stage A day has inconsistent pack identity")
    fragment = Path(next(iter(fragment_paths)))
    if (
        not fragment.is_file()
        or _verified_file_sha256(fragment) != next(iter(physical_hashes))
    ):
        raise ValueError("contiguous Stage A day physical hash mismatch")
    table = _read_parquet_table(fragment)
    if tuple(table.column_names) != ("order_id", *scorer_codebook.member_order):
        raise ValueError("contiguous Stage A day schema mismatch")
    cursor = 0
    row_weights = np.empty(table.num_rows, dtype=np.float64)
    stock_weight = 1.0 / len(ordered)
    for manifest in ordered:
        payload = manifest.payload
        offset = int(payload["pack_row_offset"])
        count = int(payload["row_count"])
        if (
            str(payload.get("date")) != str(date)
            or payload.get("codebook_identity_hash")
            != scorer_codebook.identity_hash
            or offset != cursor
            or count <= 0
        ):
            raise ValueError("contiguous Stage A day has invalid logical bounds")
        row_weights[offset : offset + count] = stock_weight / count
        cursor += count
    if cursor != table.num_rows:
        raise ValueError("contiguous Stage A day does not cover its physical table")

    code_arrays: dict[str, np.ndarray] = {}
    for member in scorer_codebook.member_order:
        values = table[member].combine_chunks().to_numpy(zero_copy_only=False)
        if values.dtype != scorer_codebook.dtype or np.any(
            values > scorer_codebook.bins + 1
        ):
            raise ValueError(f"Stage A scorer code is invalid: {member}")
        code_arrays[member] = values

    scorer_h_codes = {
        member: scorer_codebook.encode(scorer_h[member])
        for member in scorer_codebook.member_order
    }
    scorer_h_tail = {
        member: np.asarray(scorer_h[member] >= tail_threshold, dtype=bool)
        for member in scorer_codebook.member_order
    }
    def reduce_family(
        family_id: str,
    ) -> tuple[dict[str, np.ndarray], WeightedTailMomentStatistic]:
        family_group_codes: dict[str, np.ndarray] = {}
        family_tail_arrays: list[np.ndarray] = []
        complete = np.ones(table.num_rows, dtype=bool)
        for group in family_groups[family_id]:
            group_complete = np.ones(table.num_rows, dtype=bool)
            calibrated_codes: list[np.ndarray] = []
            calibrated_tail: list[np.ndarray] = []
            for member in group.members:
                codes = code_arrays[member]
                group_complete &= codes != UNOBSERVABLE_CODE
                calibrated_codes.append(scorer_h_codes[member][codes])
                calibrated_tail.append(scorer_h_tail[member][codes])
            representative_codes = np.maximum.reduce(calibrated_codes)
            representative_codes[~group_complete] = UNOBSERVABLE_CODE
            family_group_codes[
                f"{family_id}.{group.group_id}"
            ] = representative_codes
            family_tail_arrays.append(np.logical_or.reduce(calibrated_tail))
            complete &= group_complete
        if not np.any(complete):
            raise ValueError(f"Stage B has no complete {family_id} observations for {date}")
        statistic = WeightedTailMomentStatistic.from_samples(
            member_names=tuple(
                group.group_id for group in family_groups[family_id]
            ),
            values=np.column_stack(family_tail_arrays)[complete],
            weights=row_weights[complete],
            threshold=tail_threshold,
        )
        return family_group_codes, statistic

    group_codes: dict[str, np.ndarray] = {}
    within: dict[str, WeightedTailMomentStatistic] = {}
    with ThreadPoolExecutor(max_workers=len(FAMILY_ORDER)) as executor:
        futures = {
            family_id: executor.submit(reduce_family, family_id)
            for family_id in FAMILY_ORDER
        }
        for family_id in FAMILY_ORDER:
            family_group_codes, statistic = futures[family_id].result()
            group_codes.update(family_group_codes)
            within[f"within_family.{family_id}"] = statistic

    distributions: dict[str, WeightedDistributionStatistic] = {}
    primitive_paths = {
        str(item.payload.get("primitive_sample_path", "")).strip()
        for item in ordered
        if str(item.payload.get("primitive_sample_path", "")).strip()
    }
    if primitive_paths:
        if len(primitive_paths) != 1:
            raise ValueError("contiguous Stage A day has inconsistent primitive packs")
        primitive_path = Path(next(iter(primitive_paths))).resolve()
        primitive_hashes = {
            str(item.payload.get("primitive_sample_sha256", ""))
            for item in ordered
            if str(item.payload.get("primitive_sample_path", "")).strip()
        }
        if (
            len(primitive_hashes) != 1
            or not primitive_path.is_file()
            or _verified_file_sha256(primitive_path) != next(iter(primitive_hashes))
        ):
            raise ValueError("contiguous Stage A primitive pack hash mismatch")
        primitive_table = _read_parquet_table(primitive_path)
        metadata = primitive_table.schema.metadata or {}
        primitive_names = {
            int(raw_id): str(name)
            for raw_id, name in json.loads(
                metadata[b"primitive_names"].decode("utf-8")
            ).items()
        }
        primitive_ids = primitive_table["primitive_id"].combine_chunks().to_numpy(
            zero_copy_only=False
        )
        primitive_values = primitive_table["value"].combine_chunks().to_numpy(
            zero_copy_only=False
        ).astype(np.float64, copy=False)
        primitive_weights = np.empty(len(primitive_values), dtype=np.float64)
        covered = np.zeros(len(primitive_values), dtype=bool)
        id_by_name = {name: raw_id for raw_id, name in primitive_names.items()}
        for manifest in ordered:
            payload = manifest.payload
            offset = int(payload.get("primitive_sample_row_offset", -1))
            counts = payload.get("primitive_sample_counts", {})
            if offset < 0:
                if counts:
                    raise ValueError("primitive sample counts have no pack offset")
                continue
            if not isinstance(counts, Mapping):
                raise ValueError("primitive sample counts are invalid")
            cursor = offset
            for name in sorted(counts):
                count = int(counts[name])
                stop = cursor + count
                expected_id = id_by_name[str(name)]
                if count <= 0 or stop > len(primitive_ids) or np.any(
                    primitive_ids[cursor:stop] != expected_id
                ):
                    raise ValueError("primitive sample pack has invalid logical bounds")
                primitive_weights[cursor:stop] = stock_weight / count
                covered[cursor:stop] = True
                cursor = stop
            if cursor != offset + int(payload["primitive_sample_row_count"]):
                raise ValueError("primitive sample row count mismatch")
        if not np.all(covered):
            raise ValueError("primitive sample manifests do not cover their pack")
        for raw_id, name in sorted(primitive_names.items()):
            selected = primitive_ids == raw_id
            if np.any(selected):
                distributions[name] = WeightedDistributionStatistic.from_samples(
                    primitive_values[selected],
                    primitive_weights[selected],
                    mode="exact",
                )

    group_codebook = ScorerCodebook(scorer_codebook.bins, tuple(group_codes))
    group_matrix = np.column_stack(
        [group_codes[name] for name in group_codebook.member_order]
    )
    group_stocks: list[EncodedStageAStock] = []
    for manifest in ordered:
        payload = manifest.payload
        offset = int(payload["pack_row_offset"])
        count = int(payload["row_count"])
        stock_slice = slice(offset, offset + count)
        group_stocks.append(
            EncodedStageAStock(
                date=str(date),
                code=str(payload["code"]),
                order_ids=table["order_id"].slice(offset, count).to_numpy(
                    zero_copy_only=False
                ),
                scorer_codes=group_matrix[stock_slice],
                primitive_samples=MappingProxyType({}),
                identity={
                    **dict(identity),
                    "derived_stage": "group_code_v1",
                    "source_manifest_sha256": manifest.manifest_sha256,
                    "marginal_cdf_hash": marginal_cdf_hash,
                },
            )
        )
    return distributions, within, group_stocks


def _load_contiguous_code_pack(
    manifests: Sequence[StageAFragmentManifest],
    *,
    date: str,
    codebook: ScorerCodebook,
) -> tuple[pa.Table, tuple[StageAFragmentManifest, ...], np.ndarray] | None:
    if not manifests or any(
        item.payload.get("pack_row_offset") is None for item in manifests
    ):
        return None
    ordered = tuple(
        sorted(manifests, key=lambda item: int(item.payload["pack_row_offset"]))
    )
    paths = {
        str(Path(str(item.payload["fragment_path"])).resolve()) for item in ordered
    }
    hashes = {str(item.payload.get("physical_sha256", "")) for item in ordered}
    if len(paths) != 1 or len(hashes) != 1:
        raise ValueError("contiguous code pack has inconsistent physical identity")
    path = Path(next(iter(paths)))
    if not path.is_file() or _verified_file_sha256(path) != next(iter(hashes)):
        raise ValueError("contiguous code pack physical hash mismatch")
    table = _read_parquet_table(path)
    if tuple(table.column_names) != ("order_id", *codebook.member_order):
        raise ValueError("contiguous code pack schema mismatch")
    weights = np.empty(table.num_rows, dtype=np.float64)
    stock_weight = 1.0 / len(ordered)
    cursor = 0
    for manifest in ordered:
        payload = manifest.payload
        offset = int(payload["pack_row_offset"])
        count = int(payload["row_count"])
        if (
            str(payload.get("date")) != str(date)
            or payload.get("codebook_identity_hash") != codebook.identity_hash
            or offset != cursor
            or count <= 0
        ):
            raise ValueError("contiguous code pack has invalid logical bounds")
        weights[offset : offset + count] = stock_weight / count
        cursor += count
    if cursor != table.num_rows:
        raise ValueError("contiguous code pack does not cover its table")
    for member in codebook.member_order:
        values = table[member].combine_chunks().to_numpy(zero_copy_only=False)
        if values.dtype != codebook.dtype or np.any(values > codebook.bins + 1):
            raise ValueError(f"contiguous code pack has invalid codes: {member}")
    return table, ordered, weights


def reduce_stage_b(
    manifests_by_date: Mapping[str, Sequence[StageAFragmentManifest]],
    *,
    scorer_codebook: ScorerCodebook,
    family_groups: Mapping[str, Sequence[DependencyGroup]],
    scratch_root: Path,
    identity: Mapping[str, object],
    tail_threshold: float = DEPENDENCE_TAIL_THRESHOLD,
) -> StageBReductionResult:
    """Reduce scorer codes into calibrated group/family statistics without raw-data reads."""

    dates = tuple(sorted(str(value) for value in manifests_by_date))
    if not dates or set(family_groups) != set(FAMILY_ORDER):
        raise ValueError("Stage B requires dates and the formal L/P/C/R families")
    if not 0.0 < float(tail_threshold) < 1.0:
        raise ValueError("Stage B tail threshold must be inside (0, 1)")
    expected_members = tuple(
        member
        for family_id in FAMILY_ORDER
        for group in family_groups[family_id]
        for member in group.members
    )
    if expected_members != scorer_codebook.member_order:
        raise ValueError("Stage B dependency groups differ from the scorer codebook")
    normalized: dict[str, tuple[StageAFragmentManifest, ...]] = {}
    for date in dates:
        rows = tuple(manifests_by_date[date])
        if not rows:
            raise ValueError(f"Stage B date has no Stage A fragments: {date}")
        normalized[date] = rows

    global_scorer = merge_stage_a_marginal_histograms(
        normalized, codebook=scorer_codebook
    )
    scorer_h = {
        member: _code_cdf_lookup(
            statistic,
            codebook=scorer_codebook,
            positive_conditional=True,
        )
        for member, statistic in global_scorer.items()
    }
    stage_a_manifest_hash = canonical_sha256(
        {
            date: [manifest.manifest_sha256 for manifest in normalized[date]]
            for date in dates
        }
    )
    marginal_cdf_hash = canonical_sha256(
        {
            member: statistic.to_artifact()
            for member, statistic in sorted(global_scorer.items())
        }
    )

    group_names = tuple(
        f"{family_id}.{group.group_id}"
        for family_id in FAMILY_ORDER
        for group in family_groups[family_id]
    )
    group_codebook = ScorerCodebook(scorer_codebook.bins, group_names)
    group_root = Path(scratch_root).expanduser().resolve() / "stage_b_group_code"
    group_manifests: dict[str, list[StageAFragmentManifest]] = {
        date: [] for date in dates
    }
    daily_distributions: dict[str, dict[str, WeightedDistributionStatistic]] = {}
    daily_within: dict[str, dict[str, WeightedTailMomentStatistic]] = {}

    for date in dates:
        daily_scorer = merge_stage_a_marginal_histograms(
            {date: normalized[date]}, codebook=scorer_codebook
        )
        daily_distributions[date] = {
            f"scorer.{member}": statistic
            for member, statistic in daily_scorer.items()
        }
        within_parts: dict[str, list[WeightedTailMomentStatistic]] = {
            family_id: [] for family_id in FAMILY_ORDER
        }
        group_stocks: list[EncodedStageAStock] = []
        contiguous = _reduce_contiguous_stage_a_day(
            normalized[date],
            date=date,
            scorer_codebook=scorer_codebook,
            family_groups=family_groups,
            scorer_h=scorer_h,
            identity=identity,
            marginal_cdf_hash=marginal_cdf_hash,
            tail_threshold=tail_threshold,
        )
        if contiguous is not None:
            primitive_distributions, within, group_stocks = contiguous
            daily_distributions[date].update(primitive_distributions)
            group_manifests[date].extend(
                write_stage_a_day_pack(
                    group_root / f"date={date}" / "group-code.parquet",
                    date=date,
                    stocks=group_stocks,
                    codebook=group_codebook,
                )
            )
            daily_within[date] = within
            continue
        stock_weight = 1.0 / len(normalized[date])
        for manifest in normalized[date]:
            restored, table = read_stage_a_fragment(
                manifest, codebook=scorer_codebook
            )
            row_count = restored.row_count
            weights = np.full(row_count, stock_weight / row_count, dtype=np.float64)
            group_values: dict[str, np.ndarray] = {}
            for family_id in FAMILY_ORDER:
                family_arrays: list[np.ndarray] = []
                complete = np.ones(row_count, dtype=bool)
                for group in family_groups[family_id]:
                    calibrated: list[np.ndarray] = []
                    group_complete = np.ones(row_count, dtype=bool)
                    for member in group.members:
                        codes = table[member].combine_chunks().to_numpy(
                            zero_copy_only=False
                        )
                        group_complete &= codes != UNOBSERVABLE_CODE
                        calibrated.append(scorer_h[member][codes])
                    representative = np.max(np.column_stack(calibrated), axis=1)
                    representative[~group_complete] = np.nan
                    name = f"{family_id}.{group.group_id}"
                    group_values[name] = representative
                    family_arrays.append(representative)
                    complete &= group_complete
                matrix = np.column_stack(family_arrays)
                if not np.any(complete):
                    raise ValueError(
                        f"Stage B has no complete {family_id} observations for "
                        f"{date}/{restored.payload['code']}"
                    )
                within_parts[family_id].append(
                    WeightedTailMomentStatistic.from_samples(
                        member_names=tuple(
                            group.group_id for group in family_groups[family_id]
                        ),
                        values=matrix[complete],
                        weights=weights[complete],
                        threshold=tail_threshold,
                    )
                )
            primitive_names = tuple(restored.payload.get("primitive_columns", ()))
            for primitive_name in primitive_names:
                values = table[primitive_name].combine_chunks().to_numpy(
                    zero_copy_only=False
                ).astype(np.float64, copy=False)
                observed = np.isfinite(values)
                if np.any(values[observed] < 0.0):
                    raise ValueError(f"Stage B primitive must be non-negative: {primitive_name}")
                if np.any(observed):
                    key = primitive_name.removeprefix("primitive__")
                    statistic = WeightedDistributionStatistic.from_samples(
                        values[observed], weights[observed], mode="exact"
                    )
                    current = daily_distributions[date].get(key)
                    daily_distributions[date][key] = (
                        statistic if current is None else current.merge(statistic)
                    )
            primitive_sample_path = str(
                restored.payload.get("primitive_sample_path", "")
            ).strip()
            if primitive_sample_path:
                sample_row_offset = restored.payload.get(
                    "primitive_sample_row_offset"
                )
                sample_row_group = restored.payload.get(
                    "primitive_sample_row_group"
                )
                primitive_table = (
                    _read_parquet_table(primitive_sample_path).slice(
                        int(sample_row_offset),
                        int(restored.payload["primitive_sample_row_count"]),
                    )
                    if sample_row_offset is not None
                    and int(sample_row_offset) >= 0
                    else _open_parquet_file(primitive_sample_path).read_row_group(
                        int(sample_row_group)
                    )
                    if sample_row_group is not None
                    and int(sample_row_group) >= 0
                    else pq.read_table(primitive_sample_path)
                )
                values = primitive_table["value"].combine_chunks().to_numpy(
                    zero_copy_only=False
                ).astype(np.float64, copy=False)
                if "primitive_name" in primitive_table.column_names:
                    names = primitive_table["primitive_name"].combine_chunks().to_numpy(
                        zero_copy_only=False
                    )
                    selections = (
                        (str(key), values[names == key])
                        for key in sorted(set(names))
                    )
                else:
                    metadata = primitive_table.schema.metadata or {}
                    names_raw = json.loads(
                        metadata[b"primitive_names"].decode("utf-8")
                    )
                    ids = primitive_table["primitive_id"].combine_chunks().to_numpy(
                        zero_copy_only=False
                    )
                    selections = (
                        (str(key), values[ids == int(raw_id)])
                        for raw_id, key in sorted(
                            names_raw.items(), key=lambda item: int(item[0])
                        )
                    )
                for key, selected in selections:
                    if len(selected) == 0:
                        continue
                    sample_weights = np.full(
                        len(selected), stock_weight / len(selected), dtype=np.float64
                    )
                    statistic = WeightedDistributionStatistic.from_samples(
                        selected, sample_weights, mode="exact"
                    )
                    current = daily_distributions[date].get(str(key))
                    daily_distributions[date][str(key)] = (
                        statistic if current is None else current.merge(statistic)
                    )
            group_stocks.append(
                encode_stage_a_stock(
                date=date,
                code=str(restored.payload["code"]),
                order_ids=table["order_id"].combine_chunks().to_numpy(
                    zero_copy_only=False
                ),
                scorer_scores=group_values,
                scorer_observable={
                    name: np.isfinite(values)
                    for name, values in group_values.items()
                },
                codebook=group_codebook,
                primitive_samples=None,
                identity={
                    **dict(identity),
                    "derived_stage": "group_code_v1",
                    "source_manifest_sha256": restored.manifest_sha256,
                    "marginal_cdf_hash": marginal_cdf_hash,
                },
                )
            )
        group_manifests[date].extend(
            write_stage_a_day_pack(
                group_root / f"date={date}" / "group-code.parquet",
                date=date,
                stocks=group_stocks,
                codebook=group_codebook,
            )
        )
        daily_within[date] = {
            f"within_family.{family_id}": _merge_tail_moments(
                within_parts[family_id]
            )
            for family_id in FAMILY_ORDER
        }

    merged_within = {
        family_id: _merge_tail_moments(
            [
                daily_within[date][f"within_family.{family_id}"]
                for date in dates
            ]
        )
        for family_id in FAMILY_ORDER
    }
    beta = {
        family_id: _dependence_discount(
            merged_within[family_id], len(family_groups[family_id])
        )
        for family_id in FAMILY_ORDER
    }

    family_codebook = ScorerCodebook(scorer_codebook.bins, FAMILY_ORDER)
    group_value_lookup = _code_value_lookup(group_codebook)
    family_root = Path(scratch_root).expanduser().resolve() / "stage_b_family_code"
    family_manifests: dict[str, list[StageAFragmentManifest]] = {
        date: [] for date in dates
    }
    for date in dates:
        family_stocks: list[EncodedStageAStock] = []
        contiguous_group = _load_contiguous_code_pack(
            group_manifests[date], date=date, codebook=group_codebook
        )
        if contiguous_group is not None:
            table, ordered_manifests, _row_weights = contiguous_group
            def build_family_values(family_id: str) -> np.ndarray:
                columns = [
                    group_value_lookup[
                        table[f"{family_id}.{group.group_id}"]
                        .combine_chunks()
                        .to_numpy(zero_copy_only=False)
                    ]
                    for group in family_groups[family_id]
                ]
                matrix = np.column_stack(columns)
                complete = np.all(np.isfinite(matrix), axis=1)
                ordered_values = np.sort(
                    np.nan_to_num(matrix, nan=0.0), axis=1
                )[:, ::-1]
                values = 1.0 - (1.0 - ordered_values[:, 0]) * np.prod(
                    1.0 - ordered_values[:, 1:] * beta[family_id], axis=1
                )
                values[~complete] = np.nan
                return values

            with ThreadPoolExecutor(max_workers=len(FAMILY_ORDER)) as executor:
                futures = {
                    family_id: executor.submit(build_family_values, family_id)
                    for family_id in FAMILY_ORDER
                }
                family_values = {
                    family_id: futures[family_id].result()
                    for family_id in FAMILY_ORDER
                }
            family_matrix = np.column_stack(
                [
                    family_codebook.encode(family_values[family_id])
                    for family_id in FAMILY_ORDER
                ]
            )
            for manifest in ordered_manifests:
                payload = manifest.payload
                offset = int(payload["pack_row_offset"])
                count = int(payload["row_count"])
                stock_slice = slice(offset, offset + count)
                family_stocks.append(
                    EncodedStageAStock(
                        date=str(date),
                        code=str(payload["code"]),
                        order_ids=table["order_id"].slice(offset, count).to_numpy(
                            zero_copy_only=False
                        ),
                        scorer_codes=family_matrix[stock_slice],
                        primitive_samples=MappingProxyType({}),
                        identity={
                            **dict(identity),
                            "derived_stage": "family_code_v1",
                            "source_manifest_sha256": manifest.manifest_sha256,
                            "marginal_cdf_hash": marginal_cdf_hash,
                            "within_family_beta": beta,
                        },
                    )
                )
            family_manifests[date].extend(
                write_stage_a_day_pack(
                    family_root / f"date={date}" / "family-code.parquet",
                    date=date,
                    stocks=family_stocks,
                    codebook=family_codebook,
                )
            )
            continue
        for manifest in group_manifests[date]:
            restored, table = read_stage_a_fragment(
                manifest, codebook=group_codebook
            )
            family_values: dict[str, np.ndarray] = {}
            for family_id in FAMILY_ORDER:
                columns = [
                    group_value_lookup[
                        table[f"{family_id}.{group.group_id}"]
                        .combine_chunks()
                        .to_numpy(zero_copy_only=False)
                    ]
                    for group in family_groups[family_id]
                ]
                matrix = np.column_stack(columns)
                complete = np.all(np.isfinite(matrix), axis=1)
                ordered = np.sort(np.nan_to_num(matrix, nan=0.0), axis=1)[:, ::-1]
                values = 1.0 - (1.0 - ordered[:, 0]) * np.prod(
                    1.0 - ordered[:, 1:] * beta[family_id], axis=1
                )
                values[~complete] = np.nan
                family_values[family_id] = values
            family_stocks.append(
                encode_stage_a_stock(
                date=date,
                code=str(restored.payload["code"]),
                order_ids=table["order_id"].combine_chunks().to_numpy(
                    zero_copy_only=False
                ),
                scorer_scores=family_values,
                scorer_observable={
                    name: np.isfinite(values)
                    for name, values in family_values.items()
                },
                codebook=family_codebook,
                primitive_samples=None,
                identity={
                    **dict(identity),
                    "derived_stage": "family_code_v1",
                    "source_manifest_sha256": restored.manifest_sha256,
                    "marginal_cdf_hash": marginal_cdf_hash,
                    "within_family_beta": beta,
                },
                )
            )
        family_manifests[date].extend(
            write_stage_a_day_pack(
                family_root / f"date={date}" / "family-code.parquet",
                date=date,
                stocks=family_stocks,
                codebook=family_codebook,
            )
        )

    global_family = merge_stage_a_marginal_histograms(
        {date: tuple(rows) for date, rows in family_manifests.items()},
        codebook=family_codebook,
    )
    family_q = {
        family_id: _code_cdf_lookup(
            global_family[family_id],
            codebook=family_codebook,
            positive_conditional=False,
        )
        for family_id in FAMILY_ORDER
    }
    family_cdf_hash = canonical_sha256(
        {
            family_id: global_family[family_id].to_artifact()
            for family_id in FAMILY_ORDER
        }
    )
    daily_cross: dict[str, WeightedTailMomentStatistic] = {}
    for date in dates:
        daily_family = merge_stage_a_marginal_histograms(
            {date: tuple(family_manifests[date])}, codebook=family_codebook
        )
        daily_distributions[date].update(
            {
                f"family.{family_id}": daily_family[family_id]
                for family_id in FAMILY_ORDER
            }
        )
        contiguous_family = _load_contiguous_code_pack(
            family_manifests[date], date=date, codebook=family_codebook
        )
        if contiguous_family is not None:
            table, _ordered_manifests, weights = contiguous_family
            codes = np.column_stack(
                [
                    table[family_id].combine_chunks().to_numpy(
                        zero_copy_only=False
                    )
                    for family_id in FAMILY_ORDER
                ]
            )
            complete = np.all(codes != UNOBSERVABLE_CODE, axis=1)
            if not np.any(complete):
                raise ValueError(
                    f"Stage B has no complete cross-family observations for {date}"
                )
            mapped = np.column_stack(
                [
                    family_q[family_id][codes[:, position]]
                    for position, family_id in enumerate(FAMILY_ORDER)
                ]
            )
            daily_cross[date] = WeightedTailMomentStatistic.from_samples(
                member_names=FAMILY_ORDER,
                values=mapped[complete],
                weights=weights[complete],
                threshold=tail_threshold,
            )
            continue
        parts: list[WeightedTailMomentStatistic] = []
        stock_weight = 1.0 / len(family_manifests[date])
        for manifest in family_manifests[date]:
            restored, table = read_stage_a_fragment(
                manifest, codebook=family_codebook
            )
            codes = np.column_stack(
                [
                    table[family_id].combine_chunks().to_numpy(
                        zero_copy_only=False
                    )
                    for family_id in FAMILY_ORDER
                ]
            )
            complete = np.all(codes != UNOBSERVABLE_CODE, axis=1)
            if not np.any(complete):
                raise ValueError(
                    f"Stage B has no complete cross-family observations for "
                    f"{date}/{restored.payload['code']}"
                )
            mapped = np.column_stack(
                [
                    family_q[family_id][codes[:, position]]
                    for position, family_id in enumerate(FAMILY_ORDER)
                ]
            )
            weights = np.full(
                restored.row_count,
                stock_weight / restored.row_count,
                dtype=np.float64,
            )
            parts.append(
                WeightedTailMomentStatistic.from_samples(
                    member_names=FAMILY_ORDER,
                    values=mapped[complete],
                    weights=weights[complete],
                    threshold=tail_threshold,
                )
            )
        daily_cross[date] = _merge_tail_moments(parts)

    merged_cross = _merge_tail_moments([daily_cross[date] for date in dates])
    alpha = _dependence_discount(merged_cross, len(FAMILY_ORDER))
    return StageBReductionResult(
        daily_distributions=MappingProxyType(
            {
                date: MappingProxyType(dict(daily_distributions[date]))
                for date in dates
            }
        ),
        daily_tail_moments=MappingProxyType(
            {
                date: MappingProxyType(
                    {**daily_within[date], "cross_family": daily_cross[date]}
                )
                for date in dates
            }
        ),
        within_family_beta=MappingProxyType(beta),
        cross_family_alpha=alpha,
        group_manifests_by_date=MappingProxyType(
            {date: tuple(group_manifests[date]) for date in dates}
        ),
        family_manifests_by_date=MappingProxyType(
            {date: tuple(family_manifests[date]) for date in dates}
        ),
        stage_a_manifest_hash=stage_a_manifest_hash,
        marginal_cdf_hash=marginal_cdf_hash,
        family_cdf_hash=family_cdf_hash,
    )


def _positive_conditional_transformer(
    statistic: WeightedDistributionStatistic,
):
    support = np.asarray(statistic.support, dtype=np.float64)
    if statistic.positive_weight <= 0.0:
        raise ValueError("scorer calibration distribution has no positive observations")
    cumulative = np.cumsum(np.asarray(statistic.weight, dtype=np.float64))
    cumulative /= statistic.positive_weight

    def transform(values: Sequence[float]) -> np.ndarray:
        source = np.asarray(values, dtype=np.float64)
        result = np.full(source.shape, np.nan, dtype=np.float64)
        observed = np.isfinite(source)
        zero = observed & (source == 0.0)
        result[zero] = 0.0
        positive = observed & (source > 0.0)
        positions = np.searchsorted(support, source[positive], side="right") - 1
        mapped = np.zeros(np.count_nonzero(positive), dtype=np.float64)
        present = positions >= 0
        mapped[present] = cumulative[positions[present]]
        result[positive] = mapped
        return result

    return transform


def _full_distribution_transformer(
    statistic: WeightedDistributionStatistic,
):
    def transform(values: Sequence[float]) -> np.ndarray:
        source = np.asarray(values, dtype=np.float64)
        result = np.full(source.shape, np.nan, dtype=np.float64)
        observed = np.isfinite(source)
        result[observed] = statistic.cdf(source[observed])
        return result

    return transform


def _merge_tail_moments(
    statistics: Sequence[WeightedTailMomentStatistic],
) -> WeightedTailMomentStatistic:
    rows = tuple(statistics)
    if not rows:
        raise ValueError("tail-moment merge requires observations")
    result = rows[0]
    for statistic in rows[1:]:
        result = result.merge(statistic)
    return result


def _dependence_discount(
    statistic: WeightedTailMomentStatistic, member_count: int
) -> float:
    if member_count <= 1:
        return 0.0
    return float(
        np.clip(
            (statistic.effective_dimension() - 1.0) / (member_count - 1),
            0.0,
            1.0,
        )
    )


def _atomic_write_json(path: Path, value: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    temporary.write_bytes(_canonical_bytes(dict(value)) + b"\n")
    os.replace(temporary, path)
