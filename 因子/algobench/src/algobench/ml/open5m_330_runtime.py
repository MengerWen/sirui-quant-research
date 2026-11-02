"""Resumable execution and guarded resource scheduling for the 330 study.

Two concerns live here and stay separate on purpose.

*Task identity and state* is research: one fit is keyed by contract, input and
candidate hashes plus fold, seed and backend identity.  A round checkpoint
belongs to that one fit; it never becomes a new candidate.  A directory only
counts as ``complete`` when it carries the full receipt, so a half-written
result can never be mistaken for a finished one.

*Runtime configuration* is not research: it may move the number of concurrent
tasks, the threads each task gets, the cache budget, the prefetch depth and the
publish batch, and nothing else.  Admission is bounded by measured peak memory
and by the hot cache's real bytes, so the scheduler throttles down rather than
deleting finished work or stepping past the guard.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import time
from typing import Any, Iterable, Mapping, Sequence

from .contracts import ContractError, canonical_json_bytes, logical_hash
from .open5m_330_contract import Open5m330Contract


STATE_PENDING = "pending"
STATE_RUNNING = "running"
STATE_COMPLETE = "complete"
STATE_FAILED = "failed"
TASK_STATES = (STATE_PENDING, STATE_RUNNING, STATE_COMPLETE, STATE_FAILED)
_ALLOWED_TRANSITIONS = {
    STATE_PENDING: {STATE_RUNNING},
    STATE_RUNNING: {STATE_COMPLETE, STATE_FAILED},
    STATE_COMPLETE: set(),
    STATE_FAILED: {STATE_RUNNING},
}

RECEIPT_NAME = "receipt.json"
RUNNING_NAME = "_RUNNING.json"
FAILURE_NAME = "failure.json"
REQUIRED_RECEIPT_FIELDS = (
    "task_key", "stage", "candidate_id", "fold_id", "seed", "backend_identity",
    "contract_hash", "input_hash", "candidate_hash", "model_path",
    "metrics_path", "effective_parameters", "timing", "validator",
)

RUNTIME_TUNABLE = frozenset({
    "concurrent_tasks", "threads_per_task", "cache_budget_bytes",
    "prefetch_depth", "publish_batch",
})
GIB = 1024 ** 3


@dataclass(frozen=True)
class TaskIdentity:
    """The scientific identity of one fit; runtime knobs are deliberately absent."""

    stage: str
    candidate_id: str
    fold_id: str
    seed: int
    backend_identity: str
    contract_hash: str
    input_hash: str
    candidate_hash: str

    def __post_init__(self) -> None:
        for name in (
            "stage", "candidate_id", "fold_id", "backend_identity",
            "contract_hash", "input_hash", "candidate_hash",
        ):
            if not getattr(self, name):
                raise ContractError(f"task identity field is empty: {name}")
        if not isinstance(self.seed, int) or isinstance(self.seed, bool):
            raise ContractError("task seed must be an integer")

    def payload(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "candidate_id": self.candidate_id,
            "fold_id": self.fold_id,
            "seed": self.seed,
            "backend_identity": self.backend_identity,
            "contract_hash": self.contract_hash,
            "input_hash": self.input_hash,
            "candidate_hash": self.candidate_hash,
        }

    def key(self) -> str:
        return logical_hash(self.payload())

    def directory(self, root: str | Path) -> Path:
        return Path(root) / self.stage / self.candidate_id / self.fold_id


def backend_identity_string(contract: Open5m330Contract, lightgbm_version: str) -> str:
    return logical_hash({
        **contract.backend_identity.as_parameters(),
        "lightgbm_version": lightgbm_version,
    })


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    staging.write_bytes(canonical_json_bytes(dict(payload)))
    os.replace(staging, path)


class TaskStore:
    """Filesystem task store with an explicit, non-skippable state machine."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    # -- state ----------------------------------------------------------
    def state(self, identity: TaskIdentity) -> str:
        directory = identity.directory(self.root)
        if (directory / RECEIPT_NAME).is_file():
            return STATE_COMPLETE
        if (directory / FAILURE_NAME).is_file():
            return STATE_FAILED
        if (directory / RUNNING_NAME).is_file():
            return STATE_RUNNING
        return STATE_PENDING

    def _transition(self, identity: TaskIdentity, target: str) -> None:
        current = self.state(identity)
        if target not in _ALLOWED_TRANSITIONS[current]:
            raise ContractError(
                f"{identity.candidate_id}/{identity.fold_id}: illegal transition "
                f"{current} -> {target}"
            )

    def begin(self, identity: TaskIdentity) -> Path:
        self._transition(identity, STATE_RUNNING)
        directory = identity.directory(self.root)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / FAILURE_NAME).unlink(missing_ok=True)
        _atomic_write_json(directory / RUNNING_NAME, {
            "task_key": identity.key(), "pid": os.getpid(), "started_at": _now(),
            **identity.payload(),
        })
        return directory

    def complete(
        self, identity: TaskIdentity, receipt: Mapping[str, Any],
    ) -> Path:
        self._transition(identity, STATE_COMPLETE)
        directory = identity.directory(self.root)
        payload = {**identity.payload(), **dict(receipt)}
        payload["task_key"] = identity.key()
        payload["completed_at"] = _now()
        missing = [name for name in REQUIRED_RECEIPT_FIELDS if name not in payload]
        if missing:
            raise ContractError(
                f"{identity.candidate_id}/{identity.fold_id}: receipt is missing "
                f"{missing}; a partial directory is not a complete task"
            )
        for name in ("model_path", "metrics_path"):
            target = Path(payload[name])
            if not target.is_absolute():
                target = directory / target
            if not target.exists():
                raise ContractError(
                    f"{identity.candidate_id}/{identity.fold_id}: {name} does not "
                    f"exist: {target}"
                )
        _atomic_write_json(directory / RECEIPT_NAME, payload)
        (directory / RUNNING_NAME).unlink(missing_ok=True)
        return directory

    def fail(self, identity: TaskIdentity, *, error: str, **extra: Any) -> Path:
        self._transition(identity, STATE_FAILED)
        directory = identity.directory(self.root)
        directory.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(directory / FAILURE_NAME, {
            "task_key": identity.key(), "error": error, "failed_at": _now(),
            **identity.payload(), **extra,
        })
        (directory / RUNNING_NAME).unlink(missing_ok=True)
        return directory

    # -- reuse ----------------------------------------------------------
    def reusable(self, identity: TaskIdentity) -> bool:
        """Only an identity-matching, fully receipted task may be reused."""

        directory = identity.directory(self.root)
        receipt_path = directory / RECEIPT_NAME
        if not receipt_path.is_file():
            return False
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if receipt.get("task_key") != identity.key():
            return False
        if any(name not in receipt for name in REQUIRED_RECEIPT_FIELDS):
            return False
        for key, value in identity.payload().items():
            if receipt.get(key) != value:
                return False
        for name in ("model_path", "metrics_path"):
            target = Path(receipt[name])
            if not target.is_absolute():
                target = directory / target
            if not target.exists():
                return False
        return True

    def receipt(self, identity: TaskIdentity) -> dict[str, Any]:
        path = identity.directory(self.root) / RECEIPT_NAME
        if not path.is_file():
            raise ContractError(
                f"{identity.candidate_id}/{identity.fold_id} has no receipt"
            )
        return json.loads(path.read_text(encoding="utf-8"))

    def discard_incomplete(self, identity: TaskIdentity) -> None:
        """Clear a crashed running marker so the task can be retried."""

        directory = identity.directory(self.root)
        if (directory / RECEIPT_NAME).is_file():
            raise ContractError("a complete task must not be discarded")
        (directory / RUNNING_NAME).unlink(missing_ok=True)

    # -- reporting ------------------------------------------------------
    def summarize(self, identities: Sequence[TaskIdentity]) -> dict[str, Any]:
        counts = {state: 0 for state in TASK_STATES}
        failures: list[dict[str, Any]] = []
        for identity in identities:
            state = self.state(identity)
            counts[state] += 1
            if state == STATE_FAILED:
                failures.append(json.loads(
                    (identity.directory(self.root) / FAILURE_NAME).read_text(
                        encoding="utf-8"
                    )
                ))
        return {
            "expected": len(identities),
            "completed": counts[STATE_COMPLETE],
            "failed": counts[STATE_FAILED],
            "running": counts[STATE_RUNNING],
            "pending": counts[STATE_PENDING],
            "complete_business_run": counts[STATE_COMPLETE] == len(identities),
            "failures": failures,
        }

    def orphan_directories(self, identities: Sequence[TaskIdentity]) -> list[str]:
        """Directories under the store that no expected task claims."""

        expected = {
            str(identity.directory(self.root).resolve()) for identity in identities
        }
        found: list[str] = []
        for candidate in self.root.rglob("*"):
            if not candidate.is_dir():
                continue
            if any(
                (candidate / name).is_file()
                for name in (RECEIPT_NAME, RUNNING_NAME, FAILURE_NAME)
            ) and str(candidate.resolve()) not in expected:
                found.append(str(candidate))
        return sorted(found)


def development_task_identities(
    contract: Open5m330Contract,
    manifest: Mapping[str, Any],
    fold_ids: Sequence[str],
    *,
    input_hash: str,
    backend_identity: str,
) -> tuple[TaskIdentity, ...]:
    """One task per formal candidate and fold; no candidate is left out."""

    if len(fold_ids) != contract.dates.development_fold_count:
        raise ContractError(
            f"expected {contract.dates.development_fold_count} folds, "
            f"received {len(fold_ids)}"
        )
    candidate_hash = manifest["manifest_sha256"]
    contract_hash = manifest["contract_hash"]
    return tuple(
        TaskIdentity(
            stage="development", candidate_id=row["candidate_id"], fold_id=fold_id,
            seed=contract.execution.seed, backend_identity=backend_identity,
            contract_hash=contract_hash, input_hash=input_hash,
            candidate_hash=candidate_hash,
        )
        for row in manifest["formal_candidates"]
        for fold_id in fold_ids
    )


def monthly_test_task_identities(
    contract: Open5m330Contract,
    manifest: Mapping[str, Any],
    month_ids: Sequence[str],
    *,
    input_hash: str,
    backend_identity: str,
) -> tuple[TaskIdentity, ...]:
    """One monthly expanding refit per formal candidate and Test month."""

    if len(month_ids) != contract.dates.test_month_count:
        raise ContractError(
            f"expected {contract.dates.test_month_count} Test months, "
            f"received {len(month_ids)}"
        )
    return tuple(
        TaskIdentity(
            stage="test", candidate_id=row["candidate_id"], fold_id=month_id,
            seed=contract.execution.seed, backend_identity=backend_identity,
            contract_hash=manifest["contract_hash"], input_hash=input_hash,
            candidate_hash=manifest["manifest_sha256"],
        )
        for row in manifest["formal_candidates"]
        for month_id in month_ids
    )


# --------------------------------------------------------------------------
# Resource snapshot and admission
# --------------------------------------------------------------------------

def _read_first_line(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").splitlines()[0].strip()
    except (OSError, IndexError):
        return None


def cpu_snapshot() -> dict[str, Any]:
    affinity: int | None
    try:
        affinity = len(os.sched_getaffinity(0))  # type: ignore[attr-defined]
    except AttributeError:
        affinity = None
    quota = _read_first_line(Path("/sys/fs/cgroup/cpu.max"))
    effective = affinity
    if quota and quota != "max":
        try:
            limit, period = (int(part) for part in quota.split())
            effective = max(1, limit // period)
        except ValueError:
            effective = affinity
    return {
        "logical_cpus": os.cpu_count(),
        "affinity_cpus": affinity,
        "cgroup_cpu_max": quota,
        "effective_cpus": effective if effective else os.cpu_count(),
    }


def ancestor_memory_snapshot(
    cgroup_root: str | Path = "/sys/fs/cgroup",
    proc_cgroup: str | Path = "/proc/self/cgroup",
) -> list[dict[str, Any]]:
    root = Path(cgroup_root)
    entry = _read_first_line(Path(proc_cgroup))
    if not root.is_dir() or entry is None:
        return []
    relative = entry.split(":")[-1].lstrip("/")
    observations: list[dict[str, Any]] = []
    current = root / relative
    while True:
        row: dict[str, Any] = {"cgroup_path": str(current)}
        for name in ("memory.high", "memory.max", "memory.current"):
            row[name] = _read_first_line(current / name)
        events = current / "memory.events"
        if events.is_file():
            try:
                row["memory.events"] = dict(
                    line.split(maxsplit=1)
                    for line in events.read_text(encoding="utf-8").splitlines()
                    if line
                )
            except (OSError, ValueError):
                row["memory.events"] = None
        observations.append(row)
        if current == root:
            break
        current = current.parent
    return observations


def oom_kill_count(
    cgroup_root: str | Path = "/sys/fs/cgroup",
    proc_cgroup: str | Path = "/proc/self/cgroup",
) -> int:
    total = 0
    for row in ancestor_memory_snapshot(cgroup_root, proc_cgroup):
        events = row.get("memory.events") or {}
        try:
            total += int(events.get("oom_kill", 0))
        except (TypeError, ValueError):
            continue
    return total


def filesystem_snapshot(path: str | Path) -> dict[str, Any]:
    """Real free bytes; an S3FS mount's virtual ``df`` is not a bucket quota."""

    target = Path(path)
    if not target.exists():
        return {"path": str(target), "exists": False}
    usage = shutil.disk_usage(target)
    mount_type = None
    mounts = Path("/proc/self/mounts")
    if mounts.is_file():
        best = ""
        try:
            for line in mounts.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) >= 3 and str(target).startswith(parts[1]) and len(parts[1]) > len(best):
                    best, mount_type = parts[1], parts[2]
        except OSError:
            mount_type = None
    return {
        "path": str(target),
        "exists": True,
        "total_bytes": int(usage.total),
        "free_bytes": int(usage.free),
        "mount_type": mount_type,
        "reported_capacity_is_authoritative": mount_type not in {"fuse.s3fs", "fuse"},
    }


def directory_bytes(path: str | Path) -> int:
    root = Path(path)
    if not root.exists():
        return 0
    total = 0
    for item in root.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def process_tree_rss_bytes() -> int | None:
    try:
        import psutil
    except ImportError:
        return None
    try:
        process = psutil.Process()
        total = process.memory_info().rss
        for child in process.children(recursive=True):
            try:
                total += child.memory_info().rss
            except psutil.Error:
                continue
        return int(total)
    except Exception:  # noqa: BLE001 - a snapshot must never break a run
        return None


def resource_snapshot(
    *, hot_root: str | Path, run_root: str | Path, output_root: str | Path,
) -> dict[str, Any]:
    return {
        "schema_version": "open5m_330_resource_snapshot_v1",
        "captured_at": _now(),
        "platform": os.name,
        "cpu": cpu_snapshot(),
        "memory_cgroups": ancestor_memory_snapshot(),
        "oom_kill_total": oom_kill_count(),
        "process_tree_rss_bytes": process_tree_rss_bytes(),
        "hot_root": {
            **filesystem_snapshot(hot_root),
            "used_bytes": directory_bytes(hot_root),
        },
        "run_root": filesystem_snapshot(run_root),
        "output_root": filesystem_snapshot(output_root),
    }


@dataclass(frozen=True)
class RuntimeConfig:
    topology_id: str
    concurrent_tasks: int
    threads_per_task: int
    cache_budget_bytes: int
    prefetch_depth: int
    publish_batch: int

    def payload(self) -> dict[str, Any]:
        return {
            "topology_id": self.topology_id,
            "concurrent_tasks": self.concurrent_tasks,
            "threads_per_task": self.threads_per_task,
            "cache_budget_bytes": self.cache_budget_bytes,
            "prefetch_depth": self.prefetch_depth,
            "publish_batch": self.publish_batch,
        }


def build_runtime_config(
    contract: Open5m330Contract,
    topology_id: str,
    *,
    available_cpus: int,
    cache_budget_bytes: int,
    prefetch_depth: int = 1,
    publish_batch: int = 64,
) -> RuntimeConfig:
    """Pick a declared topology, rescaling only when the CPU count differs."""

    declared = {item.topology_id: item for item in contract.execution.resource_topologies}
    if topology_id not in declared:
        raise ContractError(f"unknown resource topology: {topology_id}")
    topology = declared[topology_id]
    threads = topology.threads_per_task
    if topology.total_threads > available_cpus:
        threads = max(1, available_cpus // topology.tasks)
    return RuntimeConfig(
        topology_id=topology_id,
        concurrent_tasks=topology.tasks,
        threads_per_task=threads,
        cache_budget_bytes=int(cache_budget_bytes),
        prefetch_depth=int(prefetch_depth),
        publish_batch=int(publish_batch),
    )


def assert_runtime_change_is_legal(
    contract: Open5m330Contract,
    before: Mapping[str, Any],
    after: Mapping[str, Any],
) -> None:
    """Runtime tuning must not move a single research field."""

    changed = {
        key for key in set(before) | set(after)
        if before.get(key) != after.get(key)
    }
    frozen = changed - RUNTIME_TUNABLE - {"topology_id"}
    if frozen:
        raise ContractError(
            f"runtime configuration attempted to change research fields: {sorted(frozen)}"
        )
    forbidden = set(contract.execution.runtime_config_may_not_change) & changed
    if forbidden:
        raise ContractError(
            f"runtime configuration attempted to change {sorted(forbidden)}"
        )


@dataclass
class AdmissionController:
    """Bound concurrency by measured memory and real hot-cache bytes."""

    guard_bytes: int
    reserve_bytes: int
    peak_task_bytes: int
    cache_budget_bytes: int
    max_concurrent_tasks: int
    admitted: int = 0
    throttle_events: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.peak_task_bytes <= 0 or self.guard_bytes <= 0:
            raise ContractError("admission needs a positive guard and task peak")
        if self.guard_bytes <= self.reserve_bytes:
            raise ContractError("the guard must exceed the parent reserve")

    def safe_slots(self, *, hot_root_bytes: int) -> int:
        budget = self.guard_bytes - self.reserve_bytes - max(
            0, hot_root_bytes - self.cache_budget_bytes
        )
        if budget <= 0:
            return 0
        return max(0, min(self.max_concurrent_tasks, budget // self.peak_task_bytes))

    def admit(self, *, hot_root_bytes: int) -> bool:
        slots = self.safe_slots(hot_root_bytes=hot_root_bytes)
        if slots < self.max_concurrent_tasks:
            self.throttle_events.append({
                "at": _now(), "hot_root_bytes": hot_root_bytes,
                "safe_slots": slots, "requested": self.max_concurrent_tasks,
            })
        if self.admitted >= slots:
            return False
        self.admitted += 1
        return True

    def release(self) -> None:
        self.admitted = max(0, self.admitted - 1)


def mechanical_projection(
    *, measured_bundle_wall_seconds: float,
    bundle_equivalent_work: float, total_equivalent_work: float,
) -> dict[str, Any]:
    """A ratio, labelled as a ratio: never a delivery commitment."""

    if bundle_equivalent_work <= 0 or total_equivalent_work <= 0:
        raise ContractError("projection work units must be positive")
    if measured_bundle_wall_seconds <= 0:
        raise ContractError("projection needs a measured bundle wall time")
    factor = total_equivalent_work / bundle_equivalent_work
    return {
        "kind": "mechanical_projection",
        "is_commitment": False,
        "formula": (
            "measured_bundle_wall * total_equivalent_work / bundle_equivalent_work"
        ),
        "measured_bundle_wall_seconds": float(measured_bundle_wall_seconds),
        "bundle_equivalent_work": float(bundle_equivalent_work),
        "total_equivalent_work": float(total_equivalent_work),
        "scaling_factor": float(factor),
        "projected_seconds": float(measured_bundle_wall_seconds * factor),
        "projected_hours": float(measured_bundle_wall_seconds * factor / 3600.0),
        "known_uncertainties": [
            "the bundle is not a uniform sample of candidate cost",
            "round ceilings differ by learning rate",
            "cache warmth and S3FS publish time vary across the run",
            "concurrency interference is not linear in task count",
        ],
    }


# --------------------------------------------------------------------------
# One fit, end to end
#
# Assembling a training block is where the method row, the history policy and
# the eligibility filter meet.  Keeping it in one place means the Development
# fold and the monthly Test refit cannot drift apart: the Test runner calls the
# same assembler with a later cutoff and the selected iteration.
# --------------------------------------------------------------------------

import numpy as np
import pandas as pd

from .open5m_330_data import (
    average_rank_percentile_label,
    history_policy_from_method,
    history_sample_weights,
    read_hot_day,
    selection_set,
    standardize_day_features,
    standardize_day_label,
    training_dates_for_policy,
)
from .open5m_330_evaluation import (
    daily_rankic,
    evaluate_rounds,
    proportional_ndcg,
)
from .open5m_330_ranking import (
    assert_effective_identity,
    build_dataset,
    build_training_spec,
    contiguous_query_groups,
    effective_parameters,
    relevance_levels,
)


@dataclass(frozen=True)
class DayBlock:
    """One standardized trading day, ready to join a training matrix."""

    trade_date: Any
    features: Any
    raw_return: Any
    label_valid: Any
    no_long: Any
    no_short: Any
    stock_codes: Any

    @property
    def size(self) -> int:
        return int(self.features.shape[0])


def load_day_block(
    contract: Open5m330Contract,
    *,
    hot_root: str | Path,
    labels_root: str | Path,
    trade_date: Any,
    feature_columns: Sequence[str],
) -> DayBlock:
    """Join one materialized panel day to its labels and standardize it.

    The feature transform runs on the whole 09:35 candidate set and never sees
    label validity, so a day with few valid labels is scaled exactly like a day
    with many.
    """

    panel = read_hot_day(hot_root, trade_date)
    label_path = Path(labels_root) / f"date={trade_date.isoformat()}.parquet"
    if not label_path.is_file():
        raise ContractError(f"{trade_date}: labels have not been built")
    labels = pd.read_parquet(label_path)
    merged = panel.merge(
        labels, on="stock_code", how="inner", validate="one_to_one",
    )
    if merged.empty:
        raise ContractError(f"{trade_date}: panel and labels do not intersect")
    eligible = selection_set(merged)
    merged = merged.loc[eligible].reset_index(drop=True)
    if merged.empty:
        raise ContractError(f"{trade_date}: the 09:35 candidate set is empty")
    matrix, _ = standardize_day_features(contract, merged, list(feature_columns))
    return DayBlock(
        trade_date=trade_date,
        features=matrix,
        raw_return=merged["raw_return"].to_numpy(dtype=np.float64),
        label_valid=merged["label_valid"].to_numpy(dtype=bool),
        no_long=merged["no_long"].to_numpy(dtype=bool) | ~merged["entry_trade_present"].to_numpy(dtype=bool),
        no_short=merged["no_short"].to_numpy(dtype=bool) | ~merged["entry_trade_present"].to_numpy(dtype=bool),
        stock_codes=merged["stock_code"].to_numpy(),
    )


def _training_rows(
    contract: Open5m330Contract, method: Mapping[str, Any], block: DayBlock,
) -> Any:
    """Rows this method admits on one day, before the history weighting."""

    admitted = block.label_valid.copy()
    if method["family"] == "ranking":
        if method["side"] == "long":
            admitted &= ~block.no_long
        else:
            admitted &= ~block.no_short
    return admitted


def assemble_training_block(
    contract: Open5m330Contract,
    method: Mapping[str, Any],
    blocks: Sequence[DayBlock],
    *, include_features: bool = True,
) -> dict[str, Any]:
    """Features, target, weights and query groups for one candidate."""

    if not blocks:
        raise ContractError("a training block needs at least one day")
    policy = history_policy_from_method(method)
    calendar = [block.trade_date for block in blocks]
    admitted_dates = set(training_dates_for_policy(calendar, policy))

    features: list[Any] = []
    targets: list[Any] = []
    row_dates: list[Any] = []
    group_sizes: list[int] = []
    for block in blocks:
        if block.trade_date not in admitted_dates:
            continue
        rows = _training_rows(contract, method, block)
        count = int(rows.sum())
        if count == 0:
            continue
        if include_features:
            features.append(block.features[rows])
        if method["family"] == "ranking":
            targets.append(relevance_levels(
                block.raw_return[rows], side=method["side"],
                levels=contract.methods.ranking.relevance_levels,
            ).astype(np.float64))
            group_sizes.append(count)
        elif method["target_id"] == "R5":
            values = average_rank_percentile_label(
                block.raw_return[rows], np.ones(count, dtype=bool),
                trade_date=block.trade_date,
            )
            targets.append(values)
        else:
            values = standardize_day_label(
                contract, block.raw_return[rows], np.ones(count, dtype=bool),
                trade_date=block.trade_date,
            )
            targets.append(values)
        row_dates.extend([block.trade_date] * count)
    if not targets:
        raise ContractError(
            f"{method['method_id']}: the history policy admits no training row"
        )
    included, weights = history_sample_weights(
        row_dates, policy=policy,
        date_weight_alpha=float(method["date_weight_alpha"]),
        calendar=sorted(admitted_dates),
    )
    if not included.all():
        raise ContractError(
            f"{method['method_id']}: assembled rows fell outside the admitted window"
        )
    return {
        "features": np.concatenate(features, axis=0) if include_features else None,
        "target": np.concatenate(targets, axis=0),
        "weight": weights,
        "group": (
            np.asarray(group_sizes, dtype=np.int64)
            if method["family"] == "ranking" else None
        ),
        "row_dates": row_dates,
        "max_daily_cross_section": max(group_sizes) if group_sizes else max(
            Counter(row_dates).values()
        ),
    }


def assemble_validation_block(
    contract: Open5m330Contract, blocks: Sequence[DayBlock],
) -> dict[str, Any]:
    """Validation keeps every candidate stock; only pricing needs a label."""

    features = np.concatenate([block.features for block in blocks], axis=0)
    returns = np.concatenate([block.raw_return for block in blocks])
    return {
        "features": features,
        "raw_return": returns,
        "group_sizes": [block.size for block in blocks],
        "tradable_long": np.concatenate([~block.no_long for block in blocks]),
        "tradable_short": np.concatenate([~block.no_short for block in blocks]),
        "trade_dates": [block.trade_date for block in blocks],
    }


def run_fit(
    contract: Open5m330Contract,
    candidate: Mapping[str, Any],
    training: Mapping[str, Any],
    *,
    num_threads: int,
    num_boost_round: int | None = None,
):
    """Train one candidate and verify what LightGBM actually used."""

    spec = build_training_spec(
        contract, candidate, num_threads=num_threads,
        max_daily_cross_section=(
            training["max_daily_cross_section"]
            if candidate["family"] == "ranking" else None
        ),
    )
    dataset = build_dataset(
        spec, training["features"], training["target"], training["weight"],
        group=training["group"],
    )
    from .open5m_330_ranking import fit_candidate

    started = time.perf_counter()
    booster = fit_candidate(spec, dataset, num_boost_round=num_boost_round)
    elapsed = time.perf_counter() - started
    effective = assert_effective_identity(contract, spec, booster)
    return booster, spec, {
        "train_seconds": elapsed,
        "train_rows": int(training["features"].shape[0]),
        "train_features": int(training["features"].shape[1]),
        "effective_parameters": effective,
    }


def run_development_fold(
    contract: Open5m330Contract,
    candidate: Mapping[str, Any],
    *,
    train_blocks: Sequence[DayBlock],
    validation_blocks: Sequence[DayBlock],
    num_threads: int,
) -> dict[str, Any]:
    """One Development fold: fit to the round ceiling, record every round."""

    training = assemble_training_block(contract, candidate, train_blocks)
    booster, spec, timing = run_fit(
        contract, candidate, training, num_threads=num_threads,
    )
    validation = assemble_validation_block(contract, validation_blocks)
    started = time.perf_counter()
    rounds = evaluate_rounds(
        contract, booster, candidate=candidate,
        features=validation["features"], raw_return=validation["raw_return"],
        group_sizes=validation["group_sizes"],
        tradable_long=validation["tradable_long"],
        tradable_short=validation["tradable_short"],
        rounds=int(spec.num_boost_round), num_threads=num_threads,
    )
    timing["evaluation_seconds"] = time.perf_counter() - started
    return {
        "booster": booster,
        "spec": spec,
        "per_round_metrics": rounds,
        "timing": timing,
        "oof_date_count": len(validation_blocks),
    }


def run_test_month_refit(
    contract: Open5m330Contract,
    candidate: Mapping[str, Any],
    *,
    history_blocks: Sequence[DayBlock],
    prediction_blocks: Sequence[DayBlock],
    selected_iteration: int,
    num_threads: int,
) -> dict[str, Any]:
    """Refit to the selected iteration on history available before the month."""

    if selected_iteration < 1:
        raise ContractError(
            f"{candidate['candidate_id']}: selected iteration must be positive"
        )
    training = assemble_training_block(contract, candidate, history_blocks)
    booster, spec, timing = run_fit(
        contract, candidate, training, num_threads=num_threads,
        num_boost_round=selected_iteration,
    )
    predictions: list[dict[str, Any]] = []
    for block in prediction_blocks:
        score = booster.predict(block.features, raw_score=True, num_threads=num_threads)
        predictions.append({
            "trade_date": block.trade_date,
            "stock_code": block.stock_codes,
            "score": np.asarray(score, dtype=np.float64),
            "raw_return": block.raw_return,
            "no_long": block.no_long,
            "no_short": block.no_short,
        })
    return {
        "booster": booster,
        "spec": spec,
        "predictions": predictions,
        "timing": timing,
        "selected_iteration": int(selected_iteration),
        "history_dates": sorted({block.trade_date for block in history_blocks}),
    }
