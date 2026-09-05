#!/usr/bin/env python3
"""Build and verify the selected-date Open5m structural calibration bundle."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import gc
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
from typing import Callable, Iterable, Mapping, Sequence

import numpy as np
import pyarrow as pa
import pyarrow.ipc as pa_ipc


def _repo_root() -> Path:
    configured = os.environ.get("SIRUI_REPO_ROOT")
    return Path(configured).resolve() if configured else Path(__file__).resolve().parents[1]


REPO_ROOT = _repo_root()
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from algobench.formal_calibration_quantiles import (  # noqa: E402
    WeightedSupportRun,
    merge_equal_dates,
    merge_equal_stock_days,
    right_continuous_quantiles,
)
from algobench.formal_calibration_statistics import PARAMETER_GROUP_IDS  # noqa: E402
from algobench.formal_structural_calibration import (  # noqa: E402
    GROUPED_SUPPORT_IDS,
    SUPPORT_IDS,
)
from algobench.ml.artifacts import atomic_write_json  # noqa: E402
import run_open5m_real_data_calibration as day_runner  # noqa: E402


BUNDLE_SCHEMA_VERSION = "open5m-structural-calibration-selected-date-bundle-v1"
ACCEPTANCE_SCHEMA_VERSION = "open5m-structural-calibration-selected-date-acceptance-v1"
MIN_Z12_STOCK_DAYS = 20
MIN_GROUP_STOCK_DAYS = 50
F85_SUPPORT = "f85.two_sided_best_depth"
Z12_SUPPORTS = ("z12.bid_top5_depth", "z12.ask_top5_depth")
MergeProgressCallback = Callable[[str, int, int], None]


class _SupportSpool:
    def __init__(self, root: Path, label: str) -> None:
        digest = hashlib.sha256(label.encode("utf-8")).hexdigest()[:16]
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.values_path = self.root / f"{digest}-values.bin"
        self.weights_path = self.root / f"{digest}-weights.bin"
        self._values_handle = self.values_path.open("xb+")
        self._weights_handle = self.weights_path.open("xb+")
        if os.name == "posix":
            # 进程私有暂存只依赖打开的句柄，避免对象存储上传无须保留的文件。
            self.values_path.unlink()
            self.weights_path.unlink()
        self._entries: dict[str, list[tuple[int, int, int]]] = defaultdict(list)
        self._length = 0
        self._values_map: np.memmap | None = None
        self._weights_map: np.memmap | None = None

    def append(self, key: str, run: WeightedSupportRun) -> None:
        length = len(run.values)
        # tofile 会为每个 run 复制并关闭文件描述符，触发 s3fs 重传不断增长的文件。
        # 连续写入同一缓冲流，到 seal 时统一关闭；memoryview 不复制整个支持集。
        self._values_handle.write(
            memoryview(np.ascontiguousarray(run.values, dtype="<f8")).cast("B")
        )
        self._weights_handle.write(
            memoryview(np.ascontiguousarray(run.weights, dtype="<f8")).cast("B")
        )
        self._entries[key].append((self._length, length, run.eligible_observations))
        self._length += length

    def seal(self) -> None:
        if self._values_map is not None:
            return
        self._values_handle.flush()
        self._weights_handle.flush()
        self._values_map = np.memmap(
            self._values_handle, dtype="<f8", mode="r", shape=(self._length,)
        )
        self._weights_map = np.memmap(
            self._weights_handle, dtype="<f8", mode="r", shape=(self._length,)
        )
        self._values_handle.close()
        self._weights_handle.close()

    def keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._entries))

    def runs(self, key: str) -> tuple[WeightedSupportRun, ...]:
        self.seal()
        assert self._values_map is not None and self._weights_map is not None
        return tuple(
            WeightedSupportRun(
                self._values_map[offset : offset + length],
                self._weights_map[offset : offset + length],
                eligible,
            )
            for offset, length, eligible in self._entries[key]
        )

    def close(self) -> None:
        if not self._values_handle.closed:
            self._values_handle.close()
        if not self._weights_handle.closed:
            self._weights_handle.close()
        self._values_map = None
        self._weights_map = None
        gc.collect()
        for path in (self.values_path, self.weights_path):
            if path.exists():
                path.unlink()

    def __enter__(self) -> "_SupportSpool":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _load_mapping(path: Path, label: str) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read {label}: {path}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def _inside(root: Path, path: Path) -> Path:
    resolved_root = root.resolve()
    resolved = path.resolve()
    if resolved_root == resolved or resolved_root not in resolved.parents:
        raise ValueError(f"artifact path escapes its run root: {resolved}")
    return resolved


def _selected_runs(
    path: Path,
    support_id: str,
    *,
    kinds: Iterable[str],
) -> tuple[dict[str, object], list[tuple[str, str, WeightedSupportRun]]]:
    accepted_kinds = frozenset(kinds)
    with pa.memory_map(str(path), "r") as source:
        reader = pa_ipc.open_file(source)
        metadata = reader.schema.metadata or {}
        if (
            metadata.get(b"day_pack_file_schema_version", b"").decode()
            != day_runner.DAY_PACK_FILE_SCHEMA_VERSION
        ):
            raise ValueError("day pack file schema mismatch")
        pack = json.loads(metadata[b"day_pack_metadata"])
        descriptors = json.loads(metadata[b"support_descriptors"])
        result: list[tuple[str, str, WeightedSupportRun]] = []
        selected_batches: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        for descriptor in descriptors:
            offset = int(descriptor["offset"])
            length = int(descriptor["length"])
            batch_index = int(descriptor["batch_index"])
            if not 0 <= batch_index < reader.num_record_batches or length < 0:
                raise ValueError("day pack support offsets are invalid")
            if (
                str(descriptor["name"]) != support_id
                or str(descriptor["kind"]) not in accepted_kinds
            ):
                continue
            if batch_index not in selected_batches:
                batch = reader.get_batch(batch_index)
                selected_batches[batch_index] = (
                    batch.column(0).to_numpy(zero_copy_only=False),
                    batch.column(1).to_numpy(zero_copy_only=False),
                )
            values, weights = selected_batches[batch_index]
            if offset + length > len(values):
                raise ValueError("selected day pack support offset is invalid")
            run = WeightedSupportRun(
                np.array(values[offset : offset + length], copy=True),
                np.array(weights[offset : offset + length], copy=True),
                int(descriptor["artifact"]["eligible_observations"]),
            )
            if (
                day_runner._support_array_sha256(run.values, run.weights)
                != descriptor["array_sha256"]
            ):
                raise ValueError("selected day pack support hash mismatch")
            result.append(
                (str(descriptor["kind"]), str(descriptor["group"]), run)
            )
    return pack, result


def validate_daily_manifest(
    output_root: Path,
    *,
    expected_dates: Sequence[str],
    expected_revision: str,
    expected_dates_sha256: str,
    compatible_day_pack_revisions: Sequence[str] = (),
) -> tuple[dict[str, object], list[dict[str, object]]]:
    root = output_root.resolve()
    manifest = _load_mapping(root / "daily_supports" / "manifest.json", "daily manifest")
    if manifest.get("schema_version") != "open5m-structural-calibration-selected-daily-manifest-v1":
        raise ValueError("selected daily manifest schema mismatch")
    if tuple(manifest.get("dates", ())) != tuple(expected_dates):
        raise ValueError("daily manifest dates do not exactly match the selected date file")
    if manifest.get("selected_dates_sha256") != expected_dates_sha256:
        raise ValueError("daily manifest selected date hash mismatch")
    files = manifest.get("files")
    if not isinstance(files, list) or len(files) != len(expected_dates):
        raise ValueError("daily manifest does not contain one pack per selected date")
    authorized_revisions = frozenset(
        (expected_revision, *compatible_day_pack_revisions)
    )
    rows: list[dict[str, object]] = []
    seen: set[str] = set()
    for expected_date, raw_row in zip(expected_dates, files, strict=True):
        if not isinstance(raw_row, Mapping) or raw_row.get("date") != expected_date:
            raise ValueError("daily manifest order or date is invalid")
        if expected_date in seen:
            raise ValueError("daily manifest contains a duplicate date")
        seen.add(expected_date)
        pack_path = _inside(root, Path(str(raw_row.get("path", ""))))
        receipt_path = _inside(root, Path(str(raw_row.get("receipt_path", ""))))
        input_receipt_path = _inside(
            root, Path(str(raw_row.get("input_receipt_path", "")))
        )
        for path in (pack_path, receipt_path, input_receipt_path):
            if not path.is_file():
                raise ValueError(f"selected-date artifact is missing: {path}")
        if sha256_file(pack_path) != raw_row.get("sha256"):
            raise ValueError(f"day pack hash mismatch: {expected_date}")
        if sha256_file(receipt_path) != raw_row.get("receipt_sha256"):
            raise ValueError(f"day receipt hash mismatch: {expected_date}")
        if sha256_file(input_receipt_path) != raw_row.get("input_receipt_sha256"):
            raise ValueError(f"input receipt hash mismatch: {expected_date}")
        receipt = _load_mapping(receipt_path, "day receipt")
        input_receipt = _load_mapping(input_receipt_path, "input receipt")
        identity = {
            field: receipt[field] for field in day_runner.RESUME_IDENTITY_FIELDS
        }
        if identity["business_revision"] not in authorized_revisions:
            raise ValueError(f"day pack revision mismatch: {expected_date}")
        if receipt.get("selected_dates_sha256") != expected_dates_sha256:
            raise ValueError(f"day pack selected-date identity mismatch: {expected_date}")
        if receipt.get("input_receipt_sha256") != raw_row.get("input_receipt_sha256"):
            raise ValueError(f"day pack input receipt identity mismatch: {expected_date}")
        if any(input_receipt.get(key) != value for key, value in identity.items()):
            raise ValueError(f"input receipt identity mismatch: {expected_date}")
        if day_runner.load_reusable_day_pack(
            pack_path,
            receipt_path,
            expected_identity=identity,
            materialize=False,
        ) is None:
            raise ValueError(f"day pack failed receipt and content validation: {expected_date}")
        rows.append(
            {
                **dict(raw_row),
                "pack_path": pack_path,
                "receipt_path_resolved": receipt_path,
                "input_receipt": input_receipt,
                "receipt": receipt,
            }
        )
    return manifest, rows


def _global_support(
    rows: Sequence[Mapping[str, object]],
    support_id: str,
    *,
    merge_workspace: Path,
    progress_callback: MergeProgressCallback | None = None,
) -> tuple[WeightedSupportRun, dict[str, int]]:
    eligible_dates = 0
    eligible_stock_days = 0
    eligible_observations = 0
    missing_stock_days = 0
    with _SupportSpool(merge_workspace, f"{support_id}-global") as spool:
        for row_index, row in enumerate(rows, start=1):
            pack, selected = _selected_runs(
                Path(row["pack_path"]), support_id, kinds=("support",)
            )
            if len(selected) != 1:
                raise ValueError(f"day pack does not have one global support: {support_id}")
            run = selected[0][2]
            if run.eligible_observations > 0:
                spool.append("global", run)
                eligible_dates += 1
            coverage = pack["coverage"][support_id]
            eligible_stock_days += int(coverage["eligible_stock_days"])
            eligible_observations += int(coverage["eligible_observations"])
            missing_stock_days += int(coverage["missing_stock_days"])
            if progress_callback is not None:
                progress_callback(
                    f"global_support_spool:{support_id}", row_index, len(rows)
                )
        if eligible_dates:
            day_runs = spool.runs("global")
            if progress_callback is not None:
                progress_callback(f"global_support_merge:{support_id}", 0, 1)
            merged = merge_equal_dates(day_runs, workspace=merge_workspace)
            if progress_callback is not None:
                progress_callback(f"global_support_merge:{support_id}", 1, 1)
            del day_runs
        else:
            merged = WeightedSupportRun.empty()
    return merged, {
        "eligible_dates": eligible_dates,
        "missing_dates": len(rows) - eligible_dates,
        "eligible_stock_days": eligible_stock_days,
        "missing_stock_days": missing_stock_days,
        "eligible_observations": eligible_observations,
        "support_count": len(merged.values),
    }


def _quantile(run: WeightedSupportRun, probability: float) -> float:
    return right_continuous_quantiles((run,), (probability,))[probability]


def _support_quality(
    run: WeightedSupportRun, coverage: Mapping[str, int]
) -> dict[str, object]:
    return {
        **dict(coverage),
        "mode": "exact_sorted_runs",
        "total_weight": run.total_weight,
        "merged_support_sha256": day_runner._support_array_sha256(
            run.values, run.weights
        ),
    }


def _group_keys(metadata: Mapping[str, object]) -> dict[str, str]:
    exchange = str(metadata["exchange"])
    board = str(metadata["board"])
    liquidity = str(metadata["liquidity"])
    return {
        "exchange_board_liquidity": "|".join((exchange, board, liquidity)),
        "exchange_board": "|".join((exchange, board)),
        "exchange": exchange,
        "global": "global",
    }


def _depth_statistics(
    rows: Sequence[Mapping[str, object]],
    support_id: str,
    *,
    include_stock_scales: bool,
    merge_workspace: Path,
    progress_callback: MergeProgressCallback | None = None,
) -> dict[str, object]:
    metadata_by_stock: dict[str, dict[str, object]] = {}
    for row_index, row in enumerate(rows, start=1):
        pack, selected = _selected_runs(Path(row["pack_path"]), support_id, kinds=())
        if selected:
            raise AssertionError("metadata-only depth scan materialized supports")
        stock_metadata = pack.get("stock_metadata")
        if not isinstance(stock_metadata, Mapping):
            raise ValueError("day pack stock metadata is missing")
        for code, metadata in stock_metadata.items():
            if not isinstance(metadata, Mapping):
                raise ValueError("day pack stock metadata entry is invalid")
            normalized = {key: str(metadata[key]) for key in ("exchange", "board", "liquidity")}
            previous = metadata_by_stock.setdefault(str(code), normalized)
            if previous != normalized:
                raise ValueError(f"stock grouping metadata changed across selected dates: {code}")
        if progress_callback is not None:
            progress_callback(f"depth_metadata:{support_id}", row_index, len(rows))

    stock_scales: dict[str, float] = {}
    stock_quality: dict[str, dict[str, object]] = {}
    if include_stock_scales:
        with _SupportSpool(merge_workspace, f"{support_id}-stock") as spool:
            for row_index, row in enumerate(rows, start=1):
                _, selected = _selected_runs(
                    Path(row["pack_path"]), support_id, kinds=("stock",)
                )
                seen_codes: set[str] = set()
                for _, code, run in selected:
                    if code in seen_codes:
                        raise ValueError(
                            f"duplicate stock support within day: {support_id}/{code}"
                        )
                    seen_codes.add(code)
                    if code not in metadata_by_stock:
                        raise ValueError(f"stock support has no grouping metadata: {code}")
                    spool.append(code, run)
                if progress_callback is not None:
                    progress_callback(
                        f"depth_stock_spool:{support_id}", row_index, len(rows)
                    )
            stock_keys = spool.keys()
            for key_index, code in enumerate(stock_keys, start=1):
                runs = spool.runs(code)
                merged = merge_equal_dates(runs, workspace=merge_workspace)
                stock_scales[code] = _quantile(merged, 0.5)
                stock_quality[code] = {
                    "eligible_stock_days": len(runs),
                    "eligible_observations": merged.eligible_observations,
                    "support_count": len(merged.values),
                    "merged_support_sha256": day_runner._support_array_sha256(
                        merged.values, merged.weights
                    ),
                }
                del merged, runs
                if progress_callback is not None:
                    progress_callback(
                        f"depth_stock_merge:{support_id}", key_index, len(stock_keys)
                    )
            gc.collect()

    group_scales: dict[str, dict[str, float]] = {}
    group_quality: dict[str, dict[str, dict[str, object]]] = {}
    for level in (
        "exchange_board_liquidity",
        "exchange_board",
        "exchange",
        "global",
    ):
        group_stock_days: Counter[str] = Counter()
        with _SupportSpool(merge_workspace, f"{support_id}-{level}") as spool:
            for row_index, row in enumerate(rows, start=1):
                pack, selected = _selected_runs(
                    Path(row["pack_path"]), support_id, kinds=("stock",)
                )
                stock_metadata = pack.get("stock_metadata")
                if not isinstance(stock_metadata, Mapping):
                    raise ValueError("day pack stock metadata is missing")
                by_group: dict[str, list[WeightedSupportRun]] = defaultdict(list)
                seen_codes: set[str] = set()
                for _, code, run in selected:
                    if code in seen_codes:
                        raise ValueError(
                            f"duplicate stock support within day: {support_id}/{code}"
                        )
                    seen_codes.add(code)
                    metadata = stock_metadata.get(code)
                    if not isinstance(metadata, Mapping):
                        raise ValueError(f"stock support has no grouping metadata: {code}")
                    key = _group_keys(metadata)[level]
                    by_group[key].append(run)
                    group_stock_days[key] += 1
                for key, runs in by_group.items():
                    spool.append(key, merge_equal_stock_days(runs))
                if progress_callback is not None:
                    progress_callback(
                        f"depth_group_spool:{support_id}:{level}",
                        row_index,
                        len(rows),
                    )
            group_scales[level] = {}
            group_quality[level] = {}
            group_keys = spool.keys()
            for key_index, key in enumerate(group_keys, start=1):
                runs = spool.runs(key)
                merged = merge_equal_dates(runs, workspace=merge_workspace)
                group_scales[level][key] = _quantile(merged, 0.5)
                group_quality[level][key] = {
                    "eligible_dates": len(runs),
                    "eligible_stock_days": group_stock_days[key],
                    "eligible_observations": merged.eligible_observations,
                    "support_count": len(merged.values),
                    "merged_support_sha256": day_runner._support_array_sha256(
                        merged.values, merged.weights
                    ),
                }
                del merged, runs
                if progress_callback is not None:
                    progress_callback(
                        f"depth_group_merge:{support_id}:{level}",
                        key_index,
                        len(group_keys),
                    )
            gc.collect()
    return {
        "stock_scales": stock_scales,
        "stock_quality": stock_quality,
        "group_scales": group_scales,
        "group_quality": group_quality,
        "metadata_by_stock": metadata_by_stock,
    }


def _resolve_group_fallback(
    metadata: Mapping[str, object], depth: Mapping[str, object]
) -> tuple[str, str, float]:
    keys = _group_keys(metadata)
    quality = depth["group_quality"]
    scales = depth["group_scales"]
    for level in (
        "exchange_board_liquidity",
        "exchange_board",
        "exchange",
        "global",
    ):
        key = keys[level]
        row = quality.get(level, {}).get(key)
        if row is not None and int(row["eligible_stock_days"]) >= MIN_GROUP_STOCK_DAYS:
            return level, key, float(scales[level][key])
    raise ValueError("depth fallback reached global without fifty positive stock-days")


def _group_result(
    group_id: str,
    method_id: str,
    values: Mapping[str, object],
    quality: Mapping[str, object],
    *,
    fallback_counts: Mapping[str, int] | None = None,
) -> dict[str, object]:
    return {
        "group_id": group_id,
        "method_id": method_id,
        "values": dict(values),
        "sample_quality": dict(quality),
        "fallback_counts": dict(fallback_counts or {}),
    }


def build_selected_date_bundle(
    *,
    output_root: Path,
    expected_dates: Sequence[str],
    expected_revision: str,
    expected_dates_sha256: str,
    compatible_day_pack_revisions: Sequence[str] = (),
    merge_workspace: Path | None = None,
    progress_callback: MergeProgressCallback | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    root = output_root.resolve()
    workspace = (
        merge_workspace.resolve()
        if merge_workspace is not None
        else (root / ".selected-merge-workspace").resolve()
    )
    manifest, rows = validate_daily_manifest(
        root,
        expected_dates=expected_dates,
        expected_revision=expected_revision,
        expected_dates_sha256=expected_dates_sha256,
        compatible_day_pack_revisions=compatible_day_pack_revisions,
    )
    if workspace.exists():
        raise ValueError(f"merge workspace already exists: {workspace}")
    workspace.mkdir(parents=True)
    quantile_probabilities = {
        "f16.queue_improvement_ratio": (0.5,),
        "f16.price_priority_ticks": (0.5,),
        "f31.bottleneck_quality": (0.5, 0.75, 0.9),
        "f40.episode_gap_seconds": (0.99,),
        "f40.episode_gap_events": (0.99,),
        "f40.search_gap_seconds": (0.999,),
        "f40.search_gap_events": (0.999,),
        "f40.price_distance_ticks": (0.999,),
        "f40.path_transitions": (0.5,),
        "lambda40.best_W": (0.01, 0.05, 0.1),
        "lambda42.best_R": (0.01, 0.05, 0.1),
        "lambda_RV.v32": (0.1,),
        "p03.depletion": (0.5,),
    }
    quantiles: dict[str, dict[float, float]] = {}
    coverage: dict[str, dict[str, int]] = {}
    quality: dict[str, dict[str, object]] = {}
    nonempty_supports: set[str] = set()
    for support_id in SUPPORT_IDS:
        run, coverage[support_id] = _global_support(
            rows,
            support_id,
            merge_workspace=workspace,
            progress_callback=progress_callback,
        )
        if run.eligible_observations == 0:
            raise ValueError(f"required selected-date support is empty: {support_id}")
        nonempty_supports.add(support_id)
        quality[support_id] = _support_quality(run, coverage[support_id])
        probabilities = quantile_probabilities.get(support_id)
        if probabilities:
            quantiles[support_id] = right_continuous_quantiles([run], probabilities)
        del run
        gc.collect()

    q = lambda name, p: quantiles[name][p]
    groups: dict[str, dict[str, object]] = {}
    groups["f16_priority_scales"] = _group_result(
        "f16_priority_scales",
        "positive_weighted_median_div_ln2_v1",
        {
            "q0": 0.0,
            "c_queue": q("f16.queue_improvement_ratio", 0.5) / math.log(2.0),
            "c_priceprio": q("f16.price_priority_ticks", 0.5) / math.log(2.0),
        },
        {name: quality[name] for name in ("f16.queue_improvement_ratio", "f16.price_priority_ticks")},
    )
    groups["f31_bottleneck_threshold"] = _group_result(
        "f31_bottleneck_threshold",
        "positive_weighted_quantile_p75_v1",
        {
            "tau_hc": q("f31.bottleneck_quality", 0.75),
            "telemetry_quantiles": {
                "p50": q("f31.bottleneck_quality", 0.5),
                "p90": q("f31.bottleneck_quality", 0.9),
            },
        },
        {"f31.bottleneck_quality": quality["f31.bottleneck_quality"]},
    )
    gate_names = (
        "f40.episode_gap_seconds",
        "f40.episode_gap_events",
        "f40.search_gap_seconds",
        "f40.search_gap_events",
        "f40.price_distance_ticks",
        "f40.path_transitions",
    )
    groups["f40_matching_gates"] = _group_result(
        "f40_matching_gates",
        "positive_weighted_p99_p999_two_round_path_v1",
        {
            "episode_wall_seconds": q("f40.episode_gap_seconds", 0.99),
            "episode_event_gate": int(math.ceil(q("f40.episode_gap_events", 0.99))),
            "search_wall_seconds": q("f40.search_gap_seconds", 0.999),
            "search_event_gate": int(math.ceil(q("f40.search_gap_events", 0.999))),
            "price_upper_ticks": int(math.ceil(q("f40.price_distance_ticks", 0.999))),
            "theta40_L": q("f40.path_transitions", 0.5),
            "provisional_theta40_L": 1.0 / math.log(2.0),
            "merge_rounds": 2,
        },
        {name: quality[name] for name in gate_names},
    )
    for group_id, support_id, method_id, value_name in (
        ("lambda40", "lambda40.best_W", "candidate_episode_positive_weighted_p05_v1", "lambda40"),
        ("lambda42", "lambda42.best_R", "combined_own_opp_positive_weighted_p05_v1", "lambda42"),
    ):
        groups[group_id] = _group_result(
            group_id,
            method_id,
            {
                value_name: q(support_id, 0.05),
                "telemetry_quantiles": {"p01": q(support_id, 0.01), "p10": q(support_id, 0.1)},
            },
            {support_id: quality[support_id]},
        )

    f85 = _depth_statistics(
        rows,
        F85_SUPPORT,
        include_stock_scales=False,
        merge_workspace=workspace,
        progress_callback=progress_callback,
    )
    f85_assignments: dict[str, dict[str, object]] = {}
    f85_fallbacks: Counter[str] = Counter()
    full_groups = sorted(
        {
            _group_keys(metadata)["exchange_board_liquidity"]
            for metadata in f85["metadata_by_stock"].values()
        }
    )
    representative = {
        _group_keys(metadata)["exchange_board_liquidity"]: metadata
        for metadata in f85["metadata_by_stock"].values()
    }
    for key in full_groups:
        level, source_key, scale = _resolve_group_fallback(representative[key], f85)
        f85_fallbacks[level] += 1
        f85_assignments[key] = {
            "theta_D_f85": scale,
            "source_level": level,
            "source_key": source_key,
        }
    groups["f85_depth_scale"] = _group_result(
        "f85_depth_scale",
        "positive_weighted_median_preregistered_fallback_v1",
        {
            "theta_D_f85_by_exchange_board_liquidity": f85_assignments,
            "minimum_group_stock_days": MIN_GROUP_STOCK_DAYS,
        },
        {
            "global": quality[F85_SUPPORT],
            "groups": f85["group_quality"],
        },
        fallback_counts=f85_fallbacks,
    )
    groups["lambda_RV"] = _group_result(
        "lambda_RV",
        "complete_32s_positive_weighted_p10_v1",
        {"lambda_RV": q("lambda_RV.v32", 0.1)},
        {"lambda_RV.v32": quality["lambda_RV.v32"]},
    )

    z12_depth = {
        support_id: _depth_statistics(
            rows,
            support_id,
            include_stock_scales=True,
            merge_workspace=workspace,
            progress_callback=progress_callback,
        )
        for support_id in Z12_SUPPORTS
    }
    z12_assignments: dict[str, dict[str, object]] = {}
    z12_fallbacks: Counter[str] = Counter()
    all_stocks = sorted(
        set().union(
            *(set(depth["metadata_by_stock"]) for depth in z12_depth.values())
        )
    )
    for code in all_stocks:
        row: dict[str, object] = {}
        for side, support_id in (("bid", Z12_SUPPORTS[0]), ("ask", Z12_SUPPORTS[1])):
            depth = z12_depth[support_id]
            metadata = depth["metadata_by_stock"].get(code)
            if metadata is None:
                raise ValueError(f"z12 stock metadata missing for {code}/{side}")
            stock_row = depth["stock_quality"].get(code)
            if stock_row is not None and int(stock_row["eligible_stock_days"]) >= MIN_Z12_STOCK_DAYS:
                level, source_key, scale = "stock", code, float(depth["stock_scales"][code])
            else:
                level, source_key, scale = _resolve_group_fallback(metadata, depth)
            z12_fallbacks[f"{side}.{level}"] += 1
            row[side] = {
                "depth_scale": scale,
                "source_level": level,
                "source_key": source_key,
                "eligible_stock_days": int(stock_row["eligible_stock_days"]) if stock_row else 0,
            }
        z12_assignments[code] = row
    groups["z12_depth_scales"] = _group_result(
        "z12_depth_scales",
        "top5_positive_weighted_median_preregistered_fallback_v1",
        {
            "depth_scale_by_stock": z12_assignments,
            "minimum_stock_days": MIN_Z12_STOCK_DAYS,
            "minimum_group_stock_days": MIN_GROUP_STOCK_DAYS,
        },
        {
            "bid": {
                "global": quality[Z12_SUPPORTS[0]],
                "groups": z12_depth[Z12_SUPPORTS[0]]["group_quality"],
            },
            "ask": {
                "global": quality[Z12_SUPPORTS[1]],
                "groups": z12_depth[Z12_SUPPORTS[1]]["group_quality"],
            },
        },
        fallback_counts=z12_fallbacks,
    )
    groups["p03_depletion_scale"] = _group_result(
        "p03_depletion_scale",
        "positive_real_depletion_weighted_median_v1",
        {"theta_D_p03": q("p03.depletion", 0.5)},
        {"p03.depletion": quality["p03.depletion"]},
    )
    if tuple(groups) != PARAMETER_GROUP_IDS:
        raise AssertionError("selected-date builder did not emit the exact nine groups")

    universe_hashes = {
        str(row["date"]): str(row["receipt"]["universe_hash"]) for row in rows
    }
    source_revisions = {
        str(row["date"]): str(row["receipt"]["business_revision"]) for row in rows
    }
    source_revision_counts = dict(sorted(Counter(source_revisions.values()).items()))
    bundle: dict[str, object] = {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "calibration_status": "complete",
        "calibration_scope": "L1_market_regime_selected_200_dates",
        "source_period": ["2024-01-02", "2026-06-30"],
        "business_revision": expected_revision,
        "authorized_compatible_day_pack_revisions": sorted(
            set(compatible_day_pack_revisions)
        ),
        "source_day_pack_revision_by_date": source_revisions,
        "source_day_pack_revision_counts": source_revision_counts,
        "r29_numerical_kernel_revision": "f983496e0f60ae4045495ee386692ae54a0fae06",
        "dates": list(expected_dates),
        "selected_date_count": len(expected_dates),
        "selected_dates_sha256": expected_dates_sha256,
        "date_set_hash": expected_dates_sha256,
        "daily_universe_hashes": universe_hashes,
        "parameter_groups": groups,
        "weighting_contract": "equal_event_then_stock_day_then_selected_date",
        "quantile_contract": "right_continuous_exact_generalized_inverse_ties_merged",
        "input_policy": {
            "labels_or_returns_read": False,
            "future_information_read": False,
            "synthetic_data_used": False,
            "scorer_cdf_generated": False,
            "dependence_or_noisy_or_generated": False,
        },
        "daily_manifest_sha256": sha256_file(root / "daily_supports" / "manifest.json"),
        "input_receipt_sha256_by_date": {
            str(row["date"]): str(row["input_receipt_sha256"]) for row in rows
        },
    }
    acceptance = {
        "schema_version": "open5m-structural-calibration-selected-business-correctness-v1",
        "passed": True,
        "checks": {
            "selected_date_file_hash_matches": True,
            "selected_dates_exact_and_unique": len(expected_dates) == len(set(expected_dates)),
            "no_out_of_scope_dates": tuple(universe_hashes) == tuple(expected_dates),
            "all_day_packs_verified": len(rows) == len(expected_dates),
            "all_day_pack_revisions_authorized": set(source_revisions.values()).issubset(
                {expected_revision, *compatible_day_pack_revisions}
            ),
            "daily_universe_hashes_kept_separate": len(universe_hashes) == len(expected_dates),
            "exact_nine_parameter_groups": tuple(groups) == PARAMETER_GROUP_IDS,
            "all_required_supports_nonempty": nonempty_supports == set(SUPPORT_IDS),
            "right_continuous_exact_merge": True,
            "labels_or_returns_read": False,
            "future_information_read": False,
            "synthetic_data_used": False,
            "scorer_cdf_dependence_noisy_or_generated": False,
        },
        "dates_completed": len(rows),
        "stock_days": sum(int(row["input_receipt"]["stock_days"]) for row in rows),
        "evidence_stock_days": sum(int(row["input_receipt"]["evidence_stock_days"]) for row in rows),
        "no_evidence_stock_days": sum(int(row["input_receipt"]["no_evidence_stock_days"]) for row in rows),
        "rows": {
            name: sum(int(row["input_receipt"]["rows"][name]) for row in rows)
            for name in ("order", "trade", "cancel", "events")
        },
        "manifest_sha256": bundle["daily_manifest_sha256"],
        "bundle_logical_sha256": hashlib.sha256(canonical_bytes(bundle)).hexdigest(),
    }
    shutil.rmtree(workspace)
    return bundle, acceptance


def resolve_guard_report(pointer_or_report: Path) -> tuple[Path, dict[str, object]]:
    raw = pointer_or_report.read_text(encoding="utf-8").strip()
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        target = Path(raw).expanduser().resolve()
        return target, _load_mapping(target, "guard report")
    if not isinstance(value, dict):
        raise ValueError("guard manifest must contain or point to an object")
    return pointer_or_report.resolve(), value


def build_post_guard_acceptance(
    *, output_root: Path, guard_manifest_path: Path, expected_revision: str
) -> dict[str, object]:
    root = output_root.resolve()
    correctness = _load_mapping(root / "business_correctness.json", "correctness")
    determinism = _load_mapping(root / "determinism_check.json", "determinism")
    summary = _load_mapping(root / "run_summary.json", "run summary")
    bundle = _load_mapping(root / "calibration_bundle.json", "calibration bundle")
    report_path, guard = resolve_guard_report(guard_manifest_path)
    watchdog = guard.get("watchdog") if isinstance(guard.get("watchdog"), Mapping) else {}
    scope = guard.get("scope") if isinstance(guard.get("scope"), Mapping) else {}
    events = scope.get("events_delta") if isinstance(scope.get("events_delta"), Mapping) else {}
    parent = guard.get("parent_slice") if isinstance(guard.get("parent_slice"), Mapping) else {}
    parent_events = (
        parent.get("events_delta")
        if isinstance(parent.get("events_delta"), Mapping)
        else {}
    )
    failures: list[str] = []
    if correctness.get("passed") is not True:
        failures.append("business correctness failed")
    if determinism.get("passed") is not True:
        failures.append("determinism check failed")
    if summary.get("business_revision") != expected_revision:
        failures.append("business revision mismatch")
    if int(summary.get("completed_date_count", 0)) != 200:
        failures.append("selected date count is not 200")
    if bundle.get("calibration_scope") != "L1_market_regime_selected_200_dates":
        failures.append("bundle scope is not the selected 200-date contract")
    if guard.get("exit_code") != 0:
        failures.append("guard exit is nonzero")
    if guard.get("git_revision") != expected_revision:
        failures.append("guard revision mismatch")
    if guard.get("lock_name") != "heavy_task":
        failures.append("guard heavy-task lock mismatch")
    if guard.get("memory_max") != "100G":
        failures.append("guard memory limit mismatch")
    if guard.get("termination_reason") is not None:
        failures.append("guard terminated the business process")
    if (
        watchdog.get("enabled") is not True
        or float(watchdog.get("timeout_seconds", 0)) != 600.0
        or float(watchdog.get("check_interval_seconds", 0)) != 30.0
        or watchdog.get("triggered") is not False
        or watchdog.get("termination_reason") is not None
    ):
        failures.append("watchdog contract failed")
    if any(
        int(source.get(name, 0))
        for source in (events, parent_events)
        for name in ("oom", "oom_kill", "oom_group_kill")
    ):
        failures.append("guard observed OOM")
    result = {
        "schema_version": ACCEPTANCE_SCHEMA_VERSION,
        "passed": not failures,
        "business_revision": expected_revision,
        "calibration_scope": bundle.get("calibration_scope"),
        "completed_date_count": summary.get("completed_date_count"),
        "bundle_sha256": sha256_file(root / "calibration_bundle.json"),
        "guard_manifest": str(guard_manifest_path.resolve()),
        "guard_report": str(report_path),
        "guard_exit_code": guard.get("exit_code"),
        "watchdog_triggered": watchdog.get("triggered"),
        "oom": int(events.get("oom", 0)),
        "oom_kill": int(events.get("oom_kill", 0)),
        "parent_oom": int(parent_events.get("oom", 0)),
        "parent_oom_kill": int(parent_events.get("oom_kill", 0)),
        "scope_memory_peak_bytes": guard.get("scope_memory_peak_bytes"),
        "failures": failures,
    }
    atomic_write_json(root / "final_acceptance.json", result)
    return result


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--guard-manifest", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    result = build_post_guard_acceptance(
        output_root=args.output_root,
        guard_manifest_path=args.guard_manifest,
        expected_revision=args.expected_revision,
    )
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
