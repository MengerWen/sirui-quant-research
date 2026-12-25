"""端到端真实封存面板模块化实验驱动（严格 Dev-Only <= 2025-09-30，零 SQL，零证券代码出机）。

核心契约：
- 分市场（XSHE 全量 344 列老因子、XSHG 全量 340 列老因子）依次加载与独立建模，零跨市混池、零列截断；
- 每市场单块预分配 float32 特征缓冲 x_buf（x_base / x_track_a_buy / x_track_a_sell 均为零拷贝视图）；
- 接入独立采集的 5 区间完整 09:35:05 v5 早盘全截面锚点分片，原生 C++ 0x80 门禁与 SHA-256 核验；
- 真实日频涨跌停/停牌参考表驱动跨日 F5 开板结算、右删失 KM 先验、折外经验违约率 hazard_test_prob；
- 精确全量流式岭回归（无 20k 行截断）、分块 float32 预测、M3/M4 纵向 p_fill 同尺对齐与午休感知退出时钟。
"""
from __future__ import annotations

import os

for _env_k in (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "BLIS_NUM_THREADS",
):
    os.environ[_env_k] = "1"
os.environ["OMP_WAIT_POLICY"] = "PASSIVE"

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace as dc_replace
from datetime import datetime, timezone
import gc
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
import threading
import time
from typing import Any, Mapping, Sequence

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

pa.set_cpu_count(4)
pa.set_io_thread_count(4)

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT, REPO_ROOT / "scripts", REPO_ROOT / "因子" / "algobench" / "src"):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
from research.t0_eval_fixture.wenjie_s3_sse340_and_barra17_connector import (
    BARRA_17_STYLE_COLS,
    WenjieS3SSE340Barra17Connector,
    assert_feature_columns_whitelist_and_blacklist,
    filter_sse340_collection_before_open,
)
from research.t0_modular.contracts import (
    ALL_MKT_90_SPOT_10_CASH,
    ALL_MKT_100_SPOT_0_CASH,
    CLOSE_FORCE_EXIT_NS,
    CONCENTRATED_CAPACITY_BASKET,
    DEV_MAX_DATE,
    ExecutionAction,
    FEE_ROUNDTRIP_BP,
    INITIAL_EQUITY_RMB,
    OPENING_ANCHOR_SLOT_V5_ID,
    OPENING_ANCHOR_SLOT_V5_NS,
    RuntimeInvocationLedger,
    SEGMENT_NAMES,
    Side,
    assert_dev_max_date,
    assert_zero_security_codes,
    classify_price_tick_tier,
    classify_session_bucket,
)
from research.t0_modular.m1_panel_clock import detect_valid_two_sided_book
from research.t0_modular.m2_pure_prediction import (
    PredictionPacket,
    compute_cross_sectional_rank_pct,
    demean_by_day_and_slot,
    fit_predict_segments_fold,
    fit_right_censored_km_prior,
)
from research.t0_modular.m3_exec_selector import (
    PassiveExecutionCalibration,
    load_strict_v2_phi_table,
    select_microstructure_execution,
)
from research.t0_modular.m4_unified_ledger import (
    LedgerIntentOrder,
    LedgerRunResult,
    build_concentrated_capacity_basket_weights,
    make_standard_portfolio_config,
    run_unified_t1_ledger,
)
from research.t0_modular.m5_microscope_and_falsification import (
    annotate_holm_bonferroni,
    build_table1_paired_row,
    build_table2_bias_matrix,
    run_paired_hac_comparison,
    run_red_team_four_questions,
)
from research.t0_modular.track_a_factor_factory import (
    compute_causal_stock_slot_sigma_bp,
    compute_sell_exhaustion_score_with_limit_ban,
    decompose_trait_and_surprise,
    evaluate_coverage_curve,
    unbind_multiplicative_factors,
)
from research.t0_track_b.panel_v2_schema import (
    CLOSE_1456_NEXT_BUY_BIT,
    CLOSE_1456_NEXT_SELL_BIT,
    CUTOFF_L2_FEATURE_COLS,
    FLAG_ENTRY_NEXT_BUY_LOCKED,
    FLAG_ENTRY_NEXT_SELL_LOCKED,
    FLAG_IS_ST,
    exit_next_buy_bit,
    exit_next_sell_bit,
)
from research.t0_track_b.panel_v4_schema import (
    FLAG_OPEN5M_RCLOCK_TIMELY,
    exit_decision_ns_v4,
)
from research.t0_wave3_joint_oof.data_loader import (
    DEFAULT_W4_MINUTE_MAX_STALENESS_NS,
    L2_PRE60S_VALID_MASK_COL,
    S3_XSHE_L2_V3,
    S3_XSHE_SNAP_V4,
    S3_XSHG_L2_V3,
    S3_XSHG_SNAP_V4,
    _join_l2_by_code_decision_ns,
    _vectorized_align_minute_table,
    assert_no_post_entry_depth_leakage,
    list_trading_dates_from_s3,
    make_wave4_readonly_s3,
)
from research.t0_wave4_joint_oof.feature_mount import (
    S3_BARRA_PIT,
    S3_SSE340_COLLECTION,
    S3_W4_TRACK2,
    W4_DAILY_COLS,
    W4_MINUTE_COLS,
)

S3_SZSE344_PREFIX = "outputs/sirui/imported/wangly/t0fp-anchor/szse344-dev425-20261225"
S3_SZSE344_COLL = f"{S3_SZSE344_PREFIX}/collection.json"
DEFAULT_PHI_V2_PATH = Path(
    "/tmp/wenjie-t0fp-w4-route1-merged/inputs/asymmetric_exec_cost_and_phi_table_v2_warmup117d.json"
)
DEFAULT_OPEN093505_CACHE_DIR = Path("/tmp/wenjie-t0fp-clean-modular-out/open093505_v5_cache")

_V4_HORIZON_MAP = (1, 2, 4, 5)  # 0->5m(v4:1), 1->15m(v4:2), 2->60m(v4:4), 3->close_1456(v4:5)
_CLOSE_1456_EXIT_NS = (14 * 60 + 56) * 60_000_000_000
# Exiting BUY_FIRST (long) sells into BID -> blocked when SELL is locked (empty BID / limit-down)
_LONG_EXIT_SELL_LOCK_BITS = (
    exit_next_sell_bit(1),
    exit_next_sell_bit(2),
    exit_next_sell_bit(4),
    CLOSE_1456_NEXT_SELL_BIT,
)
# Exiting SELL_FIRST (short) buys from ASK -> blocked when BUY is locked (empty ASK / limit-up)
_SHORT_EXIT_BUY_LOCK_BITS = (
    exit_next_buy_bit(1),
    exit_next_buy_bit(2),
    exit_next_buy_bit(4),
    CLOSE_1456_NEXT_BUY_BIT,
)

KEEP_GRID_TIMES_NS = frozenset({
    34_500_000_000_000,  # 09:35:00
    34_800_000_000_000,  # 09:40:00
    35_100_000_000_000,  # 09:45:00
    36_300_000_000_000,  # 10:05:00
    38_100_000_000_000,  # 10:35:00
    39_900_000_000_000,  # 11:05:00
    47_100_000_000_000,  # 13:05:00
    48_300_000_000_000,  # 13:25:00
    49_800_000_000_000,  # 13:50:00
    51_300_000_000_000,  # 14:15:00
    52_500_000_000_000,  # 14:35:00
})

BASE_SNAP_FEATURES: tuple[str, ...] = (
    "snap_l1_imb",
    "snap_l3_imb",
    "snap_l5_imb",
    "snap_l10_imb",
    "snap_book_slope_buy",
    "snap_book_slope_sell",
    "snap_total_qty_overhang",
    "snap_microprice_dev_bp",
    "snap_spread_bp",
    "snap_flow_signed_15s",
    "snap_flow_signed_60s",
    "snap_flow_signed_300s",
    "dist_to_limit_up_bp",
    "dist_to_limit_down_bp",
    "ret_1m_bp",
    "ret_3m_bp",
    "ret_5m_bp",
    "ret_15m_bp",
    "ret_from_open_bp",
    "vwap_dev_1m_bp",
    "auc_0915_0920_virtual_drift_bp",
    "auc_0920_0925_irrevocable_drift_bp",
    "auc_two_seg_divergence_bp",
    "auc_0925_unmatched_imbalance_ratio",
    "etf_159_broad_rclock_lead_15s_bp",
    "etf_159_broad_rclock_lead_60s_bp",
    "etf_159_sector_rclock_lead_60s_bp",
    "open_gap_rclock_bp",
    "rclock_5m_upper_wick_ratio",
    "rclock_5m_lower_wick_ratio",
    "rclock_5m_turn_surge_ratio",
    "pre_buy_sweep_25k_bp",
    "pre_buy_sweep_100k_bp",
    "pre_sell_sweep_25k_bp",
    "pre_sell_sweep_100k_bp",
)

SIDECAR_REQUIRED_COLS: tuple[str, ...] = (
    "date",
    "code",
    "decision_at_ns",
    "max_feature_available_at_ns",
    "entry_next_snap_avail_ns",
    "exit_lock_flags",
    "state_flags",
    "pre_bid1",
    "pre_ask1",
    "pre_d10_ask_rmb",
    "pre_d10_bid_rmb",
    "turnover_1m_rmb",
    "turnover_3m_rmb",
    "entry_1m_vwap",
    "entry_next_snap_bid1",
    "entry_next_snap_ask1",
    "entry_buy_sweep_extra_bp",
    "entry_sell_sweep_extra_bp",
    "exit_5m_bid1",
    "exit_5m_ask1",
    "exit_5m_next_buy_sweep_extra_bp",
    "exit_5m_next_sell_sweep_extra_bp",
    "exit_15m_bid1",
    "exit_15m_ask1",
    "exit_15m_next_buy_sweep_extra_bp",
    "exit_15m_next_sell_sweep_extra_bp",
    "exit_60m_bid1",
    "exit_60m_ask1",
    "exit_60m_next_buy_sweep_extra_bp",
    "exit_60m_next_sell_sweep_extra_bp",
    "close_1456_bid1",
    "close_1456_ask1",
    "is_locf_resting_book",
    *BASE_SNAP_FEATURES,
)

TRAIT_SURPRISE_COLS: tuple[str, ...] = (
    "snap_l10_imb",
    "snap_flow_signed_60s",
    "snap_microprice_dev_bp",
    "rclock_5m_turn_surge_ratio",
)

SELL_HINGE_SOURCE_COLS: tuple[str, ...] = (
    "w4_s2_signed_tick_vol_x_dist_limit_up",
    "w4_s3_turnover_20d_qtl_near_limit_up",
    "w4_s4_vol_weighted_upper_wick_close_loc",
    "w4_s5_intraday_high_retest_fail_count",
    "rclock_5m_upper_wick_ratio",
)

_BOARD_LABELS = {0: "沪主板", 1: "科创板", 2: "深主板", 3: "创业板"}
_BOARD_CODES = {0: "60", 1: "688", 2: "00", 3: "300"}
_CODE_IDX_OFFSET = {"XSHE": 0, "XSHG": 100_000}


def _file_sha256(path: Path) -> str:
    h = sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _filter_szse344_collection_before_open(
    raw_collection_bytes: bytes,
    *,
    max_date: str = DEV_MAX_DATE,
) -> tuple[dict[str, Any], dict[str, Any]]:
    doc = json.loads(raw_collection_bytes.decode("utf-8"))
    if str(doc.get("exchange", "")).upper() != "XSHE":
        raise RuntimeError(f"SZSE344 collection.json 交易所不符: {doc.get('exchange')!r}")
    cols = [str(c) for c in doc.get("columns", ())]
    if len(cols) != 344:
        raise RuntimeError(f"SZSE344 collection.json 列数不符: {len(cols)} != 344")
    all_dates = [str(d)[:10] for d in doc.get("dates", ())]
    kept_dates = [d for d in all_dates if d <= max_date]
    day_rel = doc.get("day_to_rel_shard_path") or {}
    day_sha = doc.get("day_to_sha256") or {}
    safe_day_rel: dict[str, str] = {}
    for d in kept_dates:
        if d in day_rel:
            rp = str(day_rel[d]).replace("\\", "/")
            if rp.startswith("/") or ".." in rp.split("/"):
                raise RuntimeError(f"SZSE344 shard 相对路径非法: {rp!r}")
            safe_day_rel[d] = rp
    return (
        {
            "exchange": "XSHE",
            "columns": cols,
            "dates": kept_dates,
            "unlock_clock_ns": int(doc.get("unlock_clock_ns", OPENING_ANCHOR_SLOT_V5_NS)),
            "day_to_rel_shard_path": safe_day_rel,
            "day_to_sha256": {d: str(day_sha[d]) for d in kept_dates if d in day_sha},
        },
        {
            "max_date_boundary": max_date,
            "source_day_count": len(all_dates),
            "kept_day_count": len(kept_dates),
            "excluded_post_max_date_count": len(all_dates) - len(kept_dates),
            "column_count": len(cols),
        },
    )


def _select_dates(all_dates: list[str], mode: str) -> list[str]:
    dev_dates = [d for d in all_dates if "2024-01-02" <= d <= DEV_MAX_DATE]
    assert_dev_max_date(dev_dates, max_allowed=DEV_MAX_DATE, context="select_dates")
    if mode == "speed4d":
        return [d for d in dev_dates if d >= "2024-06-24"][:4]
    if mode == "l0_30d":
        picked = (
            [d for d in dev_dates if "2024-02-01" <= d <= "2024-02-20"][:8]
            + [d for d in dev_dates if "2024-04-15" <= d <= "2024-04-30"][:8]
            + [d for d in dev_dates if "2024-07-15" <= d <= "2024-07-31"][:7]
            + [d for d in dev_dates if "2024-09-24" <= d <= "2024-10-15"][:7]
        )
        return sorted(set(picked))
    return dev_dates


def _board_id_from_code_str(code: str, mkt: str) -> int:
    c = str(code).strip()
    if c.startswith(("688", "689")):
        return 1
    if c.startswith(("300", "301", "302")):
        return 3
    if mkt == "XSHG" or c.startswith(("600", "601", "603", "605")):
        return 0
    return 2


def _mid_with_limit_clamp(
    b: np.ndarray,
    a: np.ndarray,
    ld_px: np.ndarray,
    lu_px: np.ndarray,
) -> np.ndarray:
    """有效双边取中价；涨停空卖盘夹至涨停价、跌停空买盘夹至跌停价，防止锁板行变成 NaN 被静默丢弃。"""
    bf = np.asarray(b, dtype=np.float64)
    af = np.asarray(a, dtype=np.float64)
    two_ok = np.isfinite(bf) & np.isfinite(af) & (bf > 0.0) & (af >= bf)
    lu_ok = np.isfinite(lu_px) & (lu_px > 0.0)
    ld_ok = np.isfinite(ld_px) & (ld_px > 0.0)
    lock_up = (~two_ok) & lu_ok & np.isfinite(bf) & (bf >= lu_px - 1e-4) & ((~np.isfinite(af)) | (af <= 0.0))
    lock_dn = (~two_ok) & ld_ok & np.isfinite(af) & (af > 0.0) & (af <= ld_px + 1e-4) & ((~np.isfinite(bf)) | (bf <= 0.0))
    out = np.where(two_ok, 0.5 * (bf + af), np.nan)
    out = np.where(lock_up, lu_px, out)
    out = np.where(lock_dn, ld_px, out)
    return out


def _find_f54_and_prod_indices(legacy_cols: Sequence[str]) -> list[tuple[str, int, dict[str, int]]]:
    groups: list[tuple[str, int, dict[str, int]]] = []
    for side_tag in ("__side_buy__", "__side_sell__"):
        f54_idx = next(
            (i for i, c in enumerate(legacy_cols) if "f54_algo_union_strength" in c and side_tag in c),
            None,
        )
        if f54_idx is None:
            continue
        p_map: dict[str, int] = {}
        for k in range(91, 97):
            tag = f"f{k}_algo_"
            hit = next((i for i, c in enumerate(legacy_cols) if tag in c and side_tag in c), None)
            if hit is not None:
                p_map[f"{side_tag.strip('_')}_f{k}"] = hit
        if p_map:
            groups.append((side_tag.strip("_"), f54_idx, p_map))
    return groups


def _build_ext_calendar(s3: Any, cat: DevSealedCatalog, all_dates: Sequence[str]) -> list[str]:
    prev_dec_key = f"{S3_BARRA_PIT}/daily_ref/stock/2023-12.parquet"
    raw_dec = s3.get_large(prev_dec_key)
    dec_tbl = cat.read_parquet_bytes(raw_dec, columns=["date"], source_label=prev_dec_key, date_col="date")
    pre_dates = sorted({str(d)[:10] for d in dec_tbl["date"].to_pylist() if str(d)[:10] < all_dates[0]})
    if not pre_dates:
        raise RuntimeError(f"未能从 {prev_dec_key} 解析前置交易日")
    return [pre_dates[-1], *[str(d)[:10] for d in all_dates if str(d)[:10] <= DEV_MAX_DATE]]


def _load_daily_ref_unseal_tables(
    s3: Any,
    cat: DevSealedCatalog,
    dates: Sequence[str],
) -> dict[str, dict[str, Any]]:
    """加载权威日频涨跌停/开收盘/停牌并预计算真实跨日 F5 开板结算日与额外尾损。"""
    n_d = len(dates)
    d_to_i = {d: i for i, d in enumerate(dates)}
    months = sorted({d[:7] for d in dates})
    cols = ["date", "code", "open", "close", "limit_up", "limit_down", "is_suspended"]
    per_code: dict[str, dict[str, np.ndarray]] = {}

    def _alloc() -> dict[str, np.ndarray]:
        return {
            "open": np.full(n_d, np.nan, dtype=np.float64),
            "close": np.full(n_d, np.nan, dtype=np.float64),
            "lu": np.full(n_d, np.nan, dtype=np.float64),
            "ld": np.full(n_d, np.nan, dtype=np.float64),
            "susp": np.ones(n_d, dtype=bool),
        }

    for ym in months:
        key = f"{S3_BARRA_PIT}/daily_ref/stock/{ym}.parquet"
        raw = s3.get_large(key, missing=True)
        if raw is None:
            continue
        tbl = cat.read_parquet_bytes(raw, columns=cols, source_label=key, date_col="date")
        ds_col = [str(d)[:10] for d in tbl["date"].to_pylist()]
        cs_col = [str(c).split(".", 1)[0].zfill(6) for c in tbl["code"].to_pylist()]
        op = tbl["open"].to_numpy(zero_copy_only=False)
        cl = tbl["close"].to_numpy(zero_copy_only=False)
        lu = tbl["limit_up"].to_numpy(zero_copy_only=False)
        ld = tbl["limit_down"].to_numpy(zero_copy_only=False)
        su = tbl["is_suspended"].to_pylist()
        for i, d_s in enumerate(ds_col):
            di = d_to_i.get(d_s)
            if di is None:
                continue
            cs = cs_col[i]
            if not cs.startswith(("00", "30", "60", "688")):
                continue
            rec = per_code.get(cs)
            if rec is None:
                rec = _alloc()
                per_code[cs] = rec
            if op[i] is not None and math.isfinite(float(op[i])):
                rec["open"][di] = float(op[i])
            if cl[i] is not None and math.isfinite(float(cl[i])):
                rec["close"][di] = float(cl[i])
            if lu[i] is not None and math.isfinite(float(lu[i])) and float(lu[i]) > 0.0:
                rec["lu"][di] = float(lu[i])
            if ld[i] is not None and math.isfinite(float(ld[i])) and float(ld[i]) > 0.0:
                rec["ld"][di] = float(ld[i])
            rec["susp"][di] = True if (su[i] is None or bool(su[i])) else False

    out: dict[str, dict[str, Any]] = {}
    cens_day = n_d + 10
    for cs, rec in per_code.items():
        op = rec["open"]
        cl = rec["close"]
        lu = rec["lu"]
        ld = rec["ld"]
        su = rec["susp"]
        b_settle_di = np.full(n_d, cens_day, dtype=np.int64)
        b_tail_bp = np.full(n_d, np.nan, dtype=np.float64)
        s_settle_di = np.full(n_d, cens_day, dtype=np.int64)
        s_tail_bp = np.full(n_d, np.nan, dtype=np.float64)

        next_buy_open_di = cens_day
        next_sell_open_di = cens_day
        for di in range(n_d - 1, -1, -1):
            # 买先被锁跌停后的跨日开板结算日（开盘价严格脱离跌停且未停牌）
            b_settle_di[di] = next_buy_open_di
            if next_buy_open_di < n_d and math.isfinite(cl[di]) and cl[di] > 0.0 and math.isfinite(op[next_buy_open_di]) and op[next_buy_open_di] > 0.0:
                b_tail_bp[di] = max(0.0, (cl[di] / op[next_buy_open_di] - 1.0) * 1e4)
            # 卖先被锁涨停后的跨日开板结算日（开盘价严格低于涨停且未停牌）
            s_settle_di[di] = next_sell_open_di
            if next_sell_open_di < n_d and math.isfinite(cl[di]) and cl[di] > 0.0 and math.isfinite(op[next_sell_open_di]) and op[next_sell_open_di] > 0.0:
                s_tail_bp[di] = max(0.0, (op[next_sell_open_di] / cl[di] - 1.0) * 1e4)
            if (not su[di]) and math.isfinite(op[di]) and op[di] > 0.0:
                if (not math.isfinite(ld[di])) or op[di] > ld[di] + 1e-4:
                    next_buy_open_di = di
                if (not math.isfinite(lu[di])) or op[di] < lu[di] - 1e-4:
                    next_sell_open_di = di

        out[cs] = {
            "lu": lu,
            "ld": ld,
            "susp": su,
            "buy_settle_di": b_settle_di,
            "buy_tail_bp": b_tail_bp,
            "sell_settle_di": s_settle_di,
            "sell_tail_bp": s_tail_bp,
        }
    return out


def _load_w4_daily_lookup(
    s3: Any,
    cat: DevSealedCatalog,
    mkt: str,
    date_set: set[str],
) -> dict[str, tuple[dict[str, int], np.ndarray]]:
    key = f"{S3_W4_TRACK2}/daily_priors_w4_{mkt.lower()}.parquet"
    raw = s3.get_large(key)
    tbl = cat.read_parquet_bytes(raw, columns=["date", "code", *W4_DAILY_COLS], source_label=key, date_col="date")
    d_str_arr = pc.utf8_slice_codeunits(pc.cast(tbl["date"], pa.string()), 0, 10)
    keep_mask = pc.is_in(d_str_arr, value_set=pa.array(sorted(date_set), type=pa.string()))
    tbl = tbl.filter(keep_mask)
    if tbl.num_rows == 0:
        return {}
    dates_col = [str(d)[:10] for d in tbl["date"].to_pylist()]
    codes_col = [str(c).split(".", 1)[0].zfill(6) for c in tbl["code"].to_pylist()]
    mat = np.column_stack(
        [tbl[c].to_numpy(zero_copy_only=False).astype(np.float32, copy=False) for c in W4_DAILY_COLS]
    )
    grouped: dict[str, list[tuple[str, int]]] = {}
    for i, d_s in enumerate(dates_col):
        if d_s in date_set:
            grouped.setdefault(d_s, []).append((codes_col[i], i))
    out: dict[str, tuple[dict[str, int], np.ndarray]] = {}
    for d_s, pairs in grouped.items():
        idxs = np.array([p[1] for p in pairs], dtype=np.int64)
        c_map = {p[0]: loc for loc, p in enumerate(pairs)}
        out[d_s] = (c_map, mat[idxs])
    return out


def _load_sidecar_day_standalone(
    cache_dir: Path,
    day: str,
    expected_sha_map: Mapping[str, str],
    mkt_prefix_filter: tuple[str, ...],
    cat: DevSealedCatalog,
) -> tuple[list[str], dict[str, np.ndarray]]:
    """读取完全独立的 09:35:05 v5 全截面分片并校验 SHA-256 与三态 LOCF 契约。"""
    pq_path = cache_dir / f"{day}.parquet"
    if not pq_path.is_file():
        raise FileNotFoundError(f"缺少独立 09:35:05 v5 分片: {pq_path}")
    exp_sha = expected_sha_map.get(day)
    if exp_sha and _file_sha256(pq_path) != exp_sha:
        raise RuntimeError(f"09:35:05 分片 SHA-256 校验失败: {day}")
    tbl = cat.read_parquet(pq_path, columns=list(SIDECAR_REQUIRED_COLS), partition_date=day, date_col="date")
    dec = tbl["decision_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    av_max = tbl["max_feature_available_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    nx_av = tbl["entry_next_snap_avail_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    if not np.all(dec == OPENING_ANCHOR_SLOT_V5_NS):
        raise AssertionError(f"sidecar {day}: decision_at_ns != 09:35:05")
    if not np.all(av_max <= OPENING_ANCHOR_SLOT_V5_NS):
        raise AssertionError(f"sidecar {day}: max_feature_available_at_ns > 09:35:05")
    locf_min_ns = OPENING_ANCHOR_SLOT_V5_NS - 120 * 1_000_000_000
    max_nx_ns = OPENING_ANCHOR_SLOT_V5_NS + 60 * 1_000_000_000
    ok_nx = (nx_av == 0) | ((nx_av > OPENING_ANCHOR_SLOT_V5_NS) & (nx_av <= max_nx_ns)) | ((nx_av >= locf_min_ns) & (nx_av <= OPENING_ANCHOR_SLOT_V5_NS))
    if np.any(~ok_nx):
        raise AssertionError(f"sidecar {day}: entry_next_snap_avail_ns 违背三态契约")

    codes_all = [str(c).zfill(6) for c in tbl["code"].to_pylist()]
    keep_idx = np.array([i for i, cs in enumerate(codes_all) if cs.startswith(mkt_prefix_filter)], dtype=np.int64)
    kept_codes = [codes_all[int(i)] for i in keep_idx]
    arrs: dict[str, np.ndarray] = {}
    for col in SIDECAR_REQUIRED_COLS:
        if col in ("date", "code"):
            continue
        arrs[col] = tbl[col].to_numpy(zero_copy_only=False)[keep_idx]
    return kept_codes, arrs


def _load_single_market_full(
    *,
    mkt: str,
    dates: Sequence[str],
    s3: Any,
    cat: DevSealedCatalog,
    legacy_meta: dict[str, Any],
    ext_calendar: Sequence[str],
    daily_ref_unseal: Mapping[str, Mapping[str, Any]],
    open093505_cache_dir: Path,
    sidecar_sha_map: Mapping[str, str],
    industry_vocab: dict[str, int],
    code_vocab_global: dict[str, int],
) -> dict[str, Any]:
    """全量无截断加载单一市场（单块预分配 x_buf，无 day_x_slices 双份内存尖峰）。"""
    t0 = time.monotonic()
    assert_dev_max_date(dates, max_allowed=DEV_MAX_DATE, context=f"load_{mkt}")
    snap_prefix = S3_XSHE_SNAP_V4 if mkt == "XSHE" else S3_XSHG_SNAP_V4
    l2_prefix = S3_XSHE_L2_V3 if mkt == "XSHE" else S3_XSHG_L2_V3
    mkt_prefixes = ("00", "30") if mkt == "XSHE" else ("60", "688")
    legacy_cols: list[str] = list(legacy_meta["columns"])
    n_legacy = len(legacy_cols)

    # 1. Barra-17 + 申万行业（严格 <= T-1 交易日）
    conn = WenjieS3SSE340Barra17Connector(
        trading_calendar=ext_calendar,
        max_date=DEV_MAX_DATE,
        barra_s3_prefix=S3_BARRA_PIT,
        s3_getter=s3.get_large,
    )
    barra_df, _barra_audit = conn.load_barra17_and_sw_industry(
        target_dates=dates, market=mkt, fail_closed_halted_mode="raise"
    )
    barra_by_day: dict[str, tuple[dict[str, int], np.ndarray, np.ndarray]] = {}
    for d_s, g in barra_df.groupby("date", sort=True):
        cs = [str(x).zfill(6) for x in g["code"].tolist()]
        bmat = g[list(BARRA_17_STYLE_COLS)].to_numpy(dtype=np.float32, na_value=np.nan, copy=True)
        inds = np.empty(len(cs), dtype=np.int32)
        for i, ind_val in enumerate(g["industry"].tolist()):
            k_ind = str(ind_val) if ind_val is not None else "UNK"
            iid = industry_vocab.get(k_ind)
            if iid is None:
                iid = len(industry_vocab)
                industry_vocab[k_ind] = iid
            inds[i] = iid
        barra_by_day[str(d_s)[:10]] = ({c: i for i, c in enumerate(cs)}, bmat, inds)
    del barra_df

    # 2. Wave 4 Track 2 日频特征（w4_s8 严锁 >= 09:35:05 且原生 0x80）
    w4_daily_by_day = _load_w4_daily_lookup(s3, cat, mkt, set(dates))

    # 3. 构造完整白名单特征名并预留 5 个卖先非线性 ReLU 铰链列于末尾
    n_snap = len(BASE_SNAP_FEATURES)
    n_l2 = len(CUTOFF_L2_FEATURE_COLS) + 1
    n_barra = len(BARRA_17_STYLE_COLS)
    n_w4_d = len(W4_DAILY_COLS)
    n_w4_m = len(W4_MINUTE_COLS)
    base_feature_names: list[str] = [
        *BASE_SNAP_FEATURES,
        "drift_093500_to_093505_bp",
        *CUTOFF_L2_FEATURE_COLS,
        L2_PRE60S_VALID_MASK_COL,
        *BARRA_17_STYLE_COLS,
        *W4_DAILY_COLS,
        *W4_MINUTE_COLS,
        *legacy_cols,
    ]
    n_base = len(base_feature_names)
    f54_groups = _find_f54_and_prod_indices(legacy_cols)
    unbound_names: list[str] = []
    for _sname, _f54i, pmap in f54_groups:
        for pk in sorted(pmap.keys()):
            unbound_names.append(f"unbound__{pk}")
    extra_a_buy_names: list[str] = [
        *unbound_names,
        *[f"trait20__{c}" for c in TRAIT_SURPRISE_COLS],
        *[f"sur20__{c}" for c in TRAIT_SURPRISE_COLS],
        "overnight_ind_resid_gap_rev_bp",
        "signed_impact_elasticity_1m",
        "depth_l10_asym",
        "sell_exhaustion_score",
    ]
    sell_hinge_names: list[str] = [f"sell_pos_hinge__{c}" for c in SELL_HINGE_SOURCE_COLS]
    n_track_a_buy = n_base + len(extra_a_buy_names)
    n_total_cols = n_track_a_buy + len(sell_hinge_names)
    all_feature_names = [*base_feature_names, *extra_a_buy_names, *sell_hinge_names]
    assert_no_post_entry_depth_leakage(all_feature_names)
    assert_feature_columns_whitelist_and_blacklist(all_feature_names, whitelist=set(all_feature_names))

    next_cid_map = {"XSHE": 0, "XSHG": 100_000}
    for cs, cid in code_vocab_global.items():
        if 0 <= cid < 100_000 and cid >= next_cid_map["XSHE"]:
            next_cid_map["XSHE"] = cid + 1
        elif 100_000 <= cid < 200_000 and cid >= next_cid_map["XSHG"]:
            next_cid_map["XSHG"] = cid + 1

    # 4. 单块预分配 x_buf（仅在偶发超出时扩充，彻底消除 day_x_slices 与 x_full 并存双倍峰值）
    init_cap = max(65_536, len(dates) * (36_000 if mkt == "XSHE" else 28_800))
    x_buf = np.empty((init_cap, n_total_cols), dtype=np.float32)
    cur_row = 0

    meta_lists: dict[str, list[np.ndarray]] = {
        k: []
        for k in (
            "day_idx", "code_idx", "board_id", "industry_id", "decision_ns", "slot_id",
            "state_flags", "exit_lock_flags", "has_leg_code", "is_locf_book",
            "mid_px", "bid1_px", "ask1_px", "d10_ask_rmb", "d10_bid_rmb",
            "turnover_1m", "turnover_3m", "lu_px", "ld_px", "has_limits",
            "en_buy_px", "en_sell_px", "en_buy_sw_bp", "en_sell_sw_bp", "en_1m_vwap",
            "log_seg_ret_bp", "cum_simple_ret_bp",
            "exit5_bid", "exit5_ask", "exit5_bsw", "exit5_ssw",
            "exit15_bid", "exit15_ask", "exit15_bsw", "exit15_ssw",
            "exit60_bid", "exit60_ask", "exit60_bsw", "exit60_ssw",
            "close_bid", "close_ask", "open_gap_bp",
            "buy_settle_di", "buy_tail_bp", "sell_settle_di", "sell_tail_bp",
        )
    }

    idx_off_snap = 0
    idx_off_drift = n_snap
    idx_off_l2 = idx_off_drift + 1
    idx_off_barra = idx_off_l2 + n_l2
    idx_off_w4d = idx_off_barra + n_barra
    idx_off_w4m = idx_off_w4d + n_w4_d
    idx_off_leg = idx_off_w4m + n_w4_m
    s8_local_idx = list(W4_DAILY_COLS).index("w4_s8_t1_gain_overhang_x_gap_exhaustion")

    tls = threading.local()

    def _fetch_day_blobs(day: str) -> tuple[str, bytes, bytes, bytes, bytes, bytes | None]:
        cli = getattr(tls, "s3", None)
        if cli is None:
            cli = make_wave4_readonly_s3(None, bucket="wenjie", max_bytes=256 * 1024 * 1024)
            tls.s3 = cli
        b_snap = cli.get_large(f"{snap_prefix}/{day}.parquet")
        b_l2 = cli.get_large(f"{l2_prefix}/{day}.parquet")
        b_w4m = cli.get_large(f"{S3_W4_TRACK2}/minute_features_w4_{mkt.lower()}/{day}.parquet")
        b_rcpt: bytes | None = None
        if mkt == "XSHE":
            rel = legacy_meta["day_to_rel_shard_path"][day]
            b_leg = cli.get_large(f"{S3_SZSE344_PREFIX}/{rel}")
        else:
            b_leg = cli.get_large(legacy_meta["day_to_s3_shard_key"][day])
            b_rcpt = cli.get_large(legacy_meta["day_to_s3_receipt_key"][day])
        return day, b_snap, b_l2, b_w4m, b_leg, b_rcpt

    batch_sz = 8
    with ThreadPoolExecutor(max_workers=6) as pool:
        for b0 in range(0, len(dates), batch_sz):
            b_days = list(dates[b0 : b0 + batch_sz])
            for rel_i, (d_s, b_snap, b_l2, b_w4m, b_leg, b_rcpt) in enumerate(pool.map(_fetch_day_blobs, b_days)):
                di = b0 + rel_i
                if mkt == "XSHG":
                    if b_rcpt is None:
                        raise FileNotFoundError(f"SSE340 receipt 缺失: {d_s}")
                    rcpt_doc = json.loads(b_rcpt.decode("utf-8"))
                    p_arts = [a for a in rcpt_doc.get("artifacts", ()) if a.get("role") == "panel"]
                    if len(p_arts) != 1 or sha256(b_leg).hexdigest() != str(p_arts[0]["sha256"]):
                        raise RuntimeError(f"SSE340 receipt SHA-256 校验失败: {d_s}")
                else:
                    exp_sz_sha = legacy_meta.get("day_to_sha256", {}).get(d_s)
                    if exp_sz_sha and sha256(b_leg).hexdigest() != exp_sz_sha:
                        raise RuntimeError(f"SZSE344 shard SHA-256 校验失败: {d_s}")

                snap_tbl = cat.read_parquet_bytes(b_snap, source_label=f"{snap_prefix}/{d_s}.parquet")
                dec_all = snap_tbl["decision_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
                # 排除 Snap v4 内已有的精确 09:35:05 行，确保与独立 09:35:05 v5 分片拼接零重复
                keep_m = (
                    np.isin(dec_all, list(KEEP_GRID_TIMES_NS))
                    | ((dec_all > OPENING_ANCHOR_SLOT_V5_NS) & (dec_all <= 34_560_000_000_000))
                ) & (dec_all != OPENING_ANCHOR_SLOT_V5_NS)
                rows_keep = np.flatnonzero(keep_m)
                sub = snap_tbl.take(pa.array(rows_keep, type=pa.int64()))
                n_sub = sub.num_rows
                if n_sub == 0:
                    continue

                codes_sub = [str(c).zfill(6) for c in sub["code"].to_pylist()]
                slots_sub = sub["slot_id"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
                dec_sub = sub["decision_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
                flags_sub = sub["state_flags"].to_numpy(zero_copy_only=False).astype(np.uint8, copy=False)
                elf_sub = sub["exit_lock_flags"].to_numpy(zero_copy_only=False).astype(np.uint32, copy=False)

                row_3500_by_code: dict[str, int] = {}
                for i, cs in enumerate(codes_sub):
                    if dec_sub[i] == 34_500_000_000_000:
                        row_3500_by_code[cs] = i

                # 独立 09:35:05 v5 全截面分片（零从 09:35:00 继承执行/标签/0x80！）
                sc_codes, sc_arrs = _load_sidecar_day_standalone(
                    open093505_cache_dir, d_s, sidecar_sha_map, mkt_prefixes, cat
                )
                n_sc = len(sc_codes)
                n_tot = n_sub + n_sc

                # L2 v3 连接：原 sub 走精确 (code, decision_at_ns)，独立 sidecar 行走 <= 09:35:00 因果 L2
                l2_tbl = cat.read_parquet_bytes(b_l2, source_label=f"{l2_prefix}/{d_s}.parquet")
                l2_sub_mat, l2_sub_vm = _join_l2_by_code_decision_ns(
                    np.asarray(codes_sub, dtype=object), dec_sub, l2_tbl
                )
                l2_mat = np.full((n_tot, len(CUTOFF_L2_FEATURE_COLS)), np.nan, dtype=np.float32)
                l2_vm = np.zeros(n_tot, dtype=np.float32)
                l2_mat[:n_sub] = l2_sub_mat
                l2_vm[:n_sub] = l2_sub_vm
                for j, cs in enumerate(sc_codes):
                    ri35 = row_3500_by_code.get(cs)
                    if ri35 is not None:
                        l2_mat[n_sub + j] = l2_sub_mat[ri35]
                        l2_vm[n_sub + j] = l2_sub_vm[ri35]
                del l2_tbl, l2_sub_mat, l2_sub_vm

                codes_tot = codes_sub + sc_codes
                dec_tot = np.empty(n_tot, dtype=np.int64)
                dec_tot[:n_sub] = dec_sub
                dec_tot[n_sub:] = OPENING_ANCHOR_SLOT_V5_NS
                slot_tot = np.empty(n_tot, dtype=np.int64)
                slot_tot[:n_sub] = slots_sub
                slot_tot[n_sub:] = OPENING_ANCHOR_SLOT_V5_ID
                flags_tot = np.empty(n_tot, dtype=np.uint8)
                flags_tot[:n_sub] = flags_sub
                flags_tot[n_sub:] = sc_arrs["state_flags"].astype(np.uint8, copy=False)
                for j, cs in enumerate(sc_codes):
                    ri35 = row_3500_by_code.get(cs)
                    if ri35 is not None and (int(flags_sub[ri35]) & FLAG_IS_ST):
                        flags_tot[n_sub + j] |= np.uint8(FLAG_IS_ST)
                elf_tot = np.empty(n_tot, dtype=np.uint32)
                elf_tot[:n_sub] = elf_sub
                elf_tot[n_sub:] = sc_arrs["exit_lock_flags"].astype(np.uint32, copy=False)
                locf_tot = np.zeros(n_tot, dtype=np.uint8)
                locf_tot[n_sub:] = sc_arrs["is_locf_resting_book"].astype(np.uint8, copy=False)

                # W4 分钟特征严格因果对齐（grid == / wakeup & sidecar backward <= 90s）
                w4m_tbl = cat.read_parquet_bytes(b_w4m, source_label=f"w4m/{d_s}")
                is_grid_tot = np.isin(dec_tot, list(KEEP_GRID_TIMES_NS))
                w4m_mat, _ab, _af, _w4ma = _vectorized_align_minute_table(
                    dec_codes=np.asarray(codes_tot, dtype=object),
                    dec_ns=dec_tot,
                    dec_is_grid=is_grid_tot,
                    min_table=w4m_tbl,
                    feat_cols=W4_MINUTE_COLS,
                    day_str=d_s,
                    spot_check_fn_enabled=False,
                    enforce_same_half_day=True,
                    max_staleness_ns=DEFAULT_W4_MINUTE_MAX_STALENESS_NS,
                )
                del w4m_tbl

                def _cat_col(
                    cname: str,
                    sub_tbl: pa.Table = sub,
                    sc_map: dict[str, np.ndarray] = sc_arrs,
                    n_t: int = n_tot,
                    n_s: int = n_sub,
                ) -> np.ndarray:
                    a = sub_tbl[cname].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                    b = sc_map[cname].astype(np.float32, copy=False)
                    out_c = np.empty(n_t, dtype=np.float32)
                    out_c[:n_s] = a
                    out_c[n_s:] = b
                    return out_c

                # 权威日频涨跌停与跨日 F5 开板结算（无涨跌幅日 has_limits=False，避免负跌停价）
                lu_px = np.full(n_tot, np.nan, dtype=np.float64)
                ld_px = np.full(n_tot, np.nan, dtype=np.float64)
                has_lim = np.zeros(n_tot, dtype=bool)
                b_sdi = np.full(n_tot, len(dates) + 10, dtype=np.int64)
                b_tbp = np.full(n_tot, np.nan, dtype=np.float64)
                s_sdi = np.full(n_tot, len(dates) + 10, dtype=np.int64)
                s_tbp = np.full(n_tot, np.nan, dtype=np.float64)
                for i, cs in enumerate(codes_tot):
                    r_u = daily_ref_unseal.get(cs)
                    if r_u is not None:
                        lv_u = float(r_u["lu"][di])
                        lv_d = float(r_u["ld"][di])
                        if math.isfinite(lv_u) and math.isfinite(lv_d) and lv_u > 0.0 and lv_d > 0.0 and lv_u >= lv_d:
                            lu_px[i] = lv_u
                            ld_px[i] = lv_d
                            has_lim[i] = True
                        b_sdi[i] = int(r_u["buy_settle_di"][di])
                        b_tbp[i] = float(r_u["buy_tail_bp"][di])
                        s_sdi[i] = int(r_u["sell_settle_di"][di])
                        s_tbp[i] = float(r_u["sell_tail_bp"][di])

                bid1 = _cat_col("pre_bid1")
                ask1 = _cat_col("pre_ask1")
                mid0 = _mid_with_limit_clamp(bid1, ask1, ld_px, lu_px)
                d10_ask = _cat_col("pre_d10_ask_rmb")
                d10_bid = _cat_col("pre_d10_bid_rmb")
                t1m = _cat_col("turnover_1m_rmb")
                t3m = _cat_col("turnover_3m_rmb")
                en_ask = _cat_col("entry_next_snap_ask1")
                en_bid = _cat_col("entry_next_snap_bid1")
                en_bsw = np.nan_to_num(_cat_col("entry_buy_sweep_extra_bp"), nan=0.0)
                en_ssw = np.nan_to_num(_cat_col("entry_sell_sweep_extra_bp"), nan=0.0)
                en_vwap = _cat_col("entry_1m_vwap")
                open_gap = _cat_col("open_gap_rclock_bp")

                e5_b = _cat_col("exit_5m_bid1")
                e5_a = _cat_col("exit_5m_ask1")
                e5_bsw = np.nan_to_num(_cat_col("exit_5m_next_buy_sweep_extra_bp"), nan=0.0)
                e5_ssw = np.nan_to_num(_cat_col("exit_5m_next_sell_sweep_extra_bp"), nan=0.0)
                e15_b = _cat_col("exit_15m_bid1")
                e15_a = _cat_col("exit_15m_ask1")
                e15_bsw = np.nan_to_num(_cat_col("exit_15m_next_buy_sweep_extra_bp"), nan=0.0)
                e15_ssw = np.nan_to_num(_cat_col("exit_15m_next_sell_sweep_extra_bp"), nan=0.0)
                e60_b = _cat_col("exit_60m_bid1")
                e60_a = _cat_col("exit_60m_ask1")
                e60_bsw = np.nan_to_num(_cat_col("exit_60m_next_buy_sweep_extra_bp"), nan=0.0)
                e60_ssw = np.nan_to_num(_cat_col("exit_60m_next_sell_sweep_extra_bp"), nan=0.0)
                ec_b = _cat_col("close_1456_bid1")
                ec_a = _cat_col("close_1456_ask1")

                m5 = _mid_with_limit_clamp(e5_b, e5_a, ld_px, lu_px)
                m15 = _mid_with_limit_clamp(e15_b, e15_a, ld_px, lu_px)
                m60 = _mid_with_limit_clamp(e60_b, e60_a, ld_px, lu_px)
                mc = _mid_with_limit_clamp(ec_b, ec_a, ld_px, lu_px)

                # 精确可加对数分段收益（供 M2）+ 精确复利累计简单收益（供 M4 结算）
                log0 = np.where((mid0 > 0) & (m5 > 0), np.log(m5 / mid0) * 1e4, np.nan)
                log1 = np.where((m5 > 0) & (m15 > 0), np.log(m15 / m5) * 1e4, np.nan)
                log2 = np.where((m15 > 0) & (m60 > 0), np.log(m60 / m15) * 1e4, np.nan)
                log3 = np.where((m60 > 0) & (mc > 0), np.log(mc / m60) * 1e4, np.nan)
                log_seg_mat = np.column_stack([log0, log1, log2, log3]).astype(np.float32)

                sim_mat = np.column_stack([
                    np.where((mid0 > 0) & (m5 > 0), (m5 / mid0 - 1.0) * 1e4, np.nan),
                    np.where((mid0 > 0) & (m15 > 0), (m15 / mid0 - 1.0) * 1e4, np.nan),
                    np.where((mid0 > 0) & (m60 > 0), (m60 / mid0 - 1.0) * 1e4, np.nan),
                    np.where((mid0 > 0) & (mc > 0), (mc / mid0 - 1.0) * 1e4, np.nan),
                ]).astype(np.float32)

                # 按需动态扩容单块 x_buf（常态下零 realloc）
                if cur_row + n_tot > x_buf.shape[0]:
                    new_cap = max(cur_row + n_tot, int(x_buf.shape[0] * 1.08))
                    new_buf = np.empty((new_cap, n_total_cols), dtype=np.float32)
                    new_buf[:cur_row] = x_buf[:cur_row]
                    x_buf = new_buf

                x_day = x_buf[cur_row : cur_row + n_tot, :n_base]
                x_day.fill(np.nan)
                for j, cname in enumerate(BASE_SNAP_FEATURES):
                    x_day[:, idx_off_snap + j] = _cat_col(cname)
                for j, cs in enumerate(sc_codes):
                    ri35 = row_3500_by_code.get(cs)
                    if ri35 is not None and mid0[ri35] > 0.0 and mid0[n_sub + j] > 0.0:
                        x_day[n_sub + j, idx_off_drift] = float((mid0[n_sub + j] / mid0[ri35] - 1.0) * 1e4)
                x_day[:, idx_off_l2 : idx_off_l2 + len(CUTOFF_L2_FEATURE_COLS)] = l2_mat
                x_day[:, idx_off_l2 + len(CUTOFF_L2_FEATURE_COLS)] = l2_vm

                ind_tot = np.full(n_tot, -1, dtype=np.int32)
                b_entry = barra_by_day.get(d_s)
                if b_entry is not None:
                    b_map, b_mat, b_inds = b_entry
                    for i, cs in enumerate(codes_tot):
                        ri = b_map.get(cs)
                        if ri is not None:
                            x_day[i, idx_off_barra : idx_off_barra + n_barra] = b_mat[ri]
                            ind_tot[i] = b_inds[ri]

                w4d_entry = w4_daily_by_day.get(d_s)
                unlocked = (dec_tot >= OPENING_ANCHOR_SLOT_V5_NS) & ((flags_tot & FLAG_OPEN5M_RCLOCK_TIMELY) != 0)
                if w4d_entry is not None:
                    w_map, w_mat = w4d_entry
                    for i, cs in enumerate(codes_tot):
                        ri = w_map.get(cs)
                        if ri is not None:
                            x_day[i, idx_off_w4d : idx_off_w4d + n_w4_d] = w_mat[ri]
                            if not unlocked[i]:
                                x_day[i, idx_off_w4d + s8_local_idx] = np.nan
                x_day[:, idx_off_w4m : idx_off_w4m + n_w4_m] = w4m_mat

                leg_tbl = cat.read_parquet_bytes(
                    b_leg, columns=["code", *legacy_cols], source_label=f"{mkt}_legacy/{d_s}"
                )
                leg_codes = [str(c).zfill(6) for c in leg_tbl["code"].to_pylist()]
                leg_map = {c: i for i, c in enumerate(leg_codes)}
                leg_mat = np.column_stack(
                    [leg_tbl[c].to_numpy(zero_copy_only=False).astype(np.float32, copy=False) for c in legacy_cols]
                )
                del leg_tbl
                has_leg_code = np.zeros(n_tot, dtype=bool)
                leg_hit_r: list[int] = []
                leg_hit_src: list[int] = []
                for ri in np.flatnonzero(unlocked).tolist():
                    li = leg_map.get(codes_tot[ri])
                    if li is not None:
                        has_leg_code[ri] = True
                        leg_hit_r.append(ri)
                        leg_hit_src.append(li)
                if leg_hit_r:
                    x_day[np.asarray(leg_hit_r, dtype=np.int64), idx_off_leg : idx_off_leg + n_legacy] = leg_mat[
                        np.asarray(leg_hit_src, dtype=np.int64)
                    ]
                del leg_mat

                c_idx = np.empty(n_tot, dtype=np.int64)
                b_arr = np.empty(n_tot, dtype=np.uint8)
                for i, cs in enumerate(codes_tot):
                    cid = code_vocab_global.get(cs)
                    if cid is None:
                        cid = next_cid_map[mkt]
                        next_cid_map[mkt] = cid + 1
                        code_vocab_global[cs] = cid
                    c_idx[i] = cid
                    b_arr[i] = _board_id_from_code_str(cs, mkt)

                cur_row += n_tot
                meta_lists["day_idx"].append(np.full(n_tot, di, dtype=np.int64))
                meta_lists["code_idx"].append(c_idx)
                meta_lists["board_id"].append(b_arr)
                meta_lists["industry_id"].append(ind_tot)
                meta_lists["decision_ns"].append(dec_tot)
                meta_lists["slot_id"].append(slot_tot)
                meta_lists["state_flags"].append(flags_tot)
                meta_lists["exit_lock_flags"].append(elf_tot)
                meta_lists["has_leg_code"].append(has_leg_code)
                meta_lists["is_locf_book"].append(locf_tot)
                meta_lists["mid_px"].append(mid0.astype(np.float32))
                meta_lists["bid1_px"].append(bid1)
                meta_lists["ask1_px"].append(ask1)
                meta_lists["d10_ask_rmb"].append(d10_ask)
                meta_lists["d10_bid_rmb"].append(d10_bid)
                meta_lists["turnover_1m"].append(t1m)
                meta_lists["turnover_3m"].append(t3m)
                meta_lists["lu_px"].append(lu_px.astype(np.float32))
                meta_lists["ld_px"].append(ld_px.astype(np.float32))
                meta_lists["has_limits"].append(has_lim)
                meta_lists["en_buy_px"].append(en_ask)
                meta_lists["en_sell_px"].append(en_bid)
                meta_lists["en_buy_sw_bp"].append(en_bsw)
                meta_lists["en_sell_sw_bp"].append(en_ssw)
                meta_lists["en_1m_vwap"].append(en_vwap)
                meta_lists["log_seg_ret_bp"].append(log_seg_mat)
                meta_lists["cum_simple_ret_bp"].append(sim_mat)
                meta_lists["exit5_bid"].append(e5_b)
                meta_lists["exit5_ask"].append(e5_a)
                meta_lists["exit5_bsw"].append(e5_bsw)
                meta_lists["exit5_ssw"].append(e5_ssw)
                meta_lists["exit15_bid"].append(e15_b)
                meta_lists["exit15_ask"].append(e15_a)
                meta_lists["exit15_bsw"].append(e15_bsw)
                meta_lists["exit15_ssw"].append(e15_ssw)
                meta_lists["exit60_bid"].append(e60_b)
                meta_lists["exit60_ask"].append(e60_a)
                meta_lists["exit60_bsw"].append(e60_bsw)
                meta_lists["exit60_ssw"].append(e60_ssw)
                meta_lists["close_bid"].append(ec_b)
                meta_lists["close_ask"].append(ec_a)
                meta_lists["open_gap_bp"].append(open_gap)
                meta_lists["buy_settle_di"].append(b_sdi)
                meta_lists["buy_tail_bp"].append(b_tbp.astype(np.float32))
                meta_lists["sell_settle_di"].append(s_sdi)
                meta_lists["sell_tail_bp"].append(s_tbp.astype(np.float32))
                del snap_tbl, sub, b_snap, b_l2, b_w4m, b_leg, b_rcpt

    total_rows = cur_row
    x_full = x_buf[:total_rows]

    out: dict[str, Any] = {
        "market": mkt,
        "dates": list(dates),
        "n_rows": total_rows,
        "n_base_cols": n_base,
        "n_track_a_buy_cols": n_track_a_buy,
        "n_total_cols": n_total_cols,
        "n_legacy_cols": n_legacy,
        "base_feature_names": base_feature_names,
        "all_feature_names": all_feature_names,
        "x_full": x_full,
    }
    for k in list(meta_lists.keys()):
        arr_list = meta_lists.pop(k)
        if k in ("log_seg_ret_bp", "cum_simple_ret_bp"):
            out[k] = np.vstack(arr_list).astype(np.float32, copy=False)
        elif k in ("day_idx", "code_idx", "board_id", "industry_id", "decision_ns", "slot_id", "state_flags", "exit_lock_flags", "has_leg_code", "is_locf_book", "has_limits", "buy_settle_di", "sell_settle_di"):
            out[k] = np.concatenate(arr_list)
        else:
            out[k] = np.concatenate(arr_list).astype(np.float32, copy=False)
        del arr_list
    del meta_lists

    # 原地平静零态分离（仅在解锁、双边有效、未停牌且确实有该日老因子分片行时补 0.0）
    buy_ok, sell_ok = detect_valid_two_sided_book(
        out["bid1_px"], out["ask1_px"], np.ones(total_rows), np.ones(total_rows),
        np.where(out["has_limits"], out["lu_px"], np.inf),
        np.where(out["has_limits"], out["ld_px"], 0.0),
    )
    is_halted = (out["state_flags"] & 4) != 0
    unlocked_all = (out["decision_ns"] >= OPENING_ANCHOR_SLOT_V5_NS) & ((out["state_flags"] & FLAG_OPEN5M_RCLOCK_TIMELY) != 0)
    calm_fill_ok = unlocked_all & (~is_halted) & buy_ok & sell_ok & out["has_leg_code"]
    if np.any(calm_fill_ok):
        for ci in range(idx_off_leg, idx_off_leg + n_legacy):
            col_v = x_full[:, ci]
            fm = calm_fill_ok & np.isnan(col_v)
            if np.any(fm):
                col_v[fm] = 0.0
    if np.any(~unlocked_all):
        x_full[~unlocked_all, idx_off_leg : idx_off_leg + n_legacy] = np.nan
        x_full[~unlocked_all, idx_off_w4d + s8_local_idx] = np.nan

    # 填充 Track A 增强列 [n_base : n_track_a_buy]
    wr_c = n_base
    for _sname, f54i, pmap in f54_groups:
        anc = x_full[:, idx_off_leg + f54i]
        p_dict = {pk: x_full[:, idx_off_leg + p_idx] for pk, p_idx in pmap.items()}
        ub = unbind_multiplicative_factors(anc, p_dict)
        for j, nm in enumerate(ub.names):
            if nm.startswith("unbound__"):
                x_full[:, wr_c] = ub.features[:, j]
                wr_c += 1
    for cname in TRAIT_SURPRISE_COLS:
        ci = BASE_SNAP_FEATURES.index(cname)
        tr_c, sur_c = decompose_trait_and_surprise(
            x_full[:, idx_off_snap + ci], out["day_idx"], out["code_idx"], out["slot_id"], lookback_days=20, min_hist_days=3
        )
        x_full[:, wr_c] = tr_c.astype(np.float32)
        x_full[:, wr_c + 1] = sur_c.astype(np.float32)
        wr_c += 2

    # 隔夜行业残差跳空（动态行业步长，防 >1000 行业碰撞）
    og = out["open_gap_bp"]
    d_arr = out["day_idx"]
    ind_arr = out["industry_id"]
    ind_stride = max(1000, len(industry_vocab) + 1)
    resid_gap = np.full(total_rows, np.nan, dtype=np.float32)
    m_3500 = (out["decision_ns"] == 34_500_000_000_000) & np.isfinite(og) & (ind_arr >= 0)
    if np.any(m_3500):
        ind_tot_keys = d_arr * ind_stride + np.maximum(0, ind_arr)
        key_max = int(np.max(ind_tot_keys)) + 1
        sum_k = np.bincount(ind_tot_keys[m_3500], weights=og[m_3500], minlength=key_max)
        cnt_k = np.bincount(ind_tot_keys[m_3500], minlength=key_max)
        has_mu = np.isfinite(og) & (ind_arr >= 0) & (cnt_k[ind_tot_keys] >= 2)
        if np.any(has_mu):
            resid_gap[has_mu] = (-(og[has_mu] - sum_k[ind_tot_keys[has_mu]] / cnt_k[ind_tot_keys[has_mu]])).astype(np.float32)
    x_full[:, wr_c] = resid_gap
    wr_c += 1

    # 有符号条件冲击弹性 + 十档深度非对称 + 卖先买盘力竭分
    ret1m = x_full[:, idx_off_snap + BASE_SNAP_FEATURES.index("ret_1m_bp")].astype(np.float64)
    fl_s = x_full[:, idx_off_snap + BASE_SNAP_FEATURES.index("snap_flow_signed_60s")].astype(np.float64)
    abs_fl = np.maximum(0.1, np.abs(np.nan_to_num(fl_s, nan=0.0)))
    x_full[:, wr_c] = np.where(np.isfinite(fl_s), np.clip(np.abs(ret1m) / abs_fl, 0.0, 200.0), np.nan).astype(np.float32)
    wr_c += 1
    bd = np.maximum(0.0, np.nan_to_num(out["d10_bid_rmb"], nan=0.0))
    ad = np.maximum(0.0, np.nan_to_num(out["d10_ask_rmb"], nan=0.0))
    x_full[:, wr_c] = ((bd - ad) / np.maximum(1.0, bd + ad)).astype(np.float32)
    wr_c += 1
    uw = np.nan_to_num(x_full[:, idx_off_snap + BASE_SNAP_FEATURES.index("rclock_5m_upper_wick_ratio")], nan=0.0)
    rf = np.nan_to_num(x_full[:, idx_off_w4m + list(W4_MINUTE_COLS).index("w4_s5_intraday_high_retest_fail_count")], nan=0.0)
    lbd = np.nan_to_num(-fl_s, nan=0.0)
    br = np.nan_to_num(-x_full[:, idx_off_w4m + list(W4_MINUTE_COLS).index("w4_s7_concept_and_market_limit_up_breadth_loo")], nan=0.0)
    lu_for_ban = np.where(out["has_limits"], out["lu_px"], np.inf)
    sell_score, sell_limit_ban = compute_sell_exhaustion_score_with_limit_ban(
        upper_wick_ratio=uw,
        retest_fail_count=rf,
        large_buy_decay=lbd,
        sector_limit_up_breadth_drop=br,
        mid_px=out["mid_px"],
        limit_up_px=lu_for_ban,
        min_dist_to_limit_up_bp=150.0,
    )
    x_full[:, wr_c] = sell_score.astype(np.float32)
    wr_c += 1
    assert wr_c == n_track_a_buy

    # 填充 5 个卖先非线性 ReLU 铰链列 [n_track_a_buy : n_total_cols]
    for src_nm in SELL_HINGE_SOURCE_COLS:
        if src_nm in W4_MINUTE_COLS:
            src_col = x_full[:, idx_off_w4m + list(W4_MINUTE_COLS).index(src_nm)]
        else:
            src_col = x_full[:, idx_off_snap + BASE_SNAP_FEATURES.index(src_nm)]
        x_full[:, wr_c] = np.where(np.isfinite(src_col), np.maximum(0.0, src_col), np.nan).astype(np.float32)
        wr_c += 1
    assert wr_c == n_total_cols

    out["sell_limit_ban"] = sell_limit_ban
    out["valid_book"] = buy_ok | sell_ok
    out["is_halted"] = is_halted
    out["is_st"] = (out["state_flags"] & 2) != 0
    out["prior_sigma_bp"] = compute_causal_stock_slot_sigma_bp(
        out["log_seg_ret_bp"][:, 0], out["day_idx"], out["code_idx"], out["slot_id"], out["board_id"], lookback_days=20
    )
    out["turn_surge_col"] = x_full[:, idx_off_snap + BASE_SNAP_FEATURES.index("rclock_5m_turn_surge_ratio")].copy()
    out["load_seconds"] = round(time.monotonic() - t0, 2)
    gc.collect()
    pa.default_memory_pool().release_unused()
    return out


def detect_position_exit_locks(
    *,
    valid_book: np.ndarray,
    exit_lock_flags: np.ndarray,
    has_limits: np.ndarray,
    ld_px: np.ndarray,
    lu_px: np.ndarray,
    exit_bids: Sequence[np.ndarray],
    exit_asks: Sequence[np.ndarray],
) -> tuple[np.ndarray, np.ndarray]:
    """Return (lock_buy_first_h, lock_sell_first_h) exit-lock masks across the 4 horizons.

    Exiting a BUY_FIRST (long) position sells into the BID, so it is blocked by
    SELL-lock bits (empty BID / limit-down). Exiting a SELL_FIRST (short) position
    buys from the ASK, so it is blocked by BUY-lock bits (empty ASK / limit-up).
    """
    vb = np.asarray(valid_book, dtype=bool)
    elf = np.asarray(exit_lock_flags, dtype=np.uint32)
    hl = np.asarray(has_limits, dtype=bool)
    ld = np.asarray(ld_px, dtype=np.float64)
    lu = np.asarray(lu_px, dtype=np.float64)

    lock_buy_first_rows: list[np.ndarray] = []
    lock_sell_first_rows: list[np.ndarray] = []
    for h_i in range(4):
        b_arr = np.asarray(exit_bids[h_i], dtype=np.float64)
        a_arr = np.asarray(exit_asks[h_i], dtype=np.float64)
        lock_buy_first_rows.append(
            vb
            & (
                ((elf & np.uint32(_LONG_EXIT_SELL_LOCK_BITS[h_i])) != 0)
                | (~np.isfinite(b_arr))
                | (b_arr <= 0.0)
                | (hl & (b_arr <= ld + 1e-4))
            )
        )
        lock_sell_first_rows.append(
            vb
            & (
                ((elf & np.uint32(_SHORT_EXIT_BUY_LOCK_BITS[h_i])) != 0)
                | (~np.isfinite(a_arr))
                | (a_arr <= 0.0)
                | (hl & (a_arr >= lu - 1e-4))
            )
        )
    return np.vstack(lock_buy_first_rows), np.vstack(lock_sell_first_rows)


def check_passive_fill_3s_vec(
    *,
    is_buy_first: np.ndarray,
    bid1: np.ndarray,
    ask1: np.ndarray,
    en_buy_px: np.ndarray,
    en_sell_px: np.ndarray,
    t1m_rmb: np.ndarray,
    d10_bid_rmb: np.ndarray,
    d10_ask_rmb: np.ndarray,
    is_locf_book: np.ndarray,
    order_notional_rmb: float = 50_000.0,
) -> np.ndarray:
    """Discrete 3s passive-post fill rule: strict price-through or fresh queue depletion."""
    b1 = np.asarray(bid1, dtype=np.float64)
    a1 = np.asarray(ask1, dtype=np.float64)
    eb = np.asarray(en_buy_px, dtype=np.float64)
    es = np.asarray(en_sell_px, dtype=np.float64)
    locf = np.asarray(is_locf_book, dtype=bool)
    t3s = np.maximum(0.0, np.nan_to_num(np.asarray(t1m_rmb, dtype=np.float64), nan=0.0)) / 20.0
    db = np.maximum(0.0, np.nan_to_num(np.asarray(d10_bid_rmb, dtype=np.float64), nan=0.0))
    da = np.maximum(0.0, np.nan_to_num(np.asarray(d10_ask_rmb, dtype=np.float64), nan=0.0))

    b_thru = (
        (~locf)
        & np.isfinite(b1)
        & (b1 > 0.0)
        & (
            (np.isfinite(eb) & (eb > 0.0) & (eb <= b1 + 1e-4))
            | (np.isfinite(es) & (es > 0.0) & (es < b1 - 1e-4))
        )
    )
    b_same = (
        (~locf)
        & np.isfinite(b1)
        & (b1 > 0.0)
        & np.isfinite(es)
        & (np.abs(es - b1) <= 1e-4)
        & (t3s >= 0.20 * db + float(order_notional_rmb))
    )
    s_thru = (
        (~locf)
        & np.isfinite(a1)
        & (a1 > 0.0)
        & (
            (np.isfinite(es) & (es > 0.0) & (es >= a1 - 1e-4))
            | (np.isfinite(eb) & (eb > 0.0) & (eb > a1 + 1e-4))
        )
    )
    s_same = (
        (~locf)
        & np.isfinite(a1)
        & (a1 > 0.0)
        & np.isfinite(eb)
        & (np.abs(eb - a1) <= 1e-4)
        & (t3s >= 0.20 * da + float(order_notional_rmb))
    )
    is_b = np.asarray(is_buy_first, dtype=bool)
    return np.where(is_b, b_thru | b_same, s_thru | s_same)


def _calibrate_passive_fold(
    *,
    tr_idx: np.ndarray,
    bid1: np.ndarray,
    ask1: np.ndarray,
    en_buy_px: np.ndarray,
    en_sell_px: np.ndarray,
    prior_sigma: np.ndarray,
    t1m_rmb: np.ndarray,
    d10_bid_rmb: np.ndarray,
    d10_ask_rmb: np.ndarray,
    is_locf_book: np.ndarray | None = None,
    exit_buy_sweep_bp: np.ndarray | None = None,
    exit_sell_sweep_bp: np.ndarray | None = None,
) -> PassiveExecutionCalibration:
    """Strictly causal (< va_lo) passive fill calibration aligned to discrete 3s replay and exit sweep."""
    b1_tr = bid1[tr_idx].astype(np.float64)
    a1_tr = ask1[tr_idx].astype(np.float64)
    eb_tr = en_buy_px[tr_idx].astype(np.float64)
    es_tr = en_sell_px[tr_idx].astype(np.float64)
    locf_tr = (
        np.asarray(is_locf_book[tr_idx], dtype=bool)
        if is_locf_book is not None
        else np.zeros(len(tr_idx), dtype=bool)
    )
    sp_ticks = (a1_tr - b1_tr) / 0.01

    b_fill = check_passive_fill_3s_vec(
        is_buy_first=np.ones(len(tr_idx), dtype=bool),
        bid1=b1_tr,
        ask1=a1_tr,
        en_buy_px=eb_tr,
        en_sell_px=es_tr,
        t1m_rmb=t1m_rmb[tr_idx],
        d10_bid_rmb=d10_bid_rmb[tr_idx],
        d10_ask_rmb=d10_ask_rmb[tr_idx],
        is_locf_book=locf_tr,
    )
    s_fill = check_passive_fill_3s_vec(
        is_buy_first=np.zeros(len(tr_idx), dtype=bool),
        bid1=b1_tr,
        ask1=a1_tr,
        en_buy_px=eb_tr,
        en_sell_px=es_tr,
        t1m_rmb=t1m_rmb[tr_idx],
        d10_bid_rmb=d10_bid_rmb[tr_idx],
        d10_ask_rmb=d10_ask_rmb[tr_idx],
        is_locf_book=locf_tr,
    )
    touch = 0.5 * (b_fill.astype(np.float64) + s_fill.astype(np.float64))

    def _rate(mask: np.ndarray, fb: float) -> float:
        if int(np.sum(mask)) < 200:
            return fb
        return float(np.clip(np.mean(touch[mask]), 0.05, 0.85))

    r1 = _rate(sp_ticks <= 1.25, 0.35)
    r2 = _rate((sp_ticks > 1.25) & (sp_ticks <= 2.5), 0.25)
    rw = _rate(sp_ticks > 2.5, 0.18)
    # Adverse move relative to prior volatility when resting order fails to fill
    miss_buy = (~b_fill) & np.isfinite(eb_tr) & (eb_tr > 0) & (b1_tr > 0)
    if int(np.sum(miss_buy)) >= 200:
        adv_bp = np.maximum(0.0, (eb_tr[miss_buy] / b1_tr[miss_buy] - 1.0) * 1e4)
        sig_s = np.maximum(8.0, np.minimum(120.0, prior_sigma[tr_idx][miss_buy].astype(np.float64) * 0.25))
        adv_coef = float(np.clip(np.nanmedian(adv_bp / sig_s), 0.08, 0.65))
    else:
        adv_coef = 0.18

    med_ex_sw = 0.0
    if exit_buy_sweep_bp is not None and exit_sell_sweep_bp is not None and len(tr_idx) > 0:
        sw_avg = 0.5 * (
            np.maximum(0.0, np.nan_to_num(exit_buy_sweep_bp[tr_idx].astype(np.float64), nan=0.0))
            + np.maximum(0.0, np.nan_to_num(exit_sell_sweep_bp[tr_idx].astype(np.float64), nan=0.0))
        )
        fin_sw = sw_avg[np.isfinite(sw_avg)]
        if len(fin_sw) > 0:
            med_ex_sw = float(np.median(fin_sw))

    return PassiveExecutionCalibration(
        fill_rate_1tick=r1,
        fill_rate_2tick=r2,
        fill_rate_wide=rw,
        adverse_miss_bp_per_sigma=adv_coef,
        exit_passive_cost_bp_floor=0.0,
        median_exit_sweep_bp=med_ex_sw,
        max_tick_burden_skip_bp=18.0,
    )


def _fit_market_specs_parallel(
    *,
    data: dict[str, Any],
    specs: Sequence[dict[str, Any]],
    folds: list[tuple[int, int, int, int]],
    runtime_ledger: RuntimeInvocationLedger | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """统一单池 16×1 零拷贝并发拟合单一市场全部模型规格与折次。"""
    day_idx = data["day_idx"]
    board_id = data["board_id"]
    bid1 = data["bid1_px"]
    ask1 = data["ask1_px"]
    lu_px = data["lu_px"]
    ld_px = data["ld_px"]
    has_lim = data["has_limits"]
    elf = data["exit_lock_flags"]
    log_seg_ret = data["log_seg_ret_bp"]
    prior_sigma = data["prior_sigma_bp"]
    base_valid_book = data["valid_book"]

    lock_buy_h, lock_sell_h = detect_position_exit_locks(
        valid_book=base_valid_book,
        exit_lock_flags=elf,
        has_limits=has_lim,
        ld_px=ld_px,
        lu_px=lu_px,
        exit_bids=(data["exit5_bid"], data["exit15_bid"], data["exit60_bid"], data["close_bid"]),
        exit_asks=(data["exit5_ask"], data["exit15_ask"], data["exit60_ask"], data["close_ask"]),
    )
    lock_buy_any = lock_buy_h[2] | lock_buy_h[3]
    lock_sell_any = lock_sell_h[2] | lock_sell_h[3]
    tr_fin_seg = np.all(np.isfinite(log_seg_ret), axis=1)

    def _board_hazard(hist_nz: np.ndarray, is_lck_arr: np.ndarray, te_b: np.ndarray) -> np.ndarray:
        rates: dict[int, float] = {}
        glob = (float(np.sum(is_lck_arr[hist_nz])) + 1.0) / (float(len(hist_nz)) + 500.0)
        for bid_i in (0, 1, 2, 3):
            mb = board_id[hist_nz] == bid_i
            rates[bid_i] = (float(np.sum(is_lck_arr[hist_nz[mb]])) + 1.0) / (float(np.sum(mb)) + 500.0)
        return np.array([rates.get(int(bi), glob) for bi in te_b], dtype=np.float64)

    tasks: list[tuple[int, int, dict[str, Any], tuple[int, int, int, int]]] = []
    for sp_i, sp in enumerate(specs):
        for f_i, fb in enumerate(folds):
            tasks.append((sp_i, f_i, sp, fb))

    def _run_task(task: tuple[int, int, dict[str, Any], tuple[int, int, int, int]]) -> tuple[int, int, dict[str, Any] | None]:
        sp_i, f_i, sp, f_bounds = task
        slot_mask = sp.get("slot_filter_mask")
        valid_book = (base_valid_book & slot_mask) if slot_mask is not None else base_valid_book
        x_buy_mat = sp["x_buy_mat"]
        x_sell_mat = sp.get("x_sell_mat")
        fit_independent_sell = bool(sp.get("fit_independent_sell", False))
        record_rt = bool(sp.get("record_rt", False)) and (runtime_ledger is not None)
        collect_cap = bool(sp.get("collect_cap", False))

        tr_lo, va_lo, te_lo, te_hi = f_bounds
        tr_idx = np.flatnonzero(valid_book & (day_idx >= tr_lo) & (day_idx < va_lo) & tr_fin_seg)
        va_idx = np.flatnonzero(valid_book & (day_idx >= va_lo) & (day_idx < te_lo) & tr_fin_seg)
        # Keep limit-locked and halted rows in te_idx instead of filtering by future exit finiteness
        te_idx = np.flatnonzero(valid_book & (day_idx >= te_lo) & (day_idx < te_hi))
        if len(tr_idx) < 30 or len(va_idx) < 15 or len(te_idx) < 5:
            return sp_i, f_i, None

        fold_rt = RuntimeInvocationLedger() if record_rt else None
        hist_all_nz = np.flatnonzero(valid_book & (day_idx < (te_lo - 1)))
        hist_buy_nz = np.flatnonzero((day_idx < (te_lo - 1)) & lock_buy_any)
        km_buy = fit_right_censored_km_prior(
            day_idx=day_idx[hist_buy_nz],
            settle_day_idx=data["buy_settle_di"][hist_buy_nz],
            is_locked=np.ones(len(hist_buy_nz), dtype=bool),
            cutoff_limit_ret_bp=np.zeros(len(hist_buy_nz)),
            realized_ret_bp=-data["buy_tail_bp"][hist_buy_nz].astype(np.float64),
            board_labels=[_BOARD_LABELS[int(board_id[i])] for i in hist_buy_nz],
            fold_start_day_idx=te_lo,
            purge_days=1,
            min_obs=5,
        )
        haz_buy_te = _board_hazard(hist_all_nz, lock_buy_any, board_id[te_idx])
        te_boards = [_BOARD_LABELS[int(board_id[i])] for i in te_idx]
        y_tr_buy = log_seg_ret[tr_idx].astype(np.float64)
        y_va_buy = log_seg_ret[va_idx].astype(np.float64)
        buy_pkt: PredictionPacket = fit_predict_segments_fold(
            model_slot=f"{sp['model_tag']}_buy",
            x_train=x_buy_mat,
            y_seg_train_bp=y_tr_buy,
            sigma_train_bp=prior_sigma[tr_idx],
            x_val=x_buy_mat,
            y_seg_val_bp=y_va_buy,
            sigma_val_bp=prior_sigma[va_idx],
            day_val=day_idx[va_idx],
            x_test=x_buy_mat,
            sigma_test_bp=prior_sigma[te_idx],
            day_test=day_idx[te_idx],
            km_prior=km_buy,
            test_board_labels=te_boards,
            day_train=day_idx[tr_idx],
            slot_train=data["slot_id"][tr_idx],
            slot_val=data["slot_id"][va_idx],
            enforce_cross_sectional_demean=True,
            alpha_base=40.0,
            hazard_test_prob=haz_buy_te,
            runtime_ledger=fold_rt,
            train_idx=tr_idx,
            val_idx=va_idx,
            test_idx=te_idx,
            decision_test=data["decision_ns"][te_idx],
        )

        sell_pkt: PredictionPacket | None = None
        if fit_independent_sell and x_sell_mat is not None:
            hist_sell_nz = np.flatnonzero((day_idx < (te_lo - 1)) & lock_sell_any)
            km_sell = fit_right_censored_km_prior(
                day_idx=day_idx[hist_sell_nz],
                settle_day_idx=data["sell_settle_di"][hist_sell_nz],
                is_locked=np.ones(len(hist_sell_nz), dtype=bool),
                cutoff_limit_ret_bp=np.zeros(len(hist_sell_nz)),
                realized_ret_bp=-data["sell_tail_bp"][hist_sell_nz].astype(np.float64),
                board_labels=[_BOARD_LABELS[int(board_id[i])] for i in hist_sell_nz],
                fold_start_day_idx=te_lo,
                purge_days=1,
                min_obs=5,
            )
            haz_sell_te = _board_hazard(hist_all_nz, lock_sell_any, board_id[te_idx])
            sell_pkt = fit_predict_segments_fold(
                model_slot="sell_exhaustion",
                x_train=x_sell_mat,
                y_seg_train_bp=-y_tr_buy,
                sigma_train_bp=prior_sigma[tr_idx],
                x_val=x_sell_mat,
                y_seg_val_bp=-y_va_buy,
                sigma_val_bp=prior_sigma[va_idx],
                day_val=day_idx[va_idx],
                x_test=x_sell_mat,
                sigma_test_bp=prior_sigma[te_idx],
                day_test=day_idx[te_idx],
                km_prior=km_sell,
                test_board_labels=te_boards,
                day_train=day_idx[tr_idx],
                slot_train=data["slot_id"][tr_idx],
                slot_val=data["slot_id"][va_idx],
                enforce_cross_sectional_demean=True,
                alpha_base=40.0,
                hazard_test_prob=haz_sell_te,
                runtime_ledger=fold_rt,
                train_idx=tr_idx,
                val_idx=va_idx,
                test_idx=te_idx,
                decision_test=data["decision_ns"][te_idx],
            )

        passive_cal = _calibrate_passive_fold(
            tr_idx=tr_idx,
            bid1=bid1,
            ask1=ask1,
            en_buy_px=data["en_buy_px"],
            en_sell_px=data["en_sell_px"],
            prior_sigma=prior_sigma,
            t1m_rmb=data["turnover_1m"],
            d10_bid_rmb=data["d10_bid_rmb"],
            d10_ask_rmb=data["d10_ask_rmb"],
            is_locf_book=data["is_locf_book"],
            exit_buy_sweep_bp=data["exit15_bsw"],
            exit_sell_sweep_bp=data["exit15_ssw"],
        )

        cap_rows: list[tuple[int, float, float, float, float, int]] = []
        if collect_cap:
            # Compute causal capacity metrics over the full <= te_lo-1 universe
            hc = data["code_idx"][tr_idx]
            ord_hc = np.argsort(hc, kind="mergesort")
            hc_s = hc[ord_hc]
            uniq_c, start_i = np.unique(hc_s, return_index=True)
            end_i = np.append(start_i[1:], len(hc_s))
            dep_tr = (data["d10_ask_rmb"][tr_idx].astype(np.float64) + data["d10_bid_rmb"][tr_idx].astype(np.float64))[ord_hc]
            px_tr = data["mid_px"][tr_idx].astype(np.float64)[ord_hc]
            lk_tr = (lock_buy_any | lock_sell_any)[tr_idx][ord_hc]
            sig_tr = prior_sigma[tr_idx].astype(np.float64)[ord_hc]
            ind_tr = data["industry_id"][tr_idx][ord_hc]
            for k_u, cid in enumerate(uniq_c.tolist()):
                s0, s1 = int(start_i[k_u]), int(end_i[k_u])
                cap_rows.append((
                    int(cid),
                    float(np.nanmedian(sig_tr[s0:s1])),
                    float(np.nanmedian(dep_tr[s0:s1])),
                    float(np.nanmedian(px_tr[s0:s1])),
                    float(np.mean(lk_tr[s0:s1])),
                    int(ind_tr[s0]),
                ))
        return sp_i, f_i, {
            "bounds": f_bounds,
            "te_idx": te_idx,
            "buy_pkt": buy_pkt,
            "sell_pkt": sell_pkt,
            "passive_cal": passive_cal,
            "cap_rows": cap_rows,
            "lock_buy_h": lock_buy_h[:, te_idx],
            "lock_sell_h": lock_sell_h[:, te_idx],
            "fold_rt": fold_rt,
        }

    workers = max(1, min(16, len(tasks)))
    if workers == 1:
        raw_results = [_run_task(t) for t in tasks]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            raw_results = list(pool.map(_run_task, tasks))

    by_spec: dict[str, list[dict[str, Any]]] = {str(sp["key"]): [] for sp in specs}
    for sp_i, _f_i, rf in sorted(raw_results, key=lambda x: (x[0], x[1])):
        if rf is None:
            continue
        frt: RuntimeInvocationLedger | None = rf.pop("fold_rt", None)
        if runtime_ledger is not None and frt is not None:
            for k_rt, vals_rt in frt.samples.items():
                for v_rt in vals_rt:
                    runtime_ledger.record(k_rt, v_rt)
            for k_rt, cnt_rt in frt.counts.items():
                if k_rt not in frt.samples:
                    runtime_ledger.counts[k_rt] = runtime_ledger.counts.get(k_rt, 0) + cnt_rt
        by_spec[str(specs[sp_i]["key"])].append(rf)
    return by_spec


def _emit_market_orders(
    *,
    data: dict[str, Any],
    fold_outputs: list[dict[str, Any]],
    variant_cfg: dict[str, Any],
    phi_table: Any,
    oid_start: int,
    runtime_ledger: RuntimeInvocationLedger | None = None,
) -> dict[str, Any]:
    """纵向同尺生成订单：p_fill 严格对齐 M3/M4，真实跨日 F5 尾损，午休感知 exit_decision_ns_v4。"""
    dates = data["dates"]
    n_days_tot = len(dates)
    day_idx = data["day_idx"]
    code_idx = data["code_idx"]
    board_id = data["board_id"]
    dec_ns = data["decision_ns"]
    slot_id = data["slot_id"]
    sf_arr = data["state_flags"]
    mid_px = data["mid_px"]
    bid1 = data["bid1_px"]
    ask1 = data["ask1_px"]
    lu_px = data["lu_px"]
    ld_px = data["ld_px"]
    has_lim = data["has_limits"]
    prior_sigma = data["prior_sigma_bp"]
    en_buy_px = data["en_buy_px"]
    en_sell_px = data["en_sell_px"]
    en_buy_sw = data["en_buy_sw_bp"]
    en_sell_sw = data["en_sell_sw_bp"]
    en_1m_vwap = data["en_1m_vwap"]
    sell_limit_ban = data["sell_limit_ban"]
    turnover_3m = data["turnover_3m"]
    turn_surge = data["turn_surge_col"]
    cum_simple_all = data["cum_simple_ret_bp"]
    ret5m_col = data["x_full"][:, BASE_SNAP_FEATURES.index("ret_5m_bp")]

    ex_bids = (data["exit5_bid"], data["exit15_bid"], data["exit60_bid"], data["close_bid"])
    ex_asks = (data["exit5_ask"], data["exit15_ask"], data["exit60_ask"], data["close_ask"])
    ex_bsws = (data["exit5_bsw"], data["exit15_bsw"], data["exit60_bsw"], np.zeros(len(mid_px)))
    ex_ssws = (data["exit5_ssw"], data["exit15_ssw"], data["exit60_ssw"], np.zeros(len(mid_px)))

    use_track_a_sell = bool(variant_cfg.get("use_track_a_sell", False))
    use_passive = bool(variant_cfg.get("use_passive", False))
    use_1m_vwap_entry = bool(variant_cfg.get("use_1m_vwap_entry", False))
    top_pct_quota = float(variant_cfg.get("top_pct_quota", 0.05))
    extra_lat = float(variant_cfg.get("extra_latency_slip_bp", 0.0))
    extra_tk = float(variant_cfg.get("extra_tick_stress", 0.0))

    orders: list[LedgerIntentOrder] = []
    oid = oid_start
    sig_scores: list[float] = []
    real_gross_dm: list[float] = []
    cost_est: list[float] = []
    sig_days: list[int] = []
    ctrl_rows: list[list[float]] = []
    active_full_pnls: list[float] = []
    passive_full_pnls: list[float] = []
    skipped_high_tick_cnt = 0
    skipped_neg_ev_cnt = 0
    skipped_entry_lock_cnt = 0
    unfilled_passive_cnt = 0
    n_intents = 0
    t1m_arr = data["turnover_1m"]
    d10_bid_arr = data["d10_bid_rmb"]
    d10_ask_arr = data["d10_ask_rmb"]
    locf_arr = data["is_locf_book"]

    for fo in fold_outputs:
        te_idx = fo["te_idx"]
        bpkt: PredictionPacket = fo["buy_pkt"]
        spkt: PredictionPacket | None = fo["sell_pkt"]
        passive_cal: PassiveExecutionCalibration = fo["passive_cal"]
        lock_buy_h = fo["lock_buy_h"]
        lock_sell_h = fo["lock_sell_h"]

        buy_lcb_all = bpkt.total_gross_lcb_bp
        buy_opt_h_all = bpkt.optimal_horizon_idx
        buy_rank_all = bpkt.cs_rank_pct
        if spkt is not None:
            sell_lcb_all = spkt.total_gross_lcb_bp
            sell_opt_h_all = spkt.optimal_horizon_idx
            sell_rank_all = spkt.cs_rank_pct
            sell_seg_lcb_mat = spkt.segment_lcb_bp
            sell_haz_all = spkt.hazard_prob
            sell_tail_all = spkt.expected_tail_loss_bp
            sell_km = spkt.km_prior
        else:
            z_vec = np.array([bpkt.z_eff_by_seg[k] for k in SEGMENT_NAMES], dtype=np.float64)
            cum_mu_sell = -np.cumsum(bpkt.segment_mean_bp, axis=1)
            cum_se = np.sqrt(np.cumsum(bpkt.segment_se_bp ** 2, axis=1))
            cum_lcb_sell = cum_mu_sell - cum_se * z_vec[None, :]
            sell_opt_h_all = np.argmax(cum_lcb_sell, axis=1).astype(np.int64)
            sell_lcb_all = cum_lcb_sell[np.arange(len(te_idx)), sell_opt_h_all]
            sell_rank_all = compute_cross_sectional_rank_pct(sell_lcb_all, day_idx[te_idx], decision_ns=dec_ns[te_idx])
            sell_seg_lcb_mat = -bpkt.segment_mean_bp - bpkt.segment_se_bp * z_vec[None, :]
            sell_haz_all = bpkt.hazard_prob
            sell_tail_all = bpkt.expected_tail_loss_bp
            sell_km = bpkt.km_prior

        cum_ret_by_h = cum_simple_all[te_idx].astype(np.float64)
        dm_by_h = np.column_stack([
            demean_by_day_and_slot(cum_ret_by_h[:, h], day_idx[te_idx], slot_id[te_idx])
            for h in range(4)
        ])

        b_cand = np.isfinite(buy_rank_all) & (buy_rank_all >= (1.0 - top_pct_quota))
        s_cand = np.isfinite(sell_rank_all) & (sell_rank_all >= (1.0 - top_pct_quota))
        if use_track_a_sell:
            s_cand = s_cand & (~sell_limit_ban[te_idx])
        cand_locs = np.flatnonzero(b_cand | s_cand)

        for loc_i in cand_locs.tolist():
            gi = int(te_idx[loc_i])
            n_intents += 1
            b_ok = bool(b_cand[loc_i])
            s_ok = bool(s_cand[loc_i])
            choose_buy = (float(buy_lcb_all[loc_i]) >= float(sell_lcb_all[loc_i])) if (b_ok and s_ok) else b_ok
            b_lbl = _BOARD_LABELS[int(board_id[gi])]

            if choose_buy:
                side = Side.BUY_FIRST
                h_opt = int(buy_opt_h_all[loc_i])
                opt_lcb = float(buy_lcb_all[loc_i])
                seg_lcb_dir = tuple(float(v) for v in bpkt.segment_lcb_bp[loc_i])
                haz_v = float(bpkt.hazard_prob[loc_i])
                tail_v = float(bpkt.expected_tail_loss_bp[loc_i])
                real_mid_gross = float(cum_ret_by_h[loc_i, h_opt])
                real_mid_dm = float(dm_by_h[loc_i, h_opt])
                en_locked = bool(int(sf_arr[gi]) & FLAG_ENTRY_NEXT_BUY_LOCKED)
                en_px_real = float(en_1m_vwap[gi]) if use_1m_vwap_entry else float(en_buy_px[gi])
                sw_extra = 0.0 if use_1m_vwap_entry else float(en_buy_sw[gi])
                is_lck = bool(lock_buy_h[h_opt, loc_i])
                if not math.isfinite(real_mid_gross):
                    is_lck = True
                    fallback_g = 0.0
                    fallback_dm = 0.0
                    for h_prev in range(h_opt - 1, -1, -1):
                        gv = float(cum_ret_by_h[loc_i, h_prev])
                        if math.isfinite(gv):
                            fallback_g = gv
                            dv_m = float(dm_by_h[loc_i, h_prev])
                            fallback_dm = dv_m if math.isfinite(dv_m) else gv
                            break
                    real_mid_gross = fallback_g
                    real_mid_dm = fallback_dm
                settle_d = int(data["buy_settle_di"][gi])
                if is_lck:
                    t_raw = float(data["buy_tail_bp"][gi])
                    raw_f5_tail = t_raw if (settle_d < n_days_tot and math.isfinite(t_raw)) else float(bpkt.km_prior.lookup_bp(b_lbl))
                else:
                    raw_f5_tail = 0.0
                en_valid = (not en_locked) and math.isfinite(en_px_real) and en_px_real > 0.0 and mid_px[gi] > 0.0
                real_en_slip = (((en_px_real / mid_px[gi]) - 1.0) * 1e4 + sw_extra) if en_valid else float("nan")
            else:
                side = Side.SELL_FIRST
                h_opt = int(sell_opt_h_all[loc_i])
                opt_lcb = float(sell_lcb_all[loc_i])
                seg_lcb_dir = tuple(float(v) for v in sell_seg_lcb_mat[loc_i])
                haz_v = float(sell_haz_all[loc_i])
                tail_v = float(sell_tail_all[loc_i])
                real_mid_gross = float(-cum_ret_by_h[loc_i, h_opt])
                real_mid_dm = float(-dm_by_h[loc_i, h_opt])
                en_locked = bool(int(sf_arr[gi]) & FLAG_ENTRY_NEXT_SELL_LOCKED)
                en_px_real = float(en_1m_vwap[gi]) if use_1m_vwap_entry else float(en_sell_px[gi])
                sw_extra = 0.0 if use_1m_vwap_entry else float(en_sell_sw[gi])
                is_lck = bool(lock_sell_h[h_opt, loc_i])
                if not math.isfinite(real_mid_gross):
                    is_lck = True
                    fallback_g = 0.0
                    fallback_dm = 0.0
                    for h_prev in range(h_opt - 1, -1, -1):
                        gv = float(-cum_ret_by_h[loc_i, h_prev])
                        if math.isfinite(gv):
                            fallback_g = gv
                            dv_m = float(-dm_by_h[loc_i, h_prev])
                            fallback_dm = dv_m if math.isfinite(dv_m) else gv
                            break
                    real_mid_gross = fallback_g
                    real_mid_dm = fallback_dm
                settle_d = int(data["sell_settle_di"][gi])
                if is_lck:
                    t_raw = float(data["sell_tail_bp"][gi])
                    raw_f5_tail = t_raw if (settle_d < n_days_tot and math.isfinite(t_raw)) else float(sell_km.lookup_bp(b_lbl))
                else:
                    raw_f5_tail = 0.0
                en_valid = (not en_locked) and math.isfinite(en_px_real) and en_px_real > 0.0 and mid_px[gi] > 0.0
                real_en_slip = (((mid_px[gi] / en_px_real) - 1.0) * 1e4 + sw_extra) if en_valid else float("nan")

            if not en_valid:
                skipped_entry_lock_cnt += 1
                continue

            ts_r = float(turn_surge[gi]) if math.isfinite(turn_surge[gi]) else 1.0
            f_regime = "burst" if ts_r >= 2.0 else ("active" if ts_r >= 1.0 else "calm")

            active_dec = select_microstructure_execution(
                side=side,
                board_code=_BOARD_CODES[int(board_id[gi])],
                mid_px=float(mid_px[gi]),
                bid1_px=float(bid1[gi]),
                ask1_px=float(ask1[gi]),
                seg_lcb_bp=seg_lcb_dir,
                hazard_prob=haz_v,
                expected_tail_loss_bp=tail_v,
                prior_sigma_bp=float(prior_sigma[gi]),
                phi_table=phi_table,
                passive_cal=passive_cal,
                extra_latency_slip_bp=extra_lat,
                extra_tick_stress=extra_tk,
                force_active_sweep=True,
                min_net_edge_bp=-9999.0,
                optimal_gross_lcb_bp=opt_lcb,
                flow_regime=f_regime,
                runtime_ledger=runtime_ledger,
            )
            passive_dec = select_microstructure_execution(
                side=side,
                board_code=_BOARD_CODES[int(board_id[gi])],
                mid_px=float(mid_px[gi]),
                bid1_px=float(bid1[gi]),
                ask1_px=float(ask1[gi]),
                seg_lcb_bp=seg_lcb_dir,
                hazard_prob=haz_v,
                expected_tail_loss_bp=tail_v,
                prior_sigma_bp=float(prior_sigma[gi]),
                phi_table=phi_table,
                passive_cal=passive_cal,
                extra_latency_slip_bp=extra_lat,
                extra_tick_stress=extra_tk,
                force_active_sweep=False,
                min_net_edge_bp=-9999.0,
                optimal_gross_lcb_bp=opt_lcb,
                flow_regime=f_regime,
            )
            ex_dec = select_microstructure_execution(
                side=side,
                board_code=_BOARD_CODES[int(board_id[gi])],
                mid_px=float(mid_px[gi]),
                bid1_px=float(bid1[gi]),
                ask1_px=float(ask1[gi]),
                seg_lcb_bp=seg_lcb_dir,
                hazard_prob=haz_v,
                expected_tail_loss_bp=tail_v,
                prior_sigma_bp=float(prior_sigma[gi]),
                phi_table=phi_table,
                passive_cal=passive_cal,
                extra_latency_slip_bp=extra_lat,
                extra_tick_stress=extra_tk,
                force_active_sweep=(not use_passive),
                min_net_edge_bp=0.0,
                optimal_gross_lcb_bp=opt_lcb,
                flow_regime=f_regime,
                runtime_ledger=runtime_ledger,
            )

            # 退出滑点严格使用真实退出时刻报价半点差 + 退出扫单冲击（绝不拿 t0 点差冒充！）
            eb_ex = float(ex_bids[h_opt][gi])
            ea_ex = float(ex_asks[h_opt][gi])
            if math.isfinite(eb_ex) and math.isfinite(ea_ex) and eb_ex > 0.0 and ea_ex >= eb_ex:
                exit_mid = 0.5 * (eb_ex + ea_ex)
                ex_sp_bp = ((ea_ex - eb_ex) / exit_mid) * 1e4
            else:
                ex_sp_bp = active_dec.tick_burden_bp
            ex_sw = float(ex_ssws[h_opt][gi]) if side == Side.BUY_FIRST else float(ex_bsws[h_opt][gi])
            exit_slip_real = 0.5 * ex_sp_bp + ex_sw + 0.5 * extra_tk * active_dec.tick_burden_bp

            passive_filled = bool(
                check_passive_fill_3s_vec(
                    is_buy_first=np.array([side == Side.BUY_FIRST], dtype=bool),
                    bid1=np.array([float(bid1[gi])]),
                    ask1=np.array([float(ask1[gi])]),
                    en_buy_px=np.array([float(en_buy_px[gi])]),
                    en_sell_px=np.array([float(en_sell_px[gi])]),
                    t1m_rmb=np.array([float(t1m_arr[gi])]),
                    d10_bid_rmb=np.array([float(d10_bid_arr[gi])]),
                    d10_ask_rmb=np.array([float(d10_ask_arr[gi])]),
                    is_locf_book=np.array([bool(locf_arr[gi])], dtype=bool),
                )[0]
            )
            passive_fill_en_slip = (
                (
                    (((float(bid1[gi]) / float(mid_px[gi])) - 1.0) * 1e4)
                    if side == Side.BUY_FIRST
                    else (((float(mid_px[gi]) / float(ask1[gi])) - 1.0) * 1e4)
                )
                + 0.5 * extra_tk * active_dec.tick_burden_bp
                if (float(mid_px[gi]) > 0.0 and float(bid1[gi]) > 0.0 and float(ask1[gi]) > 0.0)
                else 0.0
            )
            active_pnl = real_mid_gross - (real_en_slip + extra_lat) - exit_slip_real - FEE_ROUNDTRIP_BP - raw_f5_tail
            passive_pnl = (
                (real_mid_gross - passive_fill_en_slip - exit_slip_real - FEE_ROUNDTRIP_BP - raw_f5_tail)
                if passive_filled
                else 0.0
            )
            active_full_pnls.append(active_pnl)
            passive_full_pnls.append(passive_pnl)

            is_passive_exec = use_passive and (ex_dec.action == ExecutionAction.PASSIVE_POST_1L)
            if is_passive_exec:
                ord_gross = real_mid_gross
                ord_en_slip = passive_fill_en_slip
                ord_ex_slip = exit_slip_real
                ord_fee = FEE_ROUNDTRIP_BP
                ord_tail = raw_f5_tail
            else:
                ord_gross = real_mid_gross
                ord_en_slip = real_en_slip + extra_lat
                ord_ex_slip = exit_slip_real
                ord_fee = FEE_ROUNDTRIP_BP
                ord_tail = raw_f5_tail

            sig_scores.append(opt_lcb)
            real_gross_dm.append(real_mid_dm if math.isfinite(real_mid_dm) else real_mid_gross)
            cost_est.append(ord_en_slip + ord_ex_slip + ord_fee + ord_tail)
            sig_days.append(int(day_idx[gi]))
            ctrl_rows.append([
                1.0 / max(0.5, float(mid_px[gi])),
                float(prior_sigma[gi]),
                math.log1p(max(0.0, float(turnover_3m[gi]))),
                float(np.nan_to_num(ret5m_col[gi], nan=0.0)),
            ])

            if ex_dec.action == ExecutionAction.SKIP or ex_dec.expected_net_edge_bp <= 0.0:
                if ex_dec.reason == "high_tick_burden_below_cost":
                    skipped_high_tick_cnt += 1
                else:
                    skipped_neg_ev_cnt += 1
                continue

            if is_passive_exec and (not passive_filled):
                unfilled_passive_cnt += 1
                continue

            # Exit clock: horizon 3 (60m_close) holds until 14:56:00; shorter horizons use lunch-aware v4 clock
            if h_opt == 3:
                exit_ns_exact = _CLOSE_1456_EXIT_NS
            else:
                exit_ns_exact = int(
                    exit_decision_ns_v4(np.array([int(dec_ns[gi])], dtype=np.int64), _V4_HORIZON_MAP[h_opt])[0]
                )
                exit_ns_exact = min(_CLOSE_1456_EXIT_NS, exit_ns_exact)
            unseal_d_str = (dates[settle_d] if settle_d < n_days_tot else "9999-12-31") if is_lck else ""
            lu_safe = float(lu_px[gi]) if has_lim[gi] else float("nan")
            ld_safe = float(ld_px[gi]) if has_lim[gi] else float("nan")
            orders.append(
                LedgerIntentOrder(
                    order_id=oid,
                    date=dates[int(day_idx[gi])],
                    decision_ns=int(dec_ns[gi]),
                    code_idx=int(code_idx[gi]),
                    board_label=b_lbl,
                    side=side,
                    notional_rmb=50_000.0,
                    mid_px=float(mid_px[gi]),
                    limit_up_px=lu_safe,
                    limit_down_px=ld_safe,
                    expected_net_edge_bp=float(ex_dec.expected_net_edge_bp),
                    realized_mid_gross_bp=ord_gross,
                    entry_slip_bp=float(ord_en_slip),
                    exit_slip_bp=float(ord_ex_slip),
                    fee_bp=float(ord_fee),
                    exit_ns=exit_ns_exact,
                    is_exit_locked=is_lck,
                    f5_tail_loss_bp=float(ord_tail),
                    session_bucket=classify_session_bucket(int(dec_ns[gi])),
                    price_tick_tier=classify_price_tick_tier(float(mid_px[gi])),
                    exec_mode=ex_dec.action.value,
                    unseal_date=unseal_d_str,
                )
            )
            oid += 1

    return {
        "orders": orders,
        "next_oid": oid,
        "n_intents": n_intents,
        "skipped_high_tick_cnt": skipped_high_tick_cnt,
        "skipped_neg_ev_cnt": skipped_neg_ev_cnt,
        "skipped_entry_lock_cnt": skipped_entry_lock_cnt,
        "unfilled_passive_cnt": unfilled_passive_cnt,
        "active_full_pnls": active_full_pnls,
        "passive_full_pnls": passive_full_pnls,
        "sig_scores": sig_scores,
        "real_gross_dm": real_gross_dm,
        "cost_est": cost_est,
        "sig_days": sig_days,
        "ctrl_rows": ctrl_rows,
    }


def _build_table3_anonymized_cards(l_res: LedgerRunResult) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    settled = l_res.settled_trades
    by_net = sorted(settled, key=lambda t: t.net_trade_bp, reverse=True)
    for t in by_net[:5]:
        cards.append({
            "category": "最佳盈利单", "order_id": int(t.order_id), "date": t.date[:7],
            "session_bucket": t.session_bucket, "board_label": t.board_label, "price_tick_tier": t.price_tick_tier,
            "side": "买先" if t.side == Side.BUY_FIRST else "卖先", "exec_mode": t.exec_mode,
            "gross_mid_bp": round(t.gross_mid_bp, 2), "entry_slip_bp": round(t.entry_slip_bp, 2),
            "exit_slip_bp": round(t.exit_slip_bp, 2), "fee_bp": round(t.fee_bp, 2),
            "f5_tail_loss_bp": round(t.f5_tail_loss_bp, 2), "net_trade_bp": round(t.net_trade_bp, 2),
            "reason": "filled_top_winner",
        })
    for t in reversed(by_net[-5:]):
        cards.append({
            "category": "最大亏损单", "order_id": int(t.order_id), "date": t.date[:7],
            "session_bucket": t.session_bucket, "board_label": t.board_label, "price_tick_tier": t.price_tick_tier,
            "side": "买先" if t.side == Side.BUY_FIRST else "卖先", "exec_mode": t.exec_mode,
            "gross_mid_bp": round(t.gross_mid_bp, 2), "entry_slip_bp": round(t.entry_slip_bp, 2),
            "exit_slip_bp": round(t.exit_slip_bp, 2), "fee_bp": round(t.fee_bp, 2),
            "f5_tail_loss_bp": round(t.f5_tail_loss_bp, 2), "net_trade_bp": round(t.net_trade_bp, 2),
            "reason": "filled_worst_loser",
        })
    locked = sorted([t for t in settled if t.is_exit_locked], key=lambda t: t.f5_tail_loss_bp, reverse=True)
    for t in locked[:5]:
        cards.append({
            "category": "涨跌停锁板单", "order_id": int(t.order_id), "date": t.date[:7],
            "session_bucket": t.session_bucket, "board_label": t.board_label, "price_tick_tier": t.price_tick_tier,
            "side": "买先" if t.side == Side.BUY_FIRST else "卖先", "exec_mode": t.exec_mode,
            "gross_mid_bp": round(t.gross_mid_bp, 2), "entry_slip_bp": round(t.entry_slip_bp, 2),
            "exit_slip_bp": round(t.exit_slip_bp, 2), "fee_bp": round(t.fee_bp, 2),
            "f5_tail_loss_bp": round(t.f5_tail_loss_bp, 2), "net_trade_bp": round(t.net_trade_bp, 2),
            "reason": "exit_limit_locked",
        })
    rej_sorted = sorted(l_res.rejected_orders, key=lambda r: abs(r.expected_net_edge_bp), reverse=True)
    for r in rej_sorted[:5]:
        cards.append({
            "category": "高跳负/影子价拒单", "order_id": int(r.order_id), "date": r.date[:7],
            "session_bucket": classify_session_bucket(r.decision_ns), "board_label": r.board_label,
            "price_tick_tier": "拒单拦截", "side": "买先" if r.side == Side.BUY_FIRST else "卖先",
            "exec_mode": "rejected", "gross_mid_bp": round(r.gross_mid_bp, 2),
            "entry_slip_bp": 0.0, "exit_slip_bp": 0.0, "fee_bp": 0.0, "f5_tail_loss_bp": 0.0,
            "net_trade_bp": 0.0, "reason": r.reason,
        })
    return cards


def _build_dynamic_weights_by_date(
    *,
    dates: list[str],
    folds: list[tuple[int, int, int, int]],
    cap_rows_by_fold: dict[tuple[int, int, int, int], list[tuple[int, float, float, float, float, int]]],
    template_name: str,
) -> tuple[dict[str, dict[int, float]], dict[int, float]]:
    w_by_date: dict[str, dict[int, float]] = {}
    for fb in folds:
        rows = cap_rows_by_fold.get(fb, [])
        if not rows:
            continue
        c_arr = np.array([r[0] for r in rows], dtype=np.int64)
        if template_name == CONCENTRATED_CAPACITY_BASKET:
            w_fold = build_concentrated_capacity_basket_weights(
                code_indices=c_arr,
                prior_vol_bp=np.array([r[1] for r in rows], dtype=np.float64),
                prior_depth_rmb=np.array([r[2] for r in rows], dtype=np.float64),
                prior_mid_px=np.array([r[3] for r in rows], dtype=np.float64),
                prior_lock_rate=np.array([r[4] for r in rows], dtype=np.float64),
                industry_ids=np.array([r[5] for r in rows], dtype=np.int64),
                top_k=min(400, len(c_arr)),
            )
        else:
            wv = 1.0 / max(1, len(c_arr))
            w_fold = {int(c): wv for c in c_arr}
        _tr, _va, te_lo, te_hi = fb
        for di in range(te_lo, min(te_hi, len(dates))):
            w_by_date[dates[di]] = w_fold
    return w_by_date, next(iter(w_by_date.values()), {})


def _merge_and_run_ledger(
    *,
    label: str,
    eval_dates: list[str],
    orders: list[LedgerIntentOrder],
    template_name: str,
    f_fut: float,
    enable_internal_netting: bool,
    enable_t1_shadow_price: bool,
    weights_by_date: dict[str, dict[int, float]],
    fallback_weights: dict[int, float],
    runtime_ledger: RuntimeInvocationLedger | None = None,
) -> tuple[LedgerRunResult, dict[str, Any]]:
    filt_orders = (
        [o for o in orders if o.code_idx in weights_by_date.get(o.date, fallback_weights)]
        if template_name == CONCENTRATED_CAPACITY_BASKET
        else orders
    )
    cfg = dc_replace(
        make_standard_portfolio_config(
            template_name, f_fut=f_fut,
            enable_internal_netting=enable_internal_netting,
            enable_t1_shadow_price=enable_t1_shadow_price,
        ),
        enforce_board_lot=True,
    )
    l_res = run_unified_t1_ledger(
        orders=filt_orders, dates=eval_dates, base_weights=fallback_weights,
        base_weights_by_date=weights_by_date, config=cfg, runtime_ledger=runtime_ledger,
    )
    scope = f"{eval_dates[0]}..{eval_dates[-1]} ({len(eval_dates)}d)" if eval_dates else "0d"
    return l_res, build_table1_paired_row(label, l_res, scope_label=scope)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("speed4d", "l0_30d", "full425d"), required=True)
    parser.add_argument("--out-json", type=Path, required=True)
    parser.add_argument("--phi-v2", type=Path, default=DEFAULT_PHI_V2_PATH)
    parser.add_argument("--open093505-cache-dir", type=Path, default=DEFAULT_OPEN093505_CACHE_DIR)
    args = parser.parse_args()

    t0 = time.monotonic()
    s3 = make_wave4_readonly_s3(None, bucket="wenjie", max_bytes=256 * 1024 * 1024)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    all_dates = list_trading_dates_from_s3(s3, max_date=DEV_MAX_DATE)
    dates = _select_dates(all_dates, args.mode)
    assert_dev_max_date(dates, max_allowed=DEV_MAX_DATE, context=f"run_{args.mode}")
    ext_calendar = _build_ext_calendar(s3, cat, all_dates)
    daily_ref_unseal = _load_daily_ref_unseal_tables(s3, cat, dates)

    sidecar_coll_path = args.open093505_cache_dir / "collection.json"
    sidecar_sha_map: dict[str, str] = {}
    if sidecar_coll_path.is_file():
        sc_doc = json.loads(sidecar_coll_path.read_text(encoding="utf-8"))
        sidecar_sha_map = {str(k): str(v) for k, v in (sc_doc.get("day_to_sha256") or {}).items()}

    sse_meta, sse_filter_audit = filter_sse340_collection_before_open(
        s3.get_large(S3_SSE340_COLLECTION), max_date=DEV_MAX_DATE
    )
    sz_meta, sz_filter_audit = _filter_szse344_collection_before_open(
        s3.get_large(S3_SZSE344_COLL), max_date=DEV_MAX_DATE
    )
    phi_table = load_strict_v2_phi_table(args.phi_v2)

    n_d = len(dates)
    if args.mode == "speed4d":
        folds = [(0, 2, 3, 4)]
    elif args.mode == "l0_30d":
        folds = [(0, 12, 18, 24), (6, 18, 24, 30)]
    else:
        folds = []
        cur_te = 117
        while cur_te < n_d:
            nxt = min(n_d, cur_te + 22)
            tr_lo = max(0, cur_te - 117)
            va_lo = max(tr_lo + 20, cur_te - 30)
            folds.append((tr_lo, va_lo, cur_te, nxt))
            cur_te = nxt

    print(
        f"[INIT] mode={args.mode} dates={len(dates)} ({dates[0]}..{dates[-1]}) folds={len(folds)} "
        f"phi_v2={phi_table.global_phi_p20:.5f} n_obs={phi_table.n_obs}",
        flush=True,
    )

    variant_defs: dict[str, dict[str, Any]] = {
        "Baseline_Clean_AllMkt_90_10": {"use_a": False, "use_track_a_sell": False, "use_passive": False, "tpl": ALL_MKT_90_SPOT_10_CASH, "f_fut": 0.0, "net": False, "lam": False},
        "+A_Unbound_TraitSurprise_SellBan": {"use_a": True, "use_track_a_sell": True, "use_passive": False, "tpl": ALL_MKT_90_SPOT_10_CASH, "f_fut": 0.0, "net": False, "lam": False},
        "+B_TickAware_PassiveSelector": {"use_a": False, "use_track_a_sell": False, "use_passive": True, "tpl": ALL_MKT_90_SPOT_10_CASH, "f_fut": 0.0, "net": False, "lam": False},
        "+C_Top400_Netting_ShadowPrice": {"use_a": False, "use_track_a_sell": False, "use_passive": False, "tpl": CONCENTRATED_CAPACITY_BASKET, "f_fut": 0.10, "net": True, "lam": True},
        "+AB_Factors_And_PassiveExec": {"use_a": True, "use_track_a_sell": True, "use_passive": True, "tpl": ALL_MKT_90_SPOT_10_CASH, "f_fut": 0.0, "net": False, "lam": False},
        "+ABC_Full_Modular_System": {"use_a": True, "use_track_a_sell": True, "use_passive": True, "tpl": CONCENTRATED_CAPACITY_BASKET, "f_fut": 0.10, "net": True, "lam": True},
        "+ABC_AllMkt_100_0Cash": {"use_a": True, "use_track_a_sell": True, "use_passive": True, "tpl": ALL_MKT_100_SPOT_0_CASH, "f_fut": 0.0, "net": True, "lam": True},
        "+ABC_AllMkt_90_10Cash": {"use_a": True, "use_track_a_sell": True, "use_passive": True, "tpl": ALL_MKT_90_SPOT_10_CASH, "f_fut": 0.0, "net": True, "lam": True},
        "+ABC_Stressed_2s_HalfTick": {"use_a": True, "use_track_a_sell": True, "use_passive": True, "tpl": CONCENTRATED_CAPACITY_BASKET, "f_fut": 0.10, "net": True, "lam": True, "extra_latency_slip_bp": 2.5, "extra_tick_stress": 0.5},
        "Anchor_093500_D4b_1mVWAP": {"use_a": False, "use_track_a_sell": False, "use_passive": False, "use_1m_vwap_entry": True, "tpl": ALL_MKT_90_SPOT_10_CASH, "f_fut": 0.0, "net": False, "lam": False, "timing": "093500"},
        "Anchor_093505_v5_Clean": {"use_a": True, "use_track_a_sell": True, "use_passive": True, "tpl": ALL_MKT_90_SPOT_10_CASH, "f_fut": 0.0, "net": False, "lam": False, "timing": "093505"},
        "Anchor_094000_DelayedGrid": {"use_a": True, "use_track_a_sell": True, "use_passive": True, "tpl": ALL_MKT_90_SPOT_10_CASH, "f_fut": 0.0, "net": False, "lam": False, "timing": "094000"},
    }

    combined_orders: dict[str, list[LedgerIntentOrder]] = {k: [] for k in variant_defs}
    variant_meta: dict[str, dict[str, Any]] = {
        k: {"n_intents": 0, "skipped_high_tick": 0, "skipped_neg_ev": 0, "skipped_entry_lock": 0, "unfilled_passive": 0, "act_pnls": [], "pas_pnls": [], "scores": [], "gross": [], "cost": [], "days": [], "ctrl": []}
        for k in variant_defs
    }
    cap_rows_by_fold: dict[tuple[int, int, int, int], list[tuple[int, float, float, float, float, int]]] = {}
    market_stats: dict[str, dict[str, Any]] = {}
    funnels: dict[str, Any] = {}
    industry_vocab: dict[str, int] = {}
    code_vocab_global: dict[str, int] = {}
    rt_ledger = RuntimeInvocationLedger()
    oid_cursor = 1

    for mkt, l_meta in (("XSHE", sz_meta), ("XSHG", sse_meta)):
        mkt_data = _load_single_market_full(
            mkt=mkt,
            dates=dates,
            s3=s3,
            cat=cat,
            legacy_meta=l_meta,
            ext_calendar=ext_calendar,
            daily_ref_unseal=daily_ref_unseal,
            open093505_cache_dir=args.open093505_cache_dir,
            sidecar_sha_map=sidecar_sha_map,
            industry_vocab=industry_vocab,
            code_vocab_global=code_vocab_global,
        )
        print(
            f"[LOAD-{mkt}] rows={mkt_data['n_rows']} base_cols={mkt_data['n_base_cols']} "
            f"track_a_buy={mkt_data['n_track_a_buy_cols']} total_cols={mkt_data['n_total_cols']} "
            f"legacy={mkt_data['n_legacy_cols']} load_s={mkt_data['load_seconds']}",
            flush=True,
        )
        market_stats[mkt] = {
            "n_rows": mkt_data["n_rows"],
            "n_features_base": mkt_data["n_base_cols"],
            "n_features_track_a": mkt_data["n_track_a_buy_cols"],
            "n_features_track_a_sell": mkt_data["n_total_cols"],
            "n_legacy_cols": mkt_data["n_legacy_cols"],
            "load_seconds": mkt_data["load_seconds"],
        }
        yr_by_di = np.array([int(d[:4]) for d in dates], dtype=np.int32)
        yr_rows = yr_by_di[mkt_data["day_idx"]]
        buckets_f: dict[str, dict[str, Any]] = {}
        for yr in np.unique(yr_rows).tolist():
            my = yr_rows == yr
            cnt_y = int(np.sum(my))
            h_y = int(np.sum(mkt_data["is_halted"][my]))
            s_y = int(np.sum(mkt_data["is_st"][my]))
            v_y = int(np.sum(mkt_data["valid_book"][my]))
            p_y = int(np.sum(mkt_data["decision_ns"][my] >= OPENING_ANCHOR_SLOT_V5_NS))
            buckets_f[f"{mkt}_{int(yr)}"] = {
                "rows": cnt_y, "halted_rows": h_y, "st_rows": s_y, "book_valid_rows": v_y, "post_093505_rows": p_y,
                "halted_rate": h_y / max(1, cnt_y), "st_rate": s_y / max(1, cnt_y), "book_valid_rate": v_y / max(1, cnt_y),
            }
        funnels[mkt] = {"by_exchange_year": buckets_f, "total_rows": int(mkt_data["n_rows"])}

        x_full = mkt_data["x_full"]
        x_base = x_full[:, : mkt_data["n_base_cols"]]
        x_a_buy = x_full[:, : mkt_data["n_track_a_buy_cols"]]
        spec_list: list[dict[str, Any]] = [
            {"key": "base", "x_buy_mat": x_base, "x_sell_mat": None, "model_tag": f"{mkt}_base", "fit_independent_sell": False, "record_rt": True, "collect_cap": True},
            {"key": "track_a", "x_buy_mat": x_a_buy, "x_sell_mat": x_full, "model_tag": f"{mkt}_track_a", "fit_independent_sell": True, "record_rt": True, "collect_cap": False},
        ]
        if args.mode in ("l0_30d", "full425d"):
            spec_list.extend([
                {"key": "093500", "x_buy_mat": x_base, "x_sell_mat": None, "model_tag": f"{mkt}_t3500", "fit_independent_sell": False, "slot_filter_mask": (mkt_data["decision_ns"] == 34_500_000_000_000), "record_rt": False, "collect_cap": False},
                {"key": "093505", "x_buy_mat": x_a_buy, "x_sell_mat": x_full, "model_tag": f"{mkt}_t3505", "fit_independent_sell": True, "slot_filter_mask": (mkt_data["decision_ns"] == OPENING_ANCHOR_SLOT_V5_NS), "record_rt": False, "collect_cap": False},
                {"key": "094000", "x_buy_mat": x_a_buy, "x_sell_mat": x_full, "model_tag": f"{mkt}_t0940", "fit_independent_sell": True, "slot_filter_mask": (mkt_data["decision_ns"] == 34_800_000_000_000), "record_rt": False, "collect_cap": False},
            ])
        spec_results = _fit_market_specs_parallel(
            data=mkt_data, specs=spec_list, folds=folds, runtime_ledger=rt_ledger
        )
        base_folds = spec_results["base"]
        a_folds = spec_results["track_a"]
        for fo in base_folds:
            cap_rows_by_fold.setdefault(fo["bounds"], []).extend(fo["cap_rows"])

        timing_folds: dict[str, list[dict[str, Any]]] = {}
        if args.mode in ("l0_30d", "full425d"):
            timing_folds["093500"] = spec_results["093500"]
            timing_folds["093505"] = spec_results["093505"]
            timing_folds["094000"] = spec_results["094000"]

        for vname, vcfg in variant_defs.items():
            if "timing" in vcfg:
                tk = vcfg["timing"]
                if tk not in timing_folds:
                    continue
                fo_use = timing_folds[tk]
            else:
                fo_use = a_folds if vcfg["use_a"] else base_folds
            em = _emit_market_orders(
                data=mkt_data, fold_outputs=fo_use, variant_cfg=vcfg, phi_table=phi_table, oid_start=oid_cursor, runtime_ledger=rt_ledger
            )
            oid_cursor = em["next_oid"]
            combined_orders[vname].extend(em["orders"])
            vm = variant_meta[vname]
            vm["n_intents"] += em["n_intents"]
            vm["skipped_high_tick"] += em["skipped_high_tick_cnt"]
            vm["skipped_neg_ev"] += em["skipped_neg_ev_cnt"]
            vm["skipped_entry_lock"] += em["skipped_entry_lock_cnt"]
            vm["unfilled_passive"] += em["unfilled_passive_cnt"]
            vm["act_pnls"].extend(em["active_full_pnls"])
            vm["pas_pnls"].extend(em["passive_full_pnls"])
            vm["scores"].extend(em["sig_scores"])
            vm["gross"].extend(em["real_gross_dm"])
            vm["cost"].extend(em["cost_est"])
            vm["days"].extend(em["sig_days"])
            vm["ctrl"].extend(em["ctrl_rows"])

        del x_base, x_a_buy, x_full, spec_list, spec_results, base_folds, a_folds, timing_folds, mkt_data
        gc.collect()
        pa.default_memory_pool().release_unused()

    eval_dates = sorted({dates[di] for (_tr, _va, te_lo, te_hi) in folds for di in range(te_lo, min(te_hi, len(dates)))})
    w_all_mkt, fb_all_mkt = _build_dynamic_weights_by_date(
        dates=dates, folds=folds, cap_rows_by_fold=cap_rows_by_fold, template_name=ALL_MKT_90_SPOT_10_CASH
    )
    w_conc, fb_conc = _build_dynamic_weights_by_date(
        dates=dates, folds=folds, cap_rows_by_fold=cap_rows_by_fold, template_name=CONCENTRATED_CAPACITY_BASKET
    )

    ledger_results: dict[str, LedgerRunResult] = {}
    table1_rows: dict[str, dict[str, Any]] = {}
    for vname, vcfg in variant_defs.items():
        if "timing" in vcfg and args.mode == "speed4d":
            continue
        is_conc = vcfg["tpl"] == CONCENTRATED_CAPACITY_BASKET
        lr, t1 = _merge_and_run_ledger(
            label=vname, eval_dates=eval_dates, orders=combined_orders[vname],
            template_name=vcfg["tpl"], f_fut=vcfg["f_fut"],
            enable_internal_netting=vcfg["net"], enable_t1_shadow_price=vcfg["lam"],
            weights_by_date=(w_conc if is_conc else w_all_mkt),
            fallback_weights=(fb_conc if is_conc else fb_all_mkt),
            runtime_ledger=rt_ledger,
        )
        ledger_results[vname] = lr
        table1_rows[vname] = t1

    base_lr = ledger_results["Baseline_Clean_AllMkt_90_10"]
    abc_lr = ledger_results["+ABC_Full_Modular_System"]
    abc_stress_lr = ledger_results["+ABC_Stressed_2s_HalfTick"]
    paired_hac = annotate_holm_bonferroni(
        {
            k: run_paired_hac_comparison(
                ledger_results[k].daily_pure_t0_net_bp,
                base_lr.daily_pure_t0_net_bp,
                n_comparisons=7,
            )
            for k in (
                "+A_Unbound_TraitSurprise_SellBan", "+B_TickAware_PassiveSelector",
                "+C_Top400_Netting_ShadowPrice", "+AB_Factors_And_PassiveExec",
                "+ABC_Full_Modular_System", "+ABC_AllMkt_100_0Cash", "+ABC_AllMkt_90_10Cash",
            )
        },
        alpha_family=0.05,
    )

    vm_abc = variant_meta["+ABC_Full_Modular_System"]
    red_team = run_red_team_four_questions(
        dates=eval_dates,
        daily_net_bp=abc_lr.daily_pure_t0_net_bp,
        daily_stressed_net_bp=abc_stress_lr.daily_pure_t0_net_bp,
        passive_full_denom_bp=float(np.mean(vm_abc["pas_pnls"])) if vm_abc["pas_pnls"] else 0.0,
        active_sweep_full_denom_bp=float(np.mean(vm_abc["act_pnls"])) if vm_abc["act_pnls"] else 0.0,
        signal_scores=np.asarray(vm_abc["scores"], dtype=np.float64),
        realized_gross_bp=np.asarray(vm_abc["gross"], dtype=np.float64),
        control_matrix=np.asarray(vm_abc["ctrl"], dtype=np.float64) if vm_abc["ctrl"] else np.empty((0, 4)),
    )
    cov_curve = (
        evaluate_coverage_curve(
            np.asarray(vm_abc["scores"], dtype=np.float64),
            np.asarray(vm_abc["gross"], dtype=np.float64),
            np.asarray(vm_abc["cost"], dtype=np.float64),
            np.asarray(vm_abc["days"], dtype=np.int64),
            notional_per_trade_rmb=50_000.0,
        )
        if vm_abc["scores"]
        else []
    )
    table2_abc = build_table2_bias_matrix(abc_lr.settled_trades, n_days=len(eval_dates))
    table3_abc = _build_table3_anonymized_cards(abc_lr)

    gross_by_day: dict[str, float] = {}
    for t in abc_lr.settled_trades:
        gross_by_day[t.date] = gross_by_day.get(t.date, 0.0) + t.notional_rmb * t.gross_mid_bp * 1e-4
    gross_only_daily = [(gross_by_day.get(d, 0.0) / INITIAL_EQUITY_RMB) * 1e4 for d in eval_dates]
    cost_ladder = {
        "zero_cost_daily_bp": float(np.mean(gross_only_daily)) if gross_only_daily else 0.0,
        "real_cost_daily_bp": float(abc_lr.mean_pure_t0_net_bp),
        "stressed_cost_daily_bp": float(abc_stress_lr.mean_pure_t0_net_bp),
    }

    non_const_req = ["stratified_phi_table"]
    if args.mode in ("l0_30d", "full425d"):
        non_const_req.append("km_right_censored_hazard")
    rt_ledger.assert_active(
        ["stratified_phi_table", "post_selection_shrinkage", "km_right_censored_hazard", "bellman_segment_lcb"],
        require_non_constant=non_const_req,
    )

    timing_comp = {
        k: table1_rows[k]
        for k in ("Anchor_093500_D4b_1mVWAP", "Anchor_093505_v5_Clean", "Anchor_094000_DelayedGrid")
        if k in table1_rows
    }

    receipt = {
        "schema": "t0_modular.dev_experiment_receipt.v3",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "mode": args.mode,
        "max_date_verified": assert_dev_max_date(dates, max_allowed=DEV_MAX_DATE),
        "holdout_touched": False,
        "mixed_container_io_filtered": True,
        "sse340_preopen_audit": sse_filter_audit,
        "szse344_preopen_audit": sz_filter_audit,
        "phi_v2_source": {"global_phi_p20": phi_table.global_phi_p20, "n_obs": phi_table.n_obs},
        "market_stats": market_stats,
        "total_wall_seconds": round(time.monotonic() - t0, 2),
        "data_funnels": funnels,
        "orthogonal_matrix_table1": [
            table1_rows[k]
            for k in (
                "Baseline_Clean_AllMkt_90_10", "+A_Unbound_TraitSurprise_SellBan",
                "+B_TickAware_PassiveSelector", "+C_Top400_Netting_ShadowPrice",
                "+AB_Factors_And_PassiveExec", "+ABC_Full_Modular_System", "+ABC_Stressed_2s_HalfTick",
            )
        ],
        "multi_basket_horse_race": [
            table1_rows[k]
            for k in ("+ABC_AllMkt_100_0Cash", "+ABC_AllMkt_90_10Cash", "+ABC_Full_Modular_System")
        ],
        "paired_hac_vs_baseline": paired_hac,
        "ledger_stats_by_variant": {
            k: {
                "n_intents": variant_meta[k]["n_intents"],
                "skipped_high_tick": variant_meta[k]["skipped_high_tick"],
                "skipped_neg_ev": variant_meta[k]["skipped_neg_ev"],
                "skipped_entry_lock": variant_meta[k]["skipped_entry_lock"],
                "unfilled_passive": variant_meta[k]["unfilled_passive"],
                "filled_trades": len(lr.settled_trades),
                "internal_netting_count": lr.internal_netting_count,
                "shadow_price_reject_count": lr.shadow_price_reject_count,
                "cash_reject_count": lr.cash_reject_count,
                "inventory_reject_count": lr.inventory_reject_count,
                "max_conservation_err_rmb": lr.max_conservation_err_rmb,
            }
            for k, lr in ledger_results.items()
        },
        "cost_ladder_abc": cost_ladder,
        "table2_bias_abc": table2_abc,
        "table3_cards_abc": table3_abc,
        "coverage_curve_abc": cov_curve,
        "timing_093500_093505_094000": timing_comp,
        "red_team_four_questions_abc": red_team,
        "runtime_invocations": rt_ledger.summary(),
        "trial_count_ledger": {
            "inherited_xshe": 9,
            "inherited_xshg": 4,
            "inherited_total": 13,
            "dev_matrix_comparisons": 7,
            "cumulative_dev_trials": 20,
            "holdout_trials": 0,
        },
    }
    assert_zero_security_codes(receipt, context=f"modular_receipt_{args.mode}")
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] mode={args.mode} wall={receipt['total_wall_seconds']}s saved={args.out_json}", flush=True)


if __name__ == "__main__":
    main()
