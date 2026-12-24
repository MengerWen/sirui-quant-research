"""Wave 4 Route 1 Track 1: Dual-market Snap v4 (448B, 112 cols) + L2 v3 (48B, 75s sliding window) pilot & 425-day sealed S3 L1 runner."""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Mapping, Sequence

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
    PayloadNativeS3,
    check_cgroup_zero_swap,
)
from .panel_v4_schema import (
    CUTOFF_L2_FEATURE_COLS,
    FLAG_ENTRY_NEXT_BUY_LOCKED,
    FLAG_ENTRY_NEXT_SELL_LOCKED,
    FLAG_IS_ST,
    FLAG_L1_HALTED,
    FLAG_OPEN5M_RCLOCK_TIMELY,
    L2_V3_REQUIRED_COLS,
    L2_V3_ROW_DTYPE,
    OPEN5M_TIMELY_CUTOFF_NS,
    PANEL_V3_APPENDED_DEPTH_COLS,
    PANEL_V4_APPENDED_COLS,
    PANEL_V4_ROW_DTYPE,
    PM_AUCTION_NS,
    PM_WAKE_MAX_V4_NS,
    SECOND_NS,
    TRIG_DEFENSIVE_MASK,
    TRIG_GRID,
    TRIG_OFFENSIVE_MASK,
    assert_lossless_table_roundtrip,
    binary_to_l2_v3_table,
    binary_to_panel_v4_table,
    count_duplicate_decision_code_rows,
    encode_lossless_zstd3_parquet_v4,
    extract_l2_decision_input_bytes_from_bin,
    extract_l2_decision_input_bytes_from_table,
    read_sealed_parquet_bytes,
)
from .snap_v3_runner import (
    ALL_FOUR_PRIOR_SEALED_PREFIXES,
    DEFAULT_ETF_CACHE_DIR_NAME,
    ETF_BROAD_CHINEXT_CODES,
    ETF_BROAD_MAIN_CODES,
    ETF_REF_CODES_SORTED,
    PROTECTED_PREFIX_TUPLE,
    S3_FLAT_LEAF_LAYOUT_NOTE,
    _eval_etf_ret_bp,
    _write_sha256sums,
    load_or_build_day_etf_cache,
    preload_xshg_l1_v3_from_s3,
    verify_all_four_prior_sealed_prefixes_immutable,
)
from .xshe_panel_runner import (
    INDUSTRY_TO_SECTOR_ETF_159,
    SealedDayPartition,
    TEXT_PARITY_MAX_STOCKS,
    XSHE_REFERENCE_ETFS,
    _encode_json,
    _fmt_opt_price,
    _list_parquet_keys_recursive,
    _sha256,
    check_track_b_capacity,
    project_graham_425d,
    select_xshg_parity_subset,
)

CONTRACT_SCHEMA_ROUTE1 = "t0fp.wave4.route1_three_track_interface_contract.v1_1"
ALL_ROUTE1_STAGES: tuple[str, ...] = ("XSHG_SNAP_V4", "XSHE_SNAP_V4", "XSHG_L2_V3", "XSHE_L2_V3")
ROUTE1_PROBES: tuple[str, ...] = ("2024-01-02", "2024-06-24", "2024-10-08")
ROUTE1_STRATIFIED_WEIGHTS: tuple[float, ...] = (0.45, 0.45, 0.10)

WANGLY_CALENDAR_KEY = "outputs/sirui/imported/wenjie/factor-candidates-reference/fc-batch1a-rq-20261102-r01/calendar.json"
WANGLY_L1_MANIFEST_KEY = "outputs/sirui/factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs/manifest.json"
WANGLY_L1_MANIFEST_SHA256 = "ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a"
WANGLY_INDUSTRY_PREFIX = "outputs/sirui/imported/wenjie/factor-candidates-reference/fc-batch1a-rq-20261102-r01/industry/"
HDD_STORE_FORBIDDEN_ROOTS: tuple[str, ...] = ("/home/wangly/hdd-store", "/home/wenjie/hdd-store")
MIN_LOCAL_STAGING_FREE_BYTES = 20 << 30
DEFAULT_WANGLY_IMPORT_DIR = Path("/home/wenjie/hdd-store/outputs/sirui/imported/wangly/t0fp-wave4/route1-xshe-v4-20261224")

XSHG_SNAP_V4_S3_PREFIX = "outputs/sirui/trials/t0fp-wave4-xshg-snap-v4-20261224/"
XSHE_SNAP_V4_S3_PREFIX = "outputs/sirui/trials/t0fp-wave4-xshe-snap-v4-20261224/"
XSHG_L2_V3_S3_PREFIX = "outputs/sirui/trials/t0fp-wave4-xshg-l2-v3-20261224/"
XSHE_L2_V3_S3_PREFIX = "outputs/sirui/trials/t0fp-wave4-xshe-l2-v3-20261224/"

# Individual generous ceilings; binding Route 1 v1_1 pilot gates live in evaluate_route1_pilot_v1_1_gate.
XSHG_SNAP_V4_MAX_BYTES = 7_500_000_000
XSHE_SNAP_V4_MAX_BYTES = 9_500_000_000
XSHG_L2_V3_MAX_BYTES = 3_000_000_000
XSHE_L2_V3_MAX_BYTES = 4_000_000_000
ROUTE1_COMBINED_MAX_BYTES = 18_000_000_000
ROUTE1_DUAL_SNAP_MAX_WALL_S = 12_600.0              # 3.5 hours
ROUTE1_COMBINED_STRATIFIED_MAX_WALL_S = 23_400.0    # 6.5 hours
ROUTE1_COMBINED_UNWEIGHTED_MAX_WALL_S = 27_000.0    # 7.5 hours

STAGE_MAX_BYTES: dict[str, int] = {
    "XSHG_SNAP_V4": XSHG_SNAP_V4_MAX_BYTES,
    "XSHE_SNAP_V4": XSHE_SNAP_V4_MAX_BYTES,
    "XSHG_L2_V3": XSHG_L2_V3_MAX_BYTES,
    "XSHE_L2_V3": XSHE_L2_V3_MAX_BYTES,
}
DAILY_REF_PRIOR_START_YM = "2023-11"
PRIOR_T3M_WINDOW_DAYS = 20
BARS_3M_PER_DAY = 80.0  # 240 continuous minutes / 3 minutes
XSHG_OUTAGE_DAY = "2024-09-27"
THIN_BOOK_THRESHOLD_RMB = 100_000.0


def _iter_months(start_ym: str, end_ym: str) -> list[str]:
    sy, sm = int(start_ym[:4]), int(start_ym[5:7])
    ey, em = int(end_ym[:4]), int(end_ym[5:7])
    out: list[str] = []
    y, m = sy, sm
    while (y, m) <= (ey, em):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            m = 1
            y += 1
    return out


def compute_causal_prior_t3m_map(
    turnover_records: Sequence[tuple[str, str, str, float]],
    wanted_days: Sequence[str],
    *,
    window_days: int = PRIOR_T3M_WINDOW_DAYS,
) -> dict[tuple[str, str, str], float]:
    """Compute strictly <= T-1 rolling 20-active-day median 3m turnover (total_turnover / 80).

    Pure function over (date, market, code, total_turnover) tuples: mutating day T's turnover
    can never affect day T's prior_t3m_rmb.
    """
    wanted_set = set(str(d) for d in wanted_days)
    for d in wanted_set:
        if d > DEV_MAX_DATE:
            raise ValueError(f"prior_t3m_rmb 目标日期越过开发期上界: {d}")

    by_sec: dict[tuple[str, str], list[tuple[str, float]]] = {}
    for d_raw, mkt_raw, code_raw, turn_raw in turnover_records:
        ds = str(d_raw)[:10]
        if ds > DEV_MAX_DATE:
            continue
        by_sec.setdefault((str(mkt_raw), str(code_raw)[:6]), []).append((ds, float(turn_raw)))

    out: dict[tuple[str, str, str], float] = {}
    for (mkt, code), pts in by_sec.items():
        pts.sort(key=lambda x: x[0])
        dq: deque[float] = deque(maxlen=window_days)
        for ds, turn_val in pts:
            if ds in wanted_set and len(dq) > 0:
                out[(ds, mkt, code)] = float(np.median(np.fromiter(dq, dtype=np.float64))) / BARS_3M_PER_DAY
            if np.isfinite(turn_val) and turn_val > 0.0:
                dq.append(turn_val)
    return out


def preload_daily_ref_priors_from_s3(
    store: PayloadNativeS3,
    wanted_days: Sequence[str],
) -> tuple[dict[tuple[str, str, str], str], dict[tuple[str, str, str], float]]:
    """Zero-SQL load of authoritative prev_close and strictly <= T-1 20d median prior_t3m_rmb."""
    days_sorted = sorted({str(d) for d in wanted_days})
    if not days_sorted:
        return {}, {}
    max_ym = days_sorted[-1][:7]
    if max_ym > DEV_MAX_DATE[:7]:
        raise ValueError(f"daily_ref 预载月份越界: {max_ym}")
    months = _iter_months(DAILY_REF_PRIOR_START_YM, max_ym)
    wanted_set = set(days_sorted)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)

    prev_close_map: dict[tuple[str, str, str], str] = {}
    turnover_records: list[tuple[str, str, str, float]] = []
    for ym in months:
        ref_key = f"outputs/sirui/published/barra-pit-rescued-20261207/daily_ref/stock/{ym}.parquet"
        ref_raw = store.get(ref_key)
        if ref_raw is None:
            raise FileNotFoundError(f"缺少 barra-pit daily_ref 月表: {ref_key}")
        tbl = cat.read_parquet_bytes(
            ref_raw,
            columns=["date", "code", "market", "prev_close", "total_turnover"],
            has_verified_partition_bound=False,
            source_label=ref_key,
            date_col="date",
        ).to_pydict()
        for d_v, c_v, mk_v, pc_v, tt_v in zip(
            tbl["date"], tbl["code"], tbl["market"], tbl["prev_close"], tbl["total_turnover"],
        ):
            ds = str(d_v)[:10]
            mk = str(mk_v)
            if mk not in ("XSHG", "XSHE"):
                continue
            cs = str(c_v)[:6]
            if len(cs) != 6 or not cs.isdigit():
                continue
            if mk == "XSHG" and not (cs.startswith("60") or cs.startswith("688")):
                continue
            if mk == "XSHE" and not (cs.startswith("00") or cs.startswith("30")):
                continue
            tt_f = np.nan if tt_v is None else float(tt_v)
            if ds in wanted_set:
                pc_s = _fmt_opt_price(pc_v)
                if pc_s is not None:
                    prev_close_map[(ds, mk, cs)] = pc_s
            turnover_records.append((ds, mk, cs, tt_f))

    prior_t3m_map = compute_causal_prior_t3m_map(turnover_records, days_sorted)
    return prev_close_map, prior_t3m_map


def preload_xshe_l1_v4_from_s3(
    store: PayloadNativeS3,
    days: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    """Zero-SQL preload of XSHE (00 + 30x including 302xxx ChiNext) L1 universe via DevSealedCatalog."""
    wanted_days = sorted({str(d) for d in days})
    wanted_set = set(wanted_days)
    months = sorted({d[:7] for d in wanted_days})
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)

    dp_all = _list_parquet_keys_recursive(store, "outputs/sirui/algobench/anchors/raw/reference/daily_price/")
    st_all = _list_parquet_keys_recursive(store, "outputs/sirui/algobench/anchors/raw/reference/st_status/")
    dp_by_ym: dict[str, str] = {}
    for k in dp_all:
        if "xshe" not in k:
            continue
        m = re.search(r"year=(\d{4})/month=(\d{2})/", k)
        if m:
            dp_by_ym[f"{m.group(1)}-{m.group(2)}"] = k
    st_by_ym: dict[str, str] = {}
    for k in st_all:
        if "xshe" not in k:
            continue
        m = re.search(r"year=(\d{4})/month=(\d{2})/", k)
        if m:
            st_by_ym[f"{m.group(1)}-{m.group(2)}"] = k

    by_day: dict[str, list[dict[str, Any]]] = {}
    for ym in months:
        if ym > DEV_MAX_DATE[:7]:
            raise ValueError(f"深市 L1 预载月份越界: {ym}")
        ref_key = f"outputs/sirui/published/barra-pit-rescued-20261207/daily_ref/stock/{ym}.parquet"
        ref_raw = store.get(ref_key)
        if ref_raw is None:
            raise FileNotFoundError(f"缺少深市 daily_ref 月表: {ref_key}")
        t_ref = cat.read_parquet_bytes(
            ref_raw,
            columns=["date", "code", "market", "limit_up", "limit_down", "is_suspended", "industry"],
            has_verified_partition_bound=False,
            source_label=ref_key,
            date_col="date",
        ).to_pydict()

        dp_key = dp_by_ym.get(ym)
        st_key = st_by_ym.get(ym)
        if not dp_key or not st_key:
            raise FileNotFoundError(f"缺少 {ym} 深市 daily_price 或 st_status 缓存")
        t_dp = cat.read_parquet_bytes(
            store.get(dp_key),
            columns=["date", "code", "num_trades", "is_suspended"],
            has_verified_partition_bound=False,
            source_label=dp_key,
            date_col="date",
        ).to_pydict()
        t_st = cat.read_parquet_bytes(
            store.get(st_key),
            columns=["date", "code", "is_st"],
            has_verified_partition_bound=False,
            source_label=st_key,
            date_col="date",
        ).to_pydict()

        dp_map: dict[tuple[str, str], tuple[int, bool]] = {}
        for d_v, c_v, tr_v, susp_v in zip(t_dp["date"], t_dp["code"], t_dp["num_trades"], t_dp["is_suspended"]):
            ds = str(d_v)[:10]
            if ds not in wanted_set:
                continue
            cs = str(c_v)[:6]
            if not (cs.startswith("00") or cs.startswith("30")):
                continue
            tr_i = 0 if tr_v is None or (isinstance(tr_v, float) and np.isnan(tr_v)) else int(tr_v)
            dp_map[(ds, cs)] = (max(0, tr_i), bool(susp_v))

        st_map: dict[tuple[str, str], bool] = {}
        for d_v, c_v, is_st_v in zip(t_st["date"], t_st["code"], t_st["is_st"]):
            ds = str(d_v)[:10]
            if ds not in wanted_set:
                continue
            cs = str(c_v)[:6]
            if not (cs.startswith("00") or cs.startswith("30")):
                continue
            st_map[(ds, cs)] = bool(is_st_v)

        day_buckets: dict[str, dict[str, dict[str, Any]]] = {}
        for d_v, c_v, mk_v, lu_v, ld_v, susp_v, ind_v in zip(
            t_ref["date"],
            t_ref["code"],
            t_ref["market"],
            t_ref["limit_up"],
            t_ref["limit_down"],
            t_ref["is_suspended"],
            t_ref["industry"],
        ):
            ds = str(d_v)[:10]
            if ds not in wanted_set or str(mk_v) != "XSHE":
                continue
            cs = str(c_v)[:6]
            if not (cs.startswith("00") or cs.startswith("30")) or len(cs) != 6 or not cs.isdigit():
                continue
            tr_i, dp_susp = dp_map.get((ds, cs), (0, True))
            halted = bool(susp_v) or bool(dp_susp) or (tr_i == 0)
            up_s = "NULL" if lu_v is None or not np.isfinite(float(lu_v)) or float(lu_v) <= 0.0 else f"{float(lu_v):.6f}"
            dn_s = "NULL" if ld_v is None or not np.isfinite(float(ld_v)) or float(ld_v) <= 0.0 else f"{float(ld_v):.6f}"
            ind_s = "" if ind_v is None else str(ind_v)
            sec_etf = INDUSTRY_TO_SECTOR_ETF_159.get(ind_s, "159915" if cs.startswith("30") else "159922")
            day_buckets.setdefault(ds, {})[cs] = {
                "code": cs,
                "trades": int(tr_i),
                "halted": halted,
                "up": up_s,
                "down": dn_s,
                "st": bool(st_map.get((ds, cs), False)),
                "sector_etf": sec_etf,
            }

        for ds, stock_dict in day_buckets.items():
            rows = [stock_dict[c] for c in sorted(stock_dict)]
            if len(rows) < 2500:
                raise RuntimeError(f"{ds} 深市 XSHE L1 证券池数量异常偏低: {len(rows)}")
            by_day[ds] = rows

    missing = [d for d in wanted_days if d not in by_day]
    if missing:
        raise RuntimeError(f"深市 S3 L1 缓存缺失交易日: {missing[:5]} (共 {len(missing)} 天)")
    return by_day


def apply_cached_etf_features_to_raw_v4_buffer(
    raw_bin: bytes,
    codes_sorted: Sequence[str],
    sector_etf_by_code: Mapping[str, str],
    etf_series: Mapping[str, tuple[np.ndarray, np.ndarray]],
) -> bytes:
    """Vectorized exact mirror of C++ causal 159xxx ETF lead-lag overlay onto a 448B PanelRowV4 buffer."""
    if not raw_bin:
        return raw_bin
    if len(raw_bin) % PANEL_V4_ROW_DTYPE.itemsize != 0:
        raise ValueError(f"PanelRowV4 buffer length {len(raw_bin)} is not a multiple of 448")
    buf = bytearray(raw_bin)
    rec = np.frombuffer(buf, dtype=PANEL_V4_ROW_DTYPE)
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
        raise RuntimeError("ETF 共享缓存叠加 v4 违反因果律: max_feature_available_at_ns > decision_at_ns")
    rec["max_feature_available_at_ns"] = max_av
    return bytes(buf)


def build_snap_v4_day_request(
    day: str,
    market: str,
    l1_rows: list[dict[str, Any]],
    prev_close_map: Mapping[tuple[str, str, str], str],
    prior_t3m_map: Mapping[tuple[str, str, str], float],
    *,
    include_reference_etfs: bool = True,
    max_stocks: int | None = None,
) -> tuple[bytes, list[str]]:
    """Build market-isolated Snap v4 request JSON enriched with authoritative prev_close and <= T-1 prior_t3m_rmb."""
    mkt = market.upper()
    if mkt not in ("XSHG", "XSHE"):
        raise ValueError(f"未知市场: {market!r}")
    if day > DEV_MAX_DATE:
        raise ValueError(f"Snap v4 请求日期越界: {day}")

    rows_src = (
        select_xshg_parity_subset(l1_rows, max_stocks)
        if (max_stocks is not None and mkt == "XSHG")
        else (sorted(l1_rows, key=lambda r: r["code"])[:max_stocks] if max_stocks is not None else sorted(l1_rows, key=lambda r: r["code"]))
    )
    if not rows_src:
        raise ValueError(f"{mkt} {day} Snap v4 证券池为空")

    enriched: list[dict[str, Any]] = []
    codes_sorted: list[str] = []
    for r in rows_src:
        c = str(r["code"])
        if mkt == "XSHG" and not (len(c) == 6 and c.isdigit() and (c.startswith("60") or c.startswith("688"))):
            raise ValueError(f"{day} 沪市请求含非法证券前缀")
        if mkt == "XSHE" and not (len(c) == 6 and c.isdigit() and (c.startswith("00") or c.startswith("30"))):
            raise ValueError(f"{day} 深市请求含非法证券前缀")
        if codes_sorted and codes_sorted[-1] >= c:
            raise ValueError(f"{mkt} {day} 证券代码未严格升序或存在重复")
        codes_sorted.append(c)

        item = dict(r)
        pc = prev_close_map.get((day, mkt, c))
        if pc is not None:
            item["prev_close"] = pc
        pt3m = prior_t3m_map.get((day, mkt, c))
        if pt3m is not None and np.isfinite(pt3m) and pt3m > 0.0:
            item["prior_t3m_rmb"] = float(pt3m)
        enriched.append(item)

    payload: dict[str, Any] = {"date": day, "stocks": enriched}
    if include_reference_etfs:
        payload["reference_etfs"] = list(XSHE_REFERENCE_ETFS)
    return _encode_json(payload), codes_sorted


def _strip_etfs_from_request(request_bytes: bytes) -> bytes:
    payload = json.loads(request_bytes)
    payload.pop("reference_etfs", None)
    return _encode_json(payload)


def compute_snap_v4_table_audit(table: pa.Table) -> dict[str, Any]:
    """Compute zero-security-code thin-book, open5m timeliness, and wakeup trigger audit stats from Arrow table."""
    n_rows = int(table.num_rows)
    if n_rows == 0:
        return {
            "panel_rows": 0,
            "thin_buy_entries": 0,
            "thin_buy_unlocked": 0,
            "thin_buy_extra_bp_pos": 0,
            "thin_buy_extra_bp_mean": 0.0,
            "thin_sell_entries": 0,
            "thin_sell_unlocked": 0,
            "thin_sell_extra_bp_pos": 0,
            "thin_sell_extra_bp_mean": 0.0,
            "phys_buy_locked_entries": 0,
            "phys_sell_locked_entries": 0,
            "early_open5m_flag_violations": 0,
            "ge_open5m_cutoff_rows": 0,
            "ge_open5m_cutoff_timely_rows": 0,
            "ge_open5m_cutoff_timely_rate": 0.0,
            "wakeup_rows": 0,
            "defensive_only_rows": 0,
        }

    flags = table["state_flags"].to_numpy(zero_copy_only=False)
    trig = table["trigger_kind"].to_numpy(zero_copy_only=False)
    dec_ns = table["decision_at_ns"].to_numpy(zero_copy_only=False)
    nx_ask_d10 = table["entry_next_d10_ask_rmb"].to_numpy(zero_copy_only=False)
    nx_bid_d10 = table["entry_next_d10_bid_rmb"].to_numpy(zero_copy_only=False)
    buy_extra = table["entry_buy_sweep_extra_bp"].to_numpy(zero_copy_only=False)
    sell_extra = table["entry_sell_sweep_extra_bp"].to_numpy(zero_copy_only=False)

    buy_locked = (flags & FLAG_ENTRY_NEXT_BUY_LOCKED) != 0
    sell_locked = (flags & FLAG_ENTRY_NEXT_SELL_LOCKED) != 0

    thin_b = (nx_ask_d10 > 0.0) & (nx_ask_d10 < THIN_BOOK_THRESHOLD_RMB)
    thin_s = (nx_bid_d10 > 0.0) & (nx_bid_d10 < THIN_BOOK_THRESHOLD_RMB)
    thin_b_unl = thin_b & (~buy_locked)
    thin_s_unl = thin_s & (~sell_locked)

    early = dec_ns < OPEN5M_TIMELY_CUTOFF_NS
    late = ~early
    timely = (flags & FLAG_OPEN5M_RCLOCK_TIMELY) != 0
    late_cnt = int(np.count_nonzero(late))
    late_timely_cnt = int(np.count_nonzero(late & timely))

    return {
        "panel_rows": n_rows,
        "thin_buy_entries": int(np.count_nonzero(thin_b)),
        "thin_buy_unlocked": int(np.count_nonzero(thin_b_unl)),
        "thin_buy_extra_bp_pos": int(np.count_nonzero(thin_b_unl & (buy_extra > 0.0))),
        "thin_buy_extra_bp_mean": float(np.mean(buy_extra[thin_b_unl])) if np.any(thin_b_unl) else 0.0,
        "thin_sell_entries": int(np.count_nonzero(thin_s)),
        "thin_sell_unlocked": int(np.count_nonzero(thin_s_unl)),
        "thin_sell_extra_bp_pos": int(np.count_nonzero(thin_s_unl & (sell_extra > 0.0))),
        "thin_sell_extra_bp_mean": float(np.mean(sell_extra[thin_s_unl])) if np.any(thin_s_unl) else 0.0,
        "phys_buy_locked_entries": int(np.count_nonzero(buy_locked)),
        "phys_sell_locked_entries": int(np.count_nonzero(sell_locked)),
        "early_open5m_flag_violations": int(np.count_nonzero(early & timely)),
        "ge_open5m_cutoff_rows": late_cnt,
        "ge_open5m_cutoff_timely_rows": late_timely_cnt,
        "ge_open5m_cutoff_timely_rate": float(late_timely_cnt) / late_cnt if late_cnt > 0 else 0.0,
        "wakeup_rows": int(np.count_nonzero(trig != TRIG_GRID)),
        "defensive_only_rows": int(np.count_nonzero((trig != TRIG_GRID) & ((trig & TRIG_OFFENSIVE_MASK) == 0) & ((trig & TRIG_DEFENSIVE_MASK) != 0))),
    }


def invoke_cpp_snap_v4(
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
    return_decisions_bin: bool = False,
) -> tuple[bytes, dict[str, Any], bytes | None]:
    """Invoke C++20 collect_fullday_snapshot_panel --v4 (448B) with shared etf_cache overlay & lossless roundtrip."""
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
    with tempfile.NamedTemporaryFile(dir=tmp_dir, prefix=f"{mkt.lower()}_v4_{day}_", suffix=".bin", delete=False) as tf:
        tmp_bin = Path(tf.name)
    try:
        cmd = [str(exe), "--v4", str(threads), str(tmp_bin)]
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

    if int(receipt.get("schema_version", -1)) != 4 or int(receipt.get("row_bytes", -1)) != 448:
        raise RuntimeError(f"{mkt} {day} Snap v4 回执 ABI 异常: {receipt.get('schema_version')}/{receipt.get('row_bytes')}")
    if len(raw_bin) != int(receipt["binary_bytes"]) or _sha256(raw_bin) != receipt["binary_sha256"]:
        raise RuntimeError(f"{mkt} {day} Snap v4 二进制长度或 SHA-256 校验失败")
    for m in receipt["telemetry"]:
        if m["max_rows"] > 1_000_000 or m["max_bytes"] > (64 << 20):
            raise RuntimeError(f"{mkt} {day} Snap v4 Doris 分页超出 100 万行 / 64 MiB 预算")

    etf_tel = receipt["etf_telemetry"]
    etf_ref_count = int(receipt["reference_etf_count"])
    etf_rows_loaded = int(receipt["etf_ref_rows_loaded"])
    if use_etf_cache and etf_cache_dir is not None:
        etf_series, etf_tel = load_or_build_day_etf_cache(day, etf_cache_dir)
        if int(etf_tel.get("max_rows", 0)) > 1_000_000 or int(etf_tel.get("max_bytes", 0)) > (64 << 20):
            raise RuntimeError(f"{mkt} {day} ETF 共享缓存 Doris 分页超出预算")
        raw_bin = apply_cached_etf_features_to_raw_v4_buffer(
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
            raise RuntimeError(f"{mkt} {day} A7 违约：causal_next_snap_taker 未严格满足双时钟晚于 t_dec")

    decisions_bin = extract_l2_decision_input_bytes_from_bin(raw_bin) if return_decisions_bin else None
    input_sha = _sha256(request_bytes)
    table = binary_to_panel_v4_table(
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
            raise RuntimeError(f"{mkt} {day} Snap v4 深度列 {d_col} 含 NaN/Inf/负值")

    audit = compute_snap_v4_table_audit(table)
    if audit["early_open5m_flag_violations"] != 0:
        raise RuntimeError(f"{mkt} {day} < 09:35:05 行出现 flag_open5m_rclock_timely == 1")
    if audit["thin_buy_unlocked"] != audit["thin_buy_entries"] or audit["thin_sell_unlocked"] != audit["thin_sell_entries"]:
        raise RuntimeError(f"{mkt} {day} 检测到正常薄盘口 (<100k RMB) 被错误标记为物理封板")

    parquet_bytes = encode_lossless_zstd3_parquet_v4(table)
    parquet_sha = _sha256(parquet_bytes)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    rt = read_sealed_parquet_bytes(cat, parquet_bytes, day=day, source_label=f"{mkt.lower()}_snap_v4_{day}")
    max_abs_diff = assert_lossless_table_roundtrip(table, rt)
    if max_abs_diff != 0.0:
        raise RuntimeError(f"{mkt} {day} Snap v4 无损 float32 回读误差非零: {max_abs_diff}")
    md_out = {mk.decode("utf-8"): mv.decode("utf-8") for mk, mv in (rt.schema.metadata or {}).items()}
    if md_out.get("t0fp_panel_schema") != "snap_v4_448b":
        raise RuntimeError(f"{mkt} {day} Parquet metadata t0fp_panel_schema != snap_v4_448b")

    metric = {
        "date": day,
        "market": mkt,
        "identity": identity_hash,
        "stocks": int(receipt["stocks"]),
        "reference_etf_count": etf_ref_count,
        "etf_ref_rows_loaded": etf_rows_loaded,
        "reference_etf_rows_in_panel": 0,
        "panel_rows": int(receipt["panel_rows"]),
        "column_count": int(table.num_columns),
        "duplicate_decision_code_rows": 0,
        "parquet_bytes": len(parquet_bytes),
        "parquet_sha256": parquet_sha,
        "binary_sha256": final_bin_sha,
        "input_sha256": input_sha,
        "max_roundtrip_abs_diff": 0.0,
        "native_s": native_s,
        "wall_s": time.monotonic() - t0,
        "audit": audit,
        "diagnostics": diag,
        "etf_telemetry": etf_tel,
        "telemetry": receipt["telemetry"],
    }
    assert_zero_security_codes(metric)
    return parquet_bytes, metric, decisions_bin


def compute_l2_v3_table_audit(table: pa.Table, day: str, market: str) -> dict[str, Any]:
    n_rows = int(table.num_rows)
    vm = table["valid_mask"].to_numpy(zero_copy_only=False)
    valid_cnt = int(np.count_nonzero(vm > 0))
    out: dict[str, Any] = {
        "rows": n_rows,
        "valid_rows": valid_cnt,
        "empty_rows": n_rows - valid_cnt,
        "valid_rate": float(valid_cnt) / n_rows if n_rows > 0 else 0.0,
    }
    if market.upper() == "XSHG" and day == XSHG_OUTAGE_DAY:
        slot_arr = table["slot_id"].to_numpy(zero_copy_only=False)
        trig_arr = table["trigger_kind"].to_numpy(zero_copy_only=False)
        feat_mats = [table[c].to_numpy(zero_copy_only=False) for c in CUTOFF_L2_FEATURE_COLS]
        empty_m = vm == 0
        all_nan_when_empty = True
        if np.any(empty_m):
            for fm in feat_mats:
                if not np.all(np.isnan(fm[empty_m])):
                    all_nan_when_empty = False
                    break
        per_slot_valid: dict[str, int] = {}
        for sl in range(18):
            sm = (slot_arr == sl) & (trig_arr == TRIG_GRID)
            per_slot_valid[f"slot_{sl:02d}"] = int(np.count_nonzero(vm[sm] > 0))
        out["outage_2024_09_27_all_nan_when_empty"] = all_nan_when_empty
        out["outage_2024_09_27_per_slot_grid_valid"] = per_slot_valid
    return out


def invoke_cpp_l2_v3(
    bin_dir: Path,
    day: str,
    market: str,
    request_bytes: bytes,
    codes_sorted: list[str],
    decisions_bin: bytes,
    tmp_dir: Path,
    *,
    prepared: bool = True,
    threads: int = FIXED_THREADS_PER_LANE,
    sql_workers: int = FIXED_SQL_WORKERS,
    identity_hash: str = "",
) -> tuple[bytes, dict[str, Any]]:
    """Invoke C++20 collect_cutoff_l2_features --decisions-bin (48B L2 v3) with lossless roundtrip."""
    mkt = market.upper()
    if mkt not in ("XSHG", "XSHE"):
        raise ValueError(f"未知市场: {market!r}")
    if len(decisions_bin) % 16 != 0:
        raise ValueError("decisions_bin length not a multiple of 16 bytes")
    expected_rows = len(decisions_bin) // 16

    exe = bin_dir / "collect_cutoff_l2_features"
    prep_exe = bin_dir / "doris_prepared_mysql"
    with tempfile.NamedTemporaryFile(dir=tmp_dir, prefix=f"{mkt.lower()}_l2v3_dec_{day}_", suffix=".bin", delete=False) as df:
        df.write(decisions_bin)
        tmp_dec = Path(df.name)
    with tempfile.NamedTemporaryFile(dir=tmp_dir, prefix=f"{mkt.lower()}_l2v3_{day}_", suffix=".bin", delete=False) as tf:
        tmp_bin = Path(tf.name)
    try:
        cmd = [str(exe), "--decisions-bin", str(tmp_dec), str(threads), str(tmp_bin)]
        if prepared:
            cmd.append(str(prep_exe))
        env = dict(os.environ, SIRUI_STAGE0_SQL_WORKERS=str(sql_workers))
        t0 = time.monotonic()
        stdout_raw = subprocess.check_output(cmd, input=request_bytes, env=env)
        native_s = time.monotonic() - t0
        receipt = json.loads(stdout_raw)
        raw_bin = tmp_bin.read_bytes()
    finally:
        tmp_dec.unlink(missing_ok=True)
        tmp_bin.unlink(missing_ok=True)

    if int(receipt.get("schema_version", -1)) != 3 or int(receipt.get("row_bytes", -1)) != 48:
        raise RuntimeError(f"{mkt} {day} L2 v3 回执 ABI 异常: {receipt.get('schema_version')}/{receipt.get('row_bytes')}")
    if len(raw_bin) != int(receipt["binary_bytes"]) or _sha256(raw_bin) != receipt["binary_sha256"]:
        raise RuntimeError(f"{mkt} {day} L2 v3 二进制长度或 SHA-256 校验失败")
    if int(receipt["cutoff_l2_rows"]) != expected_rows:
        raise RuntimeError(f"{mkt} {day} L2 v3 行数不符: {receipt['cutoff_l2_rows']} != {expected_rows}")
    for lane in receipt["telemetry"]:
        for tbl in ("order", "trade", "cancel"):
            m = lane[tbl]
            if m["max_rows"] > 1_000_000 or m["max_bytes"] > (64 << 20):
                raise RuntimeError(f"{mkt} {day} L2 v3 {tbl} 分页超出 100 万行 / 64 MiB 预算")
    if int(receipt["diagnostics"]["max_l2_e_ns"]) >= PM_AUCTION_NS:
        raise RuntimeError(f"{mkt} {day} L2 v3 越过 14:57:00.000")

    input_sha = _sha256(request_bytes + decisions_bin)
    table = binary_to_l2_v3_table(
        day,
        codes_sorted,
        raw_bin,
        metadata={
            "t0fp_identity": identity_hash,
            "t0fp_input_sha256": input_sha,
            "t0fp_binary_sha256": receipt["binary_sha256"],
            "t0fp_date": day,
            "t0fp_market": mkt,
        },
    )
    del raw_bin
    for col in L2_V3_REQUIRED_COLS:
        if col not in table.column_names:
            raise RuntimeError(f"{mkt} {day} L2 v3 缺失必要列: {col}")
    audit = compute_l2_v3_table_audit(table, day, mkt)
    if mkt == "XSHG" and day == XSHG_OUTAGE_DAY and not audit.get("outage_2024_09_27_all_nan_when_empty", False):
        raise RuntimeError("2024-09-27 XSHG L2 v3 故障日空槽位未输出原生 NaN")

    parquet_bytes = encode_lossless_zstd3_parquet_v4(table)
    parquet_sha = _sha256(parquet_bytes)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    rt = read_sealed_parquet_bytes(cat, parquet_bytes, day=day, source_label=f"{mkt.lower()}_l2_v3_{day}")
    max_abs_diff = assert_lossless_table_roundtrip(table, rt)
    if max_abs_diff != 0.0:
        raise RuntimeError(f"{mkt} {day} L2 v3 无损 float32 回读误差非零: {max_abs_diff}")

    metric = {
        "date": day,
        "market": mkt,
        "identity": identity_hash,
        "stocks": int(receipt["stocks"]),
        "batches": int(receipt["batches"]),
        "cutoff_l2_rows": int(receipt["cutoff_l2_rows"]),
        "total_queries": int(receipt["total_queries"]),
        "total_raw_rows": int(receipt["total_raw_rows"]),
        "total_raw_bytes": int(receipt["total_raw_bytes"]),
        "total_splits": int(receipt["total_splits"]),
        "mean_batch_union_coverage_pct": float(receipt.get("mean_batch_union_coverage_pct", 0.0)),
        "duplicate_decision_code_rows": 0,
        "parquet_bytes": len(parquet_bytes),
        "parquet_sha256": parquet_sha,
        "binary_sha256": receipt["binary_sha256"],
        "input_sha256": input_sha,
        "max_roundtrip_abs_diff": 0.0,
        "native_s": native_s,
        "wall_s": time.monotonic() - t0,
        "audit": audit,
        "diagnostics": receipt["diagnostics"],
        "telemetry": receipt["telemetry"],
    }
    assert_zero_security_codes(metric)
    return parquet_bytes, metric


def _aggregate_snap_v4(metrics_list: Sequence[dict[str, Any]]) -> dict[str, Any]:
    sum_keys = (
        "raw_rows", "r_null_dropped", "r_other_day_dropped", "stale_oop_dropped",
        "r_frontier_rows", "e_clean_rows", "e_conflicts", "r_conflicts", "volume_resets",
        "grid_rows", "wakeup_rows", "wakeup_turnover", "wakeup_price_pulse", "wakeup_l10_imb",
        "wakeup_off_rows", "wakeup_def_rows", "wakeup_def_only_rows", "wakeup_merged_off_def_rows",
        "wakeup_def_near_limit", "wakeup_def_adverse_30s", "wakeup_def_depth_collapse",
        "open5m_timely_stocks", "open5m_untimely_stocks",
        "thin_book_unlocked_buy_entries", "thin_book_unlocked_sell_entries",
        "thin_book_unlocked_nonzero_extra_bp",
        "closing_auction_frames_excluded", "auc_virtual_frames_used",
        "next_snap_found_count", "next_snap_locked_count",
        "next_snap_e_le_tdec_skipped", "next_snap_r_le_tdec_skipped",
        "missing_snapshot_positive_l1_stocks",
    )
    sums = {k: 0 for k in sum_keys}
    audit_sums = {
        "thin_buy_entries": 0, "thin_buy_unlocked": 0, "thin_buy_extra_bp_pos": 0,
        "thin_sell_entries": 0, "thin_sell_unlocked": 0, "thin_sell_extra_bp_pos": 0,
        "phys_buy_locked_entries": 0, "phys_sell_locked_entries": 0,
        "early_open5m_flag_violations": 0, "ge_open5m_cutoff_rows": 0, "ge_open5m_cutoff_timely_rows": 0,
        "panel_rows": 0, "wakeup_rows": 0, "defensive_only_rows": 0,
    }
    max_cont_e = 0
    max_nx_e = 0
    etf_queries = 0
    snap_queries = 0
    total_splits = 0
    max_q_rows = 0
    max_q_bytes = 0
    thin_b_mean_num = 0.0
    thin_s_mean_num = 0.0
    for m in metrics_list:
        d = m.get("diagnostics", {})
        for k in sum_keys:
            sums[k] += int(d.get(k, 0))
        max_cont_e = max(max_cont_e, int(d.get("max_cont_exec_e_ns", 0)))
        max_nx_e = max(max_nx_e, int(d.get("max_next_snap_e_ns", 0)))
        etf_queries += int(m.get("etf_telemetry", {}).get("queries", 0))
        for t in m.get("telemetry", []):
            snap_queries += int(t.get("queries", 0))
            total_splits += int(t.get("splits", 0))
            max_q_rows = max(max_q_rows, int(t.get("max_rows", 0)))
            max_q_bytes = max(max_q_bytes, int(t.get("max_bytes", 0)))
        au = m.get("audit", {})
        for k in audit_sums:
            audit_sums[k] += int(au.get(k, 0))
        thin_b_mean_num += float(au.get("thin_buy_extra_bp_mean", 0.0)) * int(au.get("thin_buy_unlocked", 0))
        thin_s_mean_num += float(au.get("thin_sell_extra_bp_mean", 0.0)) * int(au.get("thin_sell_unlocked", 0))

    late_rows = audit_sums["ge_open5m_cutoff_rows"]
    tb_unl = audit_sums["thin_buy_unlocked"]
    ts_unl = audit_sums["thin_sell_unlocked"]
    return {
        **sums,
        "audit_summary": {
            **audit_sums,
            "thin_buy_extra_bp_mean": thin_b_mean_num / tb_unl if tb_unl > 0 else 0.0,
            "thin_sell_extra_bp_mean": thin_s_mean_num / ts_unl if ts_unl > 0 else 0.0,
            "ge_open5m_cutoff_timely_rate": float(audit_sums["ge_open5m_cutoff_timely_rows"]) / late_rows if late_rows > 0 else 0.0,
        },
        "max_cont_exec_e_ns": max_cont_e,
        "max_next_snap_e_ns": max_nx_e,
        "strictly_lt_pm_auction": bool(max_cont_e < PM_AUCTION_NS and max_nx_e < PM_AUCTION_NS),
        "total_snapshot_queries": snap_queries,
        "total_etf_queries": etf_queries,
        "total_splits": total_splits,
        "max_completed_query_rows": max_q_rows,
        "max_completed_query_bytes": max_q_bytes,
    }


def _aggregate_l2_v3(metrics_list: Sequence[dict[str, Any]]) -> dict[str, Any]:
    sum_keys = (
        "raw_orders", "raw_trades", "raw_cancels", "r_null_or_other_dropped", "r_late_dropped",
        "xshg_cushion_dropped", "xshg_active_parents_reconstructed",
        "non_limit_orders_stripped", "fak_or_market_cancels_stripped",
        "matched_limit_cancels", "lt1s_limit_spoof_cancels",
        "matched_gt10s_cancels", "prewindow_gt15s_cancels",
        "active_sweeps_count", "valid_slot_rows", "empty_slot_rows",
    )
    sums = {k: 0 for k in sum_keys}
    max_l2_e = 0
    total_q = 0
    total_splits = 0
    max_day_q = 0
    total_raw_b = 0
    covs: list[float] = []
    outage_doc: dict[str, Any] | None = None
    for m in metrics_list:
        d = m.get("diagnostics", {})
        for k in sum_keys:
            sums[k] += int(d.get(k, 0))
        max_l2_e = max(max_l2_e, int(d.get("max_l2_e_ns", 0)))
        q = int(m.get("total_queries", 0))
        total_q += q
        max_day_q = max(max_day_q, q)
        total_splits += int(m.get("total_splits", 0))
        total_raw_b += int(m.get("total_raw_bytes", 0))
        covs.append(float(m.get("mean_batch_union_coverage_pct", 0.0)))
        if m.get("date") == XSHG_OUTAGE_DAY and m.get("market") == "XSHG":
            outage_doc = dict(m.get("audit", {}))
    tot_rows = sums["valid_slot_rows"] + sums["empty_slot_rows"]
    res: dict[str, Any] = {
        **sums,
        "total_rows": tot_rows,
        "valid_rate": float(sums["valid_slot_rows"]) / tot_rows if tot_rows > 0 else 0.0,
        "max_l2_e_ns": max_l2_e,
        "strictly_lt_pm_auction": bool(max_l2_e < PM_AUCTION_NS),
        "total_queries": total_q,
        "max_queries_per_day": max_day_q,
        "mean_queries_per_day": float(total_q) / max(1, len(metrics_list)),
        "total_splits": total_splits,
        "total_raw_bytes": total_raw_b,
        "mean_batch_union_coverage_pct": float(np.mean(covs)) if covs else 0.0,
    }
    if outage_doc is not None:
        res["outage_2024_09_27_audit"] = outage_doc
    return res


def project_route1_stage_v1_1(
    probe_metrics: Sequence[dict[str, Any]],
    *,
    setup_s: float,
    batch_wall_s: float,
    ceiling_s: float,
    max_bytes: int,
    day_lanes: int = FIXED_DAY_LANES,
    weights: Sequence[float] = ROUTE1_STRATIFIED_WEIGHTS,
) -> dict[str, Any]:
    """Compute both unweighted Graham and stratified [0.45, 0.45, 0.10] 425-day projections."""
    metrics_list = list(probe_metrics)
    weights_list = [float(w) for w in weights]
    if len(weights_list) != len(metrics_list) or not metrics_list:
        raise ValueError("stratified weights length must match probe_metrics")
    if abs(sum(weights_list) - 1.0) >= 1e-9:
        raise ValueError(f"stratified weights must sum to 1.0, got {sum(weights_list)}")

    base = project_graham_425d(
        metrics_list,
        setup_s=setup_s,
        batch_wall_s=batch_wall_s,
        ceiling_s=ceiling_s,
        max_bytes=max_bytes,
        day_lanes=day_lanes,
    )
    weighted_day_wall_s = sum(w * float(m["wall_s"]) for w, m in zip(weights_list, metrics_list))
    max_wall_s = max(float(m["wall_s"]) for m in metrics_list)
    tail_drain = (1.0 - 1.0 / float(day_lanes)) * max_wall_s
    graham_stratified_s = (weighted_day_wall_s / float(day_lanes)) * float(PANEL_DAYS) + tail_drain + setup_s
    projected_stratified_bytes = int(
        round(sum(w * int(m["parquet_bytes"]) for w, m in zip(weights_list, metrics_list)) * PANEL_DAYS)
    )
    base.update({
        "stratified_weights": weights_list,
        "weighted_day_wall_s": weighted_day_wall_s,
        "graham_stratified_425d_s": graham_stratified_s,
        "graham_unweighted_425d_s": float(base["graham_projected_425d_s"]),
        "projected_stratified_bytes": projected_stratified_bytes,
        "projected_unweighted_bytes": int(base["projected_mean_bytes"]),
    })
    return base


def evaluate_route1_pilot_v1_1_gate(
    stages: Mapping[str, Mapping[str, Any]],
    *,
    prior_before: Mapping[str, Any],
    prior_after: Mapping[str, Any],
) -> dict[str, Any]:
    """Evaluate binding Route 1 contract v1_1 two-tier pilot admission gates."""
    xshg_snap = stages["XSHG_SNAP_V4"]
    xshe_snap = stages["XSHE_SNAP_V4"]
    xshg_l2 = stages["XSHG_L2_V3"]
    xshe_l2 = stages["XSHE_L2_V3"]

    def _sg(stage_doc: Mapping[str, Any], key: str) -> float:
        sg = stage_doc["speed_gate"]
        return float(sg[key])

    dual_snap_unweighted_s = _sg(xshg_snap, "graham_unweighted_425d_s") + _sg(xshe_snap, "graham_unweighted_425d_s")
    dual_snap_stratified_s = _sg(xshg_snap, "graham_stratified_425d_s") + _sg(xshe_snap, "graham_stratified_425d_s")
    combined_stratified_wall_s = sum(_sg(d, "graham_stratified_425d_s") for d in stages.values())
    combined_unweighted_wall_s = sum(_sg(d, "graham_unweighted_425d_s") for d in stages.values())
    combined_stratified_bytes = sum(int(d["speed_gate"]["projected_stratified_bytes"]) for d in stages.values())
    combined_unweighted_bytes = sum(int(d["speed_gate"]["projected_unweighted_bytes"]) for d in stages.values())
    combined_max_bytes = sum(int(d["speed_gate"]["projected_max_bytes"]) for d in stages.values())

    total_etf_q = int(xshg_snap["etf_queries_during_pilot"]) + int(xshe_snap["etf_queries_during_pilot"])
    total_splits = sum(int(d.get("diagnostics_summary", {}).get("total_splits", 0)) for d in stages.values())
    dup_rows = sum(int(d.get("duplicate_decision_code_rows", 0)) for d in stages.values())
    max_rt_diff = max(float(d.get("max_roundtrip_abs_diff", 0.0)) for d in stages.values())

    thin_ok = bool(xshg_snap["thin_book_and_flag_ok"] and xshe_snap["thin_book_and_flag_ok"])
    snap_cols_ok = all(
        int(pd.get("column_count", -1)) == 112
        for snap_doc in (xshg_snap, xshe_snap)
        for pd in snap_doc.get("probe_days", ())
    )
    snap_ok = bool(
        xshg_snap["prepared_vs_text_verified"]
        and xshg_snap["etf_cache_parity_verified"]
        and xshg_snap["thin_book_and_flag_ok"]
        and xshe_snap["prepared_vs_text_verified"]
        and xshe_snap["etf_cache_parity_verified"]
        and xshe_snap["thin_book_and_flag_ok"]
        and snap_cols_ok
        and total_etf_q == 0
    )
    l2_ok = bool(xshg_l2["prepared_vs_text_verified"] and xshe_l2["prepared_vs_text_verified"])
    prior_ok = bool(
        prior_before.get("all_verified_unchanged")
        and prior_after.get("all_verified_unchanged")
        and dict(prior_before) == dict(prior_after)
    )

    budget_checks = {
        "bytes_stratified_ok": combined_stratified_bytes < ROUTE1_COMBINED_MAX_BYTES,
        "bytes_unweighted_ok": combined_unweighted_bytes < ROUTE1_COMBINED_MAX_BYTES,
        "dual_snap_wall_unweighted_ok": dual_snap_unweighted_s < ROUTE1_DUAL_SNAP_MAX_WALL_S,
        "dual_snap_wall_stratified_ok": dual_snap_stratified_s < ROUTE1_DUAL_SNAP_MAX_WALL_S,
        "combined_wall_stratified_ok": combined_stratified_wall_s < ROUTE1_COMBINED_STRATIFIED_MAX_WALL_S,
        "combined_wall_unweighted_ok": combined_unweighted_wall_s < ROUTE1_COMBINED_UNWEIGHTED_MAX_WALL_S,
    }
    budget_ok = all(budget_checks.values())
    passed = bool(
        budget_ok
        and snap_ok
        and l2_ok
        and thin_ok
        and total_etf_q == 0
        and dup_rows == 0
        and total_splits == 0
        and max_rt_diff == 0.0
        and prior_ok
    )
    return {
        "dual_snap_graham_unweighted_425d_s": dual_snap_unweighted_s,
        "dual_snap_graham_unweighted_425d_hours": dual_snap_unweighted_s / 3600.0,
        "dual_snap_graham_stratified_425d_s": dual_snap_stratified_s,
        "dual_snap_graham_stratified_425d_hours": dual_snap_stratified_s / 3600.0,
        "combined_graham_stratified_425d_s": combined_stratified_wall_s,
        "combined_graham_stratified_425d_hours": combined_stratified_wall_s / 3600.0,
        "combined_graham_unweighted_425d_s": combined_unweighted_wall_s,
        "combined_graham_unweighted_425d_hours": combined_unweighted_wall_s / 3600.0,
        "combined_projected_stratified_bytes": combined_stratified_bytes,
        "combined_projected_unweighted_bytes": combined_unweighted_bytes,
        "combined_projected_max_bytes": combined_max_bytes,
        "total_etf_queries_during_pilot": total_etf_q,
        "total_splits": total_splits,
        "duplicate_decision_code_rows": dup_rows,
        "max_roundtrip_abs_diff": max_rt_diff,
        "thin_book_and_flag_ok": thin_ok,
        "prior_prefixes_immutable_ok": prior_ok,
        "budget_checks": budget_checks,
        "budget_ok": budget_ok,
        "snap_ok": snap_ok,
        "l2_ok": l2_ok,
        "passed": passed,
    }


def _snap_v4_identity(bin_dir: Path, market: str) -> tuple[str, str, str]:
    exe_sha = _sha256((bin_dir / "collect_fullday_snapshot_panel").read_bytes())
    prep_sha = _sha256((bin_dir / "doris_prepared_mysql").read_bytes())
    boards = ["60", "688"] if market == "XSHG" else ["00", "30"]
    ident = _sha256(_encode_json({
        "protocol": f"t0fp-wave4-route1-{market.lower()}-snap-v4-448b-112col-bss-zstd3",
        "market": market,
        "boards": boards,
        "row_bytes": 448,
        "column_count": 112,
        "pm_wake_max_ns": PM_WAKE_MAX_V4_NS,
        "storage_codec": "lossless_f32_zstd3",
        "collector_sha256": exe_sha,
        "prepared_mysql_sha256": prep_sha,
        "reference_etf_codes": [e["code"] for e in XSHE_REFERENCE_ETFS],
    }))
    return ident, exe_sha, prep_sha


def _t0_stage0_source_sha256(repo_root: Path | None = None) -> str:
    root = repo_root if repo_root is not None else Path(__file__).resolve().parents[2]
    src_dir = root / "lv2_snapshot_workspace" / "native" / "t0_stage0"
    entries: list[dict[str, str]] = []
    for p in sorted(src_dir.iterdir(), key=lambda x: x.name):
        if p.is_file() and p.suffix in (".hpp", ".cpp"):
            entries.append({"name": p.name, "sha256": _sha256(p.read_bytes().replace(b"\r\n", b"\n"))})
    if not entries:
        raise FileNotFoundError(f"未找到 t0_stage0 源码文件: {src_dir}")
    return _sha256(_encode_json(entries))


def _l2_v3_identity(
    bin_dir: Path,
    market: str,
    snap_ident: str,
    *,
    repo_root: Path | None = None,
) -> tuple[str, str, str]:
    exe_sha = _sha256((bin_dir / "collect_cutoff_l2_features").read_bytes())
    prep_sha = _sha256((bin_dir / "doris_prepared_mysql").read_bytes())
    boards = ["60", "688"] if market == "XSHG" else ["00", "30"]
    payload: dict[str, Any] = {
        "protocol": f"t0fp-wave4-route1-{market.lower()}-l2-v3-48b-75s-sliding-bss-zstd3",
        "market": market,
        "boards": boards,
        "row_bytes": 48,
        "xshg_cushion_ms": 300 if market == "XSHG" else 0,
        "pm_wake_max_ns": PM_WAKE_MAX_V4_NS,
        "snap_v4_identity": snap_ident,
        "storage_codec": "lossless_f32_zstd3",
    }
    if market == "XSHG":
        payload["collector_sha256"] = exe_sha
        payload["prepared_mysql_sha256"] = prep_sha
    else:
        payload["stage0_source_sha256"] = _t0_stage0_source_sha256(repo_root)
    ident = _sha256(_encode_json(payload))
    return ident, exe_sha, prep_sha


def _resolve_xshe_snap_ident(
    store: PayloadNativeS3,
    snap_prefix: str,
    local_snap_root: Path | None,
    sample_day: str,
    cat: DevSealedCatalog,
) -> str:
    if local_snap_root is not None:
        led_p = local_snap_root / "xshe_snap_v4_ledger.json"
        if led_p.is_file():
            doc = json.loads(led_p.read_bytes())
            if doc.get("identity"):
                return str(doc["identity"])
        pq_p = local_snap_root / "xshe_snap_v4" / f"{sample_day}.parquet"
        if not pq_p.is_file():
            raise FileNotFoundError(f"缺少本地 XSHE_SNAP_V4 分片以解析 identity: {pq_p}")
        tbl = read_sealed_parquet_bytes(cat, pq_p.read_bytes(), day=sample_day, columns=["code"], source_label=str(pq_p))
        md = {mk.decode("utf-8"): mv.decode("utf-8") for mk, mv in (tbl.schema.metadata or {}).items()}
        ident = md.get("t0fp_identity", "")
        if not ident:
            raise RuntimeError(f"本地 XSHE_SNAP_V4 缺失 t0fp_identity: {pq_p}")
        return ident

    led_head = store.head(snap_prefix + "_ledger.json")
    if led_head is None:
        raise RuntimeError("XSHE_L2_V3 依赖已封存的 XSHE_SNAP_V4 前缀")
    led_raw = store.get(snap_prefix + "_ledger.json")
    if led_raw is not None:
        doc = json.loads(led_raw)
        if doc.get("identity"):
            return str(doc["identity"])
    key = f"{snap_prefix}{sample_day}.parquet"
    blob = store.get(key)
    if blob is None:
        raise FileNotFoundError(f"缺少已封存 XSHE_SNAP_V4 分片以解析 identity: {key}")
    tbl = read_sealed_parquet_bytes(cat, blob, day=sample_day, columns=["code"], source_label=key)
    md = {mk.decode("utf-8"): mv.decode("utf-8") for mk, mv in (tbl.schema.metadata or {}).items()}
    ident = md.get("t0fp_identity", "")
    if not ident:
        raise RuntimeError(f"已封存 XSHE_SNAP_V4 缺失 t0fp_identity: {key}")
    return ident


def build_l2_v3_day_request_aligned_to_snap(
    day: str,
    market: str,
    l1_rows: Sequence[dict[str, Any]],
    snap_table: pa.Table,
) -> tuple[bytes, list[str]]:
    """Build minimal L2 v3 request JSON whose codes_sorted exactly matches snap_table's unique sorted codes."""
    mkt = market.upper()
    if mkt not in ("XSHG", "XSHE"):
        raise ValueError(f"未知市场: {market!r}")
    if day > DEV_MAX_DATE:
        raise ValueError(f"L2 v3 请求日期越界: {day}")
    raw_codes = snap_table["code"].to_pylist()
    raw_flags = snap_table["state_flags"].to_numpy(zero_copy_only=False)
    first_flag_by_code: dict[str, int] = {}
    for c_v, sf_v in zip(raw_codes, raw_flags):
        cs = str(c_v)
        if cs not in first_flag_by_code:
            first_flag_by_code[cs] = int(sf_v)
    codes_sorted = sorted(first_flag_by_code)
    if not codes_sorted:
        raise ValueError(f"{mkt} {day} Snap v4 表为空，无法构造对齐 L2 请求")
    l1_by_code = {str(r["code"]): r for r in l1_rows}
    stocks: list[dict[str, Any]] = []
    for c in codes_sorted:
        if mkt == "XSHG" and not (len(c) == 6 and c.isdigit() and (c.startswith("60") or c.startswith("688"))):
            raise ValueError(f"{day} 沪市 L2 对齐请求含非法证券前缀")
        if mkt == "XSHE" and not (len(c) == 6 and c.isdigit() and (c.startswith("00") or c.startswith("30"))):
            raise ValueError(f"{day} 深市 L2 对齐请求含非法证券前缀")
        row = l1_by_code.get(c)
        if row is not None:
            stocks.append({
                "code": c,
                "trades": int(row["trades"]),
                "halted": bool(row.get("halted", int(row["trades"]) == 0)),
                "up": str(row.get("up", "NULL")),
                "down": str(row.get("down", "NULL")),
                "st": bool(row.get("st", False)),
            })
        else:
            sf = first_flag_by_code[c]
            stocks.append({
                "code": c,
                "trades": 1,
                "halted": bool(sf & FLAG_L1_HALTED),
                "up": "NULL",
                "down": "NULL",
                "st": bool(sf & FLAG_IS_ST),
            })
    return _encode_json({"date": day, "stocks": stocks}), codes_sorted


def _load_decisions_bin_from_s3_snap(
    store: PayloadNativeS3,
    snap_prefix: str,
    day: str,
    codes_sorted: list[str],
    cat: DevSealedCatalog,
) -> bytes:
    key = f"{snap_prefix}{day}.parquet"
    blob = store.get(key)
    if blob is None:
        raise FileNotFoundError(f"缺少前置 Snap v4 分片以构造 L2 v3 决策向量: {key}")
    tbl = read_sealed_parquet_bytes(
        cat, blob, day=day, columns=["code", "slot_id", "trigger_kind", "decision_at_ns"], source_label=key
    )
    return extract_l2_decision_input_bytes_from_table(tbl, codes_sorted)


def _run_snap_v4_pilot(
    *,
    store: PayloadNativeS3,
    bin_dir: Path,
    work_dir: Path,
    days: list[str],
    market: str,
    prefix: str,
    l1_probes: dict[str, list[dict[str, Any]]],
    prev_close_map: Mapping[tuple[str, str, str], str],
    prior_t3m_map: Mapping[tuple[str, str, str], float],
    etf_cache_dir: Path,
    git_revision: str,
) -> tuple[dict[str, Any], dict[str, bytes], dict[str, tuple[bytes, list[str]]], dict[str, tuple[bytes, dict[str, Any]]]]:
    ident, exe_sha, prep_sha = _snap_v4_identity(bin_dir, market)
    tmp_bin_dir = work_dir / f"tmp_{market.lower()}_snap_v4"
    tmp_bin_dir.mkdir(parents=True, exist_ok=True)
    part = SealedDayPartition(
        store, prefix, ident, days,
        receipt_cache_dir=work_dir / f"{market.lower()}_snap_v4_day_receipts",
        max_bytes=STAGE_MAX_BYTES[f"{market}_SNAP_V4"],
        protected_prefixes=PROTECTED_PREFIX_TUPLE,
    )
    part.inspect()

    t0_setup = time.monotonic()
    req_probes = {
        d: build_snap_v4_day_request(d, market, l1_probes[d], prev_close_map, prior_t3m_map, include_reference_etfs=True)
        for d in ROUTE1_PROBES
    }
    setup_s = time.monotonic() - t0_setup
    part.purge_unsealed_mismatched({d: _sha256(req_probes[d][0]) for d in ROUTE1_PROBES})

    t0_batch = time.monotonic()
    pilot_blobs: dict[str, tuple[bytes, dict[str, Any]]] = {}
    dec_bins: dict[str, bytes] = {}
    with ThreadPoolExecutor(max_workers=FIXED_DAY_LANES) as ex:
        futs = {
            ex.submit(
                invoke_cpp_snap_v4,
                bin_dir, d, market, req_probes[d][0], req_probes[d][1], tmp_bin_dir,
                prepared=True, threads=FIXED_THREADS_PER_LANE, sql_workers=FIXED_SQL_WORKERS,
                identity_hash=ident, etf_cache_dir=etf_cache_dir, return_decisions_bin=True,
            ): d
            for d in ROUTE1_PROBES
        }
        for fut, d in futs.items():
            pq_b, m, db = fut.result()
            assert db is not None
            pilot_blobs[d] = (pq_b, m)
            dec_bins[d] = db
    batch_wall_s = time.monotonic() - t0_batch

    # 48-stock parity checks on 2024-01-02: prepared vs text AND etf_cache overlay vs native C++ ETF
    d0 = ROUTE1_PROBES[0]
    sub_req, sub_codes = build_snap_v4_day_request(
        d0, market, l1_probes[d0], prev_close_map, prior_t3m_map,
        include_reference_etfs=True, max_stocks=TEXT_PARITY_MAX_STOCKS,
    )
    _, m_prep, sub_dec_bin = invoke_cpp_snap_v4(
        bin_dir, d0, market, sub_req, sub_codes, tmp_bin_dir,
        prepared=True, identity_hash=ident, etf_cache_dir=None, return_decisions_bin=True,
    )
    _, m_text, _ = invoke_cpp_snap_v4(
        bin_dir, d0, market, sub_req, sub_codes, tmp_bin_dir,
        prepared=False, identity_hash=ident, etf_cache_dir=None, return_decisions_bin=False,
    )
    _, m_cached, _ = invoke_cpp_snap_v4(
        bin_dir, d0, market, sub_req, sub_codes, tmp_bin_dir,
        prepared=True, identity_hash=ident, etf_cache_dir=etf_cache_dir, return_decisions_bin=False,
    )
    prep_text_ok = m_prep["binary_sha256"] == m_text["binary_sha256"]
    etf_parity_ok = m_cached["binary_sha256"] == m_prep["binary_sha256"]
    if not prep_text_ok:
        raise RuntimeError(f"{market} Snap v4 prepared vs text 48股二进制不一致")
    if not etf_parity_ok:
        raise RuntimeError(f"{market} Snap v4 etf_cache 叠加 vs C++ 原生 ETF 48股二进制不一致")

    ordered = [pilot_blobs[d][1] for d in ROUTE1_PROBES]
    speed_gate = project_route1_stage_v1_1(
        ordered, setup_s=setup_s, batch_wall_s=batch_wall_s,
        ceiling_s=ROUTE1_DUAL_SNAP_MAX_WALL_S,
        max_bytes=STAGE_MAX_BYTES[f"{market}_SNAP_V4"],
        day_lanes=FIXED_DAY_LANES,
    )
    diag_agg = _aggregate_snap_v4(ordered)
    au = diag_agg["audit_summary"]
    thin_ok = (
        au["thin_buy_unlocked"] == au["thin_buy_entries"]
        and au["thin_sell_unlocked"] == au["thin_sell_entries"]
        and au["early_open5m_flag_violations"] == 0
        and ((au["thin_buy_entries"] + au["thin_sell_entries"]) == 0
             or (au["thin_buy_extra_bp_pos"] + au["thin_sell_extra_bp_pos"]) > 0)
    )
    doc = {
        "stage": f"{market}_SNAP_V4",
        "market": market,
        "prefix": prefix,
        "identity": ident,
        "git_revision": git_revision,
        "collector_sha256": exe_sha,
        "prepared_mysql_sha256": prep_sha,
        "prepared_vs_text_verified": prep_text_ok,
        "etf_cache_parity_verified": etf_parity_ok,
        "thin_book_and_flag_ok": thin_ok,
        "etf_queries_during_pilot": int(diag_agg["total_etf_queries"]),
        "duplicate_decision_code_rows": 0,
        "max_roundtrip_abs_diff": 0.0,
        "speed_gate": speed_gate,
        "diagnostics_summary": diag_agg,
        "probe_days": ordered,
    }
    assert_zero_security_codes(doc)
    assert sub_dec_bin is not None
    return doc, dec_bins, {"sub_req": (_strip_etfs_from_request(sub_req), sub_codes), "sub_dec": (sub_dec_bin, [])}, pilot_blobs


def _run_l2_v3_pilot(
    *,
    store: PayloadNativeS3,
    bin_dir: Path,
    work_dir: Path,
    days: list[str],
    market: str,
    prefix: str,
    snap_ident: str,
    l1_probes: dict[str, list[dict[str, Any]]],
    dec_bins: dict[str, bytes],
    parity_sub: dict[str, tuple[bytes, list[str]]],
    git_revision: str,
) -> tuple[dict[str, Any], dict[str, tuple[bytes, dict[str, Any]]]]:
    ident, exe_sha, prep_sha = _l2_v3_identity(bin_dir, market, snap_ident)
    tmp_bin_dir = work_dir / f"tmp_{market.lower()}_l2_v3"
    tmp_bin_dir.mkdir(parents=True, exist_ok=True)
    part = SealedDayPartition(
        store, prefix, ident, days,
        receipt_cache_dir=work_dir / f"{market.lower()}_l2_v3_day_receipts",
        max_bytes=STAGE_MAX_BYTES[f"{market}_L2_V3"],
        protected_prefixes=PROTECTED_PREFIX_TUPLE,
    )
    part.inspect()

    t0_setup = time.monotonic()
    req_probes = {
        d: build_snap_v4_day_request(d, market, l1_probes[d], {}, {}, include_reference_etfs=False)
        for d in ROUTE1_PROBES
    }
    setup_s = time.monotonic() - t0_setup
    part.purge_unsealed_mismatched({d: _sha256(req_probes[d][0] + dec_bins[d]) for d in ROUTE1_PROBES})

    t0_batch = time.monotonic()
    pilot_blobs: dict[str, tuple[bytes, dict[str, Any]]] = {}
    with ThreadPoolExecutor(max_workers=FIXED_DAY_LANES) as ex:
        futs = {
            ex.submit(
                invoke_cpp_l2_v3,
                bin_dir, d, market, req_probes[d][0], req_probes[d][1], dec_bins[d], tmp_bin_dir,
                prepared=True, threads=FIXED_THREADS_PER_LANE, sql_workers=FIXED_SQL_WORKERS,
                identity_hash=ident,
            ): d
            for d in ROUTE1_PROBES
        }
        for fut, d in futs.items():
            pilot_blobs[d] = fut.result()
    batch_wall_s = time.monotonic() - t0_batch

    # 48-stock parity check on 2024-01-02: prepared vs text
    d0 = ROUTE1_PROBES[0]
    sub_req, sub_codes = parity_sub["sub_req"]
    sub_dec = parity_sub["sub_dec"][0]
    _, m_prep = invoke_cpp_l2_v3(
        bin_dir, d0, market, sub_req, sub_codes, sub_dec, tmp_bin_dir, prepared=True, identity_hash=ident
    )
    _, m_text = invoke_cpp_l2_v3(
        bin_dir, d0, market, sub_req, sub_codes, sub_dec, tmp_bin_dir, prepared=False, identity_hash=ident
    )
    prep_text_ok = m_prep["binary_sha256"] == m_text["binary_sha256"]
    if not prep_text_ok:
        raise RuntimeError(f"{market} L2 v3 prepared vs text 48股二进制不一致")

    ordered = [pilot_blobs[d][1] for d in ROUTE1_PROBES]
    speed_gate = project_route1_stage_v1_1(
        ordered, setup_s=setup_s, batch_wall_s=batch_wall_s,
        ceiling_s=ROUTE1_COMBINED_UNWEIGHTED_MAX_WALL_S,
        max_bytes=STAGE_MAX_BYTES[f"{market}_L2_V3"],
        day_lanes=FIXED_DAY_LANES,
    )
    diag_agg = _aggregate_l2_v3(ordered)
    doc = {
        "stage": f"{market}_L2_V3",
        "market": market,
        "prefix": prefix,
        "identity": ident,
        "git_revision": git_revision,
        "collector_sha256": exe_sha,
        "prepared_mysql_sha256": prep_sha,
        "prepared_vs_text_verified": prep_text_ok,
        "duplicate_decision_code_rows": 0,
        "max_roundtrip_abs_diff": 0.0,
        "speed_gate": speed_gate,
        "diagnostics_summary": diag_agg,
        "probe_days": ordered,
    }
    assert_zero_security_codes(doc)
    return doc, pilot_blobs


def run_route1_pilot(*, bin_dir: Path, work_dir: Path, etf_cache_dir: Path, git_revision: str) -> dict[str, Any]:
    from snapshot.account_sql import account_sql_limit
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar

    check_cgroup_zero_swap()
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"启动前 account_sql_limit != 2: {account_sql_limit()}")
    if not etf_cache_dir.is_dir():
        raise FileNotFoundError(f"etf_cache 目录不存在，严禁重建: {etf_cache_dir}")

    store = PayloadNativeS3("wenjie")
    prior_before = verify_all_four_prior_sealed_prefixes_immutable(store)
    cap_before = check_track_b_capacity(store, ROUTE1_COMBINED_MAX_BYTES)
    days = calendar_check(load_calendar(store._ctrl))
    if len(days) != PANEL_DAYS or days[0] != "2024-01-02" or days[-1] != DEV_MAX_DATE:
        raise RuntimeError("425 开发日历校验失败")

    work_dir.mkdir(parents=True, exist_ok=True)
    export_dir = work_dir / "export"
    export_dir.mkdir(parents=True, exist_ok=True)

    prev_close_map, prior_t3m_map = preload_daily_ref_priors_from_s3(store, list(ROUTE1_PROBES))
    xshg_l1 = preload_xshg_l1_v3_from_s3(store, list(ROUTE1_PROBES))
    xshe_l1 = preload_xshe_l1_v4_from_s3(store, list(ROUTE1_PROBES))

    xshg_snap_doc, xshg_dec, xshg_sub, xshg_snap_blobs = _run_snap_v4_pilot(
        store=store, bin_dir=bin_dir, work_dir=work_dir, days=days, market="XSHG",
        prefix=XSHG_SNAP_V4_S3_PREFIX, l1_probes=xshg_l1, prev_close_map=prev_close_map,
        prior_t3m_map=prior_t3m_map, etf_cache_dir=etf_cache_dir, git_revision=git_revision,
    )
    xshe_snap_doc, xshe_dec, xshe_sub, xshe_snap_blobs = _run_snap_v4_pilot(
        store=store, bin_dir=bin_dir, work_dir=work_dir, days=days, market="XSHE",
        prefix=XSHE_SNAP_V4_S3_PREFIX, l1_probes=xshe_l1, prev_close_map=prev_close_map,
        prior_t3m_map=prior_t3m_map, etf_cache_dir=etf_cache_dir, git_revision=git_revision,
    )
    xshg_l2_doc, xshg_l2_blobs = _run_l2_v3_pilot(
        store=store, bin_dir=bin_dir, work_dir=work_dir, days=days, market="XSHG",
        prefix=XSHG_L2_V3_S3_PREFIX, snap_ident=xshg_snap_doc["identity"],
        l1_probes=xshg_l1, dec_bins=xshg_dec, parity_sub=xshg_sub, git_revision=git_revision,
    )
    xshe_l2_doc, xshe_l2_blobs = _run_l2_v3_pilot(
        store=store, bin_dir=bin_dir, work_dir=work_dir, days=days, market="XSHE",
        prefix=XSHE_L2_V3_S3_PREFIX, snap_ident=xshe_snap_doc["identity"],
        l1_probes=xshe_l1, dec_bins=xshe_dec, parity_sub=xshe_sub, git_revision=git_revision,
    )

    stages = {
        "XSHG_SNAP_V4": xshg_snap_doc,
        "XSHE_SNAP_V4": xshe_snap_doc,
        "XSHG_L2_V3": xshg_l2_doc,
        "XSHE_L2_V3": xshe_l2_doc,
    }
    pre_gate = evaluate_route1_pilot_v1_1_gate(stages, prior_before=prior_before, prior_after=prior_before)

    if pre_gate["passed"]:
        for prefix, ident, max_b, rdir, blobs in (
            (XSHG_SNAP_V4_S3_PREFIX, xshg_snap_doc["identity"], XSHG_SNAP_V4_MAX_BYTES, "xshg_snap_v4_day_receipts", xshg_snap_blobs),
            (XSHE_SNAP_V4_S3_PREFIX, xshe_snap_doc["identity"], XSHE_SNAP_V4_MAX_BYTES, "xshe_snap_v4_day_receipts", xshe_snap_blobs),
            (XSHG_L2_V3_S3_PREFIX, xshg_l2_doc["identity"], XSHG_L2_V3_MAX_BYTES, "xshg_l2_v3_day_receipts", xshg_l2_blobs),
            (XSHE_L2_V3_S3_PREFIX, xshe_l2_doc["identity"], XSHE_L2_V3_MAX_BYTES, "xshe_l2_v3_day_receipts", xshe_l2_blobs),
        ):
            part = SealedDayPartition(
                store, prefix, ident, days,
                receipt_cache_dir=work_dir / rdir,
                max_bytes=max_b,
                protected_prefixes=PROTECTED_PREFIX_TUPLE,
            )
            part.inspect()
            if not part.sealed:
                for d in ROUTE1_PROBES:
                    pq_b, m = blobs[d]
                    if part.verify_existing_day(d, m["input_sha256"]) is None:
                        part.commit_day(d, pq_b, m)

    prior_after = verify_all_four_prior_sealed_prefixes_immutable(store)
    gate = evaluate_route1_pilot_v1_1_gate(stages, prior_before=prior_before, prior_after=prior_after)
    mem_end = check_cgroup_zero_swap()
    cap_after = check_track_b_capacity(store, 0)
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"pilot 结束后 account_sql_limit 漂移: {account_sql_limit()}")

    admit_doc = {
        "schema": "t0fp.wave4.route1_pilot_admit_receipt.v2",
        "contract_schema": CONTRACT_SCHEMA_ROUTE1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_revision": git_revision,
        "account_sql_limit": account_sql_limit(),
        "day_lanes": FIXED_DAY_LANES,
        "sql_workers": FIXED_SQL_WORKERS,
        "threads_per_lane": FIXED_THREADS_PER_LANE,
        "column_count": 112,
        "probes": list(ROUTE1_PROBES),
        "stratified_weights": list(ROUTE1_STRATIFIED_WEIGHTS),
        "oof_days_touched": 0,
        "etf_cache_dir": str(etf_cache_dir),
        "s3_key_layout_note": S3_FLAT_LEAF_LAYOUT_NOTE,
        "budget": {
            "combined_4prefix_max_bytes_425d": ROUTE1_COMBINED_MAX_BYTES,
            "dual_snap_v4_max_wall_s_425d": ROUTE1_DUAL_SNAP_MAX_WALL_S,
            "dual_snap_v4_max_wall_hours_425d": ROUTE1_DUAL_SNAP_MAX_WALL_S / 3600.0,
            "combined_4stage_stratified_max_wall_s_425d": ROUTE1_COMBINED_STRATIFIED_MAX_WALL_S,
            "combined_4stage_stratified_max_wall_hours_425d": ROUTE1_COMBINED_STRATIFIED_MAX_WALL_S / 3600.0,
            "combined_4stage_unweighted_max_wall_s_425d": ROUTE1_COMBINED_UNWEIGHTED_MAX_WALL_S,
            "combined_4stage_unweighted_max_wall_hours_425d": ROUTE1_COMBINED_UNWEIGHTED_MAX_WALL_S / 3600.0,
        },
        "combined_graham_projected_425d_s": gate["combined_graham_unweighted_425d_s"],
        "combined_graham_projected_425d_hours": gate["combined_graham_unweighted_425d_hours"],
        "combined_projected_mean_bytes": gate["combined_projected_unweighted_bytes"],
        **gate,
        "metrics": {
            "swap_peak_bytes": int(mem_end["swap_max"]),
            "peak_memory_gib": float(mem_end["peak"]) / float(1024 ** 3),
            "max_memory_bytes": int(100 * (1024 ** 3)),
        },
        "stages": stages,
        "prior_sealed_prefixes_before": prior_before,
        "prior_sealed_prefixes_after": prior_after,
        "capacity_before": cap_before,
        "capacity_after": cap_after,
        "memory": mem_end,
    }
    assert_zero_security_codes(admit_doc)
    # Always write receipt BEFORE raising so failed pilot leaves full diagnostics.
    (export_dir / "route1_pilot_admit_receipt.json").write_bytes(_encode_json(admit_doc) + b"\n")
    _write_sha256sums(export_dir)
    if not gate["passed"]:
        raise RuntimeError(
            f"Route 1 v2 3日探针未过线: strat_b={gate['combined_projected_stratified_bytes']}, "
            f"unw_b={gate['combined_projected_unweighted_bytes']}, "
            f"snap_h={gate['dual_snap_graham_unweighted_425d_hours']:.3f}, "
            f"strat_h={gate['combined_graham_stratified_425d_hours']:.3f}, "
            f"unw_h={gate['combined_graham_unweighted_425d_hours']:.3f}, "
            f"budget_ok={gate['budget_ok']}, snap_ok={gate['snap_ok']}, l2_ok={gate['l2_ok']}, "
            f"thin_ok={gate['thin_book_and_flag_ok']}, splits={gate['total_splits']}, "
            f"etf_q={gate['total_etf_queries_during_pilot']}, prior_ok={gate['prior_prefixes_immutable_ok']}"
        )
    return admit_doc


def parse_route1_stages(raw: str | Sequence[str] | None) -> tuple[str, ...]:
    """Parse and canonically order a comma-separated or sequence subset of Route 1 stages."""
    if raw is None:
        return ALL_ROUTE1_STAGES
    if isinstance(raw, str):
        tokens = [tok.strip().upper() for tok in raw.split(",") if tok.strip()]
    else:
        tokens = [str(tok).strip().upper() for tok in raw if str(tok).strip()]
    if not tokens:
        raise ValueError("Route 1 --stages 不可为空")
    unknown = sorted(set(tokens) - set(ALL_ROUTE1_STAGES))
    if unknown:
        raise ValueError(f"未知 Route 1 阶段: {unknown}; 允许值={list(ALL_ROUTE1_STAGES)}")
    wanted = set(tokens)
    return tuple(st for st in ALL_ROUTE1_STAGES if st in wanted)


def _assert_not_hdd_store(path: Path) -> Path:
    """Block writing --local-output-root directly into S3FS-mounted hdd-store."""
    raw_s = path.as_posix().rstrip("/")
    res_s = path.resolve(strict=False).as_posix().rstrip("/")
    for cand in (raw_s, res_s):
        for bad in HDD_STORE_FORBIDDEN_ROOTS:
            if cand == bad or cand.startswith(bad + "/"):
                raise ValueError(f"--local-output-root 严禁指向 S3FS hdd-store: {path}")
    return path


def _resolve_s3_bucket(requested: str) -> str:
    if requested in ("wenjie", "wangly"):
        return requested
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
    if user == "wangly" or (Path("/home/wangly").is_dir() and not Path("/home/wenjie").is_dir()):
        return "wangly"
    return "wenjie"


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    try:
        tmp.write_bytes(payload)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _load_route1_calendar(store: PayloadNativeS3) -> list[str]:
    from prepare_szse344_model_inputs import unwrap
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import CALENDAR_SHA, load_calendar

    try:
        return calendar_check(load_calendar(store._ctrl))
    except Exception:
        raw = store.get(WANGLY_CALENDAR_KEY)
        if raw is None or _sha256(raw) != CALENDAR_SHA:
            raise RuntimeError("未能从 S3 校验加载 425 日开发日历")
        doc = unwrap(json.loads(raw))
        days = doc["dates"] if isinstance(doc, dict) else doc
        return calendar_check([d for d in days if "2024-01-02" <= d <= DEV_MAX_DATE])


def preload_xshe_l1_and_priors_from_wangly_s3(
    store: PayloadNativeS3,
    wanted_days: Sequence[str],
) -> tuple[
    dict[str, list[dict[str, Any]]],
    dict[tuple[str, str, str], str],
    dict[tuple[str, str, str], float],
]:
    """Read-only zero-SQL preload of XSHE (00 + 30x) L1 universe and <= T-1 priors from wangly S3."""
    days_sorted = sorted({str(d) for d in wanted_days})
    if not days_sorted:
        return {}, {}, {}
    max_ym = days_sorted[-1][:7]
    if max_ym > DEV_MAX_DATE[:7]:
        raise ValueError(f"wangly L1 预载月份越界: {max_ym}")
    wanted_set = set(days_sorted)
    months_all = _iter_months(DAILY_REF_PRIOR_START_YM, max_ym)
    months_wanted = sorted({d[:7] for d in days_sorted})
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)

    man_raw = store.get(WANGLY_L1_MANIFEST_KEY)
    if man_raw is None or _sha256(man_raw) != WANGLY_L1_MANIFEST_SHA256:
        raise RuntimeError("wangly L1 manifest 缺失或 SHA-256 不符")
    man_doc = json.loads(man_raw)
    fmap = {str(r["month"]): str(r["path"]).replace("/home/wangly/hdd-store/", "") for r in man_doc["files"]}

    ks_ind, _, _ = store.list_level(WANGLY_INDUSTRY_PREFIX)
    stamps = sorted(
        k.rsplit("/", 1)[-1].removesuffix(".parquet")
        for k in ks_ind
        if k.endswith(".parquet") and k.rsplit("/", 1)[-1].removesuffix(".parquet") <= DEV_MAX_DATE
    )
    ind_cache: dict[str, dict[str, str]] = {}
    ind_stamp_by_day: dict[str, str] = {}
    for d in days_sorted:
        prev_st = [st for st in stamps if st < d]
        if not prev_st:
            raise RuntimeError(f"wangly 行业快照缺失: {d}")
        chosen = prev_st[-1]
        ind_stamp_by_day[d] = chosen
        if chosen not in ind_cache:
            iraw = store.get(f"{WANGLY_INDUSTRY_PREFIX}{chosen}.parquet")
            if iraw is None:
                raise FileNotFoundError(f"缺少 wangly 行业快照: {chosen}")
            ti = cat.read_parquet_bytes(
                iraw,
                columns=["code", "industry"],
                partition_date=chosen,
                has_verified_partition_bound=True,
                source_label=f"wangly_industry_{chosen}",
            ).to_pydict()
            ind_cache[chosen] = {
                str(c)[:6]: ("" if v is None else str(v))
                for c, v in zip(ti["code"], ti["industry"])
            }

    dp_map: dict[tuple[str, str], tuple[int, bool]] = {}
    st_map: dict[tuple[str, str], bool] = {}
    for ym in months_wanted:
        y, mo = ym.split("-")
        ks_dp, _, _ = store.list_level(f"outputs/sirui/algobench/anchors/raw/reference/daily_price/year={y}/month={mo}/")
        dp_keys = [k for k in ks_dp if "xshe" in k and k.endswith(".parquet")]
        if not dp_keys:
            raise FileNotFoundError(f"缺少 {ym} wangly 深市 daily_price")
        tdp = cat.read_parquet_bytes(
            store.get(dp_keys[0]),
            columns=["date", "code", "num_trades", "is_suspended"],
            has_verified_partition_bound=False,
            source_label=dp_keys[0],
            date_col="date",
        ).to_pydict()
        for d_v, c_v, tr_v, su_v in zip(tdp["date"], tdp["code"], tdp["num_trades"], tdp["is_suspended"]):
            ds = str(d_v)[:10]
            if ds not in wanted_set:
                continue
            cs = str(c_v)[:6]
            if not (cs.startswith("00") or cs.startswith("30")):
                continue
            tr_i = 0 if tr_v is None or (isinstance(tr_v, float) and np.isnan(tr_v)) else int(tr_v)
            dp_map[(ds, cs)] = (max(0, tr_i), bool(su_v))

        ks_st, _, _ = store.list_level(f"outputs/sirui/algobench/anchors/raw/reference/st_status/year={y}/month={mo}/")
        st_keys = [k for k in ks_st if "xshe" in k and k.endswith(".parquet")]
        if not st_keys:
            raise FileNotFoundError(f"缺少 {ym} wangly 深市 st_status")
        tst = cat.read_parquet_bytes(
            store.get(st_keys[0]),
            columns=["date", "code", "is_st"],
            has_verified_partition_bound=False,
            source_label=st_keys[0],
            date_col="date",
        ).to_pydict()
        for d_v, c_v, is_v in zip(tst["date"], tst["code"], tst["is_st"]):
            ds = str(d_v)[:10]
            if ds not in wanted_set:
                continue
            cs = str(c_v)[:6]
            if not (cs.startswith("00") or cs.startswith("30")):
                continue
            st_map[(ds, cs)] = bool(is_v)

    prev_close_map: dict[tuple[str, str, str], str] = {}
    turnover_records: list[tuple[str, str, str, float]] = []
    day_buckets: dict[str, dict[str, dict[str, Any]]] = {}
    for ym in months_all:
        key_l1 = fmap.get(ym)
        if not key_l1:
            raise FileNotFoundError(f"wangly L1 manifest 缺少月份: {ym}")
        raw_l1 = store.get(key_l1)
        if raw_l1 is None:
            raise FileNotFoundError(f"缺少 wangly L1 月表: {key_l1}")
        tl = cat.read_parquet_bytes(
            raw_l1,
            columns=["date", "code", "market", "prev_close", "limit_up", "limit_down", "total_turnover", "volume"],
            has_verified_partition_bound=False,
            source_label=key_l1,
            date_col="date",
        ).to_pydict()
        for d_v, c_v, mk_v, pc_v, lu_v, ld_v, tt_v, vol_v in zip(
            tl["date"], tl["code"], tl["market"], tl["prev_close"],
            tl["limit_up"], tl["limit_down"], tl["total_turnover"], tl["volume"],
        ):
            if str(mk_v) != "szse":
                continue
            cs = str(c_v)[:6]
            if len(cs) != 6 or not cs.isdigit() or not (cs.startswith("00") or cs.startswith("30")):
                continue
            ds = str(d_v)[:10]
            tt_f = np.nan if tt_v is None else float(tt_v)
            turnover_records.append((ds, "XSHE", cs, tt_f))
            if ds in wanted_set:
                pc_s = _fmt_opt_price(pc_v)
                if pc_s is not None:
                    prev_close_map[(ds, "XSHE", cs)] = pc_s
                tr_i, dp_susp = dp_map.get((ds, cs), (0, True))
                vol_f = 0.0 if vol_v is None or not np.isfinite(float(vol_v)) else float(vol_v)
                halted = (vol_f <= 0.0) or bool(dp_susp) or (tr_i == 0)
                up_s = "NULL" if lu_v is None or not np.isfinite(float(lu_v)) or float(lu_v) <= 0.0 else f"{float(lu_v):.6f}"
                dn_s = "NULL" if ld_v is None or not np.isfinite(float(ld_v)) or float(ld_v) <= 0.0 else f"{float(ld_v):.6f}"
                ind_s = ind_cache[ind_stamp_by_day[ds]].get(cs, "")
                sec_etf = INDUSTRY_TO_SECTOR_ETF_159.get(ind_s, "159915" if cs.startswith("30") else "159922")
                day_buckets.setdefault(ds, {})[cs] = {
                    "code": cs,
                    "trades": int(tr_i),
                    "halted": halted,
                    "up": up_s,
                    "down": dn_s,
                    "st": bool(st_map.get((ds, cs), False)),
                    "sector_etf": sec_etf,
                }

    by_day: dict[str, list[dict[str, Any]]] = {}
    for ds in days_sorted:
        stock_dict = day_buckets.get(ds, {})
        rows = [stock_dict[c] for c in sorted(stock_dict)]
        if len(rows) < 2500:
            raise RuntimeError(f"{ds} wangly 深市 XSHE L1 证券池数量异常偏低: {len(rows)}")
        by_day[ds] = rows
    prior_t3m_map = compute_causal_prior_t3m_map(turnover_records, days_sorted)
    return by_day, prev_close_map, prior_t3m_map


class LocalDayPartition:
    """Zero-S3 local /tmp staging partition mirroring SealedDayPartition for intranet transfer."""

    def __init__(
        self,
        root_dir: Path,
        stage_key: str,
        identity: str,
        days: list[str],
        max_bytes: int,
    ) -> None:
        self.root_dir = _assert_not_hdd_store(root_dir)
        self.stage_key = stage_key
        self.data_dir = self.root_dir / stage_key
        self.receipt_cache_dir = self.root_dir / f"{stage_key}_day_receipts"
        self.identity = identity
        self.days = list(days)
        self.max_bytes = max_bytes
        self.sealed = False
        self.seen: dict[str, dict[str, Any]] = {}
        self.existing_by_day: dict[str, dict[str, Any]] = {}

    def data_key(self, day: str) -> str:
        return f"{self.stage_key}/{day}.parquet"

    def data_path(self, day: str) -> Path:
        return self.data_dir / f"{day}.parquet"

    def local_receipt_path(self, day: str) -> Path:
        return self.receipt_cache_dir / f"{day}.json"

    def inspect(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.receipt_cache_dir.mkdir(parents=True, exist_ok=True)
        for d in self.days:
            dp = self.data_path(d)
            rp = self.local_receipt_path(d)
            if dp.is_file() and rp.is_file():
                sz = int(dp.stat().st_size)
                if sz > 0:
                    rec = json.loads(rp.read_bytes())
                    self.seen[self.data_key(d)] = {"key": self.data_key(d), "bytes": sz}
                    self.existing_by_day[d] = rec

    def total_bytes(self) -> int:
        return sum(int(v["bytes"]) for v in self.seen.values())

    def verify_existing_day(self, day: str, expected_input_sha: str | None = None) -> dict[str, Any] | None:
        dp = self.data_path(day)
        cached = self.existing_by_day.get(day)
        if cached is None or not dp.is_file():
            return None
        if cached.get("identity") != self.identity:
            return None
        if expected_input_sha is not None and cached.get("input_sha256") != expected_input_sha:
            return None
        raw = dp.read_bytes()
        if len(raw) != int(cached.get("parquet_bytes", -1)):
            return None
        if _sha256(raw) != cached.get("parquet_sha256"):
            return None
        return cached

    def commit_day(self, day: str, parquet_bytes: bytes, receipt_doc: dict[str, Any]) -> None:
        if self.total_bytes() + len(parquet_bytes) > self.max_bytes:
            raise RuntimeError(f"本地暂存字节超出上限 {self.max_bytes}")
        _atomic_write_bytes(self.data_path(day), parquet_bytes)
        _atomic_write_bytes(self.local_receipt_path(day), _encode_json(receipt_doc) + b"\n")
        self.seen[self.data_key(day)] = {"key": self.data_key(day), "bytes": len(parquet_bytes)}
        self.existing_by_day[day] = receipt_doc

    def finalize_local(self) -> dict[str, Any]:
        missing = [d for d in sorted(self.days) if self.data_key(d) not in self.seen]
        if missing:
            raise RuntimeError(f"本地暂存 {self.stage_key} 缺失 {len(missing)} 天（如 {missing[:5]}）")
        return {
            "sealed": False,
            "total_bytes": self.total_bytes(),
            "object_count": len(self.days),
            "ledger_sha256": "",
            "keys_sha256": "",
        }


def _load_decisions_bin_from_local_snap(
    snap_dir: Path,
    day: str,
    codes_sorted: list[str],
    cat: DevSealedCatalog,
) -> bytes:
    path = snap_dir / f"{day}.parquet"
    if not path.is_file():
        raise FileNotFoundError(f"缺少前置本地 Snap v4 分片以构造 L2 v3 决策向量: {path}")
    tbl = read_sealed_parquet_bytes(
        cat, path.read_bytes(), day=day, columns=["code", "slot_id", "trigger_kind", "decision_at_ns"], source_label=str(path)
    )
    return extract_l2_decision_input_bytes_from_table(tbl, codes_sorted)


def _run_snap_v4_full(
    *,
    store: PayloadNativeS3,
    bin_dir: Path,
    work_dir: Path,
    export_dir: Path,
    days: list[str],
    market: str,
    prefix: str,
    all_l1: dict[str, list[dict[str, Any]]],
    prev_close_map: Mapping[tuple[str, str, str], str],
    prior_t3m_map: Mapping[tuple[str, str, str], float],
    etf_cache_dir: Path,
    git_revision: str,
    repo_root: Path,
    local_output_root: Path | None = None,
) -> dict[str, Any]:
    from snapshot.account_sql import account_sql_limit

    stage_key = f"{market.lower()}_snap_v4"
    ident, exe_sha, prep_sha = _snap_v4_identity(bin_dir, market)
    max_b = STAGE_MAX_BYTES[f"{market}_SNAP_V4"]
    tmp_bin_dir = work_dir / f"tmp_{stage_key}"
    tmp_bin_dir.mkdir(parents=True, exist_ok=True)
    part: SealedDayPartition | LocalDayPartition
    if local_output_root is not None:
        part = LocalDayPartition(local_output_root, stage_key, ident, days, max_bytes=max_b)
    else:
        part = SealedDayPartition(
            store, prefix, ident, days,
            receipt_cache_dir=work_dir / f"{stage_key}_day_receipts",
            max_bytes=max_b,
            protected_prefixes=PROTECTED_PREFIX_TUPLE,
        )
    part.inspect()

    t0 = time.monotonic()
    pending: list[tuple[str, bytes, list[str]]] = []
    reused = 0
    if part.sealed:
        reused = len(days)
    else:
        for d in days:
            req_b, codes_s = build_snap_v4_day_request(
                d, market, all_l1[d], prev_close_map, prior_t3m_map, include_reference_etfs=True
            )
            if part.verify_existing_day(d, _sha256(req_b)) is not None:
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
                        invoke_cpp_snap_v4,
                        bin_dir, d_c, market, r_c, c_c, tmp_bin_dir,
                        prepared=True, threads=FIXED_THREADS_PER_LANE, sql_workers=FIXED_SQL_WORKERS,
                        identity_hash=ident, etf_cache_dir=etf_cache_dir, return_decisions_bin=False,
                    )] = d_c

            _fill()
            done_cnt = 0
            while inflight:
                done, _ = wait(inflight, return_when=FIRST_COMPLETED)
                for fut in done:
                    d_done = inflight.pop(fut)
                    pq_b, m_done, _ = fut.result()
                    with commit_lock:
                        part.commit_day(d_done, pq_b, m_done)
                    del pq_b
                    done_cnt += 1
                    if done_cnt % 25 == 0 or done_cnt == len(pending):
                        if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
                            raise RuntimeError(f"运行期 account_sql_limit 漂移: {account_sql_limit()}")
                        mem_p = check_cgroup_zero_swap()
                        check_track_b_capacity(store, 0)
                        print(json.dumps({
                            "stage": stage_key,
                            "mode": ("local" if local_output_root is not None else "s3"),
                            "committed": done_cnt,
                            "pending_total": len(pending),
                            "reused": reused,
                            "elapsed_s": round(time.monotonic() - t0, 2),
                            "bytes": part.total_bytes(),
                            "memory_peak_mb": round(mem_p["peak"] / (1024 * 1024), 1),
                            "swap": mem_p["swap_current"],
                        }), flush=True)
                _fill()

    all_day_metrics = [part.existing_by_day[d] for d in days if d in part.existing_by_day and part.existing_by_day[d].get("diagnostics")]
    diag_agg = _aggregate_snap_v4(all_day_metrics) if all_day_metrics else {}
    if isinstance(part, LocalDayPartition):
        seal_res = part.finalize_local()
    else:
        seal_res = part.seal(
            work_dir=work_dir, git_revision=git_revision, repo_root=repo_root,
            report_path="PLAN/2026-12-22-dual-market-t0-first-principles-roadmap.md",
            consumer="t0-fp-wave4-20261224",
        )
    out_doc = {
        "schema": f"t0fp.wave4.{stage_key}_ledger.v1",
        "prefix": prefix,
        "storage_mode": ("local_staging" if local_output_root is not None else "s3_sealed"),
        "market": market,
        "boards": (["60", "688"] if market == "XSHG" else ["00", "30"]),
        "row_bytes": 448,
        "column_count": 112,
        "identity": ident,
        "git_revision": git_revision,
        "collector_sha256": exe_sha,
        "prepared_mysql_sha256": prep_sha,
        "date_count": len(days),
        "max_date": DEV_MAX_DATE,
        "reused_days": reused,
        "newly_scanned_days": len(pending),
        "wall_s": time.monotonic() - t0,
        "total_bytes": seal_res["total_bytes"],
        "object_count": seal_res["object_count"],
        "max_roundtrip_abs_diff": 0.0,
        "duplicate_decision_code_rows": 0,
        "ledger_sha256": seal_res["ledger_sha256"],
        "keys_sha256": seal_res["keys_sha256"],
        "diagnostics_summary": diag_agg,
        "s3_key_layout_note": S3_FLAT_LEAF_LAYOUT_NOTE,
    }
    assert_zero_security_codes(out_doc)
    payload = _encode_json(out_doc) + b"\n"
    _atomic_write_bytes(export_dir / f"{stage_key}_ledger.json", payload)
    if local_output_root is not None:
        _atomic_write_bytes(local_output_root / f"{stage_key}_ledger.json", payload)
    return out_doc


def _load_snap_table_for_l2(
    store: PayloadNativeS3,
    snap_prefix: str,
    local_snap_root: Path | None,
    day: str,
    cat: DevSealedCatalog,
    *,
    columns: Sequence[str],
) -> pa.Table:
    if local_snap_root is not None:
        path = local_snap_root / "xshe_snap_v4" / f"{day}.parquet"
        if not path.is_file():
            raise FileNotFoundError(f"缺少前置本地 Snap v4 分片以构造 L2 v3 决策向量: {path}")
        return read_sealed_parquet_bytes(
            cat, path.read_bytes(), day=day, columns=list(columns), source_label=str(path)
        )
    key = f"{snap_prefix}{day}.parquet"
    blob = store.get(key)
    if blob is None:
        raise FileNotFoundError(f"缺少前置 Snap v4 分片以构造 L2 v3 决策向量: {key}")
    return read_sealed_parquet_bytes(cat, blob, day=day, columns=list(columns), source_label=key)


def _run_l2_v3_full(
    *,
    store: PayloadNativeS3,
    bin_dir: Path,
    work_dir: Path,
    export_dir: Path,
    days: list[str],
    market: str,
    prefix: str,
    snap_prefix: str,
    snap_ident: str,
    all_l1: dict[str, list[dict[str, Any]]],
    git_revision: str,
    repo_root: Path,
    local_output_root: Path | None = None,
    local_snap_root: Path | None = None,
    full_days: list[str] | None = None,
    seal_on_complete: bool = True,
) -> dict[str, Any]:
    from snapshot.account_sql import account_sql_limit

    stage_key = f"{market.lower()}_l2_v3"
    snap_stage_key = f"{market.lower()}_snap_v4"
    ident, exe_sha, prep_sha = _l2_v3_identity(bin_dir, market, snap_ident, repo_root=repo_root)
    max_b = STAGE_MAX_BYTES[f"{market}_L2_V3"]
    tmp_bin_dir = work_dir / f"tmp_{stage_key}"
    tmp_bin_dir.mkdir(parents=True, exist_ok=True)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    effective_snap_root = local_snap_root if local_snap_root is not None else local_output_root
    part: SealedDayPartition | LocalDayPartition
    if local_output_root is not None:
        part = LocalDayPartition(local_output_root, stage_key, ident, days, max_bytes=max_b)
    else:
        part = SealedDayPartition(
            store, prefix, ident, (full_days if full_days is not None else days),
            receipt_cache_dir=work_dir / f"{stage_key}_day_receipts",
            max_bytes=max_b,
            protected_prefixes=PROTECTED_PREFIX_TUPLE,
        )
    part.inspect()

    t0 = time.monotonic()
    pending_days: list[str] = []
    reused = 0
    if part.sealed:
        reused = len(days)
    else:
        for d in days:
            if isinstance(part, LocalDayPartition):
                if part.verify_existing_day(d) is not None:
                    reused += 1
                else:
                    pending_days.append(d)
            else:
                dk = part.data_key(d)
                cached = part.existing_by_day.get(d)
                if (
                    dk in part.seen
                    and cached is not None
                    and cached.get("identity") == ident
                    and int(cached.get("parquet_bytes", -1)) == int(part.seen[dk]["bytes"])
                ):
                    reused += 1
                else:
                    pending_days.append(d)

    def _run_day(d_c: str) -> tuple[bytes, dict[str, Any]]:
        if market == "XSHE":
            snap_tbl = _load_snap_table_for_l2(
                store, snap_prefix, effective_snap_root, d_c, cat,
                columns=["code", "slot_id", "trigger_kind", "decision_at_ns", "state_flags"],
            )
            r_c, c_c = build_l2_v3_day_request_aligned_to_snap(d_c, market, all_l1[d_c], snap_tbl)
            dec_b = extract_l2_decision_input_bytes_from_table(snap_tbl, c_c)
        else:
            r_c, c_c = build_snap_v4_day_request(d_c, market, all_l1[d_c], {}, {}, include_reference_etfs=False)
            if effective_snap_root is not None:
                dec_b = _load_decisions_bin_from_local_snap(effective_snap_root / snap_stage_key, d_c, c_c, cat)
            else:
                dec_b = _load_decisions_bin_from_s3_snap(store, snap_prefix, d_c, c_c, cat)
        return invoke_cpp_l2_v3(
            bin_dir, d_c, market, r_c, c_c, dec_b, tmp_bin_dir,
            prepared=True, threads=FIXED_THREADS_PER_LANE, sql_workers=FIXED_SQL_WORKERS,
            identity_hash=ident,
        )

    if pending_days and not part.sealed:
        commit_lock = threading.Lock()
        it = iter(pending_days)
        max_inflight = FIXED_DAY_LANES * 2
        with ThreadPoolExecutor(max_workers=FIXED_DAY_LANES) as ex_pool:
            inflight: dict[Any, str] = {}

            def _fill() -> None:
                while len(inflight) < max_inflight:
                    nxt = next(it, None)
                    if nxt is None:
                        return
                    inflight[ex_pool.submit(_run_day, nxt)] = nxt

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
                    if done_cnt % 25 == 0 or done_cnt == len(pending_days):
                        if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
                            raise RuntimeError(f"运行期 account_sql_limit 漂移: {account_sql_limit()}")
                        mem_p = check_cgroup_zero_swap()
                        check_track_b_capacity(store, 0)
                        print(json.dumps({
                            "stage": stage_key,
                            "mode": ("local" if local_output_root is not None else "s3"),
                            "committed": done_cnt,
                            "pending_total": len(pending_days),
                            "reused": reused,
                            "elapsed_s": round(time.monotonic() - t0, 2),
                            "bytes": part.total_bytes(),
                            "memory_peak_mb": round(mem_p["peak"] / (1024 * 1024), 1),
                            "swap": mem_p["swap_current"],
                        }), flush=True)
                _fill()

    all_day_metrics = [part.existing_by_day[d] for d in days if d in part.existing_by_day and part.existing_by_day[d].get("diagnostics")]
    diag_agg = _aggregate_l2_v3(all_day_metrics) if all_day_metrics else {}
    if isinstance(part, LocalDayPartition):
        seal_res = part.finalize_local()
        storage_mode = "local_staging"
    elif not seal_on_complete:
        missing_slice = [d for d in days if part.data_key(d) not in part.seen]
        if missing_slice:
            raise RuntimeError(f"S3 切片 {stage_key} 缺失 {len(missing_slice)} 天（如 {missing_slice[:5]}）")
        slice_bytes = sum(int(part.seen[part.data_key(d)]["bytes"]) for d in days)
        seal_res = {
            "sealed": False,
            "total_bytes": slice_bytes,
            "object_count": len(days),
            "ledger_sha256": "",
            "keys_sha256": "",
        }
        storage_mode = "s3_unsealed_slice"
    else:
        seal_res = part.seal(
            work_dir=work_dir, git_revision=git_revision, repo_root=repo_root,
            report_path="PLAN/2026-12-22-dual-market-t0-first-principles-roadmap.md",
            consumer="t0-fp-wave4-20261224",
        )
        storage_mode = "s3_sealed"
    out_doc: dict[str, Any] = {
        "schema": f"t0fp.wave4.{stage_key}_ledger.v1",
        "prefix": prefix,
        "storage_mode": storage_mode,
        "market": market,
        "boards": (["60", "688"] if market == "XSHG" else ["00", "30"]),
        "row_bytes": 48,
        "identity": ident,
        "git_revision": git_revision,
        "collector_sha256": exe_sha,
        "prepared_mysql_sha256": prep_sha,
        "date_count": len(days),
        "max_date": DEV_MAX_DATE,
        "sliced": bool(not seal_on_complete or (full_days is not None and len(days) != len(full_days))),
        "date_start": days[0],
        "date_end": days[-1],
        "reused_days": reused,
        "newly_scanned_days": len(pending_days),
        "wall_s": time.monotonic() - t0,
        "total_bytes": seal_res["total_bytes"],
        "object_count": seal_res["object_count"],
        "max_roundtrip_abs_diff": 0.0,
        "duplicate_decision_code_rows": 0,
        "ledger_sha256": seal_res["ledger_sha256"],
        "keys_sha256": seal_res["keys_sha256"],
        "diagnostics_summary": diag_agg,
        "s3_key_layout_note": S3_FLAT_LEAF_LAYOUT_NOTE,
    }
    assert_zero_security_codes(out_doc)
    payload = _encode_json(out_doc) + b"\n"
    _atomic_write_bytes(export_dir / f"{stage_key}_ledger.json", payload)
    if local_output_root is not None:
        _atomic_write_bytes(local_output_root / f"{stage_key}_ledger.json", payload)
    return out_doc


def run_route1_full(
    *,
    bin_dir: Path,
    work_dir: Path,
    etf_cache_dir: Path,
    git_revision: str,
    stages: Sequence[str] | str | None = None,
    local_output_root: Path | None = None,
    local_snap_root: Path | None = None,
    date_start: str | None = None,
    date_end: str | None = None,
    s3_bucket: str = "auto",
) -> dict[str, Any]:
    from snapshot.account_sql import account_sql_limit

    stages_tuple = parse_route1_stages(stages)
    if date_start is not None and date_start > DEV_MAX_DATE:
        raise ValueError(f"--date-start 越界: {date_start} > {DEV_MAX_DATE}")
    if date_end is not None and date_end > DEV_MAX_DATE:
        raise ValueError(f"--date-end 越界: {date_end} > {DEV_MAX_DATE}")
    if date_start is not None and date_end is not None and date_start > date_end:
        raise ValueError(f"--date-start > --date-end: {date_start} > {date_end}")
    is_date_slice = (date_start is not None) or (date_end is not None)

    bucket = _resolve_s3_bucket(s3_bucket)
    if local_output_root is not None:
        local_output_root = _assert_not_hdd_store(local_output_root)
        local_output_root.mkdir(parents=True, exist_ok=True)
        local_free = shutil.disk_usage(local_output_root).free
        if local_free < MIN_LOCAL_STAGING_FREE_BYTES:
            raise RuntimeError(f"本地暂存盘可用空间不足 20 GiB: {local_free}")
    elif bucket != "wenjie":
        raise RuntimeError("非 wenjie 节点必须传 --local-output-root，严禁向 wangly S3 写入新对象")
    if local_snap_root is not None:
        local_snap_root = _assert_not_hdd_store(local_snap_root)

    check_cgroup_zero_swap()
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"启动前 account_sql_limit != 2: {account_sql_limit()}")
    if bucket == "wenjie":
        if not etf_cache_dir.is_dir():
            raise FileNotFoundError(f"etf_cache 目录不存在，严禁重建: {etf_cache_dir}")
    else:
        etf_cache_dir.mkdir(parents=True, exist_ok=True)

    store = PayloadNativeS3(bucket)
    s3_before_raw = store.account()
    prior_before: dict[str, Any] = {"skipped_non_wenjie": True}
    if local_output_root is None:
        prior_before = verify_all_four_prior_sealed_prefixes_immutable(store)
        cap_before = check_track_b_capacity(store, ROUTE1_COMBINED_MAX_BYTES)
    else:
        cap_before = check_track_b_capacity(store, 0)

    full_days = _load_route1_calendar(store)
    if len(full_days) != PANEL_DAYS or full_days[0] != "2024-01-02" or full_days[-1] != DEV_MAX_DATE:
        raise RuntimeError("425 开发日历校验失败")
    run_days = [
        d for d in full_days
        if (date_start is None or d >= date_start) and (date_end is None or d <= date_end)
    ]
    if not run_days:
        raise ValueError(f"日期切片无匹配交易日: {date_start}..{date_end}")
    if is_date_slice and any(s.endswith("_SNAP_V4") for s in stages_tuple):
        raise ValueError("日期切片仅用于 L2 v3 阶段，Snap v4 必须全量 425 日运行")

    work_dir.mkdir(parents=True, exist_ok=True)
    export_dir = work_dir / "export"
    export_dir.mkdir(parents=True, exist_ok=True)
    repo_root = Path(__file__).resolve().parents[2]
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    t0 = time.monotonic()

    need_xshg = any(s.startswith("XSHG_") for s in stages_tuple)
    need_xshe = any(s.startswith("XSHE_") for s in stages_tuple)
    need_snap_priors = any(s.endswith("_SNAP_V4") for s in stages_tuple)
    has_barra_daily_ref = (
        store.head("outputs/sirui/published/barra-pit-rescued-20261207/daily_ref/stock/2024-01.parquet") is not None
    )

    prev_close_map: dict[tuple[str, str, str], str] = {}
    prior_t3m_map: dict[tuple[str, str, str], float] = {}
    xshg_l1: dict[str, list[dict[str, Any]]] = {}
    xshe_l1: dict[str, list[dict[str, Any]]] = {}

    if has_barra_daily_ref:
        if need_snap_priors:
            prev_close_map, prior_t3m_map = preload_daily_ref_priors_from_s3(store, run_days)
        if need_xshg:
            xshg_l1 = preload_xshg_l1_v3_from_s3(store, run_days)
        if need_xshe:
            xshe_l1 = preload_xshe_l1_v4_from_s3(store, run_days)
    else:
        if need_xshg:
            raise RuntimeError(f"bucket={bucket} 缺失 barra daily_ref，仅支持 深市 XSHE 阶段")
        if need_xshe:
            xshe_l1, prev_close_map, prior_t3m_map = preload_xshe_l1_and_priors_from_wangly_s3(store, run_days)

    effective_xshe_snap_root: Path | None = None
    if local_snap_root is not None:
        effective_xshe_snap_root = local_snap_root
    elif local_output_root is not None:
        if (local_output_root / "xshe_snap_v4").is_dir():
            effective_xshe_snap_root = local_output_root
        elif (local_output_root.parent / "route1-xshe-v4-20261224" / "xshe_snap_v4").is_dir():
            effective_xshe_snap_root = local_output_root.parent / "route1-xshe-v4-20261224"

    ledgers: dict[str, dict[str, Any]] = {}
    if "XSHG_SNAP_V4" in stages_tuple:
        ledgers["XSHG_SNAP_V4"] = _run_snap_v4_full(
            store=store, bin_dir=bin_dir, work_dir=work_dir, export_dir=export_dir, days=run_days,
            market="XSHG", prefix=XSHG_SNAP_V4_S3_PREFIX, all_l1=xshg_l1,
            prev_close_map=prev_close_map, prior_t3m_map=prior_t3m_map,
            etf_cache_dir=etf_cache_dir, git_revision=git_revision, repo_root=repo_root,
            local_output_root=local_output_root,
        )
    if "XSHE_SNAP_V4" in stages_tuple:
        ledgers["XSHE_SNAP_V4"] = _run_snap_v4_full(
            store=store, bin_dir=bin_dir, work_dir=work_dir, export_dir=export_dir, days=run_days,
            market="XSHE", prefix=XSHE_SNAP_V4_S3_PREFIX, all_l1=xshe_l1,
            prev_close_map=prev_close_map, prior_t3m_map=prior_t3m_map,
            etf_cache_dir=etf_cache_dir, git_revision=git_revision, repo_root=repo_root,
            local_output_root=local_output_root,
        )
    if "XSHG_L2_V3" in stages_tuple:
        if "XSHG_SNAP_V4" in ledgers:
            xshg_snap_ident = str(ledgers["XSHG_SNAP_V4"]["identity"])
        else:
            xshg_snap_ident, _, _ = _snap_v4_identity(bin_dir, "XSHG")
            if local_output_root is None and store.head(XSHG_SNAP_V4_S3_PREFIX + "_ledger.json") is None:
                raise RuntimeError("XSHG_L2_V3 依赖已封存的 XSHG_SNAP_V4 前缀")
        ledgers["XSHG_L2_V3"] = _run_l2_v3_full(
            store=store, bin_dir=bin_dir, work_dir=work_dir, export_dir=export_dir, days=run_days,
            market="XSHG", prefix=XSHG_L2_V3_S3_PREFIX, snap_prefix=XSHG_SNAP_V4_S3_PREFIX,
            snap_ident=xshg_snap_ident, all_l1=xshg_l1,
            git_revision=git_revision, repo_root=repo_root, local_output_root=local_output_root,
            full_days=full_days, seal_on_complete=not is_date_slice,
        )
    if "XSHE_L2_V3" in stages_tuple:
        if "XSHE_SNAP_V4" in ledgers:
            xshe_snap_ident = str(ledgers["XSHE_SNAP_V4"]["identity"])
        else:
            xshe_snap_ident = _resolve_xshe_snap_ident(
                store, XSHE_SNAP_V4_S3_PREFIX, effective_xshe_snap_root, run_days[0], cat
            )
        ledgers["XSHE_L2_V3"] = _run_l2_v3_full(
            store=store, bin_dir=bin_dir, work_dir=work_dir, export_dir=export_dir, days=run_days,
            market="XSHE", prefix=XSHE_L2_V3_S3_PREFIX, snap_prefix=XSHE_SNAP_V4_S3_PREFIX,
            snap_ident=xshe_snap_ident, all_l1=xshe_l1,
            git_revision=git_revision, repo_root=repo_root, local_output_root=local_output_root,
            local_snap_root=effective_xshe_snap_root,
            full_days=full_days, seal_on_complete=not is_date_slice,
        )

    prior_after: dict[str, Any] = {"skipped_non_wenjie": True}
    if local_output_root is None:
        prior_after = verify_all_four_prior_sealed_prefixes_immutable(store)
    mem_end = check_cgroup_zero_swap()
    cap_after = check_track_b_capacity(store, 0)
    s3_after_raw = store.account()
    etf_cache_files = len(list(etf_cache_dir.glob("*.npz")))
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"全期结束后 account_sql_limit 漂移: {account_sql_limit()}")

    total_new_bytes = sum(int(doc["total_bytes"]) for doc in ledgers.values())
    is_local = local_output_root is not None
    summary = {
        "schema": ("t0fp.wave4.route1_local_stage_summary.v1" if is_local else "t0fp.wave4.route1_full_425d_summary.v1"),
        "contract_schema": CONTRACT_SCHEMA_ROUTE1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_revision": git_revision,
        "s3_bucket": bucket,
        "storage_mode": ("local_staging" if is_local else "s3_sealed"),
        "stages_requested": list(stages_tuple),
        "oof_days_touched": 0,
        "account_sql_limit": account_sql_limit(),
        "etf_cache_dir": str(etf_cache_dir),
        "etf_cache_files_after": etf_cache_files,
        "total_wall_s": time.monotonic() - t0,
        "total_new_bytes": total_new_bytes,
        "total_new_s3_bytes": (0 if is_local else total_new_bytes),
        "s3_size_before": int(s3_before_raw["size"]),
        "s3_size_after": int(s3_after_raw["size"]),
        "s3_size_delta_bytes": int(s3_after_raw["size"]) - int(s3_before_raw["size"]),
        "s3_prefix_usage_before": dict(s3_before_raw.get("prefixUsage", {})),
        "s3_prefix_usage_after": dict(s3_after_raw.get("prefixUsage", {})),
        "max_roundtrip_abs_diff": 0.0,
        "duplicate_decision_code_rows": 0,
        "s3_key_layout_note": S3_FLAT_LEAF_LAYOUT_NOTE,
        "new_prefixes": {
            k: {
                "prefix": doc["prefix"],
                "storage_mode": doc["storage_mode"],
                "date_count": doc["date_count"],
                "object_count": doc["object_count"],
                "total_bytes": doc["total_bytes"],
                "ledger_sha256": doc["ledger_sha256"],
                "keys_sha256": doc["keys_sha256"],
                "reused_days": doc["reused_days"],
                "newly_scanned_days": doc["newly_scanned_days"],
                "wall_s": doc["wall_s"],
            }
            for k, doc in ledgers.items()
        },
        "prior_sealed_prefixes_before": prior_before,
        "prior_sealed_prefixes_after": prior_after,
        "capacity_before": cap_before,
        "capacity_after": cap_after,
        "memory": mem_end,
    }
    assert_zero_security_codes(summary)
    summary_bytes = _encode_json(summary) + b"\n"
    out_name = "route1_local_stage_summary.json" if is_local else "route1_full_425d_summary.json"
    _atomic_write_bytes(export_dir / out_name, summary_bytes)
    if local_output_root is not None:
        _atomic_write_bytes(local_output_root / out_name, summary_bytes)
    _write_sha256sums(export_dir)
    return summary


def ingest_imported_xshe(
    *,
    import_dir: Path,
    work_dir: Path,
    stages: Sequence[str] | str | None = ("XSHE_SNAP_V4", "XSHE_L2_V3"),
    store: PayloadNativeS3 | None = None,
    days_override: Sequence[str] | None = None,
    prefixes_override: Mapping[str, str] | None = None,
    repo_root_override: Path | None = None,
    skip_system_checks: bool = False,
) -> dict[str, Any]:
    """Verify intranet-transferred XSHE Snap v4 / L2 v3 shards and seal into wenjie S3 L1 prefixes."""
    stages_tuple = parse_route1_stages(stages)
    if any(not st.startswith("XSHE_") for st in stages_tuple):
        raise ValueError(f"ingest-imported-xshe 仅支持 深市 XSHE 阶段，收到: {stages_tuple}")

    manifest_path = import_dir / "TRANSFER_MANIFEST.json"
    marker_path = import_dir / "_IMPORT_VERIFIED"
    if not manifest_path.is_file() or not marker_path.is_file():
        raise FileNotFoundError(f"导入目录缺失 TRANSFER_MANIFEST.json 或 _IMPORT_VERIFIED: {import_dir}")
    manifest_bytes = manifest_path.read_bytes()
    manifest_sha = _sha256(manifest_bytes)
    manifest = json.loads(manifest_bytes)
    marker = json.loads(marker_path.read_bytes())
    if marker.get("manifest_sha256") != manifest_sha or marker.get("producer") != "wangly":
        raise RuntimeError("导入目录 _IMPORT_VERIFIED 与 TRANSFER_MANIFEST.json 校验不符")
    if manifest.get("producer") != "wangly" or marker.get("run_id") != manifest.get("run_id"):
        raise RuntimeError("导入目录 producer 或 run_id 校验不符")
    manifest_files = {str(item["path"]): item for item in manifest.get("files", [])}

    if store is None:
        store = PayloadNativeS3("wenjie")
    if not skip_system_checks:
        check_cgroup_zero_swap()
        prior_before = verify_all_four_prior_sealed_prefixes_immutable(store)
        cap_before = check_track_b_capacity(store, 0)
    else:
        prior_before = {"skipped_for_test": True}
        cap_before = {}

    if days_override is not None:
        days = sorted(str(d) for d in days_override)
    else:
        days = _load_route1_calendar(store)
        if len(days) != PANEL_DAYS or days[0] != "2024-01-02" or days[-1] != DEV_MAX_DATE:
            raise RuntimeError("425 开发日历校验失败")

    work_dir.mkdir(parents=True, exist_ok=True)
    export_dir = work_dir / "export"
    export_dir.mkdir(parents=True, exist_ok=True)
    repo_root = repo_root_override if repo_root_override is not None else Path(__file__).resolve().parents[2]
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    t0 = time.monotonic()

    pfx_map = {
        "XSHE_SNAP_V4": (prefixes_override or {}).get("XSHE_SNAP_V4", XSHE_SNAP_V4_S3_PREFIX),
        "XSHE_L2_V3": (prefixes_override or {}).get("XSHE_L2_V3", XSHE_L2_V3_S3_PREFIX),
    }

    sealed_ledgers: dict[str, dict[str, Any]] = {}
    for stage_name in stages_tuple:
        stage_dir = stage_name.lower()
        prefix = pfx_map[stage_name]
        ledger_rel = f"{stage_dir}_ledger.json"
        if ledger_rel not in manifest_files:
            raise FileNotFoundError(f"TRANSFER_MANIFEST 缺失 {ledger_rel}")
        ledger_raw = (import_dir / ledger_rel).read_bytes()
        if _sha256(ledger_raw) != manifest_files[ledger_rel]["sha256"]:
            raise RuntimeError(f"{ledger_rel} SHA-256 与 TRANSFER_MANIFEST 不符")
        src_ledger = json.loads(ledger_raw)
        if src_ledger.get("market") != "XSHE":
            raise RuntimeError(f"{ledger_rel} market != XSHE")
        stage_ident = str(src_ledger["identity"])
        git_rev = str(src_ledger["git_revision"])

        part = SealedDayPartition(
            store, prefix, stage_ident, days,
            receipt_cache_dir=work_dir / f"{stage_dir}_day_receipts",
            max_bytes=STAGE_MAX_BYTES[stage_name],
            protected_prefixes=PROTECTED_PREFIX_TUPLE,
        )
        part.inspect()

        expected_inputs: dict[str, str] = {}
        day_receipts: dict[str, dict[str, Any]] = {}
        imported_days_set: set[str] = set()
        for d in days:
            rec_rel = f"{stage_dir}_day_receipts/{d}.json"
            if rec_rel in manifest_files:
                rec_raw = (import_dir / rec_rel).read_bytes()
                if _sha256(rec_raw) != manifest_files[rec_rel]["sha256"]:
                    raise RuntimeError(f"{rec_rel} SHA-256 与 TRANSFER_MANIFEST 不符")
                rec = json.loads(rec_raw)
                if rec.get("market") != "XSHE" or rec.get("date") != d or rec.get("identity") != stage_ident:
                    raise RuntimeError(f"{rec_rel} 元数据不匹配")
                expected_inputs[d] = str(rec["input_sha256"])
                day_receipts[d] = rec
                imported_days_set.add(d)
            elif part.sealed:
                continue
            else:
                cached = part.existing_by_day.get(d)
                if cached is None or part.data_key(d) not in part.seen:
                    raise FileNotFoundError(f"互补合并缺失交易日（S3 与导入目录均无）: {stage_name} {d}")
                if cached.get("market") != "XSHE" or cached.get("date") != d or cached.get("identity") != stage_ident:
                    raise RuntimeError(f"S3 互补分片元数据不匹配: {stage_name} {d}")
                if part.verify_existing_day(d, str(cached["input_sha256"])) is None:
                    raise RuntimeError(f"S3 互补分片校验失败: {stage_name} {d}")
                expected_inputs[d] = str(cached["input_sha256"])
                day_receipts[d] = cached

        purged = 0 if part.sealed else part.purge_unsealed_mismatched(expected_inputs)
        ingested = 0
        reused = 0
        if part.sealed:
            reused = len(days)
        else:
            if len(day_receipts) != len(days):
                raise RuntimeError(f"{stage_name} 合并后覆盖天数不全: {len(day_receipts)} != {len(days)}")
            for d in days:
                if d not in imported_days_set:
                    reused += 1
                    continue
                if part.verify_existing_day(d, expected_inputs[d]) is not None:
                    reused += 1
                    continue
                pq_rel = f"{stage_dir}/{d}.parquet"
                if pq_rel not in manifest_files:
                    raise FileNotFoundError(f"TRANSFER_MANIFEST 缺失 {pq_rel}")
                pq_bytes = (import_dir / pq_rel).read_bytes()
                pq_sha = _sha256(pq_bytes)
                rec = day_receipts[d]
                if pq_sha != manifest_files[pq_rel]["sha256"] or pq_sha != rec.get("parquet_sha256"):
                    raise RuntimeError(f"{pq_rel} SHA-256 与清单或日回执不符")
                if len(pq_bytes) != int(rec["parquet_bytes"]):
                    raise RuntimeError(f"{pq_rel} 字节长度与日回执不符")

                tbl = read_sealed_parquet_bytes(cat, pq_bytes, day=d, source_label=f"ingest_{stage_dir}_{d}")
                md = {mk.decode("utf-8"): mv.decode("utf-8") for mk, mv in (tbl.schema.metadata or {}).items()}
                if (
                    md.get("t0fp_date") != d
                    or md.get("t0fp_market") != "XSHE"
                    or md.get("t0fp_identity") != stage_ident
                    or md.get("t0fp_storage_codec") != "lossless_f32_zstd3"
                ):
                    raise RuntimeError(f"{pq_rel} Parquet 元数据校验失败")
                dec_ns = tbl["decision_at_ns"].to_numpy(zero_copy_only=False)
                if len(dec_ns) > 0:
                    if int(dec_ns.max()) > PM_WAKE_MAX_V4_NS:
                        raise RuntimeError(f"{pq_rel} decision_at_ns 越过 14:55:00")
                    code_idx = (
                        tbl["code"].combine_chunks().dictionary_encode().indices
                        .to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
                    )
                    if count_duplicate_decision_code_rows(dec_ns, code_idx) != 0:
                        raise RuntimeError(f"{pq_rel} 存在重复 (code, decision_at_ns)")
                if stage_name == "XSHE_SNAP_V4":
                    if md.get("t0fp_panel_schema") != "snap_v4_448b" or tbl.num_columns != 112:
                        raise RuntimeError(f"{pq_rel} Snap v4 schema/列数校验失败")
                    if len(dec_ns) > 0:
                        max_av = tbl["max_feature_available_at_ns"].to_numpy(zero_copy_only=False)
                        if np.any(max_av > dec_ns):
                            raise RuntimeError(f"{pq_rel} 违反 Snap v4 因果律")
                else:
                    if md.get("t0fp_l2_schema") != "l2_v3_48b":
                        raise RuntimeError(f"{pq_rel} L2 v3 schema 校验失败")
                    for col in L2_V3_REQUIRED_COLS:
                        if col not in tbl.column_names:
                            raise RuntimeError(f"{pq_rel} 缺失 L2 v3 列: {col}")
                    if len(dec_ns) > 0:
                        vm = tbl["valid_mask"].to_numpy(zero_copy_only=False) > 0
                        max_l2 = tbl["max_l2_available_at_ns"].to_numpy(zero_copy_only=False)
                        if np.any(vm) and np.any(max_l2[vm] > dec_ns[vm]):
                            raise RuntimeError(f"{pq_rel} 违反 L2 v3 因果律")

                part.commit_day(d, pq_bytes, rec)
                ingested += 1

        seal_res = part.seal(
            work_dir=work_dir, git_revision=git_rev, repo_root=repo_root,
            report_path="PLAN/2026-12-22-dual-market-t0-first-principles-roadmap.md",
            consumer="t0-fp-wave4-20261224",
        )
        all_day_metrics = [
            day_receipts[d] for d in days
            if d in day_receipts and day_receipts[d].get("diagnostics")
        ]
        if stage_name == "XSHE_L2_V3":
            merged_diag = _aggregate_l2_v3(all_day_metrics) if all_day_metrics else src_ledger.get("diagnostics_summary", {})
        else:
            merged_diag = _aggregate_snap_v4(all_day_metrics) if all_day_metrics else src_ledger.get("diagnostics_summary", {})
        out_doc = dict(src_ledger)
        out_doc.update({
            "storage_mode": "s3_sealed_from_wangly_import",
            "date_count": len(days),
            "sliced": False,
            "date_start": days[0],
            "date_end": days[-1],
            "ingested_days": ingested,
            "reused_days": reused,
            "purged_unsealed_days": purged,
            "total_bytes": seal_res["total_bytes"],
            "object_count": seal_res["object_count"],
            "ledger_sha256": seal_res["ledger_sha256"],
            "keys_sha256": seal_res["keys_sha256"],
            "diagnostics_summary": merged_diag,
        })
        assert_zero_security_codes(out_doc)
        _atomic_write_bytes(export_dir / f"{stage_dir}_ledger.json", _encode_json(out_doc) + b"\n")
        sealed_ledgers[stage_name] = out_doc

    if not skip_system_checks:
        prior_after = verify_all_four_prior_sealed_prefixes_immutable(store)
        cap_after = check_track_b_capacity(store, 0)
        mem_end = check_cgroup_zero_swap()
    else:
        prior_after = {"skipped_for_test": True}
        cap_after = {}
        mem_end = {}

    receipt = {
        "schema": "t0fp.wave4.ingest_imported_xshe_receipt.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "import_dir": str(import_dir),
        "transfer_manifest_sha256": manifest_sha,
        "producer": manifest.get("producer"),
        "stages_sealed": list(stages_tuple),
        "wall_s": time.monotonic() - t0,
        "new_prefixes": {
            k: {
                "prefix": d["prefix"],
                "object_count": d["object_count"],
                "total_bytes": d["total_bytes"],
                "ledger_sha256": d["ledger_sha256"],
                "keys_sha256": d["keys_sha256"],
                "ingested_days": d["ingested_days"],
                "reused_days": d["reused_days"],
                "purged_unsealed_days": d["purged_unsealed_days"],
            }
            for k, d in sealed_ledgers.items()
        },
        "prior_sealed_prefixes_before": prior_before,
        "prior_sealed_prefixes_after": prior_after,
        "capacity_before": cap_before,
        "capacity_after": cap_after,
        "memory": mem_end,
    }
    assert_zero_security_codes(receipt)
    _atomic_write_bytes(export_dir / "ingest_imported_xshe_receipt.json", _encode_json(receipt) + b"\n")
    _write_sha256sums(export_dir)
    return receipt


def verify_all_sealed_route1(*, etf_cache_dir: Path) -> dict[str, Any]:
    """Read-only post-seal verification of 4 new prefixes, 4 prior prefixes, 2024-09-27, thin-book samples, and quota."""
    from storage_lifecycle_cli import KEYS, LEDGER, validate_ledger

    store = PayloadNativeS3("wenjie")
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    prior = verify_all_four_prior_sealed_prefixes_immutable(store)
    cap = check_track_b_capacity(store, 0)

    new_checks: dict[str, Any] = {}
    for name, pfx, sample_day in (
        ("XSHG_SNAP_V4", XSHG_SNAP_V4_S3_PREFIX, "2024-06-24"),
        ("XSHE_SNAP_V4", XSHE_SNAP_V4_S3_PREFIX, "2024-06-24"),
        ("XSHG_L2_V3", XSHG_L2_V3_S3_PREFIX, XSHG_OUTAGE_DAY),
        ("XSHE_L2_V3", XSHE_L2_V3_S3_PREFIX, "2024-06-24"),
    ):
        l_raw = store.get(pfx + LEDGER)
        k_raw = store.get(pfx + KEYS)
        if l_raw is None or k_raw is None:
            raise RuntimeError(f"新封存前缀 {name} 缺失 _ledger.json 或 _keys.jsonl.gz")
        ld = validate_ledger(json.loads(l_raw), "wenjie", pfx)
        if int(ld["objects"]) != PANEL_DAYS:
            raise RuntimeError(f"{name} 对象数异常: {ld['objects']} != {PANEL_DAYS}")
        if _sha256(k_raw) != ld["keys_sha256"]:
            raise RuntimeError(f"{name} keys_sha256 与账本不符")
        s_blob = store.get(f"{pfx}{sample_day}.parquet")
        if s_blob is None:
            raise RuntimeError(f"{name} 缺失抽检日 {sample_day}")
        tbl = read_sealed_parquet_bytes(cat, s_blob, day=sample_day, source_label=f"{name}_{sample_day}")
        entry: dict[str, Any] = {
            "prefix": pfx,
            "objects": int(ld["objects"]),
            "total_bytes": int(ld["bytes"]),
            "ledger_sha256": _sha256(l_raw),
            "keys_sha256": _sha256(k_raw),
            "sample_day": sample_day,
            "sample_rows": int(tbl.num_rows),
            "sample_cols": int(tbl.num_columns),
        }
        if "SNAP" in name:
            entry["sample_audit"] = compute_snap_v4_table_audit(tbl)
        else:
            entry["sample_audit"] = compute_l2_v3_table_audit(tbl, sample_day, name[:4])
        new_checks[name] = entry

    out = {
        "schema": "t0fp.wave4.route1_verify_all.v1",
        "prior_four_prefixes": prior,
        "new_four_prefixes": new_checks,
        "capacity": cap,
        "etf_cache_files": len(list(etf_cache_dir.glob("*.npz"))) if etf_cache_dir.is_dir() else 0,
        "all_verified": True,
    }
    assert_zero_security_codes(out)
    return out


def _cli_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("pilot-all", "full-all", "verify-all", "ingest-imported-xshe"))
    parser.add_argument("--bin-dir", type=Path, required=False)
    parser.add_argument("--work-dir", type=Path, required=False)
    parser.add_argument("--etf-cache-dir", type=Path, default=Path("/tmp/wenjie-t0fp-w4-p1-data/etf_cache"))
    parser.add_argument("--stages", type=str, default=None)
    parser.add_argument("--local-output-root", type=Path, default=None)
    parser.add_argument("--local-snap-root", type=Path, default=None)
    parser.add_argument("--date-start", type=str, default=None)
    parser.add_argument("--date-end", type=str, default=None)
    parser.add_argument("--s3-bucket", choices=("auto", "wenjie", "wangly"), default="auto")
    parser.add_argument("--import-dir", type=Path, default=DEFAULT_WANGLY_IMPORT_DIR)
    args = parser.parse_args(argv)

    if args.command == "verify-all":
        res = verify_all_sealed_route1(etf_cache_dir=args.etf_cache_dir)
        print(json.dumps(res, ensure_ascii=False, sort_keys=True), flush=True)
        return 0

    if args.command == "ingest-imported-xshe":
        if args.work_dir is None:
            raise ValueError("ingest-imported-xshe 需要 --work-dir")
        out = ingest_imported_xshe(
            import_dir=args.import_dir,
            work_dir=args.work_dir,
            stages=(args.stages if args.stages is not None else ("XSHE_SNAP_V4", "XSHE_L2_V3")),
        )
        print(json.dumps({"command": args.command, "status": "ok", "schema": out.get("schema")}, ensure_ascii=False), flush=True)
        return 0

    if args.bin_dir is None or args.work_dir is None:
        raise ValueError(f"{args.command} 需要 --bin-dir 与 --work-dir")
    repo_root = Path(__file__).resolve().parents[2]
    git_rev = subprocess.check_output(["git", "-C", str(repo_root), "rev-parse", "HEAD"], text=True).strip()

    if args.command == "pilot-all":
        out = run_route1_pilot(
            bin_dir=args.bin_dir, work_dir=args.work_dir, etf_cache_dir=args.etf_cache_dir, git_revision=git_rev
        )
    else:
        out = run_route1_full(
            bin_dir=args.bin_dir,
            work_dir=args.work_dir,
            etf_cache_dir=args.etf_cache_dir,
            git_revision=git_rev,
            stages=args.stages,
            local_output_root=args.local_output_root,
            local_snap_root=args.local_snap_root,
            date_start=args.date_start,
            date_end=args.date_end,
            s3_bucket=args.s3_bucket,
        )
    print(json.dumps({"command": args.command, "status": "ok", "schema": out.get("schema")}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
