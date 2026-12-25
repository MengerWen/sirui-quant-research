"""端到端真实封存面板模块化实验驱动（严格 Dev-Only <= 2025-09-30，零 SQL，零证券代码出机）。

核心架构：
- 分市场（XSHE 344 列老因子、XSHG 340 列老因子）依次全量加载与独立建模，绝不跨市混池、绝不列截断；
- 每市场单块预分配 float32 特征矩阵 X_full（x_base 为零拷贝视图），避免 vstack 峰值翻倍；
- 纳入 C++ v5 09:35:05 全截面早盘锚点分片，严格执行 >= 09:35:05 且 timely_0x80 解锁门禁；
- M2 四段方差可加累积 LCB 选出最优持仓期限 h*，M3/M4 纵向同尺对齐 exit_ns、滑点与锁板风险；
- 阶段模式：speed4d（4 日速度/内存门）/ l0_30d（30 日四体制微基准）/ full425d（425 日完整开发期 OOF）。
"""
from __future__ import annotations

import os

for _env_k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_env_k, "2")

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gc
import json
import math
from pathlib import Path
import sys
import time
from typing import Any, Mapping, Sequence

import numpy as np
import pyarrow as pa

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
    MINUTE_NS,
    OPENING_ANCHOR_SLOT_V5_ID,
    OPENING_ANCHOR_SLOT_V5_NS,
    RuntimeInvocationLedger,
    Side,
    assert_dev_max_date,
    assert_zero_security_codes,
    classify_price_tick_tier,
    classify_session_bucket,
)
from research.t0_modular.m1_panel_clock import (
    detect_valid_two_sided_book,
    stratified_unbiased_subsample,
)
from research.t0_modular.m2_pure_prediction import (
    PredictionPacket,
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
from research.t0_track_b.panel_v2_schema import CUTOFF_L2_FEATURE_COLS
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
DEFAULT_OPEN093505_CACHE_DIR = Path("/home/wenjie/hdd-store/scratch/sirui/t0fp-open093505-v5-dev425")

FLAG_OPEN5M_TIMELY = 128  # 0x80

KEEP_GRID_TIMES_NS = frozenset({
    34_500_000_000_000,  # 09:35:00 (历史 D4b 1m VWAP 参考刻)
    34_800_000_000_000,  # 09:40:00 (延迟对照刻)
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

SNAP_SIDECAR_OVERRIDE_COLS: tuple[str, ...] = (
    "pre_bid1",
    "pre_ask1",
    "turnover_1m_rmb",
    "turnover_3m_rmb",
    "last_price",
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
    "entry_next_snap_bid1",
    "entry_next_snap_ask1",
    "entry_buy_sweep_extra_bp",
    "entry_sell_sweep_extra_bp",
    "pre_d10_ask_rmb",
    "pre_d10_bid_rmb",
    "pre_buy_sweep_25k_bp",
    "pre_buy_sweep_100k_bp",
    "pre_sell_sweep_25k_bp",
    "pre_sell_sweep_100k_bp",
)

TRAIT_SURPRISE_COLS: tuple[str, ...] = (
    "snap_l10_imb",
    "snap_flow_signed_60s",
    "snap_microprice_dev_bp",
    "rclock_5m_turn_surge_ratio",
)

_BOARD_LABELS = {0: "沪主板", 1: "科创板", 2: "深主板", 3: "创业板"}
_BOARD_CODES = {0: "60", 1: "688", 2: "00", 3: "300"}
_HORIZON_DUR_NS = (5 * MINUTE_NS, 15 * MINUTE_NS, 60 * MINUTE_NS, 0)
_CODE_IDX_OFFSET = {"XSHE": 0, "XSHG": 100_000}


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
    safe_day_rel = {d: str(day_rel[d]).replace("\\", "/") for d in kept_dates if d in day_rel}
    return (
        {
            "exchange": "XSHE",
            "columns": cols,
            "dates": kept_dates,
            "unlock_clock_ns": int(doc.get("unlock_clock_ns", OPENING_ANCHOR_SLOT_V5_NS)),
            "day_to_rel_shard_path": safe_day_rel,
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


def _mid(b: np.ndarray, a: np.ndarray) -> np.ndarray:
    bf = np.asarray(b, dtype=np.float64)
    af = np.asarray(a, dtype=np.float64)
    ok = np.isfinite(bf) & np.isfinite(af) & (bf > 0.0) & (af >= bf)
    return np.where(ok, 0.5 * (bf + af), np.nan)


def _find_f54_and_prod_indices(legacy_cols: Sequence[str]) -> list[tuple[str, int, dict[str, int]]]:
    """按子串匹配（兼容 XSHE old__ 前缀与 XSHG 无前缀）提取买卖双边 F54 与 F91..F96 索引。"""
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


def _load_w4_daily_lookup(
    s3: Any,
    cat: DevSealedCatalog,
    mkt: str,
    date_set: set[str],
) -> dict[str, tuple[dict[str, int], np.ndarray]]:
    key = f"{S3_W4_TRACK2}/daily_priors_w4_{mkt.lower()}.parquet"
    raw = s3.get_large(key)
    tbl = cat.read_parquet_bytes(raw, columns=["date", "code", *W4_DAILY_COLS], source_label=key, date_col="date")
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


def _read_sidecar_day(
    cache_dir: Path,
    day: str,
    mkt_prefix_filter: tuple[str, ...],
    cat: DevSealedCatalog,
) -> dict[str, dict[str, Any]]:
    pq_path = cache_dir / f"{day}.parquet"
    if not pq_path.is_file():
        raise FileNotFoundError(f"缺少 09:35:05 v5 全截面锚点分片: {pq_path}")
    tbl = cat.read_parquet(pq_path, partition_date=day, date_col="date")
    codes = [str(c).zfill(6) for c in tbl["code"].to_pylist()]
    dec = tbl["decision_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    av_max = tbl["max_feature_available_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    nx_av = tbl["entry_next_snap_avail_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
    if not np.all(dec == OPENING_ANCHOR_SLOT_V5_NS):
        raise AssertionError(f"sidecar {day}: decision_at_ns != 09:35:05")
    if not np.all(av_max <= OPENING_ANCHOR_SLOT_V5_NS):
        raise AssertionError(f"sidecar {day}: max_feature_available_at_ns > 09:35:05")
    locf_min_avail_ns = OPENING_ANCHOR_SLOT_V5_NS - 120 * 1_000_000_000
    next_snap_max_avail_ns = OPENING_ANCHOR_SLOT_V5_NS + 60 * 1_000_000_000
    is_empty = nx_av == 0
    is_fresh_next = (nx_av > OPENING_ANCHOR_SLOT_V5_NS) & (nx_av <= next_snap_max_avail_ns)
    is_locf_resting = (nx_av >= locf_min_avail_ns) & (nx_av <= OPENING_ANCHOR_SLOT_V5_NS)
    if np.any(~(is_empty | is_fresh_next | is_locf_resting)):
        raise AssertionError(f"sidecar {day}: entry_next_snap_avail_ns 违背三态契约")

    cols_np = {c: tbl[c].to_numpy(zero_copy_only=False) for c in ("open5m_timely_stock", "state_flags", *SNAP_SIDECAR_OVERRIDE_COLS)}
    out: dict[str, dict[str, Any]] = {}
    for i, cs in enumerate(codes):
        if cs.startswith(mkt_prefix_filter):
            out[cs] = {k: cols_np[k][i] for k in cols_np}
    return out


def _load_single_market_full(
    *,
    mkt: str,
    dates: Sequence[str],
    s3: Any,
    cat: DevSealedCatalog,
    legacy_meta: dict[str, Any],
    ext_calendar: Sequence[str],
    open093505_cache_dir: Path,
    industry_vocab: dict[str, int],
    code_vocab_global: dict[str, int],
) -> dict[str, Any]:
    """全量无截断加载单一市场（XSHE 含 344 老因子 / XSHG 含 340 老因子），单块 X_full 预分配。"""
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

    # 2. Wave 4 Track 2 日频特征（含 w4_s8 09:35:05 解锁列）
    w4_daily_by_day = _load_w4_daily_lookup(s3, cat, mkt, set(dates))

    # 3. 构造完整白名单特征名并执行 AST/黑名单/事后深度硬断言
    n_snap = len(BASE_SNAP_FEATURES)
    next_cid_map = {"XSHE": 0, "XSHG": 100_000}
    for cs, cid in code_vocab_global.items():
        if 0 <= cid < 100_000 and cid >= next_cid_map["XSHE"]:
            next_cid_map["XSHE"] = cid + 1
        elif 100_000 <= cid < 200_000 and cid >= next_cid_map["XSHG"]:
            next_cid_map["XSHG"] = cid + 1
    n_l2 = len(CUTOFF_L2_FEATURE_COLS) + 1  # + valid mask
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
    extra_a_names: list[str] = [
        *unbound_names,
        *[f"trait20__{c}" for c in TRAIT_SURPRISE_COLS],
        *[f"sur20__{c}" for c in TRAIT_SURPRISE_COLS],
        "overnight_ind_resid_gap_rev_bp",
        "impact_elasticity_1m",
        "depth_l10_asym",
        "sell_exhaustion_score",
    ]
    all_feature_names = [*base_feature_names, *extra_a_names]
    assert_no_post_entry_depth_leakage(all_feature_names)
    assert_feature_columns_whitelist_and_blacklist(all_feature_names, whitelist=set(all_feature_names))
    n_extra_a = len(extra_a_names)
    n_total_cols = n_base + n_extra_a

    # 4. 流式并发预取每日 S3 分片（保存轻量日级切片，避免 2× vstack 副本峰值）
    def _fetch_day_blobs(day: str) -> tuple[str, bytes, bytes, bytes, bytes, bytes | None]:
        b_snap = s3.get_large(f"{snap_prefix}/{day}.parquet")
        b_l2 = s3.get_large(f"{l2_prefix}/{day}.parquet")
        b_w4m = s3.get_large(f"{S3_W4_TRACK2}/minute_features_w4_{mkt.lower()}/{day}.parquet")
        b_rcpt: bytes | None = None
        if mkt == "XSHE":
            rel = legacy_meta["day_to_rel_shard_path"][day]
            b_leg = s3.get_large(f"{S3_SZSE344_PREFIX}/{rel}")
        else:
            b_leg = s3.get_large(legacy_meta["day_to_s3_shard_key"][day])
            b_rcpt = s3.get_large(legacy_meta["day_to_s3_receipt_key"][day])
        return day, b_snap, b_l2, b_w4m, b_leg, b_rcpt

    day_x_slices: list[np.ndarray] = []
    meta_lists: dict[str, list[np.ndarray]] = {
        k: []
        for k in (
            "day_idx", "code_idx", "board_id", "industry_id", "decision_ns", "slot_id", "state_flags",
            "mid_px", "bid1_px", "ask1_px", "d10_ask_rmb", "d10_bid_rmb", "turnover_1m", "turnover_3m",
            "lu_px", "ld_px", "en_buy_px", "en_sell_px", "en_buy_sw_bp", "en_sell_sw_bp", "en_1m_vwap",
            "seg_ret_bp", "exit5_bid", "exit5_ask", "exit15_bid", "exit15_ask",
            "exit60_bid", "exit60_ask", "close_bid", "close_ask", "open_gap_bp",
        )
    }

    batch_sz = 8
    idx_off_snap = 0
    idx_off_drift = n_snap
    idx_off_l2 = idx_off_drift + 1
    idx_off_barra = idx_off_l2 + n_l2
    idx_off_w4d = idx_off_barra + n_barra
    idx_off_w4m = idx_off_w4d + n_w4_d
    idx_off_leg = idx_off_w4m + n_w4_m
    s8_local_idx = list(W4_DAILY_COLS).index("w4_s8_t1_gain_overhang_x_gap_exhaustion")

    with ThreadPoolExecutor(max_workers=6) as pool:
        for b0 in range(0, len(dates), batch_sz):
            b_days = list(dates[b0 : b0 + batch_sz])
            for rel_i, (d_s, b_snap, b_l2, b_w4m, b_leg, b_rcpt) in enumerate(pool.map(_fetch_day_blobs, b_days)):
                di = b0 + rel_i
                if mkt == "XSHG":
                    if b_rcpt is None:
                        raise FileNotFoundError(f"SSE340 receipt 缺失: {d_s}")
                    from hashlib import sha256 as _sha256

                    rcpt_doc = json.loads(b_rcpt.decode("utf-8"))
                    p_arts = [a for a in rcpt_doc.get("artifacts", ()) if a.get("role") == "panel"]
                    if len(p_arts) != 1 or _sha256(b_leg).hexdigest() != str(p_arts[0]["sha256"]):
                        raise RuntimeError(f"SSE340 receipt SHA-256 校验失败: {d_s}")

                snap_tbl = cat.read_parquet_bytes(b_snap, source_label=f"{snap_prefix}/{d_s}.parquet")
                dec_all = snap_tbl["decision_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
                keep_m = np.isin(dec_all, list(KEEP_GRID_TIMES_NS)) | (
                    (dec_all >= OPENING_ANCHOR_SLOT_V5_NS) & (dec_all <= 34_560_000_000_000)
                )
                rows_keep = np.flatnonzero(keep_m)
                sub = snap_tbl.take(pa.array(rows_keep, type=pa.int64()))
                n_sub = sub.num_rows
                if n_sub == 0:
                    continue

                codes_sub = [str(c).zfill(6) for c in sub["code"].to_pylist()]
                slots_sub = sub["slot_id"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
                dec_sub = sub["decision_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
                flags_sub = sub["state_flags"].to_numpy(zero_copy_only=False).astype(np.uint8, copy=False)

                # 建立 09:35:00 行索引（供 sidecar 继承静态 auc/etf/exit 标签与计算 09:35:00->09:35:05 漂移）
                row_3500_by_code: dict[str, int] = {}
                timely_stock_by_code: dict[str, bool] = {}
                for i, cs in enumerate(codes_sub):
                    if dec_sub[i] == 34_500_000_000_000:
                        row_3500_by_code[cs] = i
                    if dec_sub[i] >= OPENING_ANCHOR_SLOT_V5_NS and (int(flags_sub[i]) & FLAG_OPEN5M_TIMELY) != 0:
                        timely_stock_by_code[cs] = True

                # 读取 sealed 09:35:05 v5 全截面 sidecar 分片
                sc_map = _read_sidecar_day(open093505_cache_dir, d_s, mkt_prefixes, cat)
                sc_pairs = [(cs, row_3500_by_code[cs], sc_map[cs]) for cs in sorted(sc_map.keys()) if cs in row_3500_by_code]
                n_sc = len(sc_pairs)
                n_tot = n_sub + n_sc

                # L2 v3 连接（原 sub 按 (code, decision_at_ns)；sidecar 行继承同股 09:35:00 因果 L2）
                l2_tbl = cat.read_parquet_bytes(b_l2, source_label=f"{l2_prefix}/{d_s}.parquet")
                l2_sub_mat, l2_sub_vm = _join_l2_by_code_decision_ns(
                    np.asarray(codes_sub, dtype=object), dec_sub, l2_tbl
                )
                l2_mat = np.full((n_tot, len(CUTOFF_L2_FEATURE_COLS)), np.nan, dtype=np.float32)
                l2_vm = np.zeros(n_tot, dtype=np.float32)
                l2_mat[:n_sub] = l2_sub_mat
                l2_vm[:n_sub] = l2_sub_vm
                if n_sc > 0:
                    src_idxs = np.array([p[1] for p in sc_pairs], dtype=np.int64)
                    l2_mat[n_sub:] = l2_sub_mat[src_idxs]
                    l2_vm[n_sub:] = l2_sub_vm[src_idxs]
                del l2_tbl, l2_sub_mat, l2_sub_vm

                codes_tot = codes_sub + [p[0] for p in sc_pairs]
                dec_tot = np.empty(n_tot, dtype=np.int64)
                dec_tot[:n_sub] = dec_sub
                dec_tot[n_sub:] = OPENING_ANCHOR_SLOT_V5_NS
                slot_tot = np.empty(n_tot, dtype=np.int64)
                slot_tot[:n_sub] = slots_sub
                slot_tot[n_sub:] = OPENING_ANCHOR_SLOT_V5_ID
                flags_tot = np.empty(n_tot, dtype=np.uint8)
                flags_tot[:n_sub] = flags_sub
                for j, (cs, _si, sd) in enumerate(sc_pairs):
                    fl = int(sd["state_flags"])
                    if int(sd["open5m_timely_stock"]) == 1 or timely_stock_by_code.get(cs, False):
                        fl |= FLAG_OPEN5M_TIMELY
                    flags_tot[n_sub + j] = fl

                # W4 Track 2 分钟特征严格因果对齐（grid == / sidecar & wakeup backward <= 90s）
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

                # 组装轻量基础数组（价格、入场价、退出报价、4段收益）
                def _ext_col(
                    cname: str,
                    src_idx: np.ndarray | None = None,
                    sub_tbl: pa.Table = sub,
                ) -> np.ndarray:
                    arr = sub_tbl[cname].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
                    if src_idx is None:
                        return arr
                    out_c = np.empty(n_tot, dtype=np.float32)
                    out_c[:n_sub] = arr
                    if cname in SNAP_SIDECAR_OVERRIDE_COLS:
                        out_c[n_sub:] = np.array([float(p[2][cname]) for p in sc_pairs], dtype=np.float32)
                    else:
                        out_c[n_sub:] = arr[src_idx]
                    return out_c

                src_idx_sc = np.array([p[1] for p in sc_pairs], dtype=np.int64) if n_sc > 0 else np.empty(0, dtype=np.int64)
                bid1 = _ext_col("pre_bid1", src_idx_sc)
                ask1 = _ext_col("pre_ask1", src_idx_sc)
                mid0 = _mid(bid1, ask1)
                d10_ask = _ext_col("pre_d10_ask_rmb", src_idx_sc)
                d10_bid = _ext_col("pre_d10_bid_rmb", src_idx_sc)
                t1m = _ext_col("turnover_1m_rmb", src_idx_sc)
                t3m = _ext_col("turnover_3m_rmb", src_idx_sc)
                dist_lu = _ext_col("dist_to_limit_up_bp", src_idx_sc)
                dist_ld = _ext_col("dist_to_limit_down_bp", src_idx_sc)
                lu_px = np.where(np.isfinite(mid0) & np.isfinite(dist_lu), mid0 * (1.0 + dist_lu * 1e-4), mid0 * 1.10)
                ld_px = np.where(np.isfinite(mid0) & np.isfinite(dist_ld), mid0 * (1.0 - dist_ld * 1e-4), mid0 * 0.90)

                en_ask = _ext_col("entry_next_snap_ask1", src_idx_sc)
                en_bid = _ext_col("entry_next_snap_bid1", src_idx_sc)
                en_bsw = np.nan_to_num(_ext_col("entry_buy_sweep_extra_bp", src_idx_sc), nan=0.0)
                en_ssw = np.nan_to_num(_ext_col("entry_sell_sweep_extra_bp", src_idx_sc), nan=0.0)
                en_vwap = _ext_col("entry_1m_vwap", src_idx_sc)
                open_gap = _ext_col("open_gap_rclock_bp", src_idx_sc)

                e5_b = _ext_col("exit_5m_bid1", src_idx_sc)
                e5_a = _ext_col("exit_5m_ask1", src_idx_sc)
                e15_b = _ext_col("exit_15m_bid1", src_idx_sc)
                e15_a = _ext_col("exit_15m_ask1", src_idx_sc)
                e60_b = _ext_col("exit_60m_bid1", src_idx_sc)
                e60_a = _ext_col("exit_60m_ask1", src_idx_sc)
                ec_b = _ext_col("close_1456_bid1", src_idx_sc)
                ec_a = _ext_col("close_1456_ask1", src_idx_sc)

                m5 = _mid(e5_b, e5_a)
                m15 = _mid(e15_b, e15_a)
                m60 = _mid(e60_b, e60_a)
                mc = _mid(ec_b, ec_a)
                seg0 = np.where((mid0 > 0) & (m5 > 0), (m5 / mid0 - 1.0) * 1e4, np.nan)
                seg1 = np.where((m5 > 0) & (m15 > 0), (m15 / m5 - 1.0) * 1e4, np.nan)
                seg2 = np.where((m15 > 0) & (m60 > 0), (m60 / m15 - 1.0) * 1e4, np.nan)
                seg3 = np.where((m60 > 0) & (mc > 0), (mc / m60 - 1.0) * 1e4, np.nan)
                seg_mat = np.column_stack([seg0, seg1, seg2, seg3]).astype(np.float32)

                # 单日基础特征矩阵（float32）
                x_day = np.full((n_tot, n_base), np.nan, dtype=np.float32)
                for j, cname in enumerate(BASE_SNAP_FEATURES):
                    x_day[:, idx_off_snap + j] = _ext_col(cname, src_idx_sc)
                # 09:35:00 -> 09:35:05 实时漂移（仅 >= 09:35:05 行可见）
                if n_sc > 0:
                    mid_3500 = mid0[src_idx_sc]
                    mid_3505 = mid0[n_sub:]
                    x_day[n_sub:, idx_off_drift] = np.where(
                        (mid_3500 > 0) & (mid_3505 > 0), (mid_3505 / mid_3500 - 1.0) * 1e4, np.nan
                    ).astype(np.float32)
                x_day[:, idx_off_l2 : idx_off_l2 + len(CUTOFF_L2_FEATURE_COLS)] = l2_mat
                x_day[:, idx_off_l2 + len(CUTOFF_L2_FEATURE_COLS)] = l2_vm

                # Barra-17 + 申万行业 id
                ind_tot = np.full(n_tot, -1, dtype=np.int32)
                b_entry = barra_by_day.get(d_s)
                if b_entry is not None:
                    b_map, b_mat, b_inds = b_entry
                    for i, cs in enumerate(codes_tot):
                        ri = b_map.get(cs)
                        if ri is not None:
                            x_day[i, idx_off_barra : idx_off_barra + n_barra] = b_mat[ri]
                            ind_tot[i] = b_inds[ri]

                # W4 Track 2 日频（w4_s8 严锁 >= 09:35:05 且 timely_0x80）
                w4d_entry = w4_daily_by_day.get(d_s)
                unlocked = (dec_tot >= OPENING_ANCHOR_SLOT_V5_NS) & ((flags_tot & FLAG_OPEN5M_TIMELY) != 0)
                if w4d_entry is not None:
                    w_map, w_mat = w4d_entry
                    for i, cs in enumerate(codes_tot):
                        ri = w_map.get(cs)
                        if ri is not None:
                            x_day[i, idx_off_w4d : idx_off_w4d + n_w4_d] = w_mat[ri]
                            if not unlocked[i]:
                                x_day[i, idx_off_w4d + s8_local_idx] = np.nan
                x_day[:, idx_off_w4m : idx_off_w4m + n_w4_m] = w4m_mat

                # 全量老因子（XSHE 全部 344 列 / XSHG 全部 340 列），严锁 >= 09:35:05 且 timely_0x80！
                leg_tbl = cat.read_parquet_bytes(
                    b_leg, columns=["code", *legacy_cols], source_label=f"{mkt}_legacy/{d_s}"
                )
                leg_codes = [str(c).zfill(6) for c in leg_tbl["code"].to_pylist()]
                leg_map = {c: i for i, c in enumerate(leg_codes)}
                leg_mat = np.column_stack(
                    [leg_tbl[c].to_numpy(zero_copy_only=False).astype(np.float32, copy=False) for c in legacy_cols]
                )
                del leg_tbl
                unl_rows = np.flatnonzero(unlocked)
                leg_hit_r: list[int] = []
                leg_hit_src: list[int] = []
                for ri in unl_rows.tolist():
                    li = leg_map.get(codes_tot[ri])
                    if li is not None:
                        leg_hit_r.append(ri)
                        leg_hit_src.append(li)
                if leg_hit_r:
                    x_day[np.asarray(leg_hit_r, dtype=np.int64), idx_off_leg : idx_off_leg + n_legacy] = leg_mat[
                        np.asarray(leg_hit_src, dtype=np.int64)
                    ]
                del leg_mat

                # 映射代码到全市场唯一整数（XSHE 0.. / XSHG 100000..）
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

                day_x_slices.append(x_day)
                meta_lists["day_idx"].append(np.full(n_tot, di, dtype=np.int64))
                meta_lists["code_idx"].append(c_idx)
                meta_lists["board_id"].append(b_arr)
                meta_lists["industry_id"].append(ind_tot)
                meta_lists["decision_ns"].append(dec_tot)
                meta_lists["slot_id"].append(slot_tot)
                meta_lists["state_flags"].append(flags_tot)
                meta_lists["mid_px"].append(mid0.astype(np.float32))
                meta_lists["bid1_px"].append(bid1)
                meta_lists["ask1_px"].append(ask1)
                meta_lists["d10_ask_rmb"].append(d10_ask)
                meta_lists["d10_bid_rmb"].append(d10_bid)
                meta_lists["turnover_1m"].append(t1m)
                meta_lists["turnover_3m"].append(t3m)
                meta_lists["lu_px"].append(lu_px.astype(np.float32))
                meta_lists["ld_px"].append(ld_px.astype(np.float32))
                meta_lists["en_buy_px"].append(en_ask)
                meta_lists["en_sell_px"].append(en_bid)
                meta_lists["en_buy_sw_bp"].append(en_bsw)
                meta_lists["en_sell_sw_bp"].append(en_ssw)
                meta_lists["en_1m_vwap"].append(en_vwap)
                meta_lists["seg_ret_bp"].append(seg_mat)
                meta_lists["exit5_bid"].append(e5_b)
                meta_lists["exit5_ask"].append(e5_a)
                meta_lists["exit15_bid"].append(e15_b)
                meta_lists["exit15_ask"].append(e15_a)
                meta_lists["exit60_bid"].append(e60_b)
                meta_lists["exit60_ask"].append(e60_a)
                meta_lists["close_bid"].append(ec_b)
                meta_lists["close_ask"].append(ec_a)
                meta_lists["open_gap_bp"].append(open_gap)
                del snap_tbl, sub, b_snap, b_l2, b_w4m, b_leg, b_rcpt

    # 5. 单块预分配 X_full（一次 malloc，x_base 为零拷贝视图）
    total_rows = int(sum(s.shape[0] for s in day_x_slices))
    x_full = np.empty((total_rows, n_total_cols), dtype=np.float32)
    cur = 0
    for i in range(len(day_x_slices)):
        sl = day_x_slices[i]
        nr = sl.shape[0]
        x_full[cur : cur + nr, :n_base] = sl
        cur += nr
        day_x_slices[i] = None  # type: ignore[assignment]
    del day_x_slices
    gc.collect()

    out: dict[str, Any] = {
        "market": mkt,
        "dates": list(dates),
        "n_rows": total_rows,
        "n_base_cols": n_base,
        "n_total_cols": n_total_cols,
        "n_legacy_cols": n_legacy,
        "base_feature_names": base_feature_names,
        "all_feature_names": all_feature_names,
        "x_full": x_full,
    }
    for k, arr_list in meta_lists.items():
        if k == "seg_ret_bp":
            out[k] = np.vstack(arr_list).astype(np.float64)
        elif k in ("day_idx", "code_idx", "board_id", "industry_id", "decision_ns", "slot_id", "state_flags"):
            out[k] = np.concatenate(arr_list)
        else:
            out[k] = np.concatenate(arr_list).astype(np.float64)
        meta_lists[k] = []
    del meta_lists

    # 原地分离平静零态 vs 缺数/停牌（零整矩阵副本！）
    buy_ok, sell_ok = detect_valid_two_sided_book(
        out["bid1_px"], out["ask1_px"], np.ones(total_rows), np.ones(total_rows), out["lu_px"], out["ld_px"]
    )
    is_halted = (out["state_flags"] & 4) != 0
    valid_calm = (~is_halted) & (buy_ok | sell_ok)
    sparse_cols = list(range(idx_off_leg, idx_off_leg + n_legacy))
    if np.any(valid_calm):
        for ci in sparse_cols:
            col_v = x_full[:, ci]
            fill_m = valid_calm & np.isnan(col_v)
            if np.any(fill_m):
                col_v[fill_m] = 0.0
    # 严守 09:35:00 及未及时股票的 legacy 与 w4_s8 仍为 NaN（不得被静默填 0）
    locked_rows = ~((out["decision_ns"] >= OPENING_ANCHOR_SLOT_V5_NS) & ((out["state_flags"] & FLAG_OPEN5M_TIMELY) != 0))
    if np.any(locked_rows):
        x_full[locked_rows, idx_off_leg : idx_off_leg + n_legacy] = np.nan
        x_full[locked_rows, idx_off_w4d + s8_local_idx] = np.nan

    # 原地填充 Track A 增强列 [n_base : n_total_cols]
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
    # 隔夜行业残差跳空（严格同日 <= 09:30 开盘价与 Barra 行业均值）
    og = out["open_gap_bp"]
    d_arr = out["day_idx"]
    ind_arr = out["industry_id"]
    resid_gap = np.full(total_rows, np.nan, dtype=np.float32)
    m_3500 = (out["decision_ns"] == 34_500_000_000_000) & np.isfinite(og) & (ind_arr >= 0)
    ind_tot_keys = d_arr * 1000 + np.maximum(0, ind_arr)
    if np.any(m_3500):
        m_valid_g = np.isfinite(og) & (ind_arr >= 0)
        key_max = int(np.max(ind_tot_keys)) + 1
        sum_k = np.bincount(ind_tot_keys[m_3500], weights=og[m_3500], minlength=key_max)
        cnt_k = np.bincount(ind_tot_keys[m_3500], minlength=key_max)
        has_mu = m_valid_g & (cnt_k[ind_tot_keys] >= 2)
        if np.any(has_mu):
            resid_gap[has_mu] = (-(og[has_mu] - sum_k[ind_tot_keys[has_mu]] / cnt_k[ind_tot_keys[has_mu]])).astype(np.float32)
    x_full[:, wr_c] = resid_gap
    wr_c += 1
    # 条件冲击弹性 + 十档深度非对称 + 独立卖先力竭分
    ret1m = x_full[:, idx_off_snap + BASE_SNAP_FEATURES.index("ret_1m_bp")].astype(np.float64)
    fl_m = np.maximum(0.1, np.nan_to_num(out["turnover_1m"], nan=0.0) / 1e6)
    x_full[:, wr_c] = np.clip(np.abs(ret1m) / fl_m, 0.0, 200.0).astype(np.float32)
    wr_c += 1
    bd = np.maximum(0.0, np.nan_to_num(out["d10_bid_rmb"], nan=0.0))
    ad = np.maximum(0.0, np.nan_to_num(out["d10_ask_rmb"], nan=0.0))
    x_full[:, wr_c] = ((bd - ad) / np.maximum(1.0, bd + ad)).astype(np.float32)
    wr_c += 1
    uw = np.nan_to_num(x_full[:, idx_off_snap + BASE_SNAP_FEATURES.index("rclock_5m_upper_wick_ratio")], nan=0.0)
    rf = np.nan_to_num(-x_full[:, idx_off_snap + BASE_SNAP_FEATURES.index("ret_3m_bp")] / 100.0, nan=0.0)
    lbd = np.nan_to_num(-x_full[:, idx_off_snap + BASE_SNAP_FEATURES.index("snap_flow_signed_60s")], nan=0.0)
    sell_score, sell_limit_ban = compute_sell_exhaustion_score_with_limit_ban(
        upper_wick_ratio=uw,
        retest_fail_count=rf,
        large_buy_decay=lbd,
        sector_limit_up_breadth_drop=np.zeros(total_rows, dtype=np.float64),
        mid_px=out["mid_px"],
        limit_up_px=out["lu_px"],
        min_dist_to_limit_up_bp=150.0,
    )
    x_full[:, wr_c] = sell_score.astype(np.float32)
    wr_c += 1
    assert wr_c == n_total_cols, f"Track A 列写入不对齐: {wr_c} != {n_total_cols}"

    out["sell_limit_ban"] = sell_limit_ban
    out["valid_book"] = buy_ok | sell_ok
    out["is_halted"] = is_halted
    out["is_st"] = (out["state_flags"] & 2) != 0
    out["prior_sigma_bp"] = compute_causal_stock_slot_sigma_bp(
        out["seg_ret_bp"][:, 0], out["day_idx"], out["code_idx"], out["slot_id"], out["board_id"], lookback_days=20
    )
    out["load_seconds"] = round(time.monotonic() - t0, 2)
    return out


def _fit_market_folds_parallel(
    *,
    data: dict[str, Any],
    x_mat: np.ndarray,
    folds: list[tuple[int, int, int, int]],
    model_tag: str,
    fit_independent_sell: bool,
    slot_filter_mask: np.ndarray | None = None,
    runtime_ledger: RuntimeInvocationLedger | None = None,
) -> list[dict[str, Any]]:
    """按 8 路线程池 × 2 核 BLAS 并行拟合各独立折叠，返回每折预测包与索引。"""
    day_idx = data["day_idx"]
    board_id = data["board_id"]
    dec_ns = data["decision_ns"]
    slot_id = data["slot_id"]
    mid_px = data["mid_px"]
    bid1 = data["bid1_px"]
    ask1 = data["ask1_px"]
    lu_px = data["lu_px"]
    ld_px = data["ld_px"]
    seg_ret = data["seg_ret_bp"]
    prior_sigma = data["prior_sigma_bp"]
    valid_book = data["valid_book"]
    if slot_filter_mask is not None:
        valid_book = valid_book & slot_filter_mask

    # 各期限锁板判定（买先看卖一/买一是否封跌停无法平仓；卖先看买一/卖一是否封涨停无法买回）
    lock_buy_h = np.vstack([
        valid_book & np.isfinite(data["exit5_bid"]) & (data["exit5_bid"] <= ld_px + 1e-4),
        valid_book & np.isfinite(data["exit15_bid"]) & (data["exit15_bid"] <= ld_px + 1e-4),
        valid_book & np.isfinite(data["exit60_bid"]) & (data["exit60_bid"] <= ld_px + 1e-4),
        valid_book & np.isfinite(data["close_bid"]) & (data["close_bid"] <= ld_px + 1e-4),
    ])
    lock_sell_h = np.vstack([
        valid_book & np.isfinite(data["exit5_ask"]) & (data["exit5_ask"] >= lu_px - 1e-4),
        valid_book & np.isfinite(data["exit15_ask"]) & (data["exit15_ask"] >= lu_px - 1e-4),
        valid_book & np.isfinite(data["exit60_ask"]) & (data["exit60_ask"] >= lu_px - 1e-4),
        valid_book & np.isfinite(data["close_ask"]) & (data["close_ask"] >= lu_px - 1e-4),
    ])
    lock_buy_any = lock_buy_h[2] | lock_buy_h[3]
    lock_sell_any = lock_sell_h[2] | lock_sell_h[3]
    all_fin_seg = np.all(np.isfinite(seg_ret), axis=1)

    def _run_one_fold(f_bounds: tuple[int, int, int, int]) -> dict[str, Any] | None:
        tr_lo, va_lo, te_lo, te_hi = f_bounds
        tr_idx = np.flatnonzero(valid_book & (day_idx >= tr_lo) & (day_idx < va_lo) & all_fin_seg)
        va_idx = np.flatnonzero(valid_book & (day_idx >= va_lo) & (day_idx < te_lo) & all_fin_seg)
        te_idx = np.flatnonzero(valid_book & (day_idx >= te_lo) & (day_idx < te_hi) & all_fin_seg)
        if len(tr_idx) < 30 or len(va_idx) < 15 or len(te_idx) < 5:
            return None
        fold_rt = RuntimeInvocationLedger() if runtime_ledger is not None else None
        tr_sub = stratified_unbiased_subsample(tr_idx, day_idx, board_id, dec_ns, max_rows=20_000)
        va_sub = stratified_unbiased_subsample(va_idx, day_idx, board_id, dec_ns, max_rows=10_000)
        hist_buy_nz = np.flatnonzero((day_idx < (te_lo - 1)) & lock_buy_any)
        hist_buy_boards = [_BOARD_LABELS[int(board_id[i])] for i in hist_buy_nz]

        km_buy = fit_right_censored_km_prior(
            day_idx=day_idx[hist_buy_nz],
            settle_day_idx=day_idx[hist_buy_nz],
            is_locked=np.ones(len(hist_buy_nz), dtype=bool),
            cutoff_limit_ret_bp=np.zeros(len(hist_buy_nz)),
            realized_ret_bp=np.full(len(hist_buy_nz), -180.0),
            board_labels=hist_buy_boards,
            fold_start_day_idx=te_lo,
            purge_days=1,
            min_obs=5,
        )
        te_boards = [_BOARD_LABELS[int(board_id[i])] for i in te_idx]
        buy_pkt: PredictionPacket = fit_predict_segments_fold(
            model_slot=f"{model_tag}_buy",
            x_train=x_mat[tr_sub],
            y_seg_train_bp=seg_ret[tr_sub],
            sigma_train_bp=prior_sigma[tr_sub],
            x_val=x_mat[va_sub],
            y_seg_val_bp=seg_ret[va_sub],
            sigma_val_bp=prior_sigma[va_sub],
            day_val=day_idx[va_sub],
            x_test=x_mat[te_idx],
            sigma_test_bp=prior_sigma[te_idx],
            day_test=day_idx[te_idx],
            km_prior=km_buy,
            test_board_labels=te_boards,
            day_train=day_idx[tr_sub],
            slot_train=slot_id[tr_sub],
            slot_val=slot_id[va_sub],
            enforce_cross_sectional_demean=True,
            alpha_base=40.0,
            runtime_ledger=fold_rt,
        )
        sell_pkt: PredictionPacket | None = None
        if fit_independent_sell:
            hist_sell_nz = np.flatnonzero((day_idx < (te_lo - 1)) & lock_sell_any)
            hist_sell_boards = [_BOARD_LABELS[int(board_id[i])] for i in hist_sell_nz]
            km_sell = fit_right_censored_km_prior(
                day_idx=day_idx[hist_sell_nz],
                settle_day_idx=day_idx[hist_sell_nz],
                is_locked=np.ones(len(hist_sell_nz), dtype=bool),
                cutoff_limit_ret_bp=np.zeros(len(hist_sell_nz)),
                realized_ret_bp=np.full(len(hist_sell_nz), -180.0),
                board_labels=hist_sell_boards,
                fold_start_day_idx=te_lo,
                purge_days=1,
                min_obs=5,
            )
            sell_pkt = fit_predict_segments_fold(
                model_slot="sell_exhaustion",
                x_train=x_mat[tr_sub],
                y_seg_train_bp=-seg_ret[tr_sub],
                sigma_train_bp=prior_sigma[tr_sub],
                x_val=x_mat[va_sub],
                y_seg_val_bp=-seg_ret[va_sub],
                sigma_val_bp=prior_sigma[va_sub],
                day_val=day_idx[va_sub],
                x_test=x_mat[te_idx],
                sigma_test_bp=prior_sigma[te_idx],
                day_test=day_idx[te_idx],
                km_prior=km_sell,
                test_board_labels=te_boards,
                day_train=day_idx[tr_sub],
                slot_train=slot_id[tr_sub],
                slot_val=slot_id[va_sub],
                enforce_cross_sectional_demean=True,
                alpha_base=40.0,
                runtime_ledger=fold_rt,
            )

        # 收集严格 <= te_lo - 1 的本折个股容量指标（合并双市场构建 PIT Top-400 集中底仓）
        hc = data["code_idx"][tr_sub]
        uniq_c = np.unique(hc)
        cap_rows = []
        dep_tr = (data["d10_ask_rmb"] + data["d10_bid_rmb"])[tr_sub]
        px_tr = mid_px[tr_sub]
        lk_tr = (lock_buy_any | lock_sell_any)[tr_sub]
        sig_tr = prior_sigma[tr_sub]
        ind_tr = data["industry_id"][tr_sub]
        for c_id in uniq_c:
            mc = hc == c_id
            cap_rows.append((
                int(c_id),
                float(np.nanmedian(sig_tr[mc])),
                float(np.nanmedian(dep_tr[mc])),
                float(np.nanmedian(px_tr[mc])),
                float(np.mean(lk_tr[mc])),
                int(ind_tr[mc][0]),
            ))
        return {
            "bounds": f_bounds,
            "te_idx": te_idx,
            "buy_pkt": buy_pkt,
            "sell_pkt": sell_pkt,
            "cap_rows": cap_rows,
            "lock_buy_h": lock_buy_h[:, te_idx],
            "lock_sell_h": lock_sell_h[:, te_idx],
            "fold_rt": fold_rt,
        }

    workers = max(1, min(8, len(folds)))
    if workers == 1:
        res_list = [_run_one_fold(f) for f in folds]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            res_list = list(pool.map(_run_one_fold, folds))
    out_folds = [r for r in res_list if r is not None]
    if runtime_ledger is not None:
        for rf in out_folds:
            frt: RuntimeInvocationLedger | None = rf.pop("fold_rt", None)
            if frt is not None:
                for k_rt, vals_rt in frt.samples.items():
                    for v_rt in vals_rt:
                        runtime_ledger.record(k_rt, v_rt)
                for k_rt, cnt_rt in frt.counts.items():
                    if k_rt not in frt.samples:
                        runtime_ledger.counts[k_rt] = runtime_ledger.counts.get(k_rt, 0) + cnt_rt
    return out_folds


def _emit_market_orders(
    *,
    data: dict[str, Any],
    fold_outputs: list[dict[str, Any]],
    variant_cfg: dict[str, Any],
    phi_table: Any,
    oid_start: int,
    runtime_ledger: RuntimeInvocationLedger | None = None,
) -> dict[str, Any]:
    """从单市场折叠预测包生成严格纵向同尺的候选订单与诊断序列（100% 意图单全分母）。"""
    dates = data["dates"]
    day_idx = data["day_idx"]
    code_idx = data["code_idx"]
    board_id = data["board_id"]
    dec_ns = data["decision_ns"]
    slot_id = data["slot_id"]
    mid_px = data["mid_px"]
    bid1 = data["bid1_px"]
    ask1 = data["ask1_px"]
    lu_px = data["lu_px"]
    ld_px = data["ld_px"]
    seg_ret = data["seg_ret_bp"]
    prior_sigma = data["prior_sigma_bp"]
    en_buy_px = data["en_buy_px"]
    en_sell_px = data["en_sell_px"]
    en_buy_sw = data["en_buy_sw_bp"]
    en_sell_sw = data["en_sell_sw_bp"]
    en_1m_vwap = data["en_1m_vwap"]
    sell_limit_ban = data["sell_limit_ban"]
    turnover_3m = data["turnover_3m"]
    ret5m_idx = BASE_SNAP_FEATURES.index("ret_5m_bp")
    ret5m_col = data["x_full"][:, ret5m_idx]

    use_track_a_sell = bool(variant_cfg.get("use_track_a_sell", False))
    use_passive = bool(variant_cfg.get("use_passive", False))
    use_1m_vwap_entry = bool(variant_cfg.get("use_1m_vwap_entry", False))
    top_pct_quota = float(variant_cfg.get("top_pct_quota", 0.05))
    extra_lat = float(variant_cfg.get("extra_latency_slip_bp", 0.0))
    extra_tk = float(variant_cfg.get("extra_tick_stress", 0.0))
    passive_cal = PassiveExecutionCalibration()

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
    n_intents = 0

    for fo in fold_outputs:
        te_idx = fo["te_idx"]
        bpkt: PredictionPacket = fo["buy_pkt"]
        spkt: PredictionPacket | None = fo["sell_pkt"]
        lock_buy_h = fo["lock_buy_h"]
        lock_sell_h = fo["lock_sell_h"]

        # 买先 & 卖先各自的累积 LCB 与最优持仓期限 h*（方差可加 RSS 标准误）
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
        else:
            # Base 模式卖先：严格有符号 -cum_mu - cum_se * z_eff（绝不截零或取 abs）
            z_vec = np.array([bpkt.z_eff_by_seg[k] for k in ("0_5m", "5_15m", "15_45m", "45m_close")])
            cum_mu_sell = -np.cumsum(bpkt.segment_mean_bp, axis=1)
            cum_se = np.sqrt(np.cumsum(bpkt.segment_se_bp ** 2, axis=1))
            cum_lcb_sell = cum_mu_sell - cum_se * z_vec[None, :]
            sell_opt_h_all = np.argmax(cum_lcb_sell, axis=1).astype(np.int64)
            sell_lcb_all = cum_lcb_sell[np.arange(len(te_idx)), sell_opt_h_all]
            # 按当日截面计算卖先排名
            sell_rank_all = np.full(len(te_idx), np.nan, dtype=np.float64)
            d_te = day_idx[te_idx]
            for dv in np.unique(d_te):
                m_d = np.flatnonzero((d_te == dv) & np.isfinite(sell_lcb_all))
                if len(m_d) == 1:
                    sell_rank_all[m_d[0]] = 1.0
                elif len(m_d) > 1:
                    ord_i = np.argsort(sell_lcb_all[m_d], kind="mergesort")
                    rk = np.empty(len(m_d), dtype=np.float64)
                    rk[ord_i] = np.linspace(0.0, 1.0, len(m_d))
                    sell_rank_all[m_d] = rk
            sell_seg_lcb_mat = -bpkt.segment_mean_bp - bpkt.segment_se_bp * z_vec[None, :]
            sell_haz_all = bpkt.hazard_prob
            sell_tail_all = bpkt.expected_tail_loss_bp

        # 对称截面去均值（仅用于 Q4 残差属性控制与覆盖率曲线）
        cum_ret_by_h = np.cumsum(seg_ret[te_idx], axis=1)
        dm_by_h = np.column_stack([
            demean_by_day_and_slot(cum_ret_by_h[:, h], day_idx[te_idx], slot_id[te_idx])
            for h in range(4)
        ])

        for loc_i, gi in enumerate(te_idx):
            b_ok = math.isfinite(buy_rank_all[loc_i]) and buy_rank_all[loc_i] >= (1.0 - top_pct_quota)
            s_ok = math.isfinite(sell_rank_all[loc_i]) and sell_rank_all[loc_i] >= (1.0 - top_pct_quota)
            if use_track_a_sell and bool(sell_limit_ban[gi]):
                s_ok = False
            if not b_ok and not s_ok:
                continue
            if b_ok and s_ok:
                choose_buy = float(buy_lcb_all[loc_i]) >= float(sell_lcb_all[loc_i])
            else:
                choose_buy = b_ok

            if choose_buy:
                side = Side.BUY_FIRST
                h_opt = int(buy_opt_h_all[loc_i])
                opt_lcb = float(buy_lcb_all[loc_i])
                seg_lcb_dir = tuple(float(v) for v in bpkt.segment_lcb_bp[loc_i])
                haz_v = float(bpkt.hazard_prob[loc_i])
                tail_v = float(bpkt.expected_tail_loss_bp[loc_i])
                real_mid_gross = float(cum_ret_by_h[loc_i, h_opt])
                real_mid_dm = float(dm_by_h[loc_i, h_opt])
                en_px_real = float(en_1m_vwap[gi]) if use_1m_vwap_entry else float(en_buy_px[gi])
                sw_extra = 0.0 if use_1m_vwap_entry else float(en_buy_sw[gi])
                real_en_slip = (
                    ((en_px_real / mid_px[gi]) - 1.0) * 1e4 + sw_extra
                    if (math.isfinite(en_px_real) and en_px_real > 0 and mid_px[gi] > 0)
                    else 0.5 * ((ask1[gi] - bid1[gi]) / mid_px[gi]) * 1e4
                )
                is_lck = bool(lock_buy_h[h_opt, loc_i])
            else:
                side = Side.SELL_FIRST
                h_opt = int(sell_opt_h_all[loc_i])
                opt_lcb = float(sell_lcb_all[loc_i])
                seg_lcb_dir = tuple(float(v) for v in sell_seg_lcb_mat[loc_i])
                haz_v = float(sell_haz_all[loc_i])
                tail_v = float(sell_tail_all[loc_i])
                real_mid_gross = float(-cum_ret_by_h[loc_i, h_opt])
                real_mid_dm = float(-dm_by_h[loc_i, h_opt])
                en_px_real = float(en_1m_vwap[gi]) if use_1m_vwap_entry else float(en_sell_px[gi])
                sw_extra = 0.0 if use_1m_vwap_entry else float(en_sell_sw[gi])
                real_en_slip = (
                    ((mid_px[gi] / en_px_real) - 1.0) * 1e4 + sw_extra
                    if (math.isfinite(en_px_real) and en_px_real > 0 and mid_px[gi] > 0)
                    else 0.5 * ((ask1[gi] - bid1[gi]) / mid_px[gi]) * 1e4
                )
                is_lck = bool(lock_sell_h[h_opt, loc_i])

            if not math.isfinite(real_mid_gross) or abs(real_mid_gross) > 2500.0:
                continue
            real_en_slip = float(np.clip(real_en_slip, -50.0, 200.0))
            n_intents += 1

            # 100% 意图单全分母对比：被动挂单 vs 主动硬扫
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
            )
            # 实际正期望入场门控：严格 min_net_edge_bp = 0.0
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
                runtime_ledger=runtime_ledger,
            )

            exit_slip_real = (
                max(1.5, 0.25 * max(active_dec.tick_burden_bp, ((ask1[gi] - bid1[gi]) / mid_px[gi]) * 1e4))
                + 0.5 * extra_tk * active_dec.tick_burden_bp
            )
            active_pnl = real_mid_gross - (real_en_slip + extra_lat) - exit_slip_real - FEE_ROUNDTRIP_BP
            passive_pnl = (
                passive_dec.expected_fill_prob * (real_mid_gross - exit_slip_real - FEE_ROUNDTRIP_BP)
                - passive_dec.adverse_d04_penalty_bp
            )
            active_full_pnls.append(active_pnl)
            passive_full_pnls.append(passive_pnl)

            use_slip_en = (
                passive_dec.entry_cost_bp
                if (use_passive and ex_dec.action == ExecutionAction.PASSIVE_POST_1L)
                else (real_en_slip + extra_lat)
            )
            sig_scores.append(opt_lcb)
            real_gross_dm.append(real_mid_dm)
            cost_est.append(use_slip_en + exit_slip_real + FEE_ROUNDTRIP_BP)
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

            dur_ns = _HORIZON_DUR_NS[h_opt]
            exit_ns_exact = CLOSE_FORCE_EXIT_NS if dur_ns == 0 else min(CLOSE_FORCE_EXIT_NS, int(dec_ns[gi]) + dur_ns)
            orders.append(
                LedgerIntentOrder(
                    order_id=oid,
                    date=dates[int(day_idx[gi])],
                    decision_ns=int(dec_ns[gi]),
                    code_idx=int(code_idx[gi]),
                    board_label=_BOARD_LABELS[int(board_id[gi])],
                    side=side,
                    notional_rmb=50_000.0,
                    mid_px=float(mid_px[gi]),
                    limit_up_px=float(lu_px[gi]),
                    limit_down_px=float(ld_px[gi]),
                    expected_net_edge_bp=float(ex_dec.expected_net_edge_bp),
                    realized_mid_gross_bp=real_mid_gross,
                    entry_slip_bp=float(use_slip_en),
                    exit_slip_bp=float(exit_slip_real),
                    fee_bp=FEE_ROUNDTRIP_BP,
                    exit_ns=exit_ns_exact,
                    is_exit_locked=is_lck,
                    f5_tail_loss_bp=(180.0 if is_lck and board_id[gi] in (0, 2) else (360.0 if is_lck else 0.0)),
                    session_bucket=classify_session_bucket(int(dec_ns[gi])),
                    price_tick_tier=classify_price_tick_tier(float(mid_px[gi])),
                    exec_mode=ex_dec.action.value,
                )
            )
            oid += 1

    return {
        "orders": orders,
        "next_oid": oid,
        "n_intents": n_intents,
        "skipped_high_tick_cnt": skipped_high_tick_cnt,
        "skipped_neg_ev_cnt": skipped_neg_ev_cnt,
        "active_full_pnls": active_full_pnls,
        "passive_full_pnls": passive_full_pnls,
        "sig_scores": sig_scores,
        "real_gross_dm": real_gross_dm,
        "cost_est": cost_est,
        "sig_days": sig_days,
        "ctrl_rows": ctrl_rows,
    }


def _build_table3_anonymized_cards(l_res: LedgerRunResult) -> list[dict[str, Any]]:
    """从真实账簿成交与拒单中抽取 20 张完全匿名微观解剖卡（零 6 位证券代码）。"""
    cards: list[dict[str, Any]] = []
    settled = l_res.settled_trades
    by_net = sorted(settled, key=lambda t: t.net_trade_bp, reverse=True)
    for t in by_net[:5]:
        cards.append({
            "category": "最佳盈利单",
            "order_id": int(t.order_id),
            "date": t.date,
            "session_bucket": t.session_bucket,
            "board_label": t.board_label,
            "price_tick_tier": t.price_tick_tier,
            "side": "买先" if t.side == Side.BUY_FIRST else "卖先",
            "exec_mode": t.exec_mode,
            "gross_mid_bp": round(t.gross_mid_bp, 2),
            "entry_slip_bp": round(t.entry_slip_bp, 2),
            "exit_slip_bp": round(t.exit_slip_bp, 2),
            "fee_bp": round(t.fee_bp, 2),
            "f5_tail_loss_bp": round(t.f5_tail_loss_bp, 2),
            "net_trade_bp": round(t.net_trade_bp, 2),
            "reason": "filled_top_winner",
        })
    for t in reversed(by_net[-5:]):
        cards.append({
            "category": "最大亏损单",
            "order_id": int(t.order_id),
            "date": t.date,
            "session_bucket": t.session_bucket,
            "board_label": t.board_label,
            "price_tick_tier": t.price_tick_tier,
            "side": "买先" if t.side == Side.BUY_FIRST else "卖先",
            "exec_mode": t.exec_mode,
            "gross_mid_bp": round(t.gross_mid_bp, 2),
            "entry_slip_bp": round(t.entry_slip_bp, 2),
            "exit_slip_bp": round(t.exit_slip_bp, 2),
            "fee_bp": round(t.fee_bp, 2),
            "f5_tail_loss_bp": round(t.f5_tail_loss_bp, 2),
            "net_trade_bp": round(t.net_trade_bp, 2),
            "reason": "filled_worst_loser",
        })
    locked = sorted([t for t in settled if t.is_exit_locked], key=lambda t: t.f5_tail_loss_bp, reverse=True)
    for t in locked[:5]:
        cards.append({
            "category": "涨跌停锁板单",
            "order_id": int(t.order_id),
            "date": t.date,
            "session_bucket": t.session_bucket,
            "board_label": t.board_label,
            "price_tick_tier": t.price_tick_tier,
            "side": "买先" if t.side == Side.BUY_FIRST else "卖先",
            "exec_mode": t.exec_mode,
            "gross_mid_bp": round(t.gross_mid_bp, 2),
            "entry_slip_bp": round(t.entry_slip_bp, 2),
            "exit_slip_bp": round(t.exit_slip_bp, 2),
            "fee_bp": round(t.fee_bp, 2),
            "f5_tail_loss_bp": round(t.f5_tail_loss_bp, 2),
            "net_trade_bp": round(t.net_trade_bp, 2),
            "reason": "exit_limit_locked",
        })
    rej_sorted = sorted(l_res.rejected_orders, key=lambda r: abs(r.expected_net_edge_bp), reverse=True)
    for r in rej_sorted[:5]:
        cards.append({
            "category": "高跳负/影子价拒单",
            "order_id": int(r.order_id),
            "date": r.date,
            "session_bucket": classify_session_bucket(r.decision_ns),
            "board_label": r.board_label,
            "price_tick_tier": "拒单拦截",
            "side": "买先" if r.side == Side.BUY_FIRST else "卖先",
            "exec_mode": "rejected",
            "gross_mid_bp": round(r.gross_mid_bp, 2),
            "entry_slip_bp": 0.0,
            "exit_slip_bp": 0.0,
            "fee_bp": 0.0,
            "f5_tail_loss_bp": 0.0,
            "net_trade_bp": 0.0,
            "reason": r.reason,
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
            p_vol = np.array([r[1] for r in rows], dtype=np.float64)
            p_dep = np.array([r[2] for r in rows], dtype=np.float64)
            p_px = np.array([r[3] for r in rows], dtype=np.float64)
            p_lk = np.array([r[4] for r in rows], dtype=np.float64)
            p_ind = np.array([r[5] for r in rows], dtype=np.int64)
            w_fold = build_concentrated_capacity_basket_weights(
                code_indices=c_arr,
                prior_vol_bp=p_vol,
                prior_depth_rmb=p_dep,
                prior_mid_px=p_px,
                prior_lock_rate=p_lk,
                industry_ids=p_ind,
                top_k=min(400, len(c_arr)),
            )
        else:
            wv = 1.0 / max(1, len(c_arr))
            w_fold = {int(c): wv for c in c_arr}
        _tr, _va, te_lo, te_hi = fb
        for di in range(te_lo, min(te_hi, len(dates))):
            w_by_date[dates[di]] = w_fold
    first_w = next(iter(w_by_date.values()), {})
    return w_by_date, first_w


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
    # 集中底仓模式下严格仅消费落入当日 PIT 篮子的信号
    if template_name == CONCENTRATED_CAPACITY_BASKET:
        filt_orders = [o for o in orders if o.code_idx in weights_by_date.get(o.date, fallback_weights)]
    else:
        filt_orders = orders
    cfg = make_standard_portfolio_config(
        template_name,
        f_fut=f_fut,
        enable_internal_netting=enable_internal_netting,
        enable_t1_shadow_price=enable_t1_shadow_price,
    )
    l_res = run_unified_t1_ledger(
        orders=filt_orders,
        dates=eval_dates,
        base_weights=fallback_weights,
        base_weights_by_date=weights_by_date,
        config=cfg,
        runtime_ledger=runtime_ledger,
    )
    scope = f"{eval_dates[0]}..{eval_dates[-1]} ({len(eval_dates)}d)" if eval_dates else "0d"
    t1 = build_table1_paired_row(label, l_res, scope_label=scope)
    return l_res, t1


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
        "Anchor_093505_v5_FullCS": {"use_a": True, "use_track_a_sell": True, "use_passive": True, "tpl": ALL_MKT_90_SPOT_10_CASH, "f_fut": 0.0, "net": False, "lam": False, "timing": "093505"},
        "Anchor_094000_DelayedGrid": {"use_a": True, "use_track_a_sell": True, "use_passive": True, "tpl": ALL_MKT_90_SPOT_10_CASH, "f_fut": 0.0, "net": False, "lam": False, "timing": "094000"},
    }

    combined_orders: dict[str, list[LedgerIntentOrder]] = {k: [] for k in variant_defs}
    variant_meta: dict[str, dict[str, Any]] = {
        k: {"n_intents": 0, "skipped_high_tick": 0, "skipped_neg_ev": 0, "act_pnls": [], "pas_pnls": [], "scores": [], "gross": [], "cost": [], "days": [], "ctrl": []}
        for k in variant_defs
    }
    cap_rows_by_fold: dict[tuple[int, int, int, int], list[tuple[int, float, float, float, float, int]]] = {}
    market_stats: dict[str, dict[str, Any]] = {}
    funnels: dict[str, Any] = {}
    industry_vocab: dict[str, int] = {}
    code_vocab_global: dict[str, int] = {}
    rt_ledger = RuntimeInvocationLedger()
    oid_cursor = 1

    # 分市场顺序执行：先深市(344全列)，释放后再沪市(340全列)
    for mkt, l_meta in (("XSHE", sz_meta), ("XSHG", sse_meta)):
        mkt_data = _load_single_market_full(
            mkt=mkt,
            dates=dates,
            s3=s3,
            cat=cat,
            legacy_meta=l_meta,
            ext_calendar=ext_calendar,
            open093505_cache_dir=args.open093505_cache_dir,
            industry_vocab=industry_vocab,
            code_vocab_global=code_vocab_global,
        )
        print(
            f"[LOAD-{mkt}] rows={mkt_data['n_rows']} base_cols={mkt_data['n_base_cols']} "
            f"total_cols={mkt_data['n_total_cols']} legacy={mkt_data['n_legacy_cols']} load_s={mkt_data['load_seconds']}",
            flush=True,
        )
        market_stats[mkt] = {
            "n_rows": mkt_data["n_rows"],
            "n_features_base": mkt_data["n_base_cols"],
            "n_features_track_a": mkt_data["n_total_cols"],
            "n_legacy_cols": mkt_data["n_legacy_cols"],
            "load_seconds": mkt_data["load_seconds"],
        }
        day_idx_arr = mkt_data["day_idx"]
        yr_by_di = np.array([int(d[:4]) for d in dates], dtype=np.int32)
        yr_rows = yr_by_di[day_idx_arr]
        b_rows = mkt_data["board_id"]
        halted_rows = mkt_data["is_halted"]
        st_rows = mkt_data["is_st"]
        bv_rows = mkt_data["valid_book"]
        post_rows = mkt_data["decision_ns"] >= OPENING_ANCHOR_SLOT_V5_NS
        exch_tag = "XSHG" if mkt == "XSHG" else "XSHE"
        buckets_f: dict[str, dict[str, Any]] = {}
        for yr in np.unique(yr_rows).tolist():
            my = yr_rows == yr
            cnt_y = int(np.sum(my))
            h_y = int(np.sum(halted_rows[my]))
            s_y = int(np.sum(st_rows[my]))
            v_y = int(np.sum(bv_rows[my]))
            p_y = int(np.sum(post_rows[my]))
            buckets_f[f"{exch_tag}_{int(yr)}"] = {
                "rows": cnt_y,
                "halted_rows": h_y,
                "st_rows": s_y,
                "book_valid_rows": v_y,
                "post_093505_rows": p_y,
                "halted_rate": h_y / max(1, cnt_y),
                "st_rate": s_y / max(1, cnt_y),
                "book_valid_rate": v_y / max(1, cnt_y),
            }
        funnels[mkt] = {"by_exchange_year": buckets_f, "total_rows": int(mkt_data["n_rows"])}

        x_full = mkt_data["x_full"]
        x_base = x_full[:, : mkt_data["n_base_cols"]]  # 零拷贝视图
        base_folds = _fit_market_folds_parallel(
            data=mkt_data, x_mat=x_base, folds=folds, model_tag=f"{mkt}_base", fit_independent_sell=False, runtime_ledger=rt_ledger
        )
        a_folds = _fit_market_folds_parallel(
            data=mkt_data, x_mat=x_full, folds=folds, model_tag=f"{mkt}_track_a", fit_independent_sell=True, runtime_ledger=rt_ledger
        )
        for fo in base_folds:
            cap_rows_by_fold.setdefault(fo["bounds"], []).extend(fo["cap_rows"])

        # 三刻全截面早盘锚点对照（09:35:00 D4b参考 / 09:35:05 v5全截面 / 09:40:00 延迟对照）
        t_masks = {
            "093500": mkt_data["decision_ns"] == 34_500_000_000_000,
            "093505": mkt_data["decision_ns"] == OPENING_ANCHOR_SLOT_V5_NS,
            "094000": mkt_data["decision_ns"] == 34_800_000_000_000,
        }
        timing_folds: dict[str, list[dict[str, Any]]] = {}
        if args.mode in ("l0_30d", "full425d"):
            timing_folds["093500"] = _fit_market_folds_parallel(
                data=mkt_data, x_mat=x_base, folds=folds, model_tag=f"{mkt}_t3500", fit_independent_sell=False, slot_filter_mask=t_masks["093500"]
            )
            timing_folds["093505"] = _fit_market_folds_parallel(
                data=mkt_data, x_mat=x_full, folds=folds, model_tag=f"{mkt}_t3505", fit_independent_sell=True, slot_filter_mask=t_masks["093505"]
            )
            timing_folds["094000"] = _fit_market_folds_parallel(
                data=mkt_data, x_mat=x_full, folds=folds, model_tag=f"{mkt}_t0940", fit_independent_sell=True, slot_filter_mask=t_masks["094000"]
            )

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
            vm["act_pnls"].extend(em["active_full_pnls"])
            vm["pas_pnls"].extend(em["passive_full_pnls"])
            vm["scores"].extend(em["sig_scores"])
            vm["gross"].extend(em["real_gross_dm"])
            vm["cost"].extend(em["cost_est"])
            vm["days"].extend(em["sig_days"])
            vm["ctrl"].extend(em["ctrl_rows"])

        del x_base, x_full, base_folds, a_folds, timing_folds, mkt_data
        gc.collect()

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
            label=vname,
            eval_dates=eval_dates,
            orders=combined_orders[vname],
            template_name=vcfg["tpl"],
            f_fut=vcfg["f_fut"],
            enable_internal_netting=vcfg["net"],
            enable_t1_shadow_price=vcfg["lam"],
            weights_by_date=(w_conc if is_conc else w_all_mkt),
            fallback_weights=(fb_conc if is_conc else fb_all_mkt),
            runtime_ledger=rt_ledger,
        )
        ledger_results[vname] = lr
        table1_rows[vname] = t1

    base_lr = ledger_results["Baseline_Clean_AllMkt_90_10"]
    abc_lr = ledger_results["+ABC_Full_Modular_System"]
    abc_stress_lr = ledger_results["+ABC_Stressed_2s_HalfTick"]
    paired_hac = {}
    for k in (
        "+A_Unbound_TraitSurprise_SellBan",
        "+B_TickAware_PassiveSelector",
        "+C_Top400_Netting_ShadowPrice",
        "+AB_Factors_And_PassiveExec",
        "+ABC_Full_Modular_System",
        "+ABC_AllMkt_100_0Cash",
        "+ABC_AllMkt_90_10Cash",
    ):
        paired_hac[k] = run_paired_hac_comparison(
            ledger_results[k].daily_pure_t0_net_bp, base_lr.daily_pure_t0_net_bp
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

    # 成本阶梯（0bp / 真实执行成本 / 压力劣化成本）
    gross_only_daily = [
        (sum(t.notional_rmb * t.gross_mid_bp * 1e-4 for t in abc_lr.settled_trades if t.date == d) / INITIAL_EQUITY_RMB) * 1e4
        for d in eval_dates
    ]
    cost_ladder = {
        "zero_cost_daily_bp": float(np.mean(gross_only_daily)) if gross_only_daily else 0.0,
        "real_cost_daily_bp": float(abc_lr.mean_pure_t0_net_bp),
        "stressed_cost_daily_bp": float(abc_stress_lr.mean_pure_t0_net_bp),
    }

    rt_ledger.assert_active(
        ["stratified_phi_table", "post_selection_shrinkage", "km_right_censored_hazard", "bellman_segment_lcb"],
        require_non_constant=["stratified_phi_table"],
    )

    timing_comp = {
        k: table1_rows[k]
        for k in ("Anchor_093500_D4b_1mVWAP", "Anchor_093505_v5_FullCS", "Anchor_094000_DelayedGrid")
        if k in table1_rows
    }

    receipt = {
        "schema": "t0_modular.dev_experiment_receipt.v2",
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
                "Baseline_Clean_AllMkt_90_10",
                "+A_Unbound_TraitSurprise_SellBan",
                "+B_TickAware_PassiveSelector",
                "+C_Top400_Netting_ShadowPrice",
                "+AB_Factors_And_PassiveExec",
                "+ABC_Full_Modular_System",
                "+ABC_Stressed_2s_HalfTick",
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
        "trial_count_note": "dev_only_modular_rebuild_track_a_plus_b_plus_c",
    }
    assert_zero_security_codes(receipt, context=f"modular_receipt_{args.mode}")
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] mode={args.mode} wall={receipt['total_wall_seconds']}s saved={args.out_json}", flush=True)


if __name__ == "__main__":
    main()
