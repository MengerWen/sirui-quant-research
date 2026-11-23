#!/usr/bin/env python3
"""Run resumable full-period SZSE Open5m kernel-scale calibration."""

from __future__ import annotations

import argparse
from collections import deque
from contextlib import nullcontext
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import lru_cache, partial
import hashlib
import json
import math
import multiprocessing
import os
from pathlib import Path
import re
import shutil
import signal
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import Mapping, Sequence

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq


REPO_ROOT = Path(__file__).resolve().parents[1]
for source in (
    REPO_ROOT / "scripts",
    REPO_ROOT / "因子" / "algobench" / "src",
    REPO_ROOT / "因子" / "lowlat" / "src",
    REPO_ROOT / "lv2_snapshot_workspace" / "src",
):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))

from calibrate_kernel_scales import (  # noqa: E402
    FULL_PERIOD_END,
    FULL_PERIOD_EXPECTED_TRADING_DAYS,
    FULL_PERIOD_EXPECTED_YEAR_COUNTS,
    FULL_PERIOD_START,
    REGISTERED_SCALE_DEFAULTS,
    FullPeriodCalibrationConfig,
    load_full_period_calibration_config,
    summarize_open5m_calibration_stock_day,
    write_stock_day_median_atomic,
)
from algobench.cancel_lag_distribution import (  # noqa: E402
    load_cancel_lag_calendar,
    load_cancel_lag_universe,
)
from algobench.formal_artifact_graph import Artifact  # noqa: E402
from algobench.event_prestate import (  # noqa: E402
    PAIR_CANDIDATE_PRESTATE_COLUMNS,
    PAIR_CANDIDATE_PRESTATE_LEGS,
)
from algobench.event_windows import CanonicalEventBlock  # noqa: E402
from algobench.formal_calibration_sufficient import (  # noqa: E402
    OPEN5M_KERNEL_CALIBRATION_ARROW_SCHEMA,
    OPEN5M_KERNEL_CALIBRATION_COLUMNS,
    OPEN5M_KERNEL_CALIBRATION_SUFFICIENT_SCHEMA_VERSION,
)
from algobench.formal_engine import (  # noqa: E402
    NoEvidenceOrders,
    build_shared_artifacts,
    make_open5m_kernel_calibration_sink,
)
from algobench.formal_evaluation_specs import (  # noqa: E402
    load_formal_evaluation_specs,
)
from algobench.formal_pair_execution import PairExecutionPlan  # noqa: E402
from lowlat.events import normalize_code  # noqa: E402
from snapshot.events import build_event_stream  # noqa: E402
from snapshot.io import DataTimeInterval, process_peak_rss_bytes  # noqa: E402
from snapshot.query_plan import (  # noqa: E402
    QueryPlan,
    QueryTelemetry,
    append_query_telemetry,
)
from snapshot.scheduler import (  # noqa: E402
    CodeDayInput,
    ConsumerOutput,
    DailyScheduler,
    SchedulerSettings,
)
from snapshot.replay.options import DEFAULT_REPLAY_OPTIONS, ReplayOptions, CUTOFF_REPLAY


EXPECTED_DATE_COUNT = FULL_PERIOD_EXPECTED_TRADING_DAYS
DEFAULT_REFERENCE_ROOT = Path("/home/wenjie/hdd-store/outputs/sirui/algobench")
OPEN5M_EVALUATION_CONFIG = (
    REPO_ROOT
    / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
)
REQUIRED_COLUMNS_BY_TABLE = {
    "order": (
        "seq", "channel_no", "code", "qty", "price", "data_time", "side",
        "order_id", "ord_type",
    ),
    "trade": (
        "seq", "channel_no", "code", "qty", "price", "data_time", "bid_id",
        "ask_id",
    ),
    "cancel": (
        "seq", "channel_no", "code", "qty", "data_time", "order_id",
    ),
}
FORBIDDEN_COLUMN = re.compile(
    r"(?:return|label|target|forward|future|收益|(^|_)ic($|_))", re.IGNORECASE
)
PAIR_EXECUTION = PairExecutionPlan(
    create_parquet_sink=False,
    create_calibration_sink=False,
    create_reducer_sink=False,
    persist_full_pairs=False,
    require_exact_shadow_compare=False,
)
CALIBRATION_SUMMARY_STREAM_COLUMNS = (
    "cancel_seq",
    "cancel_ts",
    "replacement_submit_seq",
    "replacement_submit_ts",
    "sequence_mode",
    "price_gate_lane",
    "quantity_distance_fraction",
    "ordinary_price_distance_ticks",
    "bbo_distance_ticks",
    "special_marketability_tick_gap",
)
LARGE_STOCK_EVENT_THRESHOLD = 500_000
LARGE_STOCK_PROCESS_SHARDS = 16
LARGE_STOCK_CANDIDATE_BATCH_WORKERS = 12
LARGE_STOCK_CALIBRATION_REDUCE_WORKERS = 4
REMOTE_HOT_FILESYSTEMS = {
    "cifs",
    "fuse.s3fs",
    "nfs",
    "nfs4",
    "s3fs",
    "smb3",
    "sshfs",
}
CANDIDATE_RETENTION_ALL = "all"
CANDIDATE_RETENTION_NONE = "none"
CANDIDATE_RETENTION_QUARTERLY_AUDIT = "quarterly_audit"
CANDIDATE_RETENTION_CHOICES = (
    CANDIDATE_RETENTION_ALL,
    CANDIDATE_RETENTION_NONE,
    CANDIDATE_RETENTION_QUARTERLY_AUDIT,
)
_CALIBRATION_KERNEL_FUTURE = None
_CALIBRATION_KERNEL_THREAD = None
_CALIBRATION_KERNEL_REPORTED = False


def _prepare_calibration_kernels(*, extra_preparer=None):
    from algobench.event_prestate_accel import prepare_event_prestate_kernel
    from snapshot.replay.visible_numeric import prepare_visible_numeric_kernel
    import fcntl
    cache = Path(os.environ.get('NUMBA_CACHE_DIR', tempfile.gettempdir())).resolve()
    cache.mkdir(parents=True, exist_ok=True)
    if _filesystem_type(cache) in REMOTE_HOT_FILESYSTEMS:
        raise ValueError('calibration kernel cache must use local storage')
    families = [('prestate', prepare_event_prestate_kernel), ('visible', prepare_visible_numeric_kernel)]
    if extra_preparer is not None:
        key = hashlib.sha256((extra_preparer.__module__ + '.' + extra_preparer.__qualname__).encode()).hexdigest()[:16]
        families.append(('extra-' + key, extra_preparer))
    identity = multiprocessing.current_process()._identity
    offset = identity[-1] % len(families) if identity else 0
    for name, prepare in families[offset:] + families[:offset]:
        with (cache/('calibration-compile-' + name + '.lock')).open('a+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            prepare()


def _initialize_calibration_worker(*, prepare_kernels=None):
    import threading
    global _CALIBRATION_KERNEL_FUTURE, _CALIBRATION_KERNEL_THREAD, _CALIBRATION_KERNEL_REPORTED
    _CALIBRATION_KERNEL_FUTURE = Future()
    _CALIBRATION_KERNEL_REPORTED = False
    def prepare():
        started, cpu = time.perf_counter(), time.process_time()
        try:
            (prepare_kernels or _prepare_calibration_kernels)()
        except BaseException as error:
            _CALIBRATION_KERNEL_FUTURE.set_exception(error)
        else:
            _CALIBRATION_KERNEL_FUTURE.set_result(dict(wall_seconds=time.perf_counter()-started,
                cpu_seconds=time.process_time()-cpu))
    _CALIBRATION_KERNEL_THREAD = threading.Thread(target=prepare, name='calibration-kernel-startup', daemon=True)
    _CALIBRATION_KERNEL_THREAD.start()


def _wait_calibration_kernels():
    global _CALIBRATION_KERNEL_REPORTED
    if _CALIBRATION_KERNEL_FUTURE is None or _CALIBRATION_KERNEL_REPORTED:
        return dict(wall_seconds=0., cpu_seconds=0.)
    try:
        usage = _CALIBRATION_KERNEL_FUTURE.result()
    finally:
        _CALIBRATION_KERNEL_THREAD.join()
    _CALIBRATION_KERNEL_REPORTED = True
    return usage


def _calibration_worker_ready():
    return os.getpid()


def calibration_compute_executor(*, max_workers: int, prepare_kernels=None) -> ProcessPoolExecutor:
    context = (
        multiprocessing.get_context("fork")
        if os.name == "posix"
        else multiprocessing.get_context()
    )
    executor = ProcessPoolExecutor(max_workers=max_workers, mp_context=context,
        initializer=partial(_initialize_calibration_worker, prepare_kernels=prepare_kernels) if os.name == 'posix' else None)
    if os.name == 'posix':
        # Fork all workers before day/extraction threads start; compilation stays asynchronous.
        try:
            executor.submit(_calibration_worker_ready).result()
        except BaseException:
            executor.shutdown(wait=True, cancel_futures=True)
            raise
    return executor


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--start-date", required=True)
    parser.add_argument("--end-date", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--hot-root", type=Path, default=None)
    parser.add_argument(
        "--reuse-root",
        type=Path,
        action="append",
        default=[],
        help=(
            "Import scientifically compatible completed-date receipts; "
            "repeatable."
        ),
    )
    parser.add_argument(
        "--reuse-compatible-revision",
        action="append",
        default=[],
        help="Explicit source revision allowed for --reuse-root; repeatable.",
    )
    parser.add_argument(
        "--reference-root",
        type=Path,
        default=Path(os.environ.get("SIRUI_REFERENCE_ALGOBENCH_ROOT", DEFAULT_REFERENCE_ROOT)),
    )
    parser.add_argument("--revision", default=None)
    parser.add_argument("--replay-version", choices=(DEFAULT_REPLAY_OPTIONS.version, CUTOFF_REPLAY),
                        default=DEFAULT_REPLAY_OPTIONS.version)
    parser.add_argument('--source-gap-registry', type=Path)
    parser.add_argument('--source-gap-registry-sha256')
    parser.add_argument('--compatibility-declaration', type=Path)
    parser.add_argument('--compatibility-declaration-sha256')
    parser.add_argument(
        "--extract-workers", type=int,
        default=int(os.environ.get("SIRUI_EXTRACT_WORKERS", "2")),
    )
    parser.add_argument(
        "--compute-workers", type=int,
        default=int(os.environ.get("SIRUI_COMPUTE_WORKERS", "16")),
    )
    parser.add_argument(
        "--compute-queue-depth", type=int,
        default=int(os.environ.get("SIRUI_COMPUTE_QUEUE_DEPTH", "32")),
    )
    parser.add_argument(
        "--parser-threads", type=int,
        default=int(os.environ.get("SIRUI_PARSER_THREADS_PER_STREAM", "4")),
    )
    parser.add_argument(
        "--materialized-day-limit", type=int,
        default=int(os.environ.get("SIRUI_MATERIALIZED_DAY_LIMIT", "2")),
    )
    parser.add_argument("--codes", nargs="*", default=None)
    parser.add_argument("--compute-workers-after-extraction", type=int, choices=(12, 16), default=None)
    parser.add_argument("--compute-memory-budget-gib", type=int, default=32)
    parser.add_argument("--compute-memory-bytes-per-input-row", type=int, default=20000)
    parser.add_argument("--pair-native-build", type=Path, help="Use the verified C++ stock cursor and six calibration histograms")
    parser.add_argument("--prepared-mysql", type=Path, help="Use a verified Doris prepared-statement client")
    parser.add_argument("--prepared-mysql-sha256")
    parser.add_argument("--large-stock-shards", type=int, choices=(1, 4, 8, 16), default=1)
    parser.add_argument('--overlap-days', type=int, choices=(1, 2), default=1)
    parser.add_argument(
        "--candidate-retention",
        choices=CANDIDATE_RETENTION_CHOICES,
        default=CANDIDATE_RETENTION_ALL,
    )
    parser.add_argument("--manifest-only", action="store_true")
    return parser


def load_history_dates(reference_root: str | Path) -> tuple[str, ...]:
    dates = tuple(
        load_cancel_lag_calendar(
            reference_root, start=FULL_PERIOD_START, end=FULL_PERIOD_END
        )
    )
    year_counts = {
        year: sum(day.startswith(year) for day in dates)
        for year in FULL_PERIOD_EXPECTED_YEAR_COUNTS
    }
    if (
        len(dates) != EXPECTED_DATE_COUNT
        or not dates
        or dates[0] != FULL_PERIOD_START
        or dates[-1] != FULL_PERIOD_END
        or year_counts != dict(FULL_PERIOD_EXPECTED_YEAR_COUNTS)
        or dates != tuple(sorted(set(dates)))
    ):
        raise ValueError(
            "accepted L1 calendar must contain the frozen 601 dates "
            "with 242/243/116 observations"
        )
    return dates


def select_dates(
    dates: Sequence[str], start_date: str, end_date: str
) -> tuple[str, ...]:
    start = pd.Timestamp(start_date).date().isoformat()
    end = pd.Timestamp(end_date).date().isoformat()
    if start < FULL_PERIOD_START or end > FULL_PERIOD_END or start > end:
        raise ValueError("selected dates are outside the frozen calibration period")
    selected = tuple(day for day in dates if start <= day <= end)
    if not selected:
        raise ValueError("selected calibration interval contains no trading dates")
    return selected


def quarter_end_audit_dates(dates: Sequence[str]) -> tuple[str, ...]:
    """Return the last frozen trading date in every represented calendar quarter."""

    normalized = tuple(pd.Timestamp(day).date().isoformat() for day in dates)
    if not normalized or normalized != tuple(sorted(set(normalized))):
        raise ValueError("audit source dates must be sorted and unique")
    latest_by_quarter: dict[tuple[int, int], str] = {}
    for day in normalized:
        timestamp = pd.Timestamp(day)
        quarter = (int(timestamp.year), (int(timestamp.month) - 1) // 3 + 1)
        latest_by_quarter[quarter] = day
    return tuple(latest_by_quarter[key] for key in sorted(latest_by_quarter))


def retained_audit_dates(
    policy: str,
    *,
    full_dates: Sequence[str],
    selected_dates: Sequence[str],
) -> tuple[str, ...]:
    selected = set(selected_dates)
    if policy == CANDIDATE_RETENTION_ALL:
        return tuple(day for day in full_dates if day in selected)
    if policy == CANDIDATE_RETENTION_NONE:
        return ()
    if policy == CANDIDATE_RETENTION_QUARTERLY_AUDIT:
        return tuple(
            day for day in quarter_end_audit_dates(full_dates) if day in selected
        )
    raise ValueError(f"unsupported candidate retention policy: {policy}")


def build_calibration_query_plan(day: str, codes: Sequence[str], *, include_preopen_context=False) -> QueryPlan:
    if include_preopen_context:
        return QueryPlan.for_research(day, codes, tables=("order", "trade", "cancel"),
            data_time_upper_bound=f"{day} 09:35:00", columns_by_table=REQUIRED_COLUMNS_BY_TABLE)
    interval = DataTimeInterval(
        f"{day} 09:30:00",
        f"{day} 09:35:00",
    )
    return QueryPlan.for_research(
        day,
        codes,
        tables=("order", "trade", "cancel"),
        data_time_intervals_by_table={
            table: (interval,) for table in ("order", "trade", "cancel")
        },
        columns_by_table=REQUIRED_COLUMNS_BY_TABLE,
    )


def build_calibration_event_block(
    order: pd.DataFrame,
    trade: pd.DataFrame,
    cancel: pd.DataFrame,
    *,
    date: str,
    code: str,
    include_preopen_context: bool = False,
) -> CanonicalEventBlock:
    """Build the canonical block directly from the frozen Open5m extract."""

    frame = build_event_stream(order, trade, cancel)
    if include_preopen_context:
        from algobench.event_windows import canonicalize_event_block, attach_numeric_events
        expected_code = normalize_code(code)
        observed_codes = {normalize_code(value) for value in frame["code"].unique()}
        if observed_codes and observed_codes != {expected_code}:
            raise ValueError(f"calibration event code mismatch: {sorted(observed_codes)}")
        block = canonicalize_event_block(frame, window_spec=_load_open5m_window_cached())
        day = pd.Timestamp(date).normalize()
        stamps = block.frame.ts
        if len(block.future_positions) or stamps.isna().any() or not (stamps.ge(day) & stamps.lt(day+pd.Timedelta(days=1))).all():
            raise ValueError("corrected calibration requires same-day context and strict evidence cutoff")
        return replace(attach_numeric_events(block), deferred_post_state=True)
    frame.rename(
        columns={"evtype": "etype", "price_i": "price_tick"},
        inplace=True,
    )
    expected_code = normalize_code(code)
    observed_codes = {
        normalize_code(value) for value in frame["code"].unique().tolist()
    }
    if observed_codes and observed_codes != {expected_code}:
        raise ValueError(
            f"calibration event code mismatch: {sorted(observed_codes)}"
        )
    day = pd.Timestamp(date).date().isoformat()
    start = pd.Timestamp(f"{day} 09:30:00")
    end = pd.Timestamp(f"{day} 09:35:00")
    if frame["ts"].isna().any() or not (
        frame["ts"].ge(start) & frame["ts"].lt(end)
    ).all():
        raise ValueError("calibration events must stay inside [09:30, 09:35)")
    frame["code"] = expected_code
    frame["side"] = frame["side"].fillna("").astype(str).str.upper()
    frame["ord_type"] = (
        frame["ord_type"].fillna("").astype(str).str.upper().str[:1]
    )
    frame["phase"] = pd.Series("cont", index=frame.index, dtype="object")
    frame["event_pos"] = np.arange(len(frame), dtype=np.int64)
    frame["formal_view"] = "evidence"
    evidence = np.arange(len(frame), dtype=np.int64)
    empty = np.empty(0, dtype=np.int64)
    return CanonicalEventBlock(
        frame=frame,
        context_positions=empty.copy(),
        evidence_positions=evidence,
        future_positions=empty.copy(),
        window_spec=_load_open5m_window_cached(),
    )


@lru_cache(maxsize=1)
def _kernel_object_publication():
    from algobench.artifact_io import ObjectPublication
    return ObjectPublication('/home/wangly/hdd-store', 'sirui-wangly/wangly', native_control_reads=True)


def _object_publication_for(path):
    from algobench.artifact_io import ObjectPublication
    publication = ObjectPublication.for_path(path)
    if publication is not None:
        return publication
    value = os.path.abspath(os.path.expanduser(os.fspath(path)))
    if os.name == 'posix' and value.startswith('/home/wenjie/hdd-store/'):
        return ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie')
    return None


def _artifact_path(path):
    path = Path(path).expanduser()
    return Path(os.path.abspath(path)) if _object_publication_for(path) is not None else path.resolve()


def read_committed_json(path, *, optional=False):
    publication = _object_publication_for(path)
    if publication is not None:
        return publication.read_json(path, optional=optional)
    path = Path(path)
    if optional and not path.is_file():
        return None
    return json.loads(path.read_text(encoding='utf-8'))


def read_committed_parquet(path, *, expected_sha256=None):
    publication = _object_publication_for(path)
    if publication is None:
        return pd.read_parquet(path)
    expected = expected_sha256 or sha256_file(Path(path))
    with tempfile.TemporaryDirectory(prefix='kernel-component-read-') as temporary:
        local = Path(temporary)/'component.parquet'
        publication.stage_verified(path, local, expected_sha256=expected, maximum_bytes=64*1024**2)
        return pd.read_parquet(local)


def _publish_object_file(source, target, **kwargs):
    from algobench.artifact_io import publish_file
    return publish_file(source, target, **kwargs)


def sha256_file(path: Path) -> str:
    publication = _object_publication_for(path)
    if publication is not None:
        return publication.readback_sha256(path)
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sequence_hash(values: Sequence[str]) -> str:
    return hashlib.sha256(("\n".join(values) + "\n").encode("utf-8")).hexdigest()


def _filesystem_type(path: str | Path) -> str:
    """Return the Linux mount type containing path, or ``unknown`` elsewhere."""

    mountinfo = Path("/proc/self/mountinfo")
    if not mountinfo.is_file():
        return "unknown"
    target = Path(path).expanduser().resolve()
    best_mount = Path("/")
    best_type = "unknown"
    for line in mountinfo.read_text(encoding="utf-8").splitlines():
        fields = line.split()
        try:
            separator = fields.index("-")
        except ValueError:
            continue
        if len(fields) <= separator + 1:
            continue
        mount_text = (
            fields[4]
            .replace("\\040", " ")
            .replace("\\011", "\t")
            .replace("\\012", "\n")
            .replace("\\134", "\\")
        )
        mount = Path(mount_text)
        try:
            target.relative_to(mount)
        except ValueError:
            continue
        if len(mount.parts) >= len(best_mount.parts):
            best_mount = mount
            best_type = fields[separator + 1].lower()
    return best_type


def _paths_overlap(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents


def resolve_calibration_hot_root(
    *,
    configured: str | Path | None,
    output_root: str | Path,
    scratch_root: str | Path,
    revision: str,
    config_hash: str,
) -> Path:
    """Resolve stable local storage for high-frequency stock-day state."""

    persistent_output = _artifact_path(output_root)
    persistent_scratch = _artifact_path(scratch_root)
    environment = os.environ.get("SIRUI_CALIBRATION_HOT_ROOT", "").strip()
    base = Path(
        configured
        or environment
        or (Path(tempfile.gettempdir()) / "sirui-open5m-kernel-calibration")
    )
    base = base.expanduser().resolve()
    if _paths_overlap(base, persistent_output) or _paths_overlap(base, persistent_scratch):
        raise ValueError("calibration hot root must be disjoint from persistent roots")
    filesystem = _filesystem_type(base)
    if filesystem in REMOTE_HOT_FILESYSTEMS or filesystem.startswith("fuse"):
        raise ValueError(
            "calibration hot root must use a local filesystem; "
            f"observed {filesystem!r} at {base}"
        )
    token = hashlib.sha256(
        f"{persistent_output}|{revision}|{config_hash}".encode("utf-8")
    ).hexdigest()[:24]
    root = base / token
    root.mkdir(parents=True, exist_ok=True)
    return root


def atomic_publish_bytes(path: str | Path, payload: bytes) -> Path:
    target = _artifact_path(path)
    publication = _object_publication_for(target)
    if publication is None:
        target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=target.parent if publication is None else None,
        prefix=f".{target.name}.", suffix=".tmp", delete=False
    ) as handle:
        temporary = Path(handle.name)
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        if publication is None:
            os.replace(temporary, target)
        else:
            _publish_object_file(temporary, target, object_publication=publication, prepare_parent=False)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def atomic_write_json(path: str | Path, payload: Mapping[str, object]) -> Path:
    encoded = (
        json.dumps(dict(payload), ensure_ascii=False, sort_keys=True, indent=2)
        + "\n"
    ).encode("utf-8")
    return atomic_publish_bytes(path, encoded)


def completion_marker_path(output_root: str | Path, day: str, code: str) -> Path:
    return (
        Path(output_root).expanduser().resolve()
        / "completed"
        / f"date={day}"
        / f"code={str(code).zfill(6)}.json"
    )


def completion_identity(marker: Mapping[str, object]) -> dict[str, str]:
    return {
        name: str(marker.get(name, ""))
        for name in ("config_hash", "revision", "date", "code", "input_identity")
    }


def _json_summary_value(value: object) -> object:
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    return value


def build_completion_marker(
    *,
    date: str,
    code: str,
    config_hash: str,
    revision: str,
    input_identity: str,
    fragment_path: str | Path,
    summary_path: str | Path,
    metrics: Mapping[str, object],
    logical_fingerprint: str | None = None,
    logical_fingerprint_kind: str = "candidate_rows_v1",
    summary_row: Mapping[str, object] | None = None,
    candidate_columns: Sequence[str] | None = None,
) -> dict[str, object]:
    fragment = Path(fragment_path).expanduser().resolve()
    summary = Path(summary_path).expanduser().resolve()
    marker: dict[str, object] = {
        "schema_version": "open5m-kernel-calibration-stock-day-v1",
        "status": "complete",
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": str(config_hash),
        "revision": str(revision),
        "date": pd.Timestamp(date).date().isoformat(),
        "code": str(code).zfill(6),
        "input_identity": str(input_identity),
        "fragment_path": str(fragment),
        "fragment_sha256": sha256_file(fragment),
        "fragment_logical_fingerprint": str(
            logical_fingerprint or sha256_file(fragment)
        ),
        "fragment_logical_fingerprint_kind": str(logical_fingerprint_kind),
        "summary_path": str(summary),
        "summary_sha256": sha256_file(summary),
        "metrics": dict(metrics),
    }
    if summary_row is not None:
        marker["summary_row"] = {
            str(name): _json_summary_value(value)
            for name, value in summary_row.items()
        }
        marker["summary_columns"] = [str(name) for name in summary_row]
    if candidate_columns is not None:
        marker["candidate_columns"] = [str(name) for name in candidate_columns]
    return marker


def load_resumable_completion(
    marker_path: str | Path, expected_identity: Mapping[str, object]
) -> dict[str, object] | None:
    path = Path(marker_path).expanduser().resolve()
    if not path.is_file():
        return None
    marker = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(marker, dict) or marker.get("status") != "complete":
        raise ValueError(f"invalid completion marker: {path}")
    actual = completion_identity(marker)
    expected = {name: str(value) for name, value in expected_identity.items()}
    if actual != expected:
        raise ValueError(
            f"completion identity mismatch for {actual.get('date')}/{actual.get('code')}"
        )
    for name in ("fragment", "summary"):
        artifact = Path(str(marker.get(f"{name}_path", "")))
        expected_hash = str(marker.get(f"{name}_sha256", ""))
        if not artifact.is_file() or sha256_file(artifact) != expected_hash:
            raise ValueError(f"completion artifact hash mismatch: {name}")
    return marker


def completed_date_receipt_path(output_root: str | Path, day: str) -> Path:
    date = pd.Timestamp(day).date().isoformat()
    return _artifact_path(output_root) / "completed_dates" / f"date={date}.json"


def completed_date_identity(receipt: Mapping[str, object]) -> dict[str, str]:
    return {
        name: str(receipt.get(name, ""))
        for name in (
            "config_hash",
            "revision",
            "date",
            "source_universe_sha256",
        )
    }


def load_completed_date_receipt(
    receipt_path: str | Path,
    expected_identity: Mapping[str, object],
    *,
    candidate_retention_policy: str = CANDIDATE_RETENTION_ALL,
    archive_required: bool = True,
    calibration_provenance: Mapping[str, object] | None = None,
    replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS,
    source_gap_registry=None,
    compatibility_declaration=None,
    allow_declared_source=False,
) -> dict[str, object] | None:
    path = _artifact_path(receipt_path)
    publication = _object_publication_for(path)
    if publication is None:
        if not path.is_file():
            return None
        receipt = json.loads(path.read_text(encoding="utf-8"))
    else:
        receipt = publication.read_json(path, optional=True)
        if receipt is None:
            return None
    if not isinstance(receipt, dict) or receipt.get("status") != "complete":
        raise ValueError(f"invalid completed-date receipt: {path}")
    actual = completed_date_identity(receipt)
    expected = {name: str(value) for name, value in expected_identity.items()}
    if actual != expected:
        raise ValueError(f"completed-date identity mismatch for {actual.get('date')}")
    if calibration_provenance is not None:
        from algobench.formal_calibration_lineage import validate_date_replay_lineage, scientific_code_identity
        lineage = receipt.get('calibration_lineage', {})
        science = scientific_code_identity()['content_sha256']
        source_science = lineage.get('scientific_code_sha256')
        expected_options = replay_options
        if source_science != science:
            from algobench.formal_calibration_compatibility import require_declared_compatibility
            pair = require_declared_compatibility(compatibility_declaration, source_science, science,
                config_hash=receipt['config_hash'], feature_scope_identity=calibration_provenance['feature_scope_identity'])
            if pair['target_replay_options'] != replay_options.metadata():
                raise ValueError('compatibility target replay contract differs')
            metadata = pair['source_replay_options']
            expected_options = ReplayOptions(metadata['version'], metadata['post_event_hold'])
            if expected_options.metadata() != metadata:
                raise ValueError('compatibility source replay contract differs')
            if not allow_declared_source:
                reuse = receipt.get('reuse', {})
                expected_reuse = dict(source_scientific_code_sha256=source_science,
                    target_scientific_code_sha256=science, compatibility_declaration_sha256=compatibility_declaration['sha256'])
                if any(reuse.get(k) != v for k, v in expected_reuse.items()):
                    raise ValueError('imported receipt is missing its declared scientific transition')
        validate_date_replay_lineage(lineage,
            feature_scope_identity=calibration_provenance["feature_scope_identity"],
            scientific_code_sha256=source_science, replay_options=expected_options,
            source_gap_registry=source_gap_registry)
    if receipt.get("candidate_retention_policy") != candidate_retention_policy:
        raise ValueError("completed-date retention policy mismatch")
    if receipt.get("archive_retained") is not archive_required:
        raise ValueError("completed-date archive retention mismatch")
    for name in ("summary", "date_median"):
        artifact = Path(str(receipt.get(f"{name}_path", "")))
        expected_hash = str(receipt.get(f"{name}_sha256", ""))
        if ((_object_publication_for(artifact) is None and not artifact.is_file())
                or sha256_file(artifact) != expected_hash):
            raise ValueError(f"completed-date artifact hash mismatch: {name}")
    if archive_required:
        archive = Path(str(receipt.get("archive_path", "")))
        if (
            not archive.is_file()
            or archive.stat().st_size != int(receipt.get("archive_bytes", -1))
        ):
            raise ValueError("completed-date artifact hash mismatch: archive")
    elif any(
        (
            receipt.get("archive_path") is not None,
            receipt.get("archive_sha256") is not None,
            int(receipt.get("archive_bytes", -1)) != 0,
        )
    ):
        raise ValueError("non-audit date unexpectedly retained a candidate archive")
    return receipt


def _atomic_copy_verified(source: Path, target: Path, expected_sha256: str) -> Path:
    source_publication = _object_publication_for(source)
    target_publication = _object_publication_for(target)
    if source_publication is not None or target_publication is not None:
        with tempfile.TemporaryDirectory(prefix='kernel-compatible-import-') as temporary:
            local = Path(temporary)/'component.parquet'
            if source_publication is not None:
                source_publication.stage_verified(source, local, expected_sha256=expected_sha256,
                    maximum_bytes=64*1024**2)
            else:
                if sha256_file(source) != expected_sha256:
                    raise ValueError('reuse source hash mismatch')
                shutil.copyfile(source, local)
            _publish_object_file(local, target, expected_sha256=expected_sha256,
                object_publication=target_publication, prepare_parent=target_publication is None)
        return target
    source = source.expanduser().resolve()
    target = target.expanduser().resolve()
    if sha256_file(source) != expected_sha256:
        raise ValueError(f"reuse source hash mismatch: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
        delete=False,
    ) as handle:
        temporary = Path(handle.name)
    try:
        _publish_large_file(source, temporary)
        if sha256_file(temporary) != expected_sha256:
            raise ValueError(f"reuse copy hash mismatch: {target}")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def import_compatible_completed_date(
    *,
    source_root: str | Path,
    output_root: str | Path,
    day: str,
    config_hash: str,
    revision: str,
    source_universe_sha256: str,
    candidate_retention_policy: str,
    archive_required: bool,
    compatible_revisions: Sequence[str],
    calibration_provenance: Mapping[str, object] | None = None,
    replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS,
    source_gap_registry=None,
    compatibility_declaration=None,
) -> dict[str, object] | None:
    """Import one hash-verified date whose scientific contract is unchanged."""

    source_output = _artifact_path(source_root)
    target_output = _artifact_path(output_root)
    if source_output == target_output:
        raise ValueError("reuse-root must differ from output-root")
    source_receipt_path = completed_date_receipt_path(source_output, day)
    raw = read_committed_json(source_receipt_path, optional=True)
    if raw is None:
        return None
    source_revision = str(raw.get("revision", ""))
    allowed = {str(value) for value in compatible_revisions}
    if source_revision not in allowed:
        raise ValueError(
            f"reuse source revision is not explicitly compatible: {source_revision}"
        )
    source_receipt = load_completed_date_receipt(
        source_receipt_path,
        {
            "config_hash": config_hash,
            "revision": source_revision,
            "date": day,
            "source_universe_sha256": source_universe_sha256,
        },
        candidate_retention_policy=candidate_retention_policy,
        archive_required=archive_required,
        calibration_provenance=calibration_provenance,
        replay_options=replay_options, source_gap_registry=source_gap_registry,
        compatibility_declaration=compatibility_declaration, allow_declared_source=True,
    )
    if source_receipt is None:
        return None
    summary_target = target_output / "stock_day_medians" / f"date={day}.parquet"
    date_median_target = target_output / "date_medians" / f"date={day}.parquet"
    _atomic_copy_verified(
        Path(str(source_receipt["summary_path"])),
        summary_target,
        str(source_receipt["summary_sha256"]),
    )
    _atomic_copy_verified(
        Path(str(source_receipt["date_median_path"])),
        date_median_target,
        str(source_receipt["date_median_sha256"]),
    )
    imported = dict(source_receipt)
    imported.update(
        {
            "revision": revision,
            "summary_path": str(summary_target),
            "date_median_path": str(date_median_target),
            "reuse": {
                "status": "hash_verified_scientific_contract_match",
                "source_output_root": str(source_output),
                "source_revision": source_revision,
                "source_receipt_path": str(source_receipt_path),
                "source_receipt_sha256": sha256_file(source_receipt_path),
                "unchanged_contract": [
                    "config_hash",
                    "source_universe_sha256",
                    "candidate_policy",
                    "hierarchical_median_estimator",
                    "candidate_retention_policy",
                ],
            },
        }
    )
    if calibration_provenance is not None:
        from algobench.formal_calibration_lineage import scientific_code_identity
        source_science = source_receipt['calibration_lineage']['scientific_code_sha256']
        target_science = scientific_code_identity()['content_sha256']
        if source_science != target_science:
            imported['reuse'].update(source_scientific_code_sha256=source_science,
                target_scientific_code_sha256=target_science,
                compatibility_declaration_sha256=compatibility_declaration['sha256'])
    atomic_write_json(completed_date_receipt_path(target_output, day), imported)
    return imported


def compacted_date_markers(receipt: Mapping[str, object]) -> list[dict[str, object]]:
    """Reconstruct lightweight stock-day records from one committed daily summary."""

    frame = read_committed_parquet(str(receipt["summary_path"]), expected_sha256=receipt['summary_sha256'])
    markers: list[dict[str, object]] = []
    for row in frame.sort_values(["date", "code"]).to_dict(orient="records"):
        raw_metrics = row.get("metrics_json", "{}")
        metrics = json.loads(str(raw_metrics)) if raw_metrics else {}
        summary = {
            key: value
            for key, value in row.items()
            if key
            not in {
                "input_identity",
                "fragment_sha256",
                "fragment_logical_fingerprint",
                "fragment_logical_fingerprint_kind",
                "fragment_bytes",
                "fragment_archive_member",
                "metrics_json",
            }
        }
        markers.append(
            {
                "config_hash": str(receipt["config_hash"]),
                "revision": str(receipt["revision"]),
                "date": pd.Timestamp(row["date"]).date().isoformat(),
                "code": str(row["code"]).zfill(6),
                "input_identity": str(row["input_identity"]),
                "fragment_sha256": str(row["fragment_sha256"]),
                "fragment_logical_fingerprint": str(
                    row.get("fragment_logical_fingerprint", "")
                ),
                "fragment_logical_fingerprint_kind": str(
                    row.get(
                        "fragment_logical_fingerprint_kind",
                        "candidate_rows_v1",
                    )
                ),
                "metrics": metrics,
                "_summary": summary,
            }
        )
    return markers


def input_frames_identity(item: CodeDayInput) -> str:
    digest = hashlib.sha256(b"open5m-native-sequence-input-v2\0")
    digest.update(f"{item.date}|{item.code}\0".encode("utf-8"))
    for name in ("order", "trade", "cancel"):
        frame = getattr(item, name)
        digest.update(name.encode("ascii") + b"\0")
        digest.update("\0".join(str(column) for column in frame.columns).encode("utf-8"))
        digest.update(b"\0")
        digest.update("\0".join(str(dtype) for dtype in frame.dtypes).encode("utf-8"))
        digest.update(b"\0")
        if not frame.empty:
            native = frame.sort_values("seq", kind="stable")
            hashes = pd.util.hash_pandas_object(native, index=False, categorize=True)
            digest.update(hashes.to_numpy(dtype="<u8", copy=False).tobytes())
    from snapshot.replay.inputs import closure_evidence_identity
    closure = closure_evidence_identity(getattr(item, 'channel_closure_evidence', None))
    if closure is not None:
        digest.update(b'channel_closure_evidence\0'+closure.encode('ascii'))
    return digest.hexdigest()


def _empty_stock_day_summary(
    date: str, code: str, config: FullPeriodCalibrationConfig
) -> dict[str, object]:
    row: dict[str, object] = {
        "date": date,
        "code": str(code).zfill(6),
        "candidate_edge_count": 0,
        "sequence_cancel_first_count": 0,
        "sequence_replace_first_count": 0,
    }
    for name in config.scale_names:
        row[f"{name}__median"] = math.nan
        row[f"{name}__positive_count"] = 0
        row[f"{name}__zero_count"] = 0
        row[f"{name}__missing_count"] = 0
    return row


def _write_empty_fragment(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
    ) as handle:
        temporary = Path(handle.name)
    try:
        pq.write_table(
            pa.Table.from_batches([], schema=OPEN5M_KERNEL_CALIBRATION_ARROW_SCHEMA),
            temporary,
            compression="snappy",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _view_numpy(view: object, column: str) -> np.ndarray:
    values = view.array(column)
    if isinstance(values, pa.ChunkedArray):
        values = values.combine_chunks()
    if isinstance(values, pa.Array):
        return values.to_numpy(zero_copy_only=False)
    return np.asarray(values)


def _calibration_text_masks(values, first, second):
    """Keep native string arrays; retain conversion semantics for external values."""
    left, right = values == first, values == second
    if not np.all(left | right):
        text = values.astype(str, copy=False)
        left, right = text == first, text == second
    return left, right


@dataclass(frozen=True)
class _StreamingCalibrationResult:
    summary: Mapping[str, object]
    logical_fingerprint: str
    logical_fingerprint_kind: str
    fragment_path: str | None = None


@dataclass(frozen=True)
class _CalibrationBatchSummary:
    candidate_count: int
    sequence_counts: Mapping[str, int]
    counts: Mapping[str, Mapping[str, int]]
    histograms: Mapping[str, tuple[np.ndarray, np.ndarray]]


class _StreamingCalibrationSummarySink:
    """Compute exact stock-day histograms without retaining candidate rows."""

    _pair_sink_kind = "calibration"
    _publishes_on_finish = True

    def __init__(
        self,
        scratch_root: str | Path,
        *,
        run_id: str,
        date: str,
        code: str,
        config: FullPeriodCalibrationConfig,
        compute_fingerprint: bool = False,
        reduce_workers: int = 1,
        reduce_queue_depth: int | None = None,
    ) -> None:
        del scratch_root, run_id
        self._date = pd.Timestamp(date).date().isoformat()
        self._code = str(code).zfill(6)
        self._config = config
        self._compute_fingerprint = bool(compute_fingerprint)
        if (
            isinstance(reduce_workers, bool)
            or int(reduce_workers) != reduce_workers
            or int(reduce_workers) <= 0
        ):
            raise ValueError("reduce_workers must be a positive integer")
        self._reduce_workers = int(reduce_workers)
        if self._compute_fingerprint and self._reduce_workers != 1:
            raise ValueError(
                "candidate-row fingerprints require ordered single-worker reduction"
            )
        self._reduce_queue_depth = (
            self._reduce_workers * 2
            if reduce_queue_depth is None
            else int(reduce_queue_depth)
        )
        if self._reduce_queue_depth < self._reduce_workers:
            raise ValueError(
                "reduce_queue_depth must be at least reduce_workers"
            )
        self._reduce_executor = (
            ThreadPoolExecutor(
                max_workers=self._reduce_workers,
                thread_name_prefix="calibration-summary",
            )
            if self._reduce_workers > 1
            else None
        )
        self._pending_reductions: deque[Future[_CalibrationBatchSummary]] = deque()
        self._histograms: dict[str, dict[float, int]] = {
            name: {}
            for name in config.scale_names
            if name != "theta_events"
        }
        self._event_histogram = np.zeros(0, dtype=np.int64)
        self._counts = {
            name: {"positive": 0, "zero": 0, "missing": 0}
            for name in config.scale_names
        }
        self._candidate_count = 0
        self._sequence_counts = {"cancel_first": 0, "replace_first": 0}
        self._hasher = hashlib.sha256()
        self._hasher.update(
            f"{OPEN5M_KERNEL_CALIBRATION_SUFFICIENT_SCHEMA_VERSION}\0".encode(
                "utf-8"
            )
        )
        self._begun = False
        self.result: _StreamingCalibrationResult | None = None

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        if self._begun:
            raise RuntimeError("streaming calibration summary sink has already begun")
        del schema
        if str(metadata.get("date", "")) != self._date:
            raise ValueError("calibration summary date does not match stream metadata")
        if str(metadata.get("code", "")).zfill(6) != self._code:
            raise ValueError("calibration summary code does not match stream metadata")
        self._begun = True

    def consume_view(self, view: object) -> None:
        if not self._begun:
            raise RuntimeError("streaming calibration summary sink is not active")
        if self._compute_fingerprint:
            self._hasher.update(
                view.pandas_row_hash_bytes(OPEN5M_KERNEL_CALIBRATION_COLUMNS)
            )
        if self._reduce_executor is None:
            self._merge_batch_summary(self._reduce_view(view))
            return
        self._pending_reductions.append(
            self._reduce_executor.submit(self._reduce_view, view)
        )
        if len(self._pending_reductions) >= self._reduce_queue_depth:
            self._merge_batch_summary(
                self._pending_reductions.popleft().result()
            )

    def _reduce_view(self, view: object) -> _CalibrationBatchSummary:
        sequence = _view_numpy(view, "sequence_mode")
        cancel_first, replace_first = _calibration_text_masks(sequence, "cancel_first", "replace_first")
        if int(np.count_nonzero(cancel_first | replace_first)) != len(sequence):
            raise ValueError("calibration summary contains unsupported sequence values")
        lanes = _view_numpy(view, "price_gate_lane")
        ordinary_lane, special_lane = _calibration_text_masks(lanes, "limit_tick", "special_or_marketable")
        if int(np.count_nonzero(ordinary_lane | special_lane)) != len(lanes):
            raise ValueError("calibration summary contains unsupported price lanes")
        counts: dict[str, dict[str, int]] = {}
        histograms: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for name, (source_column, lane) in self._config.scale_contract.items():
            physical_column = (
                "quantity_distance_fraction"
                if name == "theta_qty"
                else source_column
            )
            values = np.asarray(
                _view_numpy(view, physical_column), dtype=np.float64
            )
            if name == "theta_qty":
                if np.any(np.isfinite(values) & (values < 0.0)):
                    raise ValueError(
                        "quantity_distance_fraction must be non-negative"
                    )
                with np.errstate(invalid="ignore"):
                    values = np.log1p(values)
            if lane == "all_accepted":
                selected = values
            elif lane == "ordinary_limit_only":
                selected = values[ordinary_lane]
            elif lane == "special_or_marketable_only":
                selected = values[special_lane]
            else:
                raise ValueError(f"unsupported calibration lane: {lane}")
            finite = np.isfinite(selected)
            positive = selected[finite & (selected > 0.0)]
            counts[name] = {
                "positive": int(positive.size),
                "zero": int(np.count_nonzero(finite & (selected == 0.0))),
                "missing": int(np.count_nonzero(~finite)),
            }
            if positive.size:
                if name == "theta_events":
                    integers = positive.astype(np.int64, copy=False)
                    if not np.array_equal(
                        positive,
                        integers.astype(np.float64),
                    ):
                        raise ValueError(
                            "abs_delta_event_count must be integer-valued"
                        )
                    dense_counts = np.bincount(integers)
                    unique = np.flatnonzero(dense_counts).astype(
                        np.float64,
                        copy=False,
                    )
                    value_counts = dense_counts[unique.astype(np.int64)]
                else:
                    unique, value_counts = np.unique(
                        positive,
                        return_counts=True,
                    )
                histograms[name] = (unique, value_counts)
        return _CalibrationBatchSummary(
            candidate_count=int(len(sequence)),
            sequence_counts={
                "cancel_first": int(np.count_nonzero(cancel_first)),
                "replace_first": int(np.count_nonzero(replace_first)),
            },
            counts=counts,
            histograms=histograms,
        )

    def _merge_batch_summary(self, batch: _CalibrationBatchSummary) -> None:
        self._candidate_count += batch.candidate_count
        for name, count in batch.sequence_counts.items():
            self._sequence_counts[name] += int(count)
        for name, counter in batch.counts.items():
            for kind, count in counter.items():
                self._counts[name][kind] += int(count)
        for name, (unique, counts) in batch.histograms.items():
            if name == "theta_events":
                positions = unique.astype(np.int64, copy=False)
                if positions.size:
                    required = int(positions[-1]) + 1
                    if required > len(self._event_histogram):
                        self._event_histogram.resize(required, refcheck=False)
                    self._event_histogram[positions] += counts
                continue
            histogram = self._histograms[name]
            for value, count in zip(unique, counts, strict=True):
                key = float(value)
                histogram[key] = histogram.get(key, 0) + int(count)

    def merge_state(self, state: _CalibrationBatchSummary) -> None:
        if not self._begun:
            raise RuntimeError("streaming calibration summary sink is not active")
        self._merge_batch_summary(state)

    def export_state(self) -> _CalibrationBatchSummary:
        if not self._begun:
            raise RuntimeError("streaming calibration summary sink is not active")
        if self._pending_reductions:
            raise RuntimeError("calibration summary has unfinished reductions")
        histograms: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        event_positions = np.flatnonzero(self._event_histogram)
        if event_positions.size:
            histograms["theta_events"] = (
                event_positions.astype(np.float64, copy=False),
                self._event_histogram[event_positions].copy(),
            )
        for name, histogram in self._histograms.items():
            if not histogram:
                continue
            ordered = sorted(histogram.items())
            histograms[name] = (
                np.fromiter(
                    (value for value, _ in ordered),
                    dtype=np.float64,
                    count=len(ordered),
                ),
                np.fromiter(
                    (count for _, count in ordered),
                    dtype=np.int64,
                    count=len(ordered),
                ),
            )
        return _CalibrationBatchSummary(
            candidate_count=self._candidate_count,
            sequence_counts=dict(self._sequence_counts),
            counts={
                name: dict(counter)
                for name, counter in self._counts.items()
            },
            histograms=histograms,
        )

    def finish(self, *, stats: object) -> object:
        del stats
        if not self._begun:
            raise RuntimeError("streaming calibration summary sink is not active")
        while self._pending_reductions:
            self._merge_batch_summary(
                self._pending_reductions.popleft().result()
            )
        if self._reduce_executor is not None:
            self._reduce_executor.shutdown(wait=True, cancel_futures=False)
            self._reduce_executor = None
        summary: dict[str, object] = {
            "date": self._date,
            "code": self._code,
            "candidate_edge_count": self._candidate_count,
            "sequence_cancel_first_count": self._sequence_counts["cancel_first"],
            "sequence_replace_first_count": self._sequence_counts["replace_first"],
        }
        for name in self._config.scale_names:
            counter = self._counts[name]
            positive_count = int(counter["positive"])
            median = self._positive_median(name, positive_count)
            summary[f"{name}__median"] = median
            summary[f"{name}__positive_count"] = positive_count
            summary[f"{name}__zero_count"] = int(counter["zero"])
            summary[f"{name}__missing_count"] = int(counter["missing"])
        logical_fingerprint = (
            self._hasher.hexdigest()
            if self._compute_fingerprint
            else self._sufficient_fingerprint(summary)
        )
        self.result = _StreamingCalibrationResult(
            summary=summary,
            logical_fingerprint=logical_fingerprint,
            logical_fingerprint_kind=(
                "candidate_rows_v1"
                if self._compute_fingerprint
                else "sufficient_histograms_v1"
            ),
        )
        return self.result

    def abort(self, exc: BaseException) -> None:
        del exc
        for future in self._pending_reductions:
            future.cancel()
        self._pending_reductions.clear()
        if self._reduce_executor is not None:
            self._reduce_executor.shutdown(wait=True, cancel_futures=True)
            self._reduce_executor = None
        self._histograms.clear()
        self._event_histogram = np.zeros(0, dtype=np.int64)
        self.result = None

    def retained_bytes(self) -> int:
        mapping_bytes = sum(
            len(histogram) * 32 for histogram in self._histograms.values()
        )
        return int(self._event_histogram.nbytes + mapping_bytes)

    def _positive_median(self, name: str, positive_count: int) -> float:
        if positive_count <= 0:
            return math.nan
        lower_rank = (positive_count - 1) // 2
        upper_rank = positive_count // 2
        if name == "theta_events":
            cumulative = np.cumsum(self._event_histogram, dtype=np.int64)
            lower = float(np.searchsorted(cumulative, lower_rank + 1))
            upper = float(np.searchsorted(cumulative, upper_rank + 1))
            return (lower + upper) / 2.0
        histogram = self._histograms[name]
        cumulative = 0
        lower: float | None = None
        for value in sorted(histogram):
            cumulative += histogram[value]
            if lower is None and cumulative > lower_rank:
                lower = value
            if cumulative > upper_rank:
                assert lower is not None
                return (lower + value) / 2.0
        raise RuntimeError(f"{name} histogram does not contain its positive count")

    def _sufficient_fingerprint(self, summary: Mapping[str, object]) -> str:
        digest = hashlib.sha256()
        digest.update(b"open5m-kernel-calibration-sufficient-fingerprint-v1\0")
        digest.update(f"{self._date}|{self._code}\0".encode("ascii"))
        for key in (
            "candidate_edge_count",
            "sequence_cancel_first_count",
            "sequence_replace_first_count",
        ):
            digest.update(struct.pack("<Q", int(summary[key])))
        for name in self._config.scale_names:
            digest.update(name.encode("ascii") + b"\0")
            for suffix in ("positive_count", "zero_count", "missing_count"):
                digest.update(struct.pack("<Q", int(summary[f"{name}__{suffix}"])))
            if name == "theta_events":
                positions = np.flatnonzero(self._event_histogram)
                for position in positions:
                    digest.update(
                        struct.pack(
                            "<dQ",
                            float(position),
                            int(self._event_histogram[position]),
                        )
                    )
            else:
                for value, count in sorted(self._histograms[name].items()):
                    digest.update(struct.pack("<dQ", value, count))
        return digest.hexdigest()


class _ArchivedStreamingCalibrationSink:
    """Retain an audit fragment while reducing its exact summary in one pass."""

    _pair_sink_kind = "calibration"
    _publishes_on_finish = True

    def __init__(self, fragment_sink: object, summary_sink: object) -> None:
        self._fragment_sink = fragment_sink
        self._summary_sink = summary_sink
        self.result: _StreamingCalibrationResult | None = None

    def set_telemetry_enabled(self, enabled: bool) -> None:
        for sink in (self._fragment_sink, self._summary_sink):
            setter = getattr(sink, "set_telemetry_enabled", None)
            if callable(setter):
                setter(enabled)

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        self._fragment_sink.begin(schema=schema, metadata=metadata)
        try:
            self._summary_sink.begin(schema=schema, metadata=metadata)
        except BaseException as exc:
            self._fragment_sink.abort(exc)
            raise

    def consume_view(self, view: object) -> None:
        self._fragment_sink.consume_view(view)
        self._summary_sink.consume_view(view)

    def finish(self, *, stats: object) -> object:
        fragment = self._fragment_sink.finish(stats=stats)
        try:
            summary = self._summary_sink.finish(stats=stats)
        except BaseException as exc:
            self._fragment_sink.abort(exc)
            raise
        self.result = _StreamingCalibrationResult(
            summary=dict(summary.summary),
            logical_fingerprint=str(fragment.logical_fingerprint),
            logical_fingerprint_kind="candidate_rows_v1",
            fragment_path=str(fragment.path),
        )
        return self.result

    def abort(self, exc: BaseException) -> None:
        self._fragment_sink.abort(exc)
        self._summary_sink.abort(exc)
        self.result = None

    def retained_bytes(self) -> int:
        retained = 0
        for sink in (self._fragment_sink, self._summary_sink):
            measure = getattr(sink, "retained_bytes", None)
            if callable(measure):
                retained += max(0, int(measure()))
        return retained


@dataclass(frozen=True)
class _ParallelCalibrationContext:
    events: CanonicalEventBlock
    event_prestate: pd.DataFrame
    lifecycle: pd.DataFrame
    config: FullPeriodCalibrationConfig
    window: object
    date: str
    code: str
    cpu_slot_root: str | None = None
    replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS


_PARALLEL_CALIBRATION_CONTEXT: _ParallelCalibrationContext | None = None


def _run_parallel_calibration_shard(
    shard_index: int,
    shard_count: int,
) -> tuple[_CalibrationBatchSummary, Mapping[str, float]]:
    context = _PARALLEL_CALIBRATION_CONTEXT
    if context is None:
        raise RuntimeError("parallel calibration context is not initialized")
    from algobench.formal_parallel_structural_pairs import structural_cpu_slot
    with structural_cpu_slot(context.cpu_slot_root, capacity=16):
        return _run_calibration_candidate_shard(context, shard_index, shard_count)


def _run_calibration_candidate_shard(context, shard_index, shard_count):
    sink = _StreamingCalibrationSummarySink(
        ".",
        run_id="parallel_calibration_shard",
        date=context.date,
        code=context.code,
        config=context.config,
    )
    artifacts = build_shared_artifacts(
        context.events,
        replay_options=context.replay_options,
        pair_candidate_window_seconds=3.11,
        pair_candidate_window_events=None,
        quantity_gate_fraction=context.config.quantity_gate_fraction,
        limit_price_gate_ticks=None,
        pair_candidate_sinks=(sink,),
        pair_execution_plan=PAIR_EXECUTION,
        pair_scoring_mode="stream",
        required_artifacts={Artifact.PAIRS},
        window_spec=context.window,
        retain_market_impacts_dataframe=False,
        compute_pair_logical_fingerprint=False,
        collect_pair_replacement_order_ids=False,
        full_pair_enumeration_audit=False,
        pair_cancel_shard_index=shard_index,
        pair_cancel_shard_count=shard_count,
        pair_cancel_shard_mode="interleaved",
        event_prestate_projected_columns=PAIR_CANDIDATE_PRESTATE_COLUMNS,
        event_prestate_emitted_legs=PAIR_CANDIDATE_PRESTATE_LEGS,
        prepared_event_prestate=context.event_prestate,
        prepared_pair_lifecycle=context.lifecycle,
        build_pair_stock_context_on_return=False,
        pair_lifecycle_projection=True,
        pair_direct_preparation=True,
        pair_candidate_projected_columns=CALIBRATION_SUMMARY_STREAM_COLUMNS,
    )
    if sink.result is None:
        raise RuntimeError("parallel calibration shard did not finish")
    return sink.export_state(), dict(artifacts.phase_seconds)


@lru_cache(maxsize=8)
def _load_calibration_config_cached(path: str) -> FullPeriodCalibrationConfig:
    return load_full_period_calibration_config(path)


@lru_cache(maxsize=8)
def _load_source_gap_registry_cached(path, sha256):
    from algobench.formal_calibration_source_gaps import load_source_gap_registry
    return load_source_gap_registry(path, sha256)


@lru_cache(maxsize=1)
def _load_open5m_window_cached() -> object:
    return load_formal_evaluation_specs(OPEN5M_EVALUATION_CONFIG).factor_windows[
        "open5m_v1"
    ]


def kernel_pair_execution(build_manifest):
    if build_manifest is None:
        return nullcontext()
    from algobench.formal_pair_native import PairNativeExecution, pair_native_execution
    return pair_native_execution(PairNativeExecution(
        enabled=True, fused_stock=True, build_manifest=str(build_manifest), threads=1,
        maximum_workspace_bytes=256 * 1024**2, maximum_state_bytes=512 * 1024**2,
        root_state_bytes=128 * 1024**2, partition_state_bytes=64 * 1024**2,
        finalization_state_bytes=128 * 1024**2))


@dataclass
class CalibrationStockDayConsumer:
    config_path: str
    output_root: str
    scratch_root: str
    run_id: str
    revision: str
    candidate_retention_policy: str = CANDIDATE_RETENTION_ALL
    audit_dates: tuple[str, ...] = ()
    large_stock_shards: int = 1
    cpu_slot_root: str | None = None
    replay_version: str = DEFAULT_REPLAY_OPTIONS.version
    source_gap_registry_path: str | None = None
    source_gap_registry_sha256: str | None = None
    pair_native_build: str | None = None

    def __post_init__(self):
        if self.large_stock_shards not in (1, 4, 8, 16) or (self.large_stock_shards > 1 and self.cpu_slot_root is None):
            raise ValueError('大股票分片必须提供共享CPU名额及4/8/16进程预算')

    def __call__(self, item: CodeDayInput) -> ConsumerOutput:
        from algobench.formal_parallel_structural_pairs import structural_cpu_slot
        with structural_cpu_slot(self.cpu_slot_root, capacity=16):
            try:
                return self._consume_with_pair_backend(item)
            except ValueError as exc:
                from algobench.formal_calibration_source_gaps import registered_source_candidate
                registry = self._source_gap_registry()
                if not registered_source_candidate(registry, item.date, item.code):
                    raise
                return self._record_source_gap(item, exc, registry)

    def _consume_with_pair_backend(self, item):
        if self.pair_native_build is None:
            return self._consume(item)
        from algobench.formal_pair_native_stock import NativeTickProjectionUnavailable
        started, cpu = time.perf_counter(), time.process_time()
        try:
            with kernel_pair_execution(self.pair_native_build):
                return self._consume(item)
        except NativeTickProjectionUnavailable:
            # The reference validates prices on the actually visited candidate rows.
            fallback = dict(reason="stock_tick_projection_unavailable",
                            wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu)
        return replace(self, pair_native_build=None)._consume(item, native_tick_fallback=fallback)

    def _source_gap_registry(self):
        if self.source_gap_registry_path is None:
            return None
        return _load_source_gap_registry_cached(self.source_gap_registry_path, self.source_gap_registry_sha256)

    def _record_source_gap(self, item, error, registry):
        from algobench.formal_calibration_source_gaps import match_source_gap
        from algobench.formal_calibration_lineage import scientific_code_identity
        from snapshot.replay.szse import replay_source_identity
        config = _load_calibration_config_cached(self.config_path)
        if config.provenance is None:
            raise error
        block = build_calibration_event_block(item.order, item.trade, item.cancel,
            date=str(item.date), code=str(item.code), include_preopen_context=True)
        source_identity = replay_source_identity(block.frame)
        gap = match_source_gap(registry, date=item.date, code=item.code,
            source_identity=source_identity, rejection_reason=str(error))
        if gap is None:
            raise error
        summary = _empty_stock_day_summary(str(item.date), str(item.code), config)
        fragment = (Path(self.scratch_root).resolve()/self.run_id/f'date={item.date}'
                    /f'code={item.code}'/'open5m_kernel_calibration_candidates.parquet')
        summary_path = Path(self.output_root).resolve()/'stock_day_medians'/f'date={item.date}'/f'{item.code}.parquet'
        _write_empty_fragment(fragment)
        write_stock_day_median_atomic(summary, summary_path)
        metrics = dict(stock_day_status='data_source_gap_unavailable', candidate_edge_count=0,
            source_gap=gap, calibration_lineage=dict(status='data_source_gap', source_gap=gap,
                scientific_code_sha256=scientific_code_identity()['content_sha256'],
                feature_scope_identity=config.provenance['feature_scope_identity']))
        marker = build_completion_marker(date=item.date, code=item.code, config_hash=config.config_hash,
            revision=self.revision, input_identity=input_frames_identity(item), fragment_path=fragment,
            summary_path=summary_path, metrics=metrics, logical_fingerprint=hashlib.sha256(b'').hexdigest(),
            logical_fingerprint_kind='sufficient_histograms_v1', summary_row=summary,
            candidate_columns=OPEN5M_KERNEL_CALIBRATION_ARROW_SCHEMA.names)
        marker_path = completion_marker_path(self.output_root, item.date, item.code)
        atomic_write_json(marker_path, marker)
        return ConsumerOutput(artifact_paths=(str(marker_path), str(fragment), str(summary_path)), payload=metrics)

    def _consume(self, item: CodeDayInput, *, native_tick_fallback=None) -> ConsumerOutput:
        kernel_startup = _wait_calibration_kernels()
        config = _load_calibration_config_cached(self.config_path)
        corrected = config.provenance is not None
        replay_options = ReplayOptions(self.replay_version, True)
        if corrected and self.candidate_retention_policy != CANDIDATE_RETENTION_NONE:
            raise ValueError("corrected calibration retains sufficient statistics only")
        identity_started_wall = time.perf_counter()
        identity_started_cpu = time.process_time()
        input_identity = input_frames_identity(item)
        identity_wall = time.perf_counter() - identity_started_wall
        identity_cpu = time.process_time() - identity_started_cpu
        expected = {
            "config_hash": config.config_hash,
            "revision": self.revision,
            "date": str(item.date),
            "code": str(item.code).zfill(6),
            "input_identity": input_identity,
        }
        marker_path = completion_marker_path(self.output_root, item.date, item.code)
        resumed = load_resumable_completion(marker_path, expected)
        if resumed is not None:
            return ConsumerOutput(
                artifact_paths=(
                    str(marker_path),
                    str(resumed["fragment_path"]),
                    str(resumed["summary_path"]),
                ),
                payload={"resumed": True, **dict(resumed.get("metrics", {}))},
            )

        planned_fragment = (
            Path(self.scratch_root).expanduser().resolve()
            / self.run_id
            / f"date={item.date}"
            / f"code={str(item.code).zfill(6)}"
            / "open5m_kernel_calibration_candidates.parquet"
        )
        # A visible fragment without its completion marker is not committed.
        # Remove only this exact stock-day artifact so a killed attempt can resume.
        planned_fragment.unlink(missing_ok=True)
        stage_wall: dict[str, float] = {"input_identity": identity_wall,
            "kernel_startup": kernel_startup['wall_seconds']}
        stage_cpu: dict[str, float] = {"input_identity": identity_cpu,
            "kernel_startup": kernel_startup['cpu_seconds']}
        if native_tick_fallback is not None:
            stage_wall["native_tick_retry"] = native_tick_fallback["wall_seconds"]
            stage_cpu["native_tick_retry"] = native_tick_fallback["cpu_seconds"]
        wall = time.perf_counter()
        cpu = time.process_time()
        events = build_calibration_event_block(
            item.order,
            item.trade,
            item.cancel,
            date=str(item.date),
            code=str(item.code),
            include_preopen_context=corrected,
        )
        from snapshot.replay.inputs import replay_plan_for_input
        replay_plan = replay_plan_for_input(events, item, replay_options=replay_options) if corrected else None
        stage_wall["normalization"] = time.perf_counter() - wall
        stage_cpu["normalization"] = time.process_time() - cpu

        retain_candidates = (
            self.candidate_retention_policy == CANDIDATE_RETENTION_ALL
            or str(item.date) in self.audit_dates
        )
        large_stock = len(events.frame) >= LARGE_STOCK_EVENT_THRESHOLD
        use_process_shards = (
            large_stock and not self.pair_native_build and not retain_candidates and os.name == "posix"
            and (not corrected or self.large_stock_shards > 1)
        )
        process_shards = self.large_stock_shards if corrected else LARGE_STOCK_PROCESS_SHARDS
        candidate_batch_workers = (
            LARGE_STOCK_CANDIDATE_BATCH_WORKERS
            if large_stock and not use_process_shards and not corrected
            else 1
        )
        calibration_reduce_workers = (
            LARGE_STOCK_CALIBRATION_REDUCE_WORKERS
            if large_stock and not use_process_shards and not corrected
            else 1
        )
        if retain_candidates:
            fragment_sink = make_open5m_kernel_calibration_sink(
                self.scratch_root,
                run_id=self.run_id,
                date=str(item.date),
                code=str(item.code),
                candidate_window_nanoseconds=config.pair_candidate_window_nanoseconds,
                evidence_start=config.evidence_window[0],
                evidence_end_exclusive=config.evidence_window[1],
                artifact_metadata={
                    "config_hash": config.config_hash,
                    "revision": self.revision,
                    "input_identity": input_identity,
                },
            )
            summary_sink = _StreamingCalibrationSummarySink(
                self.scratch_root,
                run_id=self.run_id,
                date=str(item.date),
                code=str(item.code),
                config=config,
                compute_fingerprint=False,
                reduce_workers=calibration_reduce_workers,
            )
            downstream_sink = _ArchivedStreamingCalibrationSink(
                fragment_sink, summary_sink
            )
        else:
            downstream_sink = _StreamingCalibrationSummarySink(
                self.scratch_root,
                run_id=self.run_id,
                date=str(item.date),
                code=str(item.code),
                config=config,
                reduce_workers=calibration_reduce_workers,
            )
        sink = _TimedCalibrationSink(downstream_sink)
        window = _load_open5m_window_cached()
        wall = time.perf_counter()
        cpu = time.process_time()
        artifact = None
        observed_frame = None
        phase_seconds: Mapping[str, float] = {}
        child_cpu_seconds = 0.0
        try:
            if use_process_shards:
                prepared = build_shared_artifacts(
                    events,
                    replay_options=replay_options,
                    replay_plan=replay_plan,
                    required_artifacts={Artifact.LIFECYCLE},
                    window_spec=window,
                    event_prestate_projected_columns=(
                        PAIR_CANDIDATE_PRESTATE_COLUMNS
                    ),
                    event_prestate_emitted_legs=PAIR_CANDIDATE_PRESTATE_LEGS,
                    build_pair_stock_context_on_return=False,
                    pair_lifecycle_projection=True,
                    pair_direct_preparation=True,
                )
                observed_frame = prepared.event_prestate
                global _PARALLEL_CALIBRATION_CONTEXT
                _PARALLEL_CALIBRATION_CONTEXT = _ParallelCalibrationContext(
                    events=events,
                    event_prestate=prepared.event_prestate,
                    lifecycle=prepared.lifecycle,
                    config=config,
                    window=window,
                    date=str(item.date),
                    code=str(item.code),
                    cpu_slot_root=self.cpu_slot_root,
                    replay_options=replay_options,
                )
                sink.begin(
                    schema=pa.schema([]),
                    metadata={"date": str(item.date), "code": str(item.code)},
                )
                try:
                    import resource
                    from algobench.formal_parallel_structural_pairs import (
                        suspended_structural_cpu_slot, _initialize_structural_shard,
                    )
                    before_children = resource.getrusage(resource.RUSAGE_CHILDREN)
                    process_context = multiprocessing.get_context("fork")
                    with suspended_structural_cpu_slot(), ProcessPoolExecutor(
                        max_workers=process_shards,
                        mp_context=process_context,
                        initializer=_initialize_structural_shard,
                    ) as executor:
                        futures = [
                            executor.submit(
                                _run_parallel_calibration_shard,
                                shard_index,
                                process_shards,
                            )
                            for shard_index in range(process_shards)
                        ]
                        shard_results = [future.result() for future in futures]
                    after_children = resource.getrusage(resource.RUSAGE_CHILDREN)
                    child_cpu_seconds = (after_children.ru_utime + after_children.ru_stime
                        - before_children.ru_utime - before_children.ru_stime)
                    for state, _ in shard_results:
                        downstream_sink.merge_state(state)
                    artifact = sink.finish(stats=object())
                    phase_seconds = {
                        name: float(prepared.phase_seconds.get(name, 0.0))
                        + max(
                            float(phases.get(name, 0.0))
                            for _, phases in shard_results
                        )
                        for name in set(prepared.phase_seconds).union(
                            key
                            for _, phases in shard_results
                            for key in phases
                        )
                    }
                except BaseException as exc:
                    sink.abort(exc)
                    raise
                finally:
                    _PARALLEL_CALIBRATION_CONTEXT = None
            else:
                artifacts = build_shared_artifacts(
                    events,
                    replay_options=replay_options,
                    replay_plan=replay_plan,
                    pair_candidate_window_seconds=3.11,
                    pair_candidate_window_events=None,
                    quantity_gate_fraction=config.quantity_gate_fraction,
                    limit_price_gate_ticks=None,
                    pair_candidate_sinks=(downstream_sink if self.pair_native_build else sink,),
                    pair_execution_plan=PAIR_EXECUTION,
                    pair_scoring_mode="stream",
                    required_artifacts={Artifact.PAIRS},
                    window_spec=window,
                    retain_market_impacts_dataframe=False,
                    compute_pair_logical_fingerprint=False,
                    collect_pair_replacement_order_ids=False,
                    full_pair_enumeration_audit=False,
                    pair_candidate_batch_workers=candidate_batch_workers,
                    pair_candidate_batch_queue_depth=candidate_batch_workers,
                    event_prestate_projected_columns=PAIR_CANDIDATE_PRESTATE_COLUMNS,
                    event_prestate_emitted_legs=PAIR_CANDIDATE_PRESTATE_LEGS,
                    build_pair_stock_context_on_return=False,
                    pair_lifecycle_projection=True,
                    pair_direct_preparation=True,
                    pair_candidate_projected_columns=(
                        None
                        if retain_candidates
                        else CALIBRATION_SUMMARY_STREAM_COLUMNS
                    ),
                )
                artifact = sink.result
                observed_frame = artifacts.event_prestate
                phase_seconds = artifacts.phase_seconds
        except NoEvidenceOrders:
            artifact = None
        total_candidate_wall = time.perf_counter() - wall
        total_candidate_cpu = time.process_time() - cpu + child_cpu_seconds

        if artifact is None:
            fragment_path = planned_fragment
            wall = time.perf_counter()
            cpu = time.process_time()
            _write_empty_fragment(fragment_path)
            fragment_write_wall = time.perf_counter() - wall
            fragment_write_cpu = time.process_time() - cpu
            summary = _empty_stock_day_summary(str(item.date), str(item.code), config)
        elif isinstance(artifact, _StreamingCalibrationResult):
            if artifact.fragment_path is None:
                fragment_path = planned_fragment
                wall = time.perf_counter()
                cpu = time.process_time()
                _write_empty_fragment(fragment_path)
                fragment_write_wall = (
                    sink.wall_seconds + time.perf_counter() - wall
                )
                fragment_write_cpu = (
                    sink.cpu_seconds + time.process_time() - cpu
                )
            else:
                fragment_path = Path(artifact.fragment_path).resolve()
                fragment_write_wall = sink.wall_seconds
                fragment_write_cpu = sink.cpu_seconds
            summary = dict(artifact.summary)
        else:
            fragment_path = Path(str(artifact.path)).resolve()
            fragment_write_wall = sink.wall_seconds
            fragment_write_cpu = sink.cpu_seconds
            frame = pd.read_parquet(fragment_path)
            summary = (
                summarize_open5m_calibration_stock_day(frame, config=config)
                if not frame.empty
                else _empty_stock_day_summary(str(item.date), str(item.code), config)
            )
        stage_wall["fragment_write"] = fragment_write_wall
        stage_cpu["fragment_write"] = fragment_write_cpu
        stage_wall["candidate_build"] = max(0.0, total_candidate_wall - fragment_write_wall)
        stage_cpu["candidate_build"] = max(0.0, total_candidate_cpu - fragment_write_cpu)

        summary_path = (
            Path(self.output_root).expanduser().resolve()
            / "stock_day_medians"
            / f"date={item.date}"
            / f"code={str(item.code).zfill(6)}.parquet"
        )
        wall = time.perf_counter()
        cpu = time.process_time()
        write_stock_day_median_atomic(summary, summary_path)
        stage_wall["stock_day_reduce"] = time.perf_counter() - wall
        stage_cpu["stock_day_reduce"] = time.process_time() - cpu
        metrics = {
            "stage_wall_seconds": stage_wall,
            "stage_cpu_seconds": stage_cpu,
            "engine_phase_wall_seconds": dict(phase_seconds),
            "raw_event_count": int(len(events.frame)),
            "candidate_edge_count": int(summary["candidate_edge_count"]),
            "output_bytes": int(fragment_path.stat().st_size + summary_path.stat().st_size),
            "peak_rss_bytes": int(process_peak_rss_bytes()),
            "compute_process_shards": process_shards if use_process_shards else 1,
            "child_cpu_seconds": child_cpu_seconds,
        }
        if native_tick_fallback is not None:
            metrics["native_tick_fallback"] = native_tick_fallback
        if corrected:
            from algobench.formal_calibration_lineage import observed_replay_lineage, scientific_code_identity
            if observed_frame is None:
                lineage = dict(status="no_evidence", scientific_code_sha256=scientific_code_identity()["content_sha256"])
            else:
                lineage = dict(status="observed", **observed_replay_lineage(observed_frame, replay_options=replay_options))
            metrics["calibration_lineage"] = {**lineage, "feature_scope_identity": config.provenance["feature_scope_identity"],
                "closure_diagnostics": dict(observed_frame.attrs.get('szse_closure_diagnostics', {})) if observed_frame is not None else {}}
            metrics.update(context_event_count=len(events.context_positions), evidence_event_count=len(events.evidence_positions))
            truncation = lineage.get('cutoff_truncation_diagnostics', {})
            if truncation.get('blocks'):
                metrics['cutoff_truncation_diagnostics'] = truncation
            from algobench.formal_calibration_source_gaps import registered_source_candidate
            if registered_source_candidate(self._source_gap_registry(), item.date, item.code):
                metrics['registered_source_gap_strict_validation'] = dict(status='passed',
                    source_identity=replay_plan.source_identity if replay_plan is not None else None)
        marker = build_completion_marker(
            date=str(item.date),
            code=str(item.code),
            config_hash=config.config_hash,
            revision=self.revision,
            input_identity=input_identity,
            fragment_path=fragment_path,
            summary_path=summary_path,
            metrics=metrics,
            logical_fingerprint=(
                str(getattr(artifact, "logical_fingerprint", ""))
                if artifact is not None
                else hashlib.sha256(b"").hexdigest()
            ),
            logical_fingerprint_kind=(
                str(
                    getattr(
                        artifact,
                        "logical_fingerprint_kind",
                        "candidate_rows_v1",
                    )
                )
                if artifact is not None
                else "sufficient_histograms_v1"
            ),
            summary_row=summary,
            candidate_columns=OPEN5M_KERNEL_CALIBRATION_ARROW_SCHEMA.names,
        )
        atomic_write_json(marker_path, marker)
        return ConsumerOutput(
            artifact_paths=(str(marker_path), str(fragment_path), str(summary_path)),
            payload={"resumed": False, **metrics},
        )


class _TimedCalibrationSink:
    """Measure persistence cost while preserving the calibration sink contract."""

    _pair_sink_kind = "calibration"
    _publishes_on_finish = True

    def __init__(self, downstream: object) -> None:
        self._downstream = downstream
        self.wall_seconds = 0.0
        self.cpu_seconds = 0.0

    def set_telemetry_enabled(self, enabled: bool) -> None:
        setter = getattr(self._downstream, "set_telemetry_enabled", None)
        if callable(setter):
            setter(enabled)

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        self._downstream.begin(schema=schema, metadata=metadata)

    def consume_view(self, view: object) -> None:
        wall = time.perf_counter()
        cpu = time.process_time()
        self._downstream.consume_view(view)
        self.wall_seconds += time.perf_counter() - wall
        self.cpu_seconds += time.process_time() - cpu

    def finish(self, *, stats: object) -> object:
        wall = time.perf_counter()
        cpu = time.process_time()
        try:
            return self._downstream.finish(stats=stats)
        finally:
            self.wall_seconds += time.perf_counter() - wall
            self.cpu_seconds += time.process_time() - cpu

    def abort(self, exc: BaseException) -> None:
        self._downstream.abort(exc)

    def retained_bytes(self) -> int:
        retained = getattr(self._downstream, "retained_bytes", None)
        return max(0, int(retained())) if callable(retained) else 0

    def telemetry_phase_seconds(self) -> Mapping[str, float]:
        phases = getattr(self._downstream, "telemetry_phase_seconds", None)
        return phases() if callable(phases) else {}

    @property
    def result(self) -> object | None:
        return getattr(self._downstream, "result", None)


def _sum_stage(markers: Sequence[Mapping[str, object]], key: str) -> dict[str, float]:
    totals: dict[str, float] = {}
    for marker in markers:
        metrics = marker.get("metrics", {})
        stages = metrics.get(key, {}) if isinstance(metrics, dict) else {}
        if isinstance(stages, dict):
            for name, value in stages.items():
                totals[str(name)] = totals.get(str(name), 0.0) + float(value)
    return totals


def build_progress_payload(
    *,
    selected_dates: Sequence[str],
    completed_dates: Sequence[str],
    markers: Sequence[Mapping[str, object]],
    doris_telemetry: Sequence[Mapping[str, object]],
    date_reduce_wall_seconds: float,
    date_reduce_cpu_seconds: float,
) -> dict[str, object]:
    wall = _sum_stage(markers, "stage_wall_seconds")
    cpu = _sum_stage(markers, "stage_cpu_seconds")
    wall["doris_read"] = sum(float(item.get("elapsed_seconds", 0.0)) for item in doris_telemetry)
    wall["date_reduce"] = float(date_reduce_wall_seconds)
    cpu["date_reduce"] = float(date_reduce_cpu_seconds)
    metrics = [
        marker.get("metrics", {}) for marker in markers
        if isinstance(marker.get("metrics", {}), dict)
    ]
    workload = {
        "stock_day_count": len(markers),
        "raw_event_count": sum(int(item.get("raw_event_count", 0)) for item in metrics),
        "candidate_edge_count": sum(int(item.get("candidate_edge_count", 0)) for item in metrics),
        "output_bytes": sum(int(item.get("output_bytes", 0)) for item in metrics),
        "peak_rss_bytes": max((int(item.get("peak_rss_bytes", 0)) for item in metrics), default=0),
    }
    fallback_stock_days = [f"{marker['date']}/{marker['code']}" for marker in markers
                           if marker.get("metrics", {}).get("native_tick_fallback")]
    if fallback_stock_days:
        workload["native_tick_fallback_stock_days"] = sorted(fallback_stock_days)
    return {
        "schema_version": "open5m-kernel-calibration-progress-v1",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "selected_date_count": len(selected_dates),
        "completed_date_count": len(set(completed_dates)),
        "completed_dates": sorted(set(completed_dates)),
        "stage_wall_seconds": wall,
        "stage_cpu_seconds": cpu,
        "workload": workload,
    }


def _read_markers_for_date(output_root: Path, day: str) -> list[dict[str, object]]:
    result = []
    for path in sorted((output_root / "completed" / f"date={day}").glob("code=*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            result.append(payload)
    return result


def reduce_date_atomic(output_root: Path, day: str) -> Path:
    frames = [
        pd.read_parquet(path)
        for path in sorted(
            (output_root / "stock_day_medians" / f"date={day}").glob("code=*.parquet")
        )
    ]
    if not frames:
        raise ValueError(f"date reduction has no stock-day summaries: {day}")
    source = pd.concat(frames, ignore_index=True)
    row: dict[str, object] = {"date": day, "stock_day_count": len(source)}
    for name in REGISTERED_SCALE_DEFAULTS:
        values = pd.to_numeric(source[f"{name}__median"], errors="coerce").to_numpy(float)
        positive = np.isfinite(values) & (values > 0.0)
        row[f"{name}__median"] = float(np.median(values[positive])) if positive.any() else math.nan
        row[f"{name}__defined_stock_day_count"] = int(positive.sum())
    return write_stock_day_median_atomic(
        row, output_root / "date_medians" / f"date={day}.parquet"
    )


def commit_no_data_stock_days(
    consumer: CalibrationStockDayConsumer,
    *,
    day: str,
    expected_codes: Sequence[str],
    records: Sequence[object],
) -> tuple[str, ...]:
    """Commit explicit source-universe members with no rows in all L2 tables."""

    status_by_code = {
        str(getattr(record, "code", "")).zfill(6): str(
            getattr(record, "status", "")
        )
        for record in records
        if str(getattr(record, "consumer", ""))
        == "open5m_kernel_calibration"
    }
    committed: list[str] = []
    for code in expected_codes:
        stock = str(code).zfill(6)
        if status_by_code.get(stock) != "skipped_no_data":
            continue
        consumer(
            CodeDayInput(
                date=day,
                code=stock,
                order=pd.DataFrame(columns=REQUIRED_COLUMNS_BY_TABLE["order"]),
                trade=pd.DataFrame(columns=REQUIRED_COLUMNS_BY_TABLE["trade"]),
                cancel=pd.DataFrame(columns=REQUIRED_COLUMNS_BY_TABLE["cancel"]),
            )
        )
        committed.append(stock)
    return tuple(committed)


def _current_revision(explicit: str | None) -> str:
    if explicit:
        value = explicit.strip().lower()
    else:
        value = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True
        ).strip().lower()
    if len(value) != 40 or any(character not in "0123456789abcdef" for character in value):
        raise ValueError("revision must be a full 40-character git commit")
    return value


def _atomic_write_parquet(frame: pd.DataFrame, path: Path, *, with_identity=False) -> int | tuple[int, str]:
    publication = _object_publication_for(path)
    if publication is None:
        path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent if publication is None else None,
        prefix=f".{path.name}.", suffix=".tmp", delete=False
    ) as handle:
        temporary = Path(handle.name)
    try:
        frame.to_parquet(temporary, index=False)
        size = temporary.stat().st_size
        if publication is None:
            os.replace(temporary, path)
            digest = sha256_file(path) if with_identity else None
        else:
            digest = _publish_object_file(temporary, path, object_publication=publication, prepare_parent=False)
    finally:
        temporary.unlink(missing_ok=True)
    return (size, digest) if with_identity else size


def _date_median_frame(source: pd.DataFrame, day: str) -> pd.DataFrame:
    row: dict[str, object] = {"date": day, "stock_day_count": len(source)}
    for name in REGISTERED_SCALE_DEFAULTS:
        values = pd.to_numeric(source[f"{name}__median"], errors="coerce").to_numpy(float)
        positive = np.isfinite(values) & (values > 0.0)
        row[f"{name}__median"] = (
            float(np.median(values[positive])) if positive.any() else math.nan
        )
        row[f"{name}__defined_stock_day_count"] = int(positive.sum())
    return pd.DataFrame([row])


def _publish_large_file(source: Path, target: Path) -> None:
    publication = _object_publication_for(target)
    if publication is not None:
        _publish_object_file(source, target, object_publication=publication, prepare_parent=False)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as reader, target.open("wb") as writer:
        shutil.copyfileobj(reader, writer, length=8 * 1024 * 1024)
        writer.flush()
        os.fsync(writer.fileno())
    if target.stat().st_size != source.stat().st_size:
        raise IOError(f"published file size mismatch: {target}")


def append_calibration_query_telemetry(item, *, output_root: Path, hot_root: Path):
    root = hot_root if _object_publication_for(output_root) is not None else output_root
    return append_query_telemetry(item, output_root=root)


def run_calibration_scheduler(
    scheduler, plans, *, output_root: Path, hot_root: Path, on_day_complete
):
    """Retain date receipts, failures and final stock timings through native object IO."""
    if _object_publication_for(output_root) is None:
        return scheduler.run(
            plans,
            manifest_path=output_root / "scheduler_manifest.jsonl",
            progress_path=output_root / "scheduler_progress.jsonl",
            progress_hot_path=hot_root / "scheduler" / "scheduler_progress.jsonl",
            progress_checkpoint_interval_seconds=300.0,
            on_day_complete=on_day_complete,
        )

    spool = hot_root / "scheduler"
    spool.mkdir(parents=True, exist_ok=True)
    manifest = spool / "scheduler_manifest.jsonl"
    failures = spool / "scheduler_manifest.failures.jsonl"

    def publish_evidence():
        files = [(source, output_root / source.name) for source in (manifest, failures) if source.is_file()]
        telemetry = hot_root / "performance" / "query_telemetry.jsonl"
        if telemetry.is_file():
            files.append((telemetry, output_root / "performance" / telemetry.name))
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(_publish_large_file, source, target) for source, target in files]
            for future in futures:
                future.result()

    try:
        result = scheduler.run(
            plans,
            manifest_path=None,
            failure_path=failures,
            progress_path=None,
            progress_hot_path=None,
            on_day_complete=on_day_complete,
        )
        result = replace(
            result,
            failure_jsonl_path=str(output_root / failures.name),
            progress_jsonl_path="",
            progress_hot_jsonl_path="",
            progress_checkpoint_path="",
        )
        result.write_manifest(manifest)
    except BaseException:
        try:
            publish_evidence()
        except Exception as error:
            print(f"scheduler evidence retained at {spool}: {error}", file=sys.stderr)
        raise
    publish_evidence()
    return result


def _deterministic_tar_info(archive: tarfile.TarFile, path: Path, arcname: str) -> tarfile.TarInfo:
    info = archive.gettarinfo(str(path), arcname=arcname)
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    return info


def candidate_fingerprint_manifest_sha256(summary: pd.DataFrame) -> str:
    required = {
        "date",
        "code",
        "candidate_edge_count",
        "fragment_logical_fingerprint",
    }
    missing = sorted(required - set(summary.columns))
    if missing:
        raise KeyError(f"candidate fingerprint manifest is missing columns: {missing}")
    rows = (
        f"{pd.Timestamp(row.date).date().isoformat()}|"
        f"{str(row.code).zfill(6)}|{int(row.candidate_edge_count)}|"
        f"{getattr(row, 'fragment_logical_fingerprint_kind', 'candidate_rows_v1')}|"
        f"{row.fragment_logical_fingerprint}"
        for row in summary.sort_values(["date", "code"]).itertuples(index=False)
    )
    return sequence_hash(rows)


def cleanup_committed_hot_date(
    *,
    hot_output_root: str | Path,
    hot_scratch_root: str | Path,
    run_id: str,
    day: str,
) -> None:
    """Remove only one durably committed date from local high-frequency state."""

    date = pd.Timestamp(day).date().isoformat()
    hot_output = Path(hot_output_root).expanduser().resolve()
    hot_scratch = Path(hot_scratch_root).expanduser().resolve()
    targets = (
        (hot_output, hot_output / "completed" / f"date={date}"),
        (hot_output, hot_output / "stock_day_medians" / f"date={date}"),
        (hot_scratch, hot_scratch / run_id / f"date={date}"),
    )
    for root, target in targets:
        if target == root or root not in target.parents:
            raise ValueError(f"invalid calibration hot cleanup target: {target}")
        if target.is_symlink():
            raise ValueError(f"calibration hot cleanup target may not be a symlink: {target}")
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            raise ValueError(f"calibration hot cleanup target is not a directory: {target}")


def publish_completed_date(
    *,
    hot_output_root: str | Path,
    hot_scratch_root: str | Path,
    output_root: str | Path,
    scratch_root: str | Path,
    run_id: str,
    day: str,
    expected_codes: Sequence[str],
    config_hash: str,
    revision: str,
    source_universe_sha256: str,
    candidate_retention_policy: str = CANDIDATE_RETENTION_ALL,
    retain_candidate_archive: bool = True,
    validated_markers: Sequence[Mapping[str, object]] | None = None,
    replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS,
    source_gap_registry=None,
) -> dict[str, object]:
    """Publish one completed day using a bounded number of persistent objects."""

    date = pd.Timestamp(day).date().isoformat()
    if candidate_retention_policy not in CANDIDATE_RETENTION_CHOICES:
        raise ValueError(
            f"unsupported candidate retention policy: {candidate_retention_policy}"
        )
    if (
        candidate_retention_policy == CANDIDATE_RETENTION_ALL
        and not retain_candidate_archive
    ) or (
        candidate_retention_policy == CANDIDATE_RETENTION_NONE
        and retain_candidate_archive
    ):
        raise ValueError("candidate archive retention contradicts its policy")
    hot_output = Path(hot_output_root).expanduser().resolve()
    persistent_output = _artifact_path(output_root)
    persistent_scratch = _artifact_path(scratch_root)
    codes = tuple(sorted(str(code).zfill(6) for code in expected_codes))
    markers = (
        list(validated_markers)
        if validated_markers is not None
        else _read_markers_for_date(hot_output, date)
    )
    by_code = {str(marker.get("code", "")).zfill(6): marker for marker in markers}
    if len(by_code) != len(markers) or set(by_code) != set(codes):
        raise RuntimeError(f"day completed without all stock-day markers: {date}")

    rows: list[dict[str, object]] = []
    worker_lineages = []
    candidate_columns: tuple[str, ...] | None = None
    for code in codes:
        marker = by_code[code]
        if "calibration_lineage" in marker.get("metrics", {}):
            worker_lineages.append(dict(code=code, **marker["metrics"]["calibration_lineage"]))
        identity = completion_identity(marker)
        if identity["config_hash"] != config_hash or identity["revision"] != revision:
            raise ValueError(f"stock-day identity drift before date publish: {date}/{code}")
        if validated_markers is None:
            load_resumable_completion(
                completion_marker_path(hot_output, date, code), identity
            )
        elif marker.get("status") != "complete":
            raise ValueError(f"invalid completion marker: {date}/{code}")
        fragment_path = Path(str(marker["fragment_path"]))
        marker_columns = marker.get("candidate_columns")
        columns = (
            tuple(str(name) for name in marker_columns)
            if isinstance(marker_columns, list)
            else tuple(pq.ParquetFile(fragment_path).schema_arrow.names)
        )
        forbidden = sorted(name for name in columns if FORBIDDEN_COLUMN.search(str(name)))
        if forbidden:
            raise ValueError(f"forbidden label/return columns in fragment: {forbidden}")
        if candidate_columns is None:
            candidate_columns = columns
        elif columns != candidate_columns:
            raise ValueError(f"candidate fragment schema drift: {date}/{code}")
        marker_summary = marker.get("summary_row")
        if isinstance(marker_summary, dict):
            marker_summary_columns = marker.get("summary_columns")
            row = (
                {
                    str(name): marker_summary[str(name)]
                    for name in marker_summary_columns
                }
                if isinstance(marker_summary_columns, list)
                else dict(marker_summary)
            )
        else:
            summary = pd.read_parquet(str(marker["summary_path"]))
            if len(summary) != 1:
                raise ValueError(
                    f"stock-day summary must contain one row: {date}/{code}"
                )
            row = summary.iloc[0].to_dict()
        if (
            pd.Timestamp(row.get("date")).date().isoformat() != date
            or str(row.get("code", "")).zfill(6) != code
        ):
            raise ValueError(f"stock-day summary identity mismatch: {date}/{code}")
        row.update(
            {
                "date": date,
                "code": code,
                "input_identity": identity["input_identity"],
                "fragment_sha256": str(marker["fragment_sha256"]),
                "fragment_logical_fingerprint": str(
                    marker.get("fragment_logical_fingerprint", "")
                ),
                "fragment_logical_fingerprint_kind": str(
                    marker.get(
                        "fragment_logical_fingerprint_kind",
                        "candidate_rows_v1",
                    )
                ),
                "fragment_bytes": fragment_path.stat().st_size,
                "fragment_archive_member": (
                    f"date={date}/code={code}/"
                    "open5m_kernel_calibration_candidates.parquet"
                ),
                "metrics_json": json.dumps(
                    {key: value for key, value in marker.get("metrics", {}).items() if key != "calibration_lineage"},
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ),
            }
        )
        rows.append(row)

    summary_frame = pd.DataFrame(rows).sort_values(["date", "code"]).reset_index(drop=True)
    summary_path = persistent_output / "stock_day_medians" / f"date={date}.parquet"
    date_median_path = persistent_output / "date_medians" / f"date={date}.parquet"
    with ThreadPoolExecutor(max_workers=2) as pool:
        summary_future = pool.submit(_atomic_write_parquet, summary_frame, summary_path, with_identity=True)
        median_future = pool.submit(_atomic_write_parquet, _date_median_frame(summary_frame, date),
            date_median_path, with_identity=True)
        summary_bytes, summary_sha256 = summary_future.result()
        date_median_bytes, date_median_sha256 = median_future.result()

    archive_path: Path | None = None
    archive_sha256: str | None = None
    archive_bytes = 0
    if retain_candidate_archive:
        archive_directory = hot_output / "date-archives"
        archive_directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=archive_directory,
            prefix=f".date={date}.",
            suffix=".tar",
            delete=False,
        ) as handle:
            local_archive = Path(handle.name)
        try:
            with tarfile.open(local_archive, mode="w") as archive:
                for code in codes:
                    marker = by_code[code]
                    fragment_path = Path(str(marker["fragment_path"]))
                    arcname = str(
                        summary_frame.loc[
                            summary_frame["code"].astype(str).eq(code),
                            "fragment_archive_member",
                        ].iloc[0]
                    )
                    info = _deterministic_tar_info(archive, fragment_path, arcname)
                    with fragment_path.open("rb") as source:
                        archive.addfile(info, source)
            archive_sha256 = sha256_file(local_archive)
            archive_path = (
                persistent_scratch
                / run_id
                / "candidate_archives"
                / f"date={date}-{archive_sha256[:16]}.tar"
            )
            _publish_large_file(local_archive, archive_path)
            archive_bytes = local_archive.stat().st_size
        finally:
            local_archive.unlink(missing_ok=True)

    receipt: dict[str, object] = {
        "schema_version": "open5m-kernel-calibration-date-v2",
        "status": "complete",
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "config_hash": config_hash,
        "revision": revision,
        "date": date,
        "source_universe_sha256": source_universe_sha256,
        "stock_day_count": len(summary_frame),
        "candidate_edge_count": int(summary_frame["candidate_edge_count"].sum()),
        "candidate_columns": list(candidate_columns or ()),
        "candidate_retention_policy": candidate_retention_policy,
        "candidate_fingerprint_manifest_sha256": (
            candidate_fingerprint_manifest_sha256(summary_frame)
        ),
        "candidate_fragment_bytes": int(summary_frame["fragment_bytes"].sum()),
        "summary_path": str(summary_path),
        "summary_sha256": summary_sha256,
        "summary_bytes": summary_bytes,
        "date_median_path": str(date_median_path),
        "date_median_sha256": date_median_sha256,
        "date_median_bytes": date_median_bytes,
        "archive_retained": retain_candidate_archive,
        "archive_path": str(archive_path) if archive_path is not None else None,
        "archive_sha256": archive_sha256,
        "archive_bytes": archive_bytes,
    }
    if worker_lineages:
        from algobench.formal_calibration_lineage import reduce_worker_replay_lineages
        if len(worker_lineages) != len(codes):
            raise ValueError("kernel date is missing actual worker replay lineage")
        receipt["calibration_lineage"] = reduce_worker_replay_lineages(worker_lineages,
            feature_scope_identity=worker_lineages[0]["feature_scope_identity"], replay_options=replay_options,
            source_gap_registry=source_gap_registry)
        if receipt['calibration_lineage'].get('data_source_gap_stock_days'):
            receipt['source_gap_registry_sha256'] = source_gap_registry['sha256']
            receipt['data_source_gaps'] = receipt['calibration_lineage']['data_source_gaps']
    atomic_write_json(completed_date_receipt_path(persistent_output, date), receipt)
    cleanup_committed_hot_date(
        hot_output_root=hot_output,
        hot_scratch_root=hot_scratch_root,
        run_id=run_id,
        day=date,
    )
    return receipt


def validate_corrected_calibration_resources(args):
    """混合取数与单日纯计算分别准入，整个进程树仍由100G guard限额。"""
    if (args.candidate_retention != CANDIDATE_RETENTION_NONE or args.extract_workers != 1
            or args.parser_threads != 4 or not 1 <= args.compute_workers <= 12
            or not 1 <= args.materialized_day_limit <= 2 or args.compute_memory_bytes_per_input_row <= 0):
        raise ValueError("corrected calibration requires sufficient statistics, parser4 and at most twelve mixed-stage workers")
    after = getattr(args, 'compute_workers_after_extraction', None)
    if after is not None and (args.materialized_day_limit != 1 or not args.compute_workers <= after <= 16):
        raise ValueError('pure compute phase requires a single materialized day and at most sixteen workers')
    memory_ceiling = 64 if after == 16 and args.materialized_day_limit == 1 else 32
    if not 1 <= args.compute_memory_budget_gib <= memory_ceiling:
        raise ValueError('compute memory estimate exceeds the mixed or pure phase memory budget')
    if args.large_stock_shards > 1 and (args.materialized_day_limit != 1 or args.compute_memory_bytes_per_input_row < 26000):
        raise ValueError('大股票分片要求每个取数器只读一日并保留至少26000字节每行的计算内存')
    if getattr(args, 'overlap_days', 1) == 2 and after != 16:
        raise ValueError('overlapping corrected dates requires the shared sixteen-worker compute pool')


def _run(args: argparse.Namespace, *, date_complete_observer=None) -> int:
    run_started = time.perf_counter()
    config = load_full_period_calibration_config(args.config)
    replay_options = ReplayOptions(getattr(args, 'replay_version', DEFAULT_REPLAY_OPTIONS.version), True)
    gap_path = getattr(args, 'source_gap_registry', None)
    gap_sha = getattr(args, 'source_gap_registry_sha256', None)
    if bool(gap_path) != bool(gap_sha):
        raise ValueError('source gap registry requires its pinned SHA-256')
    from algobench.formal_calibration_source_gaps import load_source_gap_registry
    source_gap_registry = load_source_gap_registry(gap_path, gap_sha) if gap_path else None
    declaration_path = getattr(args, 'compatibility_declaration', None)
    declaration_sha = getattr(args, 'compatibility_declaration_sha256', None)
    if bool(declaration_path) != bool(declaration_sha):
        raise ValueError('compatibility declaration requires its pinned SHA-256')
    from algobench.formal_calibration_compatibility import load_compatibility_declaration
    compatibility_declaration = load_compatibility_declaration(declaration_path, declaration_sha) if declaration_path else None
    if config.provenance is not None:
        validate_corrected_calibration_resources(args)
    elif args.large_stock_shards != 1:
        raise ValueError('显式大股票分片只用于本次修正合同')
    native_build = getattr(args, "pair_native_build", None)
    native_identity = None
    if native_build is not None:
        if config.provenance is None or args.candidate_retention != CANDIDATE_RETENTION_NONE:
            raise ValueError("the native kernel cursor requires corrected sufficient-statistic calibration")
        from algobench.formal_pair_native import current_native_library
        native_build = Path(native_build).resolve(strict=True)
        with kernel_pair_execution(native_build):
            native_identity = dict(current_native_library().identity)
    from snapshot.native_doris_prepared import prepared_mysql_factory, prepared_mysql_identity
    prepared = prepared_mysql_identity(getattr(args,'prepared_mysql',None),
        expected_sha256=getattr(args,'prepared_mysql_sha256',None))
    transport = {}
    if prepared:
        if config.provenance is None:
            raise ValueError('prepared Doris calibration requires the corrected bounded stock-page contract')
        transport['popen_factory'] = prepared_mysql_factory(prepared['path'],expected_sha256=prepared['sha256'])
    full_dates = load_history_dates(args.reference_root)
    if config.provenance is not None and sequence_hash(full_dates) != config.provenance["dates_sha256"]:
        raise ValueError("corrected kernel calibration requires the exact frozen full-period calendar")
    selected_dates = select_dates(full_dates, args.start_date, args.end_date)
    audit_dates = retained_audit_dates(
        args.candidate_retention,
        full_dates=full_dates,
        selected_dates=selected_dates,
    )
    audit_date_set = set(audit_dates)
    universe = load_cancel_lag_universe(args.reference_root, selected_dates)
    universe = universe.loc[
        universe["market"].astype(str).eq("szse")
        & universe["code"].astype(str).str.fullmatch(config.code_pattern)
    ].copy()
    if universe.empty or universe.duplicated(["date", "code"]).any():
        raise ValueError("point-in-time SZSE ordinary-A universe is empty or duplicated")
    if args.codes:
        requested = {str(value).split(".", 1)[0].zfill(6) for value in args.codes}
        missing = sorted(requested - set(universe["code"].astype(str)))
        if missing:
            raise ValueError(f"requested canary codes are outside the source universe: {missing}")
        universe = universe.loc[universe["code"].astype(str).isin(requested)].copy()

    output_root = _artifact_path(args.output_root)
    scratch_root = _artifact_path(args.scratch_root)
    if output_root == scratch_root:
        raise ValueError("output-root and scratch-root must differ")
    if _object_publication_for(output_root) is None:
        output_root.mkdir(parents=True, exist_ok=True)
    if _object_publication_for(scratch_root) is None:
        scratch_root.mkdir(parents=True, exist_ok=True)
    reuse_roots = tuple(
        dict.fromkeys(
            Path(value).expanduser().resolve()
            for value in args.reuse_root
        )
    )
    compatible_revisions = tuple(
        sorted(set(str(value) for value in args.reuse_compatible_revision))
    )
    if reuse_roots and not compatible_revisions:
        raise ValueError(
            "--reuse-root requires at least one --reuse-compatible-revision"
        )
    if not reuse_roots and compatible_revisions:
        raise ValueError(
            "--reuse-compatible-revision requires --reuse-root"
        )
    revision = _current_revision(args.revision)
    if config.provenance is not None and revision != _current_revision(None):
        raise ValueError("corrected calibration revision differs from the actual checkout")
    hot_root = resolve_calibration_hot_root(
        configured=args.hot_root,
        output_root=output_root,
        scratch_root=scratch_root,
        revision=revision,
        config_hash=config.config_hash,
    )
    if native_identity is not None:
        hot_root = hot_root / ("pair-native-" + native_identity["library_sha256"])
    hot_output_root = hot_root / "stock-days"
    hot_scratch_root = hot_root / "candidate-fragments"
    hot_output_root.mkdir(parents=True, exist_ok=True)
    hot_scratch_root.mkdir(parents=True, exist_ok=True)
    universe_rows = [
        f"{row.date}|{str(row.code).zfill(6)}" for row in universe.itertuples(index=False)
    ]
    universe_hash = sequence_hash(universe_rows)
    _atomic_write_parquet(
        universe[["date", "code", "market", "exchange"]],
        output_root / "SOURCE_UNIVERSE.parquet",
    )
    manifest = {
        "schema_version": "open5m-kernel-calibration-run-v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "manifest_only" if args.manifest_only else "running",
        "config_path": str(Path(args.config).resolve()),
        "config_hash": config.config_hash,
        "replay_options": replay_options.metadata(),
        "revision": revision,
        "full_period_dates": list(full_dates),
        "full_period_dates_sha256": sequence_hash(full_dates),
        "selected_dates": list(selected_dates),
        "selected_dates_sha256": sequence_hash(selected_dates),
        "source_universe_sha256": universe_hash,
        "source_stock_day_count": int(len(universe)),
        "local_hot_root": str(hot_root),
        "persistence_layout": (
            "streamed-daily-sufficient-statistics-with-quarterly-audit-v3"
        ),
        "candidate_retention": {
            "policy": args.candidate_retention,
            "audit_date_rule": (
                "last_frozen_trading_day_of_calendar_quarter"
                if args.candidate_retention == CANDIDATE_RETENTION_QUARTERLY_AUDIT
                else None
            ),
            "audit_dates": list(audit_dates),
            "audit_dates_sha256": sequence_hash(audit_dates),
            "non_audit_sufficient_statistics": [
                "stock_day_medians",
                "distance_counts",
                "candidate_edge_count",
                "sufficient_histogram_fingerprint",
                "sufficient_receipt_sha256",
            ],
        },
        "compatible_result_reuse": {
            "source_roots": [str(root) for root in reuse_roots],
            "allowed_source_revisions": list(compatible_revisions),
            "validation": (
                "date/config/universe/retention/hash identity"
                if reuse_roots
                else None
            ),
        },
        "daily_universe_counts": {
            day: int(universe["date"].astype(str).eq(day).sum()) for day in selected_dates
        },
        "query_contract": {
            "tables": ["order", "trade", "cancel"],
            "start_inclusive": "09:30:00",
            "end_exclusive": "09:35:00",
            "columns_by_table": REQUIRED_COLUMNS_BY_TABLE,
            "raw_rows_persisted": False,
        },
        "resources": {
            "overlap_days": getattr(args, 'overlap_days', 1),
            "extract_workers": args.extract_workers,
            "compute_workers": args.compute_workers,
            "compute_queue_depth": args.compute_queue_depth,
            "parser_threads": args.parser_threads,
            "materialized_day_limit": args.materialized_day_limit,
            "streaming_memory_budget_bytes": args.compute_memory_budget_gib * 1024**3 if config.provenance else 0,
            "streaming_memory_bytes_per_input_row": args.compute_memory_bytes_per_input_row if config.provenance else 0,
            "large_stock_shards": args.large_stock_shards,
            "compute_cpu_slot_capacity": 16 if args.large_stock_shards > 1 else args.compute_workers,
        },
    }
    if config.provenance is not None:
        from algobench.formal_calibration_lineage import scientific_code_identity
        manifest.update(calibration_provenance=config.provenance, scientific_code=scientific_code_identity())
        if source_gap_registry is not None:
            manifest['source_gap_registry'] = dict(path=source_gap_registry['path'], sha256=source_gap_registry['sha256'])
        if compatibility_declaration is not None:
            manifest['compatibility_declaration'] = dict(path=compatibility_declaration['path'], sha256=compatibility_declaration['sha256'])
        manifest["query_contract"].update(start_inclusive=None, context="same-day preopen context only",
                                          evidence_start_inclusive="09:30:00")
    manifest_path = output_root / "RESEARCH_MANIFEST.json"
    for prior_root in (output_root, *reuse_roots):
        prior = read_committed_json(prior_root / "RESEARCH_MANIFEST.json", optional=True)
        if prior is None and prior_root == output_root:
            continue
        if (prior or {}).get("pair_native_build") != native_identity:
            raise ValueError("resume requires the same kernel candidate engine and binary")
        if (prior or {}).get('prepared_mysql') != prepared:
            raise ValueError('kernel resume requires the same prepared Doris transport')
    if native_identity is not None:
        manifest["pair_native_build"] = native_identity
    if prepared:
        manifest['prepared_mysql'] = prepared
    atomic_write_json(manifest_path, manifest)
    if args.manifest_only:
        return 0

    run_id = f"calibration_{revision[:12]}_{config.config_hash[:12]}"
    telemetry: list[dict[str, object]] = []

    def record_telemetry(item: QueryTelemetry) -> None:
        payload = {
            "date": item.date,
            "table": item.table,
            "rows": item.rows,
            "bytes_read": item.bytes_read,
            "elapsed_seconds": item.elapsed_seconds,
            "peak_rss_bytes": item.peak_rss_bytes,
        }
        telemetry.append(payload)
        append_calibration_query_telemetry(item, output_root=output_root, hot_root=hot_root)

    completed_dates: list[str] = []
    completed_markers: list[dict[str, object]] = []
    date_reduce_wall = 0.0
    date_reduce_cpu = 0.0
    plans: list[QueryPlan] = []
    for day in selected_dates:
        expected_codes = tuple(sorted(
            universe.loc[universe["date"].astype(str).eq(day), "code"].astype(str)
        ))
        daily_universe_hash = sequence_hash(
            [f"{day}|{code}" for code in expected_codes]
        )
        receipt = load_completed_date_receipt(
            completed_date_receipt_path(output_root, day),
            {
                "config_hash": config.config_hash,
                "revision": revision,
                "date": day,
                "source_universe_sha256": daily_universe_hash,
            },
            candidate_retention_policy=args.candidate_retention,
            archive_required=day in audit_date_set,
            calibration_provenance=config.provenance,
            replay_options=replay_options,
            source_gap_registry=source_gap_registry,
            compatibility_declaration=compatibility_declaration,
        )
        if receipt is None:
            for reuse_root in reuse_roots:
                receipt = import_compatible_completed_date(
                    source_root=reuse_root,
                    output_root=output_root,
                    day=day,
                    config_hash=config.config_hash,
                    revision=revision,
                    source_universe_sha256=daily_universe_hash,
                    candidate_retention_policy=args.candidate_retention,
                    archive_required=day in audit_date_set,
                    compatible_revisions=compatible_revisions,
                    calibration_provenance=config.provenance,
                    replay_options=replay_options, source_gap_registry=source_gap_registry,
                    compatibility_declaration=compatibility_declaration,
                )
                if receipt is not None:
                    break
        if receipt is not None:
            markers = compacted_date_markers(receipt)
            if {str(marker["code"]) for marker in markers} != set(expected_codes):
                raise ValueError(f"completed-date source universe drift: {day}")
            completed_markers.extend(markers)
            cleanup_committed_hot_date(
                hot_output_root=hot_output_root,
                hot_scratch_root=hot_scratch_root,
                run_id=run_id,
                day=day,
            )
            completed_dates.append(day)
            if date_complete_observer is not None:
                date_complete_observer(day, tuple(completed_dates), reused=True)
        else:
            plans.append(build_calibration_query_plan(day, expected_codes, include_preopen_context=config.provenance is not None))

    settings = SchedulerSettings.from_env(
        extract_workers=args.extract_workers,
        compute_workers=args.compute_workers,
        compute_queue_depth=args.compute_queue_depth,
        parser_threads_per_stream=args.parser_threads,
        materialized_day_limit=args.materialized_day_limit,
        worker_internal_threads=1,
        streaming_dispatch_after_extraction=False if config.provenance is not None else
            getattr(args, "compute_workers_after_extraction", None) is not None,
        streaming_compute_workers_after_extraction=getattr(args, "compute_workers_after_extraction", None),
        streaming_memory_budget_bytes=args.compute_memory_budget_gib * 1024**3 if config.provenance else 0,
        streaming_memory_bytes_per_input_row=args.compute_memory_bytes_per_input_row if config.provenance else 0,
    )
    from snapshot.replay.inputs import iter_channel_closed_inputs
    from algobench.formal_parallel_structural_pairs import structural_extraction_slots
    scheduler = DailyScheduler(
        settings,
        compute_executor_factory=calibration_compute_executor,
        telemetry_sink=record_telemetry,
        **({"streaming_loader": partial(iter_channel_closed_inputs, overlap_preparation=True,
            early_row_limit=LARGE_STOCK_EVENT_THRESHOLD, **transport)}
           if config.provenance is not None else {}),
        stop_on_failed_streaming_date=config.provenance is not None,
        overlap_days=getattr(args, 'overlap_days', 1),
        extraction_context=(partial(structural_extraction_slots, str(hot_root / 'cpu-slots'),
            capacity=16, parser_threads=args.parser_threads) if args.large_stock_shards > 1 else None),
    )
    consumer = CalibrationStockDayConsumer(
        str(Path(args.config).resolve()),
        str(hot_output_root),
        str(hot_scratch_root),
        run_id,
        revision,
        candidate_retention_policy=args.candidate_retention,
        audit_dates=tuple(audit_dates),
        large_stock_shards=args.large_stock_shards,
        cpu_slot_root=(str(hot_root / 'cpu-slots') if args.large_stock_shards > 1 else None),
        replay_version=replay_options.version,
        source_gap_registry_path=str(gap_path.resolve()) if gap_path else None,
        source_gap_registry_sha256=gap_sha,
        pair_native_build=str(native_build) if native_build is not None else None,
    )
    scheduler.register("open5m_kernel_calibration", consumer)

    def on_day_complete(date_record: object, records: Sequence[object]) -> None:
        nonlocal date_reduce_wall, date_reduce_cpu
        day = str(getattr(date_record, "date"))
        expected_codes = set(
            universe.loc[universe["date"].astype(str).eq(day), "code"].astype(str)
        )
        commit_no_data_stock_days(
            consumer,
            day=day,
            expected_codes=tuple(sorted(expected_codes)),
            records=records,
        )
        markers = _read_markers_for_date(hot_output_root, day)
        if {str(marker.get("code", "")) for marker in markers} != expected_codes:
            raise RuntimeError(f"day completed without all stock-day markers: {day}")
        wall = time.perf_counter()
        cpu = time.process_time()
        daily_universe_hash = sequence_hash(
            [f"{day}|{code}" for code in sorted(expected_codes)]
        )
        publish_completed_date(
            hot_output_root=hot_output_root,
            hot_scratch_root=hot_scratch_root,
            output_root=output_root,
            scratch_root=scratch_root,
            run_id=run_id,
            day=day,
            expected_codes=tuple(sorted(expected_codes)),
            config_hash=config.config_hash,
            revision=revision,
            source_universe_sha256=daily_universe_hash,
            candidate_retention_policy=args.candidate_retention,
            retain_candidate_archive=day in audit_date_set,
            validated_markers=markers,
            replay_options=replay_options,
            source_gap_registry=source_gap_registry,
        )
        date_reduce_wall += time.perf_counter() - wall
        date_reduce_cpu += time.process_time() - cpu
        completed_dates.append(day)
        completed_markers.extend(markers)
        progress = build_progress_payload(
            selected_dates=selected_dates,
            completed_dates=completed_dates,
            markers=completed_markers,
            doris_telemetry=telemetry,
            date_reduce_wall_seconds=date_reduce_wall,
            date_reduce_cpu_seconds=date_reduce_cpu,
        )
        atomic_write_json(output_root / "progress.json", progress)
        if date_complete_observer is not None:
            date_complete_observer(day, tuple(completed_dates))

    try:
        run_calibration_scheduler(scheduler, plans, output_root=output_root, hot_root=hot_root,
            on_day_complete=on_day_complete)
    finally:
        if getattr(scheduler, 'day_pipeline_observation', None) is not None:
            atomic_write_json(output_root / 'day_pipeline.json', scheduler.day_pipeline_observation)
    if set(completed_dates) != set(selected_dates):
        missing = sorted(set(selected_dates) - set(completed_dates))
        raise RuntimeError(f"run ended without completed dates: {missing[:10]}")

    all_markers = completed_markers
    if len(all_markers) != len(universe):
        raise RuntimeError(
            "completed stock-day count does not match source universe: "
            f"{len(all_markers)} != {len(universe)}"
        )
    progress = build_progress_payload(
        selected_dates=selected_dates,
        completed_dates=completed_dates,
        markers=all_markers,
        doris_telemetry=telemetry,
        date_reduce_wall_seconds=date_reduce_wall,
        date_reduce_cpu_seconds=date_reduce_cpu,
    )
    progress["end_to_end_wall_seconds"] = time.perf_counter() - run_started
    progress = terminal_progress_payload(progress, exit_code=0)
    atomic_write_json(output_root / "progress.json", progress)
    atomic_write_json(
        output_root / "SELECTED_RUN_COMPLETE.json",
        {
            "schema_version": "open5m-kernel-calibration-selected-run-v1",
            "status": "complete",
            "revision": revision,
            "config_hash": config.config_hash,
            "selected_dates": list(selected_dates),
            "candidate_retention_policy": args.candidate_retention,
            "candidate_archive_dates": list(audit_dates),
            "stock_day_count": len(all_markers),
            "progress_sha256": sha256_file(output_root / "progress.json"),
        },
    )
    if selected_dates == full_dates:
        from build_open5m_kernel_calibration_result import build_calibration_result

        build_calibration_result(
            output_root=output_root,
            config_path=args.config,
            expected_dates=full_dates,
            expected_universe=universe[["date", "code"]],
            revision=revision,
            candidate_retention_policy=args.candidate_retention,
            audit_dates=audit_dates,
        )
    return 0


def terminal_progress_payload(progress, *, exit_code, error=None, status=None):
    """终态保留已签收日期及资源统计，覆盖最后一次运行快照。"""
    result = dict(progress)
    result.update(status=status or ('complete' if exit_code == 0 else 'failed'),
        terminal=True, exit_code=int(exit_code), finished_at=datetime.now(timezone.utc).isoformat())
    result['updated_at'] = result['finished_at']
    result.setdefault('completed_dates', [])
    result.setdefault('completed_date_count', len(result['completed_dates']))
    if error is not None:
        result['error'] = str(error)
    return result


def run(args: argparse.Namespace, *, date_complete_observer=None) -> int:
    progress_path = _artifact_path(args.output_root)/'progress.json'
    def finish(code, *, error=None, status=None):
        publication = _object_publication_for(progress_path)
        previous = (publication.read_json(progress_path, optional=True) or {}) if publication is not None else (
            json.loads(progress_path.read_text(encoding='utf-8')) if progress_path.exists() else {})
        if previous.get('terminal') and previous.get('exit_code') == code and error is None and status is None:
            return
        previous.setdefault('revision', args.revision)
        atomic_write_json(progress_path, terminal_progress_payload(previous,
            exit_code=code, error=error, status=status))
    try:
        code = (_run(args) if date_complete_observer is None else
                _run(args, date_complete_observer=date_complete_observer))
    except BaseException as error:
        interrupted = isinstance(error, (KeyboardInterrupt, SystemExit))
        code = (130 if isinstance(error, KeyboardInterrupt) else
            error.code if isinstance(error, SystemExit) and isinstance(error.code, int) else 1)
        try:
            finish(code, error=f'{type(error).__name__}: {error}',
                status='interrupted' if interrupted else 'failed')
        except Exception as publish_error:
            print(f'终态发布失败: {publish_error}', file=sys.stderr, flush=True)
        raise
    finish(code, status='manifest_only' if args.manifest_only else None)
    return code


def calibration_termination_signal(signum, frame):
    raise SystemExit(128+signum)


def main(argv: Sequence[str] | None = None) -> int:
    signal.signal(signal.SIGTERM, calibration_termination_signal)
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
