"""Shared CLI and atomic progress primitives for formal ML stages."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import time
from typing import Any, Mapping

try:
    import resource
except ImportError:  # pragma: no cover - Windows-only test/import compatibility.
    resource = None  # type: ignore[assignment]

from .artifacts import atomic_write_json
from .contracts import ContractError
from .orchestration import load_stage_context


THREAD_ENVIRONMENT_VARIABLES = (
    "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "BLIS_NUM_THREADS",
)
RUNTIME_COMPUTE_CONSUMPTION_PATHS = frozenset({
    "cpu.scope_quota_cores", "cpu.dispatch_slots", "cpu.per_model_library_threads",
    "cpu.torch_num_threads", "cpu.torch_num_interop_threads", "cpu.torch_dataloader_workers",
    "memory.dispatch_budget", "memory.memory_high", "memory.memory_max", "memory.swap_max",
    "gpu.allowed_families", "gpu.workers", "gpu.device", "gpu.memory_budget", "gpu.exclusive_lock",
    "scheduler.backend", "scheduler.gpu_executor",
    "scheduler.gpu_worker_process_affinity", "scheduler.upward_adaptation",
    "scheduler.safety_down_throttle",
})
_THREADPOOL_LIMITER: Any | None = None


def _resource_bytes(value: object, *, field: str) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        if value < 0:
            raise ContractError(f"{field} must be non-negative")
        return value
    if not isinstance(value, str) or not value.endswith("G") or not value[:-1].isdigit():
        raise ContractError(f"{field} must be a non-negative integer or integer GiB string")
    return int(value[:-1]) * 1024**3


def resolve_runtime_compute(stage_contract: Mapping[str, Any]) -> Mapping[str, Any]:
    """Read every runtime leaf and return the normalized executable contract."""

    runtime = stage_contract.get("runtime_compute")
    if not isinstance(runtime, Mapping):
        raise ContractError("runtime compute contract is absent")
    try:
        cpu, memory, gpu, scheduler = (
            runtime["cpu"], runtime["memory"], runtime["gpu"], runtime["scheduler"],
        )
        scope_quota_cores = int(cpu["scope_quota_cores"])
        dispatch_slots = int(cpu["dispatch_slots"])
        library_threads = int(cpu["per_model_library_threads"])
        torch_num_threads = int(cpu["torch_num_threads"])
        torch_interop_threads = int(cpu["torch_num_interop_threads"])
        dataloader_workers = int(cpu["torch_dataloader_workers"])
        dispatch_budget = _resource_bytes(memory["dispatch_budget"], field="dispatch_budget")
        memory_high = _resource_bytes(memory["memory_high"], field="memory_high")
        memory_max = _resource_bytes(memory["memory_max"], field="memory_max")
        swap_max = _resource_bytes(memory["swap_max"], field="swap_max")
        allowed_families = tuple(str(item) for item in gpu["allowed_families"])
        gpu_workers = int(gpu["workers"])
        gpu_device = str(gpu["device"])
        gpu_memory_budget = _resource_bytes(gpu["memory_budget"], field="gpu.memory_budget")
        gpu_lock = str(gpu["exclusive_lock"])
        scheduler_backend = str(scheduler["backend"])
        gpu_executor = str(scheduler["gpu_executor"])
        gpu_worker_process_affinity = str(scheduler["gpu_worker_process_affinity"])
        upward_adaptation = str(scheduler["upward_adaptation"])
        safety_down_throttle = str(scheduler["safety_down_throttle"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ContractError("runtime compute leaf is absent or ill-typed") from exc
    if not (
        0 < scope_quota_cores <= 16
        and 0 < dispatch_slots <= 16
    ):
        raise ContractError("runtime CPU dispatch/quota contract is inconsistent")
    if min(library_threads, torch_num_threads, torch_interop_threads) < 1 or dataloader_workers < 0:
        raise ContractError("runtime thread contract is invalid")
    if not 0 < dispatch_budget <= memory_high <= memory_max or swap_max != 0:
        raise ContractError("runtime memory contract is inconsistent")
    gpu_family_universe = {"xgboost", "lightgbm", "ae_ridge", "raw_plus_ae_ridge", "pspline_gam"}
    if set(allowed_families) - gpu_family_universe or gpu_workers not in {0, 1}:
        raise ContractError("runtime GPU family/worker contract is inconsistent")
    if gpu_workers == 0:
        if allowed_families or gpu_device != "cpu" or gpu_memory_budget != 0 or gpu_lock != "none":
            raise ContractError("zero-GPU runtime contract is inconsistent")
    elif (
        not allowed_families or gpu_device != "cuda:0"
        or gpu_memory_budget <= 0 or gpu_lock != "gpu0"
    ):
        raise ContractError("enabled GPU runtime contract is inconsistent")
    if (
        scheduler_backend != "process"
        or gpu_executor != "dedicated_fresh_process_per_gpu_task"
        or gpu_worker_process_affinity
        != "one_task_per_process_with_family_executor_isolation"
        or upward_adaptation != "forbidden_after_freeze"
        or safety_down_throttle != "allowed_and_logged"
    ):
        raise ContractError("runtime scheduler adaptation contract is inconsistent")
    return {
        "scope_quota_cores": scope_quota_cores, "dispatch_slots": dispatch_slots,
        "per_model_library_threads": library_threads, "torch_num_threads": torch_num_threads,
        "torch_num_interop_threads": torch_interop_threads,
        "torch_dataloader_workers": dataloader_workers,
        "dispatch_budget_bytes": dispatch_budget, "memory_high_bytes": memory_high,
        "memory_max_bytes": memory_max, "swap_max_bytes": swap_max,
        "gpu_allowed_families": allowed_families, "gpu_workers": gpu_workers,
        "gpu_device": gpu_device, "gpu_memory_budget_bytes": gpu_memory_budget,
        "gpu_exclusive_lock": gpu_lock, "scheduler_backend": scheduler_backend,
        "gpu_executor": gpu_executor,
        "gpu_worker_process_affinity": gpu_worker_process_affinity,
        "upward_adaptation": upward_adaptation,
        "safety_down_throttle": safety_down_throttle,
    }


def add_common_stage_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--stage-context", type=Path, required=True)


def load_virtual_stage_context(path: Path, *, stage: str) -> dict[str, Any]:
    return load_stage_context(path, expected_stage=stage)


def parent_path(context: Mapping[str, Any], role: str) -> Path:
    matches = [item for item in context["parents"] if item["role"] == role]
    if len(matches) != 1:
        raise ContractError(f"stage requires exactly one parent artifact role: {role}")
    return Path(matches[0]["virtual_path"])


def capability_path(context: Mapping[str, Any], role: str) -> Path:
    matches = [item for item in context["capability_mounts"] if item["role"] == role]
    if len(matches) != 1:
        raise ContractError(f"stage requires exactly one capability role: {role}")
    return Path(matches[0]["virtual_path"])


TORCH_RUNTIME_STAGES = frozenset({"autoencoder", "structural_diagnosis", "final_prediction"})


def configure_torch_device_visibility(
    normalized: Mapping[str, Any], *, stage: str,
) -> str | None:
    """Hide CUDA from CPU-only torch stages before torch is imported.

    ``torch.manual_seed`` seeds every visible device.  Leaving a physical GPU
    visible to a CPU-only process can therefore allocate a CUDA context even
    when every tensor remains on CPU.  Preserve any administrator-provided GPU
    mapping for approved GPU stages, but make the CPU-only contract explicit.
    """

    if stage not in TORCH_RUNTIME_STAGES:
        return os.environ.get("CUDA_VISIBLE_DEVICES")
    if int(normalized["gpu_workers"]) == 0:
        if normalized["gpu_device"] != "cpu":
            raise ContractError("zero-GPU runtime must use the CPU device")
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
    return os.environ.get("CUDA_VISIBLE_DEVICES")


def configure_runtime_compute(
    stage_contract: Mapping[str, Any], *, stage: str, output_root: Path,
) -> Mapping[str, Any]:
    """Apply and verify the frozen per-process thread contract."""

    global _THREADPOOL_LIMITER
    runtime = stage_contract.get("runtime_compute")
    normalized = resolve_runtime_compute(stage_contract)
    cuda_visible_devices = configure_torch_device_visibility(normalized, stage=stage)
    library_threads = int(normalized["per_model_library_threads"])
    for name in THREAD_ENVIRONMENT_VARIABLES:
        os.environ[name] = str(library_threads)
    from threadpoolctl import threadpool_info, threadpool_limits

    _THREADPOOL_LIMITER = threadpool_limits(limits=library_threads)
    pools = threadpool_info()
    invalid = [
        item for item in pools
        if int(item.get("num_threads", library_threads)) != library_threads
    ]
    if invalid:
        raise ContractError(f"native thread pools differ from runtime contract: {invalid}")
    torch_record: Mapping[str, Any] | None = None
    if stage in TORCH_RUNTIME_STAGES:
        import torch

        torch.use_deterministic_algorithms(True)
        torch.backends.cudnn.benchmark = False
        torch.backends.cudnn.deterministic = True
        torch.backends.mkldnn.enabled = True
        torch.set_float32_matmul_precision("highest")
        if torch.get_num_threads() != int(normalized["torch_num_threads"]):
            torch.set_num_threads(int(normalized["torch_num_threads"]))
        if torch.get_num_interop_threads() != int(normalized["torch_num_interop_threads"]):
            torch.set_num_interop_threads(int(normalized["torch_num_interop_threads"]))
        if (
            torch.get_num_threads() != int(normalized["torch_num_threads"])
            or torch.get_num_interop_threads() != int(normalized["torch_num_interop_threads"])
        ):
            raise ContractError("torch thread contract did not take effect")
        gpu_enabled = bool(normalized["gpu_workers"])
        cuda_available = torch.cuda.is_available() if gpu_enabled else False
        torch_record = {
            "num_threads": torch.get_num_threads(),
            "num_interop_threads": torch.get_num_interop_threads(),
            "dataloader_workers": int(normalized["torch_dataloader_workers"]),
            "torch_version": torch.__version__,
            "torch_cuda_version": torch.version.cuda,
            "cuda_visible_devices": cuda_visible_devices,
            "cuda_available": cuda_available,
            "device_count": torch.cuda.device_count() if gpu_enabled else 0,
            "device_name": (
                torch.cuda.get_device_name(0) if cuda_available else None
            ),
            "deterministic_algorithms": torch.are_deterministic_algorithms_enabled(),
            "mkldnn_enabled": torch.backends.mkldnn.enabled,
            "float32_matmul_precision": torch.get_float32_matmul_precision(),
        }
        if stage in {"autoencoder", "final_prediction"} and normalized["gpu_workers"]:
            if not cuda_available:
                raise ContractError("frozen CUDA backend is unavailable")
            if torch.cuda.get_device_properties(0).total_memory < int(normalized["gpu_memory_budget_bytes"]):
                raise ContractError("GPU physical memory is below the frozen task budget")
    record = {
        "schema_version": "intraday_ml_runtime_compute_record_v1",
        "stage": stage,
        "thread_environment": {name: os.environ.get(name) for name in THREAD_ENVIRONMENT_VARIABLES},
        "native_thread_pools": pools,
        "torch": torch_record,
        "runtime_compute": runtime,
        "normalized_runtime_compute": normalized,
        "consumed_leaf_paths": sorted(RUNTIME_COMPUTE_CONSUMPTION_PATHS),
    }
    atomic_write_json(output_root / "runtime/RUNTIME_COMPUTE.json", record)
    return record


def configure_stage_runtime(args: argparse.Namespace, *, stage: str) -> Mapping[str, Any]:
    from .contracts import load_no_rf_contract_bundle

    bundle = load_no_rf_contract_bundle(args.config.parent)
    return configure_runtime_compute(
        bundle.stages, stage=stage, output_root=args.output_root,
    )


def _process_usage(pid: int) -> tuple[int | None, float | None]:
    """Read current RSS and CPU time for an active scheduler worker."""

    status = Path(f"/proc/{pid}/status")
    stat = Path(f"/proc/{pid}/stat")
    if not status.is_file() or not stat.is_file():
        return None, None
    try:
        rss_line = next(line for line in status.read_text(encoding="ascii").splitlines() if line.startswith("VmRSS:"))
        rss_bytes = int(rss_line.split()[1]) * 1024
        fields = stat.read_text(encoding="ascii").split()
        cpu_seconds = (int(fields[13]) + int(fields[14])) / float(os.sysconf("SC_CLK_TCK"))
        return rss_bytes, cpu_seconds
    except (OSError, StopIteration, ValueError, IndexError):
        return None, None


class Progress:
    """Monotone progress with a launch-time total and cost-weighted ETA."""

    def __init__(
        self,
        context: Mapping[str, Any],
        *,
        total_units: int,
        unit_costs: Mapping[str, float] | None = None,
        path: Path | None = None,
        output_root: Path | None = None,
    ) -> None:
        if total_units < 0:
            raise ContractError("total_units must be non-negative")
        costs = {str(key): float(value) for key, value in (unit_costs or {}).items()}
        if costs and (len(costs) != total_units or any(value <= 0 for value in costs.values())):
            raise ContractError("progress cost inventory differs from static task total")
        self.context = context
        self.path = Path(path) if path is not None else (
            Path("/work/progress") / f"{context['stage']}.json"
        )
        self.output_root = Path(output_root) if output_root is not None else Path("/work/output")
        self.total_units = total_units
        self.unit_costs = costs
        self.total_cost = float(sum(costs.values()) if costs else total_units)
        self.sequence = 0
        self.completed_units = 0
        self.active: dict[str, Mapping[str, Any]] = {}
        self.completed_task_ids: set[str] = set()
        self.started = datetime.now(timezone.utc).isoformat()
        self.started_monotonic = time.monotonic()
        self.started_cpu = time.process_time()
        self._output_bytes = 0
        self._output_bytes_scanned_at = float("-inf")
        self._output_scan_interval_seconds = 30.0
        self.update(status="running", completed_units=0)

    def update(
        self,
        *,
        status: str,
        completed_units: int,
        active_units: list[Mapping[str, Any]] | None = None,
        last_completed_artifact: str | None = None,
        error_code: str | None = None,
    ) -> None:
        if status not in {"pending", "running", "complete", "failed"}:
            raise ContractError("invalid progress status")
        if not self.completed_units <= completed_units <= self.total_units:
            raise ContractError("invalid completed_units")
        if status == "complete" and completed_units != self.total_units:
            raise ContractError("complete progress must account for the static task total")
        self.completed_units = completed_units
        self.sequence += 1
        usage = resource.getrusage(resource.RUSAGE_SELF) if resource is not None else None
        rendered_active = []
        for raw in active_units or []:
            item = dict(raw)
            started_monotonic = item.pop("started_monotonic", None)
            started_cpu = item.pop("started_cpu", None)
            worker_started_cpu = item.pop("worker_started_cpu", None)
            if started_monotonic is not None:
                item["wall_seconds"] = max(0.0, time.monotonic() - float(started_monotonic))
            worker_rss, worker_cpu = _process_usage(int(item["pid"]))
            if worker_started_cpu is not None and worker_cpu is not None:
                item["cpu_seconds"] = max(0.0, worker_cpu - float(worker_started_cpu))
            elif started_cpu is not None:
                item["cpu_seconds"] = max(0.0, time.process_time() - float(started_cpu))
            if worker_rss is not None:
                item["rss_bytes"] = worker_rss
            elif usage is not None:
                item["rss_bytes"] = int(usage.ru_maxrss) * (1024 if os.name != "darwin" else 1)
            rendered_active.append(item)
        # Output-size telemetry is not a scientific input.  Recursively walking
        # a growing result tree at every task start/finish made metadata work
        # quadratic in fine-task count.  Refresh it periodically and always at
        # a terminal state; progress identity and task completion remain eager.
        output_root = self.output_root
        now_monotonic = time.monotonic()
        if (
            status in {"complete", "failed"}
            or now_monotonic - self._output_bytes_scanned_at
            >= self._output_scan_interval_seconds
        ):
            self._output_bytes = (
                sum(
                    item.stat().st_size
                    for item in output_root.rglob("*")
                    if item.is_file()
                )
                if output_root.exists() else 0
            )
            self._output_bytes_scanned_at = now_monotonic
        if self.unit_costs:
            completed_cost = float(sum(self.unit_costs[item] for item in self.completed_task_ids))
        else:
            completed_cost = float(completed_units)
        completion = 1.0 if self.total_cost == 0 and status == "complete" else (
            0.0 if self.total_cost == 0 else completed_cost / self.total_cost
        )
        elapsed = max(0.0, time.monotonic() - self.started_monotonic)
        eta_seconds = None
        if completed_cost > 0 and completed_cost < self.total_cost:
            eta_seconds = elapsed * (self.total_cost - completed_cost) / completed_cost
        elif completed_cost >= self.total_cost:
            eta_seconds = 0.0
        payload = {
            "run_id": self.context["run_id"], "stage": self.context["stage"], "status": status,
            "progress_seq": self.sequence, "started_at_utc": self.started,
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            "completed_units": completed_units, "total_units": self.total_units,
            "completed_cost": completed_cost, "total_cost": self.total_cost,
            "cost_weighted_completion": completion,
            "cost_weighted_completion_percent": 100.0 * completion,
            "eta_seconds": eta_seconds,
            "active_units": rendered_active, "last_completed_artifact": last_completed_artifact,
            "cpu_seconds": max(0.0, time.process_time() - self.started_cpu),
            "rss_bytes": 0 if usage is None else int(usage.ru_maxrss) * (1024 if os.name != "darwin" else 1),
            "output_bytes": self._output_bytes, "error_code": error_code,
        }
        atomic_write_json(self.path, payload)

    def start_unit(self, unit: Mapping[str, Any]) -> None:
        task_id = str(unit.get("task_id", ""))
        required = {"task_id", "family", "fold", "candidate", "seed"}
        if not task_id or not required.issubset(unit) or task_id in self.active:
            raise ContractError("active task identity is invalid")
        if task_id in self.completed_task_ids:
            raise ContractError("completed task cannot be started again")
        if self.unit_costs and task_id not in self.unit_costs:
            raise ContractError("active task is absent from static cost inventory")
        if self.completed_units + len(self.active) >= self.total_units:
            raise ContractError("active task exceeds static progress total")
        usage = resource.getrusage(resource.RUSAGE_SELF) if resource is not None else None
        pid = int(unit.get("pid", os.getpid()))
        worker_rss, worker_cpu = _process_usage(pid)
        self.active[task_id] = {
            **unit, "pid": pid,
            "rss_bytes": worker_rss if worker_rss is not None else (
                0 if usage is None else int(usage.ru_maxrss) * (1024 if os.name != "darwin" else 1)
            ),
            "wall_seconds": 0.0, "cpu_seconds": 0.0,
            "started_monotonic": time.monotonic(), "started_cpu": time.process_time(),
            "worker_started_cpu": worker_cpu,
        }
        self.update(status="running", completed_units=self.completed_units, active_units=list(self.active.values()))

    def finish_unit(self, task_id: str) -> None:
        if task_id not in self.active:
            raise ContractError("completed task was not active")
        self.active.pop(task_id)
        self.completed_task_ids.add(task_id)
        self.update(
            status="running", completed_units=self.completed_units + 1,
            active_units=list(self.active.values()),
        )

    def restore_unit(self, task_id: str) -> None:
        """Account once for a hash-validated sealed task restored before dispatch."""

        if (
            not task_id
            or task_id in self.active
            or task_id in self.completed_task_ids
            or (self.unit_costs and task_id not in self.unit_costs)
            or self.completed_units >= self.total_units
        ):
            raise ContractError("restored task identity is invalid")
        self.completed_task_ids.add(task_id)
        self.update(
            status="running", completed_units=self.completed_units + 1,
            active_units=list(self.active.values()),
        )

    def retry_unit(self, task_id: str) -> None:
        """Remove a failed attempt without changing task identity or progress."""

        if task_id not in self.active:
            raise ContractError("retried task was not active")
        self.active.pop(task_id)
        self.update(
            status="running", completed_units=self.completed_units,
            active_units=list(self.active.values()),
        )

    def heartbeat(self) -> None:
        """Write a real unchanged-state heartbeat with refreshed process usage."""

        self.update(
            status="running", completed_units=self.completed_units,
            active_units=list(self.active.values()),
        )
