#!/usr/bin/env python3
"""Compare legacy and candidate formal-window outputs without performance gates."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Mapping, Sequence

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.paths import (  # noqa: E402
    formal_label_shard_manifest_path,
    formal_label_shard_path,
    formal_panel_shard_path,
    formal_panel_telemetry_path,
)


COMPARISON_SCHEMA_VERSION = "formal-window-output-comparison-v1"
PANEL_METADATA_COLUMNS = frozenset(
    {
        "factor_window_id",
        "factor_window_token",
        "factor_window_spec_hash",
        "created_at",
    }
)
FUNNEL_KEYS = (
    "factor_status_counts",
    "computed_specification_count",
    "skipped_specification_count",
    "pending_calibration_specification_count",
    "formal_columns",
)
CANDIDATE_KEYS = (
    "pair_candidate_rows",
    "pair_candidate_raw_pair_count",
    "pair_candidate_basic_rejected_count",
    "pair_candidate_overlap_checked_count",
    "pair_candidate_accepted_pair_count",
    "pair_candidate_replacement_order_id_count",
    "pair_candidate_replacement_order_ids_hash",
)
QUERY_KEYS = (
    "provider",
    "database",
    "source_gateway",
    "l2_query_status",
    "l2_queries_per_table",
    "l2_query_count",
    "l2_data_time_upper_bound",
    "l2_table_parallelism",
    "l2_replay_count",
)
PERFORMANCE_KEYS = (
    "timing_seconds",
    "resource_configuration",
    "max_compute_tasks_in_flight_observed",
    "max_busy_workers_observed",
    "stock_day_factor_timing_seconds",
    "stock_day_phase_timing_seconds",
    "scheduler_phase_timing_seconds",
)
STABLE_ARTIFACT_KEYS = frozenset(
    {
        "artifact_schema_version",
        "schema_version",
        "candidate_hash",
        "fingerprint",
        "logical_fingerprint",
        "date",
        "code",
        "row_count",
        "anchor_rows",
        "order_rows",
        "training_rows_before_qty",
        "training_rows_after_qty",
        "dropped_nontraining_rows",
        "return_labels_read",
    }
)


def compare_outputs(
    legacy_root: str | Path,
    candidate_root: str | Path,
    *,
    date: str,
    window_token: str = "win_0930_1030",
) -> dict[str, object]:
    legacy = collect_evidence(legacy_root, date=date, window_token=window_token)
    candidate = collect_evidence(
        candidate_root, date=date, window_token=window_token
    )
    category_names = (
        "panel_values",
        "funnel",
        "candidate_hash",
        "replacement_ids",
        "calibration",
        "placebo",
        "query_identity",
        "path_structure",
        "label_boundary_counts",
    )
    report: dict[str, object] = {
        "schema_version": COMPARISON_SCHEMA_VERSION,
        "date": date,
        "window_token": window_token,
    }
    difference_count = 0
    for name in category_names:
        left = legacy[name]
        right = candidate[name]
        different = int(left != right)
        difference_count += different
        report[name] = {
            "legacy": left,
            "candidate": right,
            "difference_count": different,
        }
    report["correctness_difference_count"] = difference_count
    report["performance_observations"] = {
        "legacy": legacy["performance_observations"],
        "candidate": candidate["performance_observations"],
    }
    return report


def collect_evidence(
    output_root: str | Path,
    *,
    date: str,
    window_token: str,
) -> dict[str, object]:
    root = Path(output_root).expanduser().resolve()
    panel_path = formal_panel_shard_path(root, date, window_token=window_token)
    telemetry_path = formal_panel_telemetry_path(
        root, date, window_token=window_token
    )
    if not panel_path.is_file():
        raise FileNotFoundError(panel_path)
    if not telemetry_path.is_file():
        raise FileNotFoundError(telemetry_path)
    panel = pd.read_parquet(panel_path)
    if panel.duplicated(["code", "date"]).any():
        raise ValueError(f"panel has duplicate code-date keys: {panel_path}")
    telemetry = _json_object(telemetry_path)
    business_columns = tuple(
        column for column in panel.columns if column not in PANEL_METADATA_COLUMNS
    )
    panel_values = _frame_signature(panel.loc[:, business_columns])
    panel_values["business_columns"] = list(business_columns)
    panel_values["duplicate_code_date_keys"] = 0

    calibration = _artifact_evidence(
        root,
        date=date,
        window_token=window_token,
        directory_names=("calibration_pair_sufficient", "derived_day_buckets"),
        kind_tokens=("calibration",),
    )
    placebo = _artifact_evidence(
        root,
        date=date,
        window_token=window_token,
        directory_names=("placebo_sufficient", "derived_day_buckets"),
        kind_tokens=("placebo",),
    )
    label_manifests = _label_manifest_payloads(root, date)
    return {
        "panel_values": panel_values,
        "funnel": _select(telemetry, FUNNEL_KEYS),
        "candidate_hash": {
            **_select(telemetry, CANDIDATE_KEYS),
            "calibration_candidate_hashes": _nested_values(
                calibration, "candidate_hash"
            ),
        },
        "replacement_ids": {
            "ids": telemetry.get("pair_candidate_replacement_order_ids", []),
            "hash": telemetry.get(
                "pair_candidate_replacement_order_ids_hash"
            ),
        },
        "calibration": calibration,
        "placebo": placebo,
        "query_identity": _select(telemetry, QUERY_KEYS),
        "path_structure": _path_structure(
            root,
            date=date,
            window_token=window_token,
            panel_path=panel_path,
            telemetry_path=telemetry_path,
        ),
        "label_boundary_counts": _label_boundary_counts(label_manifests),
        "performance_observations": _select(telemetry, PERFORMANCE_KEYS),
    }


def _frame_signature(frame: pd.DataFrame) -> dict[str, object]:
    columns = list(frame.columns)
    stable = frame.copy()
    sort_columns = [column for column in ("date", "code") if column in stable]
    if sort_columns:
        stable = stable.sort_values(sort_columns, kind="mergesort")
    stable = stable.reset_index(drop=True)
    row_hashes = pd.util.hash_pandas_object(
        stable, index=False, categorize=True
    ).to_numpy(dtype="uint64")
    digest = hashlib.sha256()
    digest.update("\x1f".join(columns).encode("utf-8"))
    digest.update(row_hashes.astype("<u8", copy=False).tobytes())
    return {
        "rows": int(len(stable)),
        "columns": columns,
        "values_hash": digest.hexdigest(),
    }


def _artifact_evidence(
    root: Path,
    *,
    date: str,
    window_token: str,
    directory_names: Sequence[str],
    kind_tokens: Sequence[str],
) -> dict[str, object]:
    rows: list[dict[str, object]] = []
    for directory_name in directory_names:
        base = root / directory_name
        if not base.exists():
            continue
        for path in sorted(base.rglob("manifest.json")):
            relative = path.relative_to(root).as_posix()
            if date not in relative or window_token not in relative:
                continue
            if (
                directory_name != "derived_day_buckets"
                and not any(token in relative for token in kind_tokens)
            ):
                continue
            payload = _json_object(path)
            rows.append(
                {
                    "path": relative,
                    "stable": _stable_artifact_payload(payload),
                }
            )
    return {"manifest_count": len(rows), "manifests": rows}


def _stable_artifact_payload(value: object) -> object:
    if isinstance(value, Mapping):
        return {
            str(key): _stable_artifact_payload(item)
            for key, item in sorted(value.items())
            if key in STABLE_ARTIFACT_KEYS or key in {"components", "metadata"}
        }
    if isinstance(value, list):
        return [_stable_artifact_payload(item) for item in value]
    return value


def _path_structure(
    root: Path,
    *,
    date: str,
    window_token: str,
    panel_path: Path,
    telemetry_path: Path,
) -> dict[str, object]:
    pair_manifests = list((root / "pair_candidates").rglob("manifest.json"))
    calibration_manifests = list(
        (root / "calibration_pair_sufficient").rglob("manifest.json")
    )
    placebo_manifests = list(
        (root / "placebo_sufficient").rglob("manifest.json")
    )
    day_bucket_manifests = list(
        (root / "derived_day_buckets").rglob("manifest.json")
    )
    selected = lambda values: sum(
        date in path.as_posix() and window_token in path.as_posix()
        for path in values
    )
    formal_label_manifest = formal_label_shard_manifest_path(root, date)
    return {
        "panel_relative_path": panel_path.relative_to(root).as_posix(),
        "telemetry_relative_path": telemetry_path.relative_to(root).as_posix(),
        "pair_manifest_count": selected(pair_manifests),
        "calibration_manifest_count": selected(calibration_manifests),
        "placebo_manifest_count": selected(placebo_manifests),
        "day_bucket_manifest_count": selected(day_bucket_manifests),
        "formal_label_shard": formal_label_shard_path(root, date).is_file(),
        "formal_label_manifest": formal_label_manifest.is_file(),
        "intraday_label_manifest_count": len(
            list((root / "intraday_labels").glob(f"*/shards/date={date}.manifest.json"))
        ),
    }


def _label_manifest_payloads(root: Path, date: str) -> list[dict[str, object]]:
    paths = [formal_label_shard_manifest_path(root, date)]
    paths.extend(
        sorted(
            (root / "intraday_labels").glob(
                f"*/shards/date={date}.manifest.json"
            )
        )
    )
    return [_json_object(path) for path in paths if path.is_file()]


def _label_boundary_counts(payloads: Sequence[Mapping[str, object]]) -> object:
    selected: list[object] = []
    for payload in payloads:
        selected.append(_count_payload(payload))
    return selected


def _count_payload(value: object) -> object:
    if isinstance(value, Mapping):
        return {
            str(key): _canonical_json(item)
            for key, item in sorted(value.items())
            if (
                "count" in str(key)
                or str(key) in {"date", "label_family_id", "boundary_audit"}
            )
        }
    if isinstance(value, list):
        return [_count_payload(item) for item in value]
    return value


def _canonical_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {
            str(key): _canonical_json(item)
            for key, item in sorted(value.items())
        }
    if isinstance(value, list):
        return [_canonical_json(item) for item in value]
    return value


def _nested_values(value: object, key: str) -> list[object]:
    found: list[object] = []
    if isinstance(value, Mapping):
        for name, item in value.items():
            if name == key:
                found.append(item)
            found.extend(_nested_values(item, key))
    elif isinstance(value, list):
        for item in value:
            found.extend(_nested_values(item, key))
    return found


def _select(payload: Mapping[str, object], keys: Sequence[str]) -> dict[str, object]:
    return {key: payload.get(key) for key in keys}


def _json_object(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON root must be an object: {path}")
    return payload


def _atomic_write_json(payload: Mapping[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy-root", type=Path, required=True)
    parser.add_argument("--candidate-root", type=Path, required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--window-token", default="win_0930_1030")
    parser.add_argument("--json-output", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = compare_outputs(
        args.legacy_root,
        args.candidate_root,
        date=args.date,
        window_token=args.window_token,
    )
    if args.json_output is not None:
        _atomic_write_json(report, args.json_output)
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))
    return int(int(report["correctness_difference_count"]) != 0)


if __name__ == "__main__":
    raise SystemExit(main())
