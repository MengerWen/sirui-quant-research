"""M1：因子与实收时钟面板底座。

负责：
- 严格在 I/O 边界截断 date <= '2025-09-30'；
- 区分合法平静零事件（calm_valid_zero）与真实缺失/停牌（missing_or_halted）；
- 按 (date, board_id, session_bucket) 分层等距无偏抽样（彻底避免整除步长截断 300/688 板块）；
- 自动输出 exchange x year 数据漏斗；
- 核验 09:35:05 黄金早盘槽位或盘口解锁状态。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np

from .contracts import (
    ArtifactHeader,
    BoardId,
    DEV_MAX_DATE,
    OPENING_ANCHOR_SLOT_V5_NS,
    SampleIsolationError,
    assert_dev_max_date,
    classify_session_bucket,
    compute_tick_burden_bp,
    sha256_of_bytes,
)

# 特征静默零值与真实缺数分离状态码
STATE_VALID_NONZERO = np.uint8(0)
STATE_CALM_VALID_ZERO = np.uint8(1)
STATE_MISSING_OR_HALTED = np.uint8(2)


@dataclass
class PanelBatch:
    """M1 输出给 M2/M3/M4 的窄腰列式面板批次。"""

    header: ArtifactHeader
    dates: np.ndarray  # str / object YYYY-MM-DD
    day_idx: np.ndarray  # int64
    code_idx: np.ndarray  # int64（匿名整数索引，仅在 M4 内部映射账户）
    board_id: np.ndarray  # uint8 (BoardId)
    decision_ns: np.ndarray  # int64
    mid_px: np.ndarray  # float64
    bid1_px: np.ndarray  # float64
    ask1_px: np.ndarray  # float64
    bid1_qty: np.ndarray  # float64
    ask1_qty: np.ndarray  # float64
    d10_bid_rmb: np.ndarray  # float64
    d10_ask_rmb: np.ndarray  # float64
    limit_up_px: np.ndarray  # float64
    limit_down_px: np.ndarray  # float64
    is_halted: np.ndarray  # bool (nullable -> True fail-closed)
    halt_known: np.ndarray  # bool
    is_st: np.ndarray  # bool
    prior_sigma_bp: np.ndarray  # float64（严格 <= T-1 个股同槽先验波动率）
    tick_burden_bp: np.ndarray  # float64（0.01 / mid_px * 1e4）
    spread_ticks: np.ndarray  # float64
    features: np.ndarray  # float32 [N, F]
    feature_names: tuple[str, ...]
    feature_state_mask: np.ndarray  # uint8 [N, F]（区分正常/平静零/缺失）
    # 四段无重叠前向中价特质收益标签 [N, 4]（纯预测层输入，训练折严格按 mature_day < fold_start 隔离）
    segment_returns_bp: np.ndarray | None = None
    segment_mature_day_idx: np.ndarray | None = None
    # 涨跌停锁死与右删失生存字段（可选）
    is_f5_locked: np.ndarray | None = None
    f5_settle_day_idx: np.ndarray | None = None
    f5_cutoff_ret_bp: np.ndarray | None = None
    f5_realized_ret_bp: np.ndarray | None = None
    funnel_summary: dict[str, Any] | None = None


def parse_nullable_halted(raw_halted: Sequence[Any] | np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """将可空停牌标记解析为 (is_halted, halt_known)，缺失一律 fail-closed 视为不可交易。"""
    n = len(raw_halted)
    is_halted = np.zeros(n, dtype=bool)
    halt_known = np.ones(n, dtype=bool)
    for i, val in enumerate(raw_halted):
        if val is None or (isinstance(val, float) and np.isnan(val)):
            is_halted[i] = True
            halt_known[i] = False
        elif isinstance(val, (bool, np.bool_)):
            is_halted[i] = bool(val)
        elif isinstance(val, str):
            s = val.strip().lower()
            if s in ("true", "1", "yes"):
                is_halted[i] = True
            elif s in ("false", "0", "no"):
                is_halted[i] = False
            else:
                is_halted[i] = True
                halt_known[i] = False
        else:
            is_halted[i] = bool(val)
    return is_halted, halt_known


def detect_valid_two_sided_book(
    bid1_px: np.ndarray,
    ask1_px: np.ndarray,
    bid1_qty: np.ndarray,
    ask1_qty: np.ndarray,
    limit_up_px: np.ndarray,
    limit_down_px: np.ndarray,
    *,
    no_bid_seconds: np.ndarray | None = None,
    no_ask_seconds: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """识别真实双边有效盘口，拦截空侧涨跌停价回填伪影。"""
    valid_px = (
        np.isfinite(bid1_px)
        & np.isfinite(ask1_px)
        & (bid1_px > 0.0)
        & (ask1_px > 0.0)
        & (ask1_px >= bid1_px)
    )
    buy_locked = (
        (~valid_px)
        | (bid1_px >= limit_up_px - 1e-6)
        | (ask1_qty <= 0.0)
        | (np.isfinite(limit_up_px) & (ask1_px >= limit_up_px - 1e-6) & (ask1_qty <= 0.0))
    )
    sell_locked = (
        (~valid_px)
        | (ask1_px <= limit_down_px + 1e-6)
        | (bid1_qty <= 0.0)
        | (np.isfinite(limit_down_px) & (bid1_px <= limit_down_px + 1e-6) & (bid1_qty <= 0.0))
    )
    if no_ask_seconds is not None:
        buy_locked = buy_locked | (np.asarray(no_ask_seconds, dtype=np.float64) > 0.0)
    if no_bid_seconds is not None:
        sell_locked = sell_locked | (np.asarray(no_bid_seconds, dtype=np.float64) > 0.0)
    return ~buy_locked, ~sell_locked


def separate_calm_zero_from_missing(
    features: np.ndarray,
    is_halted: np.ndarray,
    has_valid_window_feed: np.ndarray,
    *,
    sparse_event_col_indices: Sequence[int] = (),
) -> tuple[np.ndarray, np.ndarray]:
    """将稀疏事件列上的“平静无事件合法零值”与“真实停牌/缺数”显式分离。

    返回 (cleaned_features_float32, state_mask_uint8)。
    """
    x = np.asarray(features, dtype=np.float32).copy()
    n, f = x.shape
    mask = np.full((n, f), STATE_VALID_NONZERO, dtype=np.uint8)
    bad_row = np.asarray(is_halted, dtype=bool) | (~np.asarray(has_valid_window_feed, dtype=bool))
    sparse_set = set(int(c) for c in sparse_event_col_indices)

    for j in range(f):
        col = x[:, j]
        not_fin = ~np.isfinite(col)
        if j in sparse_set:
            calm_zero = (~bad_row) & (not_fin | (col == 0.0))
            missing = bad_row & not_fin
            x[calm_zero, j] = 0.0
            mask[calm_zero, j] = STATE_CALM_VALID_ZERO
            mask[missing, j] = STATE_MISSING_OR_HALTED
            x[missing, j] = np.nan
        else:
            missing = bad_row | not_fin
            mask[missing, j] = STATE_MISSING_OR_HALTED
            x[missing, j] = np.nan
            zero_valid = (~missing) & (col == 0.0)
            mask[zero_valid, j] = STATE_CALM_VALID_ZERO
    return x, mask


def stratified_unbiased_subsample(
    indices: np.ndarray,
    day_idx: np.ndarray,
    board_id: np.ndarray,
    decision_ns: np.ndarray | None,
    max_rows: int | None,
) -> np.ndarray:
    """按 (date, board_id, session_bucket) 分层使用 linspace 等距抽样，严禁整除步长截尾。

    彻底保证代码排在面板末尾的创业板（300xxx）与科创板（688xxx）占比不发生系统性偏移。
    """
    idx = np.asarray(indices, dtype=np.int64)
    if max_rows is None or len(idx) <= int(max_rows):
        return np.sort(idx)
    cap = max(1, int(max_rows))
    d_sub = np.asarray(day_idx[idx], dtype=np.int64)
    b_sub = np.asarray(board_id[idx], dtype=np.int64)
    if decision_ns is not None:
        t_sub = np.asarray(decision_ns[idx], dtype=np.int64)
        # 4 个时段桶：0=09:30-09:45, 1=09:45-11:30, 2=13:00-13:15, 3=13:15-14:57
        sec = t_sub // 1_000_000_000
        sess = np.where(
            sec < 9 * 3600 + 45 * 60,
            0,
            np.where(sec < 11 * 3600 + 31 * 60, 1, np.where(sec < 13 * 3600 + 15 * 60, 2, 3)),
        )
    else:
        sess = np.zeros(len(idx), dtype=np.int64)

    # 合成唯一分层键：(day, board, sess)
    strata_keys = (d_sub * 16 + b_sub) * 4 + sess
    uniq_k, inv, counts = np.unique(strata_keys, return_inverse=True, return_counts=True)
    n_total = len(idx)

    # 最大余数法按精确比例分配每层配额，确保各板块与各时段比例无偏
    exact_q = counts.astype(np.float64) * (float(cap) / float(n_total))
    alloc = np.floor(exact_q).astype(np.int64)
    # 保证极小但非空层（如稀少的科创板行）只要预算足够就至少拿到 1 个席位
    rem = cap - int(alloc.sum())
    if rem > 0:
        frac = exact_q - alloc.astype(np.float64)
        order = np.argsort(-frac, kind="mergesort")
        for pos in order[:rem]:
            if alloc[pos] < counts[pos]:
                alloc[pos] += 1

    # 对排序后的 inv 分组，使用 linspace 等距采样，绝不使用 len // per_day 整除步长
    sort_ord = np.argsort(inv, kind="mergesort")
    inv_sorted = inv[sort_ord]
    idx_sorted = idx[sort_ord]
    boundaries = np.searchsorted(inv_sorted, np.arange(len(uniq_k) + 1))

    parts: list[np.ndarray] = []
    for g_i in range(len(uniq_k)):
        k_take = int(alloc[g_i])
        if k_take <= 0:
            continue
        lo, hi = int(boundaries[g_i]), int(boundaries[g_i + 1])
        grp = idx_sorted[lo:hi]
        if k_take >= len(grp):
            parts.append(grp)
        elif k_take == 1:
            parts.append(grp[len(grp) // 2 : len(grp) // 2 + 1])
        else:
            pick = np.linspace(0, len(grp) - 1, k_take, dtype=np.int64)
            parts.append(grp[pick])
    out = np.concatenate(parts) if parts else idx[:0]
    return np.sort(out)


def build_data_funnel(
    dates: Sequence[str] | np.ndarray,
    board_id: np.ndarray,
    is_halted: np.ndarray,
    is_st: np.ndarray,
    book_valid: np.ndarray,
    decision_ns: np.ndarray,
) -> dict[str, Any]:
    """生成按交易所 x 年份拆分的逐级过滤留存账。"""
    assert_dev_max_date(dates, max_allowed=DEV_MAX_DATE, context="build_data_funnel")
    buckets: dict[str, dict[str, Any]] = {}
    for i in range(len(board_id)):
        yr = str(dates[i])[:4]
        bid = BoardId(int(board_id[i]))
        key = f"{bid.exchange}_{yr}"
        rec = buckets.setdefault(
            key,
            {
                "rows": 0,
                "halted_rows": 0,
                "st_rows": 0,
                "book_valid_rows": 0,
                "post_093505_rows": 0,
            },
        )
        rec["rows"] += 1
        if is_halted[i]:
            rec["halted_rows"] += 1
        if is_st[i]:
            rec["st_rows"] += 1
        if book_valid[i]:
            rec["book_valid_rows"] += 1
        if int(decision_ns[i]) >= OPENING_ANCHOR_SLOT_V5_NS:
            rec["post_093505_rows"] += 1
    for rec in buckets.values():
        denom = max(1, rec["rows"])
        rec["halted_rate"] = rec["halted_rows"] / denom
        rec["st_rate"] = rec["st_rows"] / denom
        rec["book_valid_rate"] = rec["book_valid_rows"] / denom
    return {"by_exchange_year": buckets, "total_rows": int(len(board_id))}


def seal_panel_batch(
    *,
    dates: np.ndarray,
    day_idx: np.ndarray,
    code_idx: np.ndarray,
    board_id: np.ndarray,
    decision_ns: np.ndarray,
    mid_px: np.ndarray,
    bid1_px: np.ndarray,
    ask1_px: np.ndarray,
    bid1_qty: np.ndarray,
    ask1_qty: np.ndarray,
    d10_bid_rmb: np.ndarray,
    d10_ask_rmb: np.ndarray,
    limit_up_px: np.ndarray,
    limit_down_px: np.ndarray,
    is_halted: np.ndarray,
    halt_known: np.ndarray,
    is_st: np.ndarray,
    prior_sigma_bp: np.ndarray,
    features: np.ndarray,
    feature_names: Sequence[str],
    feature_state_mask: np.ndarray,
    segment_returns_bp: np.ndarray | None = None,
    segment_mature_day_idx: np.ndarray | None = None,
    is_f5_locked: np.ndarray | None = None,
    f5_settle_day_idx: np.ndarray | None = None,
    f5_cutoff_ret_bp: np.ndarray | None = None,
    f5_realized_ret_bp: np.ndarray | None = None,
    mixed_container_io_filtered: bool = False,
    max_allowed_date: str = DEV_MAX_DATE,
) -> PanelBatch:
    """校验时间边界与物理字段后封装不可变签名头的 PanelBatch。"""
    max_d = assert_dev_max_date(dates, max_allowed=max_allowed_date, context="M1_seal_panel_batch")
    if max_d > DEV_MAX_DATE:
        raise SampleIsolationError(f"禁止构建越过 {DEV_MAX_DATE} 的开发面板: {max_d}")
    mid_arr = np.asarray(mid_px, dtype=np.float64)
    bid_arr = np.asarray(bid1_px, dtype=np.float64)
    ask_arr = np.asarray(ask1_px, dtype=np.float64)
    tick_b = np.asarray(compute_tick_burden_bp(mid_arr), dtype=np.float64)
    sp_ticks = np.where(
        np.isfinite(bid_arr) & np.isfinite(ask_arr) & (ask_arr >= bid_arr),
        (ask_arr - bid_arr) / 0.01,
        np.nan,
    )
    buy_ok, sell_ok = detect_valid_two_sided_book(
        bid_arr, ask_arr, bid1_qty, ask1_qty, limit_up_px, limit_down_px
    )
    funnel = build_data_funnel(dates, board_id, is_halted, is_st, buy_ok | sell_ok, decision_ns)
    digest = sha256_of_bytes(
        f"{max_d}|{len(mid_arr)}|{len(feature_names)}|".encode("utf-8")
        + np.asarray(decision_ns, dtype=np.int64).tobytes()[:4096]
    )
    header = ArtifactHeader(
        module_name="M1_panel_clock",
        schema="t0_modular.panel_batch.v1",
        max_date=max_d,
        row_count=int(len(mid_arr)),
        payload_sha256=digest,
        mixed_container_io_filtered=bool(mixed_container_io_filtered),
    )
    return PanelBatch(
        header=header,
        dates=np.asarray(dates, dtype=object),
        day_idx=np.asarray(day_idx, dtype=np.int64),
        code_idx=np.asarray(code_idx, dtype=np.int64),
        board_id=np.asarray(board_id, dtype=np.uint8),
        decision_ns=np.asarray(decision_ns, dtype=np.int64),
        mid_px=mid_arr,
        bid1_px=bid_arr,
        ask1_px=ask_arr,
        bid1_qty=np.asarray(bid1_qty, dtype=np.float64),
        ask1_qty=np.asarray(ask1_qty, dtype=np.float64),
        d10_bid_rmb=np.asarray(d10_bid_rmb, dtype=np.float64),
        d10_ask_rmb=np.asarray(d10_ask_rmb, dtype=np.float64),
        limit_up_px=np.asarray(limit_up_px, dtype=np.float64),
        limit_down_px=np.asarray(limit_down_px, dtype=np.float64),
        is_halted=np.asarray(is_halted, dtype=bool),
        halt_known=np.asarray(halt_known, dtype=bool),
        is_st=np.asarray(is_st, dtype=bool),
        prior_sigma_bp=np.asarray(prior_sigma_bp, dtype=np.float64),
        tick_burden_bp=tick_b,
        spread_ticks=sp_ticks,
        features=np.asarray(features, dtype=np.float32),
        feature_names=tuple(feature_names),
        feature_state_mask=np.asarray(feature_state_mask, dtype=np.uint8),
        segment_returns_bp=(None if segment_returns_bp is None else np.asarray(segment_returns_bp, dtype=np.float64)),
        segment_mature_day_idx=(
            None if segment_mature_day_idx is None else np.asarray(segment_mature_day_idx, dtype=np.int64)
        ),
        is_f5_locked=(None if is_f5_locked is None else np.asarray(is_f5_locked, dtype=bool)),
        f5_settle_day_idx=(None if f5_settle_day_idx is None else np.asarray(f5_settle_day_idx, dtype=np.int64)),
        f5_cutoff_ret_bp=(None if f5_cutoff_ret_bp is None else np.asarray(f5_cutoff_ret_bp, dtype=np.float64)),
        f5_realized_ret_bp=(None if f5_realized_ret_bp is None else np.asarray(f5_realized_ret_bp, dtype=np.float64)),
        funnel_summary=funnel,
    )
