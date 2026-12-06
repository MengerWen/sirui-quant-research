"""Typed stage contexts and fail-closed capability launcher rendering."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shlex
from typing import Any, Mapping, Sequence

from .artifacts import atomic_write_json, sha256_file
from .contracts import ContractError
from .runtime_resources import runtime_compute_from_evidence
from .task_graph import TaskGraph


HEX40 = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")
CUDA_WHEEL_LIBRARY_PATHS = (
    "/app/runtime/venv/site-packages/nvidia/cu13/lib",
    "/app/runtime/venv/site-packages/nvidia/cudnn/lib",
    "/app/runtime/venv/site-packages/nvidia/cusparselt/lib",
    "/app/runtime/venv/site-packages/nvidia/nccl/lib",
    "/app/runtime/venv/site-packages/nvidia/nvshmem/lib",
)


def materialize_task_inventory(graph: TaskGraph, output_root: Path) -> dict[str, Any]:
    """Persist the complete immutable inventory before any task is launched."""

    path = Path(output_root) / "execution/TASK_INVENTORY.json"
    record = graph.inventory_record()
    atomic_write_json(path, record)
    return {
        "path": str(path.resolve()),
        "sha256": sha256_file(path),
        "total_units": graph.total_units,
        "total_estimated_cost": graph.total_estimated_cost,
        "inventory_logical_hash": record["inventory_logical_hash"],
    }


@dataclass(frozen=True)
class StageSpec:
    script: str
    fixed_argv: tuple[str, ...]
    timeout: int
    source_review_required: bool = True


STAGE_SPECS: Mapping[str, StageSpec] = {
    "source_preflight": StageSpec("scripts/build_intraday_ml_dataset.py", ("--mode", "preflight"), 600, False),
    "dataset_build": StageSpec("scripts/build_intraday_ml_dataset.py", ("--mode", "build"), 1800),
    "protocol_core": StageSpec("scripts/run_intraday_ml_development.py", ("--batch", "protocol_core"), 900),
    "raw_linear": StageSpec("scripts/run_intraday_ml_development.py", ("--batch", "raw_linear"), 3600),
    "structural_predictive": StageSpec("scripts/run_intraday_ml_development.py", ("--batch", "structural_predictive"), 3600),
    "nonlinear": StageSpec("scripts/run_intraday_ml_development.py", ("--batch", "nonlinear"), 7200),
    "advanced_sparse": StageSpec("scripts/run_intraday_ml_development.py", ("--batch", "advanced_sparse"), 7200),
    "autoencoder": StageSpec("scripts/run_intraday_ml_development.py", ("--batch", "autoencoder"), 7200),
    "structural_diagnosis": StageSpec("scripts/run_intraday_ml_development.py", ("--batch", "structural_diagnosis"), 7200),
    "combinations_portfolios": StageSpec("scripts/run_intraday_ml_development.py", ("--batch", "combinations_portfolios"), 3600),
    "attribution": StageSpec("scripts/run_intraday_ml_development.py", ("--batch", "attribution"), 7200),
    "attribution_inputs": StageSpec("scripts/build_intraday_ml_attribution_inputs.py", (), 600),
    "pbo_inputs": StageSpec("scripts/build_intraday_ml_pbo_inputs.py", (), 600),
    "pbo": StageSpec("scripts/build_intraday_ml_pbo.py", (), 1800),
    "development_review": StageSpec("scripts/build_intraday_ml_development_review.py", (), 600),
    "development_result_build": StageSpec("scripts/build_intraday_ml_development_result.py", (), 600),
    "development_validate": StageSpec("scripts/validate_intraday_ml_development.py", (), 600),
    "freeze": StageSpec("scripts/freeze_intraday_ml_design.py", (), 600),
    "final_prediction": StageSpec("scripts/generate_intraday_ml_final_predictions.py", (), 7200),
    "final_evaluation": StageSpec("scripts/evaluate_intraday_ml_final_test.py", (), 1800),
    "result_build": StageSpec("scripts/build_intraday_ml_result.py", (), 600),
    "validate": StageSpec("scripts/validate_intraday_ml_outputs.py", (), 600),
}


CONTEXT_FIELDS = {
    "schema_version", "stage", "study_id", "study_root", "study_manifest", "run_id", "run_root",
    "output_root", "scratch_root", "runtime_venv", "expected_revision", "environment_manifest", "config_dir", "config",
    "previous_step_review", "source_review", "parents", "capability_mounts", "stage_parameters",
    "execution_policy",
}


STAGE_EXECUTION_POLICY = {
    "schema_version": "intraday_ml_stage_execution_policy_v1",
    "transient_retry": {
        "max_retries_per_task": 2,
        "backoff_seconds": 30,
        "retryable_failures": "operational_only",
        "task_identity_preserved": True,
    },
}


def _identity(value: object, name: str) -> dict[str, str]:
    if not isinstance(value, Mapping) or set(value) != {"path", "sha256"}:
        raise ContractError(f"{name} identity fields differ")
    path, digest = str(value["path"]), str(value["sha256"])
    if not PurePosixPath(path).is_absolute() or not HEX64.fullmatch(digest):
        raise ContractError(f"{name} identity is invalid")
    return {"path": path, "sha256": digest}


def _mount(value: object, *, parent: bool) -> dict[str, str]:
    required = {"role", "host_path", "virtual_path", "mode"}
    if parent:
        required |= {"producer_run_id", "sha256"}
    else:
        required |= {"manifest_path", "manifest_sha256"}
    if not isinstance(value, Mapping) or set(value) != required:
        raise ContractError("stage mount fields differ")
    result = {key: str(value[key]) for key in required}
    if not result["role"] or not PurePosixPath(result["host_path"]).is_absolute() or not PurePosixPath(result["virtual_path"]).is_absolute():
        raise ContractError("stage mount path/role is invalid")
    if result["mode"] not in {"ro", "rw"}:
        raise ContractError("stage mount mode is invalid")
    if parent:
        if result["mode"] != "ro" or not result["virtual_path"].startswith("/app/parents/") or not HEX64.fullmatch(result["sha256"]):
            raise ContractError("parent artifact mount is invalid")
    else:
        if result["mode"] != "ro" or not result["virtual_path"].startswith("/cap/"):
            raise ContractError("capability mount is invalid")
        if not PurePosixPath(result["manifest_path"]).is_absolute() or not HEX64.fullmatch(result["manifest_sha256"]):
            raise ContractError("capability manifest identity is invalid")
    return result


def _forbidden_capability(stage: str, virtual_path: str) -> bool:
    if stage in {
        "protocol_core", "raw_linear", "structural_predictive", "nonlinear",
        "advanced_sparse", "autoencoder", "structural_diagnosis",
        "combinations_portfolios", "attribution_inputs", "attribution",
        "pbo_inputs", "pbo", "development_review", "development_result_build",
        "development_validate",
    }:
        return virtual_path.startswith(("/cap/x/bridge", "/cap/y/bridge", "/cap/x/final", "/cap/y/final"))
    if stage == "freeze":
        return virtual_path.startswith(("/cap/x/bridge", "/cap/y/bridge", "/cap/x/final", "/cap/y/final"))
    if stage == "final_prediction":
        return virtual_path.startswith(("/cap/x/bridge", "/cap/y/bridge", "/cap/y/final"))
    if stage == "final_evaluation":
        allowed = (
            "/cap/y/final", "/cap/freeze", "/cap/predictions",
            "/cap/contracts",
        )
        return not virtual_path.startswith(allowed)
    return False


def validate_stage_context(raw: Mapping[str, Any]) -> dict[str, Any]:
    if set(raw) != CONTEXT_FIELDS or raw.get("schema_version") != "intraday_ml_stage_context_v2":
        raise ContractError("stage context fields/schema differ")
    stage = str(raw["stage"])
    if stage not in STAGE_SPECS:
        raise ContractError("unknown stage")
    study_id, study_root = str(raw["study_id"]), str(raw["study_root"])
    run_id, run_root = str(raw["run_id"]), str(raw["run_root"])
    output_root, scratch_root = str(raw["output_root"]), str(raw["scratch_root"])
    if not study_id or not run_id or not all(PurePosixPath(p).is_absolute() for p in (study_root, run_root, output_root, scratch_root)):
        raise ContractError("stage identity/path is invalid")
    if PurePosixPath(run_root) != PurePosixPath(study_root) / "runs" / run_id:
        raise ContractError("RUN_ROOT must equal STUDY_ROOT/runs/RUN_ID")
    if PurePosixPath(output_root) != PurePosixPath(run_root) / "output":
        raise ContractError("OUTPUT_ROOT must equal RUN_ROOT/output")
    revision = str(raw["expected_revision"])
    if not HEX40.fullmatch(revision):
        raise ContractError("expected revision is invalid")
    result = dict(raw)
    for key in ("study_manifest", "environment_manifest", "config", "previous_step_review"):
        result[key] = _identity(raw[key], key)
    config_dir = str(raw["config_dir"])
    if not PurePosixPath(config_dir).is_absolute() or PurePosixPath(result["config"]["path"]).parent != PurePosixPath(config_dir):
        raise ContractError("config path must be inside config_dir")
    runtime_venv = PurePosixPath(str(raw["runtime_venv"]))
    if not runtime_venv.is_absolute() or runtime_venv == PurePosixPath("/"):
        raise ContractError("runtime_venv must be an absolute shared environment path")
    result["runtime_venv"] = str(runtime_venv)
    source = raw["source_review"]
    if source is None:
        if STAGE_SPECS[stage].source_review_required:
            raise ContractError("source review is required for this stage")
    else:
        if not isinstance(source, Mapping) or set(source) != {"path", "sha256", "sidecar_path", "sidecar_sha256"}:
            raise ContractError("source review identity fields differ")
        result["source_review"] = _identity({"path": source["path"], "sha256": source["sha256"]}, "source_review") | {
            "sidecar_path": str(source["sidecar_path"]), "sidecar_sha256": str(source["sidecar_sha256"]),
        }
        if not PurePosixPath(str(source["sidecar_path"])).is_absolute() or not HEX64.fullmatch(str(source["sidecar_sha256"])):
            raise ContractError("source review sidecar identity is invalid")
    if not isinstance(raw["parents"], Sequence) or isinstance(raw["parents"], (str, bytes)):
        raise ContractError("parents must be a list")
    result["parents"] = [_mount(item, parent=True) for item in raw["parents"]]
    if len({item["role"] for item in result["parents"]}) != len(result["parents"]):
        raise ContractError("parent artifact roles must be unique")
    if stage in {"final_prediction", "final_evaluation"} and any(
        item["role"] == "development_validation_result" for item in result["parents"]
    ):
        raise ContractError("validated Development may only parent design freeze directly")
    if not isinstance(raw["capability_mounts"], Sequence) or isinstance(raw["capability_mounts"], (str, bytes)):
        raise ContractError("capability_mounts must be a list")
    result["capability_mounts"] = [_mount(item, parent=False) for item in raw["capability_mounts"]]
    if any(_forbidden_capability(stage, item["virtual_path"]) for item in result["capability_mounts"]):
        raise ContractError(f"forbidden capability mount for {stage}")
    virtuals = [item["virtual_path"] for item in (*result["parents"], *result["capability_mounts"])]
    if len(set(virtuals)) != len(virtuals):
        raise ContractError("virtual mount paths must be unique")
    if not isinstance(raw["stage_parameters"], Mapping) or raw["stage_parameters"]:
        raise ContractError("free-form stage parameters are forbidden")
    if raw["execution_policy"] != STAGE_EXECUTION_POLICY:
        raise ContractError("typed stage execution policy differs from the approved contract")
    result["execution_policy"] = {
        "schema_version": STAGE_EXECUTION_POLICY["schema_version"],
        "transient_retry": dict(STAGE_EXECUTION_POLICY["transient_retry"]),
    }
    return result


def load_stage_context(path: str | Path, *, expected_stage: str | None = None) -> dict[str, Any]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ContractError("stage context root must be a mapping")
    result = validate_stage_context(raw)
    if expected_stage is not None and result["stage"] != expected_stage:
        raise ContractError("stage context does not match requested stage")
    return result


def stage_context_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _observed_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_runtime_context(path: str | Path, *, expected_stage: str | None = None) -> dict[str, Any]:
    """Verify every stage-start identity before capability sandbox creation."""
    from .contracts import StepReview, validate_source_review

    ctx = load_stage_context(path, expected_stage=expected_stage)
    identities = [ctx[key] for key in ("study_manifest", "environment_manifest", "config", "previous_step_review")]
    for identity in identities:
        if _observed_sha256(identity["path"]) != identity["sha256"]:
            raise ContractError(f"stage identity hash differs: {identity['path']}")
    manifest = json.loads(Path(ctx["study_manifest"]["path"]).read_text(encoding="utf-8"))
    if manifest.get("study_id") != ctx["study_id"] or manifest.get("study_root") != ctx["study_root"]:
        raise ContractError("study manifest identity differs from stage context")
    revision = manifest.get("identities", {}).get("expected_revision")
    if revision is not None and revision != ctx["expected_revision"]:
        raise ContractError("study manifest revision differs from stage context")
    review = StepReview.load(ctx["previous_step_review"]["path"])
    if review.verdict != "advance" or review.study_id not in {None, ctx["study_id"]}:
        raise ContractError("previous STEP_REVIEW does not authorize this stage")
    source = ctx["source_review"]
    if source is not None:
        if _observed_sha256(source["path"]) != source["sha256"] or _observed_sha256(source["sidecar_path"]) != source["sidecar_sha256"]:
            raise ContractError("source review identity hash differs")
        validate_source_review(source["path"], source["sidecar_path"])
    active = manifest.get("active_artifacts")
    if not isinstance(active, Mapping):
        raise ContractError("study manifest active_artifacts is invalid")
    for parent in ctx["parents"]:
        declared = active.get(parent["role"])
        if not isinstance(declared, Mapping):
            raise ContractError(f"parent role is not active in study manifest: {parent['role']}")
        if (
            str(declared.get("producer_run_id")) != parent["producer_run_id"]
            or str(declared.get("path")) != parent["host_path"]
            or str(declared.get("sha256")) != parent["sha256"]
            or _observed_sha256(parent["host_path"]) != parent["sha256"]
        ):
            raise ContractError(f"parent artifact identity differs: {parent['role']}")
    for capability in ctx["capability_mounts"]:
        if _observed_sha256(capability["manifest_path"]) != capability["manifest_sha256"]:
            raise ContractError(f"capability manifest identity differs: {capability['role']}")
        if not Path(capability["host_path"]).exists():
            raise ContractError(f"capability host path is absent: {capability['role']}")
    return {
        "schema_version": "intraday_ml_stage_context_validation_v1",
        "stage": ctx["stage"],
        "study_id": ctx["study_id"],
        "run_id": ctx["run_id"],
        "status": "pass",
        "parent_count": len(ctx["parents"]),
        "capability_mount_count": len(ctx["capability_mounts"]),
        "stage_context_sha256": stage_context_sha256(path),
    }


def _hash_assert(path: str, digest: str) -> str:
    q = shlex.quote
    return f'test "$(sha256sum {q(path)} | awk \'{{print $1}}\')" = {q(digest)}'


def _runtime_compute(
    config_dir: str | Path, capabilities: Sequence[Mapping[str, Any]] = (),
) -> Mapping[str, Any]:
    capability_by_role = {
        str(item.get("role")): item for item in capabilities
    }
    resource = capability_by_role.get("resource_calibration")
    backend = capability_by_role.get("backend_freeze")
    if resource is not None and backend is not None:
        resource_path = Path(str(resource.get("host_path", "")))
        backend_path = Path(str(backend.get("host_path", "")))
        if resource_path.is_file() and backend_path.is_file():
            try:
                resource_value = json.loads(resource_path.read_text(encoding="utf-8"))
                backend_value = json.loads(backend_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ContractError("formal runtime evidence JSON is invalid") from exc
            return runtime_compute_from_evidence(resource_value, backend_value)
    import yaml

    path = Path(config_dir) / "intraday_ml_stage_contracts_v2.yaml"
    if not path.is_file():
        # Offline launcher-render tests use virtual POSIX mount paths.  The
        # formal launcher later hash-checks and mounts the declared config;
        # only rendering falls back to the repository's same frozen document.
        path = Path(__file__).resolve().parents[3] / "configs/intraday_ml_stage_contracts_v2.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    runtime = raw.get("runtime_compute") if isinstance(raw, Mapping) else None
    if not isinstance(runtime, Mapping):
        raise ContractError("runtime compute launcher contract is absent")
    return runtime


def _effective_global_memory_capacity_bytes(
    runtime: Mapping[str, Any], capability_by_role: Mapping[str, Mapping[str, str]],
) -> int:
    frozen = int(str(runtime["memory"]["dispatch_budget"]).removesuffix("G")) * 1024**3
    item = capability_by_role.get("runtime_resource_adaptation")
    if item is None:
        return frozen
    path = Path(item["host_path"])
    if sha256_file(path) != item["manifest_sha256"]:
        raise ContractError("runtime resource adaptation identity differs")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        effective = int(payload["effective_capacity_bytes"])
        declared_frozen = int(payload["frozen_capacity_bytes"])
        largest_task = int(payload["largest_task_memory_bytes"])
        token = int(payload["memory_token_bytes"])
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ContractError("runtime resource adaptation is invalid") from exc
    if (
        payload.get("schema_version") != "intraday_ml_runtime_resource_adaptation_v1"
        or payload.get("status") != "pass"
        or payload.get("upward_adaptation") is not False
        or payload.get("numerical_identity_change") is not False
        or declared_frozen != frozen
        or token != 64 * 1024**2
        or not largest_task <= effective <= frozen
        or effective % token
    ):
        raise ContractError("runtime resource adaptation contract differs")
    return effective


def render_launcher(
    context: Mapping[str, Any], *, context_path: str | Path,
    repo_root: str = "/home/wenjie/src/sirui-quant-research", guarded: bool = True,
) -> str:
    ctx = validate_stage_context(context)
    stage, spec, q = ctx["stage"], STAGE_SPECS[ctx["stage"]], shlex.quote
    parents = list(ctx["parents"])
    capabilities = list(ctx["capability_mounts"])
    capability_by_role = {item["role"]: item for item in capabilities}
    runtime = _runtime_compute(ctx["config_dir"], capabilities)
    cpu = runtime["cpu"]
    memory = runtime["memory"]
    gpu = runtime["gpu"]
    global_memory_capacity_bytes = _effective_global_memory_capacity_bytes(
        runtime, capability_by_role,
    )
    gpu_stage = stage in {
        "nonlinear", "autoencoder", "attribution", "final_prediction",
    }
    gpu_device_stage = gpu_stage or stage == "structural_diagnosis"
    lock_name = str(gpu["exclusive_lock"]) if gpu_stage else "heavy_task"
    global_token_root = str(
        PurePosixPath(ctx["scratch_root"]).parent / "global_scheduler"
    )
    study_shared_cache_root = str(
        PurePosixPath(ctx["scratch_root"]).parent / "study_shared_cache"
    )
    identity_asserts = [
        _hash_assert(ctx["study_manifest"]["path"], ctx["study_manifest"]["sha256"]),
        _hash_assert(ctx["environment_manifest"]["path"], ctx["environment_manifest"]["sha256"]),
        _hash_assert(ctx["config"]["path"], ctx["config"]["sha256"]),
        _hash_assert(ctx["previous_step_review"]["path"], ctx["previous_step_review"]["sha256"]),
    ]
    if ctx["source_review"] is not None:
        identity_asserts.extend([
            _hash_assert(ctx["source_review"]["path"], ctx["source_review"]["sha256"]),
            _hash_assert(ctx["source_review"]["sidecar_path"], ctx["source_review"]["sidecar_sha256"]),
        ])
    identity_asserts.extend(_hash_assert(item["host_path"], item["sha256"]) for item in parents)
    identity_asserts.extend(_hash_assert(item["manifest_path"], item["manifest_sha256"]) for item in capabilities)
    bwrap: list[str] = [
        "/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
        "--ro-bind", "/usr", "/usr", "--ro-bind-try", "/bin", "/bin",
        "--ro-bind-try", "/lib", "/lib", "--ro-bind-try", "/lib64", "/lib64",
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        "--dir", "/app", "--dir", "/app/config", "--dir", "/app/study", "--dir", "/app/study_tree", "--dir", "/app/context",
        "--dir", "/app/runtime", "--dir", "/app/parents", "--dir", "/cap", "--dir", "/work", "--dir", "/work/output",
        "--dir", "/work/scratch", "--dir", "/work/progress", "--dir", "/work/global_scheduler",
        "--dir", "/work/study_shared_cache",
        "--ro-bind", repo_root, "/app/repo", "--ro-bind", ctx["config_dir"], "/app/config",
        "--ro-bind", ctx["runtime_venv"], "/app/runtime/venv",
        "--setenv", "HOME", "/tmp", "--setenv", "TMPDIR", "/tmp",
        "--setenv", "PATH", "/app/runtime/venv/bin:/usr/bin:/bin",
        "--setenv", "LANG", "C.UTF-8", "--setenv", "LC_ALL", "C.UTF-8",
        "--setenv", "TZ", "UTC", "--setenv", "PYTHONHASHSEED", "0",
        "--setenv", "ALGOBENCH_ML_GLOBAL_TOKEN_ROOT", "/work/global_scheduler",
        "--setenv", "ALGOBENCH_ML_GLOBAL_CPU_CAPACITY", str(cpu["dispatch_slots"]),
        "--setenv", "ALGOBENCH_ML_GLOBAL_MEMORY_CAPACITY_BYTES", str(global_memory_capacity_bytes),
        "--setenv", "ALGOBENCH_ML_GLOBAL_GPU_CAPACITY", str(gpu["workers"]),
        "--setenv", "ALGOBENCH_ML_STUDY_SHARED_CACHE_ROOT", "/work/study_shared_cache",
        "--setenv", "OMP_NUM_THREADS", str(cpu["per_model_library_threads"]),
        "--setenv", "OPENBLAS_NUM_THREADS", str(cpu["per_model_library_threads"]),
        "--setenv", "MKL_NUM_THREADS", str(cpu["per_model_library_threads"]),
        "--setenv", "NUMEXPR_NUM_THREADS", str(cpu["per_model_library_threads"]),
        "--setenv", "VECLIB_MAXIMUM_THREADS", str(cpu["per_model_library_threads"]),
        "--setenv", "BLIS_NUM_THREADS", str(cpu["per_model_library_threads"]),
        "--setenv", "PYTHONPATH", ":".join((
            "/app/repo/lv2_snapshot_workspace/src",
            "/app/repo/因子/lowlat/src",
            "/app/repo/因子/clusterlob/src",
            "/app/repo/因子/factor_lab/src",
            "/app/repo/因子/algobench/src",
        )),
        "--setenv", "ALGOBENCH_ML_V2_ACTIVATION", "formal",
        "--ro-bind", ctx["study_manifest"]["path"], "/app/study/STUDY_MANIFEST.json",
        "--ro-bind", ctx["previous_step_review"]["path"], "/app/study/PREVIOUS_STEP_REVIEW.json",
        "--ro-bind", str(context_path), "/app/context/STAGE_CONTEXT.json",
    ]
    if stage == "structural_diagnosis":
        structural_runtime = runtime.get("structural_diagnosis")
        if structural_runtime is None and "resource_calibration" not in capability_by_role:
            # Legacy/offline launcher-render fixtures predate measured stage
            # resources. Formal launchers always mount resource calibration.
            structural_runtime = {
                "cpu_workers": 1, "cpu_tokens": 1,
                "memory_token_bytes": 8 * 1024**3,
            }
        if not isinstance(structural_runtime, Mapping):
            raise ContractError("structural diagnosis runtime calibration is absent")
        bwrap.extend((
            "--setenv", "ALGOBENCH_ML_STRUCTURAL_CPU_WORKERS",
            str(int(structural_runtime["cpu_workers"])),
            "--setenv", "ALGOBENCH_ML_STRUCTURAL_CPU_TOKENS",
            str(int(structural_runtime["cpu_tokens"])),
            "--setenv", "ALGOBENCH_ML_STRUCTURAL_MEMORY_TOKEN_BYTES",
            str(int(structural_runtime["memory_token_bytes"])),
        ))
    execution_contract_env = {
        "resource_calibration": (
            "ALGOBENCH_ML_RESOURCE_CALIBRATION",
            "ALGOBENCH_ML_RESOURCE_CALIBRATION_SHA256",
        ),
        "backend_freeze": (
            "ALGOBENCH_ML_BACKEND_FREEZE",
            "ALGOBENCH_ML_BACKEND_FREEZE_SHA256",
        ),
        "performance_admission": (
            "ALGOBENCH_ML_PERFORMANCE_ADMISSION",
            "ALGOBENCH_ML_PERFORMANCE_ADMISSION_SHA256",
        ),
        "environment_manifest": (
            "ALGOBENCH_ML_ENVIRONMENT_MANIFEST",
            "ALGOBENCH_ML_ENVIRONMENT_MANIFEST_SHA256",
        ),
        "runtime_resource_adaptation": (
            "ALGOBENCH_ML_RUNTIME_RESOURCE_ADAPTATION",
            "ALGOBENCH_ML_RUNTIME_RESOURCE_ADAPTATION_SHA256",
        ),
    }
    for role, (path_env, hash_env) in execution_contract_env.items():
        item = capability_by_role.get(role)
        if item is not None:
            bwrap.extend((
                "--setenv", path_env, item["virtual_path"],
                "--setenv", hash_env, item["manifest_sha256"],
            ))
    native_library = capability_by_role.get("adaboost_native_library")
    if native_library is not None:
        backend_item = capability_by_role.get("backend_freeze")
        if backend_item is None:
            raise ContractError("native Ada capability requires backend freeze")
        try:
            backend_document = json.loads(
                Path(backend_item["host_path"]).read_text(encoding="utf-8")
            )
            frozen_library = backend_document["families"]["adaboost"][
                "native_library"
            ]
            native_sha256 = str(frozen_library["sha256"])
        except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ContractError("native Ada frozen library identity is invalid") from exc
        if not HEX64.fullmatch(native_sha256):
            raise ContractError("native Ada frozen library hash is invalid")
        identity_asserts.append(_hash_assert(
            native_library["host_path"], native_sha256,
        ))
        bwrap.extend((
            "--setenv", "ALGOBENCH_ADABOOST_NATIVE_LIBRARY",
            native_library["virtual_path"],
            "--setenv", "ALGOBENCH_ADABOOST_NATIVE_LIBRARY_SHA256",
            native_sha256,
        ))
    if stage in {"development_validate", "validate"}:
        bwrap.extend((
            "--ro-bind", str(PurePosixPath(ctx["study_root"]) / "registry.jsonl"),
            "/app/study/registry.jsonl",
        ))
    if stage in {"development_validate", "validate"}:
        bwrap.extend(("--ro-bind", ctx["study_root"], "/app/study_tree"))
    if gpu_device_stage:
        bwrap.extend((
            "--setenv", "LD_LIBRARY_PATH", ":".join(CUDA_WHEEL_LIBRARY_PATHS),
        ))
        for device_path in ("/dev/nvidia0", "/dev/nvidiactl", "/dev/nvidia-uvm", "/dev/nvidia-uvm-tools"):
            bwrap.extend(("--dev-bind-try", device_path, device_path))
    virtual_parent_dirs: set[str] = set()
    for item in (*parents, *capabilities):
        parent = PurePosixPath(item["virtual_path"]).parent
        while str(parent) not in {"/", "/app", "/app/parents", "/cap"}:
            virtual_parent_dirs.add(str(parent))
            parent = parent.parent
    for directory in sorted(virtual_parent_dirs, key=lambda value: (value.count("/"), value)):
        bwrap.extend(("--dir", directory))
    if ctx["source_review"] is not None:
        bwrap.extend((
            "--ro-bind", ctx["source_review"]["path"], "/app/study/SOURCE_REVIEW.json",
            "--ro-bind", ctx["source_review"]["sidecar_path"], "/app/study/SOURCE_REVIEW.sha256",
        ))
    for item in (*parents, *capabilities):
        bwrap.extend(("--ro-bind", item["host_path"], item["virtual_path"]))
    bwrap.extend((
        "--bind", ctx["output_root"], "/work/output", "--bind", ctx["scratch_root"], "/work/scratch",
        "--bind", global_token_root, "/work/global_scheduler",
        "--bind", study_shared_cache_root, "/work/study_shared_cache",
        "--bind", str(PurePosixPath(ctx["run_root"]) / "progress"), "/work/progress", "--chdir", "/app/repo",
    ))
    bwrap.extend(("/app/runtime/venv/bin/python", f"/app/repo/{spec.script}", *spec.fixed_argv,
                  "--config", "/app/config/intraday_ml_open5m_total127_v1.yaml", "--output-root", "/work/output",
                  "--scratch-root", "/work/scratch", "--stage-context", "/app/context/STAGE_CONTEXT.json"))
    command = " \\\n    ".join(q(token) for token in bwrap)
    echoed = " ".join((
        "STUDY_ID", "STUDY_ROOT", "STUDY_MANIFEST_SHA256", "RUN_ID", "RUN_ROOT", "OUTPUT_ROOT",
        "RUN_SCRATCH_ROOT", "ML_PYTHON", "ENVIRONMENT_MANIFEST_SHA256", "EXPECTED_REVISION",
        "SOURCE_REVIEW_SHA256", "PREVIOUS_STEP_REVIEW_SHA256", "STAGE_CONTEXT_SHA256",
    ))
    source_sha = "" if ctx["source_review"] is None else ctx["source_review"]["sha256"]
    stage_exec = (
        f'''exec "$ML_PYTHON" scripts/run_guarded.py \\
  --name "$RUN_ID" --cpu-quota {int(cpu['scope_quota_cores']) * 100}% \\
  --memory-high {q(str(memory['memory_high']))} --memory-max {q(str(memory['memory_max']))} \\
  --memory-swap-max {q(str(memory['swap_max']))} \\
  --manifest-pointer --manifest-out "$RUN_ROOT/guard_manifest.json" --log "$RUN_ROOT/formal.log" \\
  --lock-name {q(lock_name)} --watchdog-timeout {spec.timeout} --watchdog-check-interval 30 \\
  --watchdog-path "$RUN_ROOT/progress/{stage}.json" --watchdog-cpu-progress -- \\
  {command}'''
        if guarded else f"exec {command}"
    )
    return f"""#!/usr/bin/env bash
set -euo pipefail
cd {q(repo_root)}
source scripts/server-env.sh
STAGE={q(stage)}
STUDY_ID={q(ctx['study_id'])}
STUDY_ROOT={q(ctx['study_root'])}
STUDY_MANIFEST_SHA256={q(ctx['study_manifest']['sha256'])}
RUN_ID={q(ctx['run_id'])}
RUN_ROOT={q(ctx['run_root'])}
OUTPUT_ROOT={q(ctx['output_root'])}
RUN_SCRATCH_ROOT={q(ctx['scratch_root'])}
RUNTIME_VENV={q(ctx['runtime_venv'])}
ML_PYTHON="$RUNTIME_VENV/bin/python"
SHARED_ENV_LOCK="$RUNTIME_VENV/.project-environment-install.lock"
ENVIRONMENT_MANIFEST_SHA256={q(ctx['environment_manifest']['sha256'])}
EXPECTED_REVISION={q(ctx['expected_revision'])}
SOURCE_REVIEW_SHA256={q(source_sha)}
PREVIOUS_STEP_REVIEW_SHA256={q(ctx['previous_step_review']['sha256'])}
STAGE_CONTEXT_SHA256={q(stage_context_sha256(context_path))}
printf '%s\\n' {q(echoed)}
printf '%s\\n' "$STUDY_ID" "$STUDY_ROOT" "$STUDY_MANIFEST_SHA256" "$RUN_ID" "$RUN_ROOT" "$OUTPUT_ROOT" "$RUN_SCRATCH_ROOT" "$ML_PYTHON" "$ENVIRONMENT_MANIFEST_SHA256" "$EXPECTED_REVISION" "$SOURCE_REVIEW_SHA256" "$PREVIOUS_STEP_REVIEW_SHA256" "$STAGE_CONTEXT_SHA256"
test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain=v1)"
test -x "$ML_PYTHON"
exec 8>"$SHARED_ENV_LOCK"
flock -s 8
test -x /usr/bin/bwrap
{"test -x /usr/bin/nvidia-smi" if gpu_stage else ":"}
{"test -z \"$(/usr/bin/nvidia-smi --query-compute-apps=pid --format=csv,noheader,nounits)\"" if gpu_stage and guarded else ":"}
test -d "$RUN_ROOT" && test -d "$OUTPUT_ROOT" && test -d "$RUN_SCRATCH_ROOT" && test -d "$RUN_ROOT/progress" && test -d {q(global_token_root)}
test "$(sha256sum {q(str(context_path))} | awk '{{print $1}}')" = "$STAGE_CONTEXT_SHA256"
{chr(10).join(identity_asserts)}
sha256sum --check "$STUDY_ROOT/runtime/SHA256SUMS"
"$ML_PYTHON" scripts/validate_intraday_ml_stage_context.py --stage "$STAGE" --stage-context {q(str(context_path))}
{stage_exec}
"""


def render_stage_business_launcher(
    context: Mapping[str, Any], *, context_path: str | Path,
    repo_root: str = "/home/wenjie/src/sirui-quant-research",
) -> str:
    """Render one sandboxed stage command without a nested guard/lock."""

    return render_launcher(
        context, context_path=context_path, repo_root=repo_root, guarded=False,
    )
