#!/usr/bin/env python3
"""Build fail-closed run manifests and results for guarded open3m tasks."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any, Iterable, Mapping, Sequence
import uuid

import yaml


SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
CALIBRATION_TASKS = {
    "canary_select",
    "canary",
    "single_day_sweep",
    "five_day_calibration",
}
FORBIDDEN_ARTIFACT_TOKENS = ("placebo", "nonrandom", "permuted")
RESOURCE_ENV = {
    "cpu_quota": "SIRUI_CPU_QUOTA",
    "extract_workers": "SIRUI_EXTRACT_WORKERS",
    "compute_workers": "SIRUI_COMPUTE_WORKERS",
    "compute_queue_depth": "SIRUI_COMPUTE_QUEUE_DEPTH",
    "parser_threads_per_stream": "SIRUI_PARSER_THREADS_PER_STREAM",
    "materialized_day_limit": "SIRUI_MATERIALIZED_DAY_LIMIT",
    "worker_internal_threads": "SIRUI_WORKER_INTERNAL_THREADS",
    "hot_scratch_warning_bytes": "SIRUI_HOT_SCRATCH_WARNING_BYTES",
    "hot_scratch_hard_limit_bytes": "SIRUI_HOT_SCRATCH_HARD_LIMIT_BYTES",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON document must be an object: {path}")
    return value


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _tree_usage(root: Path) -> dict[str, int]:
    files = tuple(path for path in root.rglob("*") if path.is_file()) if root.exists() else ()
    return {
        "files": len(files),
        "bytes": sum(path.stat().st_size for path in files),
    }


def _tree_sha256(root: Path) -> str | None:
    if root.is_file():
        return _sha256(root)
    if not root.is_dir():
        return None
    digest = hashlib.sha256()
    files = tuple(sorted(path for path in root.rglob("*") if path.is_file()))
    for path in files:
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(_sha256(path).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def _resource_config() -> dict[str, int | str | None]:
    values: dict[str, int | str | None] = {"memory_max": "100G"}
    for name, variable in RESOURCE_ENV.items():
        raw = os.environ.get(variable)
        if raw is None and name == "hot_scratch_warning_bytes":
            raw = str(4 * 1024**3)
        elif raw is None and name == "hot_scratch_hard_limit_bytes":
            raw = str(8 * 1024**3)
        values[name] = int(raw) if raw and raw.isdigit() else raw
    return values


def _study_contract(path: Path, task: str) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("study config must be a mapping")
    phase = "calibration" if task in CALIBRATION_TASKS else "evaluation"
    selected = dict(raw[phase])
    pairing = dict(raw.get("candidate_pairing", {}))
    response = dict(raw.get("response", {}))
    return {
        "study_id": raw.get("study_id"),
        "phase": phase,
        "factor_window_id": raw.get("factor_window_id"),
        "pair_schema": raw.get("pair_schema"),
        "candidate_gate_schema": raw.get("candidate_gate_schema"),
        "pair_candidate_window_seconds": pairing.get(
            "pair_candidate_window_seconds"
        ),
        "pair_candidate_window_events": pairing.get(
            "pair_candidate_window_events"
        ),
        "quantity_gate_fraction": (
            selected.get("gate_sweep_quantity_gate_fraction")
            if phase == "calibration"
            else pairing.get("quantity_gate_fraction")
        ),
        "limit_price_gate_ticks": (
            selected.get("gate_sweep_limit_price_gate_ticks")
            if phase == "calibration"
            else pairing.get("limit_price_gate_ticks")
        ),
        "calibration_sweep_only": phase == "calibration",
        "response_lookback_seconds": response.get("response_lookback_seconds"),
        "action_anchor": response.get("action_anchor"),
    }


def _manifest_payload(args: argparse.Namespace) -> dict[str, Any]:
    revision = str(args.business_revision)
    if not SHA_PATTERN.fullmatch(revision):
        raise ValueError("business revision must be a full lowercase Git SHA")
    study = Path(args.study_config).expanduser().resolve()
    if not study.is_file():
        raise FileNotFoundError(study)
    task_argv = json.loads(args.task_argv_json)
    if not isinstance(task_argv, list) or not all(
        isinstance(value, str) for value in task_argv
    ):
        raise ValueError("task argv must be a JSON string array")
    if "--resume" in task_argv or "--no-resume" not in task_argv:
        raise ValueError("run manifest requires explicit no-resume argv")
    canary = (
        Path(args.canary_manifest).expanduser().resolve()
        if args.canary_manifest
        else None
    )
    frozen = (
        Path(args.frozen_parameters_root).expanduser().resolve()
        if args.frozen_parameters_root
        else None
    )
    runtime_cache = (
        Path(args.runtime_cache_root).expanduser().resolve()
        if args.runtime_cache_root
        else None
    )
    runtime_cache_evidence = None
    if runtime_cache is not None:
        revision_marker = runtime_cache / "REVISION"
        tree_marker = runtime_cache / "TREE"
        ready_marker = runtime_cache / "READY"
        cached_repo = runtime_cache / "repo"
        site_packages = runtime_cache / "site-packages"
        required = (
            revision_marker,
            tree_marker,
            ready_marker,
            cached_repo,
            site_packages,
        )
        missing = tuple(str(path) for path in required if not path.exists())
        if missing:
            raise FileNotFoundError(
                f"runtime cache contract is incomplete: {missing}"
            )
        cached_revision = revision_marker.read_text(
            encoding="utf-8"
        ).strip()
        if cached_revision != revision:
            raise ValueError("runtime cache revision differs from business revision")
        runtime_cache_evidence = {
            "root": str(runtime_cache),
            "revision": cached_revision,
            "tree": tree_marker.read_text(encoding="utf-8").strip(),
            "ready": True,
            "revision_marker_sha256": _sha256(revision_marker),
            "tree_marker_sha256": _sha256(tree_marker),
        }
    universe_hash = _sha256(canary) if canary and canary.is_file() else None
    return {
        "schema_version": "intraday_feasibility_run_manifest_v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "task": args.task,
        "business_revision": revision,
        "local_revision": _git_revision(),
        "study_config": str(study),
        "study_config_sha256": _sha256(study),
        "start": args.start,
        "end": args.end,
        "mode": args.mode,
        "build_labels": str(args.build_labels).lower() == "true",
        "resume": False,
        "task_argv": task_argv,
        "task_argv_sha256": hashlib.sha256(
            json.dumps(task_argv, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
        "output_root": str(Path(args.output_root).resolve()),
        "persistent_scratch_root": str(
            Path(args.persistent_scratch_root).resolve()
        ),
        "hot_scratch_root": str(Path(args.hot_scratch_root).resolve()),
        "canary_manifest": str(canary) if canary else None,
        "universe_hash": universe_hash,
        "frozen_parameters_root": str(frozen) if frozen else None,
        "frozen_parameters_sha256": _tree_sha256(frozen) if frozen else None,
        "runtime_cache": runtime_cache_evidence,
        "resources": _resource_config(),
        "run_contract": _study_contract(study, args.task),
    }


def _git_revision() -> str | None:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _load_telemetry(root: Path) -> list[dict[str, Any]]:
    values: list[dict[str, Any]] = []
    for path in sorted(root.glob("panel_win*/shards/date=*.telemetry.json")):
        payload = _json(path)
        payload["_path"] = str(path)
        values.append(payload)
    return values


def _sum_nested(
    values: Iterable[Mapping[str, Any]], name: str
) -> dict[str, float]:
    total: dict[str, float] = {}
    for value in values:
        raw = value.get(name, {})
        if not isinstance(raw, Mapping):
            continue
        for key, number in raw.items():
            if isinstance(number, Mapping):
                amount = number.get("sum", 0.0)
            else:
                amount = number
            if isinstance(amount, (int, float)):
                total[str(key)] = total.get(str(key), 0.0) + float(amount)
    return total


def _first_consistent(
    telemetry: Sequence[Mapping[str, Any]], key: str
) -> Any:
    values = {
        json.dumps(value.get(key), sort_keys=True, default=str)
        for value in telemetry
        if key in value
    }
    if len(values) > 1:
        return {"inconsistent": sorted(values)}
    return telemetry[0].get(key) if telemetry else None


def _coalesce(value: Any, fallback: Any) -> Any:
    return fallback if value is None else value


def _forbidden_paths(root: Path) -> list[str]:
    result = []
    if root.exists():
        for path in root.rglob("*"):
            relative = path.relative_to(root).as_posix().lower()
            if any(token in relative for token in FORBIDDEN_ARTIFACT_TOKENS):
                result.append(relative)
    return sorted(result)


def _guard_payload(pointer: Path | None) -> tuple[str | None, dict[str, Any]]:
    if pointer is None or not pointer.is_file():
        return None, {}
    manifest = Path(pointer.read_text(encoding="utf-8").strip())
    if not manifest.is_file():
        return str(manifest), {}
    return str(manifest.resolve()), _json(manifest)


def _aggregate_sink_telemetry(
    telemetry: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, int | float]]:
    totals: dict[str, dict[str, int | float]] = {}
    for day in telemetry:
        raw_sinks = day.get("pair_sink_telemetry", {})
        if not isinstance(raw_sinks, Mapping):
            continue
        for raw_name, raw_metrics in raw_sinks.items():
            if not isinstance(raw_metrics, Mapping):
                raise TypeError(f"sink telemetry {raw_name!r} must be a mapping")
            target = totals.setdefault(str(raw_name), {})
            for raw_key, raw_value in raw_metrics.items():
                if isinstance(raw_value, bool) or not isinstance(
                    raw_value, (int, float)
                ):
                    continue
                key = str(raw_key)
                target[key] = target.get(key, 0) + raw_value
    return totals


def _calibration_v3_funnel(
    telemetry: Sequence[Mapping[str, Any]],
    sink_telemetry: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, Any], list[str]]:
    failures: list[str] = []

    def counter(name: str) -> int:
        missing = [
            str(day.get("date", "unknown"))
            for day in telemetry
            if name not in day
        ]
        if missing:
            failures.append(f"missing_funnel_counter:{name}:{','.join(missing)}")
            return 0
        values = [int(day[name]) for day in telemetry]
        if any(value < 0 for value in values):
            failures.append(f"negative_funnel_counter:{name}")
        return sum(values)

    raw = counter("pair_candidate_raw_pair_count")
    basic = counter("pair_candidate_basic_rejected_count")
    segment = counter("pair_candidate_segment_rejected_count")
    missing_segment = counter(
        "pair_candidate_missing_segment_rejected_count"
    )
    quantity = counter("pair_qty_gate_rejected_count")
    limit_price = counter("pair_limit_price_gate_rejected_count")
    special_price = counter(
        "pair_special_price_unobservable_rejected_count"
    )
    gate_accepted = counter("pair_gate_accepted_count")
    overlap_checked = counter("pair_candidate_overlap_checked_count")
    candidate_accepted = counter("pair_candidate_accepted_pair_count")
    candidate_rows = counter("pair_candidate_rows")
    overlap_rejected = overlap_checked - candidate_accepted
    if overlap_rejected < 0:
        failures.append("candidate_accepted_exceeds_overlap_checked")
    upstream_conserved = raw == (
        basic
        + segment
        + missing_segment
        + quantity
        + limit_price
        + special_price
        + overlap_checked
    )
    if not upstream_conserved:
        failures.append("upstream_funnel_not_conserved")
    candidate_conserved = (
        gate_accepted == overlap_checked
        and candidate_accepted == candidate_rows
        and overlap_rejected >= 0
    )
    if not candidate_conserved:
        failures.append("candidate_funnel_not_conserved")
    if candidate_rows > 0 and raw == 0:
        failures.append("nonzero_candidates_with_zero_raw_funnel")

    required_sinks = ("calibration", "gate_calibration", "summary")
    sink_rows: dict[str, int] = {}
    for name in required_sinks:
        metrics = sink_telemetry.get(name)
        if not isinstance(metrics, Mapping):
            failures.append(f"missing_required_sink:{name}")
            sink_rows[name] = -1
            continue
        consume_rows = int(metrics.get("consume_rows", -1))
        sink_rows[name] = consume_rows
        if consume_rows != candidate_rows:
            failures.append(f"sink_rows_mismatch:{name}")
    all_sink_rows_conserved = all(
        sink_rows[name] == candidate_rows for name in required_sinks
    )
    day_field_mapping = {
        "raw_enumerated_pair_count": "pair_candidate_raw_pair_count",
        "basic_rejected_count": "pair_candidate_basic_rejected_count",
        "segment_rejected_count": "pair_candidate_segment_rejected_count",
        "missing_segment_rejected_count": (
            "pair_candidate_missing_segment_rejected_count"
        ),
        "quantity_gate_rejected_count": "pair_qty_gate_rejected_count",
        "limit_price_gate_rejected_count": (
            "pair_limit_price_gate_rejected_count"
        ),
        "special_price_unobservable_rejected_count": (
            "pair_special_price_unobservable_rejected_count"
        ),
        "gate_accepted_count": "pair_gate_accepted_count",
        "overlap_checked_count": "pair_candidate_overlap_checked_count",
        "candidate_accepted_count": (
            "pair_candidate_accepted_pair_count"
        ),
        "candidate_rows": "pair_candidate_rows",
    }
    for day in telemetry:
        date = str(day.get("date", "unknown"))
        reported = day.get("pair_candidate_funnel")
        if not isinstance(reported, Mapping):
            failures.append(f"missing_day_pair_funnel:{date}")
            continue
        if (
            reported.get("schema_version") != "pair_candidate_funnel_v1"
            or reported.get("contract") != "calibration_sweep_only_v3"
        ):
            failures.append(f"day_pair_funnel_contract_mismatch:{date}")
        for reported_name, telemetry_name in day_field_mapping.items():
            if int(reported.get(reported_name, -1)) != int(
                day.get(telemetry_name, -2)
            ):
                failures.append(
                    f"day_pair_funnel_counter_mismatch:{date}:{reported_name}"
                )
        reported_overlap_rejected = int(
            day.get("pair_candidate_overlap_checked_count", -1)
        ) - int(day.get("pair_candidate_accepted_pair_count", -1))
        if int(
            reported.get("overlap_rejected_count", -2)
        ) != reported_overlap_rejected:
            failures.append(
                f"day_pair_funnel_counter_mismatch:{date}:overlap_rejected_count"
            )
        if not all(
            reported.get(name) is True
            for name in (
                "upstream_conserved",
                "candidate_conserved",
                "all_sink_rows_conserved",
            )
        ):
            failures.append(f"day_pair_funnel_not_conserved:{date}")
        reported_sink_rows = reported.get("sink_consumed_rows")
        day_sinks = day.get("pair_sink_telemetry")
        if not isinstance(reported_sink_rows, Mapping) or not isinstance(
            day_sinks, Mapping
        ):
            failures.append(f"day_pair_sink_evidence_missing:{date}")
        else:
            for name in required_sinks:
                metrics = day_sinks.get(name)
                if (
                    not isinstance(metrics, Mapping)
                    or int(reported_sink_rows.get(name, -1))
                    != int(metrics.get("consume_rows", -2))
                ):
                    failures.append(
                        f"day_pair_sink_rows_mismatch:{date}:{name}"
                    )
    return {
        "schema_version": "pair_candidate_funnel_v1",
        "contract": "calibration_sweep_only_v3",
        "raw_enumerated_pair_count": raw,
        "basic_rejected_count": basic,
        "segment_rejected_count": segment,
        "missing_segment_rejected_count": missing_segment,
        "quantity_gate_rejected_count": quantity,
        "limit_price_gate_rejected_count": limit_price,
        "special_price_unobservable_rejected_count": special_price,
        "price_marketability_gate_rejected_count": (
            limit_price + special_price
        ),
        "gate_accepted_count": gate_accepted,
        "overlap_checked_count": overlap_checked,
        "overlap_rejected_count": overlap_rejected,
        "candidate_accepted_count": candidate_accepted,
        "candidate_rows": candidate_rows,
        "calibration_sink_consumed_rows": sink_rows["calibration"],
        "gate_calibration_sink_consumed_rows": sink_rows["gate_calibration"],
        "summary_sink_consumed_rows": sink_rows["summary"],
        "upstream_conserved": upstream_conserved,
        "candidate_conserved": candidate_conserved,
        "all_sink_rows_conserved": all_sink_rows_conserved,
        # Compatibility fields remain projections of the same real counters.
        "pair_raw_time_window_count": raw,
        "pair_candidate_raw_pair_count": raw,
        "pair_candidate_basic_rejected_count": basic,
        "pair_candidate_segment_rejected_count": segment,
        "pair_candidate_missing_segment_rejected_count": missing_segment,
        "pair_qty_gate_rejected_count": quantity,
        "pair_limit_price_gate_rejected_count": limit_price,
        "pair_special_price_unobservable_rejected_count": special_price,
        "pair_gate_accepted_count": gate_accepted,
        "pair_candidate_overlap_checked_count": overlap_checked,
        "pair_candidate_accepted_pair_count": candidate_accepted,
        "pair_candidate_rows": candidate_rows,
    }, sorted(set(failures))


def _stock_universe_contract(
    telemetry: Sequence[Mapping[str, Any]],
    stock_progress: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, int], list[str]]:
    failures: list[str] = []
    expected_count = 0
    available_count = 0
    no_evidence_count = 0
    expected_identities: set[tuple[str, str, str]] = set()
    for day in telemetry:
        date = str(day.get("date", ""))
        window = str(
            day.get("factor_window_id")
            or day.get("factor_window_token")
            or ""
        )
        expected = tuple(str(code) for code in day.get("expected_codes", ()))
        available = tuple(str(code) for code in day.get("available_codes", ()))
        no_evidence = tuple(
            str(code) for code in day.get("no_evidence_codes", ())
        )
        if not date or not expected:
            failures.append(f"missing_expected_universe:{date or 'unknown'}")
            continue
        if len(expected) != len(set(expected)):
            failures.append(f"duplicate_expected_code:{date}")
        if int(day.get("expected_stock_count", len(expected))) != len(expected):
            failures.append(f"expected_stock_count_mismatch:{date}")
        if int(day.get("available_stock_count", len(available))) != len(available):
            failures.append(f"available_stock_count_mismatch:{date}")
        if int(
            day.get("no_evidence_stock_count", len(no_evidence))
        ) != len(no_evidence):
            failures.append(f"no_evidence_stock_count_mismatch:{date}")
        if int(
            day.get("stock_day_progress_count", len(expected))
        ) != len(expected):
            failures.append(f"stock_day_progress_count_mismatch:{date}")
        if set(available).intersection(no_evidence):
            failures.append(f"available_no_evidence_overlap:{date}")
        if set(expected) != set(available).union(no_evidence):
            failures.append(f"expected_universe_not_partitioned:{date}")
        expected_count += len(expected)
        available_count += len(available)
        no_evidence_count += len(no_evidence)
        expected_identities.update((date, code, window) for code in expected)

    progress_identities = [
        (
            str(row.get("date", "")),
            str(row.get("code", "")),
            str(
                row.get("factor_window_id")
                or row.get("factor_window_token")
                or ""
            ),
        )
        for row in stock_progress
    ]
    unique_progress = set(progress_identities)
    if any(not date or not code for date, code, _window in progress_identities):
        failures.append("stock_progress_identity_incomplete")
    if len(progress_identities) != len(unique_progress):
        failures.append("stock_progress_identity_not_unique")
    if unique_progress != expected_identities:
        failures.append("stock_progress_differs_from_expected_universe")
    if expected_count != available_count + no_evidence_count:
        failures.append("expected_count_not_available_plus_no_evidence")
    if len(expected_identities) != expected_count:
        failures.append("expected_stock_identity_not_unique")
    return {
        "expected_stock_count": expected_count,
        "available_stock_count": available_count,
        "no_evidence_stock_count": no_evidence_count,
        "stock_day_progress_count": len(progress_identities),
        "stock_day_progress_unique_count": len(unique_progress),
    }, sorted(set(failures))


def _complete_resource_evidence(
    resource_usage: Mapping[str, Any],
    resource_evidence: Mapping[str, Any] | None = None,
) -> list[str]:
    failures = []
    for name in (
        "wall_seconds",
        "cpu_usage_seconds",
        "memory_peak_bytes",
        "swap_peak_bytes",
        "cpu_throttled_seconds",
        "io_read_bytes",
        "io_write_bytes",
        "io_read_operations",
        "io_write_operations",
    ):
        value = resource_usage.get(name)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or float(value) < 0
        ):
            failures.append(f"resource_evidence_incomplete:{name}")
        if resource_evidence is not None:
            provenance = resource_evidence.get(name)
            if (
                not isinstance(provenance, Mapping)
                or not provenance.get("status")
                or not provenance.get("source")
            ):
                failures.append(f"resource_provenance_incomplete:{name}")
    return failures


def _day_keyed_evidence(
    telemetry: Sequence[Mapping[str, Any]],
    name: str,
) -> dict[str, Any]:
    evidence: dict[str, Any] = {}
    for day in telemetry:
        date = str(day.get("date", ""))
        if not date or name not in day:
            continue
        if date in evidence:
            raise ValueError(f"duplicate day evidence for {name}: {date}")
        evidence[date] = day[name]
    return dict(sorted(evidence.items()))


def _canonical_sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _candidate_identity_failures(
    telemetry: Sequence[Mapping[str, Any]],
) -> list[str]:
    failures: list[str] = []
    for day in telemetry:
        date = str(day.get("date", "unknown"))
        fingerprints = day.get("pair_candidate_logical_fingerprints")
        fingerprint_hash = str(
            day.get("pair_candidate_logical_fingerprints_hash", "")
        )
        replacement_ids = day.get("pair_candidate_replacement_order_ids")
        replacement_hash = str(
            day.get("pair_candidate_replacement_order_ids_hash", "")
        )
        if (
            not isinstance(fingerprints, Mapping)
            or _canonical_sha256(fingerprints) != fingerprint_hash
        ):
            failures.append(f"candidate_fingerprint_hash_mismatch:{date}")
        if (
            not isinstance(replacement_ids, Mapping)
            or _canonical_sha256(replacement_ids) != replacement_hash
        ):
            failures.append(f"replacement_id_hash_mismatch:{date}")
    return sorted(set(failures))


def _day_bucket_reconciliation(
    telemetry: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    evidence: list[dict[str, Any]] = []
    failures: list[str] = []
    for day in telemetry:
        date = str(day.get("date", "unknown"))
        raw_path = day.get("derived_day_bucket_manifest")
        if not raw_path:
            failures.append(f"missing_day_bucket_manifest:{date}")
            continue
        path = Path(str(raw_path)).expanduser().resolve()
        if not path.is_file():
            failures.append(f"day_bucket_manifest_not_found:{date}")
            continue
        manifest = _json(path)
        components = manifest.get("components")
        if not isinstance(components, list):
            failures.append(f"day_bucket_components_missing:{date}")
            continue
        gate_components = [
            component
            for component in components
            if isinstance(component, Mapping)
            and str(component.get("name", "")).startswith(
                "gate_calibration_candidates__"
            )
        ]
        gate_rows = sum(
            int(component.get("row_count", -1))
            for component in gate_components
        )
        total_rows = sum(
            int(component.get("row_count", -1))
            for component in components
            if isinstance(component, Mapping)
        )
        candidate_rows = int(day.get("pair_candidate_rows", -1))
        expected_buckets = int(day.get("derived_bucket_count", -1))
        conserved = (
            candidate_rows >= 0
            and expected_buckets > 0
            and len(gate_components) == expected_buckets
            and gate_rows == candidate_rows
            and int(
                day.get("derived_day_bucket_component_count", len(components))
            )
            == len(components)
            and int(day.get("derived_day_bucket_row_count", total_rows))
            == total_rows
        )
        if not conserved:
            failures.append(f"day_bucket_candidate_rows_mismatch:{date}")
        evidence.append(
            {
                "date": date,
                "manifest": str(path),
                "manifest_sha256": _sha256(path),
                "component_count": len(components),
                "total_row_count": total_rows,
                "gate_bucket_count": len(gate_components),
                "gate_candidate_row_count": gate_rows,
                "candidate_rows": candidate_rows,
                "conserved": conserved,
            }
        )
    return evidence, sorted(set(failures))


def _full_candidate_artifacts_absent(root: Path) -> bool:
    if (root / "algobench" / "pair_candidates").exists():
        return False
    return not any(
        path.name == ".pair-candidate-staging"
        for path in root.rglob(".pair-candidate-staging")
    )


def _final_payload(args: argparse.Namespace) -> dict[str, Any]:
    run_manifest_path = Path(args.output_root) / "RUN_MANIFEST.json"
    manifest = _json(run_manifest_path)
    output_root = Path(args.output_root).resolve()
    algobench_root = output_root / "algobench"
    persistent = Path(args.persistent_scratch_root).resolve()
    hot = Path(args.hot_scratch_root).resolve()
    pointer = Path(args.guard_pointer).resolve() if args.guard_pointer else None
    guard_path, guard = _guard_payload(pointer)
    business_exit = int(args.business_exit_code)
    watchdog = guard.get("watchdog", {}) if isinstance(guard, dict) else {}
    scope_events = (
        guard.get("scope", {}).get("events_delta", {})
        if isinstance(guard, dict)
        else {}
    )
    parent_events = (
        guard.get("parent_slice", {}).get("events_delta", {})
        if isinstance(guard, dict)
        else {}
    )
    guard_ok = bool(
        guard
        and int(guard.get("exit_code", -1)) == 0
        and not guard.get("killed_by_guard", False)
        and not watchdog.get("triggered", False)
        and int(scope_events.get("oom", 0)) == 0
        and int(scope_events.get("oom_kill", 0)) == 0
        and int(parent_events.get("oom_kill", 0)) == 0
    )
    telemetry = _load_telemetry(algobench_root)
    forbidden = _forbidden_paths(output_root)
    phase = manifest["run_contract"]["phase"]
    no_label = (
        phase != "calibration"
        or (
            manifest["build_labels"] is False
            and not any(
                path.exists()
                for path in (
                    algobench_root / "intraday_labels",
                    algobench_root / "labels_d1_1030",
                )
            )
            and all(value.get("return_labels_read", False) is False for value in telemetry)
        )
    )
    telemetry_text = json.dumps(telemetry, ensure_ascii=False, sort_keys=True)
    placebo_telemetry = any(
        key in telemetry_text for key in ("placebo_build_seconds", "placebo_write_seconds")
    )
    placebo_absence = {
        "confirmed": not forbidden and not placebo_telemetry,
        "active_placebo_dependencies": 0,
        "active_calib_placebo_records": 0,
        "forbidden_paths": forbidden,
        "forbidden_telemetry_fields": placebo_telemetry,
    }
    sink_telemetry = _aggregate_sink_telemetry(telemetry)
    pair_funnel, funnel_failures = _calibration_v3_funnel(
        telemetry,
        sink_telemetry,
    )
    stock_progress: list[dict[str, Any]] = []
    for value in telemetry:
        for row in value.get("stock_day_phase_rows", ()):
            if isinstance(row, Mapping):
                stock_progress.append(
                    {
                        "date": value.get("date"),
                        "factor_window_id": (
                            value.get("factor_window_id")
                            or value.get("factor_window_token")
                            or ""
                        ),
                        **dict(row),
                    }
                )
    stock_universe, universe_failures = _stock_universe_contract(
        telemetry,
        stock_progress,
    )
    day_bucket_reconciliation, day_bucket_failures = (
        _day_bucket_reconciliation(telemetry)
        if telemetry
        else ([], [])
    )
    candidate_evidence_by_day = _day_keyed_evidence(
        telemetry,
        "pair_candidate_logical_fingerprints_hash",
    )
    replacement_ids_by_day = _day_keyed_evidence(
        telemetry,
        "pair_candidate_replacement_order_ids",
    )
    response_modes = sorted(
        {
            str(value.get("response_execution_mode"))
            for value in telemetry
            if value.get("response_execution_mode")
        }
    )
    response_lookbacks = sorted(
        {
            float(value["response_lookback_seconds"])
            for value in telemetry
            if value.get("response_lookback_seconds") is not None
        }
    )
    response_window = {
        "lookback_seconds": response_lookbacks,
        "action_anchor": manifest["run_contract"].get("action_anchor"),
        "lower_inclusive": True,
        "upper_exclusive": True,
        "same_timestamp_lower_sequence_included": True,
        "validated": response_lookbacks in ([1.0], []),
        "execution_modes": response_modes,
    }
    validations = {
        "business_exit_zero": business_exit == 0,
        "guard_ok": guard_ok,
        "telemetry_present": bool(telemetry) or args.task == "canary_select",
        "no_label_audit": no_label,
        "placebo_absence": placebo_absence["confirmed"],
        "revision_match": (
            manifest.get("business_revision") == args.business_revision
            and manifest.get("local_revision") == args.business_revision
        ),
    }
    resource_usage = dict(guard.get("resource_usage", {})) if guard else {}
    resource_evidence = (
        dict(guard.get("resource_evidence", {})) if guard else {}
    )
    output_usage = _tree_usage(output_root)
    algobench_usage = _tree_usage(algobench_root)
    persistent_usage = _tree_usage(persistent)
    hot_usage = _tree_usage(hot)
    business_status = "success" if business_exit == 0 else "failed"
    acceptance_failures = [
        f"validation_failed:{name}"
        for name, passed in validations.items()
        if not passed
    ]
    strict_acceptance = args.task in {
        "single_day_sweep",
        "five_day_calibration",
    }
    if strict_acceptance:
        acceptance_failures.extend(funnel_failures)
        acceptance_failures.extend(universe_failures)
        acceptance_failures.extend(day_bucket_failures)
        acceptance_failures.extend(
            _candidate_identity_failures(telemetry)
        )
        acceptance_failures.extend(
            _complete_resource_evidence(
                resource_usage,
                resource_evidence,
            )
        )
        warning_bytes = manifest["resources"].get(
            "hot_scratch_warning_bytes"
        )
        hard_limit_bytes = manifest["resources"].get(
            "hot_scratch_hard_limit_bytes"
        )
        if (
            not isinstance(warning_bytes, int)
            or not isinstance(hard_limit_bytes, int)
            or warning_bytes != 4 * 1024**3
            or hard_limit_bytes != 8 * 1024**3
            or warning_bytes > hard_limit_bytes
        ):
            acceptance_failures.append("hot_scratch_limits_invalid")
        elif any(
            int(day.get("derived_scratch_peak_bytes", 0))
            > hard_limit_bytes
            for day in telemetry
        ):
            acceptance_failures.append("hot_scratch_hard_limit_exceeded")
        if (
            len(candidate_evidence_by_day) != len(telemetry)
            or any(
                not SHA256_PATTERN.fullmatch(str(value))
                for value in candidate_evidence_by_day.values()
            )
        ):
            acceptance_failures.append("candidate_hash_evidence_incomplete")
        if (
            len(replacement_ids_by_day) != len(telemetry)
            or any(
                not isinstance(value, Mapping)
                for value in replacement_ids_by_day.values()
            )
        ):
            acceptance_failures.append("replacement_id_evidence_incomplete")
        if any(
            int(day.get("pair_candidate_materialized_stock_count", -1)) != 0
            for day in telemetry
        ):
            acceptance_failures.append("pair_candidates_materialized")
        if response_window["lookback_seconds"] != [1.0] or not response_window[
            "validated"
        ]:
            acceptance_failures.append("response_window_not_exactly_one_second")
        if not _full_candidate_artifacts_absent(output_root):
            acceptance_failures.append("full_pair_candidate_artifact_present")
        if hot_usage["files"] != 0 or hot_usage["bytes"] != 0:
            acceptance_failures.append("hot_scratch_not_empty")
    acceptance_failures = sorted(set(acceptance_failures))
    acceptance_status = "pass" if not acceptance_failures else "fail"
    status = (
        "success"
        if business_status == "success" and acceptance_status == "pass"
        else "failed"
    )
    generated_canary = output_root / "CANARY_MANIFEST.json"
    generated_universe_hash = (
        _sha256(generated_canary) if generated_canary.is_file() else None
    )
    wall_seconds = (
        float(resource_usage.get("wall_seconds"))
        if resource_usage.get("wall_seconds") is not None
        else max(0.0, time.time() - float(args.start_epoch))
    )
    result = {
        "schema_version": "intraday_feasibility_result_v1",
        "status": status,
        "business_status": business_status,
        "acceptance_status": acceptance_status,
        "acceptance_failures": acceptance_failures,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "revision": args.business_revision,
        "business_revision": args.business_revision,
        "local_revision": manifest.get("local_revision"),
        "task": args.task,
        "run_contract": manifest["run_contract"],
        "actual_argv": manifest["task_argv"],
        "actual_argv_sha256": manifest["task_argv_sha256"],
        "study_config": manifest["study_config"],
        "study_config_sha256": manifest["study_config_sha256"],
        "universe_hash": manifest.get("universe_hash")
        or generated_universe_hash
        or _first_consistent(telemetry, "expected_codes_hash"),
        "frozen_parameters_root": manifest.get("frozen_parameters_root"),
        "frozen_parameters_sha256": manifest.get("frozen_parameters_sha256"),
        "start": manifest["start"],
        "end": manifest["end"],
        "wall_seconds": wall_seconds,
        "stage_seconds": _sum_nested(
            telemetry, "stock_day_phase_timing_seconds"
        ),
        "business_exit_code": business_exit,
        "guard": {
            "pointer": str(pointer) if pointer else None,
            "manifest": guard_path,
            "manifest_sha256": (
                _sha256(Path(guard_path)) if guard_path and Path(guard_path).is_file() else None
            ),
            "exit_code": guard.get("exit_code") if guard else None,
            "killed_by_guard": guard.get("killed_by_guard") if guard else None,
            "watchdog": watchdog,
            "scope_events_delta": scope_events,
            "parent_events_delta": parent_events,
        },
        "resource_config": manifest["resources"],
        "resource_usage": resource_usage,
        "resource_evidence": resource_evidence,
        "outputs": {
            "output": output_usage,
            "algobench": algobench_usage,
            "persistent_scratch": persistent_usage,
            "hot_scratch": hot_usage,
        },
        "stock_day_progress": stock_progress,
        "stock_universe": stock_universe,
        "day_bucket_reconciliation": day_bucket_reconciliation,
        "sink_telemetry": sink_telemetry,
        "pair_funnel": pair_funnel,
        "pair_schema": _first_consistent(
            telemetry, "pair_candidate_schema_version"
        )
        or manifest["run_contract"].get("pair_schema"),
        "pair_candidate_window_seconds": _coalesce(
            _first_consistent(telemetry, "pair_candidate_window_seconds"),
            manifest["run_contract"].get("pair_candidate_window_seconds"),
        ),
        "pair_candidate_window_events": _first_consistent(
            telemetry, "pair_candidate_window_events"
        ),
        "candidate_gate": {
            "quantity_gate_fraction": _coalesce(
                _first_consistent(telemetry, "quantity_gate_fraction"),
                manifest["run_contract"].get("quantity_gate_fraction"),
            ),
            "limit_price_gate_ticks": _coalesce(
                _first_consistent(telemetry, "limit_price_gate_ticks"),
                manifest["run_contract"].get("limit_price_gate_ticks"),
            ),
            "config_hash": _first_consistent(
                telemetry, "candidate_gate_config_hash"
            ),
            "frozen_bundle_hash": _first_consistent(
                telemetry, "frozen_gate_bundle_hash"
            ),
            "calibration_sweep_only": manifest["run_contract"].get(
                "calibration_sweep_only"
            ),
        },
        "pair_fingerprint": _canonical_sha256(candidate_evidence_by_day),
        "candidate_hash": _canonical_sha256(candidate_evidence_by_day),
        "candidate_evidence_by_day": candidate_evidence_by_day,
        "replacement_ids": replacement_ids_by_day,
        "replacement_ids_hash": _canonical_sha256(replacement_ids_by_day),
        "response_window": response_window,
        "no_label_audit": {
            "phase": phase,
            "build_labels": manifest["build_labels"],
            "return_labels_read": False if no_label else None,
            "confirmed": no_label,
        },
        "placebo_absence": placebo_absence,
        "forbidden_path_absence": not forbidden,
        "validations": validations,
        "performance_comparisons": [],
        "execution_observability": {
            "telemetry_files": [value["_path"] for value in telemetry],
            "query_telemetry": str(
                algobench_root / "performance" / "query_telemetry.jsonl"
            ),
            "stock_day_count": len(stock_progress),
        },
    }
    samples = output_root / "performance" / "resource_samples.jsonl"
    samples.parent.mkdir(parents=True, exist_ok=True)
    samples.write_text(
        json.dumps(
            {
                "captured_at": result["created_at"],
                **resource_usage,
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write-run-manifest", action="store_true")
    mode.add_argument("--finalize", action="store_true")
    parser.add_argument("--task", required=True)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--persistent-scratch-root", required=True)
    parser.add_argument("--hot-scratch-root", required=True)
    parser.add_argument("--study-config", required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--mode", required=True)
    parser.add_argument("--build-labels", required=True)
    parser.add_argument("--canary-manifest", default="")
    parser.add_argument("--frozen-parameters-root", default="")
    parser.add_argument("--runtime-cache-root", default="")
    parser.add_argument("--task-argv-json", required=True)
    parser.add_argument("--guard-pointer")
    parser.add_argument("--business-exit-code", type=int)
    parser.add_argument("--start-epoch", type=float)
    parser.add_argument("--json-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.write_run_manifest:
        payload = _manifest_payload(args)
    else:
        if (
            args.business_exit_code is None
            or args.start_epoch is None
            or args.guard_pointer is None
        ):
            raise ValueError("finalize requires exit, start epoch, and guard pointer")
        payload = _final_payload(args)
    _atomic_json(args.json_output.expanduser().resolve(), payload)
    print(json.dumps({"status": payload.get("status", "written"), "output": str(args.json_output)}))
    return 0 if payload.get("status") != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
