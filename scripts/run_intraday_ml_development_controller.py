#!/usr/bin/env python3
"""Run one complete no-RF Development DAG under the outer formal guard."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
try:
    import resource
except ImportError:  # pragma: no cover - Windows contract/help tests.
    resource = None  # type: ignore[assignment]
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import (
    atomic_write_json, seal_declared_artifact, sha256_file,
)
from algobench.ml.contracts import (
    ContractError, StepReview, load_no_rf_contract_bundle, validate_source_review,
)
from algobench.ml.development_controller import (
    DEVELOPMENT_ARTIFACT_PATHS, DEVELOPMENT_STAGE_RESULT_ROLES,
    validate_controller_plan, validate_formal_development_authorization,
)
from algobench.ml.development_dag import (
    build_no_rf_development_dag, validate_no_rf_study_manifest_identity,
)
from algobench.ml.no_rf_contract import contains_adaboost, contains_random_forest
from algobench.ml.orchestration import render_stage_business_launcher
from algobench.ml.runtime_resources import (
    runtime_compute_from_evidence, runtime_memory_down_throttle,
)
from algobench.ml.runner import new_run_identity, register_terminated_run


_ACTIVE_CHILDREN: dict[int, subprocess.Popen[str]] = {}
_STOP_REQUESTED = False

# A task-level flock prevents simultaneous kernels, but launching multiple
# long-lived CUDA stage processes still leaves competing CUDA contexts and
# allocators resident on the one formal GPU.  The exact formal replay showed
# an 8.8x LightGBM slowdown while nonlinear and autoencoder stage processes
# were both alive, despite isolated tasks retaining their calibrated speed.
# Keep one persistent CUDA owner at stage granularity; independent CPU stages
# remain eligible through the same DAG ready queue.
_PERSISTENT_GPU_STAGES = frozenset({
    "nonlinear", "autoencoder", "structural_diagnosis", "attribution",
})


def _stage_launch_admissible(stage: str, active_stages: set[str]) -> bool:
    return not (
        stage in _PERSISTENT_GPU_STAGES
        and bool(active_stages & _PERSISTENT_GPU_STAGES)
    )


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _global_run_elapsed_seconds(global_run_id: str) -> float:
    match = re.search(r"_(\d{8}T\d{6}Z)_", global_run_id)
    if match is None:
        raise ContractError("global run id does not contain its UTC start time")
    started = datetime.strptime(
        match.group(1), "%Y%m%dT%H%M%SZ",
    ).replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - started).total_seconds())


def _wall_clock_target_breach(
    contract: dict[str, Any], *, revision: str, elapsed_wall_seconds: float,
) -> dict[str, Any]:
    return {
        "schema_version": "intraday_ml_wall_clock_target_breach_v1",
        "status": "target_breached_continuing_to_scientific_completion",
        "study_id": contract["study_id"],
        "run_id": contract["global_run_id"],
        "business_revision": revision,
        "observed_at_utc": _utc(),
        "hard_performance_target_seconds": 10_800,
        "elapsed_wall_seconds": elapsed_wall_seconds,
        "scientific_execution_terminated": False,
        "bridge_freeze_final_authorized": False,
    }


def _child_usage() -> tuple[float, float, int]:
    if resource is None:
        return 0.0, 0.0, 0
    value = resource.getrusage(resource.RUSAGE_CHILDREN)
    return float(value.ru_utime), float(value.ru_stime), int(value.ru_maxrss)


def _read(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ContractError(f"expected JSON object: {path}")
    return value


def _signal_handler(signum: int, _frame: object) -> None:
    global _STOP_REQUESTED
    _STOP_REQUESTED = True
    for child in tuple(_ACTIVE_CHILDREN.values()):
        if child.poll() is None:
            child.terminate()


def _identity(path: Path) -> dict[str, str]:
    return {"path": str(path.resolve()), "sha256": sha256_file(path)}


def _parent_mount(item: Mapping[str, Any]) -> dict[str, str]:
    return {
        "role": str(item["role"]), "producer_run_id": str(item["producer_run_id"]),
        "host_path": str(item["path"]),
        "virtual_path": f"/app/parents/{item['role']}",
        "mode": "ro", "sha256": str(item["sha256"]),
    }


def _execution_policy(contract: Mapping[str, Any]) -> dict[str, Any]:
    retries = int(contract["max_transient_retries_per_task"])
    backoff = int(contract["transient_retry_backoff_seconds"])
    if retries != 2 or backoff != 30:
        raise ContractError("formal transient retry contract differs from the approved values")
    return {
        "schema_version": "intraday_ml_stage_execution_policy_v1",
        "transient_retry": {
            "max_retries_per_task": retries,
            "backoff_seconds": backoff,
            "retryable_failures": "operational_only",
            "task_identity_preserved": True,
        },
    }


def _record_controller_failure(contract_path: Path, exc: BaseException) -> Path:
    contract = _read(contract_path)
    progress_path = Path(str(contract["progress_path"]))
    progress = _read(progress_path)
    current = progress.get("current_stage_progress")
    failed_stage = (
        str(current.get("stage"))
        if isinstance(current, Mapping) and current.get("stage")
        else "controller"
    )
    failed_units = [str(item) for item in progress.get("failed_units", ())]
    if failed_stage not in failed_units:
        failed_units.append(failed_stage)
    atomic_write_json(progress_path, {
        **progress,
        "status": "failed",
        "progress_seq": int(progress.get("progress_seq", 0)) + 1,
        "active_units": [],
        "failed_units": failed_units,
        "error_code": type(exc).__name__,
        "error": str(exc),
        "updated_at_utc": _utc(),
    })
    review_path = Path(str(contract["study_root"])) / "CONTROLLER_FAILURE_REVIEW.json"
    atomic_write_json(review_path, {
        "schema_version": "intraday_ml_controller_failure_review_v1",
        "status": "failed",
        "study_id": str(contract["study_id"]),
        "run_id": str(contract["global_run_id"]),
        "business_revision": str(contract["business_revision"]),
        "failed_stage": failed_stage,
        "error_code": type(exc).__name__,
        "error": str(exc),
        "validator_passed": False,
        "eligible_as_parent": False,
        "final_label_capability_open": False,
        "recorded_at_utc": _utc(),
    })
    return review_path


def _controller_contract_from_argv(argv: list[str]) -> Path | None:
    try:
        return Path(argv[argv.index("--controller-contract") + 1])
    except (ValueError, IndexError):
        return None


def _capability(
    *, role: str, host_path: Path, virtual_path: str, manifest_path: Path,
) -> dict[str, str]:
    if not host_path.exists():
        raise ContractError(f"capability host path is absent: {role}/{host_path}")
    return {
        "role": role, "host_path": str(host_path.resolve()),
        "virtual_path": virtual_path, "mode": "ro",
        "manifest_path": str(manifest_path.resolve()),
        "manifest_sha256": sha256_file(manifest_path),
    }


def _write_review(
    path: Path, *, study_id: str, stage: str, run_id: str, revision: str,
    parents: list[Mapping[str, Any]],
) -> None:
    artifacts = tuple({
        "role": str(item["role"]), "path": str(item["path"]),
        "sha256_or_logical_hash": str(item["sha256"]),
    } for item in parents) or ({
        "role": "formal_run_decision",
        "path": str(path.parents[1] / "contracts/FORMAL_RUN_DECISION.json"),
        "sha256_or_logical_hash": sha256_file(
            path.parents[1] / "contracts/FORMAL_RUN_DECISION.json"
        ),
    },)
    review = StepReview(
        study_id=study_id, step_id=f"authorize_{stage}", run_id=run_id,
        reviewer="codex", revision=revision, input_artifacts=artifacts,
        commands=({
            "argv": ["development_controller", "validate_parents", stage],
            "exit_code": 0, "stdout_path": str(path), "stderr_path": str(path),
        },), acceptance_checks=({
            "check_id": "same_study_validated_parent_roles", "status": "pass",
            "evidence": ",".join(str(item["role"]) for item in parents) or "root_stage",
        }, {
            "check_id": "rf_and_restricted_label_boundary", "status": "pass",
            "evidence": "rf=0; final_label_capability_open=false",
        }), unresolved_findings=(), verdict="advance", reviewed_at_utc=_utc(),
    )
    review.write_new(path)


def _source_review(proposal_path: Path, study_root: Path) -> tuple[Path, Path]:
    proposal = _read(proposal_path)
    if (
        proposal.get("schema_version") != "intraday_ml_preflight_proposal_v1"
        or proposal.get("verdict_proposal") != "advance"
        or proposal.get("development_label_values_opened") is not True
        or proposal.get("bridge_final_label_values_opened") is not False
    ):
        raise ContractError("source preflight proposal is not eligible for Development")
    path = study_root / "reviews/SOURCE_REVIEW.json"
    sidecar = study_root / "reviews/SOURCE_REVIEW.sha256"
    atomic_write_json(path, {
        "schema_version": "intraday_ml_source_review_v1",
        "source_run_root": proposal["source_run_root"],
        "formal_study_result_sha256": proposal["formal_study_result_sha256"],
        "interval_contract_sha256": proposal["interval_contract_sha256"],
        "source_business_revision": proposal["source_business_revision"],
        "source_schema_version": proposal["source_schema_version"],
        "registry_sha256": proposal["registry_sha256"],
        "factor_manifest_logical_hash": proposal["factor_manifest_logical_hash"],
        "label_manifest_logical_hashes": proposal["label_manifest_logical_hashes"],
        "reviewer": "codex", "review_policy": "exact_allowlist_fail_closed",
        "reviewed_at_utc": _utc(), "verdict": "advance",
    })
    sidecar.write_text(f"{sha256_file(path)}  SOURCE_REVIEW.json\n", encoding="ascii")
    validate_source_review(path, sidecar)
    return path, sidecar


def _dataset_capability_manifest(
    dataset_run_root: Path, study_root: Path, frozen_dataset_root: Path,
) -> Path:
    manifest = dataset_run_root / "output/dataset/MANIFEST.json"
    payload = _read(manifest)
    if payload.get("final_label_values_materialized") is not False:
        raise ContractError("dataset capability contains restricted label values")
    path = study_root / "contracts/DEVELOPMENT_DATASET_CAPABILITY_MANIFEST.json"
    atomic_write_json(path, {
        "schema_version": "intraday_ml_development_dataset_capability_v1",
        "dataset_manifest_path": str(manifest.resolve()),
        "dataset_manifest_sha256": sha256_file(manifest),
        "storage_mode": "hash_verified_frozen_full_real_dataset_adoption",
        "feature_root": str((frozen_dataset_root / "dataset/features_same_day_robust_z_clip10").resolve()),
        "label_root": str((frozen_dataset_root / "dataset/labels_development").resolve()),
        "development_date_count": len(payload.get("development_dates", ())),
        "bridge_labels_open": False, "final_labels_open": False,
    })
    return path


def _validate_result(stage: str, path: Path) -> None:
    payload = _read(path)
    if stage == "source_preflight":
        valid_status = (
            payload.get("schema_version") == "intraday_ml_preflight_proposal_v1"
            and payload.get("verdict_proposal") == "advance"
            and payload.get("bridge_final_label_values_opened") is False
        )
    else:
        allowed_status = {
            "development_review": {"advance"},
            "development_validate": {"pass"},
        }.get(stage, {"complete"})
        valid_status = payload.get("status") in allowed_status
    if not valid_status:
        raise ContractError(f"stage result status differs: {stage}")
    if contains_random_forest(payload) or contains_adaboost(payload):
        raise ContractError(f"stage result contains a user-excluded family: {stage}")
    if payload.get("restricted_label_roles_opened", []) != []:
        raise ContractError(f"stage opened restricted label roles: {stage}")
    if stage == "development_validate" and not (
        payload.get("DEVELOPMENT_COMPLETE") is True
        and payload.get("FULL_LIFECYCLE_COMPLETE") is False
        and payload.get("VALIDATOR_PASSED") is True
        and payload.get("ELIGIBLE_AS_PARENT_FOR_DESIGN_FREEZE") is True
        and payload.get("FINAL_LABEL_CAPABILITY_OPEN") is False
    ):
        raise ContractError("Development validation milestone semantics differ")


def _pump_output(
    child: subprocess.Popen[str], log_path: Path, *, append: bool = False,
) -> None:
    assert child.stdout is not None
    with log_path.open("a" if append else "x", encoding="utf-8") as handle:
        for line in child.stdout:
            handle.write(line)
            handle.flush()
            print(line, end="", flush=True)


def _progress(
    contract: Mapping[str, Any], *, sequence: int, status: str,
    completed: list[str], active: list[Mapping[str, Any]], failed: list[str],
    stage_progress: Mapping[str, Any] | None = None,
) -> None:
    atomic_write_json(Path(contract["progress_path"]), {
        "schema_version": "intraday_ml_global_development_progress_v1",
        "study_id": contract["study_id"], "run_id": contract["global_run_id"],
        "status": status, "progress_seq": sequence,
        "completed_units": len(completed), "total_units": 17,
        "completed_stages": completed, "active_units": active,
        "failed_units": failed, "retry_queue": [],
        "current_stage_progress": stage_progress,
        "rf_dispatched_count": 0, "updated_at_utc": _utc(),
    })


def _run_stage(
    *, contract: Mapping[str, Any], stage: str, run_id: str, run_root: Path,
    context: Mapping[str, Any], progress_sequence: int,
    completed: list[str], failed: list[str],
) -> tuple[int, int]:
    global _ACTIVE_CHILDREN
    context_path = run_root / "STAGE_CONTEXT.json"
    atomic_write_json(context_path, context)
    launcher_path = run_root / "business_launcher.sh"
    launcher_path.write_text(render_stage_business_launcher(
        context, context_path=context_path, repo_root=str(ROOT),
    ), encoding="utf-8", newline="\n")
    os.chmod(launcher_path, 0o755)
    child = subprocess.Popen(
        ["bash", str(launcher_path)], stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, bufsize=1,
    )
    _ACTIVE_CHILDREN[child.pid] = child
    pump = threading.Thread(
        target=_pump_output, args=(child, run_root / "stage.log"), daemon=True,
    )
    pump.start()
    stage_progress_path = run_root / f"progress/{stage}.json"
    while child.poll() is None:
        if _STOP_REQUESTED:
            child.terminate()
        current = None
        if stage_progress_path.is_file():
            try:
                current = _read(stage_progress_path)
            except (OSError, json.JSONDecodeError, ContractError):
                current = None
        _progress(
            contract, sequence=progress_sequence, status="running", completed=completed,
            active=[{"stage": stage, "run_id": run_id, "pid": child.pid}],
            failed=failed, stage_progress=current,
        )
        progress_sequence += 1
        try:
            child.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
    pump.join(timeout=5)
    _ACTIVE_CHILDREN.pop(child.pid, None)
    return int(child.returncode or 0), progress_sequence


def _launch_stage(
    *, context: Mapping[str, Any], run_root: Path, resume: bool = False,
) -> tuple[subprocess.Popen[str], threading.Thread]:
    """Launch one ready stage; the caller owns polling and finalization."""

    context_path = run_root / "STAGE_CONTEXT.json"
    launcher_path = run_root / "business_launcher.sh"
    if resume:
        if _read(context_path) != dict(context) or not launcher_path.is_file():
            raise ContractError("interrupted stage context/launcher differs")
    else:
        atomic_write_json(context_path, context)
        launcher_path.write_text(render_stage_business_launcher(
            context, context_path=context_path, repo_root=str(ROOT),
        ), encoding="utf-8", newline="\n")
        os.chmod(launcher_path, 0o755)
    child = subprocess.Popen(
        ["bash", str(launcher_path)], stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, bufsize=1,
    )
    _ACTIVE_CHILDREN[child.pid] = child
    pump = threading.Thread(
        target=_pump_output, args=(child, run_root / "stage.log"),
        kwargs={"append": resume}, daemon=True,
    )
    pump.start()
    return child, pump


def _completed_stages_from_manifest(
    manifest: Mapping[str, Any], topological_stages: tuple[str, ...],
) -> list[str]:
    """Recover only fully registered, hash-valid stage results."""

    runs = {
        str(item.get("run_id")): item
        for item in manifest.get("runs", ())
        if isinstance(item, Mapping) and item.get("status") == "complete"
    }
    active_artifacts = manifest.get("active_artifacts", {})
    if not isinstance(active_artifacts, Mapping):
        raise ContractError("study active_artifacts is not an object")
    completed: list[str] = []
    for stage in topological_stages:
        role = DEVELOPMENT_STAGE_RESULT_ROLES[stage]
        artifact = active_artifacts.get(role)
        if not isinstance(artifact, Mapping):
            continue
        producer = str(artifact.get("producer_run_id", ""))
        run = runs.get(producer)
        if run is None or str(run.get("stage")) != stage:
            raise ContractError(f"registered stage result lineage differs: {stage}")
        path = Path(str(artifact.get("path", "")))
        if not path.is_file() or sha256_file(path) != str(artifact.get("sha256")):
            raise ContractError(f"registered stage result hash differs: {stage}")
        _validate_result(stage, path)
        completed.append(stage)
    return completed


def _reconcile_superseded_stage_attempts(
    manifest_path: Path, topological_stages: tuple[str, ...],
) -> int:
    """Mark failed attempts replaced by the active validated stage producer.

    Recovery keeps every registered attempt for audit. Once a validated result
    is active, older failed attempts must no longer look like active milestone
    runs. The active-artifact lineage is authoritative; two complete validated
    producers remain an error rather than being silently resolved here.
    """

    manifest = _read(manifest_path)
    raw_runs = manifest.get("runs", [])
    active_artifacts = manifest.get("active_artifacts", {})
    if not isinstance(raw_runs, list) or not isinstance(active_artifacts, Mapping):
        raise ContractError("study run history/active_artifacts has invalid shape")
    runs = [dict(item) if isinstance(item, Mapping) else item for item in raw_runs]
    run_by_id = {
        str(item.get("run_id")): item
        for item in runs if isinstance(item, Mapping)
    }
    if len(run_by_id) != sum(isinstance(item, Mapping) for item in runs):
        raise ContractError("study run history contains duplicate/missing run_id")

    active_producer_by_stage: dict[str, str] = {}
    for stage in topological_stages:
        artifact = active_artifacts.get(DEVELOPMENT_STAGE_RESULT_ROLES[stage])
        if artifact is None:
            continue
        if not isinstance(artifact, Mapping):
            raise ContractError(f"active stage artifact is not an object: {stage}")
        producer = str(artifact.get("producer_run_id", ""))
        run = run_by_id.get(producer)
        if not isinstance(run, Mapping) or (
            str(run.get("stage")) != stage
            or run.get("status") != "complete"
            or run.get("validator_passed") is not True
        ):
            raise ContractError(f"active stage producer is not validated: {stage}")
        active_producer_by_stage[stage] = producer

    changed = 0
    for index, item in enumerate(runs):
        if not isinstance(item, Mapping):
            raise ContractError("study run history item is not an object")
        stage = str(item.get("stage", ""))
        producer = active_producer_by_stage.get(stage)
        if (
            producer is None
            or str(item.get("run_id", "")) == producer
            or item.get("superseded_by_run_id")
        ):
            continue
        if item.get("status") == "complete" and item.get("validator_passed") is True:
            raise ContractError(
                f"multiple validated stage producers require explicit review: {stage}"
            )
        updated = dict(item)
        updated["superseded_by_run_id"] = producer
        runs[index] = updated
        changed += 1

    if changed:
        updated_manifest = dict(manifest)
        updated_manifest["runs"] = runs
        atomic_write_json(manifest_path, updated_manifest)
    return changed


def _resumable_stage_run(
    *, study_root: Path, scratch_root: Path, stage: str, study_id: str,
    revision: str, parents: list[Mapping[str, Any]], completed_run_ids: set[str],
) -> tuple[str, Path, Mapping[str, Any]] | None:
    """Find an unregistered interrupted run whose immutable context still matches."""

    expected_parents = sorted(
        (str(item["role"]), str(item["producer_run_id"]), str(item["sha256"]))
        for item in parents
    )
    candidates = sorted(
        (study_root / "runs").glob(f"{stage}_*_{revision[:8]}"), reverse=True,
    )
    candidates.sort(key=lambda path: sum(
        1 for _ in (scratch_root / path.name).glob(
            "*_shards/*/SHARD_COMPLETE.json"
        )
    ), reverse=True)
    for run_root in candidates:
        run_id = run_root.name
        if run_id in completed_run_ids:
            continue
        context_path = run_root / "STAGE_CONTEXT.json"
        launcher_path = run_root / "business_launcher.sh"
        stage_scratch = scratch_root / run_id
        if not (context_path.is_file() and launcher_path.is_file() and stage_scratch.is_dir()):
            continue
        context = _read(context_path)
        actual_parents = sorted(
            (
                str(item.get("role", "")),
                str(item.get("producer_run_id", "")),
                str(item.get("sha256", "")),
            )
            for item in context.get("parents", ())
            if isinstance(item, Mapping)
        )
        if (
            context.get("stage") == stage
            and context.get("study_id") == study_id
            and context.get("run_id") == run_id
            and context.get("expected_revision") == revision
            and Path(str(context.get("run_root", ""))).resolve() == run_root.resolve()
            and Path(str(context.get("scratch_root", ""))).resolve() == stage_scratch.resolve()
            and actual_parents == expected_parents
        ):
            return run_id, run_root, context
    return None


def _adopt_completed_task_shards(
    *, source_scratch: Path, target_scratch: Path, revision: str,
) -> list[dict[str, str]]:
    """Hard-link only sealed, revision-matched task shards into a new run."""

    adopted: list[dict[str, str]] = []
    for source_group in sorted(source_scratch.glob("*_shards")):
        if not source_group.is_dir():
            continue
        target_group = target_scratch / source_group.name
        target_group.mkdir(parents=True, exist_ok=True)
        for source_shard in sorted(source_group.iterdir()):
            if not source_shard.is_dir():
                continue
            complete_path = source_shard / "SHARD_COMPLETE.json"
            result_path = source_shard / "TASK_RESULT.json"
            if not (complete_path.is_file() and result_path.is_file()):
                continue
            complete = _read(complete_path)
            task_id = str(complete.get("task_id", ""))
            if (
                complete.get("schema_version") != "intraday_ml_task_shard_v1"
                or complete.get("status") != "complete"
                or complete.get("eligible_for_reduction") is not True
                or complete.get("producer_revision") != revision
                or task_id != source_shard.name
                or complete.get("files", {}).get("TASK_RESULT.json")
                != sha256_file(result_path)
            ):
                continue
            result = _read(result_path)
            if result.get("status") != "complete" or result.get("task_id") != task_id:
                continue
            target_shard = target_group / task_id
            if target_shard.exists():
                raise ContractError(f"task shard adoption target exists: {target_shard}")
            shutil.copytree(source_shard, target_shard, copy_function=os.link)
            adopted.append({
                "task_id": task_id,
                "task_spec_logical_hash": str(
                    complete.get("task_spec_logical_hash", "")
                ),
                "source": str(source_shard.resolve()),
                "target": str(target_shard.resolve()),
            })
    return adopted


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--controller-contract", type=Path, required=True)
    args = parser.parse_args()
    contract = _read(args.controller_contract)
    required_fields = {
        "schema_version", "study_id", "study_root", "global_run_id", "global_run_root",
        "scratch_root", "input_root", "business_revision", "runtime_venv", "config_dir",
        "source_root", "source_capability_manifest", "environment_manifest",
        "initial_step_review", "controller_plan", "progress_path",
        "required_family_inventory", "excluded_family_inventory", "formal_identity",
        "contract_hashes", "max_transient_retries_per_task",
        "transient_retry_backoff_seconds", "watchdog_timeout_seconds",
        "watchdog_check_interval_seconds", "watchdog_cpu_progress",
        "watchdog_cpu_min_delta_seconds", "overall_wall_clock_limit_seconds",
        "guard_memory_max", "final_label_capability_open",
        "resource_calibration", "resource_calibration_sha256",
        "backend_freeze", "backend_freeze_sha256", "performance_admission",
        "performance_admission_sha256",
        "frozen_environment_manifest", "frozen_environment_manifest_sha256",
        "frozen_dataset_root", "frozen_dataset_manifest_sha256",
        "frozen_dataset_capability_manifest",
    }
    if set(contract) != required_fields or contract.get("schema_version") != "intraday_ml_no_rf_development_controller_contract_v1":
        raise ContractError("controller contract fields/schema differ")
    if (
        contract["final_label_capability_open"] is not False
        or contract["excluded_family_inventory"] != ["random_forest", "adaboost"]
        or contract["watchdog_timeout_seconds"] != 7200
        or contract["guard_memory_max"] != "100G"
        or contract["overall_wall_clock_limit_seconds"] != 10_800
    ):
        raise ContractError("controller RF/capability/resource contract differs")
    for path_key in (
        "resource_calibration", "backend_freeze", "performance_admission",
        "frozen_environment_manifest",
    ):
        artifact_path = Path(str(contract[path_key]))
        if (
            not artifact_path.is_file()
            or sha256_file(artifact_path) != str(contract[f"{path_key}_sha256"])
        ):
            raise ContractError(f"controller admission artifact differs: {path_key}")
    frozen_dataset_root = Path(str(contract["frozen_dataset_root"]))
    frozen_dataset_manifest = frozen_dataset_root / "dataset/MANIFEST.json"
    frozen_dataset_capability_manifest = Path(str(
        contract["frozen_dataset_capability_manifest"]
    ))
    if (
        not frozen_dataset_manifest.is_file()
        or sha256_file(frozen_dataset_manifest)
        != contract["frozen_dataset_manifest_sha256"]
        or not frozen_dataset_capability_manifest.is_file()
    ):
        raise ContractError("controller frozen dataset capability differs")
    backend_freeze = _read(Path(str(contract["backend_freeze"])))
    study_root = Path(contract["study_root"])
    resource_calibration = _read(Path(str(contract["resource_calibration"])))
    runtime_compute = runtime_compute_from_evidence(
        resource_calibration, backend_freeze,
    )
    frozen_memory_capacity_bytes = (
        int(str(runtime_compute["memory"]["dispatch_budget"]).removesuffix("G"))
        * 1024**3
    )
    resource_adaptation = runtime_memory_down_throttle(
        resource_calibration,
        frozen_capacity_bytes=frozen_memory_capacity_bytes,
    )
    resource_adaptation.update({
        "observed_at_utc": _utc(),
        "resource_calibration_sha256": str(contract["resource_calibration_sha256"]),
        "backend_freeze_sha256": str(contract["backend_freeze_sha256"]),
    })
    resource_adaptation_path = study_root / "runtime/RUNTIME_RESOURCE_ADAPTATION.json"
    if resource_adaptation_path.exists():
        existing_adaptation = _read(resource_adaptation_path)
        if (
            existing_adaptation.get("resource_calibration_sha256")
            != str(contract["resource_calibration_sha256"])
            or existing_adaptation.get("backend_freeze_sha256")
            != str(contract["backend_freeze_sha256"])
        ):
            raise ContractError("existing runtime resource adaptation differs")
    else:
        atomic_write_json(resource_adaptation_path, resource_adaptation)
    global_run_root = Path(contract["global_run_root"])
    scratch_root = Path(contract["scratch_root"])
    (scratch_root / "global_scheduler").mkdir(parents=True, exist_ok=True)
    (scratch_root / "study_shared_cache").mkdir(parents=True, exist_ok=True)
    revision = str(contract["business_revision"])
    config_dir = Path(contract["config_dir"])
    os.environ.update({
        "ALGOBENCH_ML_V2_ACTIVATION": "formal",
        "ALGOBENCH_ML_PERFORMANCE_ADMISSION": str(contract["performance_admission"]),
        "ALGOBENCH_ML_RESOURCE_CALIBRATION": str(contract["resource_calibration"]),
        "ALGOBENCH_ML_BACKEND_FREEZE": str(contract["backend_freeze"]),
        "ALGOBENCH_ML_ENVIRONMENT_MANIFEST": str(contract["frozen_environment_manifest"]),
    })
    bundle = load_no_rf_contract_bundle(config_dir)
    dag = build_no_rf_development_dag(contract["required_family_inventory"])
    plan = _read(Path(contract["controller_plan"]))
    validate_controller_plan(plan, dag)
    manifest_path = study_root / "STUDY_MANIFEST.json"
    manifest = _read(manifest_path)
    if manifest.get("producer_revision") != revision or manifest.get("identities") != contract["formal_identity"]:
        raise ContractError("controller study revision/execution identity differs")
    validate_formal_development_authorization(
        manifest,
        business_revision=revision,
        dag_logical_hash=str(plan["dag_logical_hash"]),
        controller_plan_sha256=sha256_file(Path(contract["controller_plan"])),
        formal_run_decision_sha256=sha256_file(
            study_root / "contracts/FORMAL_RUN_DECISION.json"
        ),
    )
    validate_no_rf_study_manifest_identity(
        manifest, identity=bundle.identity,
        required_families=bundle.required_families,
    )
    reconciled_attempts = _reconcile_superseded_stage_attempts(
        manifest_path, dag.topological_stages,
    )
    if reconciled_attempts:
        print(
            f"reconciled {reconciled_attempts} superseded failed stage attempt(s)",
            flush=True,
        )
        manifest = _read(manifest_path)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, _signal_handler)

    completed = _completed_stages_from_manifest(
        manifest, dag.topological_stages,
    )
    failed: list[str] = []
    sequence = 1
    source_review_identity: dict[str, str] | None = None
    dataset_run_root: Path | None = None
    dataset_data_root: Path | None = None
    dataset_capability_manifest: Path | None = None
    performance: list[dict[str, Any]] = []
    controller_started = time.monotonic()
    controller_recovered = bool(completed)
    wall_clock_target_breached = False
    if "source_preflight" in completed:
        review = study_root / "reviews/SOURCE_REVIEW.json"
        sidecar = study_root / "reviews/SOURCE_REVIEW.sha256"
        validate_source_review(review, sidecar)
        source_review_identity = {
            **_identity(review), "sidecar_path": str(sidecar.resolve()),
            "sidecar_sha256": sha256_file(sidecar),
        }
    if "dataset_build" in completed:
        dataset_artifact = manifest["active_artifacts"]["dataset_manifest"]
        dataset_run_root = study_root / "runs" / str(
            dataset_artifact["producer_run_id"]
        )
        dataset_data_root = frozen_dataset_root
        dataset_capability_manifest = (
            study_root / "contracts/DEVELOPMENT_DATASET_CAPABILITY_MANIFEST.json"
        )
        if not dataset_capability_manifest.is_file():
            raise ContractError("registered dataset capability manifest is absent")
    _progress(contract, sequence=sequence, status="running", completed=completed, active=[], failed=failed)

    data_stages = {
        "protocol_core", "raw_linear", "structural_predictive", "nonlinear",
        "advanced_sparse", "autoencoder", "structural_diagnosis",
        "combinations_portfolios", "attribution",
    }
    topological_index = {
        stage: index for index, stage in enumerate(dag.topological_stages)
    }
    pending = [
        stage for stage in dag.topological_stages if stage not in completed
    ]
    active: dict[str, dict[str, Any]] = {}
    progress_last = 0.0
    while pending or active:
        elapsed_wall_seconds = _global_run_elapsed_seconds(
            str(contract["global_run_id"]),
        )
        if elapsed_wall_seconds > 10_800 and not wall_clock_target_breached:
            # Three hours remains the performance acceptance target, but an
            # overrun must not destroy otherwise valid scientific work.  Keep
            # running to the terminal validator and publish an explicit breach
            # artifact instead of silently relaxing the target or killing the
            # incomplete study.
            atomic_write_json(
                study_root / "reviews/WALL_CLOCK_TARGET_BREACH.json",
                _wall_clock_target_breach(
                    contract, revision=revision,
                    elapsed_wall_seconds=elapsed_wall_seconds,
                ),
            )
            wall_clock_target_breached = True
        if _STOP_REQUESTED:
            raise ContractError("controller received SIGTERM")
        manifest = _read(manifest_path)
        active_artifacts = manifest["active_artifacts"]
        ready = [
            stage for stage in pending
            if all(
                isinstance(active_artifacts.get(role), dict)
                for role in dag.stage(stage).required_parent_roles
            )
            and (stage == "source_preflight" or source_review_identity is not None)
            and (stage not in data_stages or dataset_capability_manifest is not None)
        ]
        for stage in ready:
            if not _stage_launch_admissible(stage, set(active)):
                continue
            spec = dag.stage(stage)
            parents = [active_artifacts[role] for role in spec.required_parent_roles]
            completed_run_ids = {
                str(item.get("run_id")) for item in manifest.get("runs", ())
                if isinstance(item, Mapping) and item.get("status") == "complete"
            }
            reusable = _resumable_stage_run(
                study_root=study_root, scratch_root=scratch_root, stage=stage,
                study_id=str(contract["study_id"]), revision=revision,
                parents=parents, completed_run_ids=completed_run_ids,
            )
            run_id, run_root = new_run_identity(
                study_root, stage=stage, revision=revision,
            )
            stage_scratch = scratch_root / run_id
            run_root.mkdir()
            output_root = run_root / "output"
            stage_scratch.mkdir()
            output_root.mkdir()
            (run_root / "progress").mkdir()
            adopted_shards: list[dict[str, str]] = []
            if reusable is not None:
                source_run_id, _source_run_root, _source_context = reusable
                adopted_shards = _adopt_completed_task_shards(
                    source_scratch=scratch_root / source_run_id,
                    target_scratch=stage_scratch, revision=revision,
                )
                atomic_write_json(run_root / "RECOVERED_SHARD_ADOPTION.json", {
                    "schema_version": "intraday_ml_recovered_shard_adoption_v1",
                    "status": "complete",
                    "stage": stage, "run_id": run_id,
                    "source_run_id": source_run_id,
                    "producer_revision": revision,
                    "adopted_shard_count": len(adopted_shards),
                    "copy_mode": "same_filesystem_hardlink",
                    "validation": (
                        "sealed_complete_revision_task_id_and_payload_sha256"
                    ),
                    "shards": adopted_shards,
                })
            review_path = study_root / f"reviews/AUTHORIZE_{run_id}.json"
            _write_review(
                review_path, study_id=str(contract["study_id"]), stage=stage,
                run_id=run_id, revision=revision, parents=parents,
            )
            capabilities: list[dict[str, str]] = []
            for role, path_key in (
                ("resource_calibration", "resource_calibration"),
                ("backend_freeze", "backend_freeze"),
                ("performance_admission", "performance_admission"),
                ("environment_manifest", "frozen_environment_manifest"),
            ):
                artifact_path = Path(str(contract[path_key]))
                if sha256_file(artifact_path) != str(contract[f"{path_key}_sha256"]):
                    raise ContractError(f"{role} identity differs before stage launch")
                capabilities.append(_capability(
                    role=role, host_path=artifact_path,
                    virtual_path=f"/cap/contracts/{artifact_path.name}",
                    manifest_path=artifact_path,
                ))
            capabilities.append(_capability(
                role="runtime_resource_adaptation",
                host_path=resource_adaptation_path,
                virtual_path="/cap/contracts/RUNTIME_RESOURCE_ADAPTATION.json",
                manifest_path=resource_adaptation_path,
            ))
            if stage in {"source_preflight", "dataset_build"}:
                capabilities.append(_capability(
                    role="source_root", host_path=Path(contract["source_root"]),
                    virtual_path="/cap/x/source",
                    manifest_path=Path(contract["source_capability_manifest"]),
                ))
            if stage == "dataset_build":
                capabilities.append(_capability(
                    role="frozen_development_dataset",
                    host_path=frozen_dataset_root,
                    virtual_path="/cap/x/frozen_dataset",
                    manifest_path=frozen_dataset_capability_manifest,
                ))
            if stage in data_stages:
                assert dataset_run_root is not None
                assert dataset_data_root is not None
                assert dataset_capability_manifest is not None
                capabilities.extend((
                    _capability(
                        role="development_features",
                        host_path=dataset_data_root / "dataset/features_same_day_robust_z_clip10",
                        virtual_path="/cap/x/development_features",
                        manifest_path=dataset_capability_manifest,
                    ),
                    _capability(
                        role="development_labels",
                        host_path=dataset_data_root / "dataset/labels_development",
                        virtual_path="/cap/y/development_labels",
                        manifest_path=dataset_capability_manifest,
                    ),
                ))
            source = None if stage == "source_preflight" else source_review_identity
            context = {
                "schema_version": "intraday_ml_stage_context_v2", "stage": stage,
                "study_id": contract["study_id"], "study_root": str(study_root),
                "run_id": run_id, "run_root": str(run_root),
                "output_root": str(output_root), "scratch_root": str(stage_scratch),
                "runtime_venv": contract["runtime_venv"], "expected_revision": revision,
                "study_manifest": _identity(manifest_path),
                "environment_manifest": _identity(Path(contract["environment_manifest"])),
                "config_dir": str(config_dir),
                "config": _identity(config_dir / "intraday_ml_open5m_total127_v1.yaml"),
                "previous_step_review": _identity(review_path), "source_review": source,
                "parents": [_parent_mount(item) for item in parents],
                "capability_mounts": capabilities, "stage_parameters": {},
                "execution_policy": _execution_policy(contract),
            }
            child, pump = _launch_stage(context=context, run_root=run_root)
            active[stage] = {
                "run_id": run_id, "run_root": run_root,
                "output_root": output_root, "parents": parents,
                "child": child, "pump": pump, "started": time.monotonic(),
                "usage_before": _child_usage(),
                "progress_path": run_root / f"progress/{stage}.json",
                "resumed": bool(adopted_shards),
            }
            pending.remove(stage)
        if not active and pending:
            raise ContractError("cross-stage ready queue cannot make progress")

        current_progress: dict[str, Any] = {}
        active_rows = []
        for stage, state in active.items():
            child = state["child"]
            active_rows.append({
                "stage": stage, "run_id": state["run_id"], "pid": child.pid,
            })
            path = state["progress_path"]
            if path.is_file():
                try:
                    current_progress[stage] = _read(path)
                except (OSError, json.JSONDecodeError, ContractError):
                    pass
        now = time.monotonic()
        # Stage processes publish their own detailed task heartbeat.  The
        # global controller only needs a durable cross-stage snapshot every ten
        # seconds; one-second rewrites created avoidable S3FS metadata traffic.
        if now - progress_last >= 10.0:
            sequence += 1
            _progress(
                contract, sequence=sequence, status="running",
                completed=completed, active=active_rows, failed=failed,
                stage_progress={"stages": current_progress},
            )
            progress_last = now
        finished = [
            stage for stage, state in active.items()
            if state["child"].poll() is not None
        ]
        if not finished:
            time.sleep(1.0)
            continue
        for stage in sorted(finished, key=topological_index.__getitem__):
            state = active.pop(stage)
            child = state["child"]
            state["pump"].join(timeout=5)
            _ACTIVE_CHILDREN.pop(child.pid, None)
            run_id = state["run_id"]
            run_root = state["run_root"]
            output_root = state["output_root"]
            parents = state["parents"]
            usage_after = _child_usage()
            usage_before = state["usage_before"]
            performance.append({
                "stage": stage, "run_id": run_id,
                "wall_seconds": time.monotonic() - state["started"],
                "cpu_user_seconds": usage_after[0] - usage_before[0],
                "cpu_system_seconds": usage_after[1] - usage_before[1],
                "max_rss_kib": usage_after[2],
                "concurrent_stage_count_at_launch": len(active) + 1,
                "resumed_after_interruption": bool(state["resumed"]),
            })
            exit_code = int(child.returncode or 0)
            if exit_code != 0:
                for other in active.values():
                    if other["child"].poll() is None:
                        other["child"].terminate()
                failed.append(stage)
                failure_path = output_root / "CONTROLLER_STAGE_FAILURE.json"
                atomic_write_json(failure_path, {
                    "schema_version": "intraday_ml_controller_stage_failure_v1",
                    "status": "failed", "stage": stage, "run_id": run_id,
                    "exit_code": exit_code, "validator_passed": False,
                    "eligible_as_parent": False, "business_revision": revision,
                    "final_label_capability_open": False,
                })
                register_terminated_run(
                    study_root, expected_manifest_sha256=sha256_file(manifest_path),
                    run_id=run_id, stage=stage, status="failed",
                    result_path=failure_path, parent_artifacts=parents,
                    artifacts=(), validator_passed=False,
                )
                _progress(
                    contract, sequence=sequence + 1, status="failed",
                    completed=completed, active=[], failed=failed,
                )
                atomic_write_json(study_root / "FAILURE_REVIEW.json", {
                    "schema_version": "intraday_ml_development_failure_review_v1",
                    "status": "failed", "failed_stage": stage,
                    "failed_run_id": run_id, "exit_code": exit_code,
                    "validator_passed": False, "eligible_as_parent": False,
                    "final_label_capability_open": False,
                })
                return exit_code
            artifacts = []
            stage_plan = next(
                row for row in plan["stages"] if row["stage"] == stage
            )
            for item in stage_plan["artifacts"]:
                role = str(item["role"])
                path = output_root / str(item["relative_path"])
                if not path.is_file() or path.stat().st_size == 0:
                    raise ContractError(
                        f"stage artifact is absent/empty: {stage}/{role}"
                    )
                artifacts.append(seal_declared_artifact(
                    path, role=role, producer_run_id=run_id,
                ))
            result_role = DEVELOPMENT_STAGE_RESULT_ROLES[stage]
            result_path = next(
                Path(item["path"]) for item in artifacts
                if item["role"] == result_role
            )
            _validate_result(stage, result_path)
            register_terminated_run(
                study_root, expected_manifest_sha256=sha256_file(manifest_path),
                run_id=run_id, stage=stage, status="complete",
                result_path=result_path, parent_artifacts=parents,
                artifacts=artifacts, validator_passed=True,
            )
            _reconcile_superseded_stage_attempts(
                manifest_path, dag.topological_stages,
            )
            if stage == "source_preflight":
                review, sidecar = _source_review(result_path, study_root)
                source_review_identity = {
                    **_identity(review), "sidecar_path": str(sidecar.resolve()),
                    "sidecar_sha256": sha256_file(sidecar),
                }
            if stage == "dataset_build":
                dataset_run_root = run_root
                dataset_data_root = frozen_dataset_root
                dataset_capability_manifest = _dataset_capability_manifest(
                    run_root, study_root, frozen_dataset_root,
                )
            completed.append(stage)
            completed.sort(key=topological_index.__getitem__)

    final_manifest = _read(manifest_path)
    validation_artifact = final_manifest["active_artifacts"]["development_validation_result"]
    validation = _read(Path(validation_artifact["path"]))
    if validation.get("VALIDATOR_PASSED") is not True:
        raise ContractError("final Development validation did not pass")
    performance_path = study_root / "PERFORMANCE_SUMMARY.json"
    overall_wall_seconds = _global_run_elapsed_seconds(
        str(contract["global_run_id"]),
    )
    atomic_write_json(performance_path, {
        "schema_version": "intraday_ml_development_performance_v1",
        "status": "complete", "stages": performance,
        "overall_wall_seconds": overall_wall_seconds,
        "hard_performance_target_seconds": 10_800,
        "wall_clock_target_met": overall_wall_seconds <= 10_800,
        "wall_clock_target_breached": wall_clock_target_breached,
        "controller_recovered_after_interruption": controller_recovered,
        "stage_cpu_measurement_complete": not controller_recovered,
        "stage_cpu_measurement_scope": (
            "post_recovery_controller_episode_only"
            if controller_recovered else "complete_controller_lifecycle"
        ),
        "total_wall_seconds": sum(item["wall_seconds"] for item in performance),
        "total_cpu_seconds": sum(
            item["cpu_user_seconds"] + item["cpu_system_seconds"] for item in performance
        ),
        "retry_count": 0,
    })
    pointer_path = study_root / "DEVELOPMENT_RESULT_POINTER.json"
    atomic_write_json(pointer_path, {
        "schema_version": "intraday_ml_development_result_pointer_v1",
        "status": "complete", "study_id": contract["study_id"],
        "business_revision": revision,
        "development_validation_result_path": validation_artifact["path"],
        "development_validation_result_sha256": validation_artifact["sha256"],
        "performance_summary_path": str(performance_path),
        "performance_summary_sha256": sha256_file(performance_path),
        "DEVELOPMENT_COMPLETE": True, "FULL_LIFECYCLE_COMPLETE": False,
        "VALIDATOR_PASSED": True, "ELIGIBLE_AS_PARENT_FOR_DESIGN_FREEZE": True,
        "READY_FOR_DESIGN_FREEZE": True, "BRIDGE_AUTHORIZED": False,
        "FINAL_AUTHORIZED": False, "FINAL_LABEL_CAPABILITY_OPEN": False,
        "RF_DISPATCHED_COUNT": 0, "RF_ARTIFACT_COUNT": 0,
        "PERFORMANCE_TARGET_SECONDS": 10_800,
        "PERFORMANCE_TARGET_MET": overall_wall_seconds <= 10_800,
        "PERFORMANCE_TARGET_BREACHED": wall_clock_target_breached,
    })
    _progress(
        contract, sequence=sequence + 1, status="complete", completed=completed,
        active=[], failed=failed,
    )
    print(json.dumps(_read(pointer_path), sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ContractError, OSError, ValueError, KeyError) as exc:
        contract_path = _controller_contract_from_argv(sys.argv)
        if contract_path is not None and contract_path.is_file():
            try:
                _record_controller_failure(contract_path, exc)
            except (ContractError, OSError, ValueError, KeyError) as record_exc:
                print(
                    f"formal Development failure evidence recording failed: {record_exc}",
                    file=sys.stderr,
                )
        print(f"formal Development controller failed: {exc}", file=sys.stderr)
        raise SystemExit(2)
