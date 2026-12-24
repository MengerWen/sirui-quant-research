"""Wave 4 Route A P1-A: Dual-market (XSHG + XSHE) Snap v3 (416B) pilot speed gate and 425-day sealed S3 L1 runner."""
from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from typing import Any, Sequence

import numpy as np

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
from .panel_v2_schema import PM_AUCTION_NS
from .panel_v3_schema import (
    PANEL_V3_APPENDED_DEPTH_COLS,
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
XSHG_SNAP_V3_MAX_BYTES = 7_000_000_000
XSHE_SNAP_V3_MAX_BYTES = 8_000_000_000
XSHG_SNAP_V3_SPEED_GATE_S = 7200.0
XSHE_SNAP_V3_SPEED_GATE_S = 8400.0
DEFENSIVE_ROW_DELTA_MAX_PCT = 5.0
S3_FLAT_LEAF_LAYOUT_NOTE = (
    "Flat leaf keys {prefix}YYYY-MM-DD.parquet + _keys.jsonl.gz + _ledger.json "
    "(mandated by scripts/storage_lifecycle_cli.py::key_rows '/' prohibition and verify_membership no-children invariant)."
)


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
) -> tuple[bytes, dict[str, Any]]:
    """Invoke C++20 collect_fullday_snapshot_panel --v3 with lossless Zstd3 roundtrip & contract assertions."""
    mkt = market.upper()
    if mkt not in ("XSHG", "XSHE"):
        raise ValueError(f"未知市场: {market!r}")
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
        stdout_raw = subprocess.check_output(cmd, input=request_bytes, env=env)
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
            "t0fp_binary_sha256": receipt["binary_sha256"],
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
        "reference_etf_count": int(receipt["reference_etf_count"]),
        "etf_ref_rows_loaded": int(receipt["etf_ref_rows_loaded"]),
        "reference_etf_rows_in_panel": 0,
        "panel_rows": int(receipt["panel_rows"]),
        "non_defensive_rows": non_def_rows,
        "defensive_only_rows": def_only_rows,
        "defensive_only_row_delta_pct": float(def_delta_pct),
        "duplicate_decision_code_rows": 0,
        "parquet_bytes": len(parquet_bytes),
        "parquet_sha256": parquet_sha,
        "binary_sha256": receipt["binary_sha256"],
        "input_sha256": input_sha,
        "max_roundtrip_abs_diff": 0.0,
        "native_s": native_s,
        "wall_s": time.monotonic() - t0,
        "diagnostics": diag,
        "etf_telemetry": receipt["etf_telemetry"],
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


def _science_identity(bin_dir: Path, market: str) -> tuple[str, str, str]:
    exe_sha = _sha256((bin_dir / "collect_fullday_snapshot_panel").read_bytes())
    prep_sha = _sha256((bin_dir / "doris_prepared_mysql").read_bytes())
    boards = ["60", "688"] if market == "XSHG" else ["00", "300"]
    ident = _sha256(_encode_json({
        "protocol": f"t0fp-wave4-{market.lower()}-snap-v3-416b-defensive3s-etf21",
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
) -> dict[str, Any]:
    ident, exe_sha, prep_sha = _science_identity(bin_dir, market)
    tmp_bin_dir = work_dir / f"tmp_{market.lower()}_bins"
    tmp_bin_dir.mkdir(parents=True, exist_ok=True)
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
            ): d
            for d in PROBES
        }
        for fut, d in futs.items():
            pilot_res[d] = fut.result()
    batch_wall_s = time.monotonic() - t0_batch

    # 48-stock prepared_mysql vs text mysql parity verification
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
        bin_dir, d0, market, sub_req, sub_codes, tmp_bin_dir, prepared=True, identity_hash=ident
    )
    _, m_text = invoke_cpp_snap_v3(
        bin_dir, d0, market, sub_req, sub_codes, tmp_bin_dir, prepared=False, identity_hash=ident
    )
    parity_ok = m_prep["binary_sha256"] == m_text["binary_sha256"]
    if not parity_ok:
        raise RuntimeError(f"{market} Snap v3 prepared_mysql 与 text mysql 48 股子集二进制不一致")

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
    def_delta_ok = def_delta_pct < DEFENSIVE_ROW_DELTA_MAX_PCT
    max_day_def_pct = max(float(m["defensive_only_row_delta_pct"]) for m in ordered)

    if not part.sealed and speed_gate["passed"] and def_delta_ok:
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
        "speed_gate": speed_gate,
        "defensive_only_row_delta_pct": def_delta_pct,
        "max_day_defensive_only_row_delta_pct": max_day_def_pct,
        "defensive_delta_lt_5pct": def_delta_ok,
        "duplicate_decision_code_rows": 0,
        "max_roundtrip_abs_diff": 0.0,
        "diagnostics_summary": diag_agg,
        "probe_days": ordered,
        "passed": bool(speed_gate["passed"] and def_delta_ok and parity_ok),
    }
    assert_zero_security_codes(market_doc)
    return market_doc


def run_dual_snap_v3_pilot(
    *,
    bin_dir: Path,
    work_dir: Path,
    git_revision: str,
) -> dict[str, Any]:
    """Sequential XSHG then XSHE 3-day Snap v3 speed gate & defensive wakeup delta audit."""
    from snapshot.account_sql import account_sql_limit
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar

    check_cgroup_zero_swap()
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"启动前 account_sql_limit != 2: {account_sql_limit()}")

    store = PayloadNativeS3("wenjie")
    prior_before = verify_all_four_prior_sealed_prefixes_immutable(store)
    cap_before = check_track_b_capacity(store, XSHG_SNAP_V3_MAX_BYTES + XSHE_SNAP_V3_MAX_BYTES)
    days = calendar_check(load_calendar(store._ctrl))
    if len(days) != PANEL_DAYS or days[0] != "2024-01-02" or days[-1] != DEV_MAX_DATE:
        raise RuntimeError("425 开发日历校验失败")

    work_dir.mkdir(parents=True, exist_ok=True)
    export_dir = work_dir / "export"
    export_dir.mkdir(parents=True, exist_ok=True)

    # STRICTLY SEQUENTIAL: XSHG first, then XSHE (never compete for shared account_sql_limit=2).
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
        "schema": "t0fp.wave4.snap_v3_dual_pilot_admit_receipt.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_revision": git_revision,
        "account_sql_limit": account_sql_limit(),
        "day_lanes": FIXED_DAY_LANES,
        "sql_workers": FIXED_SQL_WORKERS,
        "threads_per_lane": FIXED_THREADS_PER_LANE,
        "probes": list(PROBES),
        "oof_days_touched": 0,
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
        raise RuntimeError(
            f"Snap v3 双市 3 日速度门未通过: XSHG(ok={xshg_doc['passed']}, def_pct={xshg_doc['defensive_only_row_delta_pct']:.2f}%), "
            f"XSHE(ok={xshe_doc['passed']}, def_pct={xshe_doc['defensive_only_row_delta_pct']:.2f}%)"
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
) -> dict[str, Any]:
    from snapshot.account_sql import account_sql_limit

    ident, exe_sha, prep_sha = _science_identity(bin_dir, market)
    tmp_bin_dir = work_dir / f"tmp_{market.lower()}_bins"
    tmp_bin_dir.mkdir(parents=True, exist_ok=True)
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
) -> dict[str, Any]:
    """Strictly sequential resumable 425-day XSHG and/or XSHE Snap v3 S3 L1 collection & sealing."""
    from snapshot.account_sql import account_sql_limit
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar

    check_cgroup_zero_swap()
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"启动前 account_sql_limit != 2: {account_sql_limit()}")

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
            )
        else:
            raise ValueError(f"未知市场: {mkt!r}")

    prior_after = verify_all_four_prior_sealed_prefixes_immutable(store)
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"Snap v3 全期结束后 account_sql_limit 漂移: {account_sql_limit()}")
    mem_end = check_cgroup_zero_swap()
    cap_after = check_track_b_capacity(store, 0)

    summary = {
        "schema": "t0fp.wave4.snap_v3_dual_full_summary.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "git_revision": git_revision,
        "markets": list(markets),
        "account_sql_limit": account_sql_limit(),
        "total_wall_s": time.monotonic() - t0,
        "s3_key_layout_note": S3_FLAT_LEAF_LAYOUT_NOTE,
        "market_ledgers": {
            mk: {
                "prefix": doc["prefix"],
                "object_count": doc["object_count"],
                "total_bytes": doc["total_bytes"],
                "ledger_sha256": doc["ledger_sha256"],
                "keys_sha256": doc["keys_sha256"],
                "defensive_only_row_delta_pct": doc["diagnostics_summary"].get("defensive_only_row_delta_pct"),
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

    if args.command == "pilot-dual":
        out = run_dual_snap_v3_pilot(bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=git_rev)
    elif args.command == "full-xshg":
        out = run_dual_snap_v3_full(bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=git_rev, markets=("XSHG",))
    elif args.command == "full-xshe":
        out = run_dual_snap_v3_full(bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=git_rev, markets=("XSHE",))
    else:
        out = run_dual_snap_v3_full(bin_dir=args.bin_dir, work_dir=args.work_dir, git_revision=git_rev, markets=("XSHG", "XSHE"))

    print(json.dumps({"command": args.command, "status": "ok", "schema": out.get("schema")}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
