#!/usr/bin/env python3
"""Fit the 328-feature model with decisions frozen before entry-minute data."""

from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import threading
import time
import traceback
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd
import psutil
import pyarrow.parquet as pq


GIB = 1024**3
TRAIN_START = "2024-01-02"
TRAIN_END = "2025-08-31"
VALID_START = "2025-09-01"
VALID_END = "2025-09-30"
EXPECTED_FEATURES = 328
SEED = 20260918
ROUNDS = 1000

OLD_ROOT = Path(
    "/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/"
    "history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02/"
    "panel_win0930_0935/shards"
)
CANCEL_ROOT = Path(
    "/home/wenjie/hdd-store/outputs/sirui/imported/wangly/"
    "open5m-cancel-phase-directions/"
    "cancel-phase-bs-63e21702470e-20260909T033315Z"
)
DEPTH_ROOT = Path(
    "/home/wenjie/hdd-store/outputs/sirui/imported/wangly/open5m-depth-match/"
    "20260908T100452Z-full-history-i01-147ab55"
)
OLD_META = {
    "date", "code", "engine_schema_version", "config_hash", "registry_hash",
    "scorer_registry_hash",
}
FULL_EXCLUDE_NUMBERS = {87, 88, 89, 90, 93, 94, 95, 97, 129, 130, 135}
ONE_SIDE_EXCLUSIONS = {
    (110, "sell"), (111, "buy"), (112, "sell"),
    (113, "buy"), (114, "sell"), (115, "buy"),
}
DIAGNOSTIC_EXCLUSIONS = {22, 23, 24, 25}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_json(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def finite_or_none(value: Any) -> Any:
    if isinstance(value, (np.floating, float)):
        return float(value) if np.isfinite(value) else None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, dict):
        return {str(k): finite_or_none(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [finite_or_none(v) for v in value]
    return value


def read_scalar(path: Path) -> int | None:
    if not path.exists():
        return None
    text = path.read_text().strip()
    return None if text == "max" else int(text)


def read_kv(path: Path) -> dict[str, int]:
    if not path.exists():
        return {}
    result: dict[str, int] = {}
    for line in path.read_text().splitlines():
        key, value = line.split()
        result[key] = int(value)
    return result


def cgroup_paths() -> tuple[Path, Path]:
    relative = Path(Path("/proc/self/cgroup").read_text().strip().split(":", 2)[-1].lstrip("/"))
    task = Path("/sys/fs/cgroup") / relative
    ancestors = [task, *task.parents]
    parent = next(
        path for path in ancestors
        if re.fullmatch(r"user-\d+\.slice", path.name)
    )
    return task, parent


def cgroup_snapshot(path: Path) -> dict[str, Any]:
    stat = read_kv(path / "memory.stat")
    cpu = read_kv(path / "cpu.stat")
    return {
        "path": str(path),
        "memory_current": read_scalar(path / "memory.current"),
        "memory_peak": read_scalar(path / "memory.peak"),
        "memory_high": read_scalar(path / "memory.high"),
        "memory_max": read_scalar(path / "memory.max"),
        "memory_anon": stat.get("anon"),
        "memory_file": stat.get("file"),
        "memory_shmem": stat.get("shmem"),
        "memory_events": read_kv(path / "memory.events"),
        "cpu_stat": cpu,
    }


def process_tree_rss() -> tuple[int, int]:
    root = psutil.Process()
    processes = [root, *root.children(recursive=True)]
    rss = 0
    live = 0
    for process in processes:
        try:
            rss += int(process.memory_info().rss)
            live += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return rss, live


class ResourceSampler:
    def __init__(self, path: Path, *, task_cgroup: Path, parent_cgroup: Path) -> None:
        self.path = path
        self.task_cgroup = task_cgroup
        self.parent_cgroup = parent_cgroup
        self.stage = "startup"
        self.samples: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="resource-sampler", daemon=True)

    def start(self) -> None:
        self._sample()
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self._sample()
        pd.DataFrame(self.samples).to_parquet(self.path, index=False)

    def set_stage(self, stage: str) -> None:
        self.stage = stage
        self._sample()

    def _sample(self) -> None:
        task = cgroup_snapshot(self.task_cgroup)
        parent = cgroup_snapshot(self.parent_cgroup)
        rss, process_count = process_tree_rss()
        cpu = task["cpu_stat"]
        events = task["memory_events"]
        self.samples.append({
            "timestamp": datetime.now().astimezone().isoformat(),
            "monotonic_seconds": time.perf_counter(),
            "stage": self.stage,
            "task_cpu_usage_usec": cpu.get("usage_usec"),
            "task_cpu_user_usec": cpu.get("user_usec"),
            "task_cpu_system_usec": cpu.get("system_usec"),
            "task_cpu_nr_periods": cpu.get("nr_periods"),
            "task_cpu_nr_throttled": cpu.get("nr_throttled"),
            "task_cpu_throttled_usec": cpu.get("throttled_usec"),
            "task_memory_current": task["memory_current"],
            "task_memory_peak": task["memory_peak"],
            "task_memory_anon": task["memory_anon"],
            "task_memory_file": task["memory_file"],
            "task_memory_shmem": task["memory_shmem"],
            "task_memory_event_high": events.get("high"),
            "task_memory_event_max": events.get("max"),
            "task_memory_event_oom": events.get("oom"),
            "task_memory_event_oom_kill": events.get("oom_kill"),
            "process_tree_rss": rss,
            "process_tree_count": process_count,
            "parent_memory_current": parent["memory_current"],
            "parent_memory_high": parent["memory_high"],
            "parent_memory_max": parent["memory_max"],
        })

    def _run(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self._sample()
            except Exception:
                pass


@dataclass
class Timings:
    values: dict[str, float]

    def __init__(self) -> None:
        self.values = defaultdict(float)

    @contextmanager
    def add(self, name: str):
        started = time.perf_counter()
        try:
            yield
        finally:
            self.values[name] += time.perf_counter() - started


def enumerate_inputs() -> tuple[list[str], list[str], dict[str, dict[str, Path]]]:
    roots = {
        "old": OLD_ROOT,
        "cancel_buy": CANCEL_ROOT / "buy/panel/days",
        "cancel_sell": CANCEL_ROOT / "sell/panel/days",
        "depth": DEPTH_ROOT / "panel/days",
    }
    paths: dict[str, dict[str, Path]] = {}
    for name, root in roots.items():
        found: dict[str, Path] = {}
        for item in root.iterdir():
            if name == "old":
                match = re.fullmatch(r"date=(\d{4}-\d{2}-\d{2})\.parquet", item.name)
                if match:
                    found[match.group(1)] = item
            elif item.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", item.name):
                candidate = item / "factors.parquet"
                if candidate.is_file():
                    found[item.name] = candidate
        paths[name] = found
    common = set.intersection(*(set(value) for value in paths.values()))
    train = sorted(value for value in common if TRAIN_START <= value <= TRAIN_END)
    valid = sorted(value for value in common if VALID_START <= value <= VALID_END)
    if not train or not valid:
        raise RuntimeError("training or validation date inventory is empty")
    for name, values in paths.items():
        missing = sorted(set(train + valid).difference(values))
        if missing:
            raise RuntimeError(f"{name} is missing required dates: {missing[:5]}")
    return train, valid, paths


def exact_feature_mapping(sample_paths: Mapping[str, Path]) -> tuple[list[str], list[dict[str, Any]]]:
    old_columns = pq.ParquetFile(sample_paths["old"]).schema_arrow.names
    old_formal = [
        value for value in old_columns
        if value not in OLD_META and not value.startswith("diag__")
    ]
    if len(old_formal) != 288:
        raise RuntimeError(f"old formal column count differs: {len(old_formal)}")
    excluded: list[str] = []
    retained: list[str] = []
    for column in old_formal:
        match = re.match(r"^f(\d+)(?:_|$)", column)
        if match is None:
            raise RuntimeError(f"old factor has no exact numeric prefix: {column}")
        number = int(match.group(1))
        side = "buy" if "__side_buy__" in column else "sell" if "__side_sell__" in column else None
        should_exclude = (
            number in FULL_EXCLUDE_NUMBERS
            or (number, side) in ONE_SIDE_EXCLUSIONS
            or number in DIAGNOSTIC_EXCLUSIONS
        )
        (excluded if should_exclude else retained).append(column)
    if len(excluded) != 32 or len(retained) != 256:
        raise RuntimeError(
            f"old exact exclusion count differs: excluded={len(excluded)} retained={len(retained)}"
        )

    buy_columns = [
        value for value in pq.ParquetFile(sample_paths["cancel_buy"]).schema_arrow.names
        if value not in {"date", "code"}
    ]
    sell_columns = [
        value for value in pq.ParquetFile(sample_paths["cancel_sell"]).schema_arrow.names
        if value not in {"date", "code"}
    ]
    depth_columns = [
        value for value in pq.ParquetFile(sample_paths["depth"]).schema_arrow.names
        if value not in {"date", "code"}
    ]
    if len(buy_columns) != 24 or len(sell_columns) != 24 or len(depth_columns) != 24:
        raise RuntimeError(
            "new factor counts differ: "
            f"buy={len(buy_columns)} sell={len(sell_columns)} depth={len(depth_columns)}"
        )
    forbidden_direction_tokens = {"side_total", "direction_total", "total_direction"}
    for value in buy_columns + sell_columns:
        exact_tokens = set(value.lower().split("__"))
        if exact_tokens.intersection(forbidden_direction_tokens):
            raise RuntimeError(f"cancel-phase Total direction column is forbidden: {value}")

    mapping: list[dict[str, Any]] = []
    feature_columns: list[str] = []
    for source, columns, prefix in (
        ("old", retained, "old"),
        ("cancel_buy", buy_columns, "cancel_buy"),
        ("cancel_sell", sell_columns, "cancel_sell"),
        ("depth", depth_columns, "depth"),
    ):
        for original in columns:
            model_name = f"{prefix}__{original}"
            if model_name in feature_columns:
                raise RuntimeError(f"duplicate model feature name: {model_name}")
            mapping.append({
                "index": len(mapping),
                "source": source,
                "original_column": original,
                "model_column": model_name,
            })
            feature_columns.append(model_name)
    if len(feature_columns) != EXPECTED_FEATURES:
        raise RuntimeError(f"feature count differs: {len(feature_columns)}")
    mapping.append({
        "excluded_old_columns": excluded,
        "exclusion_rule": {
            "both_sides": sorted(FULL_EXCLUDE_NUMBERS),
            "one_side": sorted([list(value) for value in ONE_SIDE_EXCLUSIONS]),
            "diagnostic": sorted(DIAGNOSTIC_EXCLUSIONS),
        },
    })
    return feature_columns, mapping


def validate_keys(frame: pd.DataFrame, day: str, source: str) -> pd.DataFrame:
    if not {"date", "code"}.issubset(frame.columns):
        raise RuntimeError(f"{source} key columns missing on {day}")
    result = frame.copy()
    result["date"] = result["date"].astype(str)
    result["code"] = result["code"].astype(str).str.zfill(6)
    if set(result["date"]) != {day}:
        raise RuntimeError(f"{source} date column differs on {day}")
    if result.duplicated(["date", "code"]).any():
        raise RuntimeError(f"{source} has duplicate keys on {day}")
    return result


def robust_soft(values: np.ndarray, *, constant_is_error: bool) -> tuple[np.ndarray, dict[str, Any]]:
    array = np.asarray(values, dtype=np.float64)
    finite = np.isfinite(array)
    output = np.full(array.shape, np.nan, dtype=np.float64)
    valid = array[finite]
    telemetry: dict[str, Any] = {"valid_count": int(valid.size)}
    if valid.size == 0:
        telemetry.update(method="all_missing", median=None, scale=None, constant=False)
        return output, telemetry
    median = float(np.median(valid))
    mad = float(np.median(np.abs(valid - median)))
    scale = 1.4826 * mad
    method = "mad"
    if not np.isfinite(scale) or scale == 0.0:
        q25, q75 = np.quantile(valid, [0.25, 0.75], method="linear")
        scale = float((q75 - q25) / 1.349)
        method = "iqr"
    if not np.isfinite(scale) or scale == 0.0:
        scale = float(np.std(valid, ddof=0))
        method = "std"
    if not np.isfinite(scale) or scale == 0.0:
        if constant_is_error:
            raise RuntimeError("valid daily target values are all equal")
        output[finite] = 0.0
        telemetry.update(method="constant", median=median, scale=0.0, constant=True)
        return output, telemetry
    z = (valid - median) / scale
    absolute = np.abs(z)
    compressed = z.copy()
    tail = absolute > 6.0
    compressed[tail] = np.sign(z[tail]) * (
        6.0 + np.log1p(absolute[tail] - 6.0)
    )
    output[finite] = compressed
    telemetry.update(method=method, median=median, scale=scale, constant=False)
    return output, telemetry


def build_trade_sql(day: str, codes: Sequence[str]) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise ValueError(day)
    if not codes or any(not re.fullmatch(r"\d{6}", value) for value in codes):
        raise ValueError("invalid code scope")
    code_sql = ",".join(repr(value) for value in codes)
    entry_start = f"{day} 09:35:00"
    entry_end = f"{day} 09:36:00"
    exit_start = f"{day} 09:45:00"
    exit_end = f"{day} 09:46:00"
    valid = "price > 0 AND qty > 0"
    entry = f"data_time >= '{entry_start}' AND data_time < '{entry_end}' AND {valid}"
    exit_ = f"data_time >= '{exit_start}' AND data_time < '{exit_end}' AND {valid}"
    return (
        "SELECT code, "
        f"SUM(CASE WHEN {entry} THEN CAST(price AS DOUBLE) * CAST(qty AS DOUBLE) ELSE 0.0 END) / "
        f"NULLIF(SUM(CASE WHEN {entry} THEN CAST(qty AS DOUBLE) ELSE 0.0 END), 0.0) AS entry_vwap, "
        f"SUM(CASE WHEN {exit_} THEN CAST(price AS DOUBLE) * CAST(qty AS DOUBLE) ELSE 0.0 END) / "
        f"NULLIF(SUM(CASE WHEN {exit_} THEN CAST(qty AS DOUBLE) ELSE 0.0 END), 0.0) AS exit_vwap, "
        f"SUM(CASE WHEN {entry} THEN 1 ELSE 0 END) AS entry_trade_count, "
        f"SUM(CASE WHEN {exit_} THEN 1 ELSE 0 END) AS exit_trade_count, "
        f"MIN(CASE WHEN {entry} THEN price ELSE NULL END) AS entry_min_price, "
        f"MAX(CASE WHEN {entry} THEN price ELSE NULL END) AS entry_max_price "
        "FROM trade "
        f"WHERE `date` = '{day}' AND code IN ({code_sql}) AND "
        f"((data_time >= '{entry_start}' AND data_time < '{entry_end}') OR "
        f"(data_time >= '{exit_start}' AND data_time < '{exit_end}')) "
        "GROUP BY code ORDER BY code"
    )


def fetch_trades(day: str, codes: Sequence[str], *, l1_io: Any) -> pd.DataFrame:
    frame = l1_io.run_l1_query(
        build_trade_sql(day, codes),
        login_path=os.environ.get("SIRUI_DB_LOGIN_PATH", "l2"),
        database=os.environ.get("SIRUI_DB_NAME", "l2"),
        timeout_s=600,
    )
    expected = {
        "code", "entry_vwap", "exit_vwap", "entry_trade_count", "exit_trade_count",
        "entry_min_price", "entry_max_price",
    }
    if frame.empty:
        return pd.DataFrame(columns=sorted(expected))
    if set(frame.columns) != expected:
        raise RuntimeError(f"trade aggregate columns differ on {day}: {list(frame.columns)}")
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    if frame.duplicated("code").any():
        raise RuntimeError(f"trade aggregate duplicate codes on {day}")
    for column in expected - {"code"}:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame


def fetch_last_marks(day: str, codes: Sequence[str], *, l1_io: Any) -> pd.DataFrame:
    """Find a valuation mark before 09:46 for entered stocks without exit trades."""
    if not codes:
        return pd.DataFrame(columns=["code", "mark_price", "mark_time"])
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or any(
        not re.fullmatch(r"\d{6}", code) for code in codes
    ):
        raise ValueError("invalid valuation query scope")
    code_sql = ",".join(repr(code) for code in codes)
    sql = (
        "SELECT code, data_time AS mark_time, price AS mark_price FROM trade "
        f"WHERE `date` = '{day}' AND code IN ({code_sql}) "
        f"AND data_time >= '{day} 09:35:00' AND data_time < '{day} 09:46:00' "
        "AND price > 0 AND qty > 0 "
        "ORDER BY code, data_time DESC, channel_no DESC, seq DESC"
    )
    frame = l1_io.run_l1_query(
        sql, login_path=os.environ.get("SIRUI_DB_LOGIN_PATH", "l2"),
        database=os.environ.get("SIRUI_DB_NAME", "l2"), timeout_s=600,
    )
    if frame.empty:
        raise RuntimeError(f"entered stocks lack a 09:46 valuation mark on {day}")
    if set(frame.columns) != {"code", "mark_price", "mark_time"}:
        raise RuntimeError(f"valuation columns differ on {day}: {list(frame.columns)}")
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    frame["mark_price"] = pd.to_numeric(frame["mark_price"], errors="coerce")
    marks = frame.drop_duplicates("code", keep="first")
    if set(marks["code"]) != set(codes) or not (
        np.isfinite(marks["mark_price"]) & (marks["mark_price"] > 0)
    ).all():
        raise RuntimeError(f"incomplete 09:46 valuation marks on {day}")
    return marks.reset_index(drop=True)


def verify_trade_aggregate(
    day: str,
    aggregate_row: Mapping[str, Any],
    *,
    l1_io: Any,
    aggregate_trade_vwap: Any,
) -> dict[str, Any]:
    code = str(aggregate_row["code"])
    sql = (
        "SELECT code, channel_no, seq, data_time, price, qty FROM trade "
        f"WHERE `date` = '{day}' AND code = '{code}' AND "
        f"((data_time >= '{day} 09:35:00' AND data_time < '{day} 09:36:00') OR "
        f"(data_time >= '{day} 09:45:00' AND data_time < '{day} 09:46:00')) "
        "ORDER BY channel_no, seq"
    )
    raw = l1_io.run_l1_query(
        sql,
        login_path=os.environ.get("SIRUI_DB_LOGIN_PATH", "l2"),
        database=os.environ.get("SIRUI_DB_NAME", "l2"),
        timeout_s=600,
    )
    if raw.empty:
        raise RuntimeError("aggregate_trade_vwap verification query returned no rows")
    entry = float(aggregate_trade_vwap(raw, day, "09:35:00", "09:36:00"))
    exit_ = float(aggregate_trade_vwap(raw, day, "09:45:00", "09:46:00"))
    sql_entry = float(aggregate_row["entry_vwap"])
    sql_exit = float(aggregate_row["exit_vwap"])
    passed = bool(
        np.isclose(entry, sql_entry, rtol=1e-13, atol=1e-13)
        and np.isclose(exit_, sql_exit, rtol=1e-13, atol=1e-13)
    )
    if not passed:
        raise RuntimeError(
            f"SQL/project VWAP mismatch on {day} {code}: "
            f"entry={sql_entry}/{entry} exit={sql_exit}/{exit_}"
        )
    return {
        "date": day,
        "code": code,
        "sql_entry_vwap": sql_entry,
        "project_aggregate_trade_vwap_entry": entry,
        "sql_exit_vwap": sql_exit,
        "project_aggregate_trade_vwap_exit": exit_,
        "rtol": 1e-13,
        "atol": 1e-13,
        "passed": passed,
    }


def fetch_daily_bars(*, l1_io: Any) -> pd.DataFrame:
    sql = (
        "SELECT order_book_id, `date`, volume, limit_up, limit_down "
        "FROM daily_bar WHERE exchange = 'XSHE' "
        f"AND `date` BETWEEN '{TRAIN_START}' AND '{VALID_END}' "
        "ORDER BY `date`, order_book_id"
    )
    frame = l1_io.run_l1_query(sql, timeout_s=600)
    required = {"order_book_id", "date", "volume", "limit_up", "limit_down"}
    if set(frame.columns) != required:
        raise RuntimeError(f"daily_bar columns differ: {list(frame.columns)}")
    frame = frame.rename(columns={"order_book_id": "code"})
    frame["code"] = (
        frame["code"].astype(str).str.replace(r"\.(XSHE|XSHG)$", "", regex=True).str.zfill(6)
    )
    frame["date"] = frame["date"].astype(str)
    for column in ("volume", "limit_up", "limit_down"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    if frame.duplicated(["date", "code"]).any():
        raise RuntimeError("daily_bar has duplicate date/code keys")
    return frame.set_index(["date", "code"]).sort_index()


def read_factor_day(
    day: str,
    paths: Mapping[str, Path],
    feature_mapping: Sequence[Mapping[str, Any]],
) -> tuple[pd.DataFrame, dict[str, int]]:
    by_source: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in feature_mapping:
        if "source" in item:
            by_source[str(item["source"])].append(item)
    frames: list[pd.DataFrame] = []
    source_rows: dict[str, int] = {}
    for source in ("old", "cancel_buy", "cancel_sell", "depth"):
        items = by_source[source]
        columns = ["date", "code", *[str(item["original_column"]) for item in items]]
        frame = pd.read_parquet(paths[source], columns=columns)
        frame = validate_keys(frame, day, source)
        frame = frame.rename(columns={
            str(item["original_column"]): str(item["model_column"]) for item in items
        })
        source_rows[source] = len(frame)
        frames.append(frame)
    merged = frames[0]
    for frame in frames[1:]:
        merged = merged.merge(frame, on=["date", "code"], how="inner", validate="one_to_one")
    merged = merged.sort_values("code", kind="mergesort").reset_index(drop=True)
    return merged, source_rows


def daily_rank_ic(scores: np.ndarray, targets: np.ndarray) -> float:
    from scipy.stats import rankdata

    valid = np.isfinite(scores) & np.isfinite(targets)
    if valid.sum() < 2:
        return float("nan")
    x = scores[valid]
    y = targets[valid]
    if np.all(x == x[0]) or np.all(y == y[0]):
        return float("nan")
    xr = rankdata(x, method="average")
    yr = rankdata(y, method="average")
    return float(np.corrcoef(xr, yr)[0, 1])


def selected_mask(scores: np.ndarray, q: float, *, highest: bool) -> np.ndarray:
    n = int(scores.size)
    count = int(math.ceil(q * n))
    if count <= 0:
        return np.zeros(n, dtype=bool)
    if highest:
        boundary = np.partition(scores, n - count)[n - count]
        return scores >= boundary
    boundary = np.partition(scores, count - 1)[count - 1]
    return scores <= boundary


def portfolio_leg(
    scores: np.ndarray,
    raw_returns: np.ndarray,
    entry_valid: np.ndarray,
    blocked: np.ndarray,
    mark_returns: np.ndarray,
    q: float,
    *,
    highest: bool,
) -> tuple[float, int, int, int]:
    picked = selected_mask(scores, q, highest=highest)
    filled = picked & entry_valid & ~blocked
    exit_missing = filled & ~np.isfinite(raw_returns)
    if np.any(exit_missing & ~np.isfinite(mark_returns)):
        raise RuntimeError("entered position lacks a 09:46 valuation mark")
    outcomes = np.where(np.isfinite(raw_returns), raw_returns, mark_returns)
    value = float(np.sum(outcomes[filled]) / picked.sum()) if picked.any() else 0.0
    return value, int(picked.sum()), int(filled.sum()), int(exit_missing.sum())


def sharpe(values: Sequence[float]) -> float:
    array = np.asarray(values, dtype=np.float64)
    if array.size < 2:
        return float("nan")
    deviation = float(np.std(array, ddof=1))
    if deviation == 0.0 or not np.isfinite(deviation):
        return float("nan")
    return float(np.sqrt(252.0) * np.mean(array) / deviation)


class PerRoundEvaluator:
    order = 20
    before_iteration = False

    def __init__(
        self,
        *,
        valid_dates: np.ndarray,
        target: np.ndarray,
        raw_return: np.ndarray,
        rank_base: np.ndarray,
        entry_valid: np.ndarray,
        mark_returns: np.ndarray,
        no_long: np.ndarray,
        no_short: np.ndarray,
        train_started: float,
        progress_path: Path,
    ) -> None:
        self.valid_dates = valid_dates
        self.target = target
        self.raw_return = raw_return
        self.rank_base = rank_base
        self.entry_valid = entry_valid
        self.mark_returns = mark_returns
        self.no_long = no_long
        self.no_short = no_short
        self.train_started = train_started
        self.progress_path = progress_path
        self.round_rows: list[dict[str, Any]] = []
        self.daily_rows: list[dict[str, Any]] = []
        self.callback_seconds = 0.0
        self.prediction_snapshots: dict[int, np.ndarray] = {}
        self.last_prediction = np.empty(0)
        self.unique_dates = tuple(sorted(set(valid_dates.tolist())))
        self.indices = {day: np.flatnonzero(valid_dates == day) for day in self.unique_dates}

    def __call__(self, env: Any) -> None:
        started = time.perf_counter()
        iteration = int(env.iteration) + 1
        prediction = np.asarray(
            env.model._Booster__inner_predict(data_idx=1), dtype=np.float64
        ).copy()
        self.last_prediction = prediction
        if iteration in {1, 100, 500, 1000}:
            self.prediction_snapshots[iteration] = prediction.copy()
        day_mse: list[float] = []
        day_rankic: list[float] = []
        long_returns: list[float] = []
        short_returns: list[float] = []
        ls_returns: list[float] = []
        for day in self.unique_dates:
            idx = self.indices[day]
            valid_label = np.isfinite(self.target[idx])
            mse = float(np.mean((prediction[idx][valid_label] - self.target[idx][valid_label]) ** 2))
            rank_ic = daily_rank_ic(prediction[idx], self.target[idx])
            eligible_idx = idx[self.rank_base[idx] & np.isfinite(prediction[idx])]
            scores = prediction[eligible_idx]
            returns = self.raw_return[eligible_idx]
            entry_valid = self.entry_valid[eligible_idx]
            marks = self.mark_returns[eligible_idx]
            long_ret, long_selected, long_after_gate, long_missing = portfolio_leg(
                scores, returns, entry_valid, self.no_long[eligible_idx], marks, 0.20, highest=True
            )
            short_underlying, short_selected, short_after_gate, short_missing = portfolio_leg(
                scores, returns, entry_valid, self.no_short[eligible_idx], marks, 0.20, highest=False
            )
            ls_long, ls_long_selected, ls_long_after, ls_long_missing = portfolio_leg(
                scores, returns, entry_valid, self.no_long[eligible_idx], marks, 0.10, highest=True
            )
            ls_short, ls_short_selected, ls_short_after, ls_short_missing = portfolio_leg(
                scores, returns, entry_valid, self.no_short[eligible_idx], marks, 0.10, highest=False
            )
            long_value = long_ret
            short_value = -short_underlying
            ls_value = ls_long - ls_short
            day_mse.append(mse)
            day_rankic.append(rank_ic)
            long_returns.append(long_value)
            short_returns.append(short_value)
            ls_returns.append(ls_value)
            self.daily_rows.append({
                "iteration": iteration,
                "date": day,
                "mse": mse,
                "rank_ic": rank_ic,
                "rank_base_count": int(eligible_idx.size),
                "pure_long_return": long_value,
                "pure_short_return": short_value,
                "long_short_return": ls_value,
                "long_selected_before_gate": long_selected,
                "long_selected_after_gate": long_after_gate,
                "long_missing_label_count": long_missing,
                "short_selected_before_gate": short_selected,
                "short_selected_after_gate": short_after_gate,
                "short_missing_label_count": short_missing,
                "ls_long_selected_before_gate": ls_long_selected,
                "ls_long_selected_after_gate": ls_long_after,
                "ls_long_missing_label_count": ls_long_missing,
                "ls_short_selected_before_gate": ls_short_selected,
                "ls_short_selected_after_gate": ls_short_after,
                "ls_short_missing_label_count": ls_short_missing,
            })
        valid_rankic = np.isfinite(day_rankic)
        row = {
            "iteration": iteration,
            "validation_daily_equal_mse": float(np.mean(day_mse)),
            "validation_mean_rank_ic": float(np.mean(np.asarray(day_rankic)[valid_rankic])) if np.any(valid_rankic) else float("nan"),
            "validation_rank_ic_valid_days": int(np.sum(valid_rankic)),
            "pure_long_sharpe": sharpe(long_returns),
            "pure_short_sharpe": sharpe(short_returns),
            "long_short_sharpe": sharpe(ls_returns),
            "elapsed_train_call_seconds": time.perf_counter() - self.train_started,
        }
        callback = time.perf_counter() - started
        self.callback_seconds += callback
        row["evaluation_callback_seconds"] = callback
        row["evaluation_callback_cumulative_seconds"] = self.callback_seconds
        self.round_rows.append(row)
        if iteration == 1 or iteration % 10 == 0:
            write_json(self.progress_path, {
                "status": "training",
                "iteration": iteration,
                "requested_iterations": ROUNDS,
                "elapsed_train_call_seconds": row["elapsed_train_call_seconds"],
                "evaluation_callback_cumulative_seconds": self.callback_seconds,
                "updated_at": datetime.now().astimezone().isoformat(),
            })
        if iteration == 1 or iteration % 100 == 0:
            print(
                f"iteration={iteration} train_elapsed={row['elapsed_train_call_seconds']:.3f}s "
                f"eval_cumulative={self.callback_seconds:.3f}s "
                f"mse={row['validation_daily_equal_mse']:.8f} "
                f"rankic={row['validation_mean_rank_ic']:.8f}",
                flush=True,
            )


def source_identity(paths: Mapping[str, Mapping[str, Path]], dates: Sequence[str]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for source, values in paths.items():
        records = [
            {
                "date": day,
                "path": str(values[day]),
                "logical_bytes": values[day].stat().st_size,
                "mtime_ns": values[day].stat().st_mtime_ns,
            }
            for day in dates
        ]
        result[source] = {
            "files": records,
            "file_count": len(records),
            "logical_bytes": sum(item["logical_bytes"] for item in records),
            "identity_sha256": sha256_json(records),
        }
    markers = [
        CANCEL_ROOT / "_IMPORT_VERIFIED",
        CANCEL_ROOT / "TRANSFER_MANIFEST.json",
        CANCEL_ROOT / "buy/panel/run_manifest.json",
        CANCEL_ROOT / "sell/panel/run_manifest.json",
        DEPTH_ROOT / "_IMPORT_VERIFIED",
        DEPTH_ROOT / "TRANSFER_MANIFEST.json",
        DEPTH_ROOT / "panel/run_manifest.json",
    ]
    result["source_markers"] = [
        {"path": str(path), "logical_bytes": path.stat().st_size, "sha256": sha256_file(path)}
        for path in markers
    ]
    return result


def git_output(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], text=True, stderr=subprocess.STDOUT
    ).strip()


def dependency_identity(repo: Path, script: Path) -> dict[str, Any]:
    package_root = repo / "因子/algobench/src/algobench"
    dependency_paths = [
        script,
        repo / "scripts/run_guarded.py",
        package_root / "anchors/l1_io.py",
        package_root / "intraday_labels.py",
        package_root / "ml/tree_models.py",
    ]
    try:
        import snapshot.io
        dependency_paths.append(Path(snapshot.io.__file__).resolve())
    except Exception:
        pass
    return {
        "repo_revision": git_output(repo, "rev-parse", "HEAD"),
        "repo_status": git_output(repo, "status", "--short", "--branch"),
        "files": [
            {"path": str(path), "logical_bytes": path.stat().st_size, "sha256": sha256_file(path)}
            for path in dependency_paths
        ],
    }


def validate_cgroup_budget(task: Path, parent: Path) -> dict[str, Any]:
    task_state = cgroup_snapshot(task)
    parent_state = cgroup_snapshot(parent)
    task_max = task_state["memory_max"]
    task_high = task_state["memory_high"]
    if task_max is None:
        raise RuntimeError("guarded task must expose finite memory.max")
    if task_max != 100 * GIB:
        raise RuntimeError(f"task memory.max differs from the 100 GiB guard: {task_max}")
    if task_high is not None and task_high > task_max - 8 * GIB:
        raise RuntimeError("task memory.high must leave at least 8 GiB below task memory.max")
    parent_current = int(parent_state["memory_current"] or 0)
    task_current = int(task_state["memory_current"] or 0)
    other_current = max(0, parent_current - task_current)
    for name in ("memory_high", "memory_max"):
        limit = parent_state[name]
        if limit is not None and other_current + task_max > limit - 8 * GIB:
            raise RuntimeError(
                f"unsafe parent {name}: other={other_current} task_max={task_max} limit={limit}"
            )
    return {"task": task_state, "parent": parent_state, "other_parent_bytes": other_current}


def plot_outputs(round_frame: pd.DataFrame, resource_frame: pd.DataFrame, output_root: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    figure, axes = plt.subplots(3, 2, figsize=(13, 12), constrained_layout=True)
    series = [
        ("validation_daily_equal_mse", "Daily-equal MSE"),
        ("validation_mean_rank_ic", "Mean daily RankIC"),
        ("pure_long_sharpe", "Pure Long Sharpe"),
        ("pure_short_sharpe", "Pure Short Sharpe"),
        ("long_short_sharpe", "Long-Short Sharpe"),
        ("evaluation_callback_cumulative_seconds", "Cumulative evaluation seconds"),
    ]
    for axis, (column, title) in zip(axes.flat, series, strict=True):
        axis.plot(round_frame["iteration"], round_frame[column], linewidth=1)
        axis.set_title(title)
        axis.set_xlabel("Iteration")
        axis.grid(alpha=0.25)
    figure.savefig(output_root / "validation_effect_curve.png", dpi=150)
    plt.close(figure)

    elapsed = resource_frame["monotonic_seconds"] - resource_frame["monotonic_seconds"].iloc[0]
    figure, axes = plt.subplots(3, 1, figsize=(13, 10), constrained_layout=True)
    axes[0].plot(elapsed, resource_frame["task_memory_current"] / GIB, label="task cgroup")
    axes[0].plot(elapsed, resource_frame["process_tree_rss"] / GIB, label="process tree RSS")
    axes[0].set_ylabel("GiB")
    axes[0].legend()
    cpu_seconds = (resource_frame["task_cpu_usage_usec"] - resource_frame["task_cpu_usage_usec"].iloc[0]) / 1e6
    axes[1].plot(elapsed, cpu_seconds)
    axes[1].set_ylabel("cumulative CPU seconds")
    axes[2].plot(elapsed, resource_frame["task_memory_anon"] / GIB, label="anon")
    axes[2].plot(elapsed, resource_frame["task_memory_file"] / GIB, label="file")
    axes[2].plot(elapsed, resource_frame["task_memory_shmem"] / GIB, label="shmem")
    axes[2].set_ylabel("GiB")
    axes[2].set_xlabel("Business elapsed seconds")
    axes[2].legend()
    for axis in axes:
        axis.grid(alpha=0.25)
    figure.savefig(output_root / "resource_usage.png", dpi=150)
    plt.close(figure)


def directory_size(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    repo = Path(config["repo_root"]).resolve()
    control_root = Path(config["control_root"]).resolve()
    output_root = Path(config["output_root"]).resolve()
    progress_path = control_root / "progress.json"
    control_root.mkdir(parents=True, exist_ok=True)
    if output_root.exists() and any(output_root.iterdir()):
        raise RuntimeError(f"immutable output directory is not empty: {output_root}")
    output_root.mkdir(parents=True, exist_ok=True)
    package_src = repo / "因子/algobench/src"
    sys.path.insert(0, str(package_src))
    from algobench.anchors import l1_io
    from algobench.intraday_labels import aggregate_trade_vwap
    import lightgbm as lgb

    task_cgroup, parent_cgroup = cgroup_paths()
    budget = validate_cgroup_budget(task_cgroup, parent_cgroup)
    write_json(output_root / "cgroup_start.json", budget)
    sampler = ResourceSampler(
        control_root / "resource_samples.parquet",
        task_cgroup=task_cgroup,
        parent_cgroup=parent_cgroup,
    )
    sampler.start()
    process_started = time.perf_counter()
    process_cpu_start = read_kv(task_cgroup / "cpu.stat").get("usage_usec", 0)
    timings = Timings()
    status = "failed"
    try:
        write_json(progress_path, {
            "status": "preparing",
            "updated_at": datetime.now().astimezone().isoformat(),
        })
        environment = {
            "hostname": platform.node(),
            "user": os.environ.get("USER"),
            "python_executable": sys.executable,
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "packages": {
                name: importlib.metadata.version(name)
                for name in ("lightgbm", "numpy", "pandas", "pyarrow", "psutil", "scipy", "matplotlib")
            },
            "thread_environment": {
                name: os.environ.get(name)
                for name in (
                    "OMP_NUM_THREADS", "OMP_THREAD_LIMIT", "OPENBLAS_NUM_THREADS",
                    "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "BLIS_NUM_THREADS",
                )
            },
        }
        write_json(output_root / "environment.json", environment)
        write_json(output_root / "code_identity.json", dependency_identity(repo, Path(__file__).resolve()))

        sampler.set_stage("data_read_and_label_prepare")
        with timings.add("date_inventory_seconds"):
            train_dates, valid_dates, input_paths = enumerate_inputs()
        all_dates = train_dates + valid_dates
        with timings.add("feature_mapping_seconds"):
            sample = {name: values[valid_dates[-1]] for name, values in input_paths.items()}
            feature_columns, feature_mapping = exact_feature_mapping(sample)
        write_json(output_root / "feature_mapping_328.json", feature_mapping)
        identity = source_identity(input_paths, all_dates)
        identity["cache"] = {
            "status": "not_used",
            "reason": "recompute against the verified factor panels and source trade queries",
            "system_cache_cleared": False,
        }
        write_json(output_root / "input_inventory.json", identity)

        with timings.add("daily_bar_read_seconds"):
            daily_bars = fetch_daily_bars(l1_io=l1_io)

        train_x_parts: list[np.ndarray] = []
        train_y_parts: list[np.ndarray] = []
        train_date_parts: list[np.ndarray] = []
        validation_x_parts: list[np.ndarray] = []
        validation_target_parts: list[np.ndarray] = []
        validation_return_parts: list[np.ndarray] = []
        validation_date_parts: list[np.ndarray] = []
        validation_code_parts: list[np.ndarray] = []
        validation_entry_parts: list[np.ndarray] = []
        validation_entry_valid_parts: list[np.ndarray] = []
        validation_mark_return_parts: list[np.ndarray] = []
        validation_no_long_parts: list[np.ndarray] = []
        validation_no_short_parts: list[np.ndarray] = []
        day_audits: list[dict[str, Any]] = []
        transform_telemetry: list[dict[str, Any]] = []
        trade_aggregate_check: dict[str, Any] | None = None

        for position, day in enumerate(all_dates, start=1):
            with timings.add("factor_parquet_read_seconds"):
                merged, source_rows = read_factor_day(
                    day,
                    {name: values[day] for name, values in input_paths.items()},
                    feature_mapping,
                )
            n_intersection = len(merged)
            codes = merged["code"].astype(str).tolist()
            with timings.add("label_trade_query_seconds"):
                trades = fetch_trades(day, codes, l1_io=l1_io)
                if trade_aggregate_check is None:
                    candidates = trades[
                        np.isfinite(trades["entry_vwap"])
                        & np.isfinite(trades["exit_vwap"])
                    ]
                    if not candidates.empty:
                        trade_aggregate_check = verify_trade_aggregate(
                            day,
                            candidates.iloc[0].to_dict(),
                            l1_io=l1_io,
                            aggregate_trade_vwap=aggregate_trade_vwap,
                        )
            with timings.add("alignment_standardization_matrix_seconds"):
                labels = pd.DataFrame({"code": codes}).merge(
                    trades, on="code", how="left", validate="one_to_one"
                )
                day_bars = daily_bars.loc[day].reindex(codes).reset_index()
                day_bars.insert(0, "date", day)
                bars = day_bars
                labels = labels.merge(
                    bars[["code", "volume", "limit_up", "limit_down"]],
                    on="code", how="left", validate="one_to_one",
                )
                entry = labels["entry_vwap"].to_numpy(dtype=np.float64)
                exit_ = labels["exit_vwap"].to_numpy(dtype=np.float64)
                volume = labels["volume"].to_numpy(dtype=np.float64)
                suspended = ~(np.isfinite(volume) & (volume > 0))
                entry_valid = np.isfinite(entry) & (entry > 0)
                exit_valid = np.isfinite(exit_) & (exit_ > 0)
                label_valid = ~suspended & entry_valid & exit_valid
                raw_return = np.full(n_intersection, np.nan, dtype=np.float64)
                raw_return[label_valid] = exit_[label_valid] / entry[label_valid] - 1.0
                mark_return = np.full(n_intersection, np.nan, dtype=np.float64)
                if day in valid_dates:
                    missing_exit = entry_valid & ~exit_valid
                    missing_codes = np.asarray(codes)[missing_exit].tolist()
                    if missing_codes:
                        last_marks = fetch_last_marks(day, missing_codes, l1_io=l1_io)
                        mark_price = last_marks.set_index("code")["mark_price"].reindex(codes).to_numpy(dtype=float)
                        mark_return[missing_exit] = mark_price[missing_exit] / entry[missing_exit] - 1.0
                minimum_valid = max(1000, int(math.ceil(0.5 * n_intersection)))
                if int(label_valid.sum()) < minimum_valid:
                    raise RuntimeError(
                        f"label completeness failed on {day}: valid={label_valid.sum()} "
                        f"required={minimum_valid} intersection={n_intersection}"
                    )
                target, target_info = robust_soft(raw_return, constant_is_error=True)

                raw_x = merged.loc[:, feature_columns].to_numpy(dtype=np.float64, copy=True)
                transformed_columns: list[np.ndarray] = []
                methods: dict[str, int] = defaultdict(int)
                constants = 0
                for column_index in range(raw_x.shape[1]):
                    transformed, info = robust_soft(raw_x[:, column_index], constant_is_error=False)
                    transformed_columns.append(transformed.astype(np.float32, copy=False))
                    methods[str(info["method"])] += 1
                    constants += int(bool(info["constant"]))
                x_day = np.column_stack(transformed_columns).astype(np.float32, copy=False)
                if x_day.shape != (n_intersection, EXPECTED_FEATURES):
                    raise RuntimeError(f"matrix shape differs on {day}: {x_day.shape}")

                entry_min = labels["entry_min_price"].to_numpy(dtype=np.float64)
                entry_max = labels["entry_max_price"].to_numpy(dtype=np.float64)
                limit_up = labels["limit_up"].to_numpy(dtype=np.float64)
                limit_down = labels["limit_down"].to_numpy(dtype=np.float64)
                no_long = (
                    entry_valid & np.isfinite(limit_up) &
                    (entry_min >= limit_up - 0.005) & (entry_max <= limit_up + 0.005)
                )
                no_short = (
                    entry_valid & np.isfinite(limit_down) &
                    (entry_min >= limit_down - 0.005) & (entry_max <= limit_down + 0.005)
                )
                rank_base = np.ones(n_intersection, dtype=bool)
                day_audits.append({
                    "date": day,
                    "role": "train" if day in train_dates else "validation",
                    "source_rows": source_rows,
                    "factor_intersection_rows": n_intersection,
                    "suspended_or_missing_daily_bar": int(suspended.sum()),
                    "entry_valid": int(entry_valid.sum()),
                    "exit_valid": int(exit_valid.sum()),
                    "valid_labels": int(label_valid.sum()),
                    "minimum_required_valid_labels": minimum_valid,
                    "rank_base_count": int(rank_base.sum()),
                    "no_long_count": int(no_long.sum()),
                    "no_short_count": int(no_short.sum()),
                })
                transform_telemetry.append({
                    "date": day,
                    "feature_methods": dict(methods),
                    "constant_feature_count": constants,
                    "target_method": target_info["method"],
                    "target_scale": target_info["scale"],
                })
                if day in train_dates:
                    train_x_parts.append(x_day[label_valid])
                    train_y_parts.append(target[label_valid].astype(np.float32, copy=False))
                    train_date_parts.append(np.full(int(label_valid.sum()), day, dtype="U10"))
                else:
                    validation_x_parts.append(x_day)
                    validation_target_parts.append(target.astype(np.float32, copy=False))
                    validation_return_parts.append(raw_return)
                    validation_date_parts.append(np.full(n_intersection, day, dtype="U10"))
                    validation_code_parts.append(np.asarray(codes, dtype="U6"))
                    validation_entry_parts.append(rank_base)
                    validation_entry_valid_parts.append(entry_valid)
                    validation_mark_return_parts.append(mark_return)
                    validation_no_long_parts.append(no_long)
                    validation_no_short_parts.append(no_short)
            if position == 1 or position % 10 == 0 or position == len(all_dates):
                write_json(progress_path, {
                    "status": "preparing",
                    "completed_dates": position,
                    "total_dates": len(all_dates),
                    "last_completed_date": day,
                    "updated_at": datetime.now().astimezone().isoformat(),
                })
                print(f"prepared_date={day} completed={position}/{len(all_dates)}", flush=True)

        with timings.add("matrix_concatenation_and_weights_seconds"):
            train_x = np.vstack(train_x_parts)
            train_y = np.concatenate(train_y_parts)
            train_row_dates = np.concatenate(train_date_parts)
            valid_x = np.vstack(validation_x_parts)
            valid_target = np.concatenate(validation_target_parts).astype(np.float64)
            valid_raw_return = np.concatenate(validation_return_parts)
            valid_row_dates = np.concatenate(validation_date_parts)
            valid_codes = np.concatenate(validation_code_parts)
            valid_entry = np.concatenate(validation_entry_parts)
            valid_no_long = np.concatenate(validation_no_long_parts)
            valid_no_short = np.concatenate(validation_no_short_parts)
            counts = pd.Series(train_row_dates).value_counts().to_dict()
            train_weight = np.asarray([1.0 / counts[day] for day in train_row_dates], dtype=np.float64)
            train_weight /= float(np.mean(train_weight))
            if not np.isclose(np.mean(train_weight), 1.0, rtol=0, atol=1e-12):
                raise RuntimeError("training weights do not have mean one")
        pd.DataFrame(day_audits).to_parquet(output_root / "daily_input_audit.parquet", index=False)
        pd.DataFrame(transform_telemetry).to_parquet(
            output_root / "daily_transform_telemetry.parquet", index=False
        )
        if trade_aggregate_check is None:
            raise RuntimeError("no stock-day was available for aggregate_trade_vwap verification")
        write_json(output_root / "trade_vwap_consistency.json", trade_aggregate_check)
        write_json(output_root / "dataset_summary.json", {
            "train_dates": train_dates,
            "validation_dates": valid_dates,
            "train_date_count": len(train_dates),
            "validation_date_count": len(valid_dates),
            "feature_count": EXPECTED_FEATURES,
            "train_rows": int(train_x.shape[0]),
            "validation_factor_intersection_rows": int(valid_x.shape[0]),
            "validation_valid_label_rows": int(np.isfinite(valid_target).sum()),
            "validation_rank_base_rows": int(valid_entry.sum()),
            "train_matrix_dtype": str(train_x.dtype),
            "validation_matrix_dtype": str(valid_x.dtype),
            "train_weight_mean": float(np.mean(train_weight)),
            "train_weight_min": float(np.min(train_weight)),
            "train_weight_max": float(np.max(train_weight)),
            "large_matrix_cache": None,
            "large_matrix_cache_logical_bytes": 0,
        })

        parameters = {
            "boosting_type": "gbdt",
            "objective": "regression_l2",
            "metric": "None",
            "device_type": "cpu",
            "use_quantized_grad": False,
            "deterministic": True,
            "force_col_wise": True,
            "force_row_wise": False,
            "learning_rate": 0.05,
            "num_leaves": 31,
            "max_depth": 7,
            "min_data_in_leaf": 1000,
            "max_bin": 255,
            "feature_fraction": 0.8,
            "bagging_fraction": 0.7,
            "bagging_freq": 1,
            "lambda_l1": 1.0,
            "lambda_l2": 1.0,
            "min_sum_hessian_in_leaf": 0.001,
            "min_gain_to_split": 0.0,
            "feature_pre_filter": False,
            "use_missing": True,
            "zero_as_missing": False,
            "boost_from_average": True,
            "num_threads": 8,
            "seed": SEED,
            "data_random_seed": SEED,
            "feature_fraction_seed": SEED,
            "bagging_seed": SEED,
            "verbosity": 1,
        }
        dataset_params = {
            "device_type": "cpu",
            "max_bin": 255,
            "data_random_seed": SEED,
            "bin_construct_sample_cnt": int(train_x.shape[0]),
            "feature_pre_filter": False,
            "use_missing": True,
            "zero_as_missing": False,
            "num_threads": 8,
        }
        write_json(output_root / "requested_parameters.json", {
            "parameters": parameters,
            "dataset_parameters": dataset_params,
            "num_boost_round": ROUNDS,
            "early_stopping": False,
        })

        sampler.set_stage("dataset_construct_and_binning")
        with timings.add("lightgbm_dataset_construct_and_binning_seconds"):
            train_set = lgb.Dataset(
                train_x, label=train_y, weight=train_weight,
                feature_name=feature_columns, free_raw_data=False, params=dataset_params,
            )
            train_set.construct()
            valid_set = lgb.Dataset(
                valid_x,
                label=np.zeros(valid_x.shape[0], dtype=np.float32),
                reference=train_set,
                free_raw_data=False,
                params=dataset_params,
            )
            valid_set.construct()

        sampler.set_stage("lightgbm_train_with_per_round_evaluation")
        train_cpu_before = read_kv(task_cgroup / "cpu.stat").get("usage_usec", 0)
        train_wall_start = time.perf_counter()
        evaluator = PerRoundEvaluator(
            valid_dates=valid_row_dates,
            target=valid_target,
            raw_return=valid_raw_return,
            rank_base=valid_entry,
            entry_valid=np.concatenate(validation_entry_valid_parts),
            mark_returns=np.concatenate(validation_mark_return_parts),
            no_long=valid_no_long,
            no_short=valid_no_short,
            train_started=train_wall_start,
            progress_path=progress_path,
        )
        model = lgb.train(
            params=parameters,
            train_set=train_set,
            num_boost_round=ROUNDS,
            valid_sets=[valid_set],
            valid_names=["validation_all_factor_intersection"],
            callbacks=[evaluator],
        )
        train_wall_seconds = time.perf_counter() - train_wall_start
        train_cpu_after = read_kv(task_cgroup / "cpu.stat").get("usage_usec", 0)
        actual_rounds = int(model.current_iteration())
        if actual_rounds <= 0 or actual_rounds > ROUNDS:
            raise RuntimeError(f"invalid actual LightGBM rounds: {actual_rounds}")

        sampler.set_stage("post_train_prediction_verification")
        prediction_checks: list[dict[str, Any]] = []
        with timings.add("post_train_prediction_verification_seconds"):
            checkpoints = sorted({1, min(100, actual_rounds), min(500, actual_rounds), actual_rounds})
            for checkpoint in checkpoints:
                direct = np.asarray(
                    model.predict(valid_x, num_iteration=checkpoint, num_threads=8),
                    dtype=np.float64,
                )
                cached = (
                    evaluator.prediction_snapshots.get(checkpoint)
                    if checkpoint != actual_rounds
                    else evaluator.last_prediction
                )
                if cached is None or cached.size != direct.size:
                    raise RuntimeError(f"missing cached validation prediction at {checkpoint}")
                maximum = float(np.max(np.abs(direct - cached)))
                passed = bool(np.allclose(direct, cached, rtol=1e-12, atol=1e-12))
                prediction_checks.append({
                    "iteration": checkpoint,
                    "max_abs_difference": maximum,
                    "allclose_rtol_1e_12_atol_1e_12": passed,
                })
                if not passed:
                    raise RuntimeError(f"cached/direct prediction mismatch at {checkpoint}: {maximum}")
        write_json(output_root / "prediction_consistency.json", prediction_checks)

        sampler.set_stage("save_model_and_results")
        save_started = time.perf_counter()
        model.save_model(str(output_root / "lightgbm_booster.txt"), num_iteration=actual_rounds)
        round_frame = pd.DataFrame(evaluator.round_rows)
        daily_frame = pd.DataFrame(evaluator.daily_rows)
        round_frame.to_parquet(output_root / "per_round_metrics.parquet", index=False)
        daily_frame.to_parquet(output_root / "per_round_daily_metrics.parquet", index=False)
        pd.DataFrame({
            "date": valid_row_dates,
            "code": valid_codes,
            "target_standardized": valid_target,
            "raw_return": valid_raw_return,
            "entry_eligible": valid_entry,
            "entry_valid": np.concatenate(validation_entry_valid_parts),
            "mark_return": np.concatenate(validation_mark_return_parts),
            "no_long": valid_no_long,
            "no_short": valid_no_short,
            "prediction": evaluator.last_prediction,
        }).to_parquet(output_root / "final_validation_predictions.parquet", index=False)
        write_json(output_root / "effective_parameters.json", {
            "booster_params": dict(model.params),
            "num_boost_round_argument": ROUNDS,
            "actual_rounds": actual_rounds,
            "early_stopping_used": False,
        })
        timings.values["model_and_result_save_seconds"] += time.perf_counter() - save_started

        sampler.set_stage("plot_and_report")
        resource_frame = pd.DataFrame(sampler.samples)
        with timings.add("plot_and_report_seconds"):
            plot_outputs(round_frame, resource_frame, output_root)
        sampler.set_stage("finalize")
        sampler.stop()
        resource_frame = pd.read_parquet(control_root / "resource_samples.parquet")
        resource_frame.to_parquet(output_root / "resource_samples.parquet", index=False)

        train_cpu_seconds = (train_cpu_after - train_cpu_before) / 1e6
        process_cpu_end = read_kv(task_cgroup / "cpu.stat").get("usage_usec", 0)
        business_wall_seconds = time.perf_counter() - process_started
        full_cpu_seconds = (process_cpu_end - process_cpu_start) / 1e6
        train_samples = resource_frame[
            resource_frame["stage"].eq("lightgbm_train_with_per_round_evaluation")
        ]
        events_start = budget["task"]["memory_events"]
        final_cgroup = cgroup_snapshot(task_cgroup)
        cpu_start = budget["task"]["cpu_stat"]
        cpu_end = final_cgroup["cpu_stat"]
        hundred_rounds: list[dict[str, Any]] = []
        previous_elapsed = 0.0
        for end_round in range(100, actual_rounds + 1, 100):
            elapsed = float(round_frame.loc[round_frame["iteration"].eq(end_round), "elapsed_train_call_seconds"].iloc[0])
            hundred_rounds.append({
                "round_start": end_round - 99,
                "round_end": end_round,
                "wall_seconds": elapsed - previous_elapsed,
            })
            previous_elapsed = elapsed
        if actual_rounds % 100:
            elapsed = float(round_frame.iloc[-1]["elapsed_train_call_seconds"])
            hundred_rounds.append({
                "round_start": actual_rounds - actual_rounds % 100 + 1,
                "round_end": actual_rounds,
                "wall_seconds": elapsed - previous_elapsed,
            })
        summary = {
            "status": "complete",
            "requested_rounds": ROUNDS,
            "actual_rounds": actual_rounds,
            "early_termination": actual_rounds < ROUNDS,
            "early_termination_reason": (
                "LightGBM stopped because it could not continue effective splitting"
                if actual_rounds < ROUNDS else None
            ),
            "timings_seconds": {
                **dict(timings.values),
                "data_read_and_label_prepare": (
                    timings.values["date_inventory_seconds"]
                    + timings.values["feature_mapping_seconds"]
                    + timings.values["daily_bar_read_seconds"]
                    + timings.values["factor_parquet_read_seconds"]
                    + timings.values["label_trade_query_seconds"]
                ),
                "alignment_standardization_matrix": (
                    timings.values["alignment_standardization_matrix_seconds"]
                    + timings.values["matrix_concatenation_and_weights_seconds"]
                ),
                "lightgbm_dataset_construct_and_binning": timings.values["lightgbm_dataset_construct_and_binning_seconds"],
                "train_call_total": train_wall_seconds,
                "train_internal_per_round_evaluation": evaluator.callback_seconds,
                "train_call_minus_evaluation_including_framework_overhead": train_wall_seconds - evaluator.callback_seconds,
                "post_train_prediction_verification": timings.values["post_train_prediction_verification_seconds"],
                "model_and_result_save": timings.values["model_and_result_save_seconds"],
                "whole_business_flow": business_wall_seconds,
            },
            "resources": {
                "train_cpu_seconds": train_cpu_seconds,
                "train_average_equivalent_cores": train_cpu_seconds / train_wall_seconds,
                "whole_flow_cpu_seconds": full_cpu_seconds,
                "whole_flow_average_equivalent_cores": full_cpu_seconds / business_wall_seconds,
                "train_sampled_peak_task_cgroup_memory_bytes": int(train_samples["task_memory_current"].max()),
                "train_sampled_peak_process_tree_rss_bytes": int(train_samples["process_tree_rss"].max()),
                "whole_flow_memory_peak_cgroup_bytes": final_cgroup["memory_peak"],
                "whole_flow_sampled_peak_process_tree_rss_bytes": int(resource_frame["process_tree_rss"].max()),
                "cpu_event_delta": {
                    key: int(cpu_end.get(key, 0) - cpu_start.get(key, 0))
                    for key in set(cpu_start) | set(cpu_end)
                },
                "memory_event_delta": {
                    key: int(final_cgroup["memory_events"].get(key, 0) - events_start.get(key, 0))
                    for key in set(events_start) | set(final_cgroup["memory_events"])
                },
                "final_task_cgroup": final_cgroup,
            },
            "per_100_round_wall_seconds": hundred_rounds,
            "evaluation_share_of_train_call": evaluator.callback_seconds / train_wall_seconds,
            "final_validation_metrics": finite_or_none(round_frame.iloc[-1].to_dict()),
            "cache": identity["cache"],
            "input_logical_bytes": {
                key: value["logical_bytes"] for key, value in identity.items()
                if isinstance(value, dict) and "logical_bytes" in value
            },
            "cgroup_limits": {
                "memory_max_bytes": budget["task"]["memory_max"],
                "memory_high_bytes": budget["task"]["memory_high"],
                "memory_swap_max_bytes": read_scalar(task_cgroup / "memory.swap.max"),
            },
        }
        write_json(output_root / "timing_resource_summary.json", finite_or_none(summary))

        report = f"""# 2026-09-18 CPU LightGBM 单次真实数据性能测试

本次唯一训练已完成。模型为 CPU LightGBM `regression_l2`，8 个 LightGBM 线程，单一种子 `{SEED}`，训练窗口 `{TRAIN_START}` 至 `{TRAIN_END}`，validation 为 `{VALID_START}` 至 `{VALID_END}`。请求 {ROUNDS} 轮，实际完成 {actual_rounds} 轮。

## 实测耗时

- 数据读取与标签准备：{summary['timings_seconds']['data_read_and_label_prepare']:.3f} 秒。
- 对齐、标准化和矩阵构造：{summary['timings_seconds']['alignment_standardization_matrix']:.3f} 秒。
- Dataset 构建和训练分箱：{summary['timings_seconds']['lightgbm_dataset_construct_and_binning']:.3f} 秒。
- train 调用（含逐轮评价）：{train_wall_seconds:.3f} 秒。
- 逐轮评价累计：{evaluator.callback_seconds:.3f} 秒，占 train 调用 {100 * evaluator.callback_seconds / train_wall_seconds:.2f}%。
- train 调用减评价：{train_wall_seconds - evaluator.callback_seconds:.3f} 秒；该数仍含 LightGBM 训练框架开销，不是纯算法时间。
- 训练后预测核对：{summary['timings_seconds']['post_train_prediction_verification']:.3f} 秒。
- 模型及结果保存：{summary['timings_seconds']['model_and_result_save']:.3f} 秒。
- 业务流程总墙钟：{business_wall_seconds:.3f} 秒。guard 启动和收尾开销由外层 guard 证据另行计算。

## 资源

- 训练阶段 CPU：{train_cpu_seconds:.3f} CPU 秒，平均 {train_cpu_seconds / train_wall_seconds:.3f} 个等效核。
- 全流程 CPU：{full_cpu_seconds:.3f} CPU 秒，平均 {full_cpu_seconds / business_wall_seconds:.3f} 个等效核。
- 训练阶段任务 cgroup 采样峰值：{int(train_samples['task_memory_current'].max()) / GIB:.3f} GiB。
- 全流程任务 cgroup `memory.peak`：{int(final_cgroup['memory_peak'] or 0) / GIB:.3f} GiB。
- 全流程进程树 RSS 采样峰值：{int(resource_frame['process_tree_rss'].max()) / GIB:.3f} GiB。
- 任务额度：`memory.max={budget['task']['memory_max'] / GIB:.0f} GiB`，`memory.high={'max' if budget['task']['memory_high'] is None else f"{budget['task']['memory_high'] / GIB:.0f} GiB"}`，swap=0，CPUQuota=800%。

## 数据与结果

- 训练交易日 {len(train_dates)} 个，训练行 {train_x.shape[0]:,}；validation 交易日 {len(valid_dates)} 个，因子交集行 {valid_x.shape[0]:,}，有效标签行 {np.isfinite(valid_target).sum():,}。
- 因子 328 列：旧因子 256、cancel-phase 买 24、卖 24、depth-match 24；f97 双侧均排除。
- 输入缓存未命中；没有清系统缓存，也没有把旧 127 因子、旧收益标签或 clip10 数据当作本次输入。
- 累计预测与直接预测在少数轮次按 `rtol=atol=1e-12` 全部一致。

## 边界

这是该固定配置、该训练/validation 窗口、8 线程下的一次实测。validation 只有一个月，不能据此证明最优并发方式、最优模型或推算完整网格的精确完成日期；本次也没有启动模型选择、test 或后续计算。
"""
        (output_root / "2026-09-21-ml-single-fit-causal-report.md").write_text(report, encoding="utf-8")
        summary["output_logical_bytes_before_manifest"] = directory_size(output_root)
        write_json(output_root / "timing_resource_summary.json", finite_or_none(summary))
        artifacts = []
        for path in sorted(item for item in output_root.iterdir() if item.is_file()):
            artifacts.append({
                "name": path.name,
                "logical_bytes": path.stat().st_size,
                "sha256": sha256_file(path),
            })
        write_json(output_root / "artifact_manifest.json", {
            "run_id": config["run_id"],
            "status": "complete",
            "artifacts": artifacts,
            "output_logical_bytes_before_manifest": sum(item["logical_bytes"] for item in artifacts),
        })
        write_json(progress_path, {
            "status": "complete",
            "actual_rounds": actual_rounds,
            "business_wall_seconds": business_wall_seconds,
            "output_root": str(output_root),
            "updated_at": datetime.now().astimezone().isoformat(),
        })
        status = "complete"
        print(json.dumps({
            "status": status,
            "actual_rounds": actual_rounds,
            "business_wall_seconds": business_wall_seconds,
            "output_root": str(output_root),
        }), flush=True)
        return 0
    except Exception as exc:
        failure = {
            "status": "failed",
            "error_type": type(exc).__name__,
            "error": str(exc),
            "traceback": traceback.format_exc(),
            "timings_seconds": dict(timings.values),
            "business_wall_seconds": time.perf_counter() - process_started,
            "updated_at": datetime.now().astimezone().isoformat(),
        }
        write_json(output_root / "failure.json", finite_or_none(failure))
        write_json(progress_path, failure)
        raise
    finally:
        if sampler._thread.is_alive():
            sampler.set_stage(f"terminal_{status}")
            sampler.stop()


if __name__ == "__main__":
    raise SystemExit(main())
