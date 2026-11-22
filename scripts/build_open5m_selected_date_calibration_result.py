#!/usr/bin/env python3
"""Build and verify the selected-date Open5m structural calibration bundle."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
import math
import os
import re
from pathlib import Path
import sys
from typing import Iterable, Mapping, Sequence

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
from algobench.formal_calibration_scope import calibration_scope, validate_date_inventory  # noqa: E402


BUNDLE_SCHEMA_VERSION = "open5m-structural-calibration-selected-date-bundle-v1"
ACCEPTANCE_SCHEMA_VERSION = "open5m-structural-calibration-selected-date-acceptance-v1"
MIN_Z12_STOCK_DAYS = 20
MIN_GROUP_STOCK_DAYS = 50
F85_SUPPORT = "f85.two_sided_best_depth"
Z12_SUPPORTS = ("z12.bid_top5_depth", "z12.ask_top5_depth")
R19_REUSED_SUPPORTS = frozenset((*Z12_SUPPORTS, "lambda_RV.v32"))


def canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def sha256_file(path: Path) -> str:
    return day_runner._sha256_file(path)


def _load_mapping(path: Path, label: str) -> dict[str, object]:
    try:
        from algobench.artifact_io import ObjectPublication
        publication = ObjectPublication.for_path(path)
        value = publication.read_json(path) if publication is not None else json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read {label}: {path}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def _mapping_exists(path: Path) -> bool:
    from algobench.artifact_io import ObjectPublication
    publication = ObjectPublication.for_path(path)
    return publication.read_json(path, optional=True) is not None if publication is not None else path.exists()


def _inside(root: Path, path: Path) -> Path:
    resolved_root = root.resolve()
    resolved = path.resolve()
    if resolved_root == resolved or resolved_root not in resolved.parents:
        raise ValueError(f"artifact path escapes its run root: {resolved}")
    return resolved


def _selected_runs(path: Path, support_id: str, *, kinds: Iterable[str]):
    from algobench.formal_f40_stages import _archive_reader
    with _archive_reader(path) as handle:
        return _selected_runs_mapped(Path(handle.name), support_id, kinds=kinds)


def _selected_runs_mapped(
    path: Path,
    support_id: str | Sequence[str],
    *,
    kinds: Iterable[str],
) -> tuple[dict[str, object], list[tuple]]:
    accepted_kinds = frozenset(kinds)
    names = frozenset((support_id,)) if isinstance(support_id, str) else frozenset(support_id)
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
        result: list[tuple] = []
        selected_batches: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        for descriptor in descriptors:
            offset = int(descriptor["offset"])
            length = int(descriptor["length"])
            batch_index = int(descriptor["batch_index"])
            if not 0 <= batch_index < reader.num_record_batches or length < 0:
                raise ValueError("day pack support offsets are invalid")
            if (
                str(descriptor["name"]) not in names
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
            entry = (str(descriptor["kind"]), str(descriptor["group"]), run)
            result.append(entry if isinstance(support_id, str) else (str(descriptor["name"]), *entry))
    return pack, result


def _freeze_metadata(pack):
    fields = ("kernel_source", "registered_source_gap_strict_validations", "calibration_lineage",
              "active_parameter_groups", "evidence_stock_day_count", "stock_day_count",
              "no_evidence_codes", "reused_supports")
    return {key: pack[key] for key in fields if key in pack}


def validate_daily_manifest(
    output_root: Path,
    *,
    expected_dates: Sequence[str],
    expected_revision: str,
    expected_dates_sha256: str,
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
    rows: list[dict[str, object]] = []
    seen: set[str] = set()
    for expected_date, raw_row in zip(expected_dates, files, strict=True):
        if not isinstance(raw_row, Mapping) or raw_row.get("date") != expected_date:
            raise ValueError("daily manifest order or date is invalid")
        if expected_date in seen:
            raise ValueError("daily manifest contains a duplicate date")
        seen.add(expected_date)
        artifact_root = root
        if raw_row.get("immutable_source_root"):
            if raw_row["immutable_source_root"] != manifest.get("immutable_source_root"):
                raise ValueError("immutable daily source differs from the manifest")
            artifact_root = Path(raw_row["immutable_source_root"]).resolve() / "daily_supports" / f"date={expected_date}"
        pack_path = _inside(artifact_root, Path(str(raw_row.get("path", ""))))
        receipt_path = _inside(artifact_root, Path(str(raw_row.get("receipt_path", ""))))
        input_receipt_path = _inside(
            artifact_root, Path(str(raw_row.get("input_receipt_path", "")))
        )
        for path in (pack_path, receipt_path, input_receipt_path):
            if day_runner._object_publication_for(path) is None and not path.is_file():
                raise ValueError(f"selected-date artifact is missing: {path}")
        if sha256_file(receipt_path) != raw_row.get("receipt_sha256"):
            raise ValueError(f"day receipt hash mismatch: {expected_date}")
        if sha256_file(input_receipt_path) != raw_row.get("input_receipt_sha256"):
            raise ValueError(f"input receipt hash mismatch: {expected_date}")
        receipt = _load_mapping(receipt_path, "day receipt")
        input_receipt = _load_mapping(input_receipt_path, "input receipt")
        if receipt.get("pack_sha256") != raw_row.get("sha256"):
            raise ValueError(f"day pack hash mismatch: {expected_date}")
        identity = {
            field: receipt[field] for field in day_runner.RESUME_IDENTITY_FIELDS
        }
        if identity["business_revision"] != expected_revision and (raw_row.get("source_business_revision") != identity["business_revision"] or raw_row.get("compatible_for_business_revision") != expected_revision):
            raise ValueError(f"day pack revision mismatch: {expected_date}")
        if receipt.get("selected_dates_sha256") != expected_dates_sha256:
            raise ValueError(f"day pack selected-date identity mismatch: {expected_date}")
        if receipt.get("input_receipt_sha256") != raw_row.get("input_receipt_sha256"):
            raise ValueError(f"day pack input receipt identity mismatch: {expected_date}")
        if any(input_receipt.get(key) != value for key, value in identity.items()):
            raise ValueError(f"input receipt identity mismatch: {expected_date}")
        pack = day_runner.load_reusable_day_pack(pack_path, receipt_path, expected_identity=identity,
                                                 materialize=False)
        if pack is None:
            raise ValueError(f"day pack failed receipt and content validation: {expected_date}")
        rows.append(
            {
                **dict(raw_row),
                "pack_path": pack_path,
                "receipt_path_resolved": receipt_path,
                "freeze_metadata": _freeze_metadata(pack),
                "input_receipt": input_receipt,
                "receipt": receipt,
            }
        )
    return manifest, rows


def _global_support(
    rows: Sequence[Mapping[str, object]], support_id: str
) -> tuple[WeightedSupportRun, dict[str, int]]:
    day_runs: list[WeightedSupportRun] = []
    eligible_stock_days = 0
    eligible_observations = 0
    missing_stock_days = 0
    for row in rows:
        pack, selected = _selected_runs(
            Path(row["pack_path"]), support_id, kinds=("support",)
        )
        if len(selected) != 1:
            raise ValueError(f"day pack does not have one global support: {support_id}")
        run = selected[0][2]
        if run.eligible_observations > 0:
            day_runs.append(run)
        coverage = pack["coverage"][support_id]
        eligible_stock_days += int(coverage["eligible_stock_days"])
        eligible_observations += int(coverage["eligible_observations"])
        missing_stock_days += int(coverage["missing_stock_days"])
    merged = merge_equal_dates(day_runs)
    return merged, {
        "eligible_dates": len(day_runs),
        "missing_dates": len(rows) - len(day_runs),
        "eligible_stock_days": eligible_stock_days,
        "missing_stock_days": missing_stock_days,
        "eligible_observations": eligible_observations,
        "support_count": len(merged.values),
    }


def _global_supports(rows, support_ids, *, max_source_bytes=16 * 1024**3):
    """逐日一次读取所需支持，依原日期顺序归约并逐组释放源数组。"""
    names = tuple(support_ids)
    if not names or len(names) != len(set(names)):
        raise ValueError("global support names must be nonempty and unique")
    day_runs = {name: [] for name in names}
    totals = {name: {key: 0 for key in ("eligible_stock_days", "eligible_observations", "missing_stock_days")}
              for name in names}
    source_bytes = 0
    for row in rows:
        pack, selected = _selected_runs(Path(row["pack_path"]), names, kinds=("support",))
        present = {}
        for name, _, _, run in selected:
            if name in present:
                raise ValueError(f"day pack has duplicate global support: {name}")
            present[name] = run
        if set(present) != set(names):
            raise ValueError("day pack global support inventory differs")
        for name in names:
            run = present[name]
            if run.eligible_observations > 0:
                source_bytes += run.values.nbytes + run.weights.nbytes
                if source_bytes > max_source_bytes:
                    raise ValueError("global support source arrays exceed the 16 GiB admission budget")
                day_runs[name].append(run)
            for key in totals[name]:
                totals[name][key] += int(pack["coverage"][name][key])
        del pack, selected, present, run
    for name in names:
        runs = day_runs.pop(name)
        merged = merge_equal_dates(runs)
        coverage = {**totals[name], "eligible_dates": len(runs),
                    "missing_dates": len(rows) - len(runs), "support_count": len(merged.values)}
        del runs
        yield name, merged, coverage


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
) -> dict[str, object]:
    stock_runs: dict[str, list[WeightedSupportRun]] = defaultdict(list)
    metadata_by_stock: dict[str, dict[str, object]] = {}
    metadata_history: dict[str, list[dict[str, object]]] = defaultdict(list)
    metadata_by_group: dict[str, dict[str, object]] = {}
    group_day_runs: dict[str, dict[str, list[WeightedSupportRun]]] = {
        level: defaultdict(list)
        for level in (
            "exchange_board_liquidity",
            "exchange_board",
            "exchange",
            "global",
        )
    }
    group_stock_days: Counter[tuple[str, str]] = Counter()
    for row in rows:
        pack, selected = _selected_runs(
            Path(row["pack_path"]), support_id, kinds=("stock",)
        )
        stock_metadata = pack.get("stock_metadata")
        if not isinstance(stock_metadata, Mapping):
            raise ValueError("day pack stock metadata is missing")
        for code, metadata in stock_metadata.items():
            if not isinstance(metadata, Mapping):
                raise ValueError("day pack stock metadata entry is invalid")
            normalized = {key: str(metadata[key]) for key in ("exchange", "board", "liquidity")}
            code = str(code)
            if metadata_by_stock.get(code) != normalized:
                metadata_history[code].append({"date": str(row.get("date", "")), **normalized})
            metadata_by_stock[code] = normalized
            metadata_by_group[_group_keys(normalized)["exchange_board_liquidity"]] = normalized
        by_level: dict[str, dict[str, list[WeightedSupportRun]]] = {
            level: defaultdict(list) for level in group_day_runs
        }
        seen_codes: set[str] = set()
        for _, code, run in selected:
            if code in seen_codes:
                raise ValueError(f"duplicate stock support within day: {support_id}/{code}")
            seen_codes.add(code)
            metadata = stock_metadata.get(code)
            if not isinstance(metadata, Mapping):
                raise ValueError(f"stock support has no grouping metadata: {code}")
            if include_stock_scales:
                stock_runs[code].append(run)
            for level, key in _group_keys(metadata).items():
                by_level[level][key].append(run)
                group_stock_days[(level, key)] += 1
        day_reductions: dict[tuple[int, ...], WeightedSupportRun] = {}
        for level, groups in by_level.items():
            for key, runs in groups.items():
                membership = tuple(id(run) for run in runs)
                if membership not in day_reductions:
                    day_reductions[membership] = merge_equal_stock_days(runs)
                group_day_runs[level][key].append(day_reductions[membership])
        del day_reductions, by_level, selected
        groups, runs, run = {}, [], None

    stock_scales: dict[str, float] = {}
    stock_quality: dict[str, dict[str, object]] = {}
    for code in sorted(stock_runs):
        runs = stock_runs.pop(code)
        merged = merge_equal_dates(runs)
        stock_scales[code] = _quantile(merged, 0.5)
        stock_quality[code] = {
            "eligible_stock_days": len(runs),
            "eligible_observations": merged.eligible_observations,
            "support_count": len(merged.values),
            "merged_support_sha256": day_runner._support_array_sha256(
                merged.values, merged.weights
            ),
        }
        del runs, merged

    group_scales: dict[str, dict[str, float]] = {}
    group_quality: dict[str, dict[str, dict[str, object]]] = {}
    group_reductions: dict[tuple[int, ...], tuple[float, dict[str, object]]] = {}
    for level, groups in group_day_runs.items():
        group_scales[level] = {}
        group_quality[level] = {}
        for key in sorted(groups):
            runs = groups.pop(key)
            membership = tuple(id(run) for run in runs)
            if membership not in group_reductions:
                merged = merge_equal_dates(runs)
                group_reductions[membership] = (_quantile(merged, 0.5), {
                    "eligible_dates": len(runs),
                    "eligible_observations": merged.eligible_observations,
                    "support_count": len(merged.values),
                    "merged_support_sha256": day_runner._support_array_sha256(
                        merged.values, merged.weights
                    ),
                })
                del merged
            scale, quality = group_reductions[membership]
            group_scales[level][key] = scale
            group_quality[level][key] = {
                **quality,
                "eligible_stock_days": group_stock_days[(level, key)],
            }
            del runs
    return {
        "stock_scales": stock_scales,
        "stock_quality": stock_quality,
        "group_scales": group_scales,
        "group_quality": group_quality,
        "metadata_by_stock": metadata_by_stock,
        "metadata_by_group": metadata_by_group,
        "metadata_history": {code: history for code, history in metadata_history.items() if len(history) > 1},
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
        if level == "exchange_board_liquidity" and str(metadata.get("liquidity", "global")) in {"", "global", "unknown"}:
            continue
        key = keys[level]
        row = quality.get(level, {}).get(key)
        minimum = 1 if level == "global" else MIN_GROUP_STOCK_DAYS
        if row is not None and int(row["eligible_stock_days"]) >= minimum:
            return level, key, float(scales[level][key])
    raise ValueError("depth fallback reached global without positive stock-days")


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


def _reused_r19_groups(path: Path) -> tuple[dict[str, object], dict[str, object]]:
    from algobench.formal_structural_binding import validate_runtime_parameters
    from algobench.formal_runtime_v2 import REESTIMATED_GROUPS
    from build_open5m_runtime_parameters_v2 import R19_CONTENT_SHA256

    runtime = _load_mapping(path, "R19 runtime")
    validate_runtime_parameters(runtime)
    if runtime["bundle_content_sha256"] != R19_CONTENT_SHA256:
        raise ValueError("R19 runtime differs from the authorized source")
    structural = runtime["structural_calibration"]
    groups = {name: deepcopy(structural["parameter_groups"][name])
              for name in PARAMETER_GROUP_IDS if name not in REESTIMATED_GROUPS}
    source = {"path": str(path.resolve()), "sha256": sha256_file(path),
              "content_sha256": runtime["bundle_content_sha256"],
              "dates": structural["dates"], "dates_sha256": structural["selected_dates_sha256"],
              "group_ids": list(groups)}
    return groups, source


def build_selected_date_bundle(
    *,
    output_root: Path,
    expected_dates: Sequence[str],
    expected_revision: str,
    expected_dates_sha256: str,
    benchmark_only: bool = False,
    r19_runtime: Path | None = None,
    active_groups: Sequence[str] | None = None,
    structural_only: bool = False,
    bounded_kernel=None,
    fixed_stage_sources=None,
    compatibility_declaration=None,
    target_calculation_contract_hash=None,
) -> tuple[dict[str, object], dict[str, object]]:
    from algobench.formal_calibration_scope import validated_parameter_groups, PARAMETER_SUPPORTS, CORRECTED344_GROUPS, FULL_DATES_SHA256, T1_STRUCTURAL_GROUPS
    group_ids = validated_parameter_groups(active_groups)
    support_ids = tuple(name for name in SUPPORT_IDS if any(name in PARAMETER_SUPPORTS[group] for group in group_ids))
    t1_only = active_groups is not None and group_ids == T1_STRUCTURAL_GROUPS
    corrected = active_groups is not None and group_ids in (CORRECTED344_GROUPS, T1_STRUCTURAL_GROUPS)
    if t1_only and not structural_only:
        raise ValueError("T1 two-group bundles require the explicit structural-only freeze")
    if structural_only:
        if not corrected:
            raise ValueError('core structural freeze requires corrected 344 provenance')
        support_ids = tuple(name for name in support_ids if not name.startswith(('f40.', 'lambda40.')))
    if fixed_stage_sources is not None and (bounded_kernel is None or len(expected_dates) != 1):
        raise ValueError("fixed-stage measurement requires a single-day estimate")
    if bounded_kernel is not None:
        from algobench.formal_runtime_corrected344 import validate_trial_cohort
        if group_ids != CORRECTED344_GROUPS or benchmark_only or structural_only or not corrected:
            raise ValueError("bounded structural calibration requires all eight groups and four F40 stages")
        validate_trial_cohort(bounded_kernel, expected_dates, expected_dates_sha256)
    expected_scope = None
    if corrected:
        from algobench.formal_corrected344_manifest import load_corrected344_manifest, CURRENT_METHOD_SCOPE
        scope = load_corrected344_manifest(CURRENT_METHOD_SCOPE) if t1_only else load_corrected344_manifest()
        expected_scope = {key: scope[key] for key in ("content_sha256", "feature_manifest_sha256", "dependency_inventory_sha256")}
        if r19_runtime is not None:
            raise ValueError("corrected 344 active groups cannot reuse R19")
        if bounded_kernel is None and not benchmark_only and (len(expected_dates) != 601 or expected_dates_sha256 != FULL_DATES_SHA256):
            raise ValueError("corrected 344 requires all active groups over the exact 601 dates")
    root = output_root.resolve()
    reused_groups, reused_source = {}, None
    if r19_runtime is not None:
        if not benchmark_only:
            from algobench.formal_calibration_scope import FULL_DATES_SHA256
            if len(expected_dates) != 601 or expected_dates_sha256 != FULL_DATES_SHA256:
                raise ValueError("R19 group reuse requires the full 601-date inventory")
        reused_groups, reused_source = _reused_r19_groups(r19_runtime)
    if benchmark_only:
        if len(expected_dates) != 1 or expected_dates_sha256 != "single_day_benchmark_not_formal_200_date_calibration":
            raise ValueError("benchmark bundle requires one explicitly non-formal date")
        manifest = _load_mapping(root / "daily_supports/manifest.json", "benchmark manifest")
        if manifest.get("dates") != list(expected_dates) or len(manifest.get("files", [])) != 1:
            raise ValueError("benchmark date inventory mismatch")
        row = manifest["files"][0]
        pack_path, receipt_path = _inside(root, Path(row["path"])), _inside(root, Path(row["receipt_path"]))
        receipt = _load_mapping(receipt_path, "benchmark receipt")
        identity = {key: receipt[key] for key in day_runner.RESUME_IDENTITY_FIELDS}
        if identity["business_revision"] != expected_revision or sha256_file(pack_path) != row["sha256"]:
            raise ValueError("benchmark revision or pack hash mismatch")
        pack = day_runner.load_reusable_day_pack(pack_path, receipt_path, expected_identity=identity, materialize=False)
        if pack is None:
            raise ValueError("benchmark pack verification failed")
        summary_path = root / "run_summary.json"
        summary = _load_mapping(summary_path, "benchmark summary")
        if summary.get("business_revision") != expected_revision or _load_mapping(root / "business_correctness.json", "benchmark correctness").get("passed") is not True:
            raise ValueError("benchmark source correctness failed")
        rows = [{**row, "pack_path": pack_path, "receipt": receipt, "input_receipt": summary,
            "freeze_metadata": _freeze_metadata(pack),
            "input_receipt_sha256": sha256_file(summary_path)}]
    else:
        manifest, rows = validate_daily_manifest(root, expected_dates=expected_dates,
            expected_revision=expected_revision, expected_dates_sha256=expected_dates_sha256)
    from algobench.formal_structural_calibration import F40_STAGED_SUPPORT_IDS
    staged_path = root / "f40_stages.json"
    staged = None
    stage_hash = None
    if _mapping_exists(staged_path):
        from algobench.formal_f40_stages import STAGE_SCHEMA
        staged = _load_mapping(staged_path, "F40 staged calibration")
        stage_hash = staged.pop("content_sha256", None)
        if stage_hash != hashlib.sha256(canonical_bytes(staged)).hexdigest():
            raise ValueError("F40 staged calibration content hash mismatch")
        if staged.get("schema_version") != STAGE_SCHEMA or staged.get("business_revision") != expected_revision or staged.get("dates") != list(expected_dates) or staged.get("selected_dates_sha256") != expected_dates_sha256:
            raise ValueError("F40 staged calibration identity mismatch")
        rounds = staged.get("rounds", [])
        if len(rounds) != 1 or rounds[0]["round"] != 1 or staged["theta40_L"] != rounds[0]["theta40_L_output"]:
            raise ValueError("F40 requires one completed matching and path calibration")
        if [row["stage"] for row in staged["stages"]] != ["episode", "anchor", "cost", "match_1"]:
            raise ValueError("F40 dependency stages are incomplete")
        for row in staged["stages"]:
            if set(row["daily_receipt_hashes"]) != set(expected_dates) or not all(math.isfinite(v) and v > 0 for v in row["quantiles"].values()):
                raise ValueError("F40 stage support or date coverage is incomplete")
        sources_by_date = {row["date"]: Path(row.get("receipt_path_resolved", row["receipt_path"])).parent for row in rows}
        for day in expected_dates:
            if staged["source_manifest_sha256_by_date"][day] != sha256_file(sources_by_date[day] / "f40_sources.json"):
                raise ValueError("F40 source binding differs from the staged result")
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
    estimated_supports = [name for name in support_ids
        if not (reused_source is not None and name in R19_REUSED_SUPPORTS)
        and not (staged is not None and name in F40_STAGED_SUPPORT_IDS)]
    combined_supports = iter(_global_supports(rows, estimated_supports)) if reused_source is not None else None
    for support_id in support_ids:
        if reused_source is not None and support_id in R19_REUSED_SUPPORTS:
            continue
        if staged is not None and support_id in F40_STAGED_SUPPORT_IDS:
            nonempty_supports.add(support_id)
            continue
        if combined_supports is None:
            run, coverage[support_id] = _global_support(rows, support_id)
        else:
            name, run, coverage[support_id] = next(combined_supports)
            if name != support_id:
                raise AssertionError("global support order differs")
        if run.eligible_observations == 0:
            raise ValueError(f"required selected-date support is empty: {support_id}")
        nonempty_supports.add(support_id)
        quality[support_id] = _support_quality(run, coverage[support_id])
        probabilities = quantile_probabilities.get(support_id)
        if probabilities:
            quantiles[support_id] = right_continuous_quantiles([run], probabilities)
        del run

    q = lambda name, p: quantiles[name][p]
    groups: dict[str, dict[str, object]] = {}
    if "f16_priority_scales" in group_ids:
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
    if staged is None and not structural_only:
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
            "positive_weighted_p99_p999_provisional_path_v1",
            {
                "episode_wall_seconds": q("f40.episode_gap_seconds", 0.99),
                "episode_event_gate": int(math.ceil(q("f40.episode_gap_events", 0.99))),
                "search_wall_seconds": q("f40.search_gap_seconds", 0.999),
                "search_event_gate": int(math.ceil(q("f40.search_gap_events", 0.999))),
                "price_upper_ticks": int(math.ceil(q("f40.price_distance_ticks", 0.999))),
                "theta40_L": q("f40.path_transitions", 0.5),
                "provisional_theta40_L": 1.0 / math.log(2.0),
                "merge_rounds": 0,
            },
            {name: quality[name] for name in gate_names},
        )
    for group_id, support_id, method_id, value_name in (
        ("lambda40", "lambda40.best_W", "candidate_episode_positive_weighted_p05_v1", "lambda40"),
        ("lambda42", "lambda42.best_R", "combined_own_opp_positive_weighted_p05_v1", "lambda42"),
    ):
        if group_id not in group_ids or ((staged is not None or structural_only) and group_id == "lambda40"):
            continue
        groups[group_id] = _group_result(
            group_id,
            method_id,
            {
                value_name: q(support_id, 0.05),
                "telemetry_quantiles": {"p01": q(support_id, 0.01), "p10": q(support_id, 0.1)},
            },
            {support_id: quality[support_id]},
        )

    if reused_source is not None:
        groups.update(reused_groups)
    if "f85_depth_scale" in group_ids:
        f85 = _depth_statistics(rows, F85_SUPPORT, include_stock_scales=False)
        f85_assignments: dict[str, dict[str, object]] = {}
        f85_fallbacks: Counter[str] = Counter()
        representative = f85["metadata_by_group"]
        full_groups = sorted(representative)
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
                "group_depth_scales": f85["group_scales"],
                "stock_metadata": f85["metadata_by_stock"],
                "minimum_group_stock_days": MIN_GROUP_STOCK_DAYS,
            },
            {
                "global": quality[F85_SUPPORT],
                "groups": f85["group_quality"],
            },
            fallback_counts=f85_fallbacks,
        )
        if f85["metadata_history"]:
            groups["f85_depth_scale"]["values"]["stock_metadata_history"] = f85["metadata_history"]
    if reused_source is None and "lambda_RV" in group_ids:
        groups["lambda_RV"] = _group_result(
            "lambda_RV",
            "spread_normalized_contiguous_32s_positive_weighted_p10_v1",
            {"lambda_RV": q("lambda_RV.v32", 0.1)},
            {"lambda_RV.v32": quality["lambda_RV.v32"]},
        )

    if reused_source is None and "z12_depth_scales" in group_ids:
        z12_depth = {
            support_id: _depth_statistics(rows, support_id, include_stock_scales=True)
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
                "group_depth_scales": {"bid": z12_depth[Z12_SUPPORTS[0]]["group_scales"], "ask": z12_depth[Z12_SUPPORTS[1]]["group_scales"]},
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
    if "p03_depletion_scale" in group_ids:
        groups["p03_depletion_scale"] = _group_result(
            "p03_depletion_scale",
            "positive_real_depletion_weighted_median_v1",
            {"theta_D_p03": q("p03.depletion", 0.5)},
            {"p03.depletion": quality["p03.depletion"]},
        )

    if staged is not None:
        p = staged["parameters"]
        groups["f40_matching_gates"] = _group_result(
            "f40_matching_gates", "positive_weighted_p99_p999_single_match_path_v2",
            {"episode_wall_seconds": p["f40_episode_wall_seconds"], "episode_event_gate": p["f40_episode_event_gap"],
             "search_wall_seconds": p["f40_search_wall_seconds"], "search_event_gate": p["f40_search_event_gap"],
             "price_upper_ticks": p["f40_price_upper_ticks"], "theta40_L": staged["theta40_L"], "merge_rounds": 1},
            {"stages": staged["stages"], "rounds": staged["rounds"]})
        groups["f40_matching_gates"]["stage_evidence"] = str(staged_path)
        groups["lambda40"] = _group_result("lambda40", "candidate_episode_positive_weighted_p05_v1",
            {"lambda40": p["lambda40"]}, {"stages": [row for row in staged["stages"] if row["stage"] == "cost"]})
    groups = {name: groups[name] for name in group_ids if name in groups}
    if structural_only:
        groups = {name: group for name, group in groups.items() if name not in ('f40_matching_gates', 'lambda40')}
    elif tuple(groups) != group_ids:
        raise ValueError('required structural parameter groups are incomplete')

    from algobench.formal_parameter_contracts import PARAMETER_CONTRACTS, PARAMETER_EXECUTION_CONTRACT
    kernel_sources = []
    reused_supports = {}
    replay_receipts = {}
    scope_identity = None
    strict_source_validations = []
    for row in rows:
        metadata = row["freeze_metadata"]
        kernel_sources.append(metadata.get("kernel_source"))
        strict_source_validations.extend(metadata.get('registered_source_gap_strict_validations', []))
        if corrected:
            from algobench.replay_options import ReplayOptions
            from algobench.formal_calibration_lineage import scientific_code_identity, validate_date_replay_lineage
            lineage = metadata.get("calibration_lineage", {})
            replay_options = ReplayOptions(lineage.get('replay_options', {}).get('version'), True)
            from algobench.formal_calibration_source_gaps import bundle_source_registry
            registry = bundle_source_registry(lineage)
            transition = {}
            current_science = scientific_code_identity()['content_sha256']
            if lineage.get('scientific_code_sha256') != current_science:
                from algobench.formal_calibration_compatibility import structural_compatibility
                transition = structural_compatibility(compatibility_declaration, row['receipt'],
                    target_scientific_code_sha256=current_science,
                    target_calculation_contract_hash=target_calculation_contract_hash,
                    feature_scope_identity=expected_scope, target_replay_options=replay_options.metadata())
                if row.get('scientific_compatibility') != transition:
                    raise ValueError('daily manifest structural compatibility differs from its declaration')
            validate_date_replay_lineage(lineage, feature_scope_identity=expected_scope,
                scientific_code_sha256=transition.get('source_scientific_code_sha256', current_science),
                replay_options=replay_options, source_gap_registry=registry)
            if (lineage.get("schema_version") != "corrected-344-worker-lineage-v1"
                    or lineage.get("feature_scope_identity") != expected_scope
                    or metadata.get("active_parameter_groups") != list(group_ids)
                    or lineage.get("observed_worker_count") != metadata["evidence_stock_day_count"]
                    or not re.fullmatch(r"[0-9a-f]{64}", lineage.get("worker_lineage_sha256", ""))
                    or not re.fullmatch(r"[0-9a-f]{64}", lineage.get("worker_codes_sha256", ""))
                    or metadata["stock_day_count"] != lineage["worker_count"] + len(metadata["no_evidence_codes"])):
                raise ValueError("corrected 344 daily worker lineage or coverage differs")
            if (lineage.get("replay_options") != replay_options.metadata()
                   or lineage.get("trade_price_source") != "execution-v1"
                   or lineage.get("active_groups") != list(group_ids)
                   or lineage.get("evidence_window") != "[09:30:00,09:35:00)"):
                raise ValueError("corrected 344 requires actual current replay worker receipts")
            scope_identity = expected_scope
            replay_receipts[row["date"]] = dict(pack_sha256=row["sha256"],
                worker_lineage_sha256=lineage["worker_lineage_sha256"],
                evidence_stock_days=lineage["observed_worker_count"], expected_stock_days=metadata["stock_day_count"],
                no_evidence_codes=metadata["no_evidence_codes"], replay_options=replay_options.metadata(),
                resolved_replay_options=lineage["resolved_replay_options"],
                scientific_code_sha256=lineage["scientific_code_sha256"])
            if transition:
                replay_receipts[row['date']].update(
                    target_scientific_code_sha256=current_science,
                    compatibility_declaration_sha256=compatibility_declaration['sha256'],
                    config_hash=row['receipt']['config_hash'],
                    source_calculation_contract_hash=row['receipt']['calculation_contract_hash'],
                    target_calculation_contract_hash=target_calculation_contract_hash)
            for name in ('cutoff_truncation_contract', 'cutoff_truncated_blocks', 'cutoff_unpublished_quantity',
                         'data_source_gap_stock_days', 'data_source_gaps', 'source_gap_registry_sha256'):
                if name in lineage:
                    replay_receipts[row['date']][name] = lineage[name]
        if metadata.get("reused_supports"):
            reused_supports[row["date"]] = metadata["reused_supports"]
    if any(value != kernel_sources[0] for value in kernel_sources):
        raise ValueError("calibration days used different kernel bundles")
    kernel_source = kernel_sources[0]
    universe_hashes = {
        str(row["date"]): str(row["receipt"]["universe_hash"]) for row in rows
    }
    bundle: dict[str, object] = {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "calibration_status": "complete",
        "calibration_scope": "single_day_benchmark" if benchmark_only else calibration_scope(len(expected_dates)),
        "source_period": ["2024-01-02", "2026-06-30"],
        "business_revision": expected_revision,
        "numerical_kernel_revision": expected_revision,
        "f40_staged_content_sha256": stage_hash,
        "factor_bank_parameter_conformance": staged is not None and kernel_source is not None,
        "parameter_contracts": PARAMETER_CONTRACTS,
        "execution_contract": PARAMETER_EXECUTION_CONTRACT,
        "kernel_source": kernel_source,
        "reused_supports_by_date": reused_supports,
        "parameter_validation_scope": "structural_support_and_stage_contracts",
        "dates": list(expected_dates),
        "selected_date_count": len(expected_dates),
        "selected_dates_sha256": expected_dates_sha256,
        "date_set_hash": expected_dates_sha256,
        "daily_universe_hashes": universe_hashes,
        "source_day_pack_revisions": {row["date"]: row["receipt"]["business_revision"] for row in rows},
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
            "daily_universe_hashes_kept_separate": len(universe_hashes) == len(expected_dates),
            ("exact_active_parameter_groups" if corrected else "exact_nine_parameter_groups"): tuple(groups) == (
                tuple(name for name in group_ids if name not in ('f40_matching_gates', 'lambda40')) if structural_only else group_ids),
            "all_required_supports_nonempty": nonempty_supports == (
                set(support_ids) - R19_REUSED_SUPPORTS if reused_source is not None else set(support_ids)),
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
    if reused_source is not None:
        bundle["reused_parameter_groups_source"] = reused_source
        acceptance["checks"]["r19_group_source_verified"] = True
        acceptance["checks"]["r19_groups_preserved_exactly"] = all(
            groups[name] == reused_groups[name] for name in reused_groups)
        acceptance["bundle_logical_sha256"] = hashlib.sha256(canonical_bytes(bundle)).hexdigest()
    if corrected:
        if strict_source_validations:
            bundle['registered_source_gap_strict_validations'] = strict_source_validations
        bundle.update(schema_version="open5m-structural-calibration-corrected-344-bundle-v1",
                      active_parameter_groups=list(groups), feature_scope_identity=scope_identity,
                      parameter_contracts={name: PARAMETER_CONTRACTS[name] for name in groups},
                      replay_options=replay_options.metadata(), daily_replay_receipts=replay_receipts,
                      scientific_code=scientific_code_identity(),
                      evaluation_kind="full_period_observational",
                      group_sources={name: dict(source="corrected_replay_full_period_estimate", dates=list(expected_dates),
                                               dates_sha256=expected_dates_sha256) for name in groups})
        if any(row.get('compatibility_declaration_sha256') for row in replay_receipts.values()):
            from algobench.formal_calibration_compatibility import compatibility_reference
            config_hashes = {row['receipt']['config_hash'] for row in rows}
            if len(config_hashes) != 1:
                raise ValueError('structural compatibility requires one frozen configuration')
            bundle.update(compatibility_declaration=compatibility_reference(compatibility_declaration),
                compatibility_declaration_sha256=compatibility_declaration['sha256'],
                config_hash=config_hashes.pop(), calculation_contract_hash=target_calculation_contract_hash)
        if len({json.dumps(row['replay_options'], sort_keys=True) for row in replay_receipts.values()}) != 1:
            raise ValueError('structural dates used different replay versions')
        if replay_options.cutoff_truncation is not None:
            bundle['cutoff_truncation_contract'] = replay_options.cutoff_truncation
            for name in ('cutoff_truncated_blocks', 'cutoff_unpublished_quantity', 'data_source_gap_stock_days'):
                bundle[name] = sum(row.get(name, 0) for row in replay_receipts.values())
        registries = {row['source_gap_registry_sha256'] for row in replay_receipts.values() if row.get('source_gap_registry_sha256')}
        if len(registries) > 1:
            raise ValueError('structural dates used different source gap registries')
        if registries:
            bundle['source_gap_registry_sha256'] = registries.pop()
        if bounded_kernel is not None:
            from algobench.formal_runtime_corrected344 import (
                BOUNDED_STRUCTURAL_SCHEMA, BOUNDED_EVALUATION, bounded_structural_binding)
            bundle.update(schema_version=BOUNDED_STRUCTURAL_SCHEMA, timing_only=True,
                          evaluation_kind=BOUNDED_EVALUATION, calibration_scope=BOUNDED_EVALUATION,
                          source_period=[expected_dates[0], expected_dates[-1]])
            for source in bundle["group_sources"].values():
                source["source"] = "corrected_replay_interval_estimate"
            if fixed_stage_sources is not None:
                bundle.update(fixed_stage_sources=fixed_stage_sources, fixed_stage_inputs_sha256=staged["fixed_stage_inputs_sha256"])
            bounded_structural_binding(bundle, bounded_kernel)
        if structural_only:
            bundle.update(schema_version='open5m-structural-calibration-corrected-344-core-bundle-v1',
                parameter_validation_scope='six_core_structural_groups_f40_pending')
        if t1_only:
            from algobench.formal_pairing import SPECIAL_LANE_SIMILARITY_CONTRACT
            bundle.update(schema_version='open5m-structural-calibration-t1-bundle-v1',
                parameter_validation_scope='two_t1_structural_groups',
                special_lane_similarity_contract=SPECIAL_LANE_SIMILARITY_CONTRACT)
        acceptance["bundle_logical_sha256"] = hashlib.sha256(canonical_bytes(bundle)).hexdigest()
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
    runtime_path = root / "runtime_parameters.json"
    v2_path = root / "runtime_parameters_v2.json"
    if _mapping_exists(v2_path):
        if _mapping_exists(runtime_path):
            failures.append("multiple runtime parameter deliveries")
        runtime_path = v2_path
    conformance_path = root / "parameter_conformance.json"
    if _mapping_exists(runtime_path) or _mapping_exists(conformance_path):
        from algobench.formal_runtime_v2 import validate_runtime_document as validate_runtime_parameters
        try:
            runtime = _load_mapping(runtime_path, "runtime parameters")
            conformance = _load_mapping(conformance_path, "parameter conformance")
            validate_runtime_parameters(runtime)
            if conformance.get("passed") is not True or conformance.get("runtime_content_sha256") != runtime["bundle_content_sha256"]:
                failures.append("runtime parameter conformance failed")
        except (OSError, ValueError, KeyError):
            failures.append("runtime parameter delivery is incomplete")
    if determinism.get("passed") is not True:
        failures.append("determinism check failed")
    if summary.get("business_revision") != expected_revision:
        failures.append("business revision mismatch")
    count = int(summary.get("completed_date_count", 0))
    if count == 601:
        try:
            validate_date_inventory(count, bundle.get("selected_dates_sha256"))
        except ValueError as exc:
            failures.append(str(exc))
    elif count != 200:
        failures.append("date count is outside the authorized inventories")
    if bundle.get("calibration_scope") != calibration_scope(count):
        failures.append("bundle scope differs from its authorized date inventory")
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
    from calibrate_open5m_f40_stages import _publish_stage_record
    _publish_stage_record(root / "final_acceptance.json", result)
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
