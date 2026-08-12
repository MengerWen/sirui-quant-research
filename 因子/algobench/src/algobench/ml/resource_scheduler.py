"""Deterministic three-token process scheduler for ML computation units."""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from dataclasses import dataclass
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence

from .contracts import ContractError
from .stage_runtime import resolve_runtime_compute


@dataclass(frozen=True)
class ResourceRequest:
    cpu_tokens: int
    memory_bytes: int
    gpu_tokens: int = 0

    def validate(self) -> None:
        if (
            not isinstance(self.cpu_tokens, int) or isinstance(self.cpu_tokens, bool)
            or not isinstance(self.memory_bytes, int) or isinstance(self.memory_bytes, bool)
            or not isinstance(self.gpu_tokens, int) or isinstance(self.gpu_tokens, bool)
            or self.cpu_tokens <= 0 or self.memory_bytes <= 0 or self.gpu_tokens not in {0, 1}
        ):
            raise ContractError("scheduler resource request is invalid")


@dataclass(frozen=True)
class ScheduledTask:
    task_id: str
    family: str
    request: ResourceRequest
    function: Callable[..., Any]
    args: tuple[Any, ...] = ()
    kwargs: Mapping[str, Any] | None = None

    def validate(self) -> None:
        if not self.task_id or not self.family or not callable(self.function):
            raise ContractError("scheduled task identity/function is invalid")
        self.request.validate()


@dataclass(frozen=True)
class ScheduledResult:
    task_id: str
    family: str
    value: Any
    attempts: int
    wall_seconds: float


def _execute(
    function: Callable[..., Any], args: tuple[Any, ...], kwargs: Mapping[str, Any],
    pid_marker: str,
) -> tuple[int, Any]:
    marker = Path(pid_marker)
    temporary = marker.with_name(f".{marker.name}.{os.getpid()}.tmp")
    temporary.write_text(str(os.getpid()), encoding="ascii")
    os.replace(temporary, marker)
    return os.getpid(), function(*args, **kwargs)


def current_cgroup_memory_bytes() -> int:
    relative = next(
        line.split("::", 1)[1]
        for line in Path("/proc/self/cgroup").read_text(encoding="ascii").splitlines()
        if "::" in line
    )
    current = Path("/sys/fs/cgroup") / relative.lstrip("/") / "memory.current"
    return int(current.read_text(encoding="ascii")) if current.is_file() else 0


class ResourceScheduler:
    """Dispatch tasks subject to independent CPU, memory and GPU token limits."""

    def __init__(
        self,
        stage_contract: Mapping[str, Any],
        *,
        memory_reader: Callable[[], int] = current_cgroup_memory_bytes,
        retry_limit: int = 1,
        poll_seconds: float = 0.1,
    ) -> None:
        plan = resolve_runtime_compute(stage_contract)
        self.cpu_limit = int(plan["dispatch_slots"])
        self.memory_limit = int(plan["dispatch_budget_bytes"])
        self.gpu_limit = int(plan["gpu_workers"])
        self.pause_bytes = int(plan["memory_high_bytes"])
        self.resume_bytes = self.memory_limit
        self.terminate_bytes = int(plan["memory_max_bytes"])
        self.backend = str(plan["scheduler_backend"])
        self.upward_adaptation = str(plan["upward_adaptation"])
        self.safety_down_throttle = str(plan["safety_down_throttle"])
        self.memory_reader = memory_reader
        self.retry_limit = retry_limit
        self.poll_seconds = poll_seconds
        if self.backend != "process":
            raise ContractError("only the frozen process scheduler backend is implemented")
        self.events: list[dict[str, Any]] = []

    def run(
        self, tasks: Sequence[ScheduledTask],
        *, event_callback: Callable[[str, ScheduledTask, Mapping[str, Any]], None] | None = None,
    ) -> tuple[ScheduledResult, ...]:
        ordered = tuple(tasks)
        if not ordered or len({item.task_id for item in ordered}) != len(ordered):
            raise ContractError("scheduler tasks must be nonempty with unique IDs")
        for task in ordered:
            task.validate()
            if task.request.cpu_tokens > self.cpu_limit or task.request.memory_bytes > self.memory_limit:
                raise ContractError(f"task resource request exceeds frozen plan: {task.task_id}")
            if task.request.gpu_tokens > self.gpu_limit:
                raise ContractError(f"task GPU request exceeds frozen plan: {task.task_id}")
        pending = list(ordered)
        active: dict[Future[Any], tuple[ScheduledTask, int, float, Path]] = {}
        completed: dict[str, ScheduledResult] = {}
        cpu_used = memory_used = gpu_used = 0
        throttled = False
        announced: set[str] = set()
        with tempfile.TemporaryDirectory(prefix="algobench-scheduler-") as marker_root, ProcessPoolExecutor(max_workers=self.cpu_limit) as executor:
            while pending or active:
                observed_memory = self.memory_reader()
                if observed_memory >= self.terminate_bytes:
                    for future in active:
                        future.cancel()
                    raise ContractError("scope RSS reached the frozen hard termination threshold")
                if observed_memory >= self.pause_bytes and not throttled:
                    throttled = True
                    self.events.append({"event": "down_throttle", "memory_bytes": observed_memory})
                elif throttled and observed_memory <= self.resume_bytes:
                    throttled = False
                    self.events.append({"event": "resume", "memory_bytes": observed_memory})
                dispatched = False
                if not throttled:
                    index = 0
                    while index < len(pending):
                        task = pending[index]
                        request = task.request
                        pspline_active = sum(item.family == "pspline_gam" for item, _, _, _ in active.values())
                        pspline_allowed = task.family != "pspline_gam" or pspline_active < 2
                        if (
                            cpu_used + request.cpu_tokens <= self.cpu_limit
                            and memory_used + request.memory_bytes <= self.memory_limit
                            and gpu_used + request.gpu_tokens <= self.gpu_limit
                            and pspline_allowed
                        ):
                            pending.pop(index)
                            attempts = 1
                            marker = Path(marker_root) / f"{task.task_id}.pid"
                            future = executor.submit(
                                _execute, task.function, task.args, dict(task.kwargs or {}),
                                str(marker),
                            )
                            active[future] = (task, attempts, time.monotonic(), marker)
                            cpu_used += request.cpu_tokens
                            memory_used += request.memory_bytes
                            gpu_used += request.gpu_tokens
                            self.events.append({
                                "event": "dispatch", "task_id": task.task_id,
                                "cpu_tokens": request.cpu_tokens,
                                "memory_bytes": request.memory_bytes,
                                "gpu_tokens": request.gpu_tokens,
                            })
                            dispatched = True
                        else:
                            index += 1
                if not active:
                    if pending and not dispatched:
                        time.sleep(self.poll_seconds)
                    continue
                if event_callback is not None:
                    for task, _, _, marker in active.values():
                        if task.task_id not in announced and marker.is_file():
                            event_callback("start", task, {"pid": int(marker.read_text(encoding="ascii"))})
                            announced.add(task.task_id)
                done, _ = wait(active, timeout=self.poll_seconds, return_when=FIRST_COMPLETED)
                for future in done:
                    task, attempts, started, marker = active.pop(future)
                    request = task.request
                    cpu_used -= request.cpu_tokens
                    memory_used -= request.memory_bytes
                    gpu_used -= request.gpu_tokens
                    try:
                        worker_pid, value = future.result()
                    except Exception:
                        if attempts <= self.retry_limit:
                            marker.unlink(missing_ok=True)
                            announced.discard(task.task_id)
                            retry = executor.submit(
                                _execute, task.function, task.args, dict(task.kwargs or {}),
                                str(marker),
                            )
                            active[retry] = (task, attempts + 1, time.monotonic(), marker)
                            cpu_used += request.cpu_tokens
                            memory_used += request.memory_bytes
                            gpu_used += request.gpu_tokens
                            self.events.append({"event": "retry", "task_id": task.task_id, "attempt": attempts + 1})
                            if event_callback is not None:
                                event_callback("retry", task, {"pid": None, "attempt": attempts + 1})
                            continue
                        raise
                    completed[task.task_id] = ScheduledResult(
                        task.task_id, task.family, value, attempts,
                        time.monotonic() - started,
                    )
                    self.events.append({"event": "complete", "task_id": task.task_id, "attempts": attempts})
                    if event_callback is not None:
                        if task.task_id not in announced:
                            event_callback("start", task, {"pid": worker_pid})
                            announced.add(task.task_id)
                        event_callback("complete", task, {"pid": worker_pid, "attempts": attempts})
        if set(completed) != {item.task_id for item in ordered}:
            raise ContractError("scheduler lost a completed task")
        return tuple(completed[item.task_id] for item in ordered)

    def contract_record(self) -> Mapping[str, Any]:
        return {
            "backend": self.backend, "cpu_token_limit": self.cpu_limit,
            "memory_token_limit_bytes": self.memory_limit, "gpu_token_limit": self.gpu_limit,
            "pause_dispatch_bytes": self.pause_bytes, "resume_dispatch_bytes": self.resume_bytes,
            "hard_terminate_bytes": self.terminate_bytes,
            "upward_adaptation": self.upward_adaptation,
            "safety_down_throttle": self.safety_down_throttle,
            "down_throttle_numeric_invariance": (
                "task_id, seed, input hash and result ordering are immutable; only dispatch wall time changes"
            ),
            "events": list(self.events),
        }
