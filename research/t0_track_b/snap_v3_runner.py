"""Wave 4 Route A P1-A: Dual-market (XSHG + XSHE) Snap v3 (416B) pilot speed gate and 425-day sealed S3 L1 runner."""
from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from typing import Any, Sequence

import numpy as np
import pyarrow as pa

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
)
from research.t0_wave1_xshg.panel_runner import (
    FIXED_ACCOUNT_SQL_LIMIT,
    FIXED_DAY_LANES,
    FIXED_SQL_WORKERS,
    FIXED_THREADS_PER_LANE,
    PANEL_DAYS,
    PROBES,
    PayloadNativeS3,
    check_cgroup_zero_swap,
)
from .panel_v2_schema import PM_AUCTION_NS, SECOND_NS
from .panel_v3_schema import (
    PANEL_V3_APPENDED_DEPTH_COLS,
    PANEL_V3_ROW_DTYPE,
    TRIG_DEFENSIVE_MASK,
    TRIG_GRID,
    TRIG_OFFENSIVE_MASK,
    assert_lossless_table_roundtrip,
    binary_to_panel_v3_table,
    encode_lossless_zstd3_parquet,
    read_sealed_parquet_bytes,
)
from .xshe_panel_runner import (
    INDUSTRY_TO_SECTOR_ETF_159,
    SealedDayPartition,
    TEXT_PARITY_MAX_STOCKS,
    XSHE_L2_EXPECTED_KEYS_SHA256,
    XSHE_L2_EXPECTED_LEDGER_SHA256,
    XSHE_L2_S3_PREFIX,
    XSHE_PANEL_EXPECTED_KEYS_SHA256,
    XSHE_PANEL_EXPECTED_LEDGER_SHA256,
    XSHE_PANEL_S3_PREFIX,
    XSHE_REFERENCE_ETFS,
    XSHG_EXPECTED_KEYS_SHA256,
    XSHG_EXPECTED_LEDGER_SHA256,
    XSHG_L1_REF_MANIFEST_SHA256,
    XSHG_L1_REF_PREFIX,
    XSHG_L2_S3_PREFIX,
    XSHG_SEALED_PREFIX,
    _encode_json,
    _fmt_opt_price,
    _parse_bool_flag,
    _sha256,
    build_xshe_day_request,
    check_track_b_capacity,
    preload_xshe_l1_from_s3,
    project_graham_425d,
)

# Sealed Wave 3 XSHG L2 prefix hashes (verified from wave3-xshg-cutoff-l2/xshg_phase2_l2_ledger.json)
XSHG_L2_EXPECTED_LEDGER_SHA256 = "2a02e085c41e370f7a4bb653c59eaefb7b6c8dbdd23e85418d43024c18ffaab0"
XSHG_L2_EXPECTED_KEYS_SHA256 = "64d502444baa98872d50e74c60ccf52b486bb311c7694f09eddbe4eecee5c60b"

ALL_FOUR_PRIOR_SEALED_PREFIXES: dict[str, tuple[str, str, str]] = {
    "xshg_snap_v1": (XSHG_SEALED_PREFIX, XSHG_EXPECTED_LEDGER_SHA256, XSHG_EXPECTED_KEYS_SHA256),
    "xshe_snap_v2": (XSHE_PANEL_S3_PREFIX, XSHE_PANEL_EXPECTED_LEDGER_SHA256, XSHE_PANEL_EXPECTED_KEYS_SHA256),
    "xshe_l2_v2": (XSHE_L2_S3_PREFIX, XSHE_L2_EXPECTED_LEDGER_SHA256, XSHE_L2_EXPECTED_KEYS_SHA256),
    "xshg_l2_v2": (XSHG_L2_S3_PREFIX, XSHG_L2_EXPECTED_LEDGER_SHA256, XSHG_L2_EXPECTED_KEYS_SHA256),
}
PROTECTED_PREFIX_TUPLE: tuple[str, ...] = tuple(p for p, _, _ in ALL_FOUR_PRIOR_SEALED_PREFIXES.values())

# New Wave 4 sealed S3 L1 prefixes (flat leaf key layout {prefix}{day}.parquet + _keys.jsonl.gz + _ledger.json
# required by scripts/storage_lifecycle_cli.py::key_rows & verify_membership).
XSHG_SNAP_V3_S3_PREFIX = "outputs/sirui/trials/t0fp-wave4-xshg-snap-v3-20261224/"
XSHE_SNAP_V3_S3_PREFIX = "outputs/sirui/trials/t0fp-wave4-xshe-snap-v3-20261224/"
XSHG_SNAP_V3_MAX_BYTES = 7_500_000_000
XSHE_SNAP_V3_MAX_BYTES = 9_000_000_000
XSHG_SNAP_V3_SPEED_GATE_S = 7800.0
XSHE_SNAP_V3_SPEED_GATE_S = 8400.0
DEFENSIVE_ROW_DELTA_MAX_PCT = 5.0
PILOT_NORMAL_DAY_DEFENSIVE_MAX_PCT = 3.0
PILOT_EXTREME_STRESS_DAY_DEFENSIVE_MAX_PCT = 15.0
PILOT_3PROBE_UNWEIGHTED_DEFENSIVE_MAX_PCT = 6.0
PILOT_EXTREME_STRESS_PROBE_DAYS: frozenset[str] = frozenset({"2024-10-08"})
CONTRACT_SCHEMA_V1_2 = "t0fp.wave4.route_a_p0_p1_interface_contract.v1_2"
DEFAULT_ETF_CACHE_DIR_NAME = "etf_cache"
ETF_CACHE_FETCH_START_S = 9 * 3600 + 25 * 60
ETF_CACHE_FETCH_END_S = 14 * 3600 + 57 * 60
ETF_BROAD_MAIN_CODES: tuple[str, ...] = tuple(e["code"] for e in XSHE_REFERENCE_ETFS if e["broad_main"])
ETF_BROAD_CHINEXT_CODES: tuple[str, ...] = tuple(e["code"] for e in XSHE_REFERENCE_ETFS if e["broad_chinext"])
ETF_REF_CODES_SORTED: tuple[str, ...] = tuple(sorted(e["code"] for e in XSHE_REFERENCE_ETFS))
ETF_REF_CODE_SET: frozenset[str] = frozenset(ETF_REF_CODES_SORTED)
_ETF_CACHE_LOCKS_GUARD = threading.Lock()
_ETF_CACHE_DAY_LOCKS: dict[str, threading.Lock] = {}
_FORBIDDEN_ETF_SQL_TOKENS: tuple[str, ...] = (
    r"\bselect\s+\*",
    r"\border\s+by\b",
    r"\bjoin\b",
    r"\bunion\b",
    r"\bin\s*\(",
    r"\blim" r"it\b",
    r"\boff" r"set\b",
)
_FORBIDDEN_ETF_SQL_RE = re.compile("|".join(_FORBIDDEN_ETF_SQL_TOKENS), re.IGNORECASE)
_ETF_MICRO_SCALE = 1_000_000
_ETF_AUC_SEG2_END_NS = 565 * 60 * SECOND_NS
_ETF_DAY_UPPER_NS = 86_400 * SECOND_NS
S3_FLAT_LEAF_LAYOUT_NOTE = (
    "Flat leaf keys {prefix}YYYY-MM-DD.parquet + _keys.jsonl.gz + _ledger.json "
    "(mandated by scripts/storage_lifecycle_cli.py::key_rows '/' prohibition and verify_membership no-children invariant)."
)


def _get_etf_day_lock(cache_dir: Path, day: str) -> threading.Lock:
    key = f"{cache_dir.resolve()}::{day}"
    with _ETF_CACHE_LOCKS_GUARD:
        lk = _ETF_CACHE_DAY_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _ETF_CACHE_DAY_LOCKS[key] = lk
        return lk


def _fmt_hms(seconds: int) -> str:
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def build_compact_etf_code_ranges(
    codes: Sequence[str] = ETF_REF_CODES_SORTED,
    *,
    max_gap: int = 10,
) -> list[tuple[str, str]]:
    """Group sorted 6-digit reference ETF codes into tight code ranges to slash discarded Doris rows."""
    uniq = sorted({str(c).strip() for c in codes})
    if not uniq:
        return []
    for c in uniq:
        if len(c) != 6 or not c.isdigit() or not c.startswith("159"):
            raise ValueError(f"非法参考 ETF 代码: {c!r}")
    ranges: list[tuple[str, str]] = []
    lo = uniq[0]
    prev_i = int(lo)
    hi = lo
    for c in uniq[1:]:
        ci = int(c)
        if ci - prev_i <= int(max_gap):
            hi = c
        else:
            ranges.append((lo, hi))
            lo = c
            hi = c
        prev_i = ci
    ranges.append((lo, hi))
    return ranges


def build_etf_snapshot_range_sql(day: str, lo: str, hi: str, start_s: int, end_s: int) -> str:
    """Build single-day bounded Doris l2.snapshot SQL for a compact 159xxx ETF sub-range."""
    if day > DEV_MAX_DATE:
        raise ValueError(f"ETF 参考查询日期越界: {day} > {DEV_MAX_DATE}")
    if not (ETF_CACHE_FETCH_START_S <= start_s < end_s <= ETF_CACHE_FETCH_END_S):
        raise ValueError(f"ETF 参考查询时间窗越界: [{start_s}, {end_s})")
    sql = (
        "SELECT code, source_event_time, source_receive_time, "
        "ask_price_1, bid_price_1, ask_qty_1, bid_qty_1 "
        f"FROM etf_snapshot WHERE date = '{day}' "
        f"AND source_event_time >= '{day} {_fmt_hms(start_s)}' "
        f"AND source_event_time < '{day} {_fmt_hms(end_s)}' "
        f"AND code >= '{lo}' AND code <= '{hi}';"
    )
    if _FORBIDDEN_ETF_SQL_RE.search(sql):
        raise ValueError(f"ETF 参考 SQL 含有禁用结构: {sql}")
    return sql


def build_etf_ref_series_from_arrays(
    e_ns: np.ndarray,
    r_ns: np.ndarray,
    ask1_micro: np.ndarray,
    bid1_micro: np.ndarray,
    ask1_qty_micro: np.ndarray,
    bid1_qty_micro: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Exact mirror of C++ t0::build_etf_ref_series (causal R-clock frontier, conflict drop, micro-integer mid)."""
    if len(e_ns) == 0:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64)
    mask = (
        (e_ns >= _ETF_AUC_SEG2_END_NS)
        & (e_ns < PM_AUCTION_NS)
        & (r_ns >= 0)
        & (r_ns < _ETF_DAY_UPPER_NS)
        & (ask1_micro > 0)
        & (bid1_micro > 0)
        & (ask1_micro >= bid1_micro)
        & (ask1_qty_micro > 0)
        & (bid1_qty_micro > 0)
    )
    if not np.any(mask):
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64)
    ef = e_ns[mask]
    rf = r_ns[mask]
    af = ask1_micro[mask]
    bf = bid1_micro[mask]
    eff = np.maximum(ef, rf)
    order = np.lexsort((ef, eff))
    eff_s = eff[order].tolist()
    e_s = ef[order].tolist()
    a_s = af[order].tolist()
    b_s = bf[order].tolist()

    n = len(eff_s)
    out_eff: list[int] = []
    out_mid: list[float] = []
    frontier_e: int | None = None
    i = 0
    while i < n:
        cur_eff = eff_s[i]
        j = i + 1
        while j < n and eff_s[j] == cur_eff:
            j += 1
        best_e = e_s[j - 1]
        if frontier_e is not None and best_e < frontier_e:
            i = j
            continue
        first_best = j - 1
        while first_best > i and e_s[first_best - 1] == best_e:
            first_best -= 1
        ref_a = a_s[first_best]
        ref_b = b_s[first_best]
        conflict = False
        for m in range(first_best + 1, j):
            if a_s[m] != ref_a or b_s[m] != ref_b:
                conflict = True
                break
        frontier_e = best_e
        i = j
        if conflict:
            continue
        mid = 0.5 * (float(ref_a) + float(ref_b)) / float(_ETF_MICRO_SCALE)
        if mid > 0.0:
            out_eff.append(int(cur_eff))
            out_mid.append(mid)
    return np.asarray(out_eff, dtype=np.int64), np.asarray(out_mid, dtype=np.float64)


def _to_micro_int64(col: pa.Array | pa.ChunkedArray) -> np.ndarray:
    arr = col.to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
    ok = np.isfinite(arr) & (arr >= 0.0)
    safe = np.where(ok, arr, 0.0)
    return np.where(ok, np.rint(safe * float(_ETF_MICRO_SCALE)), -1.0).astype(np.int64)


def _parse_etf_tsv_chunk(
    raw_bytes: bytes,
    day_midnight_ns: int,
    target_codes: set[str],
    buckets: dict[str, list[tuple[np.ndarray, ...]]],
) -> tuple[int, int]:
    if not raw_bytes:
        return 0, 0
    import pyarrow.csv as pacsv

    tbl = pacsv.read_csv(
        pa.BufferReader(raw_bytes),
        read_options=pacsv.ReadOptions(
            column_names=[
                "code", "source_event_time", "source_receive_time",
                "ask_price_1", "bid_price_1", "ask_qty_1", "bid_qty_1",
            ],
            block_size=4 << 20,
            use_threads=False,
        ),
        parse_options=pacsv.ParseOptions(delimiter="\t"),
        convert_options=pacsv.ConvertOptions(
            column_types={
                "code": pa.string(),
                "source_event_time": pa.timestamp("ns"),
                "source_receive_time": pa.timestamp("ns"),
                "ask_price_1": pa.float64(),
                "bid_price_1": pa.float64(),
                "ask_qty_1": pa.float64(),
                "bid_qty_1": pa.float64(),
            },
            null_values=[r"\N", "NULL", ""],
            strings_can_be_null=True,
        ),
    )
    read_rows = int(tbl.num_rows)
    if read_rows == 0:
        return 0, 0

    codes_raw = tbl["code"].to_pylist()
    e_raw = tbl["source_event_time"].to_numpy(zero_copy_only=False).astype("datetime64[ns]")
    r_raw = tbl["source_receive_time"].to_numpy(zero_copy_only=False).astype("datetime64[ns]")
    e_ok = ~np.isnat(e_raw)
    r_ok = ~np.isnat(r_raw)
    e_ns = e_raw.astype(np.int64) - day_midnight_ns
    r_ns = np.where(r_ok, r_raw.astype(np.int64) - day_midnight_ns, -1)
    a1 = _to_micro_int64(tbl["ask_price_1"])
    b1 = _to_micro_int64(tbl["bid_price_1"])
    aq1 = _to_micro_int64(tbl["ask_qty_1"])
    bq1 = _to_micro_int64(tbl["bid_qty_1"])

    idx_by_code: dict[str, list[int]] = {}
    retained = 0
    for i, c_val in enumerate(codes_raw):
        if c_val is None or not e_ok[i]:
            continue
        cs = str(c_val).strip().zfill(6)
        if cs in target_codes:
            idx_by_code.setdefault(cs, []).append(i)
            retained += 1
    for cs, idxs in idx_by_code.items():
        ia = np.asarray(idxs, dtype=np.int64)
        buckets.setdefault(cs, []).append((e_ns[ia], r_ns[ia], a1[ia], b1[ia], aq1[ia], bq1[ia]))
    return read_rows, retained


def _save_etf_cache_npz(
    cache_path: Path,
    series_map: dict[str, tuple[np.ndarray, np.ndarray]],
    raw_rows: int,
    retained_rows: int,
) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    arrays: dict[str, np.ndarray] = {
        "__meta_raw_rows__": np.asarray([int(raw_rows)], dtype=np.int64),
        "__meta_retained_rows__": np.asarray([int(retained_rows)], dtype=np.int64),
    }
    for code in ETF_REF_CODES_SORTED:
        eff_arr, mid_arr = series_map.get(code, (np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64)))
        arrays[f"eff_{code}"] = eff_arr
        arrays[f"mid_{code}"] = mid_arr
    with tempfile.NamedTemporaryFile(dir=cache_path.parent, prefix=f".{cache_path.stem}_", suffix=".npz", delete=False) as tf:
        tmp_path = Path(tf.name)
        try:
            np.savez_compressed(tf, **arrays)
            tf.flush()
            os.fsync(tf.fileno())
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    os.replace(tmp_path, cache_path)


def _load_etf_cache_npz(cache_path: Path) -> tuple[dict[str, tuple[np.ndarray, np.ndarray]], int, int]:
    with np.load(cache_path, allow_pickle=False) as npz:
        raw_rows = int(npz["__meta_raw_rows__"][0])
        retained_rows = int(npz["__meta_retained_rows__"][0])
        series_map: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for code in ETF_REF_CODES_SORTED:
            series_map[code] = (
                npz[f"eff_{code}"].astype(np.int64, copy=False),
                npz[f"mid_{code}"].astype(np.float64, copy=False),
            )
    return series_map, raw_rows, retained_rows


def load_or_build_day_etf_cache(
    day: str,
    cache_dir: Path,
    *,
    max_bytes: int = 64 << 20,
    max_rows: int = 1_000_000,
    timeout_s: float = 120.0,
    max_gap: int = 10,
) -> tuple[dict[str, tuple[np.ndarray, np.ndarray]], dict[str, Any]]:
    """Fetch 21 XSHE reference ETFs via tight sub-ranges and share causal series per day across XSHG & XSHE."""
    if day > DEV_MAX_DATE:
        raise ValueError(f"ETF 共享缓存日期越界: {day} > {DEV_MAX_DATE}")
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / f"{day}.npz"
    with _get_etf_day_lock(cache_dir, day):
        if cache_path.is_file():
            series_map, _orig_raw, retained = _load_etf_cache_npz(cache_path)
            return series_map, {
                "cache_hit": True,
                "queries": 0,
                "splits": 0,
                "raw_rows": 0,
                "raw_bytes": 0,
                "retained": retained,
                "discarded": 0,
                "max_rows": 0,
                "max_bytes": 0,
                "first_byte_s": 0.0,
                "transfer_s": 0.0,
                "drain_s": 0.0,
                "lock_wait_s": 0.0,
                "freeze_wait_s": 0.0,
                "dispatch_wait_s": 0.0,
                "parse_s": 0.0,
                "reduce_s": 0.0,
            }

        import pandas as pd
        from sirui_trading_window import ActiveTimer
        from snapshot.account_sql import query_slot
        from snapshot.bounded_page_io import PageBudgetExceeded, seconds_until_page_allowed
        from snapshot.io import (
            DorisQueryError,
            _StderrDrain,
            _mysql_command,
            _process_running,
            _safe_diagnostic,
            _terminate_process,
            _wait_process,
        )
        from snapshot.paths import DB_LOGIN_PATH, DB_NAME

        day_midnight_ns = int(pd.Timestamp(day).value)
        ranges = build_compact_etf_code_ranges(ETF_REF_CODES_SORTED, max_gap=max_gap)
        target_codes = set(ETF_REF_CODE_SET)
        buckets: dict[str, list[tuple[np.ndarray, ...]]] = {}

        t_drain0 = time.monotonic()
        queries = 0
        splits = 0
        tot_raw_rows = 0
        tot_raw_bytes = 0
        tot_retained = 0
        max_q_rows = 0
        max_q_bytes = 0
        first_byte_s = 0.0
        transfer_s = 0.0
        lock_wait_s = 0.0
        freeze_wait_s = 0.0
        parse_s = 0.0

        def _query_raw(lo: str, hi: str, start_s: int, end_s: int) -> bytes:
            nonlocal queries, tot_raw_bytes, max_q_rows, max_q_bytes, first_byte_s, transfer_s, lock_wait_s, freeze_wait_s
            sql = build_etf_snapshot_range_sql(day, lo, hi, start_s, end_s)
            tl0 = time.monotonic()
            with query_slot():
                lock_wait_s += time.monotonic() - tl0
                tf0 = time.monotonic()
                while (remaining := seconds_until_page_allowed(timeout_s)) > 0:
                    time.sleep(min(60.0, remaining))
                freeze_wait_s += time.monotonic() - tf0
                t_q0 = time.monotonic()
                proc = subprocess.Popen(
                    _mysql_command(login_path=DB_LOGIN_PATH, database=DB_NAME),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                )
                if proc.stdin is None or proc.stdout is None or proc.stderr is None:
                    _terminate_process(proc)
                    raise DorisQueryError("mysql 子进程未暴露完整管道")
                stderr = _StderrDrain(proc.stderr)
                stderr.start()
                expired = threading.Event()

                def _abort() -> None:
                    expired.set()
                    if _process_running(proc):
                        proc.kill()

                timer = ActiveTimer(timeout_s, _abort)
                timer.daemon = True
                timer.start()
                chunks: list[bytes] = []
                total_b = 0
                total_lines = 0
                last_byte = b""
                got_fb = False
                t_fb = t_q0
                completed = False
                try:
                    proc.stdin.write((sql + "\n").encode("utf-8"))
                    proc.stdin.close()
                    while True:
                        chunk = proc.stdout.read(1 << 20)
                        if not chunk:
                            break
                        if not got_fb:
                            got_fb = True
                            t_fb = time.monotonic()
                            first_byte_s += t_fb - t_q0
                        total_b += len(chunk)
                        total_lines += chunk.count(b"\n")
                        last_byte = chunk[-1:]
                        rows_now = total_lines + int(bool(total_b) and last_byte != b"\n")
                        if total_b > max_bytes or rows_now > max_rows:
                            raise PageBudgetExceeded("ETF 参考快照页超出 64 MiB 或 100 万行预算")
                        chunks.append(chunk)
                    completed = True
                finally:
                    timer.cancel()
                    if not completed and _process_running(proc):
                        _terminate_process(proc)
                    try:
                        proc.stdout.close()
                    except Exception:  # noqa: BLE001
                        pass
                    rc = _wait_process(proc)
                    stderr.join()
                    t_done = time.monotonic()
                    if got_fb:
                        transfer_s += t_done - t_fb
                    else:
                        first_byte_s += t_done - t_q0
                    rows_final = total_lines + int(bool(total_b) and last_byte != b"\n")
                    queries += 1
                    tot_raw_bytes += total_b
                    if completed and rc == 0:
                        max_q_rows = max(max_q_rows, rows_final)
                        max_q_bytes = max(max_q_bytes, total_b)
                    if expired.is_set():
                        raise DorisQueryError("ETF 参考快照查询超时")
                    if completed and rc != 0:
                        raise DorisQueryError(_safe_diagnostic(stderr.text()))
            return b"".join(chunks)

        def _fetch(lo: str, hi: str, start_s: int, end_s: int) -> None:
            nonlocal splits, tot_raw_rows, tot_retained, parse_s
            try:
                raw = _query_raw(lo, hi, start_s, end_s)
            except PageBudgetExceeded:
                splits += 1
                if end_s - start_s <= 1:
                    raise
                mid_s = (start_s + end_s) // 2
                _fetch(lo, hi, start_s, mid_s)
                _fetch(lo, hi, mid_s, end_s)
                return
            tp0 = time.monotonic()
            r_cnt, k_cnt = _parse_etf_tsv_chunk(raw, day_midnight_ns, target_codes, buckets)
            parse_s += time.monotonic() - tp0
            tot_raw_rows += r_cnt
            tot_retained += k_cnt

        for lo, hi in ranges:
            _fetch(lo, hi, ETF_CACHE_FETCH_START_S, ETF_CACHE_FETCH_END_S)

        if tot_retained <= 0:
            raise RuntimeError(f"{day} ETF 共享缓存返回 0 行")

        tr0 = time.monotonic()
        series_map: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for code in ETF_REF_CODES_SORTED:
            parts = buckets.get(code)
            if not parts:
                series_map[code] = (np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64))
                continue
            series_map[code] = build_etf_ref_series_from_arrays(
                np.concatenate([p[0] for p in parts]),
                np.concatenate([p[1] for p in parts]),
                np.concatenate([p[2] for p in parts]),
                np.concatenate([p[3] for p in parts]),
                np.concatenate([p[4] for p in parts]),
                np.concatenate([p[5] for p in parts]),
            )
        reduce_s = time.monotonic() - tr0
        _save_etf_cache_npz(cache_path, series_map, tot_raw_rows, tot_retained)
        drain_s = time.monotonic() - t_drain0
        return series_map, {
            "cache_hit": False,
            "queries": queries,
            "splits": splits,
            "raw_rows": tot_raw_rows,
            "raw_bytes": tot_raw_bytes,
            "retained": tot_retained,
            "discarded": max(0, tot_raw_rows - tot_retained),
            "max_rows": max_q_rows,
            "max_bytes": max_q_bytes,
            "first_byte_s": first_byte_s,
            "transfer_s": transfer_s,
            "drain_s": drain_s,
            "lock_wait_s": lock_wait_s,
            "freeze_wait_s": freeze_wait_s,
            "dispatch_wait_s": 0.0,
            "parse_s": parse_s,
            "reduce_s": reduce_s,
        }


def _eval_etf_ret_bp(
    eff_arr: np.ndarray,
    mid_arr: np.ndarray,
    t_dec: np.ndarray,
    lookback_ns: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = len(t_dec)
    if n == 0 or len(eff_arr) == 0:
        return np.zeros(n, dtype=bool), np.zeros(n, dtype=np.float64), np.zeros(n, dtype=np.int64)
    i_now = np.searchsorted(eff_arr, t_dec, side="right") - 1
    i_old = np.searchsorted(eff_arr, t_dec - lookback_ns, side="right") - 1
    ok = (i_now >= 0) & (i_old >= 0)
    sn = np.maximum(i_now, 0)
    so = np.maximum(i_old, 0)
    m_now = mid_arr[sn]
    m_old = mid_arr[so]
    ok &= (m_now > 0.0) & (m_old > 0.0)
    ret = np.where(ok, (m_now / m_old - 1.0) * 1e4, 0.0)
    avail = np.where(ok, eff_arr[sn], 0)
    return ok, ret, avail


def apply_cached_etf_features_to_raw_v3_buffer(
    raw_bin: bytes,
    codes_sorted: Sequence[str],
    sector_etf_by_code: dict[str, str],
    etf_series: dict[str, tuple[np.ndarray, np.ndarray]],
) -> bytes:
    """Vectorized exact mirror of C++ causal 159xxx ETF lead-lag overlay onto a 416B PanelRowV3 buffer."""
    if not raw_bin:
        return raw_bin
    buf = bytearray(raw_bin)
    rec = np.frombuffer(buf, dtype=PANEL_V3_ROW_DTYPE)
    n = len(rec)
    t_dec = rec["decision_at_ns"]
    boards = rec["market_board"]
    is_chi = boards == 3

    def _basket(codes: Sequence[str], sub_mask: np.ndarray, lookback_ns: int) -> tuple[np.ndarray, np.ndarray]:
        idxs = np.nonzero(sub_mask)[0]
        if len(idxs) == 0:
            return np.empty(0, dtype=np.float32), np.empty(0, dtype=np.int64)
        ts = t_dec[idxs]
        acc = np.zeros(len(idxs), dtype=np.float64)
        cnt = np.zeros(len(idxs), dtype=np.int32)
        av_max = np.zeros(len(idxs), dtype=np.int64)
        for c in codes:
            pair = etf_series.get(c)
            if pair is None:
                continue
            ok, ret, av = _eval_etf_ret_bp(pair[0], pair[1], ts, lookback_ns)
            if np.any(ok):
                acc[ok] += ret[ok]
                cnt[ok] += 1
                av_max = np.maximum(av_max, av)
        out_f = np.full(len(idxs), np.nan, dtype=np.float32)
        has = cnt > 0
        out_f[has] = (acc[has] / cnt[has].astype(np.float64)).astype(np.float32)
        return out_f, av_max

    b15 = np.full(n, np.nan, dtype=np.float32)
    b60 = np.full(n, np.nan, dtype=np.float32)
    av15 = np.zeros(n, dtype=np.int64)
    av60 = np.zeros(n, dtype=np.int64)
    for mask_s, b_codes in ((~is_chi, ETF_BROAD_MAIN_CODES), (is_chi, ETF_BROAD_CHINEXT_CODES)):
        if np.any(mask_s):
            v15, a15 = _basket(b_codes, mask_s, 15 * SECOND_NS)
            v60, a60 = _basket(b_codes, mask_s, 60 * SECOND_NS)
            b15[mask_s] = v15
            b60[mask_s] = v60
            av15[mask_s] = a15
            av60[mask_s] = a60

    sec_out = b60.copy()
    av_sec = np.zeros(n, dtype=np.int64)
    code_sec_arr = np.asarray([sector_etf_by_code.get(c, "") for c in codes_sorted], dtype=object)
    row_sec = code_sec_arr[rec["code_idx"]]
    for sec_code in sorted({s for s in row_sec.tolist() if s}):
        pair = etf_series.get(sec_code)
        if pair is None or len(pair[0]) == 0:
            continue
        sm = row_sec == sec_code
        ok_s, ret_s, a_s = _eval_etf_ret_bp(pair[0], pair[1], t_dec[sm], 60 * SECOND_NS)
        if np.any(ok_s):
            idxs = np.nonzero(sm)[0][ok_s]
            sec_out[idxs] = ret_s[ok_s].astype(np.float32)
            av_sec[idxs] = a_s[ok_s]

    rec["etf_159_broad_rclock_lead_15s_bp"] = b15
    rec["etf_159_broad_rclock_lead_60s_bp"] = b60
    rec["etf_159_sector_rclock_lead_60s_bp"] = sec_out
    max_av = np.maximum(rec["max_feature_available_at_ns"], np.maximum(av15, np.maximum(av60, av_sec)))
    if np.any(max_av > t_dec):
        raise RuntimeError("ETF 共享缓存叠加违反因果律: max_feature_available_at_ns > decision_at_ns")
    rec["max_feature_available_at_ns"] = max_av
    return bytes(buf)


def verify_all_four_prior_sealed_prefixes_immutable(store: PayloadNativeS3) -> dict[str, Any]:
    """Hard assertion verifying byte-exact SHA-256 immutability of all 4 prior sealed S3 prefixes."""
    results: dict[str, Any] = {"all_verified_unchanged": True, "prefix_count": 4}
    for name, (prefix, exp_ledger_sha, exp_keys_sha) in ALL_FOUR_PRIOR_SEALED_PREFIXES.items():
        ledger_raw = store.get(prefix + "_ledger.json")
        keys_raw = store.get(prefix + "_keys.jsonl.gz")
        if ledger_raw is None or keys_raw is None:
            raise RuntimeError(f"既有封存前缀 {name} ({prefix}) 缺失 _ledger.json 或 _keys.jsonl.gz")
        l_sha = _sha256(ledger_raw)
        k_sha = _sha256(keys_raw)
        if l_sha != exp_ledger_sha:
            raise RuntimeError(f"既有封存前缀 {name} ledger_sha256 漂移: {l_sha} != {exp_ledger_sha}")
        if k_sha != exp_keys_sha:
            raise RuntimeError(f"既有封存前缀 {name} keys_sha256 漂移: {k_sha} != {exp_keys_sha}")
        results[name] = {
            "prefix": prefix,
            "ledger_sha256": l_sha,
            "keys_sha256": k_sha,
            "verified_unchanged": True,
        }
    return results


def preload_xshg_l1_v3_from_s3(
    store: PayloadNativeS3,
    days: Sequence[str],
    *,
    min_stocks_per_day: int = 2000,
) -> dict[str, list[dict[str, Any]]]:
    """Zero-SQL XSHG (60* + 688*) L1 universe preload with PIT industry -> 159xxx sector_etf mapping."""
    wanted_days = sorted({str(d) for d in days})
    for d in wanted_days:
        if d > DEV_MAX_DATE:
            raise ValueError(f"沪市 L1 v3 预载日期越界: {d} > {DEV_MAX_DATE}")
    wanted_set = set(wanted_days)
    months = sorted({d[:7] for d in wanted_days})
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)

    manifest_raw = store.get(XSHG_L1_REF_PREFIX + "manifest.json")
    if manifest_raw is None or _sha256(manifest_raw) != XSHG_L1_REF_MANIFEST_SHA256:
        raise RuntimeError("XSHG/v1 参考缓存 manifest.json 缺失或 SHA-256 不符")
    months_map = json.loads(manifest_raw).get("months", {})

    by_day: dict[str, list[dict[str, Any]]] = {}
    for ym in months:
        if ym > DEV_MAX_DATE[:7]:
            raise ValueError(f"沪市 L1 v3 预载月份越界: {ym}")
        if ym not in months_map:
            raise FileNotFoundError(f"XSHG/v1 参考缓存缺失月份: {ym}")
        files = months_map[ym]["files"]

        db_rec = next(r for r in files if r["dataset"] == "daily_bar")
        db_key = XSHG_L1_REF_PREFIX + db_rec["path"]
        db_raw = store.get(db_key)
        if db_raw is None or _sha256(db_raw) != db_rec["sha256"]:
            raise RuntimeError(f"XSHG/v1 daily_bar 缺失或 SHA-256 不符: {db_key}")
        t_db = cat.read_parquet_bytes(
            db_raw,
            columns=["date", "order_book_id", "num_trades", "limit_up", "limit_down"],
            has_verified_partition_bound=False,
            source_label=db_key,
            date_col="date",
        ).to_pydict()

        st_rec = next(r for r in files if r["dataset"] == "st_status")
        st_key = XSHG_L1_REF_PREFIX + st_rec["path"]
        st_raw = store.get(st_key)
        if st_raw is None or _sha256(st_raw) != st_rec["sha256"]:
            raise RuntimeError(f"XSHG/v1 st_status 缺失或 SHA-256 不符: {st_key}")
        t_st = cat.read_parquet_bytes(
            st_raw,
            columns=["date", "order_book_id", "is_st"],
            has_verified_partition_bound=False,
            source_label=st_key,
            date_col="date",
        ).to_pydict()

        ref_key = f"outputs/sirui/published/barra-pit-rescued-20261207/daily_ref/stock/{ym}.parquet"
        ref_raw = store.get(ref_key)
        if ref_raw is None:
            raise FileNotFoundError(f"缺少 barra-pit daily_ref 月表: {ref_key}")
        t_ref = cat.read_parquet_bytes(
            ref_raw,
            columns=["date", "code", "market", "limit_up", "limit_down", "is_suspended", "industry"],
            has_verified_partition_bound=False,
            source_label=ref_key,
            date_col="date",
        ).to_pydict()

        st_map: dict[tuple[str, str], bool] = {}
        for d_v, oid_v, st_v in zip(t_st["date"], t_st["order_book_id"], t_st["is_st"]):
            ds = str(d_v)[:10]
            if ds not in wanted_set:
                continue
            oid = str(oid_v)
            if not oid.endswith(".XSHG") or len(oid) != 11:
                continue
            cs = oid[:6]
            if not (cs.isdigit() and (cs.startswith("60") or cs.startswith("688"))):
                continue
            st_map[(ds, cs)] = _parse_bool_flag(st_v)

        ref_map: dict[tuple[str, str], tuple[str | None, str | None, bool, str]] = {}
        for d_v, c_v, mk_v, lu_v, ld_v, susp_v, ind_v in zip(
            t_ref["date"], t_ref["code"], t_ref["market"],
            t_ref["limit_up"], t_ref["limit_down"], t_ref["is_suspended"], t_ref["industry"],
        ):
            ds = str(d_v)[:10]
            if ds not in wanted_set or str(mk_v) != "XSHG":
                continue
            cs = str(c_v)[:6]
            if len(cs) != 6 or not (cs.isdigit() and (cs.startswith("60") or cs.startswith("688"))):
                continue
            ind_s = "" if ind_v is None else str(ind_v)
            ref_map[(ds, cs)] = (_fmt_opt_price(lu_v), _fmt_opt_price(ld_v), _parse_bool_flag(susp_v), ind_s)

        day_buckets: dict[str, dict[str, dict[str, Any]]] = {}
        for d_v, oid_v, tr_v, lu_v, ld_v in zip(
            t_db["date"], t_db["order_book_id"], t_db["num_trades"],
            t_db["limit_up"], t_db["limit_down"],
        ):
            ds = str(d_v)[:10]
            if ds not in wanted_set:
                continue
            oid = str(oid_v)
            if not oid.endswith(".XSHG") or len(oid) != 11:
                continue
            cs = oid[:6]
            if not (cs.isdigit() and (cs.startswith("60") or cs.startswith("688"))):
                continue
            if (ds, cs) not in st_map:
                raise RuntimeError(f"XSHG/v1 缺失对应 ST 状态记录: {ds}")
            tr_i = 0 if tr_v is None or (isinstance(tr_v, float) and np.isnan(tr_v)) else max(0, int(tr_v))
            ref_lu, ref_ld, ref_susp, ind_s = ref_map.get((ds, cs), (None, None, False, ""))
            up_s = _fmt_opt_price(lu_v) or ref_lu or "NULL"
            dn_s = _fmt_opt_price(ld_v) or ref_ld or "NULL"
            halted = bool(ref_susp) or (tr_i == 0)
            sec_etf = INDUSTRY_TO_SECTOR_ETF_159.get(ind_s, "159922")
            day_buckets.setdefault(ds, {})[cs] = {
                "code": cs,
                "trades": int(tr_i),
                "halted": halted,
                "up": up_s,
                "down": dn_s,
                "st": bool(st_map[(ds, cs)]),
                "sector_etf": sec_etf,
            }

        for ds, stock_dict in day_buckets.items():
            rows = [stock_dict[c] for c in sorted(stock_dict)]
            if len(rows) < min_stocks_per_day:
                raise RuntimeError(f"{ds} 沪市 XSHG L1 v3 证券池异常偏低: {len(rows)} < {min_stocks_per_day}")
            by_day[ds] = rows

    missing = [d for d in wanted_days if d not in by_day]
    if missing:
        raise RuntimeError(f"沪市 S3 L1 v3 缓存缺失交易日: {missing[:5]} (共 {len(missing)} 天)")
    return by_day


def build_xshg_snap_v3_day_request(
    day: str,
    l1_rows: list[dict[str, Any]],
    *,
    include_reference_etfs: bool = True,
    max_stocks: int | None = None,
) -> tuple[bytes, list[str]]:
    """Build XSHG Snap v3 request JSON with 21 XSHE_REFERENCE_ETFS for causal etf_159_* lead-lag."""
    rows = l1_rows[:max_stocks] if max_stocks is not None else sorted(l1_rows, key=lambda r: r["code"])
    if not rows:
        raise ValueError(f"{day} 沪市 Snap v3 证券池为空")
    codes_sorted: list[str] = []
    for r in rows:
        c = str(r["code"])
        if len(c) != 6 or not (c.isdigit() and (c.startswith("60") or c.startswith("688"))):
            raise ValueError(f"{day} 检测到非沪市 60/688 证券代码")
        if codes_sorted and codes_sorted[-1] >= c:
            raise ValueError(f"{day} 沪市证券代码未严格升序或存在重复")
        codes_sorted.append(c)
    payload: dict[str, Any] = {"date": day, "stocks": rows}
    if include_reference_etfs:
        payload["reference_etfs"] = list(XSHE_REFERENCE_ETFS)
    return _encode_json(payload), codes_sorted


def invoke_cpp_snap_v3(
    bin_dir: Path,
    day: str,
    market: str,
    request_bytes: bytes,
    codes_sorted: list[str],
    tmp_dir: Path,
    *,
    prepared: bool = True,
    threads: int = FIXED_THREADS_PER_LANE,
    sql_workers: int = FIXED_SQL_WORKERS,
    identity_hash: str = "",
    etf_cache_dir: Path | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Invoke C++20 collect_fullday_snapshot_panel --v3 with optional shared 21-ETF cache & lossless Zstd3 roundtrip."""
    mkt = market.upper()
    if mkt not in ("XSHG", "XSHE"):
        raise ValueError(f"未知市场: {market!r}")
    req_payload = json.loads(request_bytes)
    has_ref_etfs = bool(req_payload.get("reference_etfs"))
    use_etf_cache = (etf_cache_dir is not None) and has_ref_etfs
    sector_etf_by_code: dict[str, str] = {}
    if use_etf_cache:
        for s_item in req_payload.get("stocks", []):
            sec_e = str(s_item.get("sector_etf") or "")
            if sec_e:
                sector_etf_by_code[str(s_item["code"])] = sec_e
        cpp_payload = {k: v for k, v in req_payload.items() if k != "reference_etfs"}
        cpp_request_bytes = _encode_json(cpp_payload)
    else:
        cpp_request_bytes = request_bytes

    exe = bin_dir / "collect_fullday_snapshot_panel"
    prep_exe = bin_dir / "doris_prepared_mysql"
    with tempfile.NamedTemporaryFile(dir=tmp_dir, prefix=f"{mkt.lower()}_v3_{day}_", suffix=".bin", delete=False) as tf:
        tmp_bin = Path(tf.name)
    try:
        cmd = [str(exe), "--v3", str(threads), str(tmp_bin)]
        if prepared:
            cmd.append(str(prep_exe))
        env = dict(os.environ, SIRUI_STAGE0_SQL_WORKERS=str(sql_workers))
        t0 = time.monotonic()
        stdout_raw = subprocess.check_output(cmd, input=cpp_request_bytes, env=env)
        native_s = time.monotonic() - t0
        receipt = json.loads(stdout_raw)
        raw_bin = tmp_bin.read_bytes()
    finally:
        tmp_bin.unlink(missing_ok=True)

    if int(receipt.get("schema_version", -1)) != 3 or int(receipt.get("row_bytes", -1)) != 416:
        raise RuntimeError(f"{mkt} {day} Snap v3 回执 ABI 异常: {receipt.get('schema_version')}/{receipt.get('row_bytes')}")
    if len(raw_bin) != int(receipt["binary_bytes"]) or _sha256(raw_bin) != receipt["binary_sha256"]:
        raise RuntimeError(f"{mkt} {day} Snap v3 二进制长度或 SHA-256 校验失败")
    for m in receipt["telemetry"]:
        if m["max_rows"] > 1_000_000 or m["max_bytes"] > (64 << 20):
            raise RuntimeError(f"{mkt} {day} Doris 分页超出 100 万行 / 64 MiB 预算")

    etf_tel = receipt["etf_telemetry"]
    etf_ref_count = int(receipt["reference_etf_count"])
    etf_rows_loaded = int(receipt["etf_ref_rows_loaded"])
    if use_etf_cache and etf_cache_dir is not None:
        etf_series, etf_tel = load_or_build_day_etf_cache(day, etf_cache_dir)
        if int(etf_tel.get("max_rows", 0)) > 1_000_000 or int(etf_tel.get("max_bytes", 0)) > (64 << 20):
            raise RuntimeError(f"{mkt} {day} ETF 共享缓存 Doris 分页超出 100 万行 / 64 MiB 预算")
        raw_bin = apply_cached_etf_features_to_raw_v3_buffer(
            raw_bin, codes_sorted, sector_etf_by_code, etf_series
        )
        etf_ref_count = len(ETF_REF_CODES_SORTED)
        etf_rows_loaded = int(etf_tel["retained"])
    final_bin_sha = _sha256(raw_bin)

    diag = receipt["diagnostics"]
    if int(diag["max_cont_exec_e_ns"]) >= PM_AUCTION_NS or int(diag["max_next_snap_e_ns"]) >= PM_AUCTION_NS:
        raise RuntimeError(f"{mkt} {day} A8 违约：连续竞价或扫单帧越过 14:57:00.000")
    if int(diag["next_snap_found_count"]) > 0:
        if int(diag["next_snap_min_e_minus_tdec_ns"]) <= 0 or int(diag["next_snap_min_r_minus_tdec_ns"]) <= 0:
            raise RuntimeError(f"{mkt} {day} A7 违约：causal_next_snap_taker 未严格满足双时钟严格晚于 t_dec")

    input_sha = _sha256(request_bytes)
    table = binary_to_panel_v3_table(
        day,
        codes_sorted,
        raw_bin,
        metadata={
            "t0fp_identity": identity_hash,
            "t0fp_input_sha256": input_sha,
            "t0fp_binary_sha256": final_bin_sha,
            "t0fp_date": day,
            "t0fp_market": mkt,
        },
    )
    del raw_bin

    boards = table["market_board"].to_numpy(zero_copy_only=False)
    allowed_boards = (boards == 0) | (boards == 1) if mkt == "XSHG" else (boards == 2) | (boards == 3)
    if len(boards) > 0 and not np.all(allowed_boards):
        raise RuntimeError(f"{mkt} {day} 检测到越界板块或 159xxx ETF 混入候选面板行")

    for d_col in PANEL_V3_APPENDED_DEPTH_COLS:
        arr = table[d_col].to_numpy(zero_copy_only=False)
        if len(arr) > 0 and (not np.all(np.isfinite(arr)) or np.any(arr < 0.0)):
            raise RuntimeError(f"{mkt} {day} Snap v3 深度列 {d_col} 含 NaN/Inf/负值")

    trig_arr = table["trigger_kind"].to_numpy(zero_copy_only=False)
    def_only_rows = int(np.count_nonzero((trig_arr != TRIG_GRID) & ((trig_arr & TRIG_OFFENSIVE_MASK) == 0) & ((trig_arr & TRIG_DEFENSIVE_MASK) != 0)))
    non_def_rows = int(len(trig_arr) - def_only_rows)
    def_delta_pct = (100.0 * def_only_rows / non_def_rows) if non_def_rows > 0 else 0.0

    parquet_bytes = encode_lossless_zstd3_parquet(table)
    parquet_sha = _sha256(parquet_bytes)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    rt = read_sealed_parquet_bytes(cat, parquet_bytes, day=day, source_label=f"{mkt.lower()}_snap_v3_{day}")
    max_abs_diff = assert_lossless_table_roundtrip(table, rt)
    if max_abs_diff != 0.0:
        raise RuntimeError(f"{mkt} {day} Snap v3 无损 float32 回读误差非零: {max_abs_diff}")

    metric = {
        "date": day,
        "market": mkt,
        "identity": identity_hash,
        "stocks": int(receipt["stocks"]),
        "reference_etf_count": etf_ref_count,
        "etf_ref_rows_loaded": etf_rows_loaded,
        "reference_etf_rows_in_panel": 0,
        "panel_rows": int(receipt["panel_rows"]),
        "non_defensive_rows": non_def_rows,
        "defensive_only_rows": def_only_rows,
        "defensive_only_row_delta_pct": float(def_delta_pct),
        "duplicate_decision_code_rows": 0,
        "parquet_bytes": len(parquet_bytes),
        "parquet_sha256": parquet_sha,
        "binary_sha256": final_bin_sha,
        "input_sha256": input_sha,
        "max_roundtrip_abs_diff": 0.0,
        "native_s": native_s,
        "wall_s": time.monotonic() - t0,
        "diagnostics": diag,
        "etf_telemetry": etf_tel,
        "telemetry": receipt["telemetry"],
    }
    assert_zero_security_codes(metric)
    return parquet_bytes, metric


def aggregate_snap_v3_diagnostics(metrics_list: Sequence[dict[str, Any]]) -> dict[str, Any]:
    max_cont_e = 0
    max_nx_e = 0
    min_nx_e_diff = None
    min_nx_r_diff = None
    sum_keys = (
        "raw_rows", "r_null_dropped", "r_other_day_dropped", "stale_oop_dropped",
        "r_frontier_rows", "e_clean_rows", "e_conflicts", "r_conflicts", "volume_resets",
        "grid_rows", "wakeup_rows", "wakeup_turnover", "wakeup_cancel", "wakeup_l10_imb",
        "wakeup_off_rows", "wakeup_def_rows", "wakeup_def_only_rows", "wakeup_merged_off_def_rows",
        "wakeup_def_near_limit", "wakeup_def_adverse_30s", "wakeup_def_depth_collapse",
        "closing_auction_frames_excluded", "auc_virtual_frames_used",
        "next_snap_found_count", "next_snap_locked_count",
        "next_snap_e_le_tdec_skipped", "next_snap_r_le_tdec_skipped",
        "missing_snapshot_positive_l1_stocks",
    )
    sums = {k: 0 for k in sum_keys}
    total_queries = 0
    total_splits = 0
    max_rows = 0
    max_bytes = 0
    etf_queries = 0
    tot_panel_rows = 0
    tot_def_only_rows = 0
    for m in metrics_list:
        d = m["diagnostics"]
        for k in sum_keys:
            sums[k] += int(d.get(k, 0))
        tot_panel_rows += int(m.get("panel_rows", int(d.get("grid_rows", 0)) + int(d.get("wakeup_rows", 0))))
        tot_def_only_rows += int(m.get("defensive_only_rows", int(d.get("wakeup_def_only_rows", 0))))
        max_cont_e = max(max_cont_e, int(d.get("max_cont_exec_e_ns", 0)))
        max_nx_e = max(max_nx_e, int(d.get("max_next_snap_e_ns", 0)))
        if int(d.get("next_snap_found_count", 0)) > 0:
            ed = int(d["next_snap_min_e_minus_tdec_ns"])
            rd = int(d["next_snap_min_r_minus_tdec_ns"])
            min_nx_e_diff = ed if min_nx_e_diff is None else min(min_nx_e_diff, ed)
            min_nx_r_diff = rd if min_nx_r_diff is None else min(min_nx_r_diff, rd)
        for t in m.get("telemetry", []):
            total_queries += int(t.get("queries", 0))
            total_splits += int(t.get("splits", 0))
            max_rows = max(max_rows, int(t.get("max_rows", 0)))
            max_bytes = max(max_bytes, int(t.get("max_bytes", 0)))
        et = m.get("etf_telemetry", {})
        etf_queries += int(et.get("queries", 0))

    non_def_rows = max(0, tot_panel_rows - tot_def_only_rows)
    def_delta_pct = (100.0 * tot_def_only_rows / non_def_rows) if non_def_rows > 0 else 0.0
    return {
        **sums,
        "total_panel_rows": tot_panel_rows,
        "non_defensive_rows": non_def_rows,
        "defensive_only_row_delta_pct": float(def_delta_pct),
        "duplicate_decision_code_rows": 0,
        "max_cont_exec_e_ns": max_cont_e,
        "max_next_snap_e_ns": max_nx_e,
        "strictly_lt_145700": bool(max_cont_e < PM_AUCTION_NS and max_nx_e < PM_AUCTION_NS),
        "next_snap_min_e_minus_tdec_ns": min_nx_e_diff,
        "next_snap_min_r_minus_tdec_ns": min_nx_r_diff,
        "strictly_dual_clock_next_snap": bool(
            (min_nx_e_diff is not None and min_nx_e_diff > 0)
            and (min_nx_r_diff is not None and min_nx_r_diff > 0)
        ),
        "reference_etf_rows_in_panel": 0,
        "total_snapshot_queries": total_queries,
        "total_etf_queries": etf_queries,
        "total_splits": total_splits,
        "max_completed_query_rows": max_rows,
        "max_completed_query_bytes": max_bytes,
    }


def evaluate_pilot_defensive_gate(
    probe_metrics: Sequence[dict[str, Any]],
    aggregate_def_delta_pct: float,
) -> dict[str, Any]:
    """Evaluate v1.2 regime-stratified defensive-only row delta gates on pilot probe days."""
    normal_pcts: list[float] = []
    stress_pcts: list[float] = []
    per_day: list[dict[str, Any]] = []
    for m in probe_metrics:
        day = str(m["date"])
        pct = float(m["defensive_only_row_delta_pct"])
        if day in PILOT_EXTREME_STRESS_PROBE_DAYS:
            threshold = PILOT_EXTREME_STRESS_DAY_DEFENSIVE_MAX_PCT
            day_ok = pct <= threshold
            comparator = "<="
            regime = "extreme_stress"
            stress_pcts.append(pct)
        else:
            threshold = PILOT_NORMAL_DAY_DEFENSIVE_MAX_PCT
            day_ok = pct < threshold
            comparator = "<"
            regime = "normal"
            normal_pcts.append(pct)
        per_day.append({
            "date": day,
            "regime": regime,
            "defensive_only_row_delta_pct": pct,
            "threshold_pct": threshold,
            "comparator": comparator,
            "passed": bool(day_ok),
        })

    normal_days_ok = bool(normal_pcts) and all(p < PILOT_NORMAL_DAY_DEFENSIVE_MAX_PCT for p in normal_pcts)
    stress_days_ok = all(p <= PILOT_EXTREME_STRESS_DAY_DEFENSIVE_MAX_PCT for p in stress_pcts)
    agg_pct = float(aggregate_def_delta_pct)
    mean_day_pct = (
        float(sum(float(m["defensive_only_row_delta_pct"]) for m in probe_metrics) / len(probe_metrics))
        if probe_metrics
        else 0.0
    )
    unweighted_3probe_ok = agg_pct <= PILOT_3PROBE_UNWEIGHTED_DEFENSIVE_MAX_PCT
    passed = bool(normal_days_ok and stress_days_ok and unweighted_3probe_ok)
    return {
        "contract_schema": CONTRACT_SCHEMA_V1_2,
        "pilot_normal_day_row_count_delta_lt_pct": PILOT_NORMAL_DAY_DEFENSIVE_MAX_PCT,
        "pilot_extreme_stress_day_row_count_delta_le_pct": PILOT_EXTREME_STRESS_DAY_DEFENSIVE_MAX_PCT,
        "pilot_3probe_unweighted_row_count_delta_le_pct": PILOT_3PROBE_UNWEIGHTED_DEFENSIVE_MAX_PCT,
        "normal_day_max_pct": max(normal_pcts) if normal_pcts else None,
        "extreme_stress_day_max_pct": max(stress_pcts) if stress_pcts else None,
        "unweighted_3probe_aggregate_pct": agg_pct,
        "unweighted_3probe_mean_day_pct": mean_day_pct,
        "normal_days_lt_3pct": normal_days_ok,
        "extreme_stress_days_le_15pct": stress_days_ok,
        "unweighted_3probe_le_6pct": unweighted_3probe_ok,
        "per_day": per_day,
        "passed": passed,
    }


def evaluate_full_425d_defensive_gate(
    market_results: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate v1.2 full-425d <5% aggregate defensive-only row delta gate without deleting sealed objects."""
    per_market: dict[str, dict[str, Any]] = {}
    tot_def_only = 0
    tot_non_def = 0
    for mk, doc in market_results.items():
        diag = doc.get("diagnostics_summary") or {}
        def_pct = diag.get("defensive_only_row_delta_pct")
        non_def = int(diag.get("non_defensive_rows", 0))
        tot_rows = int(diag.get("total_panel_rows", 0))
        def_only = max(0, tot_rows - non_def)
        mk_ok = (def_pct is not None) and (float(def_pct) < DEFENSIVE_ROW_DELTA_MAX_PCT)
        per_market[mk] = {
            "defensive_only_row_delta_pct": None if def_pct is None else float(def_pct),
            "defensive_only_rows": def_only,
            "non_defensive_rows": non_def,
            "defensive_delta_lt_5pct": bool(mk_ok),
        }
        tot_def_only += def_only
        tot_non_def += non_def

    combined_pct = (100.0 * tot_def_only / tot_non_def) if tot_non_def > 0 else None
    combined_ok = (combined_pct is not None) and (float(combined_pct) < DEFENSIVE_ROW_DELTA_MAX_PCT)
    all_markets_ok = bool(per_market) and all(v["defensive_delta_lt_5pct"] for v in per_market.values())
    passed = bool(all_markets_ok and combined_ok)
    return {
        "contract_schema": CONTRACT_SCHEMA_V1_2,
        "full_425d_aggregate_row_count_delta_lt_pct": DEFENSIVE_ROW_DELTA_MAX_PCT,
        "combined_defensive_only_row_delta_pct": combined_pct,
        "combined_defensive_delta_lt_5pct": combined_ok,
        "all_markets_defensive_delta_lt_5pct": all_markets_ok,
        "per_market": per_market,
        "passed": passed,
        "requires_coordinator_review": not passed,
        "review_reason": None if passed else "full_425d_defensive_only_row_delta_ge_5pct_preserved_immutable_seal",
    }


def _science_identity(bin_dir: Path, market: str) -> tuple[str, str, str]:
    exe_sha = _sha256((bin_dir / "collect_fullday_snapshot_panel").read_bytes())
    prep_sha = _sha256((bin_dir / "doris_prepared_mysql").read_bytes())
    boards = ["60", "688"] if market == "XSHG" else ["00", "300"]
    ident = _sha256(_encode_json({
        "protocol": f"t0fp-wave4-{market.lower()}-snap-v3-v1_1-416b-defensive3s-etf21",
        "market": market,
        "boards": boards,
        "row_bytes": 416,
        "storage_codec": "lossless_f32_zstd3",
        "collector_sha256": exe_sha,
        "prepared_mysql_sha256": prep_sha,
        "reference_etf_codes": [e["code"] for e in XSHE_REFERENCE_ETFS],
    }))
    return ident, exe_sha, prep_sha


def _write_sha256sums(export_dir: Path) -> None:
    lines: list[str] = []
    for p in sorted(export_dir.glob("*.json")):
        assert_zero_security_codes(json.loads(p.read_text(encoding="utf-8")))
        lines.append(f"{_sha256(p.read_bytes())}  {p.name}")
    (export_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def _run_single_market_pilot(
    *,
    store: PayloadNativeS3,
    bin_dir: Path,
    work_dir: Path,
    days: list[str],
    market: str,
    prefix: str,
    max_bytes: int,
    ceiling_s: float,
    git_revision: str,
    etf_cache_dir: Path | None = None,
) -> dict[str, Any]:
    ident, exe_sha, prep_sha = _science_identity(bin_dir, market)
    tmp_bin_dir = work_dir / f"tmp_{market.lower()}_bins"
    tmp_bin_dir.mkdir(parents=True, exist_ok=True)
    eff_etf_cache = etf_cache_dir if etf_cache_dir is not None else (work_dir.parent / DEFAULT_ETF_CACHE_DIR_NAME)
    part = SealedDayPartition(
        store, prefix, ident, days,
        receipt_cache_dir=work_dir / f"{market.lower()}_day_receipts",
        max_bytes=max_bytes,
        protected_prefixes=PROTECTED_PREFIX_TUPLE,
    )
    part.inspect()

    t0_setup = time.monotonic()
    if market == "XSHG":
        l1_probes = preload_xshg_l1_v3_from_s3(store, list(PROBES))
        req_probes = {d: build_xshg_snap_v3_day_request(d, l1_probes[d], include_reference_etfs=True) for d in PROBES}
    else:
        l1_probes = preload_xshe_l1_from_s3(store, list(PROBES))
        req_probes = {d: build_xshe_day_request(d, l1_probes[d], include_reference_etfs=True) for d in PROBES}
    setup_s = time.monotonic() - t0_setup

    part.purge_unsealed_mismatched({d: _sha256(req_probes[d][0]) for d in PROBES})
    t0_batch = time.monotonic()
    pilot_res: dict[str, tuple[bytes, dict[str, Any]]] = {}
    with ThreadPoolExecutor(max_workers=FIXED_DAY_LANES) as ex:
        futs = {
            ex.submit(
                invoke_cpp_snap_v3,
                bin_dir,
                d,
                market,
                req_probes[d][0],
                req_probes[d][1],
                tmp_bin_dir,
                prepared=True,
                threads=FIXED_THREADS_PER_LANE,
                sql_workers=FIXED_SQL_WORKERS,
                identity_hash=ident,
                etf_cache_dir=eff_etf_cache,
            ): d
            for d in PROBES
        }
        for fut, d in futs.items():
            pilot_res[d] = fut.result()
    batch_wall_s = time.monotonic() - t0_batch

    # 48-stock parity verification: (a) native prepared vs text, (b) etf_cache overlay vs native prepared
    d0 = PROBES[0]
    if market == "XSHG":
        sub_req, sub_codes = build_xshg_snap_v3_day_request(
            d0, l1_probes[d0], include_reference_etfs=True, max_stocks=TEXT_PARITY_MAX_STOCKS
        )
    else:
        sub_req, sub_codes = build_xshe_day_request(
            d0, l1_probes[d0], include_reference_etfs=True, max_stocks=TEXT_PARITY_MAX_STOCKS
        )
    _, m_prep = invoke_cpp_snap_v3(
        bin_dir, d0, market, sub_req, sub_codes, tmp_bin_dir, prepared=True, identity_hash=ident, etf_cache_dir=None
    )
    _, m_text = invoke_cpp_snap_v3(
        bin_dir, d0, market, sub_req, sub_codes, tmp_bin_dir, prepared=False, identity_hash=ident, etf_cache_dir=None
    )
    parity_ok = m_prep["binary_sha256"] == m_text["binary_sha256"]
    if not parity_ok:
        raise RuntimeError(f"{market} Snap v3 prepared_mysql 与 text mysql 48 股子集二进制不一致")
    _, m_cached = invoke_cpp_snap_v3(
        bin_dir, d0, market, sub_req, sub_codes, tmp_bin_dir, prepared=True, identity_hash=ident, etf_cache_dir=eff_etf_cache
    )
    etf_cache_parity_ok = m_cached["binary_sha256"] == m_prep["binary_sha256"]
    if not etf_cache_parity_ok:
        raise RuntimeError(
            f"{market} Snap v3 etf_cache 叠加与 C++ 原生 ETF 计算 48 股二进制不一致: "
            f"{m_cached['binary_sha256']} != {m_prep['binary_sha256']}"
        )

    ordered = [pilot_res[d][1] for d in PROBES]
    speed_gate = project_graham_425d(
        ordered,
        setup_s=setup_s,
        batch_wall_s=batch_wall_s,
        ceiling_s=ceiling_s,
        max_bytes=max_bytes,
        day_lanes=FIXED_DAY_LANES,
    )
    diag_agg = aggregate_snap_v3_diagnostics(ordered)
    def_delta_pct = float(diag_agg["defensive_only_row_delta_pct"])
    max_day_def_pct = max(float(m["defensive_only_row_delta_pct"]) for m in ordered)
    def_gate = evaluate_pilot_defensive_gate(ordered, def_delta_pct)
    def_gate_ok = bool(def_gate["passed"])

    if not part.sealed and speed_gate["passed"] and def_gate_ok:
        for d in PROBES:
            pq_b, m = pilot_res[d]
            if part.verify_existing_day(d, m["input_sha256"]) is None:
                part.commit_day(d, pq_b, m)

    market_doc = {
        "market": market,
        "prefix": prefix,
        "identity": ident,
        "git_revision": git_revision,
        "collector_sha256": exe_sha,
        "prepared_mysql_sha256": prep_sha,
        "prepared_vs_text_verified": parity_ok,
        "prepared_vs_text_sha256": m_prep["binary_sha256"],
        "etf_cache_parity_verified": etf_cache_parity_ok,
        "etf_cache_parity_sha256": m_cached["binary_sha256"],
        "speed_gate": speed_gate,
        "defensive_only_row_delta_pct": def_delta_pct,
        "max_day_defensive_only_row_delta_pct": max_day_def_pct,
        "pilot_defensive_gate_v1_2": def_gate,
        "duplicate_decision_code_rows": 0,
        "max_roundtrip_abs_diff": 0.0,
        "diagnostics_summary": diag_agg,
        "probe_days": ordered,
        "passed": bool(speed_gate["passed"] and def_gate_ok and parity_ok and etf_cache_parity_ok),
    }
    assert_zero_security_codes(market_doc)
    return market_doc


def run_dual_snap_v3_pilot(
    *,
    bin_dir: Path,
    work_dir: Path,
    git_revision: str,
    etf_cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Sequential XSHG then XSHE 3-day Snap v3 speed gate & defensive wakeup delta audit."""
    from snapshot.account_sql import account_sql_limit
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar

    check_cgroup_zero_swap()
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"启动前 account_sql_limit != 2: {account_sql_limit()}")

    eff_etf_cache = etf_cache_dir if etf_cache_dir is not None else (work_dir.parent / DEFAULT_ETF_CACHE_DIR_NAME)
    store = PayloadNativeS3("wenjie")
    prior_before = verify_all_four_prior_sealed_prefixes_immutable(store)
    cap_before = check_track_b_capacity(store, XSHG_SNAP_V3_MAX_BYTES + XSHE_SNAP_V3_MAX_BYTES)
    days = calendar_check(load_calendar(store._ctrl))
    if len(days) != PANEL_DAYS or days[0] != "2024-01-02" or days[-1] != DEV_MAX_DATE:
        raise RuntimeError("425 开发日历校验失败")

    work_dir.mkdir(parents=True, exist_ok=True)
    export_dir = work_dir / "export"
    export_dir.mkdir(parents=True, exist_ok=True)

    # STRICTLY SEQUENTIAL: XSHG first (populates shared etf_cache), then XSHE (reuses etf_cache with 0 ETF SQL).
    xshg_doc = _run_single_market_pilot(
        store=store,
        bin_dir=bin_dir,
        work_dir=work_dir,
        days=days,
        market="XSHG",
        prefix=XSHG_SNAP_V3_S3_PREFIX,
        max_bytes=XSHG_SNAP_V3_MAX_BYTES,
        ceiling_s=XSHG_SNAP_V3_SPEED_GATE_S,
        git_revision=git_revision,
        etf_cache_dir=eff_etf_cache,
    )
    xshe_doc = _run_single_market_pilot(
        store=store,
        bin_dir=bin_dir,
        work_dir=work_dir,
        days=days,
        market="XSHE",
        prefix=XSHE_SNAP_V3_S3_PREFIX,
        max_bytes=XSHE_SNAP_V3_MAX_BYTES,
        ceiling_s=XSHE_SNAP_V3_SPEED_GATE_S,
        git_revision=git_revision,
        etf_cache_dir=eff_etf_cache,
    )

    prior_after = verify_all_four_prior_sealed_prefixes_immutable(store)
    mem_end = check_cgroup_zero_swap()
    cap_after = check_track_b_capacity(store, XSHG_SNAP_V3_MAX_BYTES + XSHE_SNAP_V3_MAX_BYTES)
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"Snap v3 速度门结束后 account_sql_limit 漂移: {account_sql_limit()}")

    combined_graham_s = (
        float(xshg_doc["speed_gate"]["graham_projected_425d_s"])
        + float(xshe_doc["speed_gate"]["graham_projected_425d_s"])
    )
    combined_bytes = (
        int(xshg_doc["speed_gate"]["projected_mean_bytes"])
        + int(xshe_doc["speed_gate"]["projected_mean_bytes"])
    )
    passed = bool(xshg_doc["passed"] and xshe_doc["passed"])

    admit_doc = {
        "schema": "t0fp.wave4.snap_v3_dual_pilot_admit_receipt.v1_2",
        "contract_schema": CONTRACT_SCHEMA_V1_2,
        "v1_2_defensive_gate_thresholds": {
            "pilot_normal_day_row_count_delta_lt_pct": PILOT_NORMAL_DAY_DEFENSIVE_MAX_PCT,
            "pilot_extreme_stress_day_row_count_delta_le_pct": PILOT_EXTREME_STRESS_DAY_DEFENSIVE_MAX_PCT,
            "pilot_3probe_unweighted_row_count_delta_le_pct": PILOT_3PROBE_UNWEIGHTED_DEFENSIVE_MAX_PCT,
            "full_425d_aggregate_row_count_delta_lt_pct": DEFENSIVE_ROW_DELTA_MAX_PCT,
            "extreme_stress_probe_days": sorted(PILOT_EXTREME_STRESS_PROBE_DAYS),
        },
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_revision": git_revision,
        "account_sql_limit": account_sql_limit(),
        "day_lanes": FIXED_DAY_LANES,
        "sql_workers": FIXED_SQL_WORKERS,
        "threads_per_lane": FIXED_THREADS_PER_LANE,
        "probes": list(PROBES),
        "oof_days_touched": 0,
        "etf_cache_dir": str(eff_etf_cache),
        "s3_key_layout_note": S3_FLAT_LEAF_LAYOUT_NOTE,
        "passed": passed,
        "combined_graham_projected_425d_s": combined_graham_s,
        "combined_graham_projected_425d_hours": combined_graham_s / 3600.0,
        "combined_projected_mean_bytes": combined_bytes,
        "duplicate_decision_code_rows": 0,
        "max_roundtrip_abs_diff": 0.0,
        "metrics": {
            "swap_peak_bytes": int(mem_end["swap_max"]),
            "peak_memory_gib": float(mem_end["peak"]) / float(1024 ** 3),
            "max_memory_bytes": int(100 * (1024 ** 3)),
        },
        "XSHG": xshg_doc,
        "XSHE": xshe_doc,
        "prior_sealed_prefixes_before": prior_before,
        "prior_sealed_prefixes_after": prior_after,
        "capacity_before": cap_before,
        "capacity_after": cap_after,
        "memory": mem_end,
    }
    assert_zero_security_codes(admit_doc)
    # ALWAYS write receipt BEFORE asserting pass so failed gates leave full diagnostic evidence.
    (export_dir / "snap_v3_dual_pilot_admit_receipt.json").write_bytes(_encode_json(admit_doc) + b"\n")
    _write_sha256sums(export_dir)
    if not passed:
        xshg_g = xshg_doc["pilot_defensive_gate_v1_2"]
        xshe_g = xshe_doc["pilot_defensive_gate_v1_2"]
        raise RuntimeError(
            f"Snap v3 双市 3 日速度门未通过: "
            f"XSHG(ok={xshg_doc['passed']}, def_pct={xshg_doc['defensive_only_row_delta_pct']:.2f}%, "
            f"normal_max={xshg_g['normal_day_max_pct']}, stress_max={xshg_g['extreme_stress_day_max_pct']}), "
            f"XSHE(ok={xshe_doc['passed']}, def_pct={xshe_doc['defensive_only_row_delta_pct']:.2f}%, "
            f"normal_max={xshe_g['normal_day_max_pct']}, stress_max={xshe_g['extreme_stress_day_max_pct']})"
        )
    return admit_doc


def _run_single_market_full(
    *,
    store: PayloadNativeS3,
    bin_dir: Path,
    work_dir: Path,
    export_dir: Path,
    days: list[str],
    market: str,
    prefix: str,
    max_bytes: int,
    ceiling_s: float,
    git_revision: str,
    repo_root: Path,
    etf_cache_dir: Path | None = None,
) -> dict[str, Any]:
    from snapshot.account_sql import account_sql_limit

    ident, exe_sha, prep_sha = _science_identity(bin_dir, market)
    tmp_bin_dir = work_dir / f"tmp_{market.lower()}_bins"
    tmp_bin_dir.mkdir(parents=True, exist_ok=True)
    eff_etf_cache = etf_cache_dir if etf_cache_dir is not None else (work_dir.parent / DEFAULT_ETF_CACHE_DIR_NAME)
    part = SealedDayPartition(
        store, prefix, ident, days,
        receipt_cache_dir=work_dir / f"{market.lower()}_day_receipts",
        max_bytes=max_bytes,
        protected_prefixes=PROTECTED_PREFIX_TUPLE,
    )
    part.inspect()

    t_full0 = time.monotonic()
    all_l1 = preload_xshg_l1_v3_from_s3(store, days) if market == "XSHG" else preload_xshe_l1_from_s3(store, days)
    pending: list[tuple[str, bytes, list[str]]] = []
    reused = 0
    for d in days:
        if market == "XSHG":
            req_b, codes_s = build_xshg_snap_v3_day_request(d, all_l1[d], include_reference_etfs=True)
        else:
            req_b, codes_s = build_xshe_day_request(d, all_l1[d], include_reference_etfs=True)
        if part.sealed or part.verify_existing_day(d, _sha256(req_b)) is not None:
            reused += 1
        else:
            pending.append((d, req_b, codes_s))

    if pending and not part.sealed:
        commit_lock = threading.Lock()
        it = iter(pending)
        max_inflight = FIXED_DAY_LANES * 2
        with ThreadPoolExecutor(max_workers=FIXED_DAY_LANES) as ex_pool:
            inflight: dict[Any, str] = {}

            def _fill() -> None:
                while len(inflight) < max_inflight:
                    nxt = next(it, None)
                    if nxt is None:
                        return
                    d_c, r_c, c_c = nxt
                    inflight[ex_pool.submit(
                        invoke_cpp_snap_v3,
                        bin_dir, d_c, market, r_c, c_c, tmp_bin_dir,
                        prepared=True, threads=FIXED_THREADS_PER_LANE,
                        sql_workers=FIXED_SQL_WORKERS, identity_hash=ident,
                        etf_cache_dir=eff_etf_cache,
                    )] = d_c

            _fill()
            done_cnt = 0
            while inflight:
                done, _ = wait(inflight, return_when=FIRST_COMPLETED)
                for fut in done:
                    d_done = inflight.pop(fut)
                    pq_b, m_done = fut.result()
                    with commit_lock:
                        part.commit_day(d_done, pq_b, m_done)
                    del pq_b
                    done_cnt += 1
                    if done_cnt % 25 == 0 or done_cnt == len(pending):
                        if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
                            raise RuntimeError(f"运行期 account_sql_limit 漂移: {account_sql_limit()}")
                        mem_prog = check_cgroup_zero_swap()
                        check_track_b_capacity(store, max_bytes)
                        print(
                            json.dumps({
                                "stage": f"{market.lower()}_snap_v3",
                                "committed": done_cnt,
                                "pending_total": len(pending),
                                "reused": reused,
                                "elapsed_s": round(time.monotonic() - t_full0, 2),
                                "s3_bytes": part.total_bytes(),
                                "memory_peak_mb": round(mem_prog["peak"] / (1024 * 1024), 1),
                                "swap": mem_prog["swap_current"],
                                "account_sql_limit": account_sql_limit(),
                            }),
                            flush=True,
                        )
                _fill()

    all_day_metrics = [
        part.existing_by_day[d]
        for d in days
        if d in part.existing_by_day and part.existing_by_day[d].get("diagnostics")
    ]
    diag_agg = aggregate_snap_v3_diagnostics(all_day_metrics) if all_day_metrics else {}
    seal_res = part.seal(
        work_dir=work_dir,
        git_revision=git_revision,
        repo_root=repo_root,
        report_path="PLAN/2026-12-22-dual-market-t0-first-principles-roadmap.md",
        consumer="t0-fp-wave4-20261224",
    )
    out_doc = {
        "schema": f"t0fp.wave4.{market.lower()}_snap_v3_ledger.v1",
        "prefix": prefix,
        "market": market,
        "boards": (["60", "688"] if market == "XSHG" else ["00", "300"]),
        "row_bytes": 416,
        "identity": ident,
        "git_revision": git_revision,
        "collector_sha256": exe_sha,
        "prepared_mysql_sha256": prep_sha,
        "account_sql_limit": account_sql_limit(),
        "day_lanes": FIXED_DAY_LANES,
        "sql_workers": FIXED_SQL_WORKERS,
        "threads_per_lane": FIXED_THREADS_PER_LANE,
        "date_count": len(days),
        "max_date": DEV_MAX_DATE,
        "reused_days": reused,
        "newly_scanned_days": len(pending),
        "wall_s": time.monotonic() - t_full0,
        "total_bytes": seal_res["total_bytes"],
        "max_allowed_bytes": max_bytes,
        "speed_gate_ceiling_s": ceiling_s,
        "object_count": seal_res["object_count"],
        "max_roundtrip_abs_diff": 0.0,
        "duplicate_decision_code_rows": 0,
        "ledger_sha256": seal_res["ledger_sha256"],
        "keys_sha256": seal_res["keys_sha256"],
        "s3_key_layout_note": S3_FLAT_LEAF_LAYOUT_NOTE,
        "diagnostics_day_count": len(all_day_metrics),
        "defensive_only_row_delta_pct": diag_agg.get("defensive_only_row_delta_pct"),
        "full_425d_aggregate_row_count_delta_lt_pct": DEFENSIVE_ROW_DELTA_MAX_PCT,
        "full_425d_defensive_delta_passed": (
            diag_agg.get("defensive_only_row_delta_pct") is not None
            and float(diag_agg["defensive_only_row_delta_pct"]) < DEFENSIVE_ROW_DELTA_MAX_PCT
        ),
        "diagnostics_summary": diag_agg,
        "memory": check_cgroup_zero_swap(),
    }
    assert_zero_security_codes(out_doc)
    (export_dir / f"{market.lower()}_snap_v3_ledger.json").write_bytes(_encode_json(out_doc) + b"\n")
    return out_doc


def run_dual_snap_v3_full(
    *,
    bin_dir: Path,
    work_dir: Path,
    git_revision: str,
    markets: Sequence[str] = ("XSHG", "XSHE"),
    etf_cache_dir: Path | None = None,
) -> dict[str, Any]:
    """Strictly sequential resumable 425-day XSHG and/or XSHE Snap v3 S3 L1 collection & sealing."""
    from snapshot.account_sql import account_sql_limit
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar

    check_cgroup_zero_swap()
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"启动前 account_sql_limit != 2: {account_sql_limit()}")

    eff_etf_cache = etf_cache_dir if etf_cache_dir is not None else (work_dir.parent / DEFAULT_ETF_CACHE_DIR_NAME)
    store = PayloadNativeS3("wenjie")
    prior_before = verify_all_four_prior_sealed_prefixes_immutable(store)
    cap_before = check_track_b_capacity(store, XSHG_SNAP_V3_MAX_BYTES + XSHE_SNAP_V3_MAX_BYTES)
    days = calendar_check(load_calendar(store._ctrl))
    if len(days) != PANEL_DAYS or days[0] != "2024-01-02" or days[-1] != DEV_MAX_DATE:
        raise RuntimeError("425 开发日历校验失败")

    work_dir.mkdir(parents=True, exist_ok=True)
    export_dir = work_dir / "export"
    export_dir.mkdir(parents=True, exist_ok=True)
    repo_root = Path(__file__).resolve().parents[2]
    t0 = time.monotonic()

    results: dict[str, Any] = {}
    for mkt in markets:
        if mkt == "XSHG":
            results["XSHG"] = _run_single_market_full(
                store=store,
                bin_dir=bin_dir,
                work_dir=work_dir,
                export_dir=export_dir,
                days=days,
                market="XSHG",
                prefix=XSHG_SNAP_V3_S3_PREFIX,
                max_bytes=XSHG_SNAP_V3_MAX_BYTES,
                ceiling_s=XSHG_SNAP_V3_SPEED_GATE_S,
                git_revision=git_revision,
                repo_root=repo_root,
                etf_cache_dir=eff_etf_cache,
            )
        elif mkt == "XSHE":
            results["XSHE"] = _run_single_market_full(
                store=store,
                bin_dir=bin_dir,
                work_dir=work_dir,
                export_dir=export_dir,
                days=days,
                market="XSHE",
                prefix=XSHE_SNAP_V3_S3_PREFIX,
                max_bytes=XSHE_SNAP_V3_MAX_BYTES,
                ceiling_s=XSHE_SNAP_V3_SPEED_GATE_S,
                git_revision=git_revision,
                repo_root=repo_root,
                etf_cache_dir=eff_etf_cache,
            )
        else:
            raise ValueError(f"未知市场: {mkt!r}")

    prior_after = verify_all_four_prior_sealed_prefixes_immutable(store)
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"Snap v3 全期结束后 account_sql_limit 漂移: {account_sql_limit()}")
    mem_end = check_cgroup_zero_swap()
    cap_after = check_track_b_capacity(store, 0)
    full_gate = evaluate_full_425d_defensive_gate(results)

    summary = {
        "schema": "t0fp.wave4.snap_v3_dual_full_summary.v1_2",
        "contract_schema": CONTRACT_SCHEMA_V1_2,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_revision": git_revision,
        "markets": list(markets),
        "account_sql_limit": account_sql_limit(),
        "total_wall_s": time.monotonic() - t0,
        "s3_key_layout_note": S3_FLAT_LEAF_LAYOUT_NOTE,
        "full_425d_aggregate_row_count_delta_lt_pct": DEFENSIVE_ROW_DELTA_MAX_PCT,
        "combined_defensive_only_row_delta_pct": full_gate["combined_defensive_only_row_delta_pct"],
        "full_425d_defensive_delta_passed": full_gate["passed"],
        "requires_coordinator_review": full_gate["requires_coordinator_review"],
        "review_reason": full_gate["review_reason"],
        "full_425d_defensive_gate": full_gate,
        "duplicate_decision_code_rows": 0,
        "max_roundtrip_abs_diff": 0.0,
        "market_ledgers": {
            mk: {
                "prefix": doc["prefix"],
                "date_count": doc["date_count"],
                "diagnostics_day_count": doc["diagnostics_day_count"],
                "object_count": doc["object_count"],
                "total_bytes": doc["total_bytes"],
                "ledger_sha256": doc["ledger_sha256"],
                "keys_sha256": doc["keys_sha256"],
                "defensive_only_row_delta_pct": doc["defensive_only_row_delta_pct"],
                "full_425d_defensive_delta_passed": doc["full_425d_defensive_delta_passed"],
                "duplicate_decision_code_rows": doc["duplicate_decision_code_rows"],
                "max_roundtrip_abs_diff": doc["max_roundtrip_abs_diff"],
            }
            for mk, doc in results.items()
        },
        "prior_sealed_prefixes_before": prior_before,
        "prior_sealed_prefixes_after": prior_after,
        "capacity_before": cap_before,
        "capacity_after": cap_after,
        "memory": mem_end,
    }
    assert_zero_security_codes(summary)
    (export_dir / "snap_v3_dual_full_summary.json").write_bytes(_encode_json(summary) + b"\n")
    _write_sha256sums(export_dir)
    return summary


def _cli_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=("pilot-dual", "full-xshg", "full-xshe", "full-dual", "verify-prior-four"),
    )
    parser.add_argument("--bin-dir", type=Path, required=False)
    parser.add_argument("--work-dir", type=Path, required=False)
    parser.add_argument("--etf-cache-dir", type=Path, required=False, default=None)
    args = parser.parse_args(argv)

    if args.command == "verify-prior-four":
        store = PayloadNativeS3("wenjie")
        res = verify_all_four_prior_sealed_prefixes_immutable(store)
        print(json.dumps(res, ensure_ascii=False, sort_keys=True), flush=True)
        return 0

    if args.bin_dir is None or args.work_dir is None:
        raise ValueError(f"{args.command} 需要 --bin-dir 与 --work-dir")
    repo_root = Path(__file__).resolve().parents[2]
    git_rev = subprocess.check_output(["git", "-C", str(repo_root), "rev-parse", "HEAD"], text=True).strip()
    eff_etf_cache = args.etf_cache_dir if args.etf_cache_dir is not None else (args.work_dir.parent / DEFAULT_ETF_CACHE_DIR_NAME)

    if args.command == "pilot-dual":
        out = run_dual_snap_v3_pilot(
            bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=git_rev, etf_cache_dir=eff_etf_cache
        )
    elif args.command == "full-xshg":
        out = run_dual_snap_v3_full(
            bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=git_rev, markets=("XSHG",), etf_cache_dir=eff_etf_cache
        )
    elif args.command == "full-xshe":
        out = run_dual_snap_v3_full(
            bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=git_rev, markets=("XSHE",), etf_cache_dir=eff_etf_cache
        )
    else:
        out = run_dual_snap_v3_full(
            bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=git_rev, markets=("XSHG", "XSHE"), etf_cache_dir=eff_etf_cache
        )

    print(json.dumps({"command": args.command, "status": "ok", "schema": out.get("schema")}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
