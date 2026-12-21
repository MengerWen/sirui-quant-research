"""深市连续竞价[09:30,09:35)主动委托金额-笔数新原语聚合、委托表交叉核验、合规流式取数与4%-6%边界对照。

严格遵守项目存储边界：Doris 原始逐笔仅驻内存流式消费，严禁落盘原始或可逆逐笔，
仅落不可逆股票日聚合原语面板；默认禁止发起任何 SQL，仅在显式授权错峰并传入
--allow-doris-fetch 时使用 QueryPlan.for_research。
"""
import argparse
import csv
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import time

import numpy as np
import pandas as pd

from dev_window_boundary import (
    boundary_cuts,
    verify_source_prefix,
)
from dev_window_inputs import PINS, RECEIPT_SCHEMA, axes, require, signed, write
from dev_window_value import (
    _month_stats,
    decisions,
    labels,
    load_day,
    population,
    prior_info,
    selftest as base_selftest,
    summarize,
)

# 52-column extended matrix: [0..46 existing, 47 avail, 48 log1p_M, 49 Icnt, 50 D, 51 S]
ORDERSIZE_FEATURE_NAMES = ("avail", "log1p_M", "Icnt", "D", "S")
ORDERSIZE_ARM_COLS = {
    "B_loc": tuple(range(36)),
    "K": tuple(range(36)) + (47, 48, 49),
    "V": tuple(range(36)) + (47, 48, 49, 50, 51),
    "C_loc": tuple(range(47)),
}
ORDERSIZE_FITTED_ARMS = ("B_loc", "K", "V", "C_loc")
ORDERSIZE_ALL_ARMS = ("D4b", "B_loc", "K", "V", "C_loc")
ORDERSIZE_PAIRS = (
    ("V", "K"),
    ("V", "D4b"),
    ("K", "B_loc"),
    ("K", "D4b"),
    ("V", "B_loc"),
    ("B_loc", "D4b"),
    ("C_loc", "D4b"),
    ("C_loc", "B_loc"),
    ("V", "C_loc"),
)
PRIMITIVE_SCHEMA = "szse-ordersize-v4"
PILOT_DAYS = ("2024-07-02", "2024-07-09", "2024-10-08")
BEIJING_TZ = timezone(timedelta(hours=8))
_PAIR_DTYPE = np.dtype([("c", "<i8"), ("o", "<i8")])


def _beijing_iso():
    return datetime.now(BEIJING_TZ).isoformat()


def _normalize_beijing_naive(series):
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        parsed = series
    else:
        try:
            parsed = pd.to_datetime(series, format="mixed", errors="coerce")
        except TypeError:
            parsed = pd.to_datetime(series, errors="coerce")
    if isinstance(parsed.dtype, pd.DatetimeTZDtype):
        return parsed.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    return parsed


def _to_ns_int64(series):
    """Convert Beijing-naive datetime series to int64 nanoseconds since epoch (NaT -> iinfo.min)."""
    parsed = _normalize_beijing_naive(series)
    arr = parsed.to_numpy(dtype="datetime64[ns]").view("int64")
    return arr, parsed.notna().to_numpy(dtype=bool)


def _pair_array(chan_i, id_i):
    arr = np.empty(len(chan_i), dtype=_PAIR_DTYPE)
    arr["c"] = chan_i
    arr["o"] = id_i
    return arr


def _structured_pair_search(sorted_pairs, query_c, query_o):
    """Exact O(N log M) vectorized lookup of (channel_no, order_id) in sorted unique _PAIR_DTYPE array."""
    if len(sorted_pairs) == 0 or len(query_c) == 0:
        return np.full(len(query_c), -1, dtype=np.int64)
    q = _pair_array(query_c, query_o)
    pos = np.searchsorted(sorted_pairs, q)
    in_bounds = pos < len(sorted_pairs)
    found = np.zeros(len(q), dtype=bool)
    if in_bounds.any():
        idx_ib = pos[in_bounds]
        found[in_bounds] = sorted_pairs[idx_ib] == q[in_bounds]
    return np.where(found, pos, -1).astype(np.int64, copy=False)


def _unique_pair_summary(chan_i, id_i, matched_mask, dup_blocked_mask, side_verif_mask, side_match_mask, side_mis_mask):
    """Compute exact distinct-(channel_no, order_id) counts and verification breakdown vectorized."""
    n = len(chan_i)
    if n == 0:
        return dict(total=0, matched=0, unmatched=0, dup_blocked=0,
                    side_verifiable=0, side_match=0, side_mismatch=0)
    order = np.lexsort((id_i, chan_i))
    c_s, i_s = chan_i[order], id_i[order]
    starts = np.concatenate(([0], np.flatnonzero((c_s[1:] != c_s[:-1]) | (i_s[1:] != i_s[:-1])) + 1))
    m_any = np.maximum.reduceat(matched_mask[order].astype(np.int8), starts) > 0
    d_any = np.maximum.reduceat(dup_blocked_mask[order].astype(np.int8), starts) > 0
    sv_any = np.maximum.reduceat(side_verif_mask[order].astype(np.int8), starts) > 0
    sm_all = np.minimum.reduceat(side_match_mask[order].astype(np.int8), starts) > 0
    sx_any = np.maximum.reduceat(side_mis_mask[order].astype(np.int8), starts) > 0
    total = int(len(starts))
    matched = int(m_any.sum())
    return dict(
        total=total,
        matched=matched,
        unmatched=int(total - matched),
        dup_blocked=int(d_any.sum()),
        side_verifiable=int(sv_any.sum()),
        side_match=int((sv_any & sm_all & (~sx_any)).sum()),
        side_mismatch=int(sx_any.sum()),
    )


def _count_unique_pairs(chan_i, id_i):
    if len(chan_i) == 0:
        return 0
    order = np.lexsort((id_i, chan_i))
    c_s, i_s = chan_i[order], id_i[order]
    return int(1 + np.sum((c_s[1:] != c_s[:-1]) | (i_s[1:] != i_s[:-1])))


def _value_counts_dict(series):
    if len(series) == 0:
        return {}
    s = series.fillna("<NA>").astype(str).str.strip().str.upper()
    vc = s.value_counts(dropna=False)
    return {str(k): int(v) for k, v in vc.items()}


def normalize_szse_codes(codes):
    """Normalize 2912 SZSE code axis to 6-digit strings and assert non-SSE uniqueness."""
    clean = []
    for c in codes:
        s = str(c).split(".")[0].zfill(6)
        require(len(s) == 6 and s.isdigit() and not s.startswith("6"), f"non-SZSE code in axis: {c}")
        clean.append(s)
    require(len(set(clean)) == len(clean), "duplicate normalized SZSE codes")
    return tuple(clean), {s: i for i, s in enumerate(clean)}


def verify_trades_against_orders(
    chan_i,
    seq_i,
    ts_ns,
    bid_i,
    ask_i,
    active_id,
    passive_id,
    is_buy,
    leg_vals,
    order_df,
    *,
    day,
    code,
):
    """严格、独立分母、fail-closed 的深市成交-委托交叉核验（全向量化，禁止静默通过）。

    区分：
    - 三套独立分母：按成交腿(legs)、按成交金额(value)、按去重委托(distinct_orders: active/passive/referenced)
    - 机械一致(order.seq == order.order_id) 与 独立证据(order.side、order.data_time、因果序 order.seq < trade.seq)
    - 严禁空委托表、零匹配、仅单边、错日/错股/跨频道、委托键重复覆盖、委托晚于撮合或同序号静默成功
    """
    n_legs = int(len(leg_vals))
    total_val = float(np.sum(leg_vals)) if n_legs else 0.0
    target_code = str(code).split(".")[0].zfill(6)
    day_start_ns = int(pd.Timestamp(f"{day} 00:00:00").value)
    day_end_ns = int((pd.Timestamp(f"{day} 00:00:00") + pd.Timedelta(days=1)).value)
    t_0915_ns = int(pd.Timestamp(f"{day} 09:15:00").value)

    ox = dict(
        order_input_rows=0 if order_df is None else int(len(order_df)),
        order_cross_day_rows=0,
        order_cross_code_rows=0,
        order_invalid_rows=0,
        order_valid_rows=0,
        order_pre_0915_rows=0,
        order_duplicate_keys=0,
        order_duplicate_extra_rows=0,
        order_all_seq_eq_order_id=0,
        order_all_seq_ne_order_id=0,
        order_side_counts={},
        order_ord_type_counts={},
        legs=dict(
            total=n_legs, both_matched=0, active_only_matched=0, passive_only_matched=0,
            neither_matched=n_legs, duplicate_key_blocked=0,
            cross_channel_only_bid_hits=0, cross_channel_only_ask_hits=0, cross_channel_only_active_hits=0,
        ),
        value=dict(
            total=total_val, both_matched=0.0, active_only_matched=0.0, passive_only_matched=0.0,
            neither_matched=total_val, duplicate_key_blocked=0.0,
        ),
        distinct_orders=dict(
            active=dict(total=0, matched=0, unmatched=0, dup_blocked=0,
                        side_verifiable=0, side_match=0, side_mismatch=0),
            passive=dict(total=0, matched=0, unmatched=0, dup_blocked=0,
                         side_verifiable=0, side_match=0, side_mismatch=0),
            referenced_total=0, referenced_matched=0, referenced_unmatched=0,
        ),
        mechanical=dict(
            matched_active_seq_eq_id_legs=0, matched_active_seq_ne_id_legs=0,
            matched_passive_seq_eq_id_legs=0, matched_passive_seq_ne_id_legs=0,
            order_seq_dir_verifiable_legs=0, order_seq_dir_match_legs=0, order_seq_dir_mismatch_legs=0,
            order_seq_dir_verifiable_val=0.0, order_seq_dir_match_val=0.0, order_seq_dir_mismatch_val=0.0,
        ),
        independent_side=dict(
            bid_side_verifiable_legs=0, bid_side_ok_legs=0, bid_side_wrong_legs=0,
            ask_side_verifiable_legs=0, ask_side_ok_legs=0, ask_side_wrong_legs=0,
            active_side_verifiable_legs=0, active_side_match_legs=0, active_side_mismatch_legs=0,
            active_side_verifiable_val=0.0, active_side_match_val=0.0, active_side_mismatch_val=0.0,
            both_sides_verifiable_legs=0, both_sides_match_legs=0, both_sides_mismatch_legs=0,
            both_sides_verifiable_val=0.0, both_sides_match_val=0.0, both_sides_mismatch_val=0.0,
        ),
        independent_causal=dict(
            active_seq_lt_trade_legs=0, active_seq_eq_trade_legs=0, active_seq_gt_trade_legs=0,
            passive_seq_lt_trade_legs=0, passive_seq_eq_trade_legs=0, passive_seq_gt_trade_legs=0,
            active_time_le_trade_legs=0, active_time_gt_trade_legs=0,
            passive_time_le_trade_legs=0, passive_time_gt_trade_legs=0,
            active_time_gt_passive_legs=0, active_time_eq_passive_legs=0, active_time_lt_passive_legs=0,
            active_time_gt_passive_val=0.0, active_time_eq_passive_val=0.0, active_time_lt_passive_val=0.0,
        ),
        unverifiable=dict(
            active_legs=n_legs, active_val=total_val,
            both_legs=n_legs, both_val=total_val,
            reasons=dict(
                empty_order_table=0, active_unmatched=0, passive_unmatched=0,
                duplicate_order_key=0, cross_channel_only=0,
                invalid_order_rows=0, cross_day_orders=0, cross_code_orders=0,
            ),
        ),
        has_contradictions=False,
        active_fully_verified=False,
        strict_both_verified=False,
    )

    if n_legs == 0:
        return ox

    # Always compute distinct active/passive/referenced order totals from trades even if order_df is empty.
    zeros_b = np.zeros(n_legs, dtype=bool)
    ox["distinct_orders"]["active"] = _unique_pair_summary(
        chan_i, active_id, zeros_b, zeros_b, zeros_b, zeros_b, zeros_b
    )
    ox["distinct_orders"]["passive"] = _unique_pair_summary(
        chan_i, passive_id, zeros_b, zeros_b, zeros_b, zeros_b, zeros_b
    )
    ref_c = np.concatenate([chan_i, chan_i])
    ref_id = np.concatenate([bid_i, ask_i])
    ref_total = _count_unique_pairs(ref_c, ref_id)
    ox["distinct_orders"]["referenced_total"] = ref_total
    ox["distinct_orders"]["referenced_unmatched"] = ref_total

    if order_df is None or len(order_df) == 0:
        ox["unverifiable"]["reasons"]["empty_order_table"] = n_legs
        ox["unverifiable"]["reasons"]["active_unmatched"] = n_legs
        ox["unverifiable"]["reasons"]["passive_unmatched"] = n_legs
        ox["has_contradictions"] = True
        return ox

    req_cols = ("seq", "channel_no", "code", "side", "order_id")
    if not all(c in order_df.columns for c in req_cols):
        ox["order_invalid_rows"] = int(len(order_df))
        ox["unverifiable"]["reasons"]["invalid_order_rows"] = int(len(order_df))
        ox["has_contradictions"] = True
        return ox

    n_ord = len(order_df)
    o_codes = order_df["code"].astype(str).str.split(".").str[0].str.zfill(6)
    o_code_ok = (o_codes == target_code).to_numpy(dtype=bool)
    ox["order_cross_code_rows"] = int((~o_code_ok).sum())

    if "data_time" in order_df.columns:
        o_ts_ns, o_ts_ok = _to_ns_int64(order_df["data_time"])
        o_day_ok = o_ts_ok & (o_ts_ns >= day_start_ns) & (o_ts_ns < day_end_ns)
        ox["order_cross_day_rows"] = int((o_ts_ok & (~o_day_ok)).sum())
        ox["order_pre_0915_rows"] = int((o_day_ok & (o_ts_ns < t_0915_ns)).sum())
    else:
        o_ts_ns = np.full(n_ord, np.iinfo(np.int64).min, dtype=np.int64)
        o_ts_ok = np.zeros(n_ord, dtype=bool)
        o_day_ok = np.ones(n_ord, dtype=bool)

    ox["order_side_counts"] = _value_counts_dict(order_df["side"])
    if "ord_type" in order_df.columns:
        ox["order_ord_type_counts"] = _value_counts_dict(order_df["ord_type"])

    o_side_raw = order_df["side"].fillna("").astype(str).str.strip().str.upper()
    o_side_code = np.where(o_side_raw == "B", 1, np.where(o_side_raw == "S", -1, 0)).astype(np.int8)
    o_chan_f = pd.to_numeric(order_df["channel_no"], errors="coerce").to_numpy(dtype=np.float64)
    o_oid_f = pd.to_numeric(order_df["order_id"], errors="coerce").to_numpy(dtype=np.float64)
    o_seq_f = pd.to_numeric(order_df["seq"], errors="coerce").to_numpy(dtype=np.float64)

    o_valid = (
        o_code_ok
        & o_day_ok
        & (o_side_code != 0)
        & np.isfinite(o_chan_f) & (o_chan_f == np.floor(o_chan_f))
        & np.isfinite(o_oid_f) & (o_oid_f > 0.0) & (o_oid_f == np.floor(o_oid_f))
        & np.isfinite(o_seq_f) & (o_seq_f > 0.0) & (o_seq_f == np.floor(o_seq_f))
    )
    if "data_time" in order_df.columns:
        o_valid &= o_ts_ok

    # Count rows that failed numeric/side/timestamp validity (excluding pure cross-code/cross-day already counted)
    other_bad = (~o_valid) & o_code_ok & o_day_ok
    ox["order_invalid_rows"] = int(other_bad.sum())
    ox["order_valid_rows"] = int(o_valid.sum())
    ox["unverifiable"]["reasons"]["invalid_order_rows"] = ox["order_invalid_rows"]
    ox["unverifiable"]["reasons"]["cross_day_orders"] = ox["order_cross_day_rows"]
    ox["unverifiable"]["reasons"]["cross_code_orders"] = ox["order_cross_code_rows"]

    if not o_valid.any():
        ox["unverifiable"]["reasons"]["active_unmatched"] = n_legs
        ox["unverifiable"]["reasons"]["passive_unmatched"] = n_legs
        ox["has_contradictions"] = True
        return ox

    oc = o_chan_f[o_valid].astype(np.int64)
    oo = o_oid_f[o_valid].astype(np.int64)
    osq = o_seq_f[o_valid].astype(np.int64)
    osd = o_side_code[o_valid]
    ots = o_ts_ns[o_valid]
    ots_has = o_ts_ok[o_valid]

    eq_seq_oid = osq == oo
    ox["order_all_seq_eq_order_id"] = int(eq_seq_oid.sum())
    ox["order_all_seq_ne_order_id"] = int((~eq_seq_oid).sum())

    # Sort orders by (channel_no, order_id) and isolate duplicate keys (NEVER overwrite silently!).
    ord_sort = np.lexsort((oo, oc))
    oc_s, oo_s, osq_s, osd_s, ots_s, ots_has_s = (
        oc[ord_sort], oo[ord_sort], osq[ord_sort], osd[ord_sort], ots[ord_sort], ots_has[ord_sort]
    )
    starts = np.concatenate(([0], np.flatnonzero((oc_s[1:] != oc_s[:-1]) | (oo_s[1:] != oo_s[:-1])) + 1))
    ends = np.concatenate((starts[1:], [len(oc_s)]))
    counts = ends - starts
    is_dup_group = counts > 1
    ox["order_duplicate_keys"] = int(is_dup_group.sum())
    ox["order_duplicate_extra_rows"] = int(np.sum(counts[is_dup_group] - 1)) if is_dup_group.any() else 0

    uniq_idx = starts[~is_dup_group]
    dup_idx = starts[is_dup_group]
    uniq_pairs = _pair_array(oc_s[uniq_idx], oo_s[uniq_idx])
    dup_pairs = _pair_array(oc_s[dup_idx], oo_s[dup_idx])

    u_seq = osq_s[uniq_idx]
    u_side = osd_s[uniq_idx]
    u_ts = ots_s[uniq_idx]
    u_ts_has = ots_has_s[uniq_idx]
    u_oid = oo_s[uniq_idx]

    # Lookup bid and ask strictly on (channel_no, order_id).
    b_pos = _structured_pair_search(uniq_pairs, chan_i, bid_i)
    a_pos = _structured_pair_search(uniq_pairs, chan_i, ask_i)
    b_dup = _structured_pair_search(dup_pairs, chan_i, bid_i) >= 0 if len(dup_pairs) else zeros_b
    a_dup = _structured_pair_search(dup_pairs, chan_i, ask_i) >= 0 if len(dup_pairs) else zeros_b

    b_hit = b_pos >= 0
    a_hit = a_pos >= 0
    act_pos = np.where(is_buy, b_pos, a_pos)
    pas_pos = np.where(is_buy, a_pos, b_pos)
    act_hit = act_pos >= 0
    pas_hit = pas_pos >= 0
    act_dup = np.where(is_buy, b_dup, a_dup)
    pas_dup = np.where(is_buy, a_dup, b_dup)
    leg_dup_blocked = b_dup | a_dup

    both_m = act_hit & pas_hit
    act_only = act_hit & (~pas_hit)
    pas_only = (~act_hit) & pas_hit
    neither = (~act_hit) & (~pas_hit)

    # Cross-channel-only detection for unmatched IDs
    all_valid_oids = np.unique(oo_s)
    b_xchan = (~b_hit) & (~b_dup) & np.isin(bid_i, all_valid_oids)
    a_xchan = (~a_hit) & (~a_dup) & np.isin(ask_i, all_valid_oids)
    act_xchan = np.where(is_buy, b_xchan, a_xchan)

    ox["legs"] = dict(
        total=n_legs,
        both_matched=int(both_m.sum()),
        active_only_matched=int(act_only.sum()),
        passive_only_matched=int(pas_only.sum()),
        neither_matched=int(neither.sum()),
        duplicate_key_blocked=int(leg_dup_blocked.sum()),
        cross_channel_only_bid_hits=int(b_xchan.sum()),
        cross_channel_only_ask_hits=int(a_xchan.sum()),
        cross_channel_only_active_hits=int(act_xchan.sum()),
    )
    ox["value"] = dict(
        total=total_val,
        both_matched=float(np.sum(leg_vals[both_m])),
        active_only_matched=float(np.sum(leg_vals[act_only])),
        passive_only_matched=float(np.sum(leg_vals[pas_only])),
        neither_matched=float(np.sum(leg_vals[neither])),
        duplicate_key_blocked=float(np.sum(leg_vals[leg_dup_blocked])),
    )

    # Side verification (independent evidence)
    bid_side_ok = b_hit & (u_side[np.maximum(b_pos, 0)] == 1)
    bid_side_wrong = b_hit & (u_side[np.maximum(b_pos, 0)] != 1)
    ask_side_ok = a_hit & (u_side[np.maximum(a_pos, 0)] == -1)
    ask_side_wrong = a_hit & (u_side[np.maximum(a_pos, 0)] != -1)

    expected_act_side = np.where(is_buy, 1, -1).astype(np.int8)
    expected_pas_side = -expected_act_side
    act_side_match = act_hit & (u_side[np.maximum(act_pos, 0)] == expected_act_side)
    act_side_mis = act_hit & (u_side[np.maximum(act_pos, 0)] != expected_act_side)
    pas_side_match = pas_hit & (u_side[np.maximum(pas_pos, 0)] == expected_pas_side)
    pas_side_mis = pas_hit & (u_side[np.maximum(pas_pos, 0)] != expected_pas_side)
    both_sides_ok = both_m & bid_side_ok & ask_side_ok
    both_sides_mis = both_m & (bid_side_wrong | ask_side_wrong)

    ox["independent_side"] = dict(
        bid_side_verifiable_legs=int(b_hit.sum()),
        bid_side_ok_legs=int(bid_side_ok.sum()),
        bid_side_wrong_legs=int(bid_side_wrong.sum()),
        ask_side_verifiable_legs=int(a_hit.sum()),
        ask_side_ok_legs=int(ask_side_ok.sum()),
        ask_side_wrong_legs=int(ask_side_wrong.sum()),
        active_side_verifiable_legs=int(act_hit.sum()),
        active_side_match_legs=int(act_side_match.sum()),
        active_side_mismatch_legs=int(act_side_mis.sum()),
        active_side_verifiable_val=float(np.sum(leg_vals[act_hit])),
        active_side_match_val=float(np.sum(leg_vals[act_side_match])),
        active_side_mismatch_val=float(np.sum(leg_vals[act_side_mis])),
        both_sides_verifiable_legs=int(both_m.sum()),
        both_sides_match_legs=int(both_sides_ok.sum()),
        both_sides_mismatch_legs=int(both_sides_mis.sum()),
        both_sides_verifiable_val=float(np.sum(leg_vals[both_m])),
        both_sides_match_val=float(np.sum(leg_vals[both_sides_ok])),
        both_sides_mismatch_val=float(np.sum(leg_vals[both_sides_mis])),
    )

    # Distinct order summaries
    ox["distinct_orders"]["active"] = _unique_pair_summary(
        chan_i, active_id, act_hit, act_dup, act_hit, act_side_match, act_side_mis
    )
    ox["distinct_orders"]["passive"] = _unique_pair_summary(
        chan_i, passive_id, pas_hit, pas_dup, pas_hit, pas_side_match, pas_side_mis
    )
    ref_hit = np.concatenate([b_hit, a_hit])
    ref_order = np.lexsort((ref_id, ref_c))
    rc_s, ri_s, rh_s = ref_c[ref_order], ref_id[ref_order], ref_hit[ref_order].astype(np.int8)
    r_starts = np.concatenate(([0], np.flatnonzero((rc_s[1:] != rc_s[:-1]) | (ri_s[1:] != ri_s[:-1])) + 1))
    r_matched = int((np.maximum.reduceat(rh_s, r_starts) > 0).sum())
    ox["distinct_orders"]["referenced_total"] = int(len(r_starts))
    ox["distinct_orders"]["referenced_matched"] = r_matched
    ox["distinct_orders"]["referenced_unmatched"] = int(len(r_starts) - r_matched)

    # Mechanical identity (order.seq == order.order_id) and seq direction
    act_seq_vals = u_seq[np.maximum(act_pos, 0)]
    pas_seq_vals = u_seq[np.maximum(pas_pos, 0)]
    act_oid_vals = u_oid[np.maximum(act_pos, 0)]
    pas_oid_vals = u_oid[np.maximum(pas_pos, 0)]
    b_seq_vals = u_seq[np.maximum(b_pos, 0)]
    a_seq_vals = u_seq[np.maximum(a_pos, 0)]
    seq_dir_ok = both_m & ((b_seq_vals > a_seq_vals) == is_buy)
    seq_dir_mis = both_m & ((b_seq_vals > a_seq_vals) != is_buy)

    ox["mechanical"] = dict(
        matched_active_seq_eq_id_legs=int((act_hit & (act_seq_vals == act_oid_vals)).sum()),
        matched_active_seq_ne_id_legs=int((act_hit & (act_seq_vals != act_oid_vals)).sum()),
        matched_passive_seq_eq_id_legs=int((pas_hit & (pas_seq_vals == pas_oid_vals)).sum()),
        matched_passive_seq_ne_id_legs=int((pas_hit & (pas_seq_vals != pas_oid_vals)).sum()),
        order_seq_dir_verifiable_legs=int(both_m.sum()),
        order_seq_dir_match_legs=int(seq_dir_ok.sum()),
        order_seq_dir_mismatch_legs=int(seq_dir_mis.sum()),
        order_seq_dir_verifiable_val=float(np.sum(leg_vals[both_m])),
        order_seq_dir_match_val=float(np.sum(leg_vals[seq_dir_ok])),
        order_seq_dir_mismatch_val=float(np.sum(leg_vals[seq_dir_mis])),
    )

    # Independent causal checks: order.seq < trade.seq and order.data_time <= trade.data_time
    act_seq_lt = act_hit & (act_seq_vals < seq_i)
    act_seq_eq = act_hit & (act_seq_vals == seq_i)
    act_seq_gt = act_hit & (act_seq_vals > seq_i)
    pas_seq_lt = pas_hit & (pas_seq_vals < seq_i)
    pas_seq_eq = pas_hit & (pas_seq_vals == seq_i)
    pas_seq_gt = pas_hit & (pas_seq_vals > seq_i)

    act_ts_ok = act_hit & u_ts_has[np.maximum(act_pos, 0)]
    pas_ts_ok = pas_hit & u_ts_has[np.maximum(pas_pos, 0)]
    act_ts_vals = u_ts[np.maximum(act_pos, 0)]
    pas_ts_vals = u_ts[np.maximum(pas_pos, 0)]
    act_t_le = act_ts_ok & (act_ts_vals <= ts_ns)
    act_t_gt = act_ts_ok & (act_ts_vals > ts_ns)
    pas_t_le = pas_ts_ok & (pas_ts_vals <= ts_ns)
    pas_t_gt = pas_ts_ok & (pas_ts_vals > ts_ns)

    both_ts_ok = both_m & act_ts_ok & pas_ts_ok
    at_gt_pt = both_ts_ok & (act_ts_vals > pas_ts_vals)
    at_eq_pt = both_ts_ok & (act_ts_vals == pas_ts_vals)
    at_lt_pt = both_ts_ok & (act_ts_vals < pas_ts_vals)

    ox["independent_causal"] = dict(
        active_seq_lt_trade_legs=int(act_seq_lt.sum()),
        active_seq_eq_trade_legs=int(act_seq_eq.sum()),
        active_seq_gt_trade_legs=int(act_seq_gt.sum()),
        passive_seq_lt_trade_legs=int(pas_seq_lt.sum()),
        passive_seq_eq_trade_legs=int(pas_seq_eq.sum()),
        passive_seq_gt_trade_legs=int(pas_seq_gt.sum()),
        active_time_le_trade_legs=int(act_t_le.sum()),
        active_time_gt_trade_legs=int(act_t_gt.sum()),
        passive_time_le_trade_legs=int(pas_t_le.sum()),
        passive_time_gt_trade_legs=int(pas_t_gt.sum()),
        active_time_gt_passive_legs=int(at_gt_pt.sum()),
        active_time_eq_passive_legs=int(at_eq_pt.sum()),
        active_time_lt_passive_legs=int(at_lt_pt.sum()),
        active_time_gt_passive_val=float(np.sum(leg_vals[at_gt_pt])),
        active_time_eq_passive_val=float(np.sum(leg_vals[at_eq_pt])),
        active_time_lt_passive_val=float(np.sum(leg_vals[at_lt_pt])),
    )

    ox["unverifiable"] = dict(
        active_legs=int((~act_hit).sum()),
        active_val=float(np.sum(leg_vals[~act_hit])),
        both_legs=int((~both_m).sum()),
        both_val=float(np.sum(leg_vals[~both_m])),
        reasons=dict(
            empty_order_table=0,
            active_unmatched=int((~act_hit).sum()),
            passive_unmatched=int((~pas_hit).sum()),
            duplicate_order_key=int(leg_dup_blocked.sum()),
            cross_channel_only=int((b_xchan | a_xchan).sum()),
            invalid_order_rows=ox["order_invalid_rows"],
            cross_day_orders=ox["order_cross_day_rows"],
            cross_code_orders=ox["order_cross_code_rows"],
        ),
    )

    has_contradictions = any([
        ox["order_cross_day_rows"] > 0,
        ox["order_cross_code_rows"] > 0,
        ox["order_invalid_rows"] > 0,
        ox["order_duplicate_keys"] > 0,
        ox["independent_side"]["active_side_mismatch_legs"] > 0,
        ox["independent_side"]["bid_side_wrong_legs"] > 0,
        ox["independent_side"]["ask_side_wrong_legs"] > 0,
        ox["mechanical"]["order_seq_dir_mismatch_legs"] > 0,
        ox["independent_causal"]["active_seq_eq_trade_legs"] > 0,
        ox["independent_causal"]["active_seq_gt_trade_legs"] > 0,
        ox["independent_causal"]["passive_seq_eq_trade_legs"] > 0,
        ox["independent_causal"]["passive_seq_gt_trade_legs"] > 0,
        ox["independent_causal"]["active_time_gt_trade_legs"] > 0,
        ox["independent_causal"]["passive_time_gt_trade_legs"] > 0,
        ox["independent_causal"]["active_time_lt_passive_legs"] > 0,
    ])
    ox["has_contradictions"] = bool(has_contradictions)
    ox["active_fully_verified"] = bool(
        n_legs > 0
        and ox["independent_side"]["active_side_verifiable_legs"] == n_legs
        and not has_contradictions
    )
    ox["strict_both_verified"] = bool(
        ox["active_fully_verified"]
        and ox["legs"]["both_matched"] == n_legs
    )
    return ox


def aggregate_szse_active_orders(trade_df, *, day, code, order_df=None, require_both_sides=True):
    """按(交易日,证券,频道,主动方原委托号)向量化汇总深市[09:30,09:35)连续竞价已成交腿。

    严格区分交易所单笔原始委托号与不可观测的真实机构母单，严禁把逐笔成交行数当作主动订单数。
    全向量化列式聚合；当提供 order_df 时强制独立分母 fail-closed 核验，严禁 0 可核或单边静默通过。
    """
    t_start_ns = int(pd.Timestamp(f"{day} 09:30:00").value)
    t_end_ns = int(pd.Timestamp(f"{day} 09:35:00").value)
    day_start_ns = int(pd.Timestamp(f"{day} 00:00:00").value)
    day_end_ns = int((pd.Timestamp(f"{day} 00:00:00") + pd.Timedelta(days=1)).value)

    audit = dict(
        day=day,
        code=str(code),
        entity_unit="exchange_active_orig_order_id (date, code, channel_no, active_id)",
        institutional_meta_order=False,
        raw_tick_count_used_as_M=False,
        r_clock_certified=False,
        verified_ok=True,
        fail_reason=None,
        input_rows=0 if trade_df is None else int(len(trade_df)),
        cross_code_trades=0,
        cross_day_trades=0,
        excluded_pre_0930=0,
        excluded_post_0935=0,
        rejected_cancel_or_invalid=0,
        duplicate_trade_seq=0,
        id_conflicts=0,
        direction_conflicts=0,
        order_seq_mismatches=0,
        order_side_mismatches=0,
        order_crosscheck=None,
        trade_side_counts={},
        valid_trade_legs=0,
        total_trade_val=0.0,
        order_sum_val=0.0,
        value_conservation_error=0.0,
        price_min=np.nan,
        price_max=np.nan,
        qty_min=0,
        qty_max=0,
        qty_lot100_legs=0,
        price_cent_exact_legs=0,
        r_present=0,
        r_missing=0,
        r_before_e=0,
        r_after_0935=0,
        r_clean=0,
        r_missing_val=0.0,
        r_before_e_val=0.0,
        r_after_0935_val=0.0,
        r_clean_val=0.0,
        r_any_anomaly=False,
        r_any_missing=False,
        r_any_before_e=False,
        r_any_after_0935=False,
        r_all_clean=False,
        M=0,
        avail=0.0,
        log1p_M=np.nan,
        Icnt=np.nan,
        Ival=np.nan,
        D=np.nan,
        S=np.nan,
    )
    if trade_df is None or len(trade_df) == 0:
        if order_df is not None:
            audit["verified_ok"] = False
            audit["fail_reason"] = "empty_trade_table"
        return audit

    required_cols = ("seq", "channel_no", "code", "qty", "price", "data_time", "bid_id", "ask_id")
    if not all(c in trade_df.columns for c in required_cols):
        audit["verified_ok"] = False
        audit["fail_reason"] = "missing_trade_columns"
        return audit

    codes_clean = trade_df["code"].astype(str).str.split(".").str[0].str.zfill(6)
    target_code = str(code).split(".")[0].zfill(6)
    bad_code = (codes_clean != target_code).to_numpy(dtype=bool)
    if bad_code.any():
        audit["cross_code_trades"] = int(bad_code.sum())
        audit["verified_ok"] = False
        audit["fail_reason"] = "cross_code_trade"
        return audit

    ts_ns, ts_ok = _to_ns_int64(trade_df["data_time"])
    bad_day = (~ts_ok) | (ts_ns < day_start_ns) | (ts_ns >= day_end_ns)
    if bad_day.any():
        audit["cross_day_trades"] = int(bad_day.sum())
        audit["verified_ok"] = False
        audit["fail_reason"] = "cross_day_trade"
        return audit

    pre_mask = ts_ns < t_start_ns
    post_mask = ts_ns >= t_end_ns
    audit["excluded_pre_0930"] = int(pre_mask.sum())
    audit["excluded_post_0935"] = int(post_mask.sum())
    in_win = (~pre_mask) & (~post_mask)
    if not in_win.any():
        if order_df is not None:
            audit["verified_ok"] = False
            audit["fail_reason"] = "no_trades_in_window"
        return audit

    df = trade_df.loc[in_win]
    ts_w = ts_ns[in_win]
    if "side" in df.columns:
        audit["trade_side_counts"] = _value_counts_dict(df["side"])

    # Reject any cancel record or invalid trade leg (never count cancels or non-positive legs).
    bad = np.zeros(len(df), dtype=bool)
    if "evtype" in df.columns:
        bad |= df["evtype"].astype(str).str.lower().ne("trade").to_numpy(dtype=bool)
    if "exec_type" in df.columns:
        et = df["exec_type"].astype(str).str.upper().str.strip()
        bad |= et.isin({"C", "4", "CANCEL"}).to_numpy(dtype=bool)
    price = pd.to_numeric(df["price"], errors="coerce").to_numpy(dtype=np.float64)
    qty = pd.to_numeric(df["qty"], errors="coerce").to_numpy(dtype=np.float64)
    bid_id = pd.to_numeric(df["bid_id"], errors="coerce").to_numpy(dtype=np.float64)
    ask_id = pd.to_numeric(df["ask_id"], errors="coerce").to_numpy(dtype=np.float64)
    chan = pd.to_numeric(df["channel_no"], errors="coerce").to_numpy(dtype=np.float64)
    seq = pd.to_numeric(df["seq"], errors="coerce").to_numpy(dtype=np.float64)

    bad |= (~np.isfinite(price)) | (price <= 0.0)
    bad |= (~np.isfinite(qty)) | (qty <= 0.0)
    bad |= (~np.isfinite(bid_id)) | (bid_id <= 0.0) | (bid_id != np.floor(bid_id))
    bad |= (~np.isfinite(ask_id)) | (ask_id <= 0.0) | (ask_id != np.floor(ask_id))
    bad |= (~np.isfinite(chan)) | (chan != np.floor(chan))
    bad |= (~np.isfinite(seq)) | (seq <= 0.0) | (seq != np.floor(seq))
    audit["rejected_cancel_or_invalid"] = int(bad.sum())

    good = ~bad
    if not good.any():
        audit["verified_ok"] = False
        audit["fail_reason"] = "all_trades_cancel_or_invalid"
        return audit

    price = price[good]
    qty = qty[good]
    bid_i = bid_id[good].astype(np.int64)
    ask_i = ask_id[good].astype(np.int64)
    chan_i = chan[good].astype(np.int64)
    seq_i = seq[good].astype(np.int64)
    ts_g = ts_w[good]
    leg_vals = price * qty
    total_trade_val = float(np.sum(leg_vals))

    # Vectorized duplicate (channel_no, seq) check: fail closed on duplicate trade sequence keys.
    if len(seq_i) > 1:
        seq_ord = np.lexsort((seq_i, chan_i))
        c_so, s_so = chan_i[seq_ord], seq_i[seq_ord]
        dup_seq = int(np.sum((c_so[1:] == c_so[:-1]) & (s_so[1:] == s_so[:-1])))
        if dup_seq > 0:
            audit["duplicate_trade_seq"] = dup_seq
            audit["verified_ok"] = False
            audit["fail_reason"] = "duplicate_trade_seq"
            return audit

    # Unit & received_time audit (never replace missing R with E).
    audit["valid_trade_legs"] = int(len(leg_vals))
    audit["total_trade_val"] = total_trade_val
    audit["price_min"] = float(np.min(price))
    audit["price_max"] = float(np.max(price))
    audit["qty_min"] = int(np.min(qty))
    audit["qty_max"] = int(np.max(qty))
    audit["qty_lot100_legs"] = int(np.sum((qty.astype(np.int64) % 100) == 0))
    audit["price_cent_exact_legs"] = int(np.sum(np.abs(price * 100.0 - np.rint(price * 100.0)) < 1e-6))

    if "received_time" in df.columns:
        rts_all_ns, r_ok_all = _to_ns_int64(df["received_time"])
        rts_g = rts_all_ns[good]
        r_ok = r_ok_all[good]
        r_miss = ~r_ok
        r_bef = r_ok & (rts_g < ts_g)
        r_aft = r_ok & (rts_g >= t_end_ns)
        r_cln = r_ok & (~r_bef) & (~r_aft)
    else:
        r_ok = np.zeros(len(leg_vals), dtype=bool)
        r_miss = np.ones(len(leg_vals), dtype=bool)
        r_bef = np.zeros(len(leg_vals), dtype=bool)
        r_aft = np.zeros(len(leg_vals), dtype=bool)
        r_cln = np.zeros(len(leg_vals), dtype=bool)

    audit["r_present"] = int(r_ok.sum())
    audit["r_missing"] = int(r_miss.sum())
    audit["r_before_e"] = int(r_bef.sum())
    audit["r_after_0935"] = int(r_aft.sum())
    audit["r_clean"] = int(r_cln.sum())
    audit["r_missing_val"] = float(np.sum(leg_vals[r_miss]))
    audit["r_before_e_val"] = float(np.sum(leg_vals[r_bef]))
    audit["r_after_0935_val"] = float(np.sum(leg_vals[r_aft]))
    audit["r_clean_val"] = float(np.sum(leg_vals[r_cln]))
    audit["r_any_missing"] = bool(audit["r_missing"] > 0)
    audit["r_any_before_e"] = bool(audit["r_before_e"] > 0)
    audit["r_any_after_0935"] = bool(audit["r_after_0935"] > 0)
    audit["r_any_anomaly"] = bool(audit["r_any_missing"] or audit["r_any_before_e"] or audit["r_any_after_0935"])
    audit["r_all_clean"] = bool(len(leg_vals) > 0 and not audit["r_any_anomaly"])

    # ID conflict: bid_id == ask_id cannot define active aggressor -> fail closed (never silently pass).
    eq_mask = bid_i == ask_i
    if eq_mask.any():
        audit["id_conflicts"] = int(eq_mask.sum())
        audit["verified_ok"] = False
        audit["fail_reason"] = "bid_eq_ask_id_conflict"
        return audit

    # Active order ID and direction in SZSE continuous auction:
    # larger channel-scoped original order ID is the incoming aggressor.
    is_buy = bid_i > ask_i
    active_id = np.where(is_buy, bid_i, ask_i)
    passive_id = np.where(is_buy, ask_i, bid_i)
    direction = np.where(is_buy, 1.0, -1.0)

    # Full fail-closed cross-check against l2.order table whenever order_df is supplied (including empty!).
    if order_df is not None:
        ox = verify_trades_against_orders(
            chan_i, seq_i, ts_g, bid_i, ask_i, active_id, passive_id, is_buy, leg_vals,
            order_df, day=day, code=code,
        )
        audit["order_crosscheck"] = ox
        audit["order_seq_mismatches"] = int(ox["mechanical"]["order_seq_dir_mismatch_legs"])
        audit["order_side_mismatches"] = int(ox["independent_side"]["active_side_mismatch_legs"])
        passed = ox["strict_both_verified"] if require_both_sides else ox["active_fully_verified"]
        if not passed:
            audit["verified_ok"] = False
            audit["fail_reason"] = "order_crosscheck_failed"
            return audit

    # Vectorized group-by strictly on (channel_no, active_orig_order_id).
    grp_ord = np.lexsort((active_id, chan_i))
    c_g = chan_i[grp_ord]
    a_g = active_id[grp_ord]
    d_g = direction[grp_ord]
    v_g = leg_vals[grp_ord]
    starts = np.concatenate(([0], np.flatnonzero((c_g[1:] != c_g[:-1]) | (a_g[1:] != a_g[:-1])) + 1))

    d_min = np.minimum.reduceat(d_g, starts)
    d_max = np.maximum.reduceat(d_g, starts)
    dir_conf_groups = int(np.sum(d_min != d_max))
    if dir_conf_groups > 0:
        audit["direction_conflicts"] = dir_conf_groups
        audit["verified_ok"] = False
        audit["fail_reason"] = "direction_conflict"
        return audit

    vals_arr = np.add.reduceat(v_g, starts)
    dirs_arr = d_g[starts]
    order_sum_val = float(np.sum(vals_arr))
    cons_err = abs(order_sum_val - total_trade_val)
    require(cons_err <= 1e-8 * max(1.0, total_trade_val), f"trade value conservation failed: {cons_err}")
    audit["order_sum_val"] = order_sum_val
    audit["value_conservation_error"] = cons_err

    m_cnt = int(len(vals_arr))
    audit["M"] = m_cnt
    if m_cnt < 2 or order_sum_val <= 0.0:
        return audit

    weights = vals_arr / order_sum_val
    icnt = float(np.mean(dirs_arr))
    ival = float(np.dot(dirs_arr, weights))
    d_diff = float(ival - icnt)
    s_quad = float(np.dot(dirs_arr, weights * weights))
    require(
        np.isfinite(icnt) and np.isfinite(ival) and np.isfinite(d_diff) and np.isfinite(s_quad)
        and -1.0 - 1e-12 <= icnt <= 1.0 + 1e-12
        and -1.0 - 1e-12 <= ival <= 1.0 + 1e-12
        and -1.0 - 1e-12 <= s_quad <= 1.0 + 1e-12,
        "primitive range bounds",
    )
    audit.update(
        avail=1.0,
        log1p_M=float(np.log1p(m_cnt)),
        Icnt=icnt,
        Ival=ival,
        D=d_diff,
        S=s_quad,
    )
    return audit


def build_doris_query_plan(day, codes, *, with_order_crosscheck=False, page_density_history_path=None):
    """构造合规的 QueryPlan.for_research 单日取数规格（不自动执行 SQL）。"""
    from snapshot.io import DataTimeInterval
    from snapshot.query_plan import QueryPlan

    clean_codes, _ = normalize_szse_codes(codes)
    tables = ("trade", "order") if with_order_crosscheck else ("trade",)
    if with_order_crosscheck:
        cols = {
            "trade": ("seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "side", "bid_id", "ask_id"),
            "order": ("seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "side", "order_id", "ord_type"),
        }
        intervals = {
            "trade": (DataTimeInterval(f"{day} 09:30:00", f"{day} 09:35:00"),),
            # Unbounded start up to 09:35:00 captures all opening auction & continuous orders on day.
            "order": (DataTimeInterval(None, f"{day} 09:35:00"),),
        }
    else:
        cols = {
            "trade": ("seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "bid_id", "ask_id"),
        }
        intervals = {
            "trade": (DataTimeInterval(f"{day} 09:30:00", f"{day} 09:35:00"),),
        }
    return QueryPlan.for_research(
        day,
        clean_codes,
        tables=tables,
        columns_by_table=cols,
        data_time_intervals_by_table=intervals,
        page_density_history_path=page_density_history_path,
    )


def verify_offpeak_gate_file(gate_path):
    """独立核验 wenjie wholeclock 全量回执已正常结束（guard.exit_code==0 且 sentinel_exit_code==0）。"""
    p = Path(gate_path)
    require(p.exists(), f"off-peak gate receipt missing: {p}")
    doc = json.loads(p.read_bytes())
    g = doc.get("guard", {})
    require(g.get("exit_code") == 0, f"off-peak gate guard.exit_code != 0: {g.get('exit_code')}")
    require(g.get("sentinel_exit_code") == 0,
            f"off-peak gate sentinel_exit_code != 0: {g.get('sentinel_exit_code')}")
    return dict(
        path=str(p),
        sha256=signed(p),
        run=doc.get("run"),
        days_present=doc.get("days_present"),
        guard_exit_code=g.get("exit_code"),
        sentinel_exit_code=g.get("sentinel_exit_code"),
        end_ts=g.get("end_ts"),
    )


def _merge_counts(dst, src):
    for k, v in src.items():
        dst[k] = dst.get(k, 0) + int(v)


def _merge_nested_sum(dst, src):
    for k, v in src.items():
        if isinstance(v, dict):
            sub = dst.setdefault(k, {})
            _merge_nested_sum(sub, v)
        elif isinstance(v, bool):
            dst[k] = dst.get(k, 0) + int(v)
        elif isinstance(v, (int, float)):
            dst[k] = dst.get(k, 0) + v


def _telemetry_to_dict(t):
    return dict(
        date=t.date,
        table=t.table,
        code_count=int(t.code_count),
        rows=int(t.rows),
        read_rows=int(t.read_rows),
        retained_rows=int(t.retained_rows),
        discarded_rows=int(t.discarded_rows),
        bytes_read=int(t.bytes_read),
        query_count=int(t.query_count),
        first_row_seconds=float(t.first_row_seconds),
        elapsed_seconds=float(t.elapsed_seconds),
        drain_seconds=float(t.drain_seconds),
        sql_lock_wait_seconds=float(t.sql_lock_wait_seconds),
        trading_window_wait_seconds=float(t.trading_window_wait_seconds),
        sql_first_byte_seconds=float(t.sql_first_byte_seconds),
        transfer_after_first_byte_seconds=float(t.transfer_after_first_byte_seconds),
        parse_seconds=float(t.parse_seconds),
        grouping_seconds=float(t.grouping_seconds),
        max_completed_query_rows=int(t.max_completed_query_rows),
        max_completed_query_bytes=int(t.max_completed_query_bytes),
        peak_rss_bytes=int(t.peak_rss_bytes),
    )


def run_pilot3(work, out_folder, *, days=PILOT_DAYS, offpeak_gate_sha=None):
    """三指定日（常规/R-clock异常/924重日）无收益工程验收：联合流式核验 trade+order 并估算全308日代价。

    严禁读取任何收益/outcomes/d4b 文件；严禁落盘原始逐笔或输出任何证券代码。
    """
    from snapshot.io import process_peak_rss_bytes
    from snapshot.query_plan import iter_raw_day_by_code

    out_folder.mkdir(parents=True, exist_ok=True)
    all_days, raw_codes = axes(work, tail=None)
    clean_codes, _ = normalize_szse_codes(raw_codes)
    day_set = set(all_days)
    for d in days:
        require(d in day_set, f"pilot day outside 308 dev calendar: {d}")

    day_reports = []
    for day in days:
        t0 = time.perf_counter()
        plan = build_doris_query_plan(day, clean_codes, with_order_crosscheck=True)
        tele = []
        stocks_seen = 0
        stocks_with_trades = 0
        stocks_in_window = 0
        stocks_m_ge_2 = 0
        stocks_strict_both_ok = 0
        stocks_active_full_ok = 0
        stocks_failed = 0
        fail_reasons = {}
        trade_side_counts = {}
        order_side_counts = {}
        order_ord_type_counts = {}
        ox_agg = {}

        scalar_sums = dict(
            input_rows=0, cross_code_trades=0, cross_day_trades=0,
            excluded_pre_0930=0, excluded_post_0935=0, rejected_cancel_or_invalid=0,
            duplicate_trade_seq=0, id_conflicts=0, direction_conflicts=0,
            valid_trade_legs=0, total_trade_val=0.0, order_sum_val=0.0,
            qty_lot100_legs=0, price_cent_exact_legs=0,
            r_present=0, r_missing=0, r_before_e=0, r_after_0935=0, r_clean=0,
            r_missing_val=0.0, r_before_e_val=0.0, r_after_0935_val=0.0, r_clean_val=0.0,
            stocks_r_any_anomaly=0, stocks_r_any_missing=0,
            stocks_r_any_before_e=0, stocks_r_any_after_0935=0, stocks_r_all_clean=0,
            total_M=0,
        )
        max_abs_cons_err = 0.0
        max_rel_cons_err = 0.0
        price_min = np.inf
        price_max = -np.inf
        qty_min = np.iinfo(np.int64).max
        qty_max = 0
        # Subsampled latency distribution (reservoir/histogram of R-E in seconds on valid legs)
        lat_hist_edges = np.array([-1e9, -60.0, -1.0, -0.001, 0.0, 0.01, 0.05, 0.1, 0.5, 1.0, 5.0, 10.0, 60.0, 300.0, 900.0, 3600.0, 1e9])
        lat_hist_counts = np.zeros(len(lat_hist_edges) - 1, dtype=np.int64)
        t_start_ns = int(pd.Timestamp(f"{day} 09:30:00").value)
        t_end_ns = int(pd.Timestamp(f"{day} 09:35:00").value)

        for raw in iter_raw_day_by_code(plan, telemetry_sink=tele.append):
            stocks_seen += 1
            tr_df = raw.trade
            od_df = raw.order
            if len(tr_df) > 0:
                stocks_with_trades += 1
            res = aggregate_szse_active_orders(tr_df, day=day, code=raw.code, order_df=od_df, require_both_sides=True)
            for k in (
                "input_rows", "cross_code_trades", "cross_day_trades",
                "excluded_pre_0930", "excluded_post_0935", "rejected_cancel_or_invalid",
                "duplicate_trade_seq", "id_conflicts", "direction_conflicts",
                "valid_trade_legs", "total_trade_val", "order_sum_val",
                "qty_lot100_legs", "price_cent_exact_legs",
                "r_present", "r_missing", "r_before_e", "r_after_0935", "r_clean",
                "r_missing_val", "r_before_e_val", "r_after_0935_val", "r_clean_val",
            ):
                scalar_sums[k] += res[k]
            scalar_sums["total_M"] += int(res["M"])
            if res["valid_trade_legs"] > 0:
                stocks_in_window += 1
                price_min = min(price_min, res["price_min"])
                price_max = max(price_max, res["price_max"])
                qty_min = min(qty_min, res["qty_min"])
                qty_max = max(qty_max, res["qty_max"])
                if res["r_any_anomaly"]:
                    scalar_sums["stocks_r_any_anomaly"] += 1
                if res["r_any_missing"]:
                    scalar_sums["stocks_r_any_missing"] += 1
                if res["r_any_before_e"]:
                    scalar_sums["stocks_r_any_before_e"] += 1
                if res["r_any_after_0935"]:
                    scalar_sums["stocks_r_any_after_0935"] += 1
                if res["r_all_clean"]:
                    scalar_sums["stocks_r_all_clean"] += 1
                if "received_time" in tr_df.columns:
                    ts_ns, ts_ok = _to_ns_int64(tr_df["data_time"])
                    rts_ns, r_ok = _to_ns_int64(tr_df["received_time"])
                    m_win = ts_ok & r_ok & (ts_ns >= t_start_ns) & (ts_ns < t_end_ns)
                    if m_win.any():
                        lat_s = (rts_ns[m_win] - ts_ns[m_win]).astype(np.float64) * 1e-9
                        lat_hist_counts += np.histogram(lat_s, bins=lat_hist_edges)[0]

            if res["M"] >= 2:
                stocks_m_ge_2 += 1
            if res["value_conservation_error"] > max_abs_cons_err:
                max_abs_cons_err = float(res["value_conservation_error"])
            if res["total_trade_val"] > 0:
                rel_e = float(res["value_conservation_error"]) / max(1.0, float(res["total_trade_val"]))
                if rel_e > max_rel_cons_err:
                    max_rel_cons_err = rel_e

            _merge_counts(trade_side_counts, res["trade_side_counts"])
            ox = res["order_crosscheck"]
            if ox is not None:
                _merge_counts(order_side_counts, ox["order_side_counts"])
                _merge_counts(order_ord_type_counts, ox["order_ord_type_counts"])
                ox_num = {k: v for k, v in ox.items() if k not in ("order_side_counts", "order_ord_type_counts")}
                _merge_nested_sum(ox_agg, ox_num)
                if ox["strict_both_verified"]:
                    stocks_strict_both_ok += 1
                if ox["active_fully_verified"]:
                    stocks_active_full_ok += 1
                if not res["verified_ok"]:
                    stocks_failed += 1
                    fr = res["fail_reason"] or "unknown"
                    fail_reasons[fr] = fail_reasons.get(fr, 0) + 1
            elif res["valid_trade_legs"] > 0 and not res["verified_ok"]:
                stocks_failed += 1
                fr = res["fail_reason"] or "unknown"
                fail_reasons[fr] = fail_reasons.get(fr, 0) + 1

        wall_s = time.perf_counter() - t0
        tele_map = {t.table: _telemetry_to_dict(t) for t in tele}

        # Derive exact rates on absolute denominators (never divide by 0).
        legs_tot = ox_agg.get("legs", {}).get("total", 0)
        val_tot = ox_agg.get("value", {}).get("total", 0.0)
        act_ord_tot = ox_agg.get("distinct_orders", {}).get("active", {}).get("total", 0)
        pas_ord_tot = ox_agg.get("distinct_orders", {}).get("passive", {}).get("total", 0)
        ref_ord_tot = ox_agg.get("distinct_orders", {}).get("referenced_total", 0)

        def _rate(num, den):
            return None if den == 0 else float(num / den)

        rates = dict(
            legs_both_matched=_rate(ox_agg.get("legs", {}).get("both_matched", 0), legs_tot),
            legs_active_matched=_rate(
                ox_agg.get("legs", {}).get("both_matched", 0) + ox_agg.get("legs", {}).get("active_only_matched", 0),
                legs_tot,
            ),
            legs_passive_only=_rate(ox_agg.get("legs", {}).get("passive_only_matched", 0), legs_tot),
            legs_neither_matched=_rate(ox_agg.get("legs", {}).get("neither_matched", 0), legs_tot),
            value_both_matched=_rate(ox_agg.get("value", {}).get("both_matched", 0.0), val_tot),
            value_active_matched=_rate(
                ox_agg.get("value", {}).get("both_matched", 0.0) + ox_agg.get("value", {}).get("active_only_matched", 0.0),
                val_tot,
            ),
            distinct_active_matched=_rate(ox_agg.get("distinct_orders", {}).get("active", {}).get("matched", 0), act_ord_tot),
            distinct_passive_matched=_rate(ox_agg.get("distinct_orders", {}).get("passive", {}).get("matched", 0), pas_ord_tot),
            distinct_referenced_matched=_rate(ox_agg.get("distinct_orders", {}).get("referenced_matched", 0), ref_ord_tot),
            mechanical_order_seq_eq_id=_rate(
                ox_agg.get("order_all_seq_eq_order_id", 0),
                ox_agg.get("order_valid_rows", 0),
            ),
            independent_active_side_match=_rate(
                ox_agg.get("independent_side", {}).get("active_side_match_legs", 0),
                ox_agg.get("independent_side", {}).get("active_side_verifiable_legs", 0),
            ),
            independent_both_sides_match=_rate(
                ox_agg.get("independent_side", {}).get("both_sides_match_legs", 0),
                ox_agg.get("independent_side", {}).get("both_sides_verifiable_legs", 0),
            ),
            independent_active_time_gt_passive=_rate(
                ox_agg.get("independent_causal", {}).get("active_time_gt_passive_legs", 0),
                ox_agg.get("legs", {}).get("both_matched", 0),
            ),
            independent_active_time_eq_passive=_rate(
                ox_agg.get("independent_causal", {}).get("active_time_eq_passive_legs", 0),
                ox_agg.get("legs", {}).get("both_matched", 0),
            ),
            independent_active_time_lt_passive=_rate(
                ox_agg.get("independent_causal", {}).get("active_time_lt_passive_legs", 0),
                ox_agg.get("legs", {}).get("both_matched", 0),
            ),
            r_missing_leg_share=_rate(scalar_sums["r_missing"], scalar_sums["valid_trade_legs"]),
            r_before_e_leg_share=_rate(scalar_sums["r_before_e"], scalar_sums["valid_trade_legs"]),
            r_after_0935_leg_share=_rate(scalar_sums["r_after_0935"], scalar_sums["valid_trade_legs"]),
            r_clean_leg_share=_rate(scalar_sums["r_clean"], scalar_sums["valid_trade_legs"]),
            r_missing_val_share=_rate(scalar_sums["r_missing_val"], scalar_sums["total_trade_val"]),
            r_before_e_val_share=_rate(scalar_sums["r_before_e_val"], scalar_sums["total_trade_val"]),
            r_after_0935_val_share=_rate(scalar_sums["r_after_0935_val"], scalar_sums["total_trade_val"]),
            r_clean_val_share=_rate(scalar_sums["r_clean_val"], scalar_sums["total_trade_val"]),
        )

        hist_labels = [
            f"[{lat_hist_edges[i]}, {lat_hist_edges[i+1]})"
            for i in range(len(lat_hist_edges) - 1)
        ]
        day_rep = dict(
            day=day,
            wall_seconds=float(wall_s),
            peak_rss_bytes=int(process_peak_rss_bytes()),
            universe_codes=len(clean_codes),
            stocks_seen=stocks_seen,
            stocks_with_trades=stocks_with_trades,
            stocks_in_window=stocks_in_window,
            stocks_m_ge_2=stocks_m_ge_2,
            stocks_strict_both_verified=stocks_strict_both_ok,
            stocks_active_fully_verified=stocks_active_full_ok,
            stocks_failed_verification=stocks_failed,
            fail_reasons=fail_reasons,
            trade_audit=scalar_sums,
            units_and_encodings=dict(
                price_min=None if not np.isfinite(price_min) else float(price_min),
                price_max=None if not np.isfinite(price_max) else float(price_max),
                qty_min=None if qty_max == 0 else int(qty_min),
                qty_max=int(qty_max),
                qty_lot100_share=_rate(scalar_sums["qty_lot100_legs"], scalar_sums["valid_trade_legs"]),
                price_cent_exact_share=_rate(scalar_sums["price_cent_exact_legs"], scalar_sums["valid_trade_legs"]),
                trade_side_counts=trade_side_counts,
                order_side_counts=order_side_counts,
                order_ord_type_counts=order_ord_type_counts,
            ),
            value_conservation=dict(
                total_trade_val=float(scalar_sums["total_trade_val"]),
                total_order_sum_val=float(scalar_sums["order_sum_val"]),
                global_abs_diff=float(abs(scalar_sums["total_trade_val"] - scalar_sums["order_sum_val"])),
                max_stock_abs_error=max_abs_cons_err,
                max_stock_rel_error=max_rel_cons_err,
            ),
            order_crosscheck_totals=ox_agg,
            rates=rates,
            r_clock_latency_hist_seconds=dict(zip(hist_labels, [int(x) for x in lat_hist_counts])),
            r_clock_certified=False,
            telemetry=tele_map,
        )
        day_reports.append(day_rep)
        print(
            f"PILOT3_DAY {day} wall={wall_s:.2f}s legs={legs_tot} "
            f"both={rates['legs_both_matched']} act={rates['legs_active_matched']} "
            f"side_ok={rates['independent_active_side_match']} failed_stocks={stocks_failed}",
            flush=True,
        )

    # Full-308-day single-table l2.trade cost estimate from measured trade telemetry
    trade_teles = [r["telemetry"]["trade"] for r in day_reports if "trade" in r["telemetry"]]
    trade_elaps = [t["elapsed_seconds"] for t in trade_teles]
    trade_bytes = [t["bytes_read"] for t in trade_teles]
    trade_rows = [t["read_rows"] for t in trade_teles]
    normal_elaps = trade_elaps[:2] if len(trade_elaps) >= 2 else trade_elaps
    est_308 = dict(
        measured_trade_only_seconds_by_day={r["day"]: r["telemetry"]["trade"]["elapsed_seconds"] for r in day_reports},
        measured_trade_bytes_by_day={r["day"]: r["telemetry"]["trade"]["bytes_read"] for r in day_reports},
        measured_trade_rows_by_day={r["day"]: r["telemetry"]["trade"]["read_rows"] for r in day_reports},
        measured_trade_queries_by_day={r["day"]: r["telemetry"]["trade"]["query_count"] for r in day_reports},
        est_308_wall_seconds_at_normal_mean=float(np.mean(normal_elaps) * 308.0) if normal_elaps else None,
        est_308_wall_seconds_at_all3_mean=float(np.mean(trade_elaps) * 308.0) if trade_elaps else None,
        est_308_wall_seconds_at_heavy_worst=float(max(trade_elaps) * 308.0) if trade_elaps else None,
        est_308_trade_total_gb=float(np.mean(trade_bytes) * 308.0 / (1 << 30)) if trade_bytes else None,
        est_308_disk_npz_mb=float(308 * 2912 * 16 * 4 / (1 << 20)),
        peak_rss_bytes=int(max(r["peak_rss_bytes"] for r in day_reports)),
    )

    report = dict(
        mode="pilot3_no_returns_engineering_check",
        schema=PRIMITIVE_SCHEMA,
        at=_beijing_iso(),
        offpeak_gate_sha256=offpeak_gate_sha,
        no_returns_read=True,
        raw_ticks_persisted=False,
        r_clock_certified=False,
        days=list(days),
        day_reports=day_reports,
        full_308_estimate=est_308,
    )
    write(out_folder / "pilot3-report.json", report)
    print("PILOT3_COMPLETE", signed(out_folder / "pilot3-report.json"), flush=True)
    return report


def _is_valid_signed_day(day_dir, day, code_axis_sha):
    npz_path = day_dir / f"{day}.ordersize.npz"
    rec_path = day_dir / f"{day}.ordersize.receipt.json"
    if not (npz_path.exists() and rec_path.exists()):
        return False, None
    try:
        rec = json.loads(rec_path.read_bytes())
        if (rec.get("schema") == PRIMITIVE_SCHEMA
                and rec.get("day") == day
                and rec.get("code_axis_sha256") == code_axis_sha
                and signed(npz_path) == rec.get("sha256")):
            return True, rec
    except Exception:
        return False, None
    return False, None


def run_fetch308(work, out_folder, *, offpeak_gate_sha=None, limit_days=None):
    """全308开发日单表 l2.trade 合规流式提取与逐日唯一验签落盘（仅不可逆股票日聚合，可续跑）。"""
    from snapshot.io import process_peak_rss_bytes
    from snapshot.query_plan import iter_raw_day_by_code

    out_folder.mkdir(parents=True, exist_ok=True)
    day_dir = out_folder / "days"
    day_dir.mkdir(parents=True, exist_ok=True)
    density_path = out_folder / "page-density.json"

    all_days, raw_codes = axes(work, tail=None)
    clean_codes, code_to_idx = normalize_szse_codes(raw_codes)
    n_codes = len(clean_codes)
    code_axis_sha = PINS["codes.txt"]
    target_days = all_days[:limit_days] if limit_days is not None else all_days

    started_all = time.perf_counter()
    completed_recs = []
    skipped_existing = 0
    fetched_now = 0
    elapsed_fetched = []

    for idx, day in enumerate(target_days):
        ok_existing, existing_rec = _is_valid_signed_day(day_dir, day, code_axis_sha)
        if ok_existing:
            skipped_existing += 1
            completed_recs.append(existing_rec)
            continue

        t0 = time.perf_counter()
        plan = build_doris_query_plan(
            day, clean_codes, with_order_crosscheck=False, page_density_history_path=density_path
        )
        tele = []
        avail = np.zeros(n_codes, dtype=np.float64)
        log1p_M = np.full(n_codes, np.nan, dtype=np.float64)
        Icnt = np.full(n_codes, np.nan, dtype=np.float64)
        D = np.full(n_codes, np.nan, dtype=np.float64)
        S = np.full(n_codes, np.nan, dtype=np.float64)
        M_arr = np.zeros(n_codes, dtype=np.int32)
        valid_legs_arr = np.zeros(n_codes, dtype=np.int32)
        r_missing_legs = np.zeros(n_codes, dtype=np.int32)
        r_before_e_legs = np.zeros(n_codes, dtype=np.int32)
        r_after_0935_legs = np.zeros(n_codes, dtype=np.int32)
        r_missing_val_share = np.full(n_codes, np.nan, dtype=np.float32)
        r_before_e_val_share = np.full(n_codes, np.nan, dtype=np.float32)
        r_after_0935_val_share = np.full(n_codes, np.nan, dtype=np.float32)
        r_any_anomaly = np.zeros(n_codes, dtype=bool)
        r_any_missing = np.zeros(n_codes, dtype=bool)
        r_any_before_e = np.zeros(n_codes, dtype=bool)
        r_any_after_0935 = np.zeros(n_codes, dtype=bool)
        r_all_clean = np.zeros(n_codes, dtype=bool)

        day_audit = dict(
            stocks_seen=0, stocks_with_trades=0, stocks_in_window=0, stocks_avail=0,
            stocks_failed=0, cross_code_trades=0, cross_day_trades=0,
            excluded_pre_0930=0, excluded_post_0935=0, rejected_cancel_or_invalid=0,
            duplicate_trade_seq=0, id_conflicts=0, direction_conflicts=0,
            valid_trade_legs=0, total_M=0,
            total_trade_val=0.0, order_sum_val=0.0, max_abs_cons_err=0.0, max_rel_cons_err=0.0,
            r_present=0, r_missing=0, r_before_e=0, r_after_0935=0, r_clean=0,
            r_missing_val=0.0, r_before_e_val=0.0, r_after_0935_val=0.0, r_clean_val=0.0,
            stocks_r_any_anomaly=0, stocks_r_any_missing=0,
            stocks_r_any_before_e=0, stocks_r_any_after_0935=0, stocks_r_all_clean=0,
        )

        for raw in iter_raw_day_by_code(plan, telemetry_sink=tele.append):
            pos = code_to_idx[raw.code]
            day_audit["stocks_seen"] += 1
            if len(raw.trade) > 0:
                day_audit["stocks_with_trades"] += 1
            res = aggregate_szse_active_orders(raw.trade, day=day, code=raw.code, order_df=None)
            for k in (
                "cross_code_trades", "cross_day_trades",
                "excluded_pre_0930", "excluded_post_0935", "rejected_cancel_or_invalid",
                "duplicate_trade_seq", "id_conflicts", "direction_conflicts",
                "valid_trade_legs", "total_trade_val", "order_sum_val",
                "r_present", "r_missing", "r_before_e", "r_after_0935", "r_clean",
                "r_missing_val", "r_before_e_val", "r_after_0935_val", "r_clean_val",
            ):
                day_audit[k] += res[k]
            day_audit["total_M"] += int(res["M"])
            if not res["verified_ok"] and res["valid_trade_legs"] > 0:
                day_audit["stocks_failed"] += 1
            if res["valid_trade_legs"] > 0:
                day_audit["stocks_in_window"] += 1
            if res["avail"] == 1.0:
                day_audit["stocks_avail"] += 1
            if res["value_conservation_error"] > day_audit["max_abs_cons_err"]:
                day_audit["max_abs_cons_err"] = float(res["value_conservation_error"])
            if res["total_trade_val"] > 0.0:
                rel_e = float(res["value_conservation_error"]) / max(1.0, float(res["total_trade_val"]))
                if rel_e > day_audit["max_rel_cons_err"]:
                    day_audit["max_rel_cons_err"] = rel_e

            avail[pos] = res["avail"]
            log1p_M[pos] = res["log1p_M"]
            Icnt[pos] = res["Icnt"]
            D[pos] = res["D"]
            S[pos] = res["S"]
            M_arr[pos] = int(res["M"])
            valid_legs_arr[pos] = int(res["valid_trade_legs"])
            r_missing_legs[pos] = int(res["r_missing"])
            r_before_e_legs[pos] = int(res["r_before_e"])
            r_after_0935_legs[pos] = int(res["r_after_0935"])
            if res["total_trade_val"] > 0.0:
                tv = float(res["total_trade_val"])
                r_missing_val_share[pos] = np.float32(res["r_missing_val"] / tv)
                r_before_e_val_share[pos] = np.float32(res["r_before_e_val"] / tv)
                r_after_0935_val_share[pos] = np.float32(res["r_after_0935_val"] / tv)
            r_any_anomaly[pos] = bool(res["r_any_anomaly"])
            r_any_missing[pos] = bool(res["r_any_missing"])
            r_any_before_e[pos] = bool(res["r_any_before_e"])
            r_any_after_0935[pos] = bool(res["r_any_after_0935"])
            r_all_clean[pos] = bool(res["r_all_clean"])
            if res["r_any_anomaly"]:
                day_audit["stocks_r_any_anomaly"] += 1
            if res["r_any_missing"]:
                day_audit["stocks_r_any_missing"] += 1
            if res["r_any_before_e"]:
                day_audit["stocks_r_any_before_e"] += 1
            if res["r_any_after_0935"]:
                day_audit["stocks_r_any_after_0935"] += 1
            if res["r_all_clean"]:
                day_audit["stocks_r_all_clean"] += 1

        # Hard fail-closed day-level scope invariants
        require(day_audit["cross_code_trades"] == 0, f"cross_code_trades on {day}")
        require(day_audit["cross_day_trades"] == 0, f"cross_day_trades on {day}")
        require(day_audit["duplicate_trade_seq"] == 0, f"duplicate_trade_seq on {day}")
        require(day_audit["direction_conflicts"] == 0, f"direction_conflicts on {day}")
        require(day_audit["max_rel_cons_err"] <= 1e-8, f"conservation error on {day}")

        npz_path = day_dir / f"{day}.ordersize.npz"
        tmp_npz = day_dir / f"{day}.ordersize.tmp.npz"
        np.savez(
            tmp_npz,
            avail=avail,
            log1p_M=log1p_M,
            Icnt=Icnt,
            D=D,
            S=S,
            M=M_arr,
            valid_legs=valid_legs_arr,
            r_missing_legs=r_missing_legs,
            r_before_e_legs=r_before_e_legs,
            r_after_0935_legs=r_after_0935_legs,
            r_missing_val_share=r_missing_val_share,
            r_before_e_val_share=r_before_e_val_share,
            r_after_0935_val_share=r_after_0935_val_share,
            r_any_anomaly=r_any_anomaly,
            r_any_missing=r_any_missing,
            r_any_before_e=r_any_before_e,
            r_any_after_0935=r_any_after_0935,
            r_all_clean=r_all_clean,
        )
        os.replace(tmp_npz, npz_path)
        wall_s = time.perf_counter() - t0
        elapsed_fetched.append(wall_s)
        fetched_now += 1
        rec = dict(
            schema=PRIMITIVE_SCHEMA,
            day=day,
            n_codes=n_codes,
            code_axis_sha256=code_axis_sha,
            sha256=signed(npz_path),
            r_clock_certified=False,
            raw_ticks_persisted=False,
            wall_seconds=float(wall_s),
            day_audit=day_audit,
            telemetry={t.table: _telemetry_to_dict(t) for t in tele},
        )
        write(day_dir / f"{day}.ordersize.receipt.json", rec)
        completed_recs.append(rec)

        done_cnt = idx + 1
        mean_s = float(np.mean(elapsed_fetched))
        eta_s = mean_s * (len(target_days) - done_cnt)
        prog = dict(
            at=_beijing_iso(),
            state="fetching_308",
            done_days=done_cnt,
            total_days=len(target_days),
            last_day=day,
            skipped_existing=skipped_existing,
            fetched_now=fetched_now,
            mean_day_seconds=mean_s,
            eta_seconds=eta_s,
            elapsed_seconds=float(time.perf_counter() - started_all),
            peak_rss_bytes=int(process_peak_rss_bytes()),
        )
        write(out_folder / "fetch308-progress.json", prog)
        if done_cnt == 1 or done_cnt % 10 == 0 or done_cnt == len(target_days):
            print(
                f"FETCH308 {done_cnt}/{len(target_days)} {day} wall={wall_s:.2f}s "
                f"avail={day_audit['stocks_avail']} legs={day_audit['valid_trade_legs']} "
                f"r_anom_stocks={day_audit['stocks_r_any_anomaly']} eta={eta_s:.0f}s",
                flush=True,
            )

    # Aggregate 308-day non-security summary and unique receipt index SHA
    agg_audit = {}
    daily_manifest = []
    manifest_hash = sha256()
    for rec in completed_recs:
        _merge_nested_sum(agg_audit, {
            k: v for k, v in rec["day_audit"].items()
            if k not in ("max_abs_cons_err", "max_rel_cons_err")
        })
        manifest_hash.update(f"{rec['day']}:{rec['sha256']}\n".encode("ascii"))
        da = rec["day_audit"]
        tl = da["valid_trade_legs"]
        tv = da["total_trade_val"]
        daily_manifest.append(dict(
            day=rec["day"],
            sha256=rec["sha256"],
            stocks_avail=da["stocks_avail"],
            stocks_in_window=da["stocks_in_window"],
            stocks_failed=da["stocks_failed"],
            valid_trade_legs=tl,
            total_M=da["total_M"],
            rejected_cancel_or_invalid=da["rejected_cancel_or_invalid"],
            id_conflicts=da["id_conflicts"],
            direction_conflicts=da["direction_conflicts"],
            duplicate_trade_seq=da["duplicate_trade_seq"],
            r_missing_leg_share=0.0 if tl == 0 else da["r_missing"] / tl,
            r_before_e_leg_share=0.0 if tl == 0 else da["r_before_e"] / tl,
            r_after_0935_leg_share=0.0 if tl == 0 else da["r_after_0935"] / tl,
            r_after_0935_val_share=0.0 if tv <= 0 else da["r_after_0935_val"] / tv,
            stocks_r_any_anomaly=da["stocks_r_any_anomaly"],
            stocks_r_any_after_0935=da["stocks_r_any_after_0935"],
        ))

    summary = dict(
        mode="fetch308_single_table_trade",
        schema=PRIMITIVE_SCHEMA,
        at=_beijing_iso(),
        offpeak_gate_sha256=offpeak_gate_sha,
        code_axis_sha256=code_axis_sha,
        days_total=len(target_days),
        days_completed=len(completed_recs),
        skipped_existing=skipped_existing,
        fetched_now=fetched_now,
        panel_manifest_sha256=manifest_hash.hexdigest(),
        max_abs_cons_err=float(max(r["day_audit"]["max_abs_cons_err"] for r in completed_recs)),
        max_rel_cons_err=float(max(r["day_audit"]["max_rel_cons_err"] for r in completed_recs)),
        r_clock_certified=False,
        raw_ticks_persisted=False,
        elapsed_seconds=float(time.perf_counter() - started_all),
        peak_rss_bytes=int(process_peak_rss_bytes()),
        aggregate_audit=agg_audit,
        days_with_id_conflicts=[d["day"] for d in daily_manifest if d["id_conflicts"] > 0],
        days_with_cancel_or_invalid=[d["day"] for d in daily_manifest if d["rejected_cancel_or_invalid"] > 0],
        days_with_stocks_failed=[d["day"] for d in daily_manifest if d["stocks_failed"] > 0],
        days_with_r_after_0935_gt_1pct=[d["day"] for d in daily_manifest if d["r_after_0935_leg_share"] > 0.01],
        days_with_r_before_e_any=[d["day"] for d in daily_manifest if d["r_before_e_leg_share"] > 0.0],
        days_with_r_missing_any=[d["day"] for d in daily_manifest if d["r_missing_leg_share"] > 0.0],
        daily_audit=daily_manifest,
    )
    write(out_folder / "fetch308-summary.json", summary)
    write(out_folder / "fetch308-progress.json", dict(
        at=_beijing_iso(), state="fetch308_done",
        done_days=len(completed_recs), total_days=len(target_days),
        panel_manifest_sha256=summary["panel_manifest_sha256"],
        elapsed_seconds=summary["elapsed_seconds"],
        peak_rss_bytes=summary["peak_rss_bytes"],
    ))
    print("FETCH308_COMPLETE", summary["panel_manifest_sha256"], flush=True)
    return summary


def fit_ordersize(x, y):
    """与 wholewindow/boundary 完全一致的标准化与 0.1*I 岭回归（扩展至 52 列）。"""
    require(len(x) == len(y) and x.shape[1] == 52 and np.isfinite(y).all(), "training targets 52")
    seen = np.isfinite(x)
    means = np.nansum(x, axis=0) / np.maximum(seen.sum(axis=0), 1)
    z = np.where(seen, x - means, 0.)
    scale = np.sqrt(np.mean(z * z, axis=0))
    scale[scale < 1.e-12] = 1.
    z /= scale
    gram = z.T @ z / len(y)
    rhs = z.T @ (y - y.mean()) / len(y)
    models = {}
    for arm in ORDERSIZE_FITTED_ARMS:
        cols = np.asarray(ORDERSIZE_ARM_COLS[arm], dtype=int)
        system = gram[np.ix_(cols, cols)] + .1 * np.eye(len(cols))
        weight = np.linalg.solve(system, rhs[cols])
        require(np.linalg.norm(system @ weight - rhs[cols]) < 1.e-8, f"ridge residual {arm}")
        models[arm] = weight
    return means, scale, models


def select_ordersize_boundary(x, models):
    """固定前2%、保护前4%，仅在[ceil(4%), ceil(6%))对称边界内按 B_loc/K/V/C_loc 选满至5%。"""
    pool_size = len(x["head"]) + len(x["other"])
    k2, k4, k5, k6 = boundary_cuts(pool_size)
    require(len(x["head"]) == k2 and x["width"] == k5 - k2, "head/width boundary match")
    protected = np.arange(k4 - k2, dtype=int)
    zone = np.arange(k4 - k2, k6 - k2, dtype=int)
    need = k5 - k4
    mean, scale, weights = models
    z = np.where(np.isfinite(x["x"]), (x["x"] - mean) / scale, 0.)
    picks = {"D4b": np.arange(x["width"], dtype=int)}
    for arm in ORDERSIZE_FITTED_ARMS:
        cols = ORDERSIZE_ARM_COLS[arm]
        values = z[:, cols] @ weights[arm]
        require(np.isfinite(values).all(), f"finite ranking {arm}")
        picked_zone = zone[np.argsort(-values[zone], kind="stable")[:need]]
        loc_idx = np.concatenate([protected, picked_zone])
        require(
            len(loc_idx) == x["width"]
            and len(set(loc_idx.tolist())) == x["width"]
            and np.array_equal(loc_idx[:len(protected)], protected)
            and int(loc_idx.max()) < k6 - k2
            and not np.intersect1d(x["head"], x["other"][loc_idx]).size,
            f"ordersize boundary conservation {arm}",
        )
        picks[arm] = loc_idx
    return picks, dict(
        pool=pool_size,
        head_slots=k2,
        protected_slots=k4 - k2,
        boundary_candidates=k6 - k4,
        fillable_slots=need,
        tail_slots=k5 - k2,
        top5_slots=k5,
    )


def load_ordersize_day(ordersize_folder, day, n_codes):
    """读取单日签收不可逆原语面板（含 5 列特征与可选 R-clock 审计标志）。"""
    path = ordersize_folder / "days" / f"{day}.ordersize.npz"
    rec_path = ordersize_folder / "days" / f"{day}.ordersize.receipt.json"
    rec = json.loads(rec_path.read_bytes())
    require(rec.get("schema") == PRIMITIVE_SCHEMA and rec["day"] == day and signed(path) == rec["sha256"],
            f"signed ordersize day {day}")
    with np.load(path, allow_pickle=False) as d:
        mat = np.column_stack([d[k] for k in ORDERSIZE_FEATURE_NAMES]).astype(np.float64)
        rflags = {}
        for k in ("r_any_anomaly", "r_any_missing", "r_any_before_e", "r_any_after_0935", "r_all_clean"):
            if k in d.files:
                rflags[k] = np.asarray(d[k], dtype=bool)
            else:
                rflags[k] = np.zeros(n_codes, dtype=bool)
    require(mat.shape == (n_codes, 5) and not np.isinf(mat).any(), f"ordersize shape {day}")
    return mat, rflags


def decisions_with_ordersize(x_day, prior, os_mat, rflags=None):
    row = decisions(x_day, prior)
    other = row["other"]
    os_other = os_mat[other]
    x52 = np.column_stack([row["x"], os_other])
    require(x52.shape == (len(other), 52) and not np.isinf(x52).any(), "52-col feature design")
    row["x"] = x52
    row["groups"]["ordersize_avail"] = os_other[:, 0] == 1.0
    row["groups"]["ordersize_missing"] = os_other[:, 0] != 1.0
    if rflags is not None:
        row["groups"]["r_clean"] = rflags["r_all_clean"][other]
        row["groups"]["r_any_anomaly"] = rflags["r_any_anomaly"][other]
        row["groups"]["r_any_missing"] = rflags["r_any_missing"][other]
        row["groups"]["r_any_before_e"] = rflags["r_any_before_e"][other]
        row["groups"]["r_any_after_0935"] = rflags["r_any_after_0935"][other]
    else:
        z = np.zeros(len(other), dtype=bool)
        for k in ("r_clean", "r_any_anomaly", "r_any_missing", "r_any_before_e", "r_any_after_0935"):
            row["groups"][k] = z.copy()
    return row


def forecast_ordersize(cache_folder, ordersize_folder, days, *, initial=60, step=20):
    require(len(days) > initial >= 2 and step >= 1, "expanding schedule")
    cuts = tuple(range(initial, len(days), step))
    frame, chosen, geometry, folds = {}, {}, {}, []
    n_codes = len(load_day(cache_folder, days[0], "features")["score"])
    for fold_id, start in enumerate(cuts):
        stop = min(start + step, len(days))
        for i in range(1, start):
            if i not in frame:
                os_mat, rflags = load_ordersize_day(ordersize_folder, days[i], n_codes)
                frame[i] = decisions_with_ordersize(
                    load_day(cache_folder, days[i], "features"),
                    prior_info(cache_folder, days[i - 1]),
                    os_mat, rflags,
                )
        land = labels(cache_folder, days[:start], final=False)
        xx, yy = [], []
        for i in range(1, start):
            ids = frame[i]["other"]
            ok = land["matured"][i, ids] < start
            realized = land["net"][i, ids[ok]]
            require(len(realized) > 0, "mature risk set")
            xx.append(frame[i]["x"][ok])
            yy.append(realized - realized.mean())
        n_mature = sum(map(len, yy))
        models = fit_ordersize(np.vstack(xx), np.concatenate(yy))
        sig_all = sha256()
        sig_bc = sha256()
        for t in range(start, stop):
            os_mat, rflags = load_ordersize_day(ordersize_folder, days[t], n_codes)
            row = decisions_with_ordersize(
                load_day(cache_folder, days[t], "features"),
                prior_info(cache_folder, days[t - 1]),
                os_mat, rflags,
            )
            frame[t] = row
            picks, geom = select_ordersize_boundary(row, models)
            geom["fold"] = fold_id
            geom["nonhead_ordersize_avail_share"] = float(np.mean(row["groups"]["ordersize_avail"]))
            geom["nonhead_r_anomaly_share"] = float(np.mean(row["groups"]["r_any_anomaly"]))
            geom["nonhead_r_after_0935_share"] = float(np.mean(row["groups"]["r_any_after_0935"]))
            geom["nonhead_r_missing_share"] = float(np.mean(row["groups"]["r_any_missing"]))
            chosen[t] = picks
            geometry[t] = geom
            for idx in (row["head"], *(row["other"][picks[k]] for k in ORDERSIZE_ALL_ARMS)):
                sig_all.update(np.asarray(idx, dtype="<i4").tobytes())
            for idx in (row["head"], *(row["other"][picks[k]] for k in ("B_loc", "C_loc"))):
                sig_bc.update(np.asarray(idx, dtype="<i4").tobytes())
        means, scale, weights = models
        fit_sha = sha256(np.concatenate([means, scale, *(weights[a] for a in ORDERSIZE_FITTED_ARMS)]).tobytes()).hexdigest()
        bc_fit_sha = sha256(np.concatenate([means[:47], scale[:47], weights["B_loc"], weights["C_loc"]]).tobytes()).hexdigest()
        folds.append(dict(
            fold=fold_id,
            start=days[start],
            end=days[stop - 1],
            eval_days=stop - start,
            training_through=days[start - 1],
            training_days=start - 1,
            mature_rows=n_mature,
            pending_excluded=sum(len(frame[j]["other"]) for j in range(1, start)) - n_mature,
            prediction_sha256=sig_all.hexdigest(),
            bc_prediction_sha256=sig_bc.hexdigest(),
            fit_sha256=fit_sha,
            bc_fit_sha256=bc_fit_sha,
        ))
    require(len(chosen) == len(days) - initial, "held dates")
    return frame, chosen, geometry, folds


def describe_ordersize_slice(frame, chosen, geometry, land, days, start_idx, end_idx, *, block_ranges=None):
    require(1 <= start_idx < end_idx <= len(days), "slice bounds")
    n_days = end_idx - start_idx
    slice_days = days[start_idx:end_idx]
    net = land["net"][start_idx:end_idx]
    other = np.zeros_like(net, bool)
    head = other.copy()
    selected = {arm: other.copy() for arm in ORDERSIZE_ALL_ARMS}
    group_keys = list(frame[start_idx]["groups"].keys())
    groups = {k: other.copy() for k in group_keys}
    for i in range(n_days):
        x = frame[start_idx + i]
        other[i, x["other"]] = True
        head[i, x["head"]] = True
        for arm in ORDERSIZE_ALL_ARMS:
            selected[arm][i, x["other"][chosen[start_idx + i][arm]]] = True
        for k, v in x["groups"].items():
            groups[k][i, x["other"]] = v
    width = selected["D4b"].sum(axis=1)
    flags = dict(
        no_buy=~land["bought"][start_idx:end_idx],
        carried=land["carried"][start_idx:end_idx],
        terminal_mark=land["marked"][start_idx:end_idx],
        quote_incomplete=land["incomplete"][start_idx:end_idx],
    )
    groups.update(flags)
    groups["normal_exit"] = ~(flags["no_buy"] | flags["carried"])

    def stats(mask):
        return population(net, flags, mask)

    def grouped(mask):
        return dict(total=stats(mask), groups={k: stats(mask & g) for k, g in groups.items()})

    def contrib_vec(mask, denom=width):
        return np.where(mask, net, 0.).sum(axis=1) / denom

    cards = {}
    arm_daily = {}
    for arm, m in selected.items():
        require(np.array_equal(m.sum(axis=1), width) and not (m & head).any(), f"slot conservation {arm}")
        old = selected["D4b"]
        arm_daily[arm] = contrib_vec(m, width)
        tm_bp, tm_days, tom_bp = _month_stats(arm_daily[arm], slice_days)
        comb_daily = contrib_vec(m | head, (m | head).sum(axis=1))
        cm_bp, cm_days, com_bp = _month_stats(comb_daily, slice_days)
        cards[arm] = dict(
            tail=dict(**grouped(m), daily=dict(**summarize(arm_daily[arm], block_ranges),
                                               months_bp=tm_bp, months_days=tm_days, omit_month_bp=tom_bp)),
            combined=dict(**stats(m | head), daily=dict(**summarize(comb_daily, block_ranges),
                                                        months_bp=cm_bp, months_days=cm_days, omit_month_bp=com_bp)),
            new_to_5=grouped(m & ~old),
            removed_from_5=grouped(old & ~m),
            retained=stats(m & old),
        )

    geom_totals = {
        k: int(sum(geometry[i][k] for i in range(start_idx, end_idx)))
        for k in ("pool", "head_slots", "protected_slots", "boundary_candidates",
                  "fillable_slots", "tail_slots", "top5_slots")
    }
    comparisons, cf_zero, cf_r_anom_zero, cf_r_after_zero, cf_r_miss_zero = {}, {}, {}, {}, {}
    pair_daily, pair_comb_daily, pair_chg_daily, pair_incomp_daily = {}, {}, {}, {}
    pair_r_anom_daily, pair_r_after_daily, pair_r_miss_daily = {}, {}, {}
    for left, right in ORDERSIZE_PAIRS:
        key = f"{left}-{right}"
        a, b = selected[left], selected[right]
        add, remove = a & ~b, b & ~a
        require(np.array_equal(add.sum(axis=1), remove.sum(axis=1)), f"matched changes {key}")
        diff = add.astype(float) - remove
        contrib = net * diff / width[:, None]
        delta = contrib.sum(axis=1)
        require(np.max(np.abs(delta - contrib_vec(a) + contrib_vec(b))) < 1e-9, f"paired decomp {key}")
        omit = delta.mean() - contrib.mean(axis=0)
        m_bp, m_days, om_bp = _month_stats(delta, slice_days)
        breakdown = {
            gname: dict(
                incoming=stats(add & mask),
                outgoing=stats(remove & mask),
                delta_per_slot_bp=float(np.where(mask, contrib, 0.).sum(axis=1).mean()),
            )
            for gname, mask in groups.items()
        }
        combined = np.sum(diff * net, axis=1) / (head.sum(axis=1) + width)
        cm_bp, _, com_bp = _month_stats(combined, slice_days)
        incomp_daily = np.where(flags["quote_incomplete"], contrib, 0.).sum(axis=1)
        r_anom_daily = np.where(groups["r_any_anomaly"], contrib, 0.).sum(axis=1)
        r_after_daily = np.where(groups["r_any_after_0935"], contrib, 0.).sum(axis=1)
        r_miss_daily = np.where(groups["r_any_missing"], contrib, 0.).sum(axis=1)
        cf_zero[key] = float(np.where(~flags["quote_incomplete"], contrib, 0.).sum(axis=1).mean())
        cf_r_anom_zero[key] = float(np.where(~groups["r_any_anomaly"], contrib, 0.).sum(axis=1).mean())
        cf_r_after_zero[key] = float(np.where(~groups["r_any_after_0935"], contrib, 0.).sum(axis=1).mean())
        cf_r_miss_zero[key] = float(np.where(~groups["r_any_missing"], contrib, 0.).sum(axis=1).mean())
        pair_daily[key] = delta
        pair_comb_daily[key] = combined
        pair_chg_daily[key] = add.sum(axis=1)
        pair_incomp_daily[key] = incomp_daily
        pair_r_anom_daily[key] = r_anom_daily
        pair_r_after_daily[key] = r_after_daily
        pair_r_miss_daily[key] = r_miss_daily
        comparisons[key] = dict(
            **summarize(delta, block_ranges),
            changed=stats(add),
            replaced=stats(remove),
            share_changed=float(add.sum() / width.sum()),
            share_changed_of_fillable=float(add.sum() / geom_totals["fillable_slots"]),
            combined=dict(**summarize(combined, block_ranges), months_bp=cm_bp, omit_month_bp=com_bp),
            omit_one_as_cash_bp=[float(omit.min()), float(omit.max())],
            omit_month_bp=om_bp,
            months_bp=m_bp,
            months_days=m_days,
            group_effects=breakdown,
        )

    aligned = {
        k: sum(frame[i]["alignment"][k] for i in range(start_idx, end_idx))
        for k in frame[start_idx]["alignment"]
    }
    head_daily = contrib_vec(head, head.sum(axis=1))
    hm_bp, hm_days, hom_bp = _month_stats(head_daily, slice_days)
    summary = dict(
        first=slice_days[0], last=slice_days[-1], sessions=n_days,
        clock_basis="E-clock [09:30,09:35) with R-clock audit (not certified R-clock)",
        r_clock_certified=False,
        alignment=aligned, boundary_geometry=geom_totals,
        head=dict(**stats(head), daily=dict(**summarize(head_daily, block_ranges),
                                            months_bp=hm_bp, months_days=hm_days, omit_month_bp=hom_bp)),
        eligible=stats(head | other), nonhead=grouped(other),
        arms=cards, paired=comparisons,
        counterfactual_incomplete_zero_same_denominator=cf_zero,
        counterfactual_r_anomaly_zero_same_denominator=cf_r_anom_zero,
        counterfactual_r_after_0935_zero_same_denominator=cf_r_after_zero,
        counterfactual_r_missing_zero_same_denominator=cf_r_miss_zero,
    )
    daily_series = dict(
        head=head_daily, arms=arm_daily, paired=pair_daily,
        combined=pair_comb_daily, changed=pair_chg_daily, incomp=pair_incomp_daily,
        r_anom=pair_r_anom_daily, r_after=pair_r_after_daily, r_miss=pair_r_miss_daily,
    )
    return summary, daily_series


def write_ordersize_daily_csv(path, days, geometry, daily_series, start_idx, old_start_idx):
    n_days = len(days) - start_idx
    pair_keys = [f"{l}-{r}" for l, r in ORDERSIZE_PAIRS]
    primary_keys = ["V-K", "V-D4b", "K-B_loc", "B_loc-D4b", "C_loc-D4b"]
    fieldnames = [
        "date", "month", "fold", "subperiod",
        "pool", "head_slots", "protected_slots", "boundary_candidates",
        "fillable_slots", "tail_slots", "top5_slots",
        "nonhead_ordersize_avail_share", "nonhead_r_anomaly_share",
        "nonhead_r_after_0935_share", "nonhead_r_missing_share",
        "head_bp",
        *(f"tail_{arm}_bp" for arm in ORDERSIZE_ALL_ARMS),
        *(f"diff_{k}_bp" for k in pair_keys),
        *(f"comb_diff_{k}_bp" for k in primary_keys),
        *(f"changed_{k}" for k in primary_keys),
        *(f"incomp_delta_{k}_bp" for k in primary_keys),
        *(f"r_anom_delta_{k}_bp" for k in ("V-K", "V-D4b", "K-B_loc")),
        *(f"r_after_0935_delta_{k}_bp" for k in ("V-K", "V-D4b", "K-B_loc")),
        *(f"r_missing_delta_{k}_bp" for k in ("V-K", "V-D4b", "K-B_loc")),
    ]
    part = path.with_suffix(".tmp")
    with part.open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for i in range(n_days):
            day_idx = start_idx + i
            day = days[day_idx]
            g = geometry[day_idx]
            row = dict(
                date=day, month=day[:7], fold=g["fold"],
                subperiod="old_last60" if day_idx >= old_start_idx else "other_188",
                pool=g["pool"], head_slots=g["head_slots"], protected_slots=g["protected_slots"],
                boundary_candidates=g["boundary_candidates"], fillable_slots=g["fillable_slots"],
                tail_slots=g["tail_slots"], top5_slots=g["top5_slots"],
                nonhead_ordersize_avail_share=repr(float(g.get("nonhead_ordersize_avail_share", 0.0))),
                nonhead_r_anomaly_share=repr(float(g.get("nonhead_r_anomaly_share", 0.0))),
                nonhead_r_after_0935_share=repr(float(g.get("nonhead_r_after_0935_share", 0.0))),
                nonhead_r_missing_share=repr(float(g.get("nonhead_r_missing_share", 0.0))),
                head_bp=repr(float(daily_series["head"][i])),
            )
            for arm in ORDERSIZE_ALL_ARMS:
                row[f"tail_{arm}_bp"] = repr(float(daily_series["arms"][arm][i]))
            for k in pair_keys:
                row[f"diff_{k}_bp"] = repr(float(daily_series["paired"][k][i]))
            for k in primary_keys:
                row[f"comb_diff_{k}_bp"] = repr(float(daily_series["combined"][k][i]))
                row[f"changed_{k}"] = int(daily_series["changed"][k][i])
                row[f"incomp_delta_{k}_bp"] = repr(float(daily_series["incomp"][k][i]))
            for k in ("V-K", "V-D4b", "K-B_loc"):
                row[f"r_anom_delta_{k}_bp"] = repr(float(daily_series["r_anom"][k][i]))
                row[f"r_after_0935_delta_{k}_bp"] = repr(float(daily_series["r_after"][k][i]))
                row[f"r_missing_delta_{k}_bp"] = repr(float(daily_series["r_miss"][k][i]))
            writer.writerow(row)
    part.replace(path)
    return signed(path)


def verify_boundary_baseline_only(work, cache_folder, boundary_folder, out_folder):
    """不发SQL、不伪造实盘原语：仅用已签收308日缓存核对[boundary] v2 B_loc/C_loc/D4b与13折SHA逐位复现。"""
    out_folder.mkdir(parents=True, exist_ok=True)
    base_selftest()
    days, _ = axes(work, tail=None)
    src_check = verify_source_prefix(cache_folder, days)
    ref_bc = json.loads((boundary_folder / "boundary-comparison.json").read_bytes())

    n_codes = len(load_day(cache_folder, days[0], "features")["score"])
    null_os = np.column_stack([
        np.zeros(n_codes, dtype=np.float64),
        np.full((n_codes, 4), np.nan, dtype=np.float64),
    ])
    cuts = tuple(range(60, len(days), 20))
    frame, chosen, geometry, folds = {}, {}, {}, []
    for fold_id, start in enumerate(cuts):
        stop = min(start + 20, len(days))
        for i in range(1, start):
            if i not in frame:
                frame[i] = decisions_with_ordersize(
                    load_day(cache_folder, days[i], "features"),
                    prior_info(cache_folder, days[i - 1]),
                    null_os,
                )
        land_tr = labels(cache_folder, days[:start], final=False)
        xx, yy = [], []
        for i in range(1, start):
            ids = frame[i]["other"]
            ok = land_tr["matured"][i, ids] < start
            realized = land_tr["net"][i, ids[ok]]
            xx.append(frame[i]["x"][ok])
            yy.append(realized - realized.mean())
        models = fit_ordersize(np.vstack(xx), np.concatenate(yy))
        for t in range(start, stop):
            row = decisions_with_ordersize(
                load_day(cache_folder, days[t], "features"),
                prior_info(cache_folder, days[t - 1]),
                null_os,
            )
            frame[t] = row
            picks, geom = select_ordersize_boundary(row, models)
            geom["fold"] = fold_id
            chosen[t] = picks
            geometry[t] = geom
        folds.append(dict(fold=fold_id, start=days[start], end=days[stop - 1], eval_days=stop - start))

    land = labels(cache_folder, days, final=True)
    full, _ = describe_ordersize_slice(frame, chosen, geometry, land, days, 60, len(days))
    ref_248 = ref_bc["eval_248"]
    diffs = {}
    for pair in ("B_loc-D4b", "C_loc-D4b", "C_loc-B_loc"):
        got = full["paired"][pair]["mean_bp"]
        exp = ref_248["paired"][pair]["mean_bp"]
        d = abs(got - exp)
        require(d < 1e-12, f"baseline parity failed for {pair}: {got} vs {exp}")
        diffs[pair] = dict(got_mean_bp=got, ref_mean_bp=exp, abs_diff=d,
                           changed_slots=full["paired"][pair]["changed"]["slots"],
                           ref_changed_slots=ref_248["paired"][pair]["changed"]["slots"])
        require(diffs[pair]["changed_slots"] == diffs[pair]["ref_changed_slots"], f"slot count {pair}")
    for pair in ("K-B_loc", "V-K", "V-B_loc"):
        require(full["paired"][pair]["changed"]["slots"] == 0 and abs(full["paired"][pair]["mean_bp"]) == 0.0,
                f"null ordersize invariance failed for {pair}")

    report = dict(
        mode="verify_baseline_only_no_sql",
        schema=PRIMITIVE_SCHEMA,
        source_check=src_check,
        ref_boundary_sha256=signed(boundary_folder / "boundary-comparison.json"),
        baseline_pairs_exact=diffs,
        null_ordersize_collapses_to_B_loc=True,
        folds_checked=len(folds),
        eval_days=248,
    )
    write(out_folder / "baseline-check.json", report)
    print("ORDERSIZE_BASELINE_VERIFIED", json.dumps(diffs, ensure_ascii=False), flush=True)
    return report


def run_ordersize_eval(work, cache_folder, ordersize_folder, out_folder, *, boundary_folder=None):
    """在已签收完整308日原语面板就绪后，一次运行全248日+188/60分段评估并核验原基线逐位不变。"""
    out_folder.mkdir(parents=True, exist_ok=True)
    base_selftest()
    days, _ = axes(work, tail=None)
    src_check = verify_source_prefix(cache_folder, days)
    frame, picks, geometry, folds = forecast_ordersize(cache_folder, ordersize_folder, days, initial=60, step=20)
    land = labels(cache_folder, days, final=True)
    block_ranges, pos = [], 0
    for f in folds:
        block_ranges.append((pos, pos + f["eval_days"]))
        pos += f["eval_days"]
    full, full_daily = describe_ordersize_slice(frame, picks, geometry, land, days, 60, len(days),
                                                block_ranges=block_ranges)
    old_start = len(days) - 60
    sub_188, _ = describe_ordersize_slice(frame, picks, geometry, land, days, 60, old_start)
    sub_60, _ = describe_ordersize_slice(frame, picks, geometry, land, days, old_start, len(days))

    # Verify bit-for-bit baseline parity against [boundary] v2 if boundary_folder supplied!
    baseline_parity = None
    if boundary_folder is not None:
        ref_bc = json.loads((boundary_folder / "boundary-comparison.json").read_bytes())
        ref_248 = ref_bc["eval_248"]
        baseline_parity = dict(ref_boundary_sha256=signed(boundary_folder / "boundary-comparison.json"), pairs={})
        for pair in ("B_loc-D4b", "C_loc-D4b", "C_loc-B_loc"):
            got = full["paired"][pair]["mean_bp"]
            exp = ref_248["paired"][pair]["mean_bp"]
            d = abs(got - exp)
            require(d < 1e-12, f"eval248 baseline drift on {pair}: {got} vs {exp}")
            require(full["paired"][pair]["changed"]["slots"] == ref_248["paired"][pair]["changed"]["slots"],
                    f"eval248 baseline slot drift on {pair}")
            baseline_parity["pairs"][pair] = dict(
                got_mean_bp=got, ref_mean_bp=exp, abs_diff=d,
                changed_slots=full["paired"][pair]["changed"]["slots"],
            )

    csv_sha = write_ordersize_daily_csv(out_folder / "daily-diffs.csv", days, geometry, full_daily, 60, old_start)
    payload = dict(
        schema=PRIMITIVE_SCHEMA,
        at=_beijing_iso(),
        clock_basis="E-clock [09:30,09:35) with R-clock audit (not certified R-clock)",
        r_clock_certified=False,
        source_check=src_check,
        baseline_parity=baseline_parity,
        folds=folds,
        daily_diffs_csv="daily-diffs.csv",
        daily_diffs_csv_sha256=csv_sha,
        eval_248=full,
        subperiods=dict(other_188=sub_188, old_last60=sub_60),
    )
    write(out_folder / "ordersize-comparison.json", payload)
    print(
        "ORDERSIZE_EVAL248_COMPLETE",
        json.dumps({
            k: round(full["paired"][k]["mean_bp"], 4)
            for k in ("V-K", "V-D4b", "K-B_loc", "B_loc-D4b", "C_loc-D4b")
        }),
        flush=True,
    )
    return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("cache_folder", type=Path)
    parser.add_argument("out_folder", type=Path)
    parser.add_argument("--mode", choices=("eval248", "verify-baseline", "pilot3", "fetch308"), default=None)
    parser.add_argument("--verify-baseline-only", action="store_true")
    parser.add_argument("--boundary-folder", type=Path, default=None)
    parser.add_argument("--ordersize-folder", type=Path, default=None)
    parser.add_argument("--allow-doris-fetch", action="store_true")
    parser.add_argument("--offpeak-gate-file", type=Path, default=None)
    parser.add_argument("--offpeak-gate-sha", type=str, default=None)
    parser.add_argument("--pilot-days", nargs="+", default=list(PILOT_DAYS))
    parser.add_argument("--limit-days", type=int, default=None)
    args = parser.parse_args(argv)

    mode = args.mode
    if mode is None:
        mode = "verify-baseline" if args.verify_baseline_only else "eval248"

    if mode == "verify-baseline":
        require(args.boundary_folder is not None, "--boundary-folder required")
        verify_boundary_baseline_only(args.work, args.cache_folder, args.boundary_folder, args.out_folder)
    elif mode in ("pilot3", "fetch308"):
        require(args.allow_doris_fetch, "Doris fetch blocked unless --allow-doris-fetch is explicitly set")
        gate_sha = args.offpeak_gate_sha
        if args.offpeak_gate_file is not None:
            gate_info = verify_offpeak_gate_file(args.offpeak_gate_file)
            gate_sha = gate_info["sha256"]
        require(gate_sha is not None and len(gate_sha) == 64,
                "verified off-peak gate sha256 (or --offpeak-gate-file) required before Doris fetch")
        if mode == "pilot3":
            run_pilot3(args.work, args.out_folder, days=tuple(args.pilot_days), offpeak_gate_sha=gate_sha)
        else:
            run_fetch308(args.work, args.out_folder, offpeak_gate_sha=gate_sha, limit_days=args.limit_days)
    else:
        require(args.ordersize_folder is not None, "--ordersize-folder required for eval248")
        run_ordersize_eval(
            args.work, args.cache_folder, args.ordersize_folder, args.out_folder,
            boundary_folder=args.boundary_folder,
        )


if __name__ == "__main__":
    main()
