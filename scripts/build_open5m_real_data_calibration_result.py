#!/usr/bin/env python3
"""Build the post-guard review gate for one structural calibration day."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Mapping, Sequence

import pyarrow as pa
import pyarrow.ipc as pa_ipc


def _repo_root() -> Path:
    configured = os.environ.get("SIRUI_REPO_ROOT")
    return Path(configured).resolve() if configured else Path(__file__).resolve().parents[1]


REPO_ROOT = _repo_root()
SRC = REPO_ROOT / "因子/algobench/src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_calibration_statistics import (  # noqa: E402
    BENCHMARK_RESULT_SCHEMA_VERSION,
    PARAMETER_GROUP_IDS,
)
from algobench.ml.artifacts import atomic_write_json  # noqa: E402


LIMIT_SECONDS = 60.0
DISALLOWED_RESULT_KEYS = frozenset(
    {
        "scorer_cdfs",
        "dependency_groups",
        "within_family",
        "family_cdfs",
        "cross_family",
        "family_threshold",
        "scorer_member_order",
    }
)


def _load_mapping(path: Path, label: str) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read {label}: {path}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


def _sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def resolve_guard_report(pointer_or_report: Path) -> tuple[Path, dict[str, object]]:
    raw = pointer_or_report.read_text(encoding="utf-8").strip()
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        target = Path(raw).expanduser().resolve()
        return target, _load_mapping(target, "guard report")
    if not isinstance(value, dict):
        raise ValueError("guard manifest must point to or contain a JSON object")
    return pointer_or_report.resolve(), value


def _event_count(payload: object, key: str) -> int:
    if not isinstance(payload, Mapping):
        return 0
    delta = payload.get("events_delta")
    return int(delta.get(key, 0)) if isinstance(delta, Mapping) else 0


def _load_day_pack_metadata(path: Path) -> dict[str, object]:
    if path.suffix == ".arrow":
        with pa.memory_map(str(path), "r") as source:
            reader = pa_ipc.open_file(source)
            metadata = reader.schema.metadata or {}
            value = json.loads(metadata[b"day_pack_metadata"])
        if not isinstance(value, dict):
            raise ValueError("Arrow day pack metadata must be an object")
        return value
    return _load_mapping(path, "day pack")


def _validate_manifest(root: Path, manifest: Mapping[str, object]) -> list[str]:
    failures: list[str] = []
    files = manifest.get("files")
    if not isinstance(files, list) or len(files) != 1:
        return ["daily manifest must contain exactly one day pack"]
    row = files[0]
    if not isinstance(row, Mapping):
        return ["daily manifest file entry is invalid"]
    path = Path(str(row.get("path", ""))).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError:
        failures.append("day pack escapes output root")
        return failures
    if not path.is_file():
        failures.append("day pack is missing")
        return failures
    if _sha256_file(path) != row.get("sha256"):
        failures.append("day pack hash mismatch")
        return failures
    try:
        pack = _load_day_pack_metadata(path)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        failures.append("day pack metadata is invalid")
        return failures
    if tuple(pack.get("parameter_groups", ())) != PARAMETER_GROUP_IDS:
        failures.append("day pack does not contain the exact nine groups")
    return failures


def reject_legacy_result_fields(value: Mapping[str, object]) -> None:
    found: set[str] = set()

    def walk(item: object) -> None:
        if isinstance(item, Mapping):
            for key, child in item.items():
                if str(key) in DISALLOWED_RESULT_KEYS:
                    found.add(str(key))
                walk(child)
        elif isinstance(item, Sequence) and not isinstance(item, (str, bytes)):
            for child in item:
                walk(child)

    walk(value)
    if found:
        raise ValueError(f"benchmark result contains forbidden legacy fields: {sorted(found)}")


def build_benchmark_result(
    *,
    output_root: Path,
    guard_manifest_path: Path,
    expected_revision: str,
) -> dict[str, object]:
    root = output_root.resolve()
    summary = _load_mapping(root / "run_summary.json", "run summary")
    correctness = _load_mapping(root / "business_correctness.json", "correctness")
    daily = _load_mapping(root / "daily_supports/manifest.json", "daily manifest")
    scratch = _load_mapping(root / "scratch_inventory.json", "scratch inventory")
    guard_report_path, guard = resolve_guard_report(guard_manifest_path)
    failures = _validate_manifest(root, daily)
    if summary.get("business_revision") != expected_revision:
        failures.append("business revision mismatch")
    if summary.get("status") != "complete" or int(summary.get("business_exit_code", 1)) != 0:
        failures.append("business run is incomplete")
    if guard.get("exit_code") != 0:
        failures.append("guard exit is nonzero")
    if guard.get("termination_reason") is not None:
        failures.append("guard terminated the business process")
    if _event_count(guard.get("scope"), "oom") or _event_count(guard.get("scope"), "oom_kill"):
        failures.append("guard observed an out-of-memory event")
    watchdog = guard.get("watchdog")
    if isinstance(watchdog, Mapping) and watchdog.get("triggered") is True:
        failures.append("watchdog triggered")
    if correctness.get("passed") is not True:
        failures.append("business correctness failed")
    if scratch.get("orphan_files"):
        failures.append("scratch contains orphan files")
    wall = float(summary.get("business_command_wall_seconds", float("inf")))
    complete = not any(
        item
        for item in failures
        if item
        in {
            "business revision mismatch",
            "business run is incomplete",
            "guard exit is nonzero",
            "guard terminated the business process",
            "guard observed an out-of-memory event",
            "watchdog triggered",
            "daily manifest must contain exactly one day pack",
            "day pack is missing",
            "day pack hash mismatch",
        }
    )
    correct = correctness.get("passed") is True and not _validate_manifest(root, daily)
    under = wall <= LIMIT_SECONDS
    passed = complete and correct and under and not failures
    result: dict[str, object] = {
        "schema_version": BENCHMARK_RESULT_SCHEMA_VERSION,
        "calibration_status": "benchmark_candidate",
        "parameter_groups": list(PARAMETER_GROUP_IDS),
        "business_revision": expected_revision,
        "dates": list(summary.get("dates", [])),
        "complete_business_run": complete,
        "correctness_passed": correct,
        "under_60s": under,
        "single_day_gate_passed": passed,
        "human_review_required": passed,
        "full_period_authorized": False,
        "eta_safety_multiplier": 1.0,
        "business_command_wall_seconds": wall,
        "single_day_wall_limit_seconds": LIMIT_SECONDS,
        "guard": {
            "manifest_pointer": str(guard_manifest_path.resolve()),
            "report": str(guard_report_path),
            "exit_code": guard.get("exit_code"),
            "termination_reason": guard.get("termination_reason"),
            "watchdog_triggered": watchdog.get("triggered") if isinstance(watchdog, Mapping) else None,
            "scope_memory_peak_bytes": guard.get("scope_memory_peak_bytes"),
        },
        "failures": sorted(set(failures)),
    }
    reject_legacy_result_fields(result)
    atomic_write_json(root / "result.json", result)
    if passed:
        review = {
            **result,
            "run_summary_path": str(root / "run_summary.json"),
            "business_correctness_path": str(root / "business_correctness.json"),
            "daily_manifest_path": str(root / "daily_supports/manifest.json"),
            "scratch_inventory_path": str(root / "scratch_inventory.json"),
        }
        atomic_write_json(root / "single_day_review_package.json", review)
    return result


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--guard-manifest", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    result = build_benchmark_result(
        output_root=args.output_root,
        guard_manifest_path=args.guard_manifest,
        expected_revision=args.expected_revision,
    )
    return 0 if result["single_day_gate_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
