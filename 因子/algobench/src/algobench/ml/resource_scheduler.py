"""Deterministic three-token process scheduler for ML computation units."""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence

from .contracts import ContractError
from .execution_contracts import ResourceRequest, TaskSpec, family_resource_policy
from .stage_runtime import resolve_runtime_compute


GLOBAL_TOKEN_ROOT_ENV = "ALGOBENCH_ML_GLOBAL_TOKEN_ROOT"
GLOBAL_CPU_CAPACITY_ENV = "ALGOBENCH_ML_GLOBAL_CPU_CAPACITY"
GLOBAL_MEMORY_CAPACITY_ENV = "ALGOBENCH_ML_GLOBAL_MEMORY_CAPACITY_BYTES"
GLOBAL_GPU_CAPACITY_ENV = "ALGOBENCH_ML_GLOBAL_GPU_CAPACITY"
GLOBAL_MEMORY_TOKEN_BYTES = 64 * 1024**2
GLOBAL_ADMISSION_GATE_NAME = "admission.gate"
GLOBAL_GPU_HOST_RESERVATION_PREFIX = "gpu_host_reservation"
_MANAGED_GLOBAL_LEASE_DEPTH: ContextVar[int] = ContextVar(
    "algobench_managed_global_lease_depth", default=0,
)


@contextmanager
def _global_admission_gate(root: Path):
    """Serialize the tiny cross-process token admission transaction."""

    import fcntl

    handle = (root / GLOBAL_ADMISSION_GATE_NAME).open("a+b")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _locked_gpu_host_reservations(root: Path, cpu_capacity: int) -> int:
    """Count kernel-held reservation tokens while admission is gated."""

    import fcntl

    locked = 0
    for index in range(cpu_capacity):
        handle = (
            root / f"{GLOBAL_GPU_HOST_RESERVATION_PREFIX}.{index:04d}.token"
        ).open("a+b")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            locked += 1
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
    return locked


class _GlobalGpuHostReservation:
    """Fail-safe host-token reservation for a ready single-GPU task."""

    def __init__(self) -> None:
        self.cpu_tokens = 0
        self.handles: list[Any] = []

    def __enter__(self) -> "_GlobalGpuHostReservation":
        return self

    @staticmethod
    def enabled() -> bool:
        return bool(os.environ.get(GLOBAL_TOKEN_ROOT_ENV))

    def ensure(self, cpu_tokens: int) -> bool:
        if cpu_tokens <= 0:
            raise ContractError("GPU host reservation must be positive")
        if self.cpu_tokens == cpu_tokens and (
            self.handles or not self.enabled()
        ):
            return True
        self.release()
        if not self.enabled():
            self.cpu_tokens = cpu_tokens
            return True
        if os.name == "nt":  # pragma: no cover - formal execution is Linux.
            raise ContractError("global resource reservations require POSIX flock")
        import fcntl

        try:
            capacity = int(os.environ[GLOBAL_CPU_CAPACITY_ENV])
        except (KeyError, ValueError) as exc:
            raise ContractError("global CPU token environment is incomplete") from exc
        if cpu_tokens > capacity:
            raise ContractError("GPU host reservation exceeds global CPU capacity")
        root = Path(os.environ[GLOBAL_TOKEN_ROOT_ENV])
        root.mkdir(parents=True, exist_ok=True)
        acquired: list[Any] = []
        with _global_admission_gate(root):
            try:
                for index in range(cpu_tokens):
                    handle = (
                        root
                        / f"{GLOBAL_GPU_HOST_RESERVATION_PREFIX}.{index:04d}.token"
                    ).open("a+b")
                    try:
                        fcntl.flock(
                            handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB,
                        )
                    except BlockingIOError:
                        handle.close()
                        raise
                    acquired.append(handle)
            except BlockingIOError:
                for handle in reversed(acquired):
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    handle.close()
                return False
        self.cpu_tokens = cpu_tokens
        self.handles = acquired
        return True

    def release(self) -> None:
        if self.handles:
            import fcntl

            for handle in reversed(self.handles):
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                handle.close()
        self.handles.clear()
        self.cpu_tokens = 0

    def __exit__(self, _type, _value, _traceback) -> None:
        self.release()


class _GlobalTokenLease:
    """Cross-stage kernel leases; file locks are released if a worker dies."""

    def __init__(self, request: ResourceRequest) -> None:
        self.request = request
        self.handles: list[Any] = []

    @staticmethod
    def enabled() -> bool:
        return bool(os.environ.get(GLOBAL_TOKEN_ROOT_ENV))

    def _inventory(self) -> tuple[tuple[str, int, int], ...]:
        try:
            cpu_capacity = int(os.environ[GLOBAL_CPU_CAPACITY_ENV])
            memory_capacity = int(os.environ[GLOBAL_MEMORY_CAPACITY_ENV])
            gpu_capacity = int(os.environ[GLOBAL_GPU_CAPACITY_ENV])
        except (KeyError, ValueError) as exc:
            raise ContractError("global resource token environment is incomplete") from exc
        memory_capacity_tokens = memory_capacity // GLOBAL_MEMORY_TOKEN_BYTES
        memory_request_tokens = math.ceil(
            self.request.memory_bytes / GLOBAL_MEMORY_TOKEN_BYTES
        )
        if (
            cpu_capacity < self.request.cpu_tokens
            or memory_capacity_tokens < memory_request_tokens
            or gpu_capacity < self.request.gpu_tokens
        ):
            raise ContractError("task exceeds global resource token capacity")
        return (
            ("cpu", cpu_capacity, self.request.cpu_tokens),
            ("memory", memory_capacity_tokens, memory_request_tokens),
            ("gpu", gpu_capacity, self.request.gpu_tokens),
        )

    def __enter__(self) -> "_GlobalTokenLease":
        if not self.enabled():
            return self
        if os.name == "nt":  # pragma: no cover - formal execution is Linux.
            raise ContractError("global resource leases require POSIX flock")
        while not self.try_acquire():
            time.sleep(0.05)
        return self

    def try_acquire(self) -> bool:
        """Acquire every requested global token without blocking.

        Formal schedulers call this before executor submission so a stage with
        no global capacity does not create an idle process or deserialize a
        large task payload.  ``__enter__`` remains the blocking diagnostic API.
        """

        if not self.enabled():
            return True
        if os.name == "nt":  # pragma: no cover - formal execution is Linux.
            raise ContractError("global resource leases require POSIX flock")
        import fcntl

        root = Path(os.environ[GLOBAL_TOKEN_ROOT_ENV])
        root.mkdir(parents=True, exist_ok=True)
        acquired: list[Any] = []
        with _global_admission_gate(root):
            try:
                for kind, capacity, count in self._inventory():
                    if count == 0:
                        continue
                    effective_capacity = capacity
                    if kind == "cpu" and self.request.gpu_tokens == 0:
                        effective_capacity -= _locked_gpu_host_reservations(
                            root, capacity,
                        )
                    locked = 0
                    for index in range(max(0, effective_capacity)):
                        handle = (root / f"{kind}.{index:04d}.token").open("a+b")
                        try:
                            fcntl.flock(
                                handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB,
                            )
                        except BlockingIOError:
                            handle.close()
                            continue
                        acquired.append(handle)
                        locked += 1
                        if locked == count:
                            break
                    if locked != count:
                        raise BlockingIOError
            except BlockingIOError:
                for handle in reversed(acquired):
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    handle.close()
                return False
        self.handles = acquired
        return True

    def __exit__(self, _type, _value, _traceback) -> None:
        if not self.handles:
            return
        import fcntl

        for handle in reversed(self.handles):
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()
        self.handles.clear()


@contextmanager
def global_family_lease_if_unmanaged(family: str):
    """Lease calibrated cross-stage tokens for direct, unscheduled calls."""

    depth = _MANAGED_GLOBAL_LEASE_DEPTH.get()
    if depth > 0 or not _GlobalTokenLease.enabled():
        yield
        return
    request = family_resource_policy(family).request
    token = _MANAGED_GLOBAL_LEASE_DEPTH.set(depth + 1)
    try:
        with _GlobalGpuHostReservation() as reservation:
            if request.gpu_tokens:
                while not reservation.ensure(request.cpu_tokens):
                    time.sleep(0.05)
            with _GlobalTokenLease(request):
                reservation.release()
                yield
    finally:
        _MANAGED_GLOBAL_LEASE_DEPTH.reset(token)


@dataclass(frozen=True)
class ScheduledTask:
    task_id: str
    family: str
    request: ResourceRequest
    function: Callable[..., Any]
    args: tuple[Any, ...] = ()
    kwargs: Mapping[str, Any] | None = None
    estimated_cost: float = 1.0
    dependencies: tuple[str, ...] = ()
    max_concurrency: int | None = None
    task_spec: TaskSpec | None = None

    def validate(self) -> None:
        if not self.task_id or not self.family or not callable(self.function):
            raise ContractError("scheduled task identity/function is invalid")
        self.request.validate()
        if self.estimated_cost <= 0 or self.task_id in self.dependencies:
            raise ContractError("scheduled task cost/dependencies are invalid")
        if self.max_concurrency is not None and self.max_concurrency <= 0:
            raise ContractError("scheduled task family concurrency is invalid")
        if self.task_spec is not None:
            if (
                self.task_spec.task_id != self.task_id
                or self.task_spec.family != self.family
                or self.task_spec.resource_request != self.request
                or self.task_spec.dependencies != tuple(self.dependencies)
                or self.task_spec.estimated_cost != self.estimated_cost
            ):
                raise ContractError("scheduled task differs from immutable TaskSpec")

    @property
    def family_concurrency(self) -> int:
        if self.max_concurrency is not None:
            return self.max_concurrency
        if self.task_spec is not None and self.task_spec.max_concurrency is not None:
            return self.task_spec.max_concurrency
        return family_resource_policy(self.family).max_concurrency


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
    """Execute a task whose cross-stage resources were admitted by its parent."""

    marker = Path(pid_marker)
    temporary = marker.with_name(f".{marker.name}.{os.getpid()}.tmp")
    temporary.write_text(str(os.getpid()), encoding="ascii")
    os.replace(temporary, marker)
    token = _MANAGED_GLOBAL_LEASE_DEPTH.set(
        _MANAGED_GLOBAL_LEASE_DEPTH.get() + 1,
    )
    try:
        return os.getpid(), function(*args, **kwargs)
    finally:
        _MANAGED_GLOBAL_LEASE_DEPTH.reset(token)


def current_cgroup_memory_bytes() -> int:
    if os.name == "nt":  # pragma: no cover - production is Linux; keeps local tooling usable.
        import psutil

        return int(psutil.Process().memory_info().rss)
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
        retry_backoff_seconds: float = 0.0,
        poll_seconds: float = 0.1,
        heartbeat_seconds: float = 30.0,
        worker_death_grace_seconds: float = 5.0,
        worker_initializer: Callable[..., None] | None = None,
        worker_initargs: tuple[Any, ...] = (),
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
        self.retry_backoff_seconds = retry_backoff_seconds
        self.poll_seconds = poll_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.worker_death_grace_seconds = worker_death_grace_seconds
        self.worker_initializer = worker_initializer
        self.worker_initargs = tuple(worker_initargs)
        policy = stage_contract.get("family_policy", {})
        if not isinstance(policy, Mapping):
            raise ContractError("scheduler family policy must be a mapping")
        self.excluded_families = frozenset(
            str(item) for item in policy.get("excluded_families", ())
        )
        if self.excluded_families and (
            self.excluded_families not in (
                {"random_forest"}, {"random_forest", "adaboost"},
            )
            or policy.get("unexpected_excluded_task_policy")
            != "fail_before_executor_start"
            or policy.get("random_forest_worker_allocation") != 0
            or (
                "adaboost" in self.excluded_families
                and policy.get("adaboost_worker_allocation") != 0
            )
        ):
            raise ContractError("no-RF scheduler admission policy differs")
        if self.backend != "process":
            raise ContractError("only the frozen process scheduler backend is implemented")
        if (
            retry_limit < 0 or retry_backoff_seconds < 0
            or poll_seconds <= 0 or heartbeat_seconds <= 0
            or worker_death_grace_seconds <= 0
        ):
            raise ContractError("scheduler retry/poll/heartbeat contract is invalid")
        self.events: list[dict[str, Any]] = []
        self.global_admission_miss_count = 0
        self.gpu_host_reservation_count = 0

    def run(
        self, tasks: Sequence[ScheduledTask],
        *, event_callback: Callable[[str, ScheduledTask, Mapping[str, Any]], None] | None = None,
        initial_results: Mapping[str, ScheduledResult] | None = None,
    ) -> tuple[ScheduledResult, ...]:
        ordered = tuple(tasks)
        if not ordered or len({item.task_id for item in ordered}) != len(ordered):
            raise ContractError("scheduler tasks must be nonempty with unique IDs")
        for task in ordered:
            task.validate()
            if task.family in self.excluded_families:
                raise ContractError(
                    f"{task.family} task dispatch is forbidden by the no-RF contract"
                )
            if task.request.cpu_tokens > self.cpu_limit or task.request.memory_bytes > self.memory_limit:
                raise ContractError(f"task resource request exceeds frozen plan: {task.task_id}")
            if task.request.gpu_tokens > self.gpu_limit:
                raise ContractError(f"task GPU request exceeds frozen plan: {task.task_id}")
        known_ids = {item.task_id for item in ordered}
        if any(set(task.dependencies) - known_ids for task in ordered):
            raise ContractError("scheduled task dependency is absent")
        # Fail before launching any worker if the declared dependency graph cycles.
        reachable: set[str] = set()
        while True:
            newly_reachable = {
                task.task_id for task in ordered
                if task.task_id not in reachable and set(task.dependencies).issubset(reachable)
            }
            if not newly_reachable:
                break
            reachable.update(newly_reachable)
        if reachable != known_ids:
            raise ContractError("scheduled task dependency graph contains a cycle")
        children: dict[str, list[str]] = {task_id: [] for task_id in known_ids}
        task_by_id = {task.task_id: task for task in ordered}
        restored = dict(initial_results or {})
        if set(restored) - known_ids:
            raise ContractError("restored scheduler result is absent from inventory")
        for task_id, result in restored.items():
            task = task_by_id[task_id]
            if (
                result.task_id != task_id
                or result.family != task.family
                or result.attempts < 0
                or not math.isfinite(result.wall_seconds)
                or result.wall_seconds < 0.0
            ):
                raise ContractError("restored scheduler result identity is invalid")
        for task in ordered:
            for dependency in task.dependencies:
                children[dependency].append(task.task_id)
        upward_rank: dict[str, float] = {}

        def critical_path_cost(task_id: str) -> float:
            cached = upward_rank.get(task_id)
            if cached is not None:
                return cached
            descendants = children[task_id]
            value = task_by_id[task_id].estimated_cost + (
                max(critical_path_cost(child) for child in descendants)
                if descendants else 0.0
            )
            upward_rank[task_id] = value
            return value

        for task_id in known_ids:
            critical_path_cost(task_id)
        pending = [task for task in ordered if task.task_id not in restored]
        retry_state: dict[str, tuple[int, float]] = {}
        inventory_order = {task.task_id: index for index, task in enumerate(ordered)}
        active: dict[
            Future[Any], tuple[ScheduledTask, int, float, Path, _GlobalTokenLease]
        ] = {}
        completed: dict[str, ScheduledResult] = dict(restored)
        cpu_used = memory_used = gpu_used = 0
        throttled = False
        announced: set[str] = set()
        dead_since: dict[Future[Any], float] = {}
        last_heartbeat = time.monotonic()
        gpu_families = tuple(sorted({
            task.family for task in pending if task.request.gpu_tokens
        }))
        for task in ordered:
            if task.task_id not in restored:
                continue
            self.events.append({
                "event": "restore", "task_id": task.task_id,
                "attempts": restored[task.task_id].attempts,
            })
            if event_callback is not None:
                event_callback("restore", task, {
                    "pid": os.getpid(),
                    "attempts": restored[task.task_id].attempts,
                })
        with (
            tempfile.TemporaryDirectory(prefix="algobench-scheduler-") as marker_root,
            ProcessPoolExecutor(
                max_workers=self.cpu_limit,
                initializer=self.worker_initializer,
                initargs=self.worker_initargs,
            ) as cpu_executor,
            ExitStack() as gpu_executor_stack,
            _GlobalGpuHostReservation() as gpu_host_reservation,
        ):
            # The real LightGBM CUDA gate requires a fresh native process per
            # task: its quantized-gradient state failed only after an earlier
            # LightGBM task.  That evidence does not apply to PyTorch AE or
            # XGBoost.  Keeping their one-worker family executor alive avoids
            # hundreds of redundant interpreter/CUDA-context initializations
            # while retaining the global one-GPU-task-at-a-time contract.
            # Disk-backed LightGBM bins retain its expensive safe cache.
            gpu_executors = {
                family: gpu_executor_stack.enter_context(ProcessPoolExecutor(
                    max_workers=1,
                    initializer=self.worker_initializer,
                    initargs=self.worker_initargs,
                    max_tasks_per_child=(1 if family == "lightgbm" else None),
                ))
                for family in gpu_families
            }
            while pending or active:
                observed_memory = self.memory_reader()
                if observed_memory >= self.terminate_bytes:
                    for future, (*_, global_lease) in active.items():
                        future.cancel()
                        global_lease.__exit__(None, None, None)
                    raise ContractError("scope RSS reached the frozen hard termination threshold")
                if observed_memory >= self.pause_bytes and not throttled:
                    throttled = True
                    self.events.append({"event": "down_throttle", "memory_bytes": observed_memory})
                elif throttled and observed_memory <= self.resume_bytes:
                    throttled = False
                    self.events.append({"event": "resume", "memory_bytes": observed_memory})
                dispatched = False
                # Capacity is immutable during one scheduling pass.  Once one
                # request shape misses the cross-stage pool, repeating the
                # identical token-file scan for every pending task of that
                # shape can only waste coordinator CPU and starve workers.
                global_request_misses: set[ResourceRequest] = set()
                if not throttled:
                    ready_unordered = tuple(
                        (
                            task for task in pending
                            if set(task.dependencies).issubset(completed)
                            and retry_state.get(task.task_id, (1, 0.0))[1] <= time.monotonic()
                        )
                    )
                    ready_gpu = sorted(
                        (task for task in ready_unordered if task.request.gpu_tokens),
                        key=lambda task: (
                            -upward_rank[task.task_id], -task.estimated_cost,
                            inventory_order[task.task_id], task.task_id,
                        ),
                    )
                    reserve_local_cpu = 0
                    if gpu_used == 0 and ready_gpu:
                        reserve_local_cpu = ready_gpu[0].request.cpu_tokens
                        prior_reservation = gpu_host_reservation.cpu_tokens
                        if gpu_host_reservation.ensure(reserve_local_cpu):
                            if prior_reservation == 0:
                                self.gpu_host_reservation_count += 1
                                self.events.append({
                                    "event": "gpu_host_reservation",
                                    "active": True,
                                    "cpu_tokens": reserve_local_cpu,
                                })
                        else:
                            reserve_local_cpu = 0
                    else:
                        gpu_host_reservation.release()
                    # GPU and CPU work have different bottlenecks.  Establish
                    # the single GPU lane before measured LPT fills the host
                    # tokens required by that lane; preserve LPT within each
                    # lane.
                    ready = sorted(
                        ready_unordered,
                        key=lambda task: (
                            0 if task.request.gpu_tokens else 1,
                            -upward_rank[task.task_id],
                            -task.estimated_cost,
                            inventory_order[task.task_id], task.task_id,
                        ),
                    )
                    for task in ready:
                        request = task.request
                        if request in global_request_misses:
                            continue
                        family_active = sum(
                            item.family == task.family for item, _, _, _, _ in active.values()
                        )
                        cpu_ceiling = self.cpu_limit
                        if request.gpu_tokens == 0 and gpu_used == 0:
                            cpu_ceiling -= reserve_local_cpu
                        if (
                            cpu_used + request.cpu_tokens <= cpu_ceiling
                            and memory_used + request.memory_bytes <= self.memory_limit
                            and gpu_used + request.gpu_tokens <= self.gpu_limit
                            and family_active < task.family_concurrency
                        ):
                            global_lease = _GlobalTokenLease(request)
                            if not global_lease.try_acquire():
                                global_request_misses.add(request)
                                self.global_admission_miss_count += 1
                                continue
                            pending.remove(task)
                            attempts = retry_state.pop(task.task_id, (1, 0.0))[0]
                            # Task IDs are opaque identities, not path segments.
                            # Hashing also bounds filename length on every OS.
                            marker_name = hashlib.sha256(
                                task.task_id.encode("utf-8")
                            ).hexdigest()
                            marker = Path(marker_root) / f"{marker_name}.pid"
                            executor = (
                                gpu_executors[task.family]
                                if request.gpu_tokens else cpu_executor
                            )
                            try:
                                future = executor.submit(
                                    _execute, task.function, task.args,
                                    dict(task.kwargs or {}), str(marker),
                                )
                            except BaseException:
                                global_lease.__exit__(None, None, None)
                                pending.append(task)
                                raise
                            active[future] = (
                                task, attempts, time.monotonic(), marker,
                                global_lease,
                            )
                            cpu_used += request.cpu_tokens
                            memory_used += request.memory_bytes
                            gpu_used += request.gpu_tokens
                            if request.gpu_tokens:
                                gpu_host_reservation.release()
                                self.events.append({
                                    "event": "gpu_host_reservation",
                                    "active": False,
                                    "cpu_tokens": request.cpu_tokens,
                                })
                            self.events.append({
                                "event": "dispatch", "task_id": task.task_id,
                                "family": task.family,
                                "cpu_tokens": request.cpu_tokens,
                                "memory_bytes": request.memory_bytes,
                                "gpu_tokens": request.gpu_tokens,
                            })
                            dispatched = True
                else:
                    gpu_host_reservation.release()
                if not active:
                    if pending and not dispatched:
                        if not any(set(task.dependencies).issubset(completed) for task in pending):
                            for *_, global_lease in active.values():
                                global_lease.__exit__(None, None, None)
                            raise ContractError("scheduler dependency state cannot make progress")
                        time.sleep(self.poll_seconds)
                    continue
                if event_callback is not None:
                    for task, _, _, marker, _ in active.values():
                        if task.task_id not in announced and marker.is_file():
                            event_callback("start", task, {"pid": int(marker.read_text(encoding="ascii"))})
                            announced.add(task.task_id)
                now = time.monotonic()
                if event_callback is not None and now - last_heartbeat >= self.heartbeat_seconds:
                    for task, attempts, started, marker, _ in active.values():
                        if marker.is_file():
                            pid = int(marker.read_text(encoding="ascii"))
                            detail = {
                                "pid": pid, "attempt": attempts,
                                "wall_seconds": max(0.0, now - started),
                            }
                            event_callback("heartbeat", task, detail)
                            self.events.append({
                                "event": "heartbeat", "task_id": task.task_id,
                                "pid": pid, "attempt": attempts,
                            })
                    last_heartbeat = now
                # A native CUDA abort can leave ProcessPoolExecutor's future
                # unresolved even though its worker PID is already gone. Do
                # not retain the parent-owned global GPU/CPU/memory lease until
                # the outer watchdog fires. A short grace avoids racing normal
                # result hand-off during max_tasks_per_child recycling.
                for future, (task, _, _, marker, _) in tuple(active.items()):
                    if future.done() or not marker.is_file():
                        dead_since.pop(future, None)
                        continue
                    pid = int(marker.read_text(encoding="ascii"))
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        first_seen = dead_since.setdefault(future, now)
                        if now - first_seen >= self.worker_death_grace_seconds:
                            for candidate, (*_, lease) in active.items():
                                candidate.cancel()
                                lease.__exit__(None, None, None)
                            raise ContractError(
                                "native worker exited without resolving its task: "
                                f"task_id={task.task_id}, family={task.family}, pid={pid}"
                            )
                    except PermissionError as exc:  # pragma: no cover - formal workers share a UID.
                        raise ContractError(
                            f"cannot audit worker liveness for pid={pid}"
                        ) from exc
                    else:
                        dead_since.pop(future, None)
                done, _ = wait(active, timeout=self.poll_seconds, return_when=FIRST_COMPLETED)
                for future in done:
                    task, attempts, started, marker, global_lease = active.pop(future)
                    dead_since.pop(future, None)
                    global_lease.__exit__(None, None, None)
                    request = task.request
                    cpu_used -= request.cpu_tokens
                    memory_used -= request.memory_bytes
                    gpu_used -= request.gpu_tokens
                    try:
                        worker_pid, value = future.result()
                    except Exception as exc:
                        # Contract/schema/hash/capability failures are deterministic
                        # and must fail closed.  Only operational exceptions may use
                        # the frozen transient retry allowance.
                        if not isinstance(exc, ContractError) and attempts <= self.retry_limit:
                            marker.unlink(missing_ok=True)
                            announced.discard(task.task_id)
                            retry_state[task.task_id] = (
                                attempts + 1,
                                time.monotonic() + self.retry_backoff_seconds,
                            )
                            pending.append(task)
                            self.events.append({
                                "event": "retry", "task_id": task.task_id,
                                "attempt": attempts + 1,
                                "backoff_seconds": self.retry_backoff_seconds,
                            })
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
            "dispatch_priority": (
                "gpu_lane_first_then_DAG_upward_rank_desc_then_"
                "LPT_estimated_cost_desc_then_inventory_order"
            ),
            "heartbeat_seconds": self.heartbeat_seconds,
            "worker_death_grace_seconds": self.worker_death_grace_seconds,
            "native_worker_death_policy": "release_all_parent_leases_and_fail_closed",
            "retry_limit": self.retry_limit,
            "retry_backoff_seconds": self.retry_backoff_seconds,
            "worker_read_only_context_initialized_once": (
                self.worker_initializer is not None
            ),
            "family_resource_policies": {
                family: {
                    **family_resource_policy(family).request.to_dict(),
                    "max_concurrency": family_resource_policy(family).max_concurrency,
                    "estimated_cost": family_resource_policy(family).estimated_cost,
                }
                for family in sorted({
                    item["family"] for item in self.events if "family" in item
                })
            },
            "down_throttle_numeric_invariance": (
                "task_id, seed, input hash and result ordering are immutable; only dispatch wall time changes"
            ),
            "events": list(self.events),
            "excluded_families": sorted(self.excluded_families),
            "random_forest_ready_queue_count": 0,
            "random_forest_dispatched_count": sum(
                item.get("event") == "dispatch"
                and item.get("family") == "random_forest" for item in self.events
            ),
            "adaboost_ready_queue_count": 0,
            "adaboost_dispatched_count": sum(
                item.get("event") == "dispatch"
                and item.get("family") == "adaboost" for item in self.events
            ),
            "cross_stage_global_token_root": os.environ.get(GLOBAL_TOKEN_ROOT_ENV),
            "cross_stage_global_tokens_active": _GlobalTokenLease.enabled(),
            "cross_stage_admission_point": "parent_before_executor_submit",
            "cross_stage_zero_request_dimensions": "skipped_without_token_file_access",
            "cross_stage_global_admission_miss_count": self.global_admission_miss_count,
            "cross_stage_gpu_host_reservation_count": self.gpu_host_reservation_count,
            "gpu_starvation_prevention": (
                "kernel_host_reservation_then_atomic_cpu_gpu_admission"
            ),
            "gpu_executor": "dedicated_single_worker_executor_per_gpu_family",
            "gpu_worker_process_affinity": (
                "persistent_autoencoder_and_xgboost_fresh_lightgbm_per_task"
            ),
            "gpu_recycled_families": ["lightgbm"],
            "gpu_persistent_families": ["ae_ridge", "raw_plus_ae_ridge", "xgboost"],
        }
