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

import pyarrow.parquet as pq
import yaml


SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
CALIBRATION_TASKS = {
    "canary_select",
    "canary",
    "single_day_sweep",
    "five_day_calibration",
    "single_day_fixed_policy",
    "five_day_kernel_calibration",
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


def _candidate_gate_report_evidence(
    algobench_root: Path,
) -> tuple[dict[str, Any], list[str]]:
    root = (
        algobench_root
        / "candidate_gate_calibration"
        / "candidate_gate_calibration_v2"
    )
    paths = {
        "matrix": root / "candidate_gate_matrix.parquet",
        "summary": root / "candidate_gate_summary.json",
        "report": root / "candidate_gate_report.md",
        "kernel_scale_summary": root / "kernel_scale_summary.json",
        "kernel_scale_report": root / "kernel_scale_report.md",
    }
    evidence: dict[str, Any] = {
        "schema_version": "candidate_gate_report_evidence_v1",
        "root": str(root.resolve()),
        "files": {
            name: {
                "path": str(path.resolve()),
                "exists": path.is_file(),
                "sha256": _sha256(path) if path.is_file() else None,
            }
            for name, path in paths.items()
        },
    }
    failures = [
        f"candidate_gate_{name}_missing"
        for name, path in paths.items()
        if not path.is_file()
    ]
    if failures:
        evidence["status"] = "failed"
        evidence["failures"] = sorted(failures)
        return evidence, sorted(failures)

    try:
        summary = _json(paths["summary"])
        scales = _json(paths["kernel_scale_summary"])
        matrix = pq.ParquetFile(paths["matrix"]).read().to_pandas()
    except (OSError, TypeError, ValueError, KeyError) as exc:
        failures.append(
            f"candidate_gate_artifact_unreadable:{type(exc).__name__}"
        )
        evidence["status"] = "failed"
        evidence["failures"] = sorted(failures)
        return evidence, sorted(failures)

    quantity_grid = [0.05, 0.10, 0.20, 0.30, 0.50, 1.00]
    price_grid = [0, 1, 2, 3, 5, 10]
    required_columns = {
        "quantity_gate_fraction",
        "limit_price_gate_ticks",
        "accepted_edge_count",
        "candidate_coverage",
        "stability_accepted_edge_count",
        "stability_candidate_coverage",
    }
    if summary.get("schema_version") != "candidate_gate_calibration_v2":
        failures.append("candidate_gate_summary_schema_mismatch")
    if summary.get("recommendation_status") != "freezable":
        failures.append("candidate_gate_recommendation_not_freezable")
    if summary.get("quantity_grid") != quantity_grid:
        failures.append("candidate_gate_quantity_grid_mismatch")
    if summary.get("price_grid") != price_grid:
        failures.append("candidate_gate_price_grid_mismatch")
    if summary.get("grid_cell_count") != 36:
        failures.append("candidate_gate_grid_cell_count_mismatch")
    stability = summary.get("stability_checks")
    if (
        not isinstance(stability, Mapping)
        or not stability
        or not all(value is True for value in stability.values())
    ):
        failures.append("candidate_gate_stability_checks_failed")
    candidate_hash = summary.get("candidate_hash")
    if not SHA256_PATTERN.fullmatch(str(candidate_hash)):
        failures.append("candidate_gate_candidate_hash_invalid")
    quote_hashes = summary.get("quote_metadata_hashes")
    if (
        not isinstance(quote_hashes, list)
        or not quote_hashes
        or any(
            not SHA256_PATTERN.fullmatch(str(value))
            for value in quote_hashes
        )
    ):
        failures.append("candidate_gate_quote_metadata_hashes_invalid")
    identities = summary.get("quote_tick_source_identities")
    if not isinstance(identities, list) or not identities:
        failures.append("candidate_gate_quote_source_identity_missing")
    elif any(
        not isinstance(identity, Mapping)
        or identity.get("price_unit_semantics")
        != "normalized_quote_tick_v1"
        or identity.get("quote_metadata_schema_version")
        != "formal_quote_tick_metadata_v1"
        or identity.get("source_pair_schema_version")
        != "pair_candidates_v4"
        or identity.get("source_pair_fingerprint_version")
        != "pair_candidate_fingerprint_v4"
        or identity.get("pair_candidate_fingerprint_version")
        != "pair_candidate_fingerprint_v4"
        or str(identity.get("raw_units_per_tick")) != "100"
        or not SHA256_PATTERN.fullmatch(
            str(identity.get("quote_metadata_hash"))
        )
        or not SHA256_PATTERN.fullmatch(
            str(identity.get("quote_rule_sha256"))
        )
        for identity in identities
    ):
        failures.append("candidate_gate_quote_source_identity_invalid")

    cage = summary.get("price_cage_stratification")
    if not isinstance(cage, Mapping):
        failures.append("candidate_gate_price_cage_missing")
        cage = {}
    else:
        if cage.get("schema_version") != "price_cage_stratification_v1":
            failures.append("candidate_gate_price_cage_schema_mismatch")
        if cage.get("status") != "complete":
            failures.append("candidate_gate_price_cage_incomplete")
        if cage.get("all_strata_conserved") is not True:
            failures.append("candidate_gate_price_cage_not_conserved")
        strata = cage.get("strata")
        if (
            not isinstance(strata, list)
            or not strata
            or any(
                not isinstance(row, Mapping)
                or row.get("conserved") is not True
                for row in strata
            )
        ):
            failures.append("candidate_gate_price_cage_strata_invalid")
        distance_histogram = cage.get(
            "replacement_old_tick_distance_histogram"
        )
        if (
            not isinstance(distance_histogram, Mapping)
            or int(distance_histogram.get("1", 0)) <= 0
        ):
            failures.append("candidate_gate_one_tick_candidate_missing")

    if not required_columns.issubset(matrix.columns):
        failures.append("candidate_gate_matrix_columns_missing")
    else:
        keys = {
            (float(row.quantity_gate_fraction), int(row.limit_price_gate_ticks))
            for row in matrix.itertuples(index=False)
        }
        expected_keys = {
            (quantity, price)
            for quantity in quantity_grid
            for price in price_grid
        }
        if len(matrix) != 36 or keys != expected_keys:
            failures.append("candidate_gate_matrix_grid_mismatch")
        price_sensitive = False
        monotonic = True
        for quantity in quantity_grid:
            selected = matrix.loc[
                matrix["quantity_gate_fraction"].eq(quantity)
            ].sort_values("limit_price_gate_ticks")
            for column in (
                "accepted_edge_count",
                "candidate_coverage",
                "stability_accepted_edge_count",
                "stability_candidate_coverage",
            ):
                values = selected[column].astype(float)
                price_sensitive = price_sensitive or values.nunique() > 1
                monotonic = monotonic and values.is_monotonic_increasing
        for price in price_grid:
            selected = matrix.loc[
                matrix["limit_price_gate_ticks"].eq(price)
            ].sort_values("quantity_gate_fraction")
            for column in (
                "accepted_edge_count",
                "candidate_coverage",
                "stability_accepted_edge_count",
                "stability_candidate_coverage",
            ):
                monotonic = monotonic and selected[
                    column
                ].astype(float).is_monotonic_increasing
        if not price_sensitive:
            failures.append("candidate_gate_price_grid_not_identifiable")
        if not monotonic:
            failures.append("candidate_gate_matrix_not_monotonic")

    if scales.get("schema_version") != "formal_kernel_scales_intraday_gate_v2":
        failures.append("candidate_gate_kernel_scale_schema_mismatch")
    if scales.get("candidate_hash") != candidate_hash:
        failures.append("candidate_gate_kernel_candidate_hash_mismatch")
    if scales.get("quantity_gate_fraction") != summary.get(
        "recommended_quantity_gate_fraction"
    ):
        failures.append("candidate_gate_kernel_quantity_gate_mismatch")
    if scales.get("limit_price_gate_ticks") != summary.get(
        "recommended_limit_price_gate_ticks"
    ):
        failures.append("candidate_gate_kernel_price_gate_mismatch")

    evidence.update(
        {
            "status": "passed" if not failures else "failed",
            "failures": sorted(set(failures)),
            "recommendation_status": summary.get("recommendation_status"),
            "recommended_quantity_gate_fraction": summary.get(
                "recommended_quantity_gate_fraction"
            ),
            "recommended_limit_price_gate_ticks": summary.get(
                "recommended_limit_price_gate_ticks"
            ),
            "candidate_hash": candidate_hash,
            "quote_metadata_hashes": quote_hashes,
            "quote_tick_source_identities": identities,
            "stability_checks": stability,
            "price_cage_stratification": cage,
            "matrix_grid_cell_count": len(matrix),
            "kernel_scales": scales,
        }
    )
    return evidence, sorted(set(failures))


def _fixed_policy_artifact_evidence(
    output_root: Path,
    *,
    require_kernel_scales: bool,
) -> tuple[dict[str, Any], list[str]]:
    paths = {
        "fixed_policy_report": output_root / "fixed_candidate_policy_report.json",
        "kernel_scales": output_root / "kernel_scales.json",
    }
    evidence: dict[str, Any] = {
        "schema_version": "fixed_policy_artifact_evidence_v1",
        "files": {},
    }
    failures: list[str] = []
    documents: dict[str, dict[str, Any]] = {}
    for name, path in paths.items():
        if name == "kernel_scales" and not require_kernel_scales:
            continue
        evidence["files"][name] = {
            "path": str(path.resolve()),
            "exists": path.is_file(),
            "sha256": _sha256(path) if path.is_file() else None,
        }
        if not path.is_file():
            failures.append(f"{name}_missing")
            continue
        try:
            documents[name] = _json(path)
        except (OSError, TypeError, ValueError) as exc:
            failures.append(f"{name}_unreadable:{type(exc).__name__}")
    policy = documents.get("fixed_policy_report")
    if policy is not None:
        expected = {
            "schema_version": "fixed_candidate_policy_report_v1",
            "candidate_policy_schema_version": "fixed_candidate_policy_v1",
            "quantity_gate_fraction": 0.10,
            "ordinary_price_hard_gate": False,
            "price_semantics_version": "continuous_price_no_hard_gate_v1",
            "acceptance_status": "passed",
        }
        if any(policy.get(key) != value for key, value in expected.items()):
            failures.append("fixed_policy_report_contract_mismatch")
        if policy.get("acceptance_failures") != []:
            failures.append("fixed_policy_report_failures_nonempty")
    kernels = documents.get("kernel_scales")
    if kernels is not None:
        expected = {
            "schema_version": (
                "formal_kernel_scales_intraday_fixed_policy_v1"
            ),
            "candidate_policy_schema_version": "fixed_candidate_policy_v1",
            "quantity_gate_fraction": 0.10,
            "ordinary_price_hard_gate": False,
            "price_semantics_version": "continuous_price_no_hard_gate_v1",
            "stability_status": "passed",
            "acceptance_status": "passed",
        }
        if any(kernels.get(key) != value for key, value in expected.items()):
            failures.append("fixed_policy_kernel_contract_mismatch")
        scales = kernels.get("scales")
        if (
            not isinstance(scales, Mapping)
            or len(scales) != 6
            or any(
                not isinstance(value, Mapping)
                or int(value.get("positive_sample_count", 0)) <= 0
                for value in scales.values()
            )
        ):
            failures.append("fixed_policy_kernel_positive_samples_missing")
    if policy is not None and kernels is not None:
        if policy.get("candidate_policy_hash") != kernels.get(
            "candidate_policy_hash"
        ):
            failures.append("fixed_policy_hash_mismatch")
    evidence.update(
        {
            "status": "passed" if not failures else "failed",
            "failures": sorted(set(failures)),
            "fixed_policy_report": policy or {},
            "kernel_scales": kernels or {},
        }
    )
    return evidence, sorted(set(failures))


def _tree_usage(root: Path) -> dict[str, int]:
    files = tuple(path for path in root.rglob("*") if path.is_file()) if root.exists() else ()
    return {
        "files": len(files),
        "bytes": sum(path.stat().st_size for path in files),
    }


def _tree_is_empty(root: Path) -> bool:
    if not root.exists():
        return True
    if not root.is_dir():
        return False
    return next(root.iterdir(), None) is None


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


def _collect_named_sha256(value: object, names: set[str]) -> list[str]:
    values: set[str] = set()
    if isinstance(value, Mapping):
        for raw_name, child in value.items():
            name = str(raw_name)
            if (
                name in names
                and isinstance(child, str)
                and SHA256_PATTERN.fullmatch(child)
            ):
                values.add(child)
            values.update(_collect_named_sha256(child, names))
    elif isinstance(value, (list, tuple)):
        for child in value:
            values.update(_collect_named_sha256(child, names))
    return sorted(values)


def _frozen_parameter_identity(root: Path | None) -> dict[str, Any] | None:
    if root is None:
        return None
    candidates = (
        root if root.is_file() else root / "parameters.yaml",
        root
        / "calibration"
        / "open3m_v1"
        / "parameters"
        / "params_frozen.yaml",
    )
    path = next((value for value in candidates if value.is_file()), None)
    if path is None:
        raise FileNotFoundError(
            f"frozen parameter file is missing under {root}"
        )
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, Mapping):
        raise ValueError("frozen parameter document must be a mapping")
    provenance = document.get("provenance")
    policy = document.get("candidate_policy")
    gate = document.get("candidate_gate")
    runtime_policy = policy if isinstance(policy, Mapping) else gate
    if not isinstance(provenance, Mapping) or not isinstance(
        runtime_policy, Mapping
    ):
        raise ValueError("frozen parameter evidence is incomplete")
    return {
        "path": str(path.resolve()),
        "sha256": _sha256(path),
        "schema_version": document.get("schema_version"),
        "revision": document.get("revision"),
        "pair_schema": document.get("pair_schema"),
        "candidate_gate_schema": document.get("candidate_gate_schema"),
        "candidate_policy_schema_version": document.get(
            "candidate_policy_schema_version"
        ),
        "candidate_policy_hash": document.get("candidate_policy_hash"),
        "price_semantics_version": document.get("price_semantics_version"),
        "quantity_gate_fraction": document.get("quantity_gate_fraction"),
        "ordinary_price_hard_gate": document.get(
            "ordinary_price_hard_gate"
        ),
        "bundle_content_sha256": document.get("bundle_content_sha256"),
        "price_unit_semantics": document.get("price_unit_semantics"),
        "candidate_hash": provenance.get(
            "kernel_candidate_hash",
            provenance.get("candidate_hash"),
        ),
        "fixed_policy_report_sha256": provenance.get(
            "fixed_policy_report_sha256"
        ),
        "kernel_scale_report_sha256": provenance.get(
            "kernel_scale_report_sha256"
        ),
        "gate_report_sha256": provenance.get("gate_report_sha256"),
        "candidate_gate_matrix_sha256": provenance.get(
            "candidate_gate_matrix_sha256"
        ),
        "quote_metadata_hashes": (
            document.get("quote_metadata_hashes")
            or _collect_named_sha256(
                document.get("quote_tick_evidence"),
                {"quote_metadata_hash"},
            )
        ),
        "candidate_policy": dict(runtime_policy),
    }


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
    candidate_policy = dict(raw.get("candidate_policy", {}))
    quantity_policy = dict(candidate_policy.get("quantity", {}))
    ordinary_price = dict(candidate_policy.get("ordinary_price", {}))
    response = dict(raw.get("response", {}))
    return {
        "study_id": raw.get("study_id"),
        "phase": phase,
        "factor_window_id": raw.get("factor_window_id"),
        "pair_schema": raw.get("pair_schema"),
        "candidate_gate_schema": raw.get("candidate_gate_schema"),
        "candidate_policy_schema_version": candidate_policy.get(
            "schema_version"
        ),
        "price_semantics_version": raw.get("price_semantics_version"),
        "pair_candidate_window_seconds": pairing.get(
            "pair_candidate_window_seconds"
        ),
        "pair_candidate_window_events": pairing.get(
            "pair_candidate_window_events"
        ),
        "quantity_gate_fraction": (
            quantity_policy.get("max_fraction")
            if candidate_policy
            else selected.get("gate_sweep_quantity_gate_fraction")
            if phase == "calibration"
            else pairing.get("quantity_gate_fraction")
        ),
        "limit_price_gate_ticks": (
            None
            if candidate_policy
            else selected.get("gate_sweep_limit_price_gate_ticks")
            if phase == "calibration"
            else pairing.get("limit_price_gate_ticks")
        ),
        "ordinary_price_hard_gate": ordinary_price.get(
            "hard_distance_gate"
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
        "frozen_parameter_identity": _frozen_parameter_identity(frozen),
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


def _evaluation_stage_evidence(
    output_root: Path,
    *,
    manifest: Mapping[str, Any],
    guard_pointer: Path | None,
    guard_manifest: str | None,
) -> tuple[dict[str, Any], list[str]]:
    failures: list[str] = []
    path = output_root / "EVALUATION_STAGES.json"
    if not path.is_file():
        return {}, ["evaluation_stage_ledger_missing"]
    payload = _json(path)
    expected_order = (
        "panel_labels",
        "factor_evaluation",
        "output_validation",
    )
    stages = payload.get("stages")
    if (
        payload.get("schema_version") != "intraday_evaluation_stages_v1"
        or payload.get("status") != "completed"
        or tuple(payload.get("stage_order", ())) != expected_order
        or not isinstance(stages, Mapping)
    ):
        failures.append("evaluation_stage_ledger_contract_failed")
        stages = {}
    expected_pointer = str(guard_pointer) if guard_pointer else None
    identities: set[str] = set()
    stage_evidence: dict[str, Any] = {}
    for name in expected_order:
        record = stages.get(name)
        if not isinstance(record, Mapping):
            failures.append(f"evaluation_stage_missing:{name}")
            continue
        identity = record.get("input_identity")
        if isinstance(identity, Mapping):
            identities.add(
                json.dumps(
                    identity,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
        else:
            failures.append(f"evaluation_stage_input_missing:{name}")
            identity = {}
        output_hash = str(record.get("output_manifest_sha256", ""))
        if (
            record.get("status") != "completed"
            or record.get("exit_code") != 0
            or record.get("failures")
            or not record.get("started_at")
            or not record.get("ended_at")
            or record.get("guard_pointer") != expected_pointer
            or not SHA256_PATTERN.fullmatch(output_hash)
            or not record.get("output_inventory")
        ):
            failures.append(f"evaluation_stage_failed:{name}")
        if (
            identity.get("business_revision")
            != manifest.get("business_revision")
            or identity.get("study_config_sha256")
            != manifest.get("study_config_sha256")
            or identity.get("frozen_parameters_sha256")
            != manifest.get("frozen_parameters_sha256")
        ):
            failures.append(f"evaluation_stage_identity_mismatch:{name}")
        for key in ("evaluation_config_sha256", "registry_sha256"):
            if not SHA256_PATTERN.fullmatch(str(identity.get(key, ""))):
                failures.append(
                    f"evaluation_stage_identity_missing:{name}:{key}"
                )
        stage_evidence[name] = dict(record)
    if len(identities) != 1:
        failures.append("evaluation_stage_input_identity_not_constant")
    evaluation_manifest = (
        output_root
        / "algobench"
        / "evaluations"
        / "evaluation=intraday_open3m_vwap0944_0945_v1"
        / "manifest.json"
    )
    validation_path = output_root / "INTRADAY_VALIDATION.json"
    validation = _json(validation_path) if validation_path.is_file() else {}
    if not evaluation_manifest.is_file():
        failures.append("formal_evaluation_manifest_missing")
    if validation.get("status") != "complete":
        failures.append("intraday_validation_not_complete")
    return {
        "schema_version": payload.get("schema_version"),
        "status": payload.get("status"),
        "ledger": str(path),
        "ledger_sha256": _sha256(path),
        "guard_manifest": guard_manifest,
        "guard_manifest_sha256": (
            _sha256(Path(guard_manifest))
            if guard_manifest and Path(guard_manifest).is_file()
            else None
        ),
        "stages": stage_evidence,
        "evaluation_manifest": (
            str(evaluation_manifest)
            if evaluation_manifest.is_file()
            else None
        ),
        "evaluation_manifest_sha256": (
            _sha256(evaluation_manifest)
            if evaluation_manifest.is_file()
            else None
        ),
        "intraday_validation": (
            {
                "path": str(validation_path),
                "sha256": _sha256(validation_path),
                "status": validation.get("status"),
            }
            if validation_path.is_file()
            else None
        ),
    }, sorted(set(failures))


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
    *,
    calibration_sweep_only: bool = True,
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
    quantity_unobservable = counter(
        "pair_quantity_unobservable_rejected_count"
    )
    quantity_distance = counter("pair_quantity_distance_rejected_count")
    ordinary_price_unobservable = counter(
        "pair_ordinary_price_unobservable_rejected_count"
    )
    ordinary_price_distance = counter(
        "pair_ordinary_price_distance_rejected_count"
    )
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
        + quantity_unobservable
        + quantity_distance
        + ordinary_price_unobservable
        + ordinary_price_distance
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

    expected_contract = (
        "fixed_policy_calibration_v1"
        if calibration_sweep_only
        else "fixed_policy_evaluation_v1"
    )
    if calibration_sweep_only:
        required_sinks = ("calibration", "gate_calibration", "summary")
    else:
        day_required_sinks = {
            tuple(str(value) for value in day_funnel.get("required_sinks", ()))
            for day in telemetry
            for day_funnel in (day.get("pair_candidate_funnel"),)
            if isinstance(day_funnel, Mapping)
        }
        if len(day_required_sinks) != 1:
            failures.append("evaluation_required_sinks_not_consistent")
            required_sinks = tuple(sorted(sink_telemetry))
        else:
            required_sinks = next(iter(day_required_sinks))
        if not required_sinks:
            failures.append("evaluation_required_sinks_empty")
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
        "quantity_unobservable_rejected_count": (
            "pair_quantity_unobservable_rejected_count"
        ),
        "quantity_distance_rejected_count": (
            "pair_quantity_distance_rejected_count"
        ),
        "ordinary_price_unobservable_rejected_count": (
            "pair_ordinary_price_unobservable_rejected_count"
        ),
        "ordinary_price_distance_rejected_count": (
            "pair_ordinary_price_distance_rejected_count"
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
            reported.get("schema_version") != "pair_candidate_funnel_v2"
            or reported.get("contract") != expected_contract
        ):
            failures.append(f"day_pair_funnel_contract_mismatch:{date}")
        if tuple(reported.get("required_sinks", ())) != required_sinks:
            failures.append(f"day_pair_required_sinks_mismatch:{date}")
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
        "schema_version": "pair_candidate_funnel_v2",
        "contract": expected_contract,
        "raw_enumerated_pair_count": raw,
        "basic_rejected_count": basic,
        "segment_rejected_count": segment,
        "missing_segment_rejected_count": missing_segment,
        "quantity_unobservable_rejected_count": quantity_unobservable,
        "quantity_distance_rejected_count": quantity_distance,
        "ordinary_price_unobservable_rejected_count": (
            ordinary_price_unobservable
        ),
        "ordinary_price_distance_rejected_count": ordinary_price_distance,
        "quantity_gate_rejected_count": (
            quantity_unobservable + quantity_distance
        ),
        "limit_price_gate_rejected_count": ordinary_price_distance,
        "special_price_unobservable_rejected_count": special_price,
        "price_marketability_gate_rejected_count": (
            ordinary_price_distance + special_price
        ),
        "price_hard_gate_applied": False,
        "gate_accepted_count": gate_accepted,
        "overlap_checked_count": overlap_checked,
        "overlap_rejected_count": overlap_rejected,
        "candidate_accepted_count": candidate_accepted,
        "candidate_rows": candidate_rows,
        "required_sinks": list(required_sinks),
        "sink_consumed_rows": dict(sorted(sink_rows.items())),
        "calibration_sink_consumed_rows": sink_rows.get("calibration"),
        "gate_calibration_sink_consumed_rows": sink_rows.get(
            "gate_calibration"
        ),
        "summary_sink_consumed_rows": sink_rows.get("summary"),
        "upstream_conserved": upstream_conserved,
        "candidate_conserved": candidate_conserved,
        "all_sink_rows_conserved": all_sink_rows_conserved,
        # Compatibility fields remain projections of the same real counters.
        "pair_raw_time_window_count": raw,
        "pair_candidate_raw_pair_count": raw,
        "pair_candidate_basic_rejected_count": basic,
        "pair_candidate_segment_rejected_count": segment,
        "pair_candidate_missing_segment_rejected_count": missing_segment,
        "pair_qty_gate_rejected_count": (
            quantity_unobservable + quantity_distance
        ),
        "pair_limit_price_gate_rejected_count": ordinary_price_distance,
        "pair_quantity_unobservable_rejected_count": quantity_unobservable,
        "pair_quantity_distance_rejected_count": quantity_distance,
        "pair_ordinary_price_unobservable_rejected_count": (
            ordinary_price_unobservable
        ),
        "pair_ordinary_price_distance_rejected_count": (
            ordinary_price_distance
        ),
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


def _fixed_policy_identity_failures(
    telemetry: Sequence[Mapping[str, Any]],
) -> list[str]:
    failures: list[str] = []
    policy_hashes: set[str] = set()
    for day in telemetry:
        date = str(day.get("date", "unknown"))
        expected = {
            "pair_candidate_schema_version": "pair_candidates_v5",
            "candidate_policy_schema_version": "fixed_candidate_policy_v1",
            "quantity_gate_fraction": 0.10,
            "ordinary_price_hard_gate": False,
            "price_semantics_version": "continuous_price_no_hard_gate_v1",
            "pair_ordinary_price_distance_rejected_count": 0,
        }
        for key, value in expected.items():
            if day.get(key) != value:
                failures.append(f"fixed_policy_identity_mismatch:{date}:{key}")
        policy_hash = str(day.get("candidate_policy_hash", ""))
        if not SHA256_PATTERN.fullmatch(policy_hash):
            failures.append(f"fixed_policy_hash_invalid:{date}")
        else:
            policy_hashes.add(policy_hash)
    if len(policy_hashes) != 1:
        failures.append("fixed_policy_hash_not_unique")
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


def _quote_tick_summary(
    telemetry: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    failures: list[str] = []
    contracts: list[Mapping[str, Any]] = []
    validations: dict[str, Any] = {}
    histograms: dict[str, Any] = {}
    for day in telemetry:
        date = str(day.get("date", "unknown"))
        contract = day.get("quote_tick_contract")
        if not isinstance(contract, Mapping):
            failures.append(f"quote_tick_contract_missing:{date}")
        else:
            contracts.append(contract)
            if (
                contract.get("price_unit_semantics")
                != "normalized_quote_tick_v1"
            ):
                failures.append(f"price_unit_semantics_mismatch:{date}")
            if contract.get("status") != "passed":
                failures.append(f"quote_tick_contract_failed:{date}")
        validation = day.get("quote_tick_daily_validation")
        if not isinstance(validation, Mapping):
            failures.append(f"quote_tick_daily_validation_missing:{date}")
        else:
            validations[date] = dict(validation)
            if validation.get("status") != "passed":
                failures.append(f"quote_tick_daily_validation_failed:{date}")
        distances = day.get("price_distance_histograms")
        if not isinstance(distances, Mapping):
            failures.append(f"price_distance_histograms_missing:{date}")
        else:
            histograms[date] = dict(distances)
    expected = sum(int(value.get("expected_stock_count", 0)) for value in contracts)
    covered = sum(
        int(value.get("metadata_covered_count", 0)) for value in contracts
    )
    missing = sum(
        int(value.get("metadata_missing_count", 0)) for value in contracts
    )
    conflicting = sum(
        int(value.get("metadata_conflicting_count", 0)) for value in contracts
    )
    rule_hits = sum(int(value.get("rule_hit_count", 0)) for value in contracts)
    rule_uncovered = sum(
        int(value.get("rule_uncovered_count", 0)) for value in contracts
    )
    alignment = sum(
        int(value.get("alignment_failure_count", 0)) for value in contracts
    )
    scalar_mismatch = sum(
        int(value.get("scalar_vector_mismatch_count", 0))
        for value in contracts
    )
    quote_hashes = sorted(
        {
            str(item)
            for value in contracts
            for item in value.get("quote_metadata_hashes", ())
            if str(item)
        }
    )
    rule_hashes = sorted(
        {
            str(item)
            for value in contracts
            for item in value.get("quote_rule_sha256", ())
            if str(item)
        }
    )
    if contracts:
        if covered + missing + conflicting != expected:
            failures.append("quote_metadata_reconciliation_mismatch")
        if rule_hits + rule_uncovered != expected:
            failures.append("quote_rule_coverage_reconciliation_mismatch")
        if missing:
            failures.append("quote_metadata_missing")
        if conflicting:
            failures.append("quote_metadata_conflicting")
        if rule_uncovered:
            failures.append("quote_rule_uncovered")
        if alignment:
            failures.append("post_round_tick_alignment_failure")
        if scalar_mismatch:
            failures.append("scalar_vector_tick_mismatch")
    rqdata = {
        name: sum(
            int(value.get(name, 0))
            for value in validations.values()
        )
        for name in (
            "rqdata_match_count",
            "rqdata_mismatch_count",
            "rqdata_invalid_tick_size_count",
            "rqdata_unavailable_count",
        )
    }
    rqdatac_versions = sorted(
        {
            str(value.get("rqdatac_version", "")).strip()
            for value in validations.values()
            if str(value.get("rqdatac_version", "")).strip()
        }
    )
    rqdatac_basic_hashes = sorted(
        {
            str(value.get("rqdatac_basic_sha256", "")).strip()
            for value in validations.values()
            if str(value.get("rqdatac_basic_sha256", "")).strip()
        }
    )
    rqdata_license_sources = sorted(
        {
            str(value.get("rqdata_license_source", "")).strip()
            for value in validations.values()
            if str(value.get("rqdata_license_source", "")).strip()
        }
    )
    credential_present = sorted(
        {
            bool(value.get("credential_present", False))
            for value in validations.values()
        }
    )
    rqdata.update(
        {
            "rqdatac_versions": rqdatac_versions,
            "rqdatac_basic_sha256": rqdatac_basic_hashes,
            "rqdata_license_sources": rqdata_license_sources,
            "credential_present": credential_present,
        }
    )
    if rqdata["rqdata_mismatch_count"]:
        failures.append("rqdata_tick_size_mismatch")
    if rqdata["rqdata_invalid_tick_size_count"]:
        failures.append("rqdata_invalid_tick_size")
    if rqdata["rqdata_unavailable_count"]:
        failures.append("rqdata_unavailable")
    if validations and (
        rqdatac_versions != ["3.5.3.1"]
        or rqdatac_basic_hashes
        != [
            "e4d7ecc7186fc7d16ce86e4365d1a9cb5fad854426bc893ba566f4e2a7cc3372"
        ]
        or rqdata_license_sources != ["server_secure_runtime"]
    ):
        failures.append("rqdata_provenance_mismatch")
    contract_summary = {
        "schema_version": "formal_quote_tick_contract_summary_v1",
        "price_unit_semantics": "normalized_quote_tick_v1",
        "expected_stock_count": expected,
        "metadata_covered_count": covered,
        "metadata_missing_count": missing,
        "metadata_conflicting_count": conflicting,
        "rule_hit_count": rule_hits,
        "rule_uncovered_count": rule_uncovered,
        "alignment_failure_count": alignment,
        "scalar_vector_mismatch_count": scalar_mismatch,
        "quote_metadata_hashes": quote_hashes,
        "quote_rule_sha256": rule_hashes,
        "status": "passed" if not failures else "failed",
    }
    evidence = {
        "quote_tick_daily_validation": dict(sorted(validations.items())),
        "price_distance_histograms": dict(sorted(histograms.items())),
        "quote_rule_coverage": {
            "expected_identity_count": expected,
            "rule_hit_count": rule_hits,
            "rule_uncovered_count": rule_uncovered,
            "source_sha256": rule_hashes,
            "reconciled": rule_hits + rule_uncovered == expected,
        },
        "rqdata_corroboration": rqdata,
    }
    return contract_summary, evidence, sorted(set(failures))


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
        calibration_sweep_only=phase == "calibration",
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
    quote_tick_contract, quote_evidence, quote_failures = (
        _quote_tick_summary(telemetry)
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
    evaluation_stages: dict[str, Any] = {}
    evaluation_stage_failures: list[str] = []
    if args.task == "evaluation_full":
        evaluation_stages, evaluation_stage_failures = (
            _evaluation_stage_evidence(
                output_root,
                manifest=manifest,
                guard_pointer=pointer,
                guard_manifest=guard_path,
            )
        )
    candidate_gate_report: dict[str, Any] = {}
    candidate_gate_report_failures: list[str] = []
    if args.task == "five_day_calibration":
        (
            candidate_gate_report,
            candidate_gate_report_failures,
        ) = _candidate_gate_report_evidence(algobench_root)
    fixed_policy_artifacts: dict[str, Any] = {}
    fixed_policy_artifact_failures: list[str] = []
    if args.task in {
        "single_day_fixed_policy",
        "five_day_kernel_calibration",
    }:
        (
            fixed_policy_artifacts,
            fixed_policy_artifact_failures,
        ) = _fixed_policy_artifact_evidence(
            output_root,
            require_kernel_scales=(
                args.task == "five_day_kernel_calibration"
            ),
        )
    resource_usage = dict(guard.get("resource_usage", {})) if guard else {}
    resource_evidence = (
        dict(guard.get("resource_evidence", {})) if guard else {}
    )
    output_usage = _tree_usage(output_root)
    algobench_usage = _tree_usage(algobench_root)
    persistent_usage = _tree_usage(persistent)
    hot_usage = _tree_usage(hot)
    business_status = "completed" if business_exit == 0 else "failed"
    acceptance_failures = [
        f"validation_failed:{name}"
        for name, passed in validations.items()
        if not passed
    ]
    strict_acceptance = args.task in {
        "single_day_sweep",
        "five_day_calibration",
        "single_day_fixed_policy",
        "five_day_kernel_calibration",
        "frozen_single_day",
        "evaluation_smoke",
        "evaluation_single_day_full",
        "evaluation_full",
    }
    if strict_acceptance:
        acceptance_failures.extend(funnel_failures)
        acceptance_failures.extend(universe_failures)
        if phase == "calibration":
            acceptance_failures.extend(day_bucket_failures)
        acceptance_failures.extend(quote_failures)
        acceptance_failures.extend(evaluation_stage_failures)
        acceptance_failures.extend(candidate_gate_report_failures)
        acceptance_failures.extend(fixed_policy_artifact_failures)
        acceptance_failures.extend(
            _candidate_identity_failures(telemetry)
        )
        if args.task in {
            "single_day_fixed_policy",
            "five_day_kernel_calibration",
            "frozen_single_day",
            "evaluation_smoke",
            "evaluation_single_day_full",
            "evaluation_full",
        }:
            acceptance_failures.extend(
                _fixed_policy_identity_failures(telemetry)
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
        if (
            hot_usage["files"] != 0
            or hot_usage["bytes"] != 0
            or not _tree_is_empty(hot)
        ):
            acceptance_failures.append("hot_scratch_not_empty")
    acceptance_failures = sorted(set(acceptance_failures))
    acceptance_status = "passed" if not acceptance_failures else "failed"
    status = (
        "completed"
        if business_status == "completed" and acceptance_status == "passed"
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
        "frozen_parameter_identity": manifest.get(
            "frozen_parameter_identity"
        ),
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
        "universe_reconciliation": stock_universe,
        "day_bucket_reconciliation": day_bucket_reconciliation,
        "sink_telemetry": sink_telemetry,
        "sink_reconciliation": {
            "required_sinks": pair_funnel["required_sinks"],
            "candidate_rows": pair_funnel["candidate_rows"],
            "all_sink_rows_conserved": pair_funnel[
                "all_sink_rows_conserved"
            ],
        },
        "pair_funnel": pair_funnel,
        "funnel_reconciliation": pair_funnel,
        "quote_tick_contract": quote_tick_contract,
        "quote_metadata_hashes": quote_tick_contract[
            "quote_metadata_hashes"
        ],
        **quote_evidence,
        "evaluation_stages": evaluation_stages,
        "intraday_validation": evaluation_stages.get(
            "intraday_validation"
        ),
        "candidate_gate_report": candidate_gate_report,
        "fixed_policy_artifacts": fixed_policy_artifacts,
        "resource_evidence_status": {
            "status": (
                "complete"
                if not _complete_resource_evidence(
                    resource_usage, resource_evidence
                )
                else "incomplete"
            ),
            "failures": _complete_resource_evidence(
                resource_usage, resource_evidence
            ),
        },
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
        "candidate_policy": {
            "schema_version": _coalesce(
                _first_consistent(
                    telemetry, "candidate_policy_schema_version"
                ),
                manifest["run_contract"].get(
                    "candidate_policy_schema_version"
                ),
            ),
            "policy_hash": _first_consistent(
                telemetry, "candidate_policy_hash"
            ),
            "quantity_gate_fraction": _coalesce(
                _first_consistent(telemetry, "quantity_gate_fraction"),
                manifest["run_contract"].get("quantity_gate_fraction"),
            ),
            "ordinary_price_hard_gate": _coalesce(
                _first_consistent(
                    telemetry, "ordinary_price_hard_gate"
                ),
                manifest["run_contract"].get(
                    "ordinary_price_hard_gate"
                ),
            ),
            "price_semantics_version": _coalesce(
                _first_consistent(
                    telemetry, "price_semantics_version"
                ),
                manifest["run_contract"].get("price_semantics_version"),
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
