"""深市连续竞价[09:30,09:35)主动委托金额-笔数新原语聚合、4%-6%边界对照评估与离线基线核验。

严格遵守项目存储边界：Doris 原始逐笔仅驻内存流式消费，仅落不可逆股票日聚合原语面板；
默认禁止发起任何 SQL，仅在显式授权错峰并传入 --allow-doris-fetch 时使用 QueryPlan.for_research。
"""
import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import pandas as pd

from dev_window_boundary import (
    LOCAL_ARMS as BOUNDARY_LOCAL_ARMS,
    boundary_cuts,
    verify_source_prefix,
)
from dev_window_inputs import PINS, RECEIPT_SCHEMA, axes, require, signed, write
from dev_window_value import (
    ARM_COLS as BASE_ARM_COLS,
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
PRIMITIVE_SCHEMA = "szse-ordersize-v3"


def _normalize_beijing_naive(series):
    parsed = series if pd.api.types.is_datetime64_any_dtype(series.dtype) else pd.to_datetime(series)
    if isinstance(parsed.dtype, pd.DatetimeTZDtype):
        return parsed.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    return parsed


def aggregate_szse_active_orders(trade_df, *, day, code, order_df=None):
    """按(交易日,证券,频道,主动方原委托号)汇总深市[09:30,09:35)连续竞价已成交腿。

    严格区分交易所单笔原始委托号与不可观测的真实机构母单，严禁把逐笔成交行数当作主动订单数。
    返回单股单日不可逆聚合标量字典及完整审计计数。
    """
    t_start = pd.Timestamp(f"{day} 09:30:00")
    t_end = pd.Timestamp(f"{day} 09:35:00")
    day_start = pd.Timestamp(f"{day} 00:00:00")
    day_end = day_start + pd.Timedelta(days=1)

    audit = dict(
        day=day,
        code=str(code),
        entity_unit="exchange_active_orig_order_id (date, code, channel_no, active_id)",
        institutional_meta_order=False,
        raw_tick_count_used_as_M=False,
        input_rows=int(len(trade_df)),
        excluded_pre_0930=0,
        excluded_post_0935=0,
        rejected_cancel_or_invalid=0,
        duplicate_trade_seq=0,
        id_conflicts=0,
        direction_conflicts=0,
        order_seq_mismatches=0,
        order_side_mismatches=0,
        valid_trade_legs=0,
        total_trade_val=0.0,
        order_sum_val=0.0,
        value_conservation_error=0.0,
        r_present=0,
        r_missing=0,
        r_before_e=0,
        r_after_0935=0,
        M=0,
        avail=0.0,
        log1p_M=np.nan,
        Icnt=np.nan,
        Ival=np.nan,
        D=np.nan,
        S=np.nan,
    )
    if trade_df is None or len(trade_df) == 0:
        return audit

    df = trade_df.copy()
    required_cols = ("seq", "channel_no", "code", "qty", "price", "data_time", "bid_id", "ask_id")
    require(all(c in df.columns for c in required_cols), f"missing trade columns for {day}/{code}")

    codes_clean = df["code"].astype(str).str.split(".").str[0].str.zfill(6)
    target_code = str(code).split(".")[0].zfill(6)
    require((codes_clean == target_code).all(), f"cross-code contamination in {day}/{code}")

    ts = _normalize_beijing_naive(df["data_time"])
    require(((ts >= day_start) & (ts < day_end)).all(), f"cross-day trade timestamp in {day}/{code}")

    pre_mask = ts < t_start
    post_mask = ts >= t_end
    audit["excluded_pre_0930"] = int(pre_mask.sum())
    audit["excluded_post_0935"] = int(post_mask.sum())
    in_win = (~pre_mask) & (~post_mask)
    df = df.loc[in_win].copy()
    ts = ts.loc[in_win]
    if len(df) == 0:
        return audit

    # Reject any cancel record or invalid trade leg (never count cancels or non-positive legs).
    bad = np.zeros(len(df), dtype=bool)
    if "evtype" in df.columns:
        bad |= df["evtype"].astype(str).str.lower().ne("trade").to_numpy()
    if "exec_type" in df.columns:
        et = df["exec_type"].astype(str).str.upper().str.strip()
        bad |= et.isin({"C", "4", "CANCEL"}).to_numpy()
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
    bad |= (~np.isfinite(seq)) | (seq != np.floor(seq))
    audit["rejected_cancel_or_invalid"] = int(bad.sum())

    good = ~bad
    if not good.any():
        return audit

    df_g = df.loc[good].reset_index(drop=True)
    ts_g = ts.loc[good].reset_index(drop=True)
    price = price[good]
    qty = qty[good]
    bid_i = bid_id[good].astype(np.int64)
    ask_i = ask_id[good].astype(np.int64)
    chan_i = chan[good].astype(np.int64)
    seq_i = seq[good].astype(np.int64)

    # Strict duplicate (channel_no, seq) check: fail closed on duplicate trade sequence keys.
    key_pairs = list(zip(chan_i.tolist(), seq_i.tolist()))
    if len(set(key_pairs)) != len(key_pairs):
        audit["duplicate_trade_seq"] = len(key_pairs) - len(set(key_pairs))
        return audit

    # Audit received_time if present (never replace missing R with E).
    if "received_time" in df_g.columns:
        rts = _normalize_beijing_naive(df_g["received_time"])
        r_ok = rts.notna()
        audit["r_present"] = int(r_ok.sum())
        audit["r_missing"] = int((~r_ok).sum())
        if r_ok.any():
            audit["r_before_e"] = int((rts[r_ok] < ts_g[r_ok]).sum())
            audit["r_after_0935"] = int((rts[r_ok] >= t_end).sum())
    else:
        audit["r_missing"] = int(len(df_g))

    # ID conflict: bid_id == ask_id cannot define active aggressor.
    eq_mask = bid_i == ask_i
    audit["id_conflicts"] = int(eq_mask.sum())
    if eq_mask.any():
        keep = ~eq_mask
        if not keep.any():
            return audit
        price, qty = price[keep], qty[keep]
        bid_i, ask_i, chan_i = bid_i[keep], ask_i[keep], chan_i[keep]

    # Active order ID and direction in SZSE continuous auction:
    # larger channel-scoped original order ID is the incoming aggressor.
    is_buy = bid_i > ask_i
    active_id = np.where(is_buy, bid_i, ask_i)
    direction = np.where(is_buy, 1.0, -1.0)

    # Optional cross-check against l2.order table (for pilot verification).
    if order_df is not None and len(order_df) > 0:
        od = order_df
        o_key_seq = {}
        o_key_side = {}
        for c_val, oid_val, s_val, side_val in zip(
            od["channel_no"].astype(np.int64),
            od["order_id"].astype(np.int64),
            od["seq"].astype(np.int64),
            od["side"].astype(str).str.upper(),
        ):
            o_key_seq[(int(c_val), int(oid_val))] = int(s_val)
            o_key_side[(int(c_val), int(oid_val))] = str(side_val)
        seq_mis = 0
        side_mis = 0
        for c_v, b_v, a_v, act_v, d_v in zip(chan_i, bid_i, ask_i, active_id, direction):
            kb, ka = (int(c_v), int(b_v)), (int(c_v), int(a_v))
            if kb in o_key_seq and ka in o_key_seq:
                if (o_key_seq[kb] > o_key_seq[ka]) != (d_v > 0):
                    seq_mis += 1
            kact = (int(c_v), int(act_v))
            if kact in o_key_side:
                expected_side = "B" if d_v > 0 else "S"
                if o_key_side[kact] != expected_side:
                    side_mis += 1
        audit["order_seq_mismatches"] = int(seq_mis)
        audit["order_side_mismatches"] = int(side_mis)
        if seq_mis > 0 or side_mis > 0:
            return audit

    leg_vals = price * qty
    total_trade_val = float(np.sum(leg_vals))
    audit["valid_trade_legs"] = int(len(leg_vals))
    audit["total_trade_val"] = total_trade_val

    # Group strictly by (channel_no, active_orig_order_id).
    order_vals = {}
    order_dirs = {}
    order_legs = {}
    dir_conflicts = 0
    for c_v, act_v, d_v, val_v in zip(chan_i.tolist(), active_id.tolist(), direction.tolist(), leg_vals.tolist()):
        key = (c_v, act_v)
        if key in order_dirs:
            if order_dirs[key] != d_v:
                dir_conflicts += 1
            order_vals[key] += val_v
            order_legs[key] += 1
        else:
            order_dirs[key] = d_v
            order_vals[key] = val_v
            order_legs[key] = 1

    audit["direction_conflicts"] = int(dir_conflicts)
    if dir_conflicts > 0:
        return audit

    vals_arr = np.fromiter(order_vals.values(), dtype=np.float64, count=len(order_vals))
    dirs_arr = np.fromiter(order_dirs.values(), dtype=np.float64, count=len(order_dirs))
    legs_sum = sum(order_legs.values())
    order_sum_val = float(np.sum(vals_arr))
    cons_err = abs(order_sum_val - total_trade_val)
    require(legs_sum == len(leg_vals), "trade leg count conservation failed")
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


def build_doris_query_plan(day, codes, *, with_order_crosscheck=False):
    """构造合规的 QueryPlan.for_research 单日取数规格（不自动执行 SQL）。"""
    from snapshot.io import DataTimeInterval
    from snapshot.query_plan import QueryPlan

    tables = ("trade", "order") if with_order_crosscheck else ("trade",)
    cols = {
        "trade": ("seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "bid_id", "ask_id"),
    }
    intervals = {
        "trade": (DataTimeInterval(f"{day} 09:30:00", f"{day} 09:35:00"),),
    }
    if with_order_crosscheck:
        cols["order"] = ("seq", "channel_no", "code", "side", "order_id", "data_time")
        intervals["order"] = (DataTimeInterval(f"{day} 09:15:00", f"{day} 09:35:00"),)
    return QueryPlan.for_research(
        day,
        list(codes),
        tables=tables,
        columns_by_table=cols,
        data_time_intervals_by_table=intervals,
    )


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
    """读取单日签收不可逆原语面板（形状 n_codes × 5: avail, log1p_M, Icnt, D, S）。"""
    path = ordersize_folder / "days" / f"{day}.ordersize.npz"
    rec_path = ordersize_folder / "days" / f"{day}.ordersize.receipt.json"
    rec = json.loads(rec_path.read_bytes())
    require(rec.get("schema") == PRIMITIVE_SCHEMA and rec["day"] == day and signed(path) == rec["sha256"],
            f"signed ordersize day {day}")
    with np.load(path, allow_pickle=False) as d:
        mat = np.column_stack([d[k] for k in ORDERSIZE_FEATURE_NAMES]).astype(np.float64)
    require(mat.shape == (n_codes, 5) and not np.isinf(mat).any(), f"ordersize shape {day}")
    return mat


def decisions_with_ordersize(x_day, prior, os_mat):
    row = decisions(x_day, prior)
    other = row["other"]
    os_other = os_mat[other]
    x52 = np.column_stack([row["x"], os_other])
    require(x52.shape == (len(other), 52) and not np.isinf(x52).any(), "52-col feature design")
    row["x"] = x52
    row["groups"]["ordersize_avail"] = os_other[:, 0] == 1.0
    row["groups"]["ordersize_missing"] = os_other[:, 0] != 1.0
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
                os_mat = load_ordersize_day(ordersize_folder, days[i], n_codes)
                frame[i] = decisions_with_ordersize(
                    load_day(cache_folder, days[i], "features"),
                    prior_info(cache_folder, days[i - 1]),
                    os_mat,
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
            os_mat = load_ordersize_day(ordersize_folder, days[t], n_codes)
            row = decisions_with_ordersize(
                load_day(cache_folder, days[t], "features"),
                prior_info(cache_folder, days[t - 1]),
                os_mat,
            )
            frame[t] = row
            picks, geom = select_ordersize_boundary(row, models)
            geom["fold"] = fold_id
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
    comparisons, cf_zero = {}, {}
    pair_daily, pair_comb_daily, pair_chg_daily, pair_incomp_daily = {}, {}, {}, {}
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
        cf_delta = np.where(~flags["quote_incomplete"], contrib, 0.).sum(axis=1)
        cf_zero[key] = float(cf_delta.mean())
        pair_daily[key] = delta
        pair_comb_daily[key] = combined
        pair_chg_daily[key] = add.sum(axis=1)
        pair_incomp_daily[key] = incomp_daily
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
        alignment=aligned, boundary_geometry=geom_totals,
        head=dict(**stats(head), daily=dict(**summarize(head_daily, block_ranges),
                                            months_bp=hm_bp, months_days=hm_days, omit_month_bp=hom_bp)),
        eligible=stats(head | other), nonhead=grouped(other),
        arms=cards, paired=comparisons,
        counterfactual_incomplete_zero_same_denominator=cf_zero,
    )
    daily_series = dict(
        head=head_daily, arms=arm_daily, paired=pair_daily,
        combined=pair_comb_daily, changed=pair_chg_daily, incomp=pair_incomp_daily,
    )
    return summary, daily_series


def write_ordersize_daily_csv(path, days, geometry, daily_series, start_idx, old_start_idx):
    n_days = len(days) - start_idx
    pair_keys = [f"{l}-{r}" for l, r in ORDERSIZE_PAIRS]
    primary_keys = ["V-K", "V-D4b", "K-B_loc", "B_loc-D4b", "C_loc-D4b"]
    fieldnames = [
        "date", "month", "fold", "subperiod",
        "pool", "head_slots", "protected_slots", "boundary_candidates",
        "fillable_slots", "tail_slots", "top5_slots", "head_bp",
        *(f"tail_{arm}_bp" for arm in ORDERSIZE_ALL_ARMS),
        *(f"diff_{k}_bp" for k in pair_keys),
        *(f"comb_diff_{k}_bp" for k in primary_keys),
        *(f"changed_{k}" for k in primary_keys),
        *(f"incomp_delta_{k}_bp" for k in primary_keys),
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

    # Construct all-missing ordersize placeholder strictly for verifying that B_loc and C_loc
    # (which ignore cols 47..51) reproduce boundary-comparison.json bit-for-bit!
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
    # Also verify K == B_loc and V == B_loc identically when ordersize panel is all-missing (avail=0)
    for pair in ("K-B_loc", "V-K", "V-B_loc"):
        require(full["paired"][pair]["changed"]["slots"] == 0 and abs(full["paired"][pair]["mean_bp"]) == 0.0,
                f"null ordersize invariance failed for {pair}")

    report = dict(
        mode="verify_baseline_only_no_sql",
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


def run_ordersize_eval(work, cache_folder, ordersize_folder, out_folder):
    """在已签收完整308日原语面板就绪后，一次运行全248日+188/60分段评估并输出无证券日表。"""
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
    csv_sha = write_ordersize_daily_csv(out_folder / "daily-diffs.csv", days, geometry, full_daily, 60, old_start)
    payload = dict(
        schema=PRIMITIVE_SCHEMA,
        source_check=src_check,
        folds=folds,
        daily_diffs_csv="daily-diffs.csv",
        daily_diffs_csv_sha256=csv_sha,
        eval_248=full,
        subperiods=dict(other_188=sub_188, old_last60=sub_60),
    )
    write(out_folder / "ordersize-comparison.json", payload)
    return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("cache_folder", type=Path)
    parser.add_argument("out_folder", type=Path)
    parser.add_argument("--verify-baseline-only", action="store_true")
    parser.add_argument("--boundary-folder", type=Path, default=None)
    parser.add_argument("--ordersize-folder", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.verify_baseline_only:
        require(args.boundary_folder is not None, "--boundary-folder required")
        verify_boundary_baseline_only(args.work, args.cache_folder, args.boundary_folder, args.out_folder)
    else:
        require(args.ordersize_folder is not None, "--ordersize-folder required for full eval")
        run_ordersize_eval(args.work, args.cache_folder, args.ordersize_folder, args.out_folder)


if __name__ == "__main__":
    main()
