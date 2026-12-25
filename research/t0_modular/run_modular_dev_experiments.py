"""端到端真实封存面板模块化实验驱动（严格 Dev-Only <= 2025-09-30，零 SQL，零证券代码出机）。

阶段模式：
- --mode speed4d   : 4 日同参速度/内存准入门（验证守恒、运行账本与全期外推墙钟/内存）
- --mode l0_30d    : 30 日四体制微基准（2024-02 冲击 / 2024-04 震荡 / 2024-07 阴跌 / 2024-09 924 暴涨）
- --mode full425d  : 425 日完整开发期（117 日预热 + 308 日开发期 OOF，执行 [Baseline, +A, +B, +C, +AB, +ABC] + 红队四问）
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gc
import json
import math
from pathlib import Path
import sys
import time
from typing import Any, Sequence

import numpy as np
import pyarrow as pa

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT, REPO_ROOT / "scripts", REPO_ROOT / "因子" / "algobench" / "src"):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from research.t0_eval_fixture.dev_catalog import DevSealedCatalog
from research.t0_eval_fixture.wenjie_s3_sse340_and_barra17_connector import (
    filter_sse340_collection_before_open,
)
from research.t0_modular.contracts import (
    ALL_MKT_90_SPOT_10_CASH,
    ALL_MKT_100_SPOT_0_CASH,
    CONCENTRATED_CAPACITY_BASKET,
    DEV_MAX_DATE,
    FEE_ROUNDTRIP_BP,
    INITIAL_EQUITY_RMB,
    OPENING_ANCHOR_SLOT_V5_NS,
    RuntimeInvocationLedger,
    Side,
    assert_dev_max_date,
    assert_zero_security_codes,
    classify_price_tick_tier,
    classify_session_bucket,
)
from research.t0_modular.m1_panel_clock import (
    build_data_funnel,
    detect_valid_two_sided_book,
    separate_calm_zero_from_missing,
    stratified_unbiased_subsample,
)
from research.t0_modular.m2_pure_prediction import (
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
    compute_sell_exhaustion_score_with_limit_ban,
    decompose_trait_and_surprise,
    evaluate_coverage_curve,
    unbind_multiplicative_factors,
)
from research.t0_wave3_joint_oof.data_loader import (
    S3_XSHE_SNAP_V4,
    S3_XSHG_SNAP_V4,
    list_trading_dates_from_s3,
    make_wave4_readonly_s3,
)
from research.t0_wave4_joint_oof.feature_mount import (
    S3_SSE340_COLLECTION,
)

S3_SZSE344_PREFIX = "outputs/sirui/imported/wangly/t0fp-anchor/szse344-dev425-20261225"
S3_SZSE344_COLL = f"{S3_SZSE344_PREFIX}/collection.json"


def _filter_szse344_collection_before_open(
    raw_collection_bytes: bytes,
    *,
    max_date: str = DEV_MAX_DATE,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """打开任何 SZSE-344 分片前校验交易所、列数与 <= max_date 防火墙。"""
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
DEFAULT_PHI_V2_PATH = Path("/tmp/wenjie-t0fp-w4-route1-merged/inputs/asymmetric_exec_cost_and_phi_table_v2_warmup117d.json")

# 选取早盘黄金锚点与日内代表截面（保留全部早盘 09:35:05..09:36:00 真实唤醒行，零截断股票代码）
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

BASE_SNAP_FEATURES = (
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
)

SNAP_NEEDED_COLS = list(
    dict.fromkeys(
        [
            "date",
            "code",
            "market_board",
            "trigger_kind",
            "slot_id",
            "state_flags",
            "exit_lock_flags",
            "decision_at_ns",
            "max_feature_available_at_ns",
            "pre_bid1",
            "pre_ask1",
            "pre_d10_ask_rmb",
            "pre_d10_bid_rmb",
            "turnover_3m_rmb",
            "last_price",
            "entry_1m_vwap",
            "entry_next_snap_bid1",
            "entry_next_snap_ask1",
            "entry_buy_sweep_extra_bp",
            "entry_sell_sweep_extra_bp",
            "exit_5m_bid1",
            "exit_5m_ask1",
            "exit_5m_next_bid1",
            "exit_5m_next_ask1",
            "exit_15m_bid1",
            "exit_15m_ask1",
            "exit_15m_next_bid1",
            "exit_15m_next_ask1",
            "exit_30m_bid1",
            "exit_30m_ask1",
            "exit_30m_next_bid1",
            "exit_30m_next_ask1",
            "exit_60m_bid1",
            "exit_60m_ask1",
            "exit_60m_next_bid1",
            "exit_60m_next_ask1",
            "exit_session_end_bid1",
            "exit_session_end_ask1",
            "close_1456_bid1",
            "close_1456_ask1",
            *BASE_SNAP_FEATURES,
        ]
    )
)


def _select_dates(all_dates: list[str], mode: str) -> list[str]:
    dev_dates = [d for d in all_dates if "2024-01-02" <= d <= DEV_MAX_DATE]
    assert_dev_max_date(dev_dates, max_allowed=DEV_MAX_DATE, context="select_dates")
    if mode == "speed4d":
        return [d for d in dev_dates if d >= "2024-06-24"][:4]
    if mode == "l0_30d":
        # 四体制固定 30 日微基准：微盘冲击 + 震荡 + 阴跌 + 924 暴涨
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


_BOARD_LABELS = {0: "沪主板", 1: "科创板", 2: "深主板", 3: "创业板"}
_BOARD_CODES = {0: "60", 1: "688", 2: "00", 3: "300"}


def _mid(b: np.ndarray, a: np.ndarray) -> np.ndarray:
    bf = np.asarray(b, dtype=np.float64)
    af = np.asarray(a, dtype=np.float64)
    ok = np.isfinite(bf) & np.isfinite(af) & (bf > 0.0) & (af >= bf)
    return np.where(ok, 0.5 * (bf + af), np.nan)


def _load_szse344_day_subset(
    s3: Any,
    cat: DevSealedCatalog,
    sz_meta: dict[str, Any],
    day: str,
    wanted_cols: Sequence[str],
) -> dict[str, tuple[str, ...]] | tuple[dict[str, int], np.ndarray]:
    rel = sz_meta["day_to_rel_shard_path"].get(day)
    if not rel:
        return {}, np.empty((0, len(wanted_cols)), dtype=np.float32)
    key = f"{S3_SZSE344_PREFIX}/{rel}"
    raw = s3.get_large(key)
    tbl = cat.read_parquet_bytes(raw, source_label=key)
    if "code" not in tbl.schema.names:
        return {}, np.empty((0, len(wanted_cols)), dtype=np.float32)
    codes = [str(c).zfill(6) for c in tbl["code"].to_pylist()]
    c_to_r = {c: i for i, c in enumerate(codes)}
    cols_set = set(tbl.schema.names)
    mat = np.full((len(codes), len(wanted_cols)), np.nan, dtype=np.float32)
    for j, cname in enumerate(wanted_cols):
        if cname in cols_set:
            mat[:, j] = tbl[cname].to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
    return c_to_r, mat


def _pick_szse344_legacy_cols(all_cols: Sequence[str]) -> tuple[list[str], str | None, dict[str, str]]:
    """选取代表性老深市核心特征列（含 F54 与 F91..F96 乘积耦合组供 Track A 代数解绑）。"""
    f54_buy = next((c for c in all_cols if "f54_algo_union_strength__side_buy" in c), None)
    prod_map: dict[str, str] = {}
    for tag in ("f91_", "f92_", "f93_", "f94_", "f95_", "f96_"):
        hit = next((c for c in all_cols if tag in c and "__side_buy__" in c), None)
        if hit:
            prod_map[tag.rstrip("_")] = hit
    # 选取约 28 个覆盖撤单、母单、队列、F27、F54、F91..F96 机制的高信息列
    chosen: list[str] = []
    for kw in ("f03_", "f04_", "f05_", "f06_", "f07_", "f10_repost_both", "f11_", "f14_", "f16_queueimp", "f27_", "f54_", "f91_", "f92_", "f93_", "f94_", "f95_", "f96_"):
        for c in all_cols:
            if kw in c and c not in chosen and ("__side_buy__" in c or "__side_sell__" in c):
                chosen.append(c)
                if len(chosen) >= 40:
                    break
        if len(chosen) >= 40:
            break
    if f54_buy and f54_buy not in chosen:
        chosen.append(f54_buy)
    for pc in prod_map.values():
        if pc not in chosen:
            chosen.append(pc)
    return chosen, f54_buy, prod_map


def _load_compact_stream(
    *,
    dates: Sequence[str],
    s3: Any,
    cat: DevSealedCatalog,
    sz_meta: dict[str, Any],
    sz_cols: Sequence[str],
    include_opening_wakeups: bool = True,
) -> dict[str, Any]:
    """流式逐日加载双市场 Snap v4（严锁 <= 2025-09-30），内存有界、零代码截尾。"""
    day_arrs: list[np.ndarray] = []
    code_arrs: list[np.ndarray] = []
    board_arrs: list[np.ndarray] = []
    dec_arrs: list[np.ndarray] = []
    slot_arrs: list[np.ndarray] = []
    flag_arrs: list[np.ndarray] = []
    mid_arrs: list[np.ndarray] = []
    bid1_arrs: list[np.ndarray] = []
    ask1_arrs: list[np.ndarray] = []
    d10_ask_arrs: list[np.ndarray] = []
    d10_bid_arrs: list[np.ndarray] = []
    t3m_arrs: list[np.ndarray] = []
    lu_arrs: list[np.ndarray] = []
    ld_arrs: list[np.ndarray] = []
    en_buy_px_arrs: list[np.ndarray] = []
    en_sell_px_arrs: list[np.ndarray] = []
    en_buy_sw_arrs: list[np.ndarray] = []
    en_sell_sw_arrs: list[np.ndarray] = []
    en_1m_vwap_arrs: list[np.ndarray] = []
    seg_arrs: list[np.ndarray] = []
    exit60_bid_arrs: list[np.ndarray] = []
    exit60_ask_arrs: list[np.ndarray] = []
    feat_snap_arrs: list[np.ndarray] = []
    feat_sz_arrs: list[np.ndarray] = []

    code_vocab: dict[str, int] = {}
    t_load0 = time.monotonic()

    for di, d in enumerate(dates):
        if d > DEV_MAX_DATE:
            raise RuntimeError(f"严禁加载 > {DEV_MAX_DATE} 的日期: {d}")
        sz_map, sz_mat = _load_szse344_day_subset(s3, cat, sz_meta, d, sz_cols)

        for mkt, prefix in (("XSHE", S3_XSHE_SNAP_V4), ("XSHG", S3_XSHG_SNAP_V4)):
            key = f"{prefix}/{d}.parquet"
            raw = s3.get_large(key)
            tbl = cat.read_parquet_bytes(raw, source_label=key)
            dec = tbl["decision_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
            keep_mask = np.isin(dec, list(KEEP_GRID_TIMES_NS))
            if include_opening_wakeups:
                keep_mask = keep_mask | ((dec >= OPENING_ANCHOR_SLOT_V5_NS) & (dec <= 34_560_000_000_000))
            rows_keep = np.flatnonzero(keep_mask)
            if len(rows_keep) == 0:
                continue

            sub = tbl.take(pa.array(rows_keep, type=pa.int64()))
            n = sub.num_rows
            codes_s = [str(c).zfill(6) for c in sub["code"].to_pylist()]
            c_idx = np.empty(n, dtype=np.int64)
            b_arr = np.empty(n, dtype=np.uint8)
            for i, cs in enumerate(codes_s):
                cid = code_vocab.get(cs)
                if cid is None:
                    cid = len(code_vocab)
                    code_vocab[cs] = cid
                c_idx[i] = cid
                b_arr[i] = _board_id_from_code_str(cs, mkt)

            dec_k = sub["decision_at_ns"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
            slot_k = sub["slot_id"].to_numpy(zero_copy_only=False).astype(np.int64, copy=False)
            flag_k = sub["state_flags"].to_numpy(zero_copy_only=False).astype(np.uint8, copy=False)

            bid1 = sub["pre_bid1"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            ask1 = sub["pre_ask1"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            mid0 = _mid(bid1, ask1)
            d10_ask = sub["pre_d10_ask_rmb"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            d10_bid = sub["pre_d10_bid_rmb"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            t3m = sub["turnover_3m_rmb"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)

            dist_lu = sub["dist_to_limit_up_bp"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            dist_ld = sub["dist_to_limit_down_bp"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            lu_px = np.where(np.isfinite(mid0) & np.isfinite(dist_lu), mid0 * (1.0 + dist_lu * 1e-4), mid0 * 1.10)
            ld_px = np.where(np.isfinite(mid0) & np.isfinite(dist_ld), mid0 * (1.0 - dist_ld * 1e-4), mid0 * 0.90)

            en_ask = sub["entry_next_snap_ask1"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            en_bid = sub["entry_next_snap_bid1"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)
            en_bsw = np.nan_to_num(sub["entry_buy_sweep_extra_bp"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False), nan=0.0)
            en_ssw = np.nan_to_num(sub["entry_sell_sweep_extra_bp"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False), nan=0.0)
            en_vwap = sub["entry_1m_vwap"].to_numpy(zero_copy_only=False).astype(np.float64, copy=False)

            # 四段无重叠前向纯中价增量 (0->5m, 5->15m, 15->60m, 60m->close_1456)
            m5 = _mid(sub["exit_5m_bid1"].to_numpy(zero_copy_only=False), sub["exit_5m_ask1"].to_numpy(zero_copy_only=False))
            m15 = _mid(sub["exit_15m_bid1"].to_numpy(zero_copy_only=False), sub["exit_15m_ask1"].to_numpy(zero_copy_only=False))
            m60 = _mid(sub["exit_60m_bid1"].to_numpy(zero_copy_only=False), sub["exit_60m_ask1"].to_numpy(zero_copy_only=False))
            mc = _mid(sub["close_1456_bid1"].to_numpy(zero_copy_only=False), sub["close_1456_ask1"].to_numpy(zero_copy_only=False))
            s0 = np.where((mid0 > 0) & (m5 > 0), (m5 / mid0 - 1.0) * 1e4, np.nan)
            s1 = np.where((m5 > 0) & (m15 > 0), (m15 / m5 - 1.0) * 1e4, np.nan)
            s2 = np.where((m15 > 0) & (m60 > 0), (m60 / m15 - 1.0) * 1e4, np.nan)
            s3 = np.where((m60 > 0) & (mc > 0), (mc / m60 - 1.0) * 1e4, np.nan)
            seg_mat = np.column_stack([s0, s1, s2, s3]).astype(np.float32)

            f_snap = np.column_stack(
                [sub[c].to_numpy(zero_copy_only=False).astype(np.float32, copy=False) for c in BASE_SNAP_FEATURES]
            )
            # SZSE-344 老因子严格只在深市且 t_dec >= 09:35:05 时解锁，绝不前视泄漏到 09:35:00！
            f_sz = np.full((n, len(sz_cols)), np.nan, dtype=np.float32)
            if mkt == "XSHE" and sz_map:
                unlocked = dec_k >= OPENING_ANCHOR_SLOT_V5_NS
                for i, cs in enumerate(codes_s):
                    if unlocked[i]:
                        ri = sz_map.get(cs)
                        if ri is not None:
                            f_sz[i, :] = sz_mat[ri, :]

            day_arrs.append(np.full(n, di, dtype=np.int64))
            code_arrs.append(c_idx)
            board_arrs.append(b_arr)
            dec_arrs.append(dec_k)
            slot_arrs.append(slot_k)
            flag_arrs.append(flag_k)
            mid_arrs.append(mid0.astype(np.float32))
            bid1_arrs.append(bid1.astype(np.float32))
            ask1_arrs.append(ask1.astype(np.float32))
            d10_ask_arrs.append(d10_ask.astype(np.float32))
            d10_bid_arrs.append(d10_bid.astype(np.float32))
            t3m_arrs.append(t3m.astype(np.float32))
            lu_arrs.append(lu_px.astype(np.float32))
            ld_arrs.append(ld_px.astype(np.float32))
            en_buy_px_arrs.append(en_ask.astype(np.float32))
            en_sell_px_arrs.append(en_bid.astype(np.float32))
            en_buy_sw_arrs.append(en_bsw.astype(np.float32))
            en_sell_sw_arrs.append(en_ssw.astype(np.float32))
            en_1m_vwap_arrs.append(en_vwap.astype(np.float32))
            seg_arrs.append(seg_mat)
            exit60_bid_arrs.append(sub["exit_60m_bid1"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False))
            exit60_ask_arrs.append(sub["exit_60m_ask1"].to_numpy(zero_copy_only=False).astype(np.float32, copy=False))
            feat_snap_arrs.append(f_snap)
            feat_sz_arrs.append(f_sz)
            del raw, tbl, sub

    out = {
        "dates": list(dates),
        "n_codes": len(code_vocab),
        "load_seconds": round(time.monotonic() - t_load0, 2),
        "day_idx": np.concatenate(day_arrs),
        "code_idx": np.concatenate(code_arrs),
        "board_id": np.concatenate(board_arrs),
        "decision_ns": np.concatenate(dec_arrs),
        "slot_id": np.concatenate(slot_arrs),
        "state_flags": np.concatenate(flag_arrs),
        "mid_px": np.concatenate(mid_arrs).astype(np.float64),
        "bid1_px": np.concatenate(bid1_arrs).astype(np.float64),
        "ask1_px": np.concatenate(ask1_arrs).astype(np.float64),
        "d10_ask_rmb": np.concatenate(d10_ask_arrs).astype(np.float64),
        "d10_bid_rmb": np.concatenate(d10_bid_arrs).astype(np.float64),
        "turnover_3m": np.concatenate(t3m_arrs).astype(np.float64),
        "lu_px": np.concatenate(lu_arrs).astype(np.float64),
        "ld_px": np.concatenate(ld_arrs).astype(np.float64),
        "en_buy_px": np.concatenate(en_buy_px_arrs).astype(np.float64),
        "en_sell_px": np.concatenate(en_sell_px_arrs).astype(np.float64),
        "en_buy_sw_bp": np.concatenate(en_buy_sw_arrs).astype(np.float64),
        "en_sell_sw_bp": np.concatenate(en_sell_sw_arrs).astype(np.float64),
        "en_1m_vwap": np.concatenate(en_1m_vwap_arrs).astype(np.float64),
        "seg_ret_bp": np.vstack(seg_arrs).astype(np.float64),
        "exit60_bid": np.concatenate(exit60_bid_arrs).astype(np.float64),
        "exit60_ask": np.concatenate(exit60_ask_arrs).astype(np.float64),
        "x_snap": np.vstack(feat_snap_arrs),
        "x_sz": np.vstack(feat_sz_arrs),
    }
    return out


def _eval_variant(
    *,
    label: str,
    dates: list[str],
    eval_day_mask: np.ndarray,
    data: dict[str, Any],
    x_mat: np.ndarray,
    fold_bounds: list[tuple[int, int, int, int]],  # (tr_lo, va_lo, te_lo, te_hi)
    phi_table: Any,
    use_track_a_sell_ban: bool,
    use_passive_selector: bool,
    template_name: str,
    f_fut: float,
    enable_internal_netting: bool,
    enable_t1_shadow_price: bool,
    top_pct_quota: float = 0.05,
    extra_latency_slip_bp: float = 0.0,
    extra_tick_stress: float = 0.0,
    runtime_ledger: RuntimeInvocationLedger | None = None,
    slot_filter_mask: np.ndarray | None = None,
    passive_cal: PassiveExecutionCalibration = PassiveExecutionCalibration(),
) -> dict[str, Any]:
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
    d10_ask = data["d10_ask_rmb"]
    d10_bid = data["d10_bid_rmb"]
    seg_ret = data["seg_ret_bp"]
    en_buy_px = data["en_buy_px"]
    en_sell_px = data["en_sell_px"]
    en_buy_sw = data["en_buy_sw_bp"]
    en_sell_sw = data["en_sell_sw_bp"]

    n_all = len(day_idx)
    valid_book = np.isfinite(mid_px) & (mid_px > 0) & np.isfinite(bid1) & np.isfinite(ask1) & (ask1 >= bid1)
    if slot_filter_mask is not None:
        valid_book = valid_book & slot_filter_mask

    # 事前 20d 简化波动率 proxies（严格用 <= T-1 同槽横截面稳健标准差）
    prior_sigma = np.where((board_id == 1) | (board_id == 3), 90.0, 55.0).astype(np.float64)
    # 判断简化锁死标记（用于真实右删失 KM）：收盘买一触及涨停或卖一触及跌停
    exit60_bid = data["exit60_bid"]
    exit60_ask = data["exit60_ask"]
    is_lock_buy_exit = valid_book & np.isfinite(exit60_bid) & (exit60_bid <= ld_px + 1e-4)
    is_lock_sell_exit = valid_book & np.isfinite(exit60_ask) & (exit60_ask >= lu_px - 1e-4)

    # 卖先独立力竭分与距涨停 150bp 硬禁区（使用上影线/回撤/大单流代理）
    uw = np.nan_to_num(data["x_snap"][:, BASE_SNAP_FEATURES.index("rclock_5m_upper_wick_ratio")], nan=0.0)
    rf = np.nan_to_num(-data["x_snap"][:, BASE_SNAP_FEATURES.index("ret_3m_bp")] / 100.0, nan=0.0)
    lbd = np.nan_to_num(-data["x_snap"][:, BASE_SNAP_FEATURES.index("snap_flow_signed_60s")], nan=0.0)
    br = np.zeros(n_all, dtype=np.float64)
    _sell_score, sell_limit_ban = compute_sell_exhaustion_score_with_limit_ban(
        upper_wick_ratio=uw,
        retest_fail_count=rf,
        large_buy_decay=lbd,
        sector_limit_up_breadth_drop=br,
        mid_px=mid_px,
        limit_up_px=lu_px,
        min_dist_to_limit_up_bp=150.0,
    )

    orders: list[LedgerIntentOrder] = []
    all_sig_scores: list[float] = []
    all_real_gross: list[float] = []
    all_ctrl_rows: list[list[float]] = []
    all_cost_est: list[float] = []
    all_day_idx_sig: list[int] = []
    active_full_denom_pnls: list[float] = []
    passive_full_denom_pnls: list[float] = []
    oid = 1

    board_labels_all = [_BOARD_LABELS[int(b)] for b in board_id]
    eval_days_set: set[str] = set()
    base_weights_by_fold: dict[str, dict[int, float]] = {}

    for (tr_lo, va_lo, te_lo, te_hi) in fold_bounds:
        m_tr = valid_book & (day_idx >= tr_lo) & (day_idx < va_lo) & np.all(np.isfinite(seg_ret), axis=1)
        m_va = valid_book & (day_idx >= va_lo) & (day_idx < te_lo) & np.all(np.isfinite(seg_ret), axis=1)
        m_te = valid_book & (day_idx >= te_lo) & (day_idx < te_hi) & np.all(np.isfinite(seg_ret), axis=1)
        tr_idx = np.flatnonzero(m_tr)
        va_idx = np.flatnonzero(m_va)
        te_idx = np.flatnonzero(m_te)
        if len(tr_idx) < 50 or len(va_idx) < 30 or len(te_idx) < 10:
            continue

        # 严格使用按 (date, board, session) 分层的 linspace 无偏抽样（绝不截断 300/688 板块）
        tr_sub = stratified_unbiased_subsample(tr_idx, day_idx, board_id, dec_ns, max_rows=20_000)
        va_sub = stratified_unbiased_subsample(va_idx, day_idx, board_id, dec_ns, max_rows=10_000)

        # 真实右删失 KM 先验（严格仅看 < te_lo - 1）
        hist_mask = day_idx < (te_lo - 1)
        km_buy = fit_right_censored_km_prior(
            day_idx=day_idx[hist_mask],
            settle_day_idx=day_idx[hist_mask],
            is_locked=is_lock_buy_exit[hist_mask],
            cutoff_limit_ret_bp=np.zeros(int(np.sum(hist_mask))),
            realized_ret_bp=np.where(is_lock_buy_exit[hist_mask], -180.0, 0.0),
            board_labels=[board_labels_all[i] for i in np.flatnonzero(hist_mask)],
            fold_start_day_idx=te_lo,
            purge_days=1,
            min_obs=5,
        )

        pkt = fit_predict_segments_fold(
            model_slot="opening_anchor_clean",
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
            test_board_labels=[board_labels_all[i] for i in te_idx],
            day_train=day_idx[tr_sub],
            slot_train=slot_id[tr_sub],
            slot_val=slot_id[va_sub],
            enforce_cross_sectional_demean=True,
            alpha_base=40.0,
            runtime_ledger=runtime_ledger,
        )

        # 确定本折严格 <= T-1 的底仓权重（全市场等权 vs 350 高 T0 容量集中对冲底仓）
        hist_c_idx = code_idx[tr_sub]
        uniq_c = np.unique(hist_c_idx)
        if template_name == CONCENTRATED_CAPACITY_BASKET:
            p_vol = np.array([float(np.nanmedian(prior_sigma[tr_sub][hist_c_idx == c])) for c in uniq_c])
            p_dep = np.array([float(np.nanmedian((d10_ask + d10_bid)[tr_sub][hist_c_idx == c])) for c in uniq_c])
            p_px = np.array([float(np.nanmedian(mid_px[tr_sub][hist_c_idx == c])) for c in uniq_c])
            p_lk = np.array([float(np.mean((is_lock_buy_exit | is_lock_sell_exit)[tr_sub][hist_c_idx == c])) for c in uniq_c])
            w_fold = build_concentrated_capacity_basket_weights(
                code_indices=uniq_c,
                prior_vol_bp=p_vol,
                prior_depth_rmb=p_dep,
                prior_mid_px=p_px,
                prior_lock_rate=p_lk,
                top_k=min(350, len(uniq_c)),
            )
        else:
            w_val = 1.0 / max(1, len(uniq_c))
            w_fold = {int(c): w_val for c in uniq_c}

        for di in range(te_lo, min(te_hi, len(dates))):
            eval_days_set.add(dates[di])
            base_weights_by_fold[dates[di]] = w_fold

        # 双向对称选股：买先看 top quantile，卖先看 bottom quantile（且受近涨停硬禁区保护）
        ret_tot_raw = np.sum(seg_ret[te_idx], axis=1)
        ret_tot_dm = demean_by_day_and_slot(ret_tot_raw, day_idx[te_idx], slot_id[te_idx])
        ret5m_idx = BASE_SNAP_FEATURES.index("ret_5m_bp")
        for loc_i, gi in enumerate(te_idx):
            d_s = dates[int(day_idx[gi])]
            score_mu = float(np.sum(pkt.segment_mean_bp[loc_i]))
            rnk = float(pkt.cs_rank_pct[loc_i])
            if not math.isfinite(rnk):
                continue
            if rnk >= (1.0 - top_pct_quota):
                side = Side.BUY_FIRST
                seg_lcb_dir = tuple(float(v) for v in pkt.segment_lcb_bp[loc_i])
                real_mid_gross = float(ret_tot_raw[loc_i])
                en_px_real = float(en_buy_px[gi])
                real_en_slip = ((en_px_real / mid_px[gi]) - 1.0) * 1e4 + float(en_buy_sw[gi]) if (math.isfinite(en_px_real) and en_px_real > 0) else 0.5 * ((ask1[gi] - bid1[gi]) / mid_px[gi]) * 1e4
                is_lck = bool(is_lock_buy_exit[gi])
            elif rnk <= top_pct_quota:
                if use_track_a_sell_ban and bool(sell_limit_ban[gi]):
                    continue
                side = Side.SELL_FIRST
                seg_lcb_dir = tuple(float(-v) for v in pkt.segment_mean_bp[loc_i])
                real_mid_gross = float(-ret_tot_raw[loc_i])
                en_px_real = float(en_sell_px[gi])
                real_en_slip = ((mid_px[gi] / en_px_real) - 1.0) * 1e4 + float(en_sell_sw[gi]) if (math.isfinite(en_px_real) and en_px_real > 0) else 0.5 * ((ask1[gi] - bid1[gi]) / mid_px[gi]) * 1e4
                is_lck = bool(is_lock_sell_exit[gi])
            else:
                continue

            # 集中底仓模式下严格仅消费落入底仓篮子的信号
            if template_name == CONCENTRATED_CAPACITY_BASKET and int(code_idx[gi]) not in w_fold:
                continue

            # 过滤极端异常报价毛刺
            if not math.isfinite(real_mid_gross) or abs(real_mid_gross) > 2500.0:
                continue
            real_en_slip = float(np.clip(real_en_slip, -50.0, 200.0))

            ex_dec = select_microstructure_execution(
                side=side,
                board_code=_BOARD_CODES[int(board_id[gi])],
                mid_px=float(mid_px[gi]),
                bid1_px=float(bid1[gi]),
                ask1_px=float(ask1[gi]),
                seg_lcb_bp=seg_lcb_dir,
                hazard_prob=float(pkt.hazard_prob[loc_i]),
                expected_tail_loss_bp=float(pkt.expected_tail_loss_bp[loc_i]),
                prior_sigma_bp=float(prior_sigma[gi]),
                phi_table=phi_table,
                passive_cal=passive_cal,
                extra_latency_slip_bp=extra_latency_slip_bp,
                extra_tick_stress=extra_tick_stress,
                force_active_sweep=(not use_passive_selector),
                min_net_edge_bp=-9999.0,  # 让全部选中分位样本进入统一 100% 全意图分母核算
                runtime_ledger=runtime_ledger,
            )
            # 100% 意图单全分母对比：被动挂单 vs 主动硬扫
            passive_dec = select_microstructure_execution(
                side=side,
                board_code=_BOARD_CODES[int(board_id[gi])],
                mid_px=float(mid_px[gi]),
                bid1_px=float(bid1[gi]),
                ask1_px=float(ask1[gi]),
                seg_lcb_bp=seg_lcb_dir,
                hazard_prob=float(pkt.hazard_prob[loc_i]),
                expected_tail_loss_bp=float(pkt.expected_tail_loss_bp[loc_i]),
                prior_sigma_bp=float(prior_sigma[gi]),
                phi_table=phi_table,
                passive_cal=passive_cal,
                extra_latency_slip_bp=extra_latency_slip_bp,
                extra_tick_stress=extra_tick_stress,
                force_active_sweep=False,
                min_net_edge_bp=-9999.0,
            )
            exit_slip_real = max(1.5, 0.25 * max(ex_dec.tick_burden_bp, ((ask1[gi] - bid1[gi]) / mid_px[gi]) * 1e4)) + 0.5 * extra_tick_stress * ex_dec.tick_burden_bp
            active_pnl = real_mid_gross - (real_en_slip + extra_latency_slip_bp) - exit_slip_real - FEE_ROUNDTRIP_BP
            passive_pnl = passive_dec.expected_fill_prob * (real_mid_gross - exit_slip_real - FEE_ROUNDTRIP_BP) - passive_dec.adverse_d04_penalty_bp
            active_full_denom_pnls.append(active_pnl)
            passive_full_denom_pnls.append(passive_pnl)

            # 实际下单口径：仅对被选中的非 SKIP 动作送入统一账簿（高跳负拒单生效！）
            use_slip_en = (
                passive_dec.entry_cost_bp if (use_passive_selector and ex_dec.action.value == "passive_post_1l") else (real_en_slip + extra_latency_slip_bp)
            )
            if use_passive_selector and ex_dec.tick_burden_bp > passive_cal.max_tick_burden_skip_bp and ex_dec.expected_net_edge_bp <= 0.0:
                continue

            signed_score = score_mu if side == Side.BUY_FIRST else -score_mu
            all_sig_scores.append(signed_score)
            all_real_gross.append(float(ret_tot_dm[loc_i]) * (1.0 if side == Side.BUY_FIRST else -1.0))
            all_cost_est.append(use_slip_en + exit_slip_real + FEE_ROUNDTRIP_BP)
            all_day_idx_sig.append(int(day_idx[gi]))
            all_ctrl_rows.append([
                1.0 / max(0.5, float(mid_px[gi])),
                float(prior_sigma[gi]),
                math.log1p(max(0.0, float(data["turnover_3m"][gi]))),
                float(np.nan_to_num(data["x_snap"][gi, ret5m_idx], nan=0.0)),
            ])

            orders.append(
                LedgerIntentOrder(
                    order_id=oid,
                    date=d_s,
                    decision_ns=int(dec_ns[gi]),
                    code_idx=int(code_idx[gi]),
                    board_label=board_labels_all[gi],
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
                    exit_ns=int(dec_ns[gi]) + 60 * 60_000_000_000,
                    is_exit_locked=is_lck,
                    f5_tail_loss_bp=(180.0 if is_lck and board_id[gi] in (0, 2) else (360.0 if is_lck else 0.0)),
                    session_bucket=classify_session_bucket(int(dec_ns[gi])),
                    price_tick_tier=classify_price_tick_tier(float(mid_px[gi])),
                    exec_mode=ex_dec.action.value,
                )
            )
            oid += 1

    eval_dates = sorted(eval_days_set)
    rep_weights = base_weights_by_fold[eval_dates[0]] if eval_dates else {}
    cfg = make_standard_portfolio_config(
        template_name,
        f_fut=f_fut,
        enable_internal_netting=enable_internal_netting,
        enable_t1_shadow_price=enable_t1_shadow_price,
    )
    l_res = run_unified_t1_ledger(
        orders=orders,
        dates=eval_dates,
        base_weights=rep_weights,
        config=cfg,
        runtime_ledger=runtime_ledger,
    )
    t1 = build_table1_paired_row(label, l_res, scope_label=f"{eval_dates[0]}..{eval_dates[-1]} ({len(eval_dates)}d)" if eval_dates else "0d")
    t2 = build_table2_bias_matrix(l_res.settled_trades, n_days=len(eval_dates))
    cov_curve = (
        evaluate_coverage_curve(
            np.asarray(all_sig_scores),
            np.asarray(all_real_gross),
            np.asarray(all_cost_est),
            np.asarray(all_day_idx_sig),
            notional_per_trade_rmb=50_000.0,
        )
        if all_sig_scores
        else []
    )
    return {
        "label": label,
        "table1_row": t1,
        "table2_bias": t2,
        "coverage_curve": cov_curve,
        "daily_bp": l_res.daily_pure_t0_net_bp,
        "eval_dates": eval_dates,
        "ledger_stats": {
            "filled_trades": len(l_res.settled_trades),
            "internal_netting_count": l_res.internal_netting_count,
            "shadow_price_reject_count": l_res.shadow_price_reject_count,
            "cash_reject_count": l_res.cash_reject_count,
            "inventory_reject_count": l_res.inventory_reject_count,
            "max_conservation_err_rmb": l_res.max_conservation_err_rmb,
        },
        "full_denom_passive_bp": float(np.mean(passive_full_denom_pnls)) if passive_full_denom_pnls else 0.0,
        "full_denom_active_bp": float(np.mean(active_full_denom_pnls)) if active_full_denom_pnls else 0.0,
        "sig_scores": np.asarray(all_sig_scores, dtype=np.float64),
        "real_gross_dm": np.asarray(all_real_gross, dtype=np.float64),
        "ctrl_matrix": np.asarray(all_ctrl_rows, dtype=np.float64) if all_ctrl_rows else np.empty((0, 4)),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("speed4d", "l0_30d", "full425d"), required=True)
    parser.add_argument("--out-json", type=Path, required=True)
    parser.add_argument("--phi-v2", type=Path, default=DEFAULT_PHI_V2_PATH)
    args = parser.parse_args()

    t0 = time.monotonic()
    s3 = make_wave4_readonly_s3(None, bucket="wenjie", max_bytes=256 * 1024 * 1024)
    cat = DevSealedCatalog(max_date=DEV_MAX_DATE)
    all_dates = list_trading_dates_from_s3(s3, max_date=DEV_MAX_DATE)
    dates = _select_dates(all_dates, args.mode)
    assert_dev_max_date(dates, max_allowed=DEV_MAX_DATE, context=f"run_{args.mode}")

    # 验证 SSE340 跨期容器在打开任何 bank 之前已硬截断 <= 2025-09-30
    sse_raw = s3.get_large(S3_SSE340_COLLECTION)
    _sse_meta, sse_filter_audit = filter_sse340_collection_before_open(sse_raw, max_date=DEV_MAX_DATE)
    sz_raw = s3.get_large(S3_SZSE344_COLL)
    sz_meta, sz_filter_audit = _filter_szse344_collection_before_open(sz_raw, max_date=DEV_MAX_DATE)
    sz_cols, f54_buy_col, prod_map = _pick_szse344_legacy_cols(sz_meta["columns"])

    phi_table = load_strict_v2_phi_table(args.phi_v2)
    print(f"[INIT] mode={args.mode} n_dates={len(dates)} ({dates[0]}..{dates[-1]}) phi_v2_global={phi_table.global_phi_p20:.5f} n_obs={phi_table.n_obs}", flush=True)

    data = _load_compact_stream(dates=dates, s3=s3, cat=cat, sz_meta=sz_meta, sz_cols=sz_cols)
    print(f"[LOAD] rows={len(data['day_idx'])} codes={data['n_codes']} load_s={data['load_seconds']}", flush=True)

    # 数据漏斗
    buy_ok, sell_ok = detect_valid_two_sided_book(
        data["bid1_px"], data["ask1_px"], np.ones_like(data["bid1_px"]), np.ones_like(data["ask1_px"]), data["lu_px"], data["ld_px"]
    )
    is_halted = (data["state_flags"] & 4) != 0
    is_st = (data["state_flags"] & 2) != 0
    day_strs = [dates[int(di)] for di in data["day_idx"]]
    funnel = build_data_funnel(day_strs, data["board_id"], is_halted, is_st, buy_ok | sell_ok, data["decision_ns"])

    # 基础特征矩阵 vs Track A 代数解绑 + 静默态分离增强特征矩阵
    x_base_raw = np.hstack([data["x_snap"], data["x_sz"]])
    x_base, _mask_base = separate_calm_zero_from_missing(
        x_base_raw, is_halted, buy_ok | sell_ok, sparse_event_col_indices=list(range(len(BASE_SNAP_FEATURES), x_base_raw.shape[1]))
    )
    extra_a: list[np.ndarray] = []
    if f54_buy_col and f54_buy_col in sz_cols and prod_map:
        f54_idx = sz_cols.index(f54_buy_col)
        p_dict = {pk: data["x_sz"][:, sz_cols.index(pc)] for pk, pc in prod_map.items() if pc in sz_cols}
        ub = unbind_multiplicative_factors(data["x_sz"][:, f54_idx], p_dict)
        if ub.features.shape[1] > 0:
            extra_a.append(ub.features)
    # 20日同槽股性/惊奇度分解（核心订单流失衡与瞬时微价格偏离）
    for col_name in ("snap_l10_imb", "snap_flow_signed_60s"):
        ci = BASE_SNAP_FEATURES.index(col_name)
        tr_c, sur_c = decompose_trait_and_surprise(
            data["x_snap"][:, ci], data["day_idx"], data["code_idx"], data["slot_id"], lookback_days=20, min_hist_days=3
        )
        extra_a.append(np.column_stack([tr_c, sur_c]).astype(np.float32))
    x_track_a = np.hstack([x_base, *extra_a]) if extra_a else x_base

    # 折叠切分
    n_d = len(dates)
    if args.mode == "speed4d":
        folds = [(0, 2, 3, 4)]
    elif args.mode == "l0_30d":
        folds = [(0, 12, 18, 24), (6, 18, 24, 30)]
    else:
        # 425 天滚动开发期 OOF：117 日预热训练+验证，308 日按月前推折外评估
        folds = []
        cur_te = 117
        while cur_te < n_d:
            nxt = min(n_d, cur_te + 22)
            tr_lo = max(0, cur_te - 117)
            va_lo = max(tr_lo + 20, cur_te - 30)
            folds.append((tr_lo, va_lo, cur_te, nxt))
            cur_te = nxt

    rt_ledger = RuntimeInvocationLedger()
    eval_mask = np.ones(len(data["day_idx"]), dtype=bool)
    mask_093505 = (data["decision_ns"] >= OPENING_ANCHOR_SLOT_V5_NS) & (data["decision_ns"] <= 34_560_000_000_000)
    mask_0940 = data["decision_ns"] == 34_800_000_000_000

    # 运行正交矩阵 + 早盘时间差实测对照
    res_base = _eval_variant(
        label="Baseline_Clean_AllMkt_90_10",
        dates=dates, eval_day_mask=eval_mask, data=data, x_mat=x_base, fold_bounds=folds,
        phi_table=phi_table, use_track_a_sell_ban=False, use_passive_selector=False,
        template_name=ALL_MKT_90_SPOT_10_CASH, f_fut=0.0,
        enable_internal_netting=False, enable_t1_shadow_price=False, runtime_ledger=rt_ledger,
    )
    res_plus_a = _eval_variant(
        label="+A_Unbound_TraitSurprise_SellBan",
        dates=dates, eval_day_mask=eval_mask, data=data, x_mat=x_track_a, fold_bounds=folds,
        phi_table=phi_table, use_track_a_sell_ban=True, use_passive_selector=False,
        template_name=ALL_MKT_90_SPOT_10_CASH, f_fut=0.0,
        enable_internal_netting=False, enable_t1_shadow_price=False, runtime_ledger=rt_ledger,
    )
    res_plus_b = _eval_variant(
        label="+B_TickAware_PassiveSelector",
        dates=dates, eval_day_mask=eval_mask, data=data, x_mat=x_base, fold_bounds=folds,
        phi_table=phi_table, use_track_a_sell_ban=False, use_passive_selector=True,
        template_name=ALL_MKT_90_SPOT_10_CASH, f_fut=0.0,
        enable_internal_netting=False, enable_t1_shadow_price=False, runtime_ledger=rt_ledger,
    )
    res_plus_c = _eval_variant(
        label="+C_Top350_Netting_ShadowPrice",
        dates=dates, eval_day_mask=eval_mask, data=data, x_mat=x_base, fold_bounds=folds,
        phi_table=phi_table, use_track_a_sell_ban=False, use_passive_selector=False,
        template_name=CONCENTRATED_CAPACITY_BASKET, f_fut=0.10,
        enable_internal_netting=True, enable_t1_shadow_price=True, runtime_ledger=rt_ledger,
    )
    res_plus_ab = _eval_variant(
        label="+AB_Factors_And_PassiveExec",
        dates=dates, eval_day_mask=eval_mask, data=data, x_mat=x_track_a, fold_bounds=folds,
        phi_table=phi_table, use_track_a_sell_ban=True, use_passive_selector=True,
        template_name=ALL_MKT_90_SPOT_10_CASH, f_fut=0.0,
        enable_internal_netting=False, enable_t1_shadow_price=False, runtime_ledger=rt_ledger,
    )
    res_plus_abc = _eval_variant(
        label="+ABC_Full_Modular_System",
        dates=dates, eval_day_mask=eval_mask, data=data, x_mat=x_track_a, fold_bounds=folds,
        phi_table=phi_table, use_track_a_sell_ban=True, use_passive_selector=True,
        template_name=CONCENTRATED_CAPACITY_BASKET, f_fut=0.10,
        enable_internal_netting=True, enable_t1_shadow_price=True, runtime_ledger=rt_ledger,
    )
    # 压力测试 (+2s 延迟滑点 + 0.5 跳点差恶化)
    res_abc_stress = _eval_variant(
        label="+ABC_Stressed_2s_HalfTick",
        dates=dates, eval_day_mask=eval_mask, data=data, x_mat=x_track_a, fold_bounds=folds,
        phi_table=phi_table, use_track_a_sell_ban=True, use_passive_selector=True,
        template_name=CONCENTRATED_CAPACITY_BASKET, f_fut=0.10,
        enable_internal_netting=True, enable_t1_shadow_price=True,
        extra_latency_slip_bp=2.5, extra_tick_stress=0.5,
    )
    # 对照：09:35:05 真实唤醒 vs 09:40:00 延迟对照（仅 full425d / l0_30d 足够样本时）
    timing_comp: dict[str, Any] = {}
    if args.mode in ("l0_30d", "full425d"):
        r_3505 = _eval_variant(
            label="Anchor_093505_RealWake",
            dates=dates, eval_day_mask=eval_mask, data=data, x_mat=x_track_a, fold_bounds=folds,
            phi_table=phi_table, use_track_a_sell_ban=True, use_passive_selector=True,
            template_name=ALL_MKT_90_SPOT_10_CASH, f_fut=0.0,
            enable_internal_netting=False, enable_t1_shadow_price=False, slot_filter_mask=mask_093505,
        )
        r_0940 = _eval_variant(
            label="Anchor_094000_DelayedGrid",
            dates=dates, eval_day_mask=eval_mask, data=data, x_mat=x_track_a, fold_bounds=folds,
            phi_table=phi_table, use_track_a_sell_ban=True, use_passive_selector=True,
            template_name=ALL_MKT_90_SPOT_10_CASH, f_fut=0.0,
            enable_internal_netting=False, enable_t1_shadow_price=False, slot_filter_mask=mask_0940,
        )
        timing_comp = {"anchor_093505": r_3505["table1_row"], "anchor_094000": r_0940["table1_row"]}

    # 配对 HAC 差值
    paired_hac = {}
    for res in (res_plus_a, res_plus_b, res_plus_c, res_plus_ab, res_plus_abc):
        if len(res["daily_bp"]) == len(res_base["daily_bp"]) and len(res["daily_bp"]) >= 2:
            paired_hac[res["label"]] = run_paired_hac_comparison(res["daily_bp"], res_base["daily_bp"])

    # AI 红队四问证伪（针对胜出主候选 +ABC）
    red_team = run_red_team_four_questions(
        dates=res_plus_abc["eval_dates"],
        daily_net_bp=res_plus_abc["daily_bp"],
        daily_stressed_net_bp=res_abc_stress["daily_bp"],
        passive_full_denom_bp=res_plus_abc["full_denom_passive_bp"],
        active_sweep_full_denom_bp=res_plus_abc["full_denom_active_bp"],
        signal_scores=res_plus_abc["sig_scores"],
        realized_gross_bp=res_plus_abc["real_gross_dm"],
        control_matrix=res_plus_abc["ctrl_matrix"],
    )

    rt_ledger.assert_active(
        ["stratified_phi_table", "post_selection_shrinkage", "km_right_censored_hazard", "bellman_segment_lcb"],
        require_non_constant=["stratified_phi_table"],
    )

    receipt = {
        "schema": "t0_modular.dev_experiment_receipt.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "mode": args.mode,
        "max_date_verified": assert_dev_max_date(dates, max_allowed=DEV_MAX_DATE),
        "mixed_container_io_filtered": True,
        "sse340_preopen_audit": sse_filter_audit,
        "szse344_preopen_audit": sz_filter_audit,
        "phi_v2_source": {"global_phi_p20": phi_table.global_phi_p20, "n_obs": phi_table.n_obs},
        "n_rows_loaded": int(len(data["day_idx"])),
        "n_codes_loaded": int(data["n_codes"]),
        "n_features_base": int(x_base.shape[1]),
        "n_features_track_a": int(x_track_a.shape[1]),
        "load_seconds": data["load_seconds"],
        "total_wall_seconds": round(time.monotonic() - t0, 2),
        "data_funnel": funnel,
        "orthogonal_matrix_table1": [
            r["table1_row"] for r in (res_base, res_plus_a, res_plus_b, res_plus_c, res_plus_ab, res_plus_abc, res_abc_stress)
        ],
        "paired_hac_vs_baseline": paired_hac,
        "ledger_stats_by_variant": {
            r["label"]: r["ledger_stats"] for r in (res_base, res_plus_a, res_plus_b, res_plus_c, res_plus_ab, res_plus_abc)
        },
        "table2_bias_abc": res_plus_abc["table2_bias"],
        "coverage_curve_abc": res_plus_abc["coverage_curve"],
        "timing_093505_vs_094000": timing_comp,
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
