#!/usr/bin/env python3
"""Validate daily calibration shards and build frozen calibration artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Mapping, Sequence

import numpy as np


def _repo_root() -> Path:
    configured = os.environ.get("SIRUI_REPO_ROOT")
    return Path(configured).resolve() if configured else Path(__file__).resolve().parents[1]


REPO_ROOT = _repo_root()
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_calibration_statistics import (  # noqa: E402
    DailyCalibrationStatistics,
    PARAMETER_GROUP_IDS,
    estimate_calibration_parameters,
    merge_calibration_statistics,
)
from algobench.formal_consensus import (  # noqa: E402
    FORMAL_FAMILY_GROUPS,
    FORMAL_SCORER_MEMBER_ORDER,
)
from algobench.ml.artifacts import atomic_write_json  # noqa: E402


def _canonical_hash(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _load_daily(output_root: Path, day: str) -> tuple[DailyCalibrationStatistics, dict[str, object]]:
    root = output_root / "daily" / f"date={day}"
    shard_path = root / "statistics.json"
    receipt_path = root / "receipt.json"
    if not shard_path.is_file() or not receipt_path.is_file():
        raise ValueError(f"missing daily shard or receipt for {day}")
    try:
        shard = DailyCalibrationStatistics.from_artifact(
            json.loads(shard_path.read_text(encoding="utf-8"))
        )
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
        raise ValueError(f"invalid daily shard or receipt for {day}") from exc
    if shard.date != day:
        raise ValueError(f"daily shard date mismatch for {day}")
    if receipt.get("shard_sha256") != shard.canonical_sha256():
        raise ValueError(f"receipt hash mismatch for {day}")
    return shard, receipt


def _with_cdf_identity(
    artifact: Mapping[str, object], *, coverage: Mapping[str, int], statistics_sha256: str
) -> dict[str, object]:
    return {
        **artifact,
        "coverage": dict(coverage),
        "input_identity": {"statistics_sha256": statistics_sha256},
    }


def _assert_finite(value: object, path: str = "result") -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            _assert_finite(child, f"{path}.{key}")
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        for index, child in enumerate(value):
            _assert_finite(child, f"{path}[{index}]")
    elif isinstance(value, (float, np.floating)) and not np.isfinite(float(value)):
        raise ValueError(f"non-finite calibration value at {path}")


def build_result(
    *,
    output_root: Path,
    expected_dates: Sequence[str],
    calibration_status: str,
) -> dict[str, object]:
    dates = tuple(str(value) for value in expected_dates)
    if not dates or len(set(dates)) != len(dates) or tuple(sorted(dates)) != dates:
        raise ValueError("expected dates must be unique, non-empty, and sorted")
    if calibration_status not in {"candidate", "approved"}:
        raise ValueError("calibration status must be candidate or approved")
    if calibration_status == "approved" and (dates[0], dates[-1]) != (
        "2024-01-02",
        "2026-06-30",
    ):
        raise ValueError("approved calibration requires the complete frozen period")
    loaded = [_load_daily(output_root, day) for day in dates]
    shards = [item[0] for item in loaded]
    receipts = {shard.date: receipt for shard, receipt in loaded}
    merged = merge_calibration_statistics(shards, receipts=receipts)
    estimates = estimate_calibration_parameters(
        merged, scorer_members=FORMAL_SCORER_MEMBER_ORDER
    )
    estimate_artifact = estimates.to_artifact()
    if tuple(estimate_artifact["parameter_groups"]) != PARAMETER_GROUP_IDS:
        raise ValueError("calibration result does not contain all 14 parameter groups")
    statistics_identity = {
        day: receipt["shard_sha256"] for day, receipt in sorted(receipts.items())
    }
    statistics_sha256 = _canonical_hash(statistics_identity)
    coverage = {
        "date_count": len(dates),
        "stock_day_count": int(merged.coverage.get("stock_days", 0)),
    }
    scorer_values = estimates.parameter_groups["scorer_maps"].values["h"]
    family_values = estimates.parameter_groups["family_maps"].values["q"]
    within = estimates.parameter_groups["within_family_dependence"].values
    cross = estimates.parameter_groups["cross_family_dependence"].values
    threshold = estimates.parameter_groups["active_family_thresholds"].values["tau"]
    bundle: dict[str, object] = {
        "schema_version": "open5m-real-data-consensus-calibration-v2",
        "calibration_id": "open5m_2024_2026q2_v1",
        "calibration_status": calibration_status,
        "training_period": {"start": dates[0], "end": dates[-1]},
        "return_labels_read": False,
        "unapproved_default": calibration_status != "approved",
        "weighting_contract": "equal_date_stock_day_order_v1",
        "business_revision": shards[-1].business_revision,
        "calculation_contract_hash": merged.calculation_contract_hash,
        "config_hash": merged.config_hash,
        "kernel_bundle_hash": merged.kernel_bundle_hash,
        "scorer_member_set_hash": merged.scorer_member_set_hash,
        "estimator_id": "formal_calibration_statistics_v1",
        "input_hashes": statistics_identity,
        "scorer_member_order": list(FORMAL_SCORER_MEMBER_ORDER),
        "dependency_groups": {
            family: [
                {"id": group.group_id, "members": list(group.members)}
                for group in groups
            ]
            for family, groups in FORMAL_FAMILY_GROUPS.items()
        },
        "scorer_cdfs": {
            member: _with_cdf_identity(
                scorer_values[member], coverage=coverage, statistics_sha256=statistics_sha256
            )
            for member in FORMAL_SCORER_MEMBER_ORDER
        },
        "within_family": {
            family: {
                "m_eff": within["m_eff"][family],
                "beta": within["beta"][family],
            }
            for family in "LPCR"
        },
        "family_cdfs": {
            family: _with_cdf_identity(
                family_values[family], coverage=coverage, statistics_sha256=statistics_sha256
            )
            for family in "LPCR"
        },
        "cross_family": {
            "m_eff": cross["m_eff_cross"],
            "alpha": cross["alpha"],
        },
        "family_threshold": dict(threshold),
    }
    result: dict[str, object] = {
        "schema_version": "open5m-real-data-calibration-result-v1",
        "status": "complete",
        "calibration_status": calibration_status,
        "dates": list(dates),
        "business_revisions": list(merged.business_revisions),
        "statistics_identity_sha256": statistics_sha256,
        "coverage": dict(merged.coverage),
        "fallback_counts": dict(merged.fallback_counts),
        "right_censored_counts": dict(merged.right_censored_counts),
        "stage_telemetry": dict(merged.stage_telemetry),
        **estimate_artifact,
    }
    _assert_finite(bundle)
    _assert_finite(result)
    atomic_write_json(output_root / "calibration_bundle.json", bundle)
    bundle_hash = _canonical_hash(bundle)
    result["calibration_bundle_canonical_sha256"] = bundle_hash
    atomic_write_json(output_root / "result.json", result)
    return result


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--dates", required=True, help="comma-separated expected dates")
    parser.add_argument("--calibration-status", choices=("candidate", "approved"), default="candidate")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    dates = tuple(value.strip() for value in args.dates.split(",") if value.strip())
    build_result(
        output_root=args.output_root,
        expected_dates=dates,
        calibration_status=args.calibration_status,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

