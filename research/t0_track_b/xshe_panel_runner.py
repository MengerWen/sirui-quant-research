"""深市 XSHE (00 + 300) Phase 1 全天因果快照 PanelRow v2 与 Phase 2 逐笔流式特征速度门及 S3 L1 封存调度器。"""
from __future__ import annotations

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
from .panel_v2_schema import (
    PM_AUCTION_NS,
    assert_lossless_table_roundtrip,
    binary_to_cutoff_l2_table,
    binary_to_panel_v2_table,
    encode_lossless_zstd3_parquet,
    read_sealed_parquet_bytes,
)

# 沪市波次 1 已封存前缀（A2：严禁任何写/覆盖/删改，运行前后逐字节校验 SHA-256）
XSHG_SEALED_PREFIX = "outputs/sirui/trials/t0fp-wave1-snap-20261222/"
XSHG_EXPECTED_LEDGER_SHA256 = "714bf92718127583b8cadd08681bd6114ad0fe61c35c0075dc12c5f4e3c30cf7"
XSHG_EXPECTED_KEYS_SHA256 = "0b0a8e7621e560df88afb8f89528a757ab42e2289ebdc1bfbeb4cacb3efadae3"

# 深市全新独立 S3 L1 封存前缀与物理配额/速度门（A6 / A12）
XSHE_PANEL_S3_PREFIX = "outputs/sirui/trials/t0fp-trackb-xshe-snap-v2-20261223/"
XSHE_PANEL_EXPECTED_LEDGER_SHA256 = "a2d0824b36253cd0d122b7cf5a6637f4a71e46171e3d1fbc36131973d7b352f4"
XSHE_PANEL_EXPECTED_KEYS_SHA256 = "5a85816ad62875e1c31722aafc2bfec75dd94ab709352895b0aa2bbca5b9b7a7"
XSHE_PANEL_MAX_BYTES = 6_800_000_000
XSHE_PANEL_SPEED_GATE_S = 8400.0

XSHE_L2_S3_PREFIX = "outputs/sirui/trials/t0fp-trackb-xshe-l2-v2-20261223/"
XSHE_L2_EXPECTED_LEDGER_SHA256 = "822e33a32c541c973a58b160135d511e14c3ccf5fea9afb9faa293d97c41e23b"
XSHE_L2_EXPECTED_KEYS_SHA256 = "754c006a64f1faa0c422e684529749eb6a1922c29907d85f36f2b75952043409"
XSHE_L2_MAX_BYTES = 700_000_000
XSHE_COMBINED_MAX_BYTES = 7_500_000_000
XSHE_L2_SPEED_GATE_S = 3600.0
XSHE_L2_MAX_SQL_PER_DAY = 48

# 沪市波次 3 Phase 2（60 + 688 截点前 60s L2 五维特征）全新独立 S3 L1 封存前缀与 L1 签名缓存源
XSHG_L2_S3_PREFIX = "outputs/sirui/trials/t0fp-wave3-xshg-l2-v2-20261223/"
XSHG_L2_MAX_BYTES = 700_000_000
XSHG_L2_SPEED_GATE_S = 3600.0
XSHG_L2_MAX_SQL_PER_DAY = 48
XSHG_L1_REF_PREFIX = "outputs/sirui/algobench/anchors/raw/reference/XSHG/v1/"
XSHG_L1_REF_MANIFEST_SHA256 = "a0e36df4a67fd4672227b0c3ab98b7bfb81f63f083126359ab00563297fd3ce5"

PRIOR_SEALED_PREFIX_HASHES: dict[str, tuple[str, str, str]] = {
    "xshg_snap_v1": (XSHG_SEALED_PREFIX, XSHG_EXPECTED_LEDGER_SHA256, XSHG_EXPECTED_KEYS_SHA256),
    "xshe_snap_v2": (XSHE_PANEL_S3_PREFIX, XSHE_PANEL_EXPECTED_LEDGER_SHA256, XSHE_PANEL_EXPECTED_KEYS_SHA256),
    "xshe_l2_v2": (XSHE_L2_S3_PREFIX, XSHE_L2_EXPECTED_LEDGER_SHA256, XSHE_L2_EXPECTED_KEYS_SHA256),
}

TEXT_PARITY_MAX_STOCKS = 48

# 严选深市挂牌 159xxx 核心流动性 ETF（实测覆盖 2024-01-02..2025-09-30 全部 425 日且 real_recv_ratio==1）
# 全部严格标记 is_reference_etf=True，仅送入 C++ EtfRefContext，严禁进入个股候选面板行（A4）
XSHE_REFERENCE_ETFS: tuple[dict[str, Any], ...] = (
    {"code": "159611", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 电力
    {"code": "159638", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 高端装备/军工
    {"code": "159732", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 消费电子
    {"code": "159755", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 电池/汽车链
    {"code": "159819", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 人工智能/通信
    {"code": "159841", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 证券
    {"code": "159845", "is_reference_etf": True, "broad_main": True, "broad_chinext": False},   # 中证1000
    {"code": "159857", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 光伏/电力设备
    {"code": "159865", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 养殖/农林牧渔
    {"code": "159869", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 游戏/传媒
    {"code": "159887", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 银行
    {"code": "159901", "is_reference_etf": True, "broad_main": True, "broad_chinext": False},   # 深证100
    {"code": "159915", "is_reference_etf": True, "broad_main": False, "broad_chinext": True},   # 创业板指
    {"code": "159919", "is_reference_etf": True, "broad_main": True, "broad_chinext": False},   # 沪深300
    {"code": "159922", "is_reference_etf": True, "broad_main": True, "broad_chinext": False},   # 中证500
    {"code": "159928", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 消费/食品饮料
    {"code": "159949", "is_reference_etf": True, "broad_main": False, "broad_chinext": True},   # 创业板50
    {"code": "159992", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 创新药/医药生物
    {"code": "159995", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 芯片/电子
    {"code": "159996", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 家电
    {"code": "159998", "is_reference_etf": True, "broad_main": False, "broad_chinext": False},  # 计算机
)

INDUSTRY_TO_SECTOR_ETF_159: dict[str, str] = {
    "电子": "159995",
    "通信": "159819",
    "计算机": "159998",
    "传媒": "159869",
    "医药生物": "159992",
    "电力设备": "159857",
    "公用事业": "159611",
    "农林牧渔": "159865",
    "非银金融": "159841",
    "银行": "159887",
    "食品饮料": "159928",
    "家用电器": "159996",
    "国防军工": "159638",
    "汽车": "159755",
}


def _sha256(data: bytes) -> str:
    return sha256(data).hexdigest()


def _encode_json(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")


def verify_all_prior_sealed_prefixes_immutable(store: PayloadNativeS3) -> dict[str, Any]:
    """硬断言：核验既有全部 3 个已封存 S3 前缀的 _ledger.json 与 _keys.jsonl.gz 字节级零变化。"""
    results: dict[str, Any] = {"all_verified_unchanged": True}
    for name, (prefix, exp_ledger_sha, exp_keys_sha) in PRIOR_SEALED_PREFIX_HASHES.items():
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


def _fmt_opt_price(raw_val: Any) -> str | None:
    if raw_val is None:
        return None
    text = str(raw_val).strip()
    if text in ("", "None", "nan", "NaN", "NULL", "\\N"):
        return None
    fv = float(text)
    if not np.isfinite(fv) or fv <= 0.0:
        return None
    return f"{fv:.6f}"


def _parse_bool_flag(raw_val: Any) -> bool:
    if isinstance(raw_val, bool):
        return raw_val
    return str(raw_val).strip().lower() in ("1", "true")


def preload_xshg_l1_from_s3(
    store: PayloadNativeS3,
    days: Sequence[str],
    *,
    min_stocks_per_day: int = 2000,
) -> dict[str, list[dict[str, Any]]]:
    """零 SQL 从 wenjie 本地 S3 预载沪市 XSHG (60* + 688*) L1 证券池（全经 DevSealedCatalog）。

    以签名缓存 XSHG/v1 (daily_bar + st_status) 驱动股票池（与波次 1 1:1 对齐），
    并与 barra-pit daily_ref 交叉核对停牌状态及缺省涨跌停；显式剔除 689* CDR、ETF 与深市代码。
    """
    wanted_days = sorted({str(d) for d in days})
    for d in wanted_days:
        if d > DEV_MAX_DATE:
            raise ValueError(f"沪市 L1 预载日期越界: {d} > {DEV_MAX_DATE}")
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
            raise ValueError(f"沪市 L1 预载月份越界: {ym}")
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
            columns=["date", "code", "market", "limit_up", "limit_down", "is_suspended"],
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
            key_dc = (ds, cs)
            if key_dc in st_map:
                raise RuntimeError(f"XSHG/v1 st_status 重复证券记录: {ds}")
            st_map[key_dc] = _parse_bool_flag(st_v)

        ref_map: dict[tuple[str, str], tuple[str | None, str | None, bool]] = {}
        for d_v, c_v, mk_v, lu_v, ld_v, susp_v in zip(
            t_ref["date"], t_ref["code"], t_ref["market"],
            t_ref["limit_up"], t_ref["limit_down"], t_ref["is_suspended"],
        ):
            ds = str(d_v)[:10]
            if ds not in wanted_set or str(mk_v) != "XSHG":
                continue
            cs = str(c_v)[:6]
            if len(cs) != 6 or not (cs.isdigit() and (cs.startswith("60") or cs.startswith("688"))):
                continue
            ref_map[(ds, cs)] = (_fmt_opt_price(lu_v), _fmt_opt_price(ld_v), _parse_bool_flag(susp_v))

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
            day_map = day_buckets.setdefault(ds, {})
            if cs in day_map:
                raise RuntimeError(f"XSHG/v1 daily_bar 重复证券记录: {ds}")
            if (ds, cs) not in st_map:
                raise RuntimeError(f"XSHG/v1 缺失对应 ST 状态记录: {ds}")
            tr_i = 0 if tr_v is None or (isinstance(tr_v, float) and np.isnan(tr_v)) else max(0, int(tr_v))
            ref_lu, ref_ld, ref_susp = ref_map.get((ds, cs), (None, None, False))
            up_s = _fmt_opt_price(lu_v) or ref_lu or "NULL"
            dn_s = _fmt_opt_price(ld_v) or ref_ld or "NULL"
            halted = bool(ref_susp) or (tr_i == 0)
            day_map[cs] = {
                "code": cs,
                "trades": int(tr_i),
                "halted": halted,
                "up": up_s,
                "down": dn_s,
                "st": bool(st_map[(ds, cs)]),
            }

        for ds, stock_dict in day_buckets.items():
            rows = [stock_dict[c] for c in sorted(stock_dict)]
            if len(rows) < min_stocks_per_day:
                raise RuntimeError(f"{ds} 沪市 XSHG L1 证券池数量异常偏低: {len(rows)} < {min_stocks_per_day}")
            by_day[ds] = rows

    missing = [d for d in wanted_days if d not in by_day]
    if missing:
        raise RuntimeError(f"沪市 S3 L1 缓存缺失交易日: {missing[:5]} (共 {len(missing)} 天)")
    return by_day


def select_xshg_parity_subset(
    l1_rows: list[dict[str, Any]],
    max_stocks: int = TEXT_PARITY_MAX_STOCKS,
) -> list[dict[str, Any]]:
    """选取覆盖沪市主板 60* 与科创板 688* 的均衡代码升序子集用于 prepared vs text 一致性校验。"""
    if max_stocks <= 0:
        raise ValueError("max_stocks 必须为正整数")
    rows_60 = sorted((r for r in l1_rows if r["code"].startswith("60")), key=lambda r: r["code"])
    rows_688 = sorted((r for r in l1_rows if r["code"].startswith("688")), key=lambda r: r["code"])
    take_60 = min(len(rows_60), max_stocks // 2)
    take_688 = min(len(rows_688), max_stocks - take_60)
    rem = max_stocks - take_60 - take_688
    if rem > 0:
        extra_60 = min(len(rows_60) - take_60, rem)
        take_60 += extra_60
        rem -= extra_60
    if rem > 0:
        extra_688 = min(len(rows_688) - take_688, rem)
        take_688 += extra_688
    picked = rows_60[:take_60] + rows_688[:take_688]
    picked.sort(key=lambda r: r["code"])
    return picked


def build_xshg_cutoff_l2_day_request(
    day: str,
    l1_rows: list[dict[str, Any]],
    *,
    max_stocks: int | None = None,
) -> tuple[bytes, list[str]]:
    """构造沪市 XSHG (60* + 688*) Phase 2 cutoff_l2 单日请求 JSON（不含 reference_etfs）。"""
    rows = select_xshg_parity_subset(l1_rows, max_stocks) if max_stocks is not None else sorted(l1_rows, key=lambda r: r["code"])
    if not rows:
        raise ValueError(f"{day} 沪市 cutoff_l2 证券池为空")
    codes_sorted: list[str] = []
    for r in rows:
        c = str(r["code"])
        if len(c) != 6 or not (c.isdigit() and (c.startswith("60") or c.startswith("688"))):
            raise ValueError(f"{day} 检测到非沪市 60/688 证券代码")
        if codes_sorted and codes_sorted[-1] >= c:
            raise ValueError(f"{day} 沪市证券代码未严格升序或存在重复")
        codes_sorted.append(c)
    payload: dict[str, Any] = {"date": day, "stocks": rows}
    return _encode_json(payload), codes_sorted


def probe_xshg_doris_ord_type_coverage(probe_days: Sequence[str]) -> dict[str, Any]:
    """在共享 SQL 工位 (account_sql_limit==2) 下抽检沪市 60/688 在 l2.`order` 的 ord_type 限价单覆盖率。"""
    from snapshot.account_sql import query_slot
    from snapshot.io import wait_for_doris_window

    login_path = os.environ.get("SIRUI_DB_LOGIN_PATH", "l2")
    by_board: dict[str, dict[str, Any]] = {}
    tot_orders = 0
    tot_ot: dict[str, int] = {}
    tot_px0 = 0
    tot_rnull = 0
    per_day: dict[str, dict[str, Any]] = {}

    def _run_narrow_sql(sql: str) -> list[str]:
        with query_slot():
            wait_for_doris_window()
            out = subprocess.check_output(
                ["mysql", f"--login-path={login_path}", "--batch", "--raw", "--quick", "--skip-column-names", "l2", "-e", sql],
                timeout=60,
                stderr=subprocess.DEVNULL,
            )
        return out.decode("utf-8", errors="replace").splitlines()

    board_windows = (("XSHG_60", "600000", "600050"), ("XSHG_688", "688001", "688050"))
    for day in probe_days:
        if day > DEV_MAX_DATE:
            raise ValueError(f"ord_type 探针日期越界: {day}")
        day_rec: dict[str, Any] = {}
        for board_key, lo, hi in board_windows:
            sql = (
                "SELECT ord_type, price, received_time FROM `order` "
                f"WHERE date = '{day}' AND code >= '{lo}' AND code <= '{hi}' "
                f"AND data_time >= '{day} 09:33:45' AND data_time < '{day} 09:35:00';"
            )
            lines = _run_narrow_sql(sql)
            ot_counts: dict[str, int] = {}
            px0_cnt = 0
            rnull_cnt = 0
            for ln in lines:
                ot_raw, px_raw, rt_raw = ln.split("\t")
                ot = "NULL" if ot_raw in ("\\N", "NULL", "") else ot_raw
                ot_counts[ot] = ot_counts.get(ot, 0) + 1
                tot_ot[ot] = tot_ot.get(ot, 0) + 1
                if px_raw in ("\\N", "NULL", "") or float(px_raw) <= 0.0:
                    px0_cnt += 1
                if rt_raw in ("\\N", "NULL", ""):
                    rnull_cnt += 1
            n_rows = len(lines)
            tot_orders += n_rows
            tot_px0 += px0_cnt
            tot_rnull += rnull_cnt
            b_acc = by_board.setdefault(board_key, {"total_orders": 0, "ord_type_counts": {}, "price_le0_count": 0, "r_null_count": 0})
            b_acc["total_orders"] += n_rows
            b_acc["price_le0_count"] += px0_cnt
            b_acc["r_null_count"] += rnull_cnt
            for k, v in ot_counts.items():
                b_acc["ord_type_counts"][k] = b_acc["ord_type_counts"].get(k, 0) + v
            day_rec[board_key] = {
                "total_orders": n_rows,
                "ord_type_counts": ot_counts,
                "limit_L_count": ot_counts.get("L", 0),
                "limit_L_share": float(ot_counts.get("L", 0)) / n_rows if n_rows else 0.0,
                "marker_A_count": ot_counts.get("A", 0),
                "price_le0_count": px0_cnt,
                "r_null_count": rnull_cnt,
            }
        per_day[day] = day_rec

    for b_acc in by_board.values():
        n_b = b_acc["total_orders"]
        l_b = b_acc["ord_type_counts"].get("L", 0)
        b_acc["limit_L_count"] = l_b
        b_acc["limit_L_share"] = float(l_b) / n_b if n_b else 0.0
        b_acc["marker_A_count"] = b_acc["ord_type_counts"].get("A", 0)

    limit_l_tot = tot_ot.get("L", 0)
    marker_a_tot = tot_ot.get("A", 0)
    result = {
        "schema": "t0fp.wave3.xshg_ord_type_audit.v1",
        "probe_days": list(probe_days),
        "window_local_time": "09:33:45-09:35:00",
        "total_orders": tot_orders,
        "ord_type_counts": tot_ot,
        "limit_L_count": limit_l_tot,
        "limit_L_share": float(limit_l_tot) / tot_orders if tot_orders else 0.0,
        "marker_A_count": marker_a_tot,
        "has_A_marker": bool(marker_a_tot > 0),
        "price_le0_count": tot_px0,
        "r_null_count": tot_rnull,
        "by_board": by_board,
        "per_day": per_day,
    }
    assert_zero_security_codes(result)
    return result


def compute_phase2_funnel_summary(metrics_list: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """计算 Phase 2 cutoff_l2 的漏斗覆盖率汇总指标（valid_slot_rows / matched_limit_cancels / pure_limit）。"""
    agg = _aggregate_phase2_diagnostics(metrics_list)
    valid_slots = int(agg["valid_slot_rows"])
    empty_slots = int(agg["empty_slot_rows"])
    total_slots = valid_slots + empty_slots
    raw_orders = int(agg["raw_orders"])
    non_limit_stripped = int(agg["non_limit_orders_stripped"])
    raw_cancels = int(agg["raw_cancels"])
    matched_limit_cancels = int(agg["matched_limit_cancels"])
    per_day_valid_rates: dict[str, float] = {}
    for m in metrics_list:
        d = m.get("diagnostics", {})
        vs = int(d.get("valid_slot_rows", 0))
        es = int(d.get("empty_slot_rows", 0))
        ts = vs + es
        if m.get("date"):
            per_day_valid_rates[str(m["date"])] = float(vs) / ts if ts else 0.0

    summary = {
        "days_counted": len(metrics_list),
        "valid_slot_rows": valid_slots,
        "empty_slot_rows": empty_slots,
        "total_slot_rows": total_slots,
        "valid_slot_rate": float(valid_slots) / total_slots if total_slots else 0.0,
        "raw_orders": raw_orders,
        "non_limit_orders_stripped": non_limit_stripped,
        "pure_limit_order_ratio": float(max(0, raw_orders - non_limit_stripped)) / raw_orders if raw_orders else 0.0,
        "raw_cancels": raw_cancels,
        "matched_limit_cancels": matched_limit_cancels,
        "matched_limit_cancel_rate": float(matched_limit_cancels) / raw_cancels if raw_cancels else 0.0,
        "fak_or_market_cancels_stripped": int(agg["fak_or_market_cancels_stripped"]),
        "lt1s_limit_spoof_cancels": int(agg["lt1s_limit_spoof_cancels"]),
        "matched_gt10s_cancels": int(agg["matched_gt10s_cancels"]),
        "prewindow_gt15s_cancels": int(agg["prewindow_gt15s_cancels"]),
        "raw_trades": int(agg["raw_trades"]),
        "active_sweeps_count": int(agg["active_sweeps_count"]),
        "r_null_or_other_dropped": int(agg["r_null_or_other_dropped"]),
        "r_late_dropped": int(agg["r_late_dropped"]),
        "per_day_valid_slot_rates": per_day_valid_rates,
    }
    assert_zero_security_codes(summary)
    return summary


def assert_xshg_phase2_non_degenerate(
    funnel: dict[str, Any],
    ord_type_audit: dict[str, Any] | None = None,
) -> None:
    """Fail-closed 断言沪市 Phase 2 cutoff_l2 漏斗非退化且无未兼容的 'A' 标记。"""
    if ord_type_audit is not None:
        if ord_type_audit.get("has_A_marker"):
            raise RuntimeError(f"沪市 Doris l2.order 检测到 'A' 标记 ({ord_type_audit.get('marker_A_count')})，须先兼容处理")
        if int(ord_type_audit.get("total_orders", 0)) <= 0:
            raise RuntimeError("沪市 ord_type 探针返回 0 行")
        if float(ord_type_audit.get("limit_L_share", 0.0)) < 0.95:
            raise RuntimeError(f"沪市 ord_type='L' 占比过低: {ord_type_audit.get('limit_L_share')}")
    if int(funnel.get("valid_slot_rows", 0)) <= 0:
        raise RuntimeError("沪市 Phase 2 valid_slot_rows == 0（退化）")
    per_day = funnel.get("per_day_valid_slot_rates", {})
    for normal_day in ("2024-06-03", "2024-08-15"):
        if normal_day in per_day and float(per_day[normal_day]) < 0.90:
            raise RuntimeError(f"沪市正常代表日 {normal_day} valid_slot_rate 过低: {per_day[normal_day]}")
    if int(funnel.get("matched_limit_cancels", 0)) <= 0 or float(funnel.get("matched_limit_cancel_rate", 0.0)) < 0.15:
        raise RuntimeError(
            f"沪市 matched_limit_cancels 退化: count={funnel.get('matched_limit_cancels')}, "
            f"rate={funnel.get('matched_limit_cancel_rate')}"
        )
    if float(funnel.get("pure_limit_order_ratio", 0.0)) < 0.95:
        raise RuntimeError(f"沪市 pure_limit_order_ratio 过低: {funnel.get('pure_limit_order_ratio')}")
    if int(funnel.get("r_null_or_other_dropped", -1)) != 0:
        raise RuntimeError(f"沪市检测到非零 r_null_or_other_dropped: {funnel.get('r_null_or_other_dropped')}")


def verify_xshg_sealed_prefix_immutable(store: PayloadNativeS3) -> dict[str, Any]:
    """A2 硬断言：核验原沪市封存前缀 outputs/sirui/trials/t0fp-wave1-snap-20261222/ 字节级零变化。"""
    ledger_raw = store.get(XSHG_SEALED_PREFIX + "_ledger.json")
    keys_raw = store.get(XSHG_SEALED_PREFIX + "_keys.jsonl.gz")
    if ledger_raw is None or keys_raw is None:
        raise RuntimeError("原沪市封存前缀缺失 _ledger.json 或 _keys.jsonl.gz")
    l_sha = _sha256(ledger_raw)
    k_sha = _sha256(keys_raw)
    if l_sha != XSHG_EXPECTED_LEDGER_SHA256:
        raise RuntimeError(f"原沪市封存 ledger_sha256 漂移: {l_sha} != {XSHG_EXPECTED_LEDGER_SHA256}")
    if k_sha != XSHG_EXPECTED_KEYS_SHA256:
        raise RuntimeError(f"原沪市封存 keys_sha256 漂移: {k_sha} != {XSHG_EXPECTED_KEYS_SHA256}")
    return {
        "xshg_sealed_prefix": XSHG_SEALED_PREFIX,
        "ledger_sha256": l_sha,
        "keys_sha256": k_sha,
        "verified_unchanged": True,
    }


def check_track_b_capacity(store: PayloadNativeS3, max_new_bytes: int) -> dict[str, int]:
    row = store.account()
    quota = int(row["details"]["quota"]["quota"])
    used = int(row["size"])
    lines = subprocess.run(["quota", "-w"], capture_output=True, text=True, check=True).stdout.splitlines()
    disk = next(s.split() for s in lines if s.lstrip().startswith("/dev/"))
    ext4_free = (int(disk[3]) - int(disk[1])) * 1024
    if ext4_free < (1536 << 20):
        raise RuntimeError(f"ext4 个人配额余量不足 1.5 GiB: {ext4_free}")
    if used + max_new_bytes >= int(quota * 0.70):
        raise RuntimeError(f"S3 写入预算逼近 70% 红线: used={used}, new={max_new_bytes}, quota={quota}")
    return {"ext4_free": ext4_free, "used": used, "quota": quota}


def _list_parquet_keys_recursive(store: PayloadNativeS3, prefix: str) -> list[str]:
    out: list[str] = []
    keys, children, _ = store.list_level(prefix)
    for k in keys:
        if k.endswith(".parquet"):
            out.append(k)
    for ch in children:
        out.extend(_list_parquet_keys_recursive(store, ch))
    return out


def preload_xshe_l1_from_s3(
    store: PayloadNativeS3,
    days: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    """零 SQL 预载深市 XSHE (00 + 30x) 425 日 L1 涨跌停、成交流量、停牌、ST 与 PIT 行业（全经 DevSealedCatalog）。"""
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
            if not (cs.startswith("00") or cs.startswith("300") or cs.startswith("301")):
                continue
            tr_i = 0 if tr_v is None or (isinstance(tr_v, float) and np.isnan(tr_v)) else int(tr_v)
            dp_map[(ds, cs)] = (max(0, tr_i), bool(susp_v))

        st_map: dict[tuple[str, str], bool] = {}
        for d_v, c_v, is_st_v in zip(t_st["date"], t_st["code"], t_st["is_st"]):
            ds = str(d_v)[:10]
            if ds not in wanted_set:
                continue
            cs = str(c_v)[:6]
            if not (cs.startswith("00") or cs.startswith("300") or cs.startswith("301")):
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
            if not (cs.startswith("00") or cs.startswith("300") or cs.startswith("301")) or len(cs) != 6 or not cs.isdigit():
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


def build_xshe_day_request(
    day: str,
    l1_rows: list[dict[str, Any]],
    *,
    include_reference_etfs: bool = True,
    max_stocks: int | None = None,
) -> tuple[bytes, list[str]]:
    rows = l1_rows[:max_stocks] if max_stocks is not None else l1_rows
    codes_sorted = [r["code"] for r in rows]
    payload: dict[str, Any] = {"date": day, "stocks": rows}
    if include_reference_etfs:
        payload["reference_etfs"] = list(XSHE_REFERENCE_ETFS)
    return _encode_json(payload), codes_sorted


class SealedDayPartition:
    """符合 storage_lifecycle_cli 规范的 S3 L1 叶分区封存管理器（仅存 {day}.parquet + _keys.jsonl.gz + _ledger.json）。"""

    def __init__(
        self,
        store: PayloadNativeS3,
        prefix: str,
        identity: str,
        days: list[str],
        receipt_cache_dir: Path,
        max_bytes: int,
        *,
        protected_prefixes: Sequence[str] = (XSHG_SEALED_PREFIX,),
    ) -> None:
        if prefix in set(protected_prefixes):
            raise RuntimeError(f"严禁写入或修改已封存 S3 前缀: {prefix}")
        self.store = store
        self.prefix = prefix
        self.identity = identity
        self.days = list(days)
        self.days_set = set(days)
        self.receipt_cache_dir = receipt_cache_dir
        self.receipt_cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_bytes = max_bytes
        self.sealed = False
        self.seen: dict[str, dict[str, Any]] = {}
        self.existing_by_day: dict[str, dict[str, Any]] = {}
        self.created_at = datetime.now(timezone.utc).isoformat()
        self._cat = DevSealedCatalog(max_date=DEV_MAX_DATE)

    def data_key(self, day: str) -> str:
        return f"{self.prefix}{day}.parquet"

    def local_receipt_path(self, day: str) -> Path:
        return self.receipt_cache_dir / f"{day}.json"

    def inspect(self) -> None:
        from storage_lifecycle_cli import KEYS, LEDGER

        keys, children, complete = self.store.list_level(self.prefix, limit=1000)
        allowed = {self.data_key(d) for d in self.days}
        sidecars = {self.prefix + KEYS, self.prefix + LEDGER}
        if not complete or children or not (set(keys) <= (allowed | sidecars)):
            raise RuntimeError(f"S3 分区 {self.prefix} 结构异常: complete={complete}, children={children}")
        self.sealed = any(k in sidecars for k in keys)
        for k in keys:
            h = self.store.head(k)
            if not h or int(h["bytes"]) <= 0:
                raise RuntimeError(f"S3 对象不可读或为空: {k}")
            self.seen[k] = h
        for d in self.days:
            rp = self.local_receipt_path(d)
            if rp.exists() and self.data_key(d) in self.seen:
                self.existing_by_day[d] = json.loads(rp.read_bytes())

    def total_bytes(self) -> int:
        return sum(int(v["bytes"]) for v in self.seen.values())

    def verify_existing_day(self, day: str, expected_input_sha: str) -> dict[str, Any] | None:
        dk = self.data_key(day)
        if dk not in self.seen:
            return None
        cached = self.existing_by_day.get(day)
        if (
            cached is not None
            and cached.get("identity") == self.identity
            and cached.get("input_sha256") == expected_input_sha
            and int(cached.get("parquet_bytes", -1)) == int(self.seen[dk]["bytes"])
        ):
            return cached
        blob = self.store.get(dk)
        if blob is None or len(blob) != int(self.seen[dk]["bytes"]):
            return None
        tbl = read_sealed_parquet_bytes(self._cat, blob, day=day, columns=["decision_at_ns"], source_label=dk)
        md = {mk.decode("utf-8"): mv.decode("utf-8") for mk, mv in (tbl.schema.metadata or {}).items()}
        if (
            md.get("t0fp_date") != day
            or md.get("t0fp_identity") != self.identity
            or md.get("t0fp_input_sha256") != expected_input_sha
            or md.get("t0fp_storage_codec") != "lossless_f32_zstd3"
        ):
            return None
        rec = {
            "date": day,
            "identity": self.identity,
            "input_sha256": expected_input_sha,
            "parquet_bytes": len(blob),
            "parquet_sha256": _sha256(blob),
            "binary_sha256": md.get("t0fp_binary_sha256", ""),
            "diagnostics": {},
            "telemetry": [],
        }
        self.existing_by_day[day] = rec
        return rec

    def purge_unsealed_mismatched(self, expected_inputs: dict[str, str]) -> int:
        if self.sealed:
            return 0
        to_del: list[str] = []
        for k in list(self.seen):
            if not k.endswith(".parquet"):
                continue
            day = k.removeprefix(self.prefix).removesuffix(".parquet")
            exp_in = expected_inputs.get(day)
            if exp_in is not None and self.verify_existing_day(day, exp_in) is None:
                to_del.append(k)
        if to_del:
            for i in range(0, len(to_del), 500):
                self.store._ctrl.delete_objects(to_del[i : i + 500])
            for k in to_del:
                self.seen.pop(k, None)
                d = k.removeprefix(self.prefix).removesuffix(".parquet")
                self.existing_by_day.pop(d, None)
                self.local_receipt_path(d).unlink(missing_ok=True)
        return len(to_del)

    def commit_day(self, day: str, parquet_bytes: bytes, receipt_doc: dict[str, Any]) -> None:
        if self.sealed:
            raise RuntimeError("已封存前缀禁止追加写入")
        dk = self.data_key(day)
        if self.total_bytes() + len(parquet_bytes) + 4_000_000 > self.max_bytes:
            raise RuntimeError(f"累计字节超出配额上限 {self.max_bytes}")
        self.store.create(dk, parquet_bytes)
        head = self.store.head(dk)
        if not head or int(head["bytes"]) != len(parquet_bytes):
            raise RuntimeError(f"{day} S3 HEAD 校验失败")
        self.seen[dk] = head
        self.existing_by_day[day] = receipt_doc
        self.local_receipt_path(day).write_bytes(_encode_json(receipt_doc) + b"\n")

    def seal(
        self,
        work_dir: Path,
        git_revision: str,
        repo_root: Path,
        *,
        report_path: str = "PLAN/2026-12-22-dual-market-t0-first-principles-roadmap.md",
        consumer: str = "t0-fp-wave1-20261222",
    ) -> dict[str, Any]:
        import sys as _sys
        from storage_lifecycle_cli import (
            KEYS,
            LEDGER,
            control_lock,
            encoded,
            key_rows,
            receipt_path,
            validate_ledger,
            verify_identity,
            verify_membership,
            zone,
        )

        payload_keys = [self.data_key(d) for d in sorted(self.days)]
        missing = [k for k in payload_keys if k not in self.seen]
        if missing:
            raise RuntimeError(f"无法封存 {self.prefix}：缺失 {len(missing)} 个分片（如 {missing[:5]}）")
        _, owner_task = zone(self.prefix)
        receipts_path = self.receipt_cache_dir / "s3_receipts.jsonl"
        with receipts_path.open("wb") as f:
            for k in payload_keys:
                f.write(_encode_json(self.seen[k]) + b"\n")

        if self.store.head(self.prefix + LEDGER) is None:
            with tempfile.TemporaryDirectory(dir=work_dir) as tmp_raw:
                staged = Path(tmp_raw) / "ledger"
                subprocess.run(
                    [
                        _sys.executable,
                        str(repo_root / "scripts/storage_lifecycle_cli.py"),
                        "write-ledger",
                        "--bucket", "wenjie",
                        "--prefix", self.prefix,
                        "--owner-task", owner_task,
                        "--git-sha", git_revision,
                        "--report-path", report_path,
                        "--consumer", consumer,
                        "--created-at", self.created_at,
                        "--receipts", str(receipts_path),
                        "--output", str(staged),
                    ],
                    cwd=repo_root,
                    check=True,
                )
                keys_gz = (staged / KEYS).read_bytes()
                ledger_obj = json.loads((staged / LEDGER).read_bytes())

            validate_ledger(ledger_obj, "wenjie", self.prefix)
            rows = key_rows(receipts_path.read_bytes(), self.prefix)
            control_dir = Path.home() / ".local/state/sirui/runs"
            with control_lock(control_dir) as control:
                if receipt_path(control, "wenjie", self.prefix).parent.exists():
                    raise RuntimeError("目标分区存在退役墓碑，禁止覆盖")
                expected = verify_identity(self.store._ctrl, rows)
                for sc in (KEYS, LEDGER):
                    if self.store.head(self.prefix + sc) is not None:
                        expected.append(self.prefix + sc)
                verify_membership(self.store._ctrl, self.prefix, expected)
                self.store.create(self.prefix + KEYS, keys_gz)
                self.store.create(self.prefix + LEDGER, encoded(ledger_obj))

        ledger_raw = self.store.get(self.prefix + LEDGER)
        keys_raw = self.store.get(self.prefix + KEYS)
        if ledger_raw is None or keys_raw is None:
            raise RuntimeError("封存后回读 _ledger.json 或 _keys.jsonl.gz 失败")
        ledger_doc = validate_ledger(json.loads(ledger_raw), "wenjie", self.prefix)
        total_bytes = int(ledger_doc["bytes"])
        if total_bytes > self.max_bytes:
            raise RuntimeError(f"封存总字节 {total_bytes} 超出配额上限 {self.max_bytes}")
        verify_membership(
            self.store._ctrl,
            self.prefix,
            [*payload_keys, self.prefix + KEYS, self.prefix + LEDGER],
        )
        self.sealed = True
        return {
            "sealed": True,
            "ledger": ledger_doc,
            "ledger_sha256": _sha256(ledger_raw),
            "keys_sha256": _sha256(keys_raw),
            "total_bytes": total_bytes,
            "object_count": int(ledger_doc["objects"]),
        }


def invoke_cpp_xshe_panel_v2(
    bin_dir: Path,
    day: str,
    request_bytes: bytes,
    codes_sorted: list[str],
    tmp_dir: Path,
    *,
    prepared: bool = True,
    threads: int = FIXED_THREADS_PER_LANE,
    sql_workers: int = FIXED_SQL_WORKERS,
    identity_hash: str = "",
) -> tuple[bytes, dict[str, Any]]:
    """调用 C++20 collect_fullday_snapshot_panel v2，做 A4/A7/A8 断言与无损 float32 回读校验。"""
    exe = bin_dir / "collect_fullday_snapshot_panel"
    prep_exe = bin_dir / "doris_prepared_mysql"
    with tempfile.NamedTemporaryFile(dir=tmp_dir, prefix=f"xshe_p2_{day}_", suffix=".bin", delete=False) as tf:
        tmp_bin = Path(tf.name)
    try:
        cmd = [str(exe), str(threads), str(tmp_bin)]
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

    if len(raw_bin) != int(receipt["binary_bytes"]) or _sha256(raw_bin) != receipt["binary_sha256"]:
        raise RuntimeError(f"{day} Phase 1 二进制长度或 SHA-256 校验失败")
    for m in receipt["telemetry"]:
        if m["max_rows"] > 1_000_000 or m["max_bytes"] > (64 << 20):
            raise RuntimeError(f"{day} Phase 1 Doris 分页超出 100 万行 / 64 MiB 预算")

    diag = receipt["diagnostics"]
    if int(diag["max_cont_exec_e_ns"]) >= PM_AUCTION_NS or int(diag["max_next_snap_e_ns"]) >= PM_AUCTION_NS:
        raise RuntimeError(f"{day} A8 违约：连续竞价或扫单帧越过 14:57:00.000")
    if int(diag["next_snap_found_count"]) > 0:
        if int(diag["next_snap_min_e_minus_tdec_ns"]) <= 0 or int(diag["next_snap_min_r_minus_tdec_ns"]) <= 0:
            raise RuntimeError(f"{day} A7 违约：causal_next_snap_taker 未严格满足 e_next>t_dec && r_next>t_dec")

    input_sha = _sha256(request_bytes)
    table = binary_to_panel_v2_table(
        day,
        codes_sorted,
        raw_bin,
        metadata={
            "t0fp_identity": identity_hash,
            "t0fp_input_sha256": input_sha,
            "t0fp_binary_sha256": receipt["binary_sha256"],
            "t0fp_date": day,
        },
    )
    del raw_bin

    # A4 硬核验：零 159xxx ETF 混入个股候选面板行（所有行 market_board 必须严格属于 {2, 3}）
    boards = table["market_board"].to_numpy(zero_copy_only=False)
    if len(boards) > 0 and not np.all((boards == 2) | (boards == 3)):
        raise RuntimeError(f"{day} A4 违约：检测到非 XSHE 00/300 板块候选行")

    parquet_bytes = encode_lossless_zstd3_parquet(table)
    parquet_sha = _sha256(parquet_bytes)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    rt = read_sealed_parquet_bytes(cat, parquet_bytes, day=day, source_label=f"xshe_panel_v2_{day}")
    max_abs_diff = assert_lossless_table_roundtrip(table, rt)
    if max_abs_diff != 0.0:
        raise RuntimeError(f"{day} Phase 1 无损 float32 回读误差非零: {max_abs_diff}")

    metric = {
        "date": day,
        "identity": identity_hash,
        "stocks": int(receipt["stocks"]),
        "reference_etf_count": int(receipt["reference_etf_count"]),
        "etf_ref_rows_loaded": int(receipt["etf_ref_rows_loaded"]),
        "reference_etf_rows_in_panel": 0,
        "panel_rows": int(receipt["panel_rows"]),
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


def invoke_cpp_xshe_cutoff_l2(
    bin_dir: Path,
    day: str,
    request_bytes: bytes,
    codes_sorted: list[str],
    tmp_dir: Path,
    *,
    prepared: bool = True,
    threads: int = FIXED_THREADS_PER_LANE,
    sql_workers: int = FIXED_SQL_WORKERS,
    identity_hash: str = "",
    market_tag: str = "xshe",
) -> tuple[bytes, dict[str, Any]]:
    """调用 C++20 collect_cutoff_l2_features，做 A5/A6 页预算与无损 float32 回读校验。"""
    exe = bin_dir / "collect_cutoff_l2_features"
    prep_exe = bin_dir / "doris_prepared_mysql"
    with tempfile.NamedTemporaryFile(dir=tmp_dir, prefix=f"{market_tag}_l2_{day}_", suffix=".bin", delete=False) as tf:
        tmp_bin = Path(tf.name)
    try:
        cmd = [str(exe), str(threads), str(tmp_bin)]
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

    if len(raw_bin) != int(receipt["binary_bytes"]) or _sha256(raw_bin) != receipt["binary_sha256"]:
        raise RuntimeError(f"{day} Phase 2 L2 二进制长度或 SHA-256 校验失败")
    if int(receipt["cutoff_l2_rows"]) != len(codes_sorted) * 18:
        raise RuntimeError(
            f"{day} Phase 2 L2 行数不符: {receipt['cutoff_l2_rows']} != {len(codes_sorted) * 18}"
        )
    for lane in receipt["telemetry"]:
        for tbl in ("order", "trade", "cancel"):
            m = lane[tbl]
            if m["max_rows"] > 1_000_000 or m["max_bytes"] > (64 << 20):
                raise RuntimeError(f"{day} Phase 2 {tbl} 分页超出 100 万行 / 64 MiB 预算")
    if int(receipt["diagnostics"]["max_l2_e_ns"]) >= PM_AUCTION_NS:
        raise RuntimeError(f"{day} Phase 2 L2 越过 14:57:00.000")

    input_sha = _sha256(request_bytes)
    table = binary_to_cutoff_l2_table(
        day,
        codes_sorted,
        raw_bin,
        metadata={
            "t0fp_identity": identity_hash,
            "t0fp_input_sha256": input_sha,
            "t0fp_binary_sha256": receipt["binary_sha256"],
            "t0fp_date": day,
        },
    )
    del raw_bin
    parquet_bytes = encode_lossless_zstd3_parquet(table)
    parquet_sha = _sha256(parquet_bytes)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    rt = read_sealed_parquet_bytes(cat, parquet_bytes, day=day, source_label=f"{market_tag}_cutoff_l2_{day}")
    max_abs_diff = assert_lossless_table_roundtrip(table, rt)
    if max_abs_diff != 0.0:
        raise RuntimeError(f"{day} Phase 2 L2 无损回读误差非零: {max_abs_diff}")

    metric = {
        "date": day,
        "identity": identity_hash,
        "stocks": int(receipt["stocks"]),
        "batches": int(receipt["batches"]),
        "cutoff_l2_rows": int(receipt["cutoff_l2_rows"]),
        "total_queries": int(receipt["total_queries"]),
        "total_raw_rows": int(receipt["total_raw_rows"]),
        "total_raw_bytes": int(receipt["total_raw_bytes"]),
        "total_splits": int(receipt["total_splits"]),
        "parquet_bytes": len(parquet_bytes),
        "parquet_sha256": parquet_sha,
        "binary_sha256": receipt["binary_sha256"],
        "input_sha256": input_sha,
        "max_roundtrip_abs_diff": 0.0,
        "native_s": native_s,
        "wall_s": time.monotonic() - t0,
        "diagnostics": receipt["diagnostics"],
        "telemetry": receipt["telemetry"],
    }
    assert_zero_security_codes(metric)
    return parquet_bytes, metric


def project_graham_425d(
    probe_metrics: list[dict[str, Any]],
    *,
    setup_s: float,
    batch_wall_s: float,
    ceiling_s: float,
    max_bytes: int,
    day_lanes: int = FIXED_DAY_LANES,
    max_sql_per_day: int | None = None,
) -> dict[str, Any]:
    """按 panel_runner.py 同口径 Graham 并行调度公式外推 425 日墙钟时间、S3 体积与单日 SQL 上限。"""
    walls = [float(m["wall_s"]) for m in probe_metrics]
    sizes = [int(m["parquet_bytes"]) for m in probe_metrics]
    contended_sum = float(sum(walls))
    mean_wall = contended_sum / float(len(walls))
    max_wall = float(max(walls))
    # 严格对齐 panel_runner.py::project_panel_speed 的 Graham 稳态外推：
    # steady_3d = contended_sum / day_lanes, tail_drain = (1 - 1/day_lanes) * max_wall
    steady_3d = contended_sum / float(day_lanes)
    tail_drain = (1.0 - 1.0 / float(day_lanes)) * max_wall
    graham_est = steady_3d * (float(PANEL_DAYS) / float(len(probe_metrics))) + tail_drain + setup_s
    batch_scale_est = setup_s + batch_wall_s * (float(PANEL_DAYS) / float(len(probe_metrics)))
    projected_mean_bytes = int(round(float(np.mean(sizes)) * PANEL_DAYS))
    projected_max_bytes = int(max(sizes) * PANEL_DAYS)

    sql_ok = True
    max_day_sql = None
    mean_day_sql = None
    if max_sql_per_day is not None:
        q_list = [int(m["total_queries"]) for m in probe_metrics]
        max_day_sql = max(q_list)
        mean_day_sql = float(sum(q_list)) / float(len(q_list))
        sql_ok = mean_day_sql <= float(max_sql_per_day)

    passed = (graham_est <= ceiling_s) and (projected_mean_bytes <= max_bytes) and sql_ok
    return {
        "probe_count": len(probe_metrics),
        "setup_s": setup_s,
        "batch_wall_s": batch_wall_s,
        "mean_day_wall_s": mean_wall,
        "max_day_wall_s": max_wall,
        "graham_est_425d_s": graham_est,
        "batch_scaled_425d_s": batch_scale_est,
        "graham_projected_425d_s": graham_est,
        "ceiling_s": ceiling_s,
        "projected_mean_bytes": projected_mean_bytes,
        "projected_max_bytes": projected_max_bytes,
        "max_allowed_bytes": max_bytes,
        "max_day_sql_queries": max_day_sql,
        "mean_day_sql_queries": mean_day_sql,
        "max_sql_per_day_limit": max_sql_per_day,
        "passed": bool(passed),
    }


def _aggregate_phase1_diagnostics(metrics_list: Sequence[dict[str, Any]]) -> dict[str, Any]:
    max_cont_e = 0
    max_nx_e = 0
    min_nx_e_diff = None
    min_nx_r_diff = None
    sum_keys = (
        "raw_rows", "r_null_dropped", "r_other_day_dropped", "stale_oop_dropped",
        "r_frontier_rows", "e_clean_rows", "e_conflicts", "r_conflicts", "volume_resets",
        "grid_rows", "wakeup_rows", "wakeup_turnover", "wakeup_cancel", "wakeup_l10_imb",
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
    for m in metrics_list:
        d = m["diagnostics"]
        for k in sum_keys:
            sums[k] += int(d.get(k, 0))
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
    return {
        **sums,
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


def _aggregate_phase2_diagnostics(metrics_list: Sequence[dict[str, Any]]) -> dict[str, Any]:
    sum_keys = (
        "raw_orders", "raw_trades", "raw_cancels", "r_null_or_other_dropped", "r_late_dropped",
        "non_limit_orders_stripped", "fak_or_market_cancels_stripped",
        "matched_limit_cancels", "lt1s_limit_spoof_cancels",
        "matched_gt10s_cancels", "prewindow_gt15s_cancels",
        "active_sweeps_count", "valid_slot_rows", "empty_slot_rows",
    )
    sums = {k: 0 for k in sum_keys}
    max_l2_e = 0
    total_q = 0
    max_day_q = 0
    total_splits = 0
    for m in metrics_list:
        d = m["diagnostics"]
        for k in sum_keys:
            sums[k] += int(d.get(k, 0))
        max_l2_e = max(max_l2_e, int(d.get("max_l2_e_ns", 0)))
        q = int(m.get("total_queries", 0))
        total_q += q
        max_day_q = max(max_day_q, q)
        total_splits += int(m.get("total_splits", 0))
    return {
        **sums,
        "max_l2_e_ns": max_l2_e,
        "strictly_lt_145700": bool(max_l2_e < PM_AUCTION_NS),
        "total_queries": total_q,
        "max_queries_per_day": max_day_q,
        "mean_queries_per_day": float(total_q) / max(1, len(metrics_list)),
        "total_splits": total_splits,
    }


def run_xshe_phase1_pipeline(
    *,
    bin_dir: Path,
    work_dir: Path,
    git_revision: str,
    mode: str,
) -> dict[str, Any]:
    """Phase 1: 深市 XSHE 425 日 PanelRow v2（含竞价两段差 + 159 ETF 领滞 + t0+3s 十档扫单）3 日速度门与全期封存。"""
    from snapshot.account_sql import account_sql_limit
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar

    if mode not in ("pilot", "full"):
        raise ValueError(f"Phase 1 未知模式: {mode}")
    check_cgroup_zero_swap()
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"启动前 account_sql_limit != 2: {account_sql_limit()}")

    store = PayloadNativeS3("wenjie")
    xshg_before = verify_xshg_sealed_prefix_immutable(store)
    cap_before = check_track_b_capacity(store, XSHE_PANEL_MAX_BYTES)
    days = calendar_check(load_calendar(store._ctrl))
    if len(days) != PANEL_DAYS or days[0] != "2024-01-02" or days[-1] != DEV_MAX_DATE:
        raise RuntimeError("425 开发日历校验失败")

    exe_sha = _sha256((bin_dir / "collect_fullday_snapshot_panel").read_bytes())
    prep_sha = _sha256((bin_dir / "doris_prepared_mysql").read_bytes())
    science_ident = _sha256(_encode_json({
        "protocol": "t0fp-trackb-xshe-panel-v2-rclock-auction-etf-nextsnap",
        "market": "XSHE",
        "boards": ["00", "300"],
        "storage_codec": "lossless_f32_zstd3",
        "collector_sha256": exe_sha,
        "prepared_mysql_sha256": prep_sha,
        "reference_etf_codes": [e["code"] for e in XSHE_REFERENCE_ETFS],
    }))

    work_dir.mkdir(parents=True, exist_ok=True)
    tmp_bin_dir = work_dir / "tmp_phase1_bins"
    tmp_bin_dir.mkdir(exist_ok=True)
    repo_root = Path(__file__).resolve().parents[2]
    part = SealedDayPartition(
        store, XSHE_PANEL_S3_PREFIX, science_ident, days,
        receipt_cache_dir=work_dir / "phase1_day_receipts",
        max_bytes=XSHE_PANEL_MAX_BYTES,
    )
    part.inspect()

    pilot_out = work_dir / "xshe_phase1_pilot_receipt.json"
    reuse_pilot = False
    if mode == "full" and pilot_out.exists():
        cached = json.loads(pilot_out.read_bytes())
        if cached.get("identity") == science_ident and cached.get("speed_gate", {}).get("passed") is True:
            pilot_doc = cached
            reuse_pilot = True

    if not reuse_pilot:
        t0_setup = time.monotonic()
        l1_probes = preload_xshe_l1_from_s3(store, list(PROBES))
        req_probes = {d: build_xshe_day_request(d, l1_probes[d], include_reference_etfs=True) for d in PROBES}
        setup_s = time.monotonic() - t0_setup

        part.purge_unsealed_mismatched({d: _sha256(req_probes[d][0]) for d in PROBES})
        t0_batch = time.monotonic()
        pilot_res: dict[str, tuple[bytes, dict[str, Any]]] = {}
        with ThreadPoolExecutor(max_workers=FIXED_DAY_LANES) as ex:
            futs = {
                ex.submit(
                    invoke_cpp_xshe_panel_v2,
                    bin_dir,
                    d,
                    req_probes[d][0],
                    req_probes[d][1],
                    tmp_bin_dir,
                    prepared=True,
                    threads=FIXED_THREADS_PER_LANE,
                    sql_workers=FIXED_SQL_WORKERS,
                    identity_hash=science_ident,
                ): d
                for d in PROBES
            }
            for fut, d in futs.items():
                pilot_res[d] = fut.result()
        batch_wall_s = time.monotonic() - t0_batch

        # 48 股 prepared vs text mysql 字节一致性校验
        d0 = PROBES[0]
        sub_req, sub_codes = build_xshe_day_request(d0, l1_probes[d0], include_reference_etfs=True, max_stocks=TEXT_PARITY_MAX_STOCKS)
        _, m_prep = invoke_cpp_xshe_panel_v2(bin_dir, d0, sub_req, sub_codes, tmp_bin_dir, prepared=True, identity_hash=science_ident)
        _, m_text = invoke_cpp_xshe_panel_v2(bin_dir, d0, sub_req, sub_codes, tmp_bin_dir, prepared=False, identity_hash=science_ident)
        if m_prep["binary_sha256"] != m_text["binary_sha256"]:
            raise RuntimeError("Phase 1 prepared_mysql 与 text mysql 48 股子集二进制不一致")

        ordered = [pilot_res[d][1] for d in PROBES]
        speed_gate = project_graham_425d(
            ordered,
            setup_s=setup_s,
            batch_wall_s=batch_wall_s,
            ceiling_s=XSHE_PANEL_SPEED_GATE_S,
            max_bytes=XSHE_PANEL_MAX_BYTES,
            day_lanes=FIXED_DAY_LANES,
        )
        pilot_doc = {
            "schema": "t0fp.trackb.xshe_phase1_pilot.v1",
            "identity": science_ident,
            "git_revision": git_revision,
            "account_sql_limit": account_sql_limit(),
            "day_lanes": FIXED_DAY_LANES,
            "sql_workers": FIXED_SQL_WORKERS,
            "threads_per_lane": FIXED_THREADS_PER_LANE,
            "l1_source": "wenjie_s3_daily_ref_and_daily_price_zero_doris_sql",
            "prepared_vs_text_verified": True,
            "prepared_vs_text_sha256": m_prep["binary_sha256"],
            "speed_gate": speed_gate,
            "diagnostics_summary": _aggregate_phase1_diagnostics(ordered),
            "probe_days": ordered,
            "xshg_immutability": verify_xshg_sealed_prefix_immutable(store),
            "memory": check_cgroup_zero_swap(),
        }
        assert_zero_security_codes(pilot_doc)
        pilot_out.write_bytes(_encode_json(pilot_doc) + b"\n")
        if not speed_gate["passed"]:
            raise RuntimeError(
                f"Phase 1 3 日速度门/容量门未通过: proj={speed_gate['graham_projected_425d_s']:.1f}s "
                f"(上限 {XSHE_PANEL_SPEED_GATE_S}s), mean_bytes={speed_gate['projected_mean_bytes']}"
            )
        if not part.sealed:
            for d in PROBES:
                pq_b, m = pilot_res[d]
                if part.verify_existing_day(d, m["input_sha256"]) is None:
                    part.commit_day(d, pq_b, m)

    if mode == "pilot":
        return {
            "mode": "pilot",
            "account_sql_limit": account_sql_limit(),
            "pilot": pilot_doc,
            "xshg_before": xshg_before,
            "xshg_after": verify_xshg_sealed_prefix_immutable(store),
            "capacity_before": cap_before,
            "capacity_after": check_track_b_capacity(store, XSHE_PANEL_MAX_BYTES),
        }

    # Full 425-day XSHE Phase 1 scan & S3 L1 seal
    t_full0 = time.monotonic()
    all_l1 = preload_xshe_l1_from_s3(store, days)
    pending: list[tuple[str, bytes, list[str]]] = []
    reused = 0
    for d in days:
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
                        invoke_cpp_xshe_panel_v2,
                        bin_dir, d_c, r_c, c_c, tmp_bin_dir,
                        prepared=True, threads=FIXED_THREADS_PER_LANE,
                        sql_workers=FIXED_SQL_WORKERS, identity_hash=science_ident,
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
                        print(f"[Phase1] committed {done_cnt}/{len(pending)} (reused={reused}, elapsed={time.monotonic()-t_full0:.1f}s)", flush=True)
                _fill()

    all_day_metrics = [part.existing_by_day[d] for d in days if d in part.existing_by_day and part.existing_by_day[d].get("diagnostics")]
    diag_agg = _aggregate_phase1_diagnostics(all_day_metrics) if all_day_metrics else {}
    seal_res = part.seal(work_dir=work_dir, git_revision=git_revision, repo_root=repo_root)
    xshg_after = verify_xshg_sealed_prefix_immutable(store)
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"Phase 1 结束后 account_sql_limit 漂移: {account_sql_limit()}")

    out_doc = {
        "schema": "t0fp.trackb.xshe_phase1_panel_ledger.v1",
        "prefix": XSHE_PANEL_S3_PREFIX,
        "identity": science_ident,
        "git_revision": git_revision,
        "account_sql_limit": account_sql_limit(),
        "day_lanes": FIXED_DAY_LANES,
        "sql_workers": FIXED_SQL_WORKERS,
        "date_count": len(days),
        "reused_days": reused,
        "newly_scanned_days": len(pending),
        "wall_s": time.monotonic() - t_full0,
        "total_bytes": seal_res["total_bytes"],
        "max_allowed_bytes": XSHE_PANEL_MAX_BYTES,
        "max_roundtrip_abs_diff": 0.0,
        "ledger_sha256": seal_res["ledger_sha256"],
        "keys_sha256": seal_res["keys_sha256"],
        "diagnostics_summary": diag_agg,
        "pilot_speed_gate": pilot_doc["speed_gate"],
        "xshg_sealed_immutability_before": xshg_before,
        "xshg_sealed_immutability_after": xshg_after,
        "memory": check_cgroup_zero_swap(),
    }
    assert_zero_security_codes(out_doc)
    (work_dir / "xshe_phase1_panel_ledger.json").write_bytes(_encode_json(out_doc) + b"\n")
    return out_doc


def run_xshe_phase2_pipeline(
    *,
    bin_dir: Path,
    work_dir: Path,
    git_revision: str,
    mode: str,
) -> dict[str, Any]:
    """Phase 2: 深市 XSHE 425 日 18 截点前 60s/75s 逐笔母单与撤单年龄谱特征库（零 18-OR，<=48 SQL/日）。"""
    from snapshot.account_sql import account_sql_limit
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar

    if mode not in ("pilot", "full"):
        raise ValueError(f"Phase 2 未知模式: {mode}")
    check_cgroup_zero_swap()
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"启动前 account_sql_limit != 2: {account_sql_limit()}")

    store = PayloadNativeS3("wenjie")
    xshg_before = verify_xshg_sealed_prefix_immutable(store)
    cap_before = check_track_b_capacity(store, XSHE_L2_MAX_BYTES)
    days = calendar_check(load_calendar(store._ctrl))

    exe_sha = _sha256((bin_dir / "collect_cutoff_l2_features").read_bytes())
    prep_sha = _sha256((bin_dir / "doris_prepared_mysql").read_bytes())
    science_ident = _sha256(_encode_json({
        "protocol": "t0fp-trackb-xshe-cutoff-l2-v1-casefilter-75s-order-60s-tc",
        "market": "XSHE",
        "boards": ["00", "300"],
        "storage_codec": "lossless_f32_zstd3",
        "collector_sha256": exe_sha,
        "prepared_mysql_sha256": prep_sha,
    }))

    work_dir.mkdir(parents=True, exist_ok=True)
    tmp_bin_dir = work_dir / "tmp_phase2_bins"
    tmp_bin_dir.mkdir(exist_ok=True)
    repo_root = Path(__file__).resolve().parents[2]
    part = SealedDayPartition(
        store, XSHE_L2_S3_PREFIX, science_ident, days,
        receipt_cache_dir=work_dir / "phase2_day_receipts",
        max_bytes=XSHE_L2_MAX_BYTES,
    )
    part.inspect()

    pilot_out = work_dir / "xshe_phase2_pilot_receipt.json"
    reuse_pilot = False
    if mode == "full" and pilot_out.exists():
        cached = json.loads(pilot_out.read_bytes())
        if cached.get("identity") == science_ident and cached.get("speed_gate", {}).get("passed") is True:
            pilot_doc = cached
            reuse_pilot = True

    if not reuse_pilot:
        t0_setup = time.monotonic()
        l1_probes = preload_xshe_l1_from_s3(store, list(PROBES))
        req_probes = {d: build_xshe_day_request(d, l1_probes[d], include_reference_etfs=False) for d in PROBES}
        setup_s = time.monotonic() - t0_setup

        part.purge_unsealed_mismatched({d: _sha256(req_probes[d][0]) for d in PROBES})
        t0_batch = time.monotonic()
        pilot_res: dict[str, tuple[bytes, dict[str, Any]]] = {}
        with ThreadPoolExecutor(max_workers=FIXED_DAY_LANES) as ex:
            futs = {
                ex.submit(
                    invoke_cpp_xshe_cutoff_l2,
                    bin_dir,
                    d,
                    req_probes[d][0],
                    req_probes[d][1],
                    tmp_bin_dir,
                    prepared=True,
                    threads=FIXED_THREADS_PER_LANE,
                    sql_workers=FIXED_SQL_WORKERS,
                    identity_hash=science_ident,
                ): d
                for d in PROBES
            }
            for fut, d in futs.items():
                pilot_res[d] = fut.result()
        batch_wall_s = time.monotonic() - t0_batch

        # 48 股 prepared vs text mysql 字节一致性校验
        d0 = PROBES[0]
        sub_req, sub_codes = build_xshe_day_request(d0, l1_probes[d0], include_reference_etfs=False, max_stocks=TEXT_PARITY_MAX_STOCKS)
        _, m_prep = invoke_cpp_xshe_cutoff_l2(bin_dir, d0, sub_req, sub_codes, tmp_bin_dir, prepared=True, identity_hash=science_ident)
        _, m_text = invoke_cpp_xshe_cutoff_l2(bin_dir, d0, sub_req, sub_codes, tmp_bin_dir, prepared=False, identity_hash=science_ident)
        if m_prep["binary_sha256"] != m_text["binary_sha256"]:
            raise RuntimeError("Phase 2 prepared_mysql 与 text mysql 48 股子集二进制不一致")

        ordered = [pilot_res[d][1] for d in PROBES]
        speed_gate = project_graham_425d(
            ordered,
            setup_s=setup_s,
            batch_wall_s=batch_wall_s,
            ceiling_s=XSHE_L2_SPEED_GATE_S,
            max_bytes=XSHE_L2_MAX_BYTES,
            day_lanes=FIXED_DAY_LANES,
            max_sql_per_day=XSHE_L2_MAX_SQL_PER_DAY,
        )
        pilot_doc = {
            "schema": "t0fp.trackb.xshe_phase2_pilot.v1",
            "identity": science_ident,
            "git_revision": git_revision,
            "account_sql_limit": account_sql_limit(),
            "day_lanes": FIXED_DAY_LANES,
            "sql_workers": FIXED_SQL_WORKERS,
            "threads_per_lane": FIXED_THREADS_PER_LANE,
            "sql_strategy": "single_outer_range_vectorized_case_filter_zero_or",
            "prepared_vs_text_verified": True,
            "prepared_vs_text_sha256": m_prep["binary_sha256"],
            "speed_gate": speed_gate,
            "diagnostics_summary": _aggregate_phase2_diagnostics(ordered),
            "probe_days": ordered,
            "xshg_immutability": verify_xshg_sealed_prefix_immutable(store),
            "memory": check_cgroup_zero_swap(),
        }
        assert_zero_security_codes(pilot_doc)
        pilot_out.write_bytes(_encode_json(pilot_doc) + b"\n")
        if not speed_gate["passed"]:
            raise RuntimeError(
                f"Phase 2 3 日速度门/SQL 门未通过: proj={speed_gate['graham_projected_425d_s']:.1f}s "
                f"(上限 {XSHE_L2_SPEED_GATE_S}s), max_sql={speed_gate['max_day_sql_queries']} (上限 {XSHE_L2_MAX_SQL_PER_DAY})"
            )
        if not part.sealed:
            for d in PROBES:
                pq_b, m = pilot_res[d]
                if part.verify_existing_day(d, m["input_sha256"]) is None:
                    part.commit_day(d, pq_b, m)

    if mode == "pilot":
        return {
            "mode": "pilot",
            "account_sql_limit": account_sql_limit(),
            "pilot": pilot_doc,
            "xshg_before": xshg_before,
            "xshg_after": verify_xshg_sealed_prefix_immutable(store),
            "capacity_before": cap_before,
            "capacity_after": check_track_b_capacity(store, XSHE_L2_MAX_BYTES),
        }

    # Full 425-day Phase 2 L2 scan & S3 seal
    t_full0 = time.monotonic()
    all_l1 = preload_xshe_l1_from_s3(store, days)
    pending: list[tuple[str, bytes, list[str]]] = []
    reused = 0
    for d in days:
        req_b, codes_s = build_xshe_day_request(d, all_l1[d], include_reference_etfs=False)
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
                        invoke_cpp_xshe_cutoff_l2,
                        bin_dir, d_c, r_c, c_c, tmp_bin_dir,
                        prepared=True, threads=FIXED_THREADS_PER_LANE,
                        sql_workers=FIXED_SQL_WORKERS, identity_hash=science_ident,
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
                        print(f"[Phase2] committed {done_cnt}/{len(pending)} (reused={reused}, elapsed={time.monotonic()-t_full0:.1f}s)", flush=True)
                _fill()

    all_day_metrics = [part.existing_by_day[d] for d in days if d in part.existing_by_day and part.existing_by_day[d].get("diagnostics")]
    diag_agg = _aggregate_phase2_diagnostics(all_day_metrics) if all_day_metrics else {}
    seal_res = part.seal(work_dir=work_dir, git_revision=git_revision, repo_root=repo_root)

    # Check combined Phase 1 + Phase 2 S3 byte budget (<= 7.5 GB, A12)
    p1_ledger_raw = store.get(XSHE_PANEL_S3_PREFIX + "_ledger.json")
    p1_bytes = int(json.loads(p1_ledger_raw)["bytes"]) if p1_ledger_raw else 0
    combined_bytes = p1_bytes + int(seal_res["total_bytes"])
    if combined_bytes > XSHE_COMBINED_MAX_BYTES:
        raise RuntimeError(f"Phase 1 + Phase 2 合计 S3 体积 {combined_bytes} 超出 7.5 GB 配额上限")

    xshg_after = verify_xshg_sealed_prefix_immutable(store)
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"Phase 2 结束后 account_sql_limit 漂移: {account_sql_limit()}")

    out_doc = {
        "schema": "t0fp.trackb.xshe_phase2_l2_ledger.v1",
        "prefix": XSHE_L2_S3_PREFIX,
        "identity": science_ident,
        "git_revision": git_revision,
        "account_sql_limit": account_sql_limit(),
        "day_lanes": FIXED_DAY_LANES,
        "sql_workers": FIXED_SQL_WORKERS,
        "date_count": len(days),
        "reused_days": reused,
        "newly_scanned_days": len(pending),
        "wall_s": time.monotonic() - t_full0,
        "total_bytes": seal_res["total_bytes"],
        "combined_phase1_phase2_bytes": combined_bytes,
        "max_combined_allowed_bytes": XSHE_COMBINED_MAX_BYTES,
        "max_roundtrip_abs_diff": 0.0,
        "ledger_sha256": seal_res["ledger_sha256"],
        "keys_sha256": seal_res["keys_sha256"],
        "diagnostics_summary": diag_agg,
        "pilot_speed_gate": pilot_doc["speed_gate"],
        "xshg_sealed_immutability_before": xshg_before,
        "xshg_sealed_immutability_after": xshg_after,
        "memory": check_cgroup_zero_swap(),
    }
    assert_zero_security_codes(out_doc)
    (work_dir / "xshe_phase2_l2_ledger.json").write_bytes(_encode_json(out_doc) + b"\n")
    return out_doc


def run_xshg_phase2_cutoff_l2_pipeline(
    *,
    bin_dir: Path,
    work_dir: Path,
    git_revision: str,
    mode: str,
) -> dict[str, Any]:
    """Phase 2: 沪市 XSHG (60 + 688) 425 日 18 截点前 60s/75s 逐笔母单与撤单五维特征库（零 OOF 标签）。"""
    from snapshot.account_sql import account_sql_limit
    from t0_stage0_contracts import calendar_check
    from t0_stage0_inputs import load_calendar

    if mode not in ("pilot", "full"):
        raise ValueError(f"XSHG Phase 2 未知模式: {mode}")
    check_cgroup_zero_swap()
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"启动前 account_sql_limit != 2: {account_sql_limit()}")

    store = PayloadNativeS3("wenjie")
    prior_before = verify_all_prior_sealed_prefixes_immutable(store)
    cap_before = check_track_b_capacity(store, XSHG_L2_MAX_BYTES)
    days = calendar_check(load_calendar(store._ctrl))
    if len(days) != PANEL_DAYS or days[0] != "2024-01-02" or days[-1] != DEV_MAX_DATE:
        raise RuntimeError("425 开发日历校验失败")

    exe_sha = _sha256((bin_dir / "collect_cutoff_l2_features").read_bytes())
    prep_sha = _sha256((bin_dir / "doris_prepared_mysql").read_bytes())
    science_ident = _sha256(_encode_json({
        "protocol": "t0fp-wave3-xshg-cutoff-l2-v2-casefilter-75s-order-60s-tc",
        "market": "XSHG",
        "boards": ["60", "688"],
        "storage_codec": "lossless_f32_zstd3",
        "collector_sha256": exe_sha,
        "prepared_mysql_sha256": prep_sha,
    }))

    work_dir.mkdir(parents=True, exist_ok=True)
    tmp_bin_dir = work_dir / "tmp_xshg_phase2_bins"
    tmp_bin_dir.mkdir(exist_ok=True)
    repo_root = Path(__file__).resolve().parents[2]
    part = SealedDayPartition(
        store,
        XSHG_L2_S3_PREFIX,
        science_ident,
        days,
        receipt_cache_dir=work_dir / "phase2_day_receipts",
        max_bytes=XSHG_L2_MAX_BYTES,
        protected_prefixes=(XSHG_SEALED_PREFIX, XSHE_PANEL_S3_PREFIX, XSHE_L2_S3_PREFIX),
    )
    part.inspect()

    pilot_out = work_dir / "xshg_phase2_pilot_receipt.json"
    reuse_pilot = False
    pilot_doc: dict[str, Any] = {}
    if mode == "full" and pilot_out.exists():
        cached = json.loads(pilot_out.read_bytes())
        if cached.get("identity") == science_ident and cached.get("speed_gate", {}).get("passed") is True:
            pilot_doc = cached
            reuse_pilot = True

    if not reuse_pilot:
        ord_type_audit = probe_xshg_doris_ord_type_coverage(PROBES)
        t0_setup = time.monotonic()
        l1_probes = preload_xshg_l1_from_s3(store, list(PROBES))
        req_probes = {d: build_xshg_cutoff_l2_day_request(d, l1_probes[d]) for d in PROBES}
        setup_s = time.monotonic() - t0_setup

        part.purge_unsealed_mismatched({d: _sha256(req_probes[d][0]) for d in PROBES})
        t0_batch = time.monotonic()
        pilot_res: dict[str, tuple[bytes, dict[str, Any]]] = {}
        with ThreadPoolExecutor(max_workers=FIXED_DAY_LANES) as ex:
            futs = {
                ex.submit(
                    invoke_cpp_xshe_cutoff_l2,
                    bin_dir,
                    d,
                    req_probes[d][0],
                    req_probes[d][1],
                    tmp_bin_dir,
                    prepared=True,
                    threads=FIXED_THREADS_PER_LANE,
                    sql_workers=FIXED_SQL_WORKERS,
                    identity_hash=science_ident,
                    market_tag="xshg",
                ): d
                for d in PROBES
            }
            for fut, d in futs.items():
                pilot_res[d] = fut.result()
        batch_wall_s = time.monotonic() - t0_batch

        # 48 股（24 只主板 60* + 24 只科创板 688*）prepared_mysql vs text mysql 二进制一致性校验
        d0 = PROBES[0]
        sub_req, sub_codes = build_xshg_cutoff_l2_day_request(d0, l1_probes[d0], max_stocks=TEXT_PARITY_MAX_STOCKS)
        _, m_prep = invoke_cpp_xshe_cutoff_l2(
            bin_dir, d0, sub_req, sub_codes, tmp_bin_dir, prepared=True, identity_hash=science_ident, market_tag="xshg"
        )
        _, m_text = invoke_cpp_xshe_cutoff_l2(
            bin_dir, d0, sub_req, sub_codes, tmp_bin_dir, prepared=False, identity_hash=science_ident, market_tag="xshg"
        )
        if m_prep["binary_sha256"] != m_text["binary_sha256"]:
            raise RuntimeError("XSHG Phase 2 prepared_mysql 与 text mysql 48 股子集二进制不一致")

        ordered = [pilot_res[d][1] for d in PROBES]
        speed_gate = project_graham_425d(
            ordered,
            setup_s=setup_s,
            batch_wall_s=batch_wall_s,
            ceiling_s=XSHG_L2_SPEED_GATE_S,
            max_bytes=XSHG_L2_MAX_BYTES,
            day_lanes=FIXED_DAY_LANES,
            max_sql_per_day=XSHG_L2_MAX_SQL_PER_DAY,
        )
        funnel_summary = compute_phase2_funnel_summary(ordered)
        assert_xshg_phase2_non_degenerate(funnel_summary, ord_type_audit)
        prior_after_pilot = verify_all_prior_sealed_prefixes_immutable(store)

        pilot_doc = {
            "schema": "t0fp.wave3.xshg_phase2_pilot.v1",
            "identity": science_ident,
            "git_revision": git_revision,
            "market": "XSHG",
            "boards": ["60", "688"],
            "max_date": DEV_MAX_DATE,
            "oof_label_days_touched": 0,
            "trial_budget_consumed": 0,
            "l1_source": "wenjie_s3_xshg_v1_signed_and_barra_pit_daily_ref_zero_sql",
            "account_sql_limit": account_sql_limit(),
            "day_lanes": FIXED_DAY_LANES,
            "sql_workers": FIXED_SQL_WORKERS,
            "threads_per_lane": FIXED_THREADS_PER_LANE,
            "sql_strategy": "single_outer_range_vectorized_case_filter_zero_or",
            "prepared_vs_text_verified": True,
            "prepared_vs_text_stocks": len(sub_codes),
            "prepared_vs_text_60_count": sum(1 for c in sub_codes if c.startswith("60")),
            "prepared_vs_text_688_count": sum(1 for c in sub_codes if c.startswith("688")),
            "prepared_vs_text_sha256": m_prep["binary_sha256"],
            "xshg_ord_type_audit": ord_type_audit,
            "funnel_coverage_summary": funnel_summary,
            "speed_gate": speed_gate,
            "diagnostics_summary": _aggregate_phase2_diagnostics(ordered),
            "probe_days": ordered,
            "prior_sealed_prefixes_before": prior_before,
            "prior_sealed_prefixes_after": prior_after_pilot,
            "memory": check_cgroup_zero_swap(),
        }
        assert_zero_security_codes(pilot_doc)
        pilot_out.write_bytes(_encode_json(pilot_doc) + b"\n")
        if not speed_gate["passed"]:
            raise RuntimeError(
                f"XSHG Phase 2 3 日速度门/SQL 门未通过: proj={speed_gate['graham_projected_425d_s']:.1f}s "
                f"(上限 {XSHG_L2_SPEED_GATE_S}s), mean_sql={speed_gate['mean_day_sql_queries']} (上限 {XSHG_L2_MAX_SQL_PER_DAY})"
            )
        if not part.sealed:
            for d in PROBES:
                pq_b, m = pilot_res[d]
                if part.verify_existing_day(d, m["input_sha256"]) is None:
                    part.commit_day(d, pq_b, m)

    if mode == "pilot":
        return {
            "mode": "pilot",
            "account_sql_limit": account_sql_limit(),
            "pilot": pilot_doc,
            "prior_sealed_prefixes_before": prior_before,
            "prior_sealed_prefixes_after": verify_all_prior_sealed_prefixes_immutable(store),
            "capacity_before": cap_before,
            "capacity_after": check_track_b_capacity(store, XSHG_L2_MAX_BYTES),
        }

    # Full 425-day XSHG Phase 2 cutoff L2 extraction & S3 seal
    t_full0 = time.monotonic()
    all_l1 = preload_xshg_l1_from_s3(store, days)
    pending: list[tuple[str, bytes, list[str]]] = []
    reused = 0
    for d in days:
        req_b, codes_s = build_xshg_cutoff_l2_day_request(d, all_l1[d])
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
                        invoke_cpp_xshe_cutoff_l2,
                        bin_dir, d_c, r_c, c_c, tmp_bin_dir,
                        prepared=True, threads=FIXED_THREADS_PER_LANE,
                        sql_workers=FIXED_SQL_WORKERS, identity_hash=science_ident,
                        market_tag="xshg",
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
                        check_track_b_capacity(store, XSHG_L2_MAX_BYTES)
                        print(
                            json.dumps({
                                "stage": "xshg_phase2",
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

    all_day_metrics = [part.existing_by_day[d] for d in days if d in part.existing_by_day and part.existing_by_day[d].get("diagnostics")]
    diag_agg = _aggregate_phase2_diagnostics(all_day_metrics) if all_day_metrics else {}
    funnel_all = compute_phase2_funnel_summary(all_day_metrics) if all_day_metrics else {}
    ord_type_audit_final = pilot_doc.get("xshg_ord_type_audit")
    assert_xshg_phase2_non_degenerate(funnel_all, ord_type_audit_final)

    seal_res = part.seal(
        work_dir=work_dir,
        git_revision=git_revision,
        repo_root=repo_root,
        report_path="PLAN/2026-12-22-dual-market-t0-first-principles-roadmap.md",
        consumer="t0-fp-wave3-20261223",
    )
    prior_after = verify_all_prior_sealed_prefixes_immutable(store)
    if account_sql_limit() != FIXED_ACCOUNT_SQL_LIMIT:
        raise RuntimeError(f"XSHG Phase 2 结束后 account_sql_limit 漂移: {account_sql_limit()}")
    mem_final = check_cgroup_zero_swap()
    cap_after = check_track_b_capacity(store, 0)

    out_doc = {
        "schema": "t0fp.wave3.xshg_phase2_l2_ledger.v1",
        "prefix": XSHG_L2_S3_PREFIX,
        "identity": science_ident,
        "git_revision": git_revision,
        "market": "XSHG",
        "boards": ["60", "688"],
        "max_date": DEV_MAX_DATE,
        "oof_label_days_touched": 0,
        "trial_budget_consumed": 0,
        "l1_source": "wenjie_s3_xshg_v1_signed_and_barra_pit_daily_ref_zero_sql",
        "account_sql_limit": account_sql_limit(),
        "day_lanes": FIXED_DAY_LANES,
        "sql_workers": FIXED_SQL_WORKERS,
        "threads_per_lane": FIXED_THREADS_PER_LANE,
        "date_count": len(days),
        "reused_days": reused,
        "newly_scanned_days": len(pending),
        "wall_s": time.monotonic() - t_full0,
        "total_bytes": seal_res["total_bytes"],
        "max_allowed_bytes": XSHG_L2_MAX_BYTES,
        "object_count": seal_res["object_count"],
        "max_roundtrip_abs_diff": 0.0,
        "ledger_sha256": seal_res["ledger_sha256"],
        "keys_sha256": seal_res["keys_sha256"],
        "diagnostics_summary": diag_agg,
        "funnel_coverage_summary": funnel_all,
        "xshg_ord_type_audit": ord_type_audit_final,
        "pilot_speed_gate": pilot_doc["speed_gate"],
        "prior_sealed_prefixes_before": prior_before,
        "prior_sealed_prefixes_after": prior_after,
        "capacity_before": cap_before,
        "capacity_after": cap_after,
        "memory": mem_final,
    }
    assert_zero_security_codes(out_doc)
    (work_dir / "xshg_phase2_l2_ledger.json").write_bytes(_encode_json(out_doc) + b"\n")
    return out_doc
