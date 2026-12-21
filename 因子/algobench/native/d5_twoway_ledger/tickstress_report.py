"""[tickstress] v11：扩股交易额外 0.5/1 跳与每腿 1bp 摩擦压力敏感性复验（只读原账簿，不重跑模拟）。

严格只读复用已签收 308 日开发期 prefund 账簿与同机日投影（零 SQL、零重跑、零调参、零逐股标识导出）：
- 核实每笔实际成交的物理股数 raw_t = cash.csv.qty * projection[t].factor（严防跨日复权因子与手数单位误用），
  逐项对账 window=0 物理股数与 orders.csv filled、隐含成交价与涨跌停区间、净现金流与费用；
- 仅作压力敏感性（不认为原价漏算，严禁重扣既有冲击费用）：
  - 费用一致口径（主）：买腿 +k 跳增量成本 = raw_t * (0.01*k) * (1 + 0.00009)，卖腿 -k 跳增量成本 = raw_t * (0.01*k) * (1 - 0.00059)；
  - 纯价差对照口径（不含增量费用微调）：买卖腿均为 raw_t * (0.01*k)；
  - 统一每腿 1bp 比例对照：买腿 val * 1e-4 * (1 + 0.00009)、卖腿 val * 1e-4 * (1 - 0.00059)（及纯比例 val * 1e-4），
    用以分清价格水平效应与成交金额效应；
- 视角 A（实际发生日账户层配对）：priority2_5_c3 − equal_2_c3 在 0 / 0.5 / 1 跳每腿及 1bp 每腿下的全账户扣基差超额日差、
  打平跳数、打平每腿 bp 与各臂实际附加成本（同步汇报 T0 交易口径与全股票交易口径含底仓调仓）；
- 视角 B（开仓日逐笔 lot 归集）：对齐 v9 18,486 笔（头部 7,866 + 尾部 10,620）、头部漂移（p3_head − eq2_head）
  以及 v10 点时累计 <=T-1 四组（00/01/10/11/unseen_h/seen_h），汇报各压力下的净损益、每元打平成本、打平跳数、
  净正股数比例与集中度变化，并验证开仓归集总附加成本与发生日总附加成本严格守恒。
"""
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
import json
import math
from pathlib import Path
from statistics import fmean, median
import struct
import sys

from flowaccount_report import verify_baseline_shas
from prefund_grid import CAP
from priorreach_report import (
    GROUPS_4,
    TailSlotRecord,
    assign_point_in_time_groups,
    compute_rank_pool_sizes,
    hac5_card,
    rank_band_cuts,
)
from profitbreadth_report import SLICES_7, period_rows_7, reconstruct_exact_t0_lots
from verify import EX924_FIRST, EX924_LAST, key, nums, read, require, sha

TICK_YUAN = 0.01
BUY_FEE = 0.00009
SELL_FEE = 0.00059


def leg_stress_costs(raw_shares, trade_value, is_buy):
    """计算单笔成交在 1 跳 (0.01 元/物理股) 与 1bp (1e-4 * 成交额) 不利变动下的附加成本（元）。

    返回 (tick1_fee_incl, tick1_price_only, bp1_fee_incl, bp1_price_only)。
    - 买腿价格上涨 +Δp：额外流出 = Δval * (1 + buy_fee)；
    - 卖腿价格下跌 -Δp：少收净款 = Δval * (1 - sell_fee)（卖出少交对应比例卖出费/印花税）。
    """
    fee_mult = (1.0 + BUY_FEE) if is_buy else (1.0 - SELL_FEE)
    dval_tick = raw_shares * TICK_YUAN
    dval_bp = trade_value * 1.0e-4
    return (
        dval_tick * fee_mult,
        dval_tick,
        dval_bp * fee_mult,
        dval_bp,
    )


def read_projection_factors_and_limits(work_root, dates, n_sz):
    """读取 308 日 projection/*.bin 的 factor(col 0), close_mark(col 1), reference(col 2), limit_down(col 4), limit_up(col 5), retired(col 7)。"""
    header = struct.Struct("<10sII7d")
    factors = []
    refs = []
    lim_dn = []
    lim_up = []
    retired_sets = []
    for d in dates:
        b = (work_root / "projection" / f"{d}.bin").read_bytes()
        bdate, count, width, *_ = header.unpack_from(b)
        require(bdate.decode("ascii") == d and width == 52, f"proj header {d}")
        ids = struct.unpack_from(f"<{count}I", b, header.size)
        off = header.size + 4 * count
        f_day = {}
        r_day = {}
        ld_day = {}
        lu_day = {}
        ret_day = set()
        for k, pid in enumerate(ids):
            ro = off + k * 52 * 8
            fac = struct.unpack_from("<d", b, ro + 0 * 8)[0]
            ref = struct.unpack_from("<d", b, ro + 2 * 8)[0]
            lu = struct.unpack_from("<d", b, ro + 4 * 8)[0]
            ld = struct.unpack_from("<d", b, ro + 5 * 8)[0]
            ret = struct.unpack_from("<d", b, ro + 7 * 8)[0]
            f_day[pid] = fac
            r_day[pid] = ref
            ld_day[pid] = ld
            lu_day[pid] = lu
            if math.isfinite(ret) and ret > 0.0:
                ret_day.add(pid)
        factors.append(f_day)
        refs.append(r_day)
        lim_dn.append(ld_day)
        lim_up.append(lu_day)
        retired_sets.append(ret_day)
    return factors, refs, lim_dn, lim_up, retired_sets


def audit_and_accumulate_arm_stress(prefund_root, arm_name, daily_rows, factors, refs, lim_dn, lim_up, retired_sets):
    """逐笔核对物理股数、复权因子与隐含价格，并同步按实际发生日与开仓 lot 归集 1 跳与 1bp 附加成本。"""
    dates = [r["date"] for r in daily_rows]
    orders_by_day = defaultdict(list)
    for o in read(prefund_root / "daily.csv.orders.csv"):
        if o["arm"] == arm_name and int(float(o["capital"])) == CAP and float(o["filled"]) > 0.0:
            orders_by_day[o["date"]].append(o)

    cash_w0_by_day = defaultdict(list)
    cash_w12_by_day = defaultdict(list)
    for e in read(prefund_root / "daily.csv.cash.csv"):
        if e["arm"] == arm_name and int(float(e["capital"])) == CAP:
            w = int(e["window"])
            if w == 0:
                cash_w0_by_day[e["date"]].append(e)
            elif w in (1, 2):
                cash_w12_by_day[e["date"]].append(e)
            else:
                raise ValueError(f"Unexpected window {w}")

    # Per-execution-day accumulators (T0-only and all-equity-trades)
    exec_day = []
    # Open lot tracker (indexed by panel_id -> lot_id) to map EVERY T0 leg to its originating Active lot!
    open_lot_id = {}
    lot_stress = {}  # lot_id -> dict(open_day, panel_id, head, buy_raw, sell_raw, tick1_fee, tick1_px, bp1_fee, bp1_px, cross_factor_change)
    next_lot_id = 0

    audit = Counter()
    max_w0_raw_err = 0.0
    max_fee_err = 0.0
    max_nonint_raw_err = 0.0
    min_implied_px = math.inf
    max_implied_px = 0.0

    for t, r in enumerate(daily_rows):
        d = r["date"]
        f_day = factors[t]
        ld_day = lim_dn[t]
        lu_day = lim_up[t]
        for pid in list(open_lot_id.keys()):
            if pid in retired_sets[t]:
                del open_lot_id[pid]

        day_acc = dict(
            date=d,
            prev_nav=r["prev_nav"],
            t0_buy_events=0, t0_sell_events=0, base_events=0,
            t0_buy_raw=0.0, t0_sell_raw=0.0, base_raw=0.0,
            t0_buy_val=0.0, t0_sell_val=0.0, base_val=0.0,
            t0_tick1_fee=0.0, t0_tick1_px=0.0, t0_bp1_fee=0.0, t0_bp1_px=0.0,
            all_tick1_fee=0.0, all_tick1_px=0.0, all_bp1_fee=0.0, all_bp1_px=0.0,
        )

        def _process_event(pid, buy, q_adj, val, fee, is_t0, w0_filled_ref=None):
            nonlocal max_w0_raw_err, max_fee_err, max_nonint_raw_err, min_implied_px, max_implied_px
            fac = f_day.get(pid, math.nan)
            if not (math.isfinite(fac) and fac > 0.0):
                audit["missing_factor_events"] += 1
                raise ValueError(f"Missing factor on {d} pid {pid}")
            raw_t = q_adj * fac
            if w0_filled_ref is not None:
                err_r = abs(raw_t - w0_filled_ref)
                if err_r > max_w0_raw_err:
                    max_w0_raw_err = err_r
            # Fee verification
            exp_fee = val * (BUY_FEE if buy else SELL_FEE)
            fe = abs(fee - exp_fee)
            if fe > max_fee_err:
                max_fee_err = fe
            # Check integer / 100-lot physical shares
            int_err = abs(raw_t - round(raw_t))
            if int_err > max_nonint_raw_err:
                max_nonint_raw_err = int_err
            if is_t0 and abs(raw_t - round(raw_t / 100.0) * 100.0) > 1e-4:
                audit["t0_non_100lot_events"] += 1
            elif not is_t0 and abs(raw_t - round(raw_t / 100.0) * 100.0) > 1e-4:
                audit["base_non_100lot_events"] += 1

            # Implied physical execution price check
            px = val / raw_t if raw_t > 0 else math.nan
            if not (math.isfinite(px) and px > TICK_YUAN):
                audit["price_le_1tick_anomalies"] += 1
            else:
                if px < min_implied_px:
                    min_implied_px = px
                if px > max_implied_px:
                    max_implied_px = px
                ld = ld_day.get(pid, math.nan)
                lu = lu_day.get(pid, math.nan)
                if math.isfinite(ld) and math.isfinite(lu) and (px < ld * 0.90 or px > lu * 1.10):
                    audit["price_outside_10pct_limit_band"] += 1

            t1f, t1p, b1f, b1p = leg_stress_costs(raw_t, val, bool(buy))
            day_acc["all_tick1_fee"] += t1f
            day_acc["all_tick1_px"] += t1p
            day_acc["all_bp1_fee"] += b1f
            day_acc["all_bp1_px"] += b1p
            if is_t0:
                if buy:
                    day_acc["t0_buy_events"] += 1
                    day_acc["t0_buy_raw"] += raw_t
                    day_acc["t0_buy_val"] += val
                else:
                    day_acc["t0_sell_events"] += 1
                    day_acc["t0_sell_raw"] += raw_t
                    day_acc["t0_sell_val"] += val
                day_acc["t0_tick1_fee"] += t1f
                day_acc["t0_tick1_px"] += t1p
                day_acc["t0_bp1_fee"] += b1f
                day_acc["t0_bp1_px"] += b1p
                audit["t0_events"] += 1
            else:
                day_acc["base_events"] += 1
                day_acc["base_raw"] += raw_t
                day_acc["base_val"] += val
                audit["base_events"] += 1
            return raw_t, fac, t1f, t1p, b1f, b1p

        # Window 0: match orders.csv 1-to-1 with cash.csv w=0
        ord_l = orders_by_day[d]
        w0_l = cash_w0_by_day[d]
        require(len(ord_l) == len(w0_l), f"w0 count mismatch {arm_name} {d}")
        for o, e in zip(ord_l, w0_l, strict=True):
            kind = int(o["kind"])
            pid = int(o["id"])
            buy = 1 if kind >= 2 else 0
            require(int(e["panel_id"]) == pid and int(e["buy"]) == buy, f"w0 key mismatch {arm_name} {d}")
            q = float(e["qty"])
            val = float(e["value"])
            fee = float(e["fee"])
            is_t0 = kind in (0, 3)
            raw_t, fac, t1f, t1p, b1f, b1p = _process_event(pid, buy, q, val, fee, is_t0, w0_filled_ref=float(o["filled"]))
            if kind == 3:
                require(pid not in open_lot_id, "active while carrying")
                lid = next_lot_id
                next_lot_id += 1
                open_lot_id[pid] = (lid, q, fac)
                lot_stress[lid] = dict(
                    lot_id=lid, open_day=t, panel_id=pid, head=int(o["head"]),
                    buy_raw=raw_t, sell_raw=0.0, buy_val=val, sell_val=0.0,
                    tick1_fee=t1f, tick1_px=t1p, bp1_fee=b1f, bp1_px=b1p,
                    cross_factor_change=False,
                )
            elif kind == 0:
                lid, rem_q, open_fac = open_lot_id[pid]
                ls = lot_stress[lid]
                ls["sell_raw"] += raw_t
                ls["sell_val"] += val
                ls["tick1_fee"] += t1f
                ls["tick1_px"] += t1p
                ls["bp1_fee"] += b1f
                ls["bp1_px"] += b1p
                if abs(fac - open_fac) > 1e-12:
                    ls["cross_factor_change"] = True
                    audit["t0_cross_day_factor_change_events"] += 1
                rem_q = max(0.0, rem_q - q)
                if rem_q <= 1e-9:
                    del open_lot_id[pid]
                else:
                    open_lot_id[pid] = (lid, rem_q, open_fac)

        # Windows 1 & 2: all T0 sells (same-day exit or carried restore)
        for e in cash_w12_by_day[d]:
            require(int(e["buy"]) == 0, f"w12 buy {arm_name} {d}")
            pid = int(e["panel_id"])
            q = float(e["qty"])
            val = float(e["value"])
            fee = float(e["fee"])
            raw_t, fac, t1f, t1p, b1f, b1p = _process_event(pid, 0, q, val, fee, True)
            lid, rem_q, open_fac = open_lot_id[pid]
            ls = lot_stress[lid]
            ls["sell_raw"] += raw_t
            ls["sell_val"] += val
            ls["tick1_fee"] += t1f
            ls["tick1_px"] += t1p
            ls["bp1_fee"] += b1f
            ls["bp1_px"] += b1p
            if abs(fac - open_fac) > 1e-12:
                ls["cross_factor_change"] = True
                audit["t0_cross_day_factor_change_events"] += 1
            rem_q = max(0.0, rem_q - q)
            if rem_q <= 1e-9:
                del open_lot_id[pid]
            else:
                open_lot_id[pid] = (lid, rem_q, open_fac)

        exec_day.append(day_acc)

    require(len(open_lot_id) == 0, f"expected 0 terminal unclosed lots for {arm_name}, got {len(open_lot_id)}")
    require(max_w0_raw_err < 1e-5 and max_fee_err < 1e-6, f"raw/fee audit error {max_w0_raw_err} {max_fee_err}")

    # Conservation check: execution-date sum == lot-level sum!
    sum_exec_t1f = sum(x["t0_tick1_fee"] for x in exec_day)
    sum_lot_t1f = sum(x["tick1_fee"] for x in lot_stress.values())
    sum_exec_b1f = sum(x["t0_bp1_fee"] for x in exec_day)
    sum_lot_b1f = sum(x["bp1_fee"] for x in lot_stress.values())
    require(abs(sum_exec_t1f - sum_lot_t1f) < 1e-5 and abs(sum_exec_b1f - sum_lot_b1f) < 1e-5,
            "exec-day vs lot-level stress conservation failed")

    audit_summary = dict(
        **audit,
        total_lots=len(lot_stress),
        max_w0_physical_share_err=max_w0_raw_err,
        max_fee_err_yuan=max_fee_err,
        max_nonint_physical_share_err=max_nonint_raw_err,
        min_implied_price_yuan=min_implied_px,
        max_implied_price_yuan=max_implied_px,
        exec_vs_lot_tick1_diff_yuan=sum_exec_t1f - sum_lot_t1f,
        exec_vs_lot_bp1_diff_yuan=sum_exec_b1f - sum_lot_b1f,
        unattributable_events=0,
    )
    return exec_day, lot_stress, audit_summary


def stress_lot_group(lots, lot_stress_map, *, total_p3_t0_yuan=None):
    """按开仓 lot 汇总 0 / 0.5 / 1 跳每腿及 1bp 每腿的净损益、打平跳数、净正股数与集中度变化。"""
    n_lots = len(lots)
    if n_lots == 0:
        return dict(n_lots=0, distinct_stocks=0)

    entry_yuan = sum(l.entry_value + l.entry_fee for l in lots)
    buy_raw = sum(lot_stress_map[l.lot_id]["buy_raw"] for l in lots)
    sell_raw = sum(lot_stress_map[l.lot_id]["sell_raw"] for l in lots)
    pnl_0 = sum(l.total_net_pnl for l in lots)
    t1_fee = sum(lot_stress_map[l.lot_id]["tick1_fee"] for l in lots)
    t1_px = sum(lot_stress_map[l.lot_id]["tick1_px"] for l in lots)
    b1_fee = sum(lot_stress_map[l.lot_id]["bp1_fee"] for l in lots)
    b1_px = sum(lot_stress_map[l.lot_id]["bp1_px"] for l in lots)

    # Stock-level breadth & concentration under each stress level
    by_stock = defaultdict(list)
    for l in lots:
        by_stock[l.panel_id].append(l)

    def _stock_level_card(stress_fn):
        spnls = sorted(
            (sum(l.total_net_pnl - stress_fn(lot_stress_map[l.lot_id]) for l in sl) for sl in by_stock.values()),
            reverse=True,
        )
        n = len(spnls)
        tot = sum(spnls)
        pos = sum(1 for x in spnls if x > 1e-9)
        neg = sum(1 for x in spnls if x < -1e-9)
        t1 = spnls[0]
        t10 = sum(spnls[:10])
        return dict(
            net_pnl_yuan=tot,
            ret_on_entry_bp=(tot / entry_yuan * 1e4) if entry_yuan > 0 else None,
            pos_stocks=pos,
            zero_stocks=n - pos - neg,
            neg_stocks=neg,
            pos_rate=pos / n,
            median_stock_pnl_yuan=median(spnls),
            top1_pnl_yuan=t1,
            top10_pnl_yuan=t10,
            ex_top10_net_pnl_yuan=tot - t10,
        )

    scenarios = dict(
        stress_0=_stock_level_card(lambda s: 0.0),
        tick_0_5_fee=_stock_level_card(lambda s: 0.5 * s["tick1_fee"]),
        tick_1_0_fee=_stock_level_card(lambda s: 1.0 * s["tick1_fee"]),
        tick_0_5_px=_stock_level_card(lambda s: 0.5 * s["tick1_px"]),
        tick_1_0_px=_stock_level_card(lambda s: 1.0 * s["tick1_px"]),
        bp_1_0_fee=_stock_level_card(lambda s: 1.0 * s["bp1_fee"]),
        bp_1_0_px=_stock_level_card(lambda s: 1.0 * s["bp1_px"]),
    )

    return dict(
        n_lots=n_lots,
        distinct_stocks=len(by_stock),
        entry_yuan=entry_yuan,
        buy_physical_shares=buy_raw,
        sell_physical_shares=sell_raw,
        weighted_avg_buy_price_yuan=(sum(lot_stress_map[l.lot_id]["buy_val"] for l in lots) / buy_raw) if buy_raw > 0 else None,
        pnl_0_yuan=pnl_0,
        tick1_cost_fee_yuan=t1_fee,
        tick1_cost_px_yuan=t1_px,
        bp1_cost_fee_yuan=b1_fee,
        bp1_cost_px_yuan=b1_px,
        tick1_cost_per_entry_yuan_bp=(t1_fee / entry_yuan * 1e4) if entry_yuan > 0 else None,
        bp1_cost_per_entry_yuan_bp=(b1_fee / entry_yuan * 1e4) if entry_yuan > 0 else None,
        breakeven_ticks_per_leg_fee=(pnl_0 / t1_fee) if t1_fee > 0 else None,
        breakeven_ticks_per_leg_px=(pnl_0 / t1_px) if t1_px > 0 else None,
        breakeven_bp_per_leg_fee=(pnl_0 / b1_fee) if b1_fee > 0 else None,
        breakeven_bp_per_leg_px=(pnl_0 / b1_px) if b1_px > 0 else None,
        scenarios=scenarios,
    )


def run_tickstress(prefund_root, work_root, v9_daily_csv, v10_daily_csv, out_json, out_csv):
    prefund_shas = verify_baseline_shas(prefund_root, "full")

    # Load daily rows for priority2_5_c3 and equal_2_c3
    arms_daily = {"priority2_5_c3": [], "equal_2_c3": []}
    for r in read(prefund_root / "daily.csv"):
        arm = r["arm"]
        if arm in arms_daily and int(float(r["capital"])) == CAP:
            d = nums(r)
            prev = arms_daily[arm][-1]["nav"] if arms_daily[arm] else float(CAP)
            d["prev_nav"] = prev
            d["ret"] = d["nav"] / prev - 1.0
            d["net"] = d["ret"] - d["index2000"]
            d["ex"] = d["net"] - d["future_basis"] / prev
            arms_daily[arm].append(d)
    for arm in arms_daily:
        require(len(arms_daily[arm]) == 308, f"308 days {arm}")
    dates = [r["date"] for r in arms_daily["priority2_5_c3"]]
    date_to_idx = {d: t for t, d in enumerate(dates)}

    # Load projection factors & limits
    n_sz = len((work_root / "codes.txt").read_text().split())
    factors, refs, lim_dn, lim_up, retired_sets = read_projection_factors_and_limits(work_root, dates, n_sz)

    # Exact v9 T0 lot reconstruction for both priority2_5_c3 (18,486) and equal_2_c3 (7,877)
    p3_lots, p3_recon, _ = reconstruct_exact_t0_lots(prefund_root, work_root, "priority2_5_c3", arms_daily["priority2_5_c3"])
    eq2_lots, eq2_recon, _ = reconstruct_exact_t0_lots(prefund_root, work_root, "equal_2_c3", arms_daily["equal_2_c3"])
    require(len(p3_lots) == 18486 and p3_recon["tail_lots"] == 10620 and p3_recon["head_lots"] == 7866, "v9 18486 anchor")

    # Audit physical shares, fees, prices & accumulate execution-date + lot-level stress for BOTH accounts!
    p3_exec, p3_lot_stress, p3_audit = audit_and_accumulate_arm_stress(
        prefund_root, "priority2_5_c3", arms_daily["priority2_5_c3"], factors, refs, lim_dn, lim_up, retired_sets
    )
    eq2_exec, eq2_lot_stress, eq2_audit = audit_and_accumulate_arm_stress(
        prefund_root, "equal_2_c3", arms_daily["equal_2_c3"], factors, refs, lim_dn, lim_up, retired_sets
    )
    require(len(p3_lot_stress) == len(p3_lots) and len(eq2_lot_stress) == len(eq2_lots), "lot count exact")

    # Reconstruct exact v10 cumulative <=T-1 4-group mapping on priority2_5_c3 tail (10,620 filled lots)
    pool_sizes = compute_rank_pool_sizes(work_root, dates)
    eq2_sel_day = [set() for _ in range(308)]
    eq2_fil_day = [set() for _ in range(308)]
    tail_slots_day = [[] for _ in range(308)]
    tail_lot_map = {(l.open_day, l.panel_id): l for l in p3_lots if l.head == 0}

    for o in read(prefund_root / "daily.csv.orders.csv"):
        if int(float(o["capital"])) != CAP or int(o["kind"]) != 3:
            continue
        t = date_to_idx[o["date"]]
        pid = int(o["id"])
        filled = float(o["filled"])
        if o["arm"] == "equal_2_c3":
            eq2_sel_day[t].add(pid)
            if filled > 0.0:
                eq2_fil_day[t].add(pid)
        elif o["arm"] == "priority2_5_c3" and int(o["head"]) == 0:
            k2, k3, k4, k5 = rank_band_cuts(pool_sizes[t])
            j = k2 + len(tail_slots_day[t])
            band = "2-3%" if j < k3 else ("3-4%" if j < k4 else "4-5%")
            lot = tail_lot_map.get((t, pid))
            tail_slots_day[t].append(TailSlotRecord(
                day_idx=t, date=o["date"], panel_id=pid, rank_in_pool=j, rank_band=band,
                prev_nav=arms_daily["priority2_5_c3"][t]["prev_nav"],
                raw_req_shares=float(o["raw"]), req_yuan=float(o["reserved"]), alloc_yuan=float(o["allocation"]),
                filled_shares=filled, entry_yuan=(-float(o["flow"])) if filled > 0.0 else 0.0, lot=lot,
            ))
    v10_assign = assign_point_in_time_groups(308, eq2_fil_day, eq2_sel_day, tail_slots_day, rolling_window=20)

    # Parity checks against v9 & v10 daily CSVs
    v9_parity = dict(checked=False)
    if v9_daily_csv is not None and Path(v9_daily_csv).exists():
        v9_r = list(csv.DictReader(Path(v9_daily_csv).open("r", encoding="utf-8")))
        max_ex_diff = max(
            abs(float(vr["c3_tail_exp_ex_bp"]) - (arms_daily["priority2_5_c3"][t]["ex"] - arms_daily["equal_2_c3"][t]["ex"]) * 1e4)
            for t, vr in enumerate(v9_r)
        )
        require(max_ex_diff < 1e-10, f"v9 ex diff {max_ex_diff}")
        v9_parity = dict(checked=True, v9_csv_sha256=sha(Path(v9_daily_csv)), max_c3_tail_exp_ex_diff=max_ex_diff)

    v10_parity = dict(checked=False)
    if v10_daily_csv is not None and Path(v10_daily_csv).exists():
        v10_r = list(csv.DictReader(Path(v10_daily_csv).open("r", encoding="utf-8")))
        max_g_diff = 0.0
        for t, vr in enumerate(v10_r):
            da = v10_assign[t]
            for g in GROUPS_4:
                pnl_g = sum(s.net_pnl_yuan for s in tail_slots_day[t] if da[s.panel_id]["cum_ht"] == g)
                max_g_diff = max(max_g_diff, abs(pnl_g - float(vr[f"cum_{g}_pnl_yuan"])))
        require(max_g_diff < 1e-6, f"v10 group diff {max_g_diff}")
        v10_parity = dict(checked=True, v10_csv_sha256=sha(Path(v10_daily_csv)), max_group_pnl_yuan_diff=max_g_diff)

    # Build daily execution-date account stress table (308 rows, zero stock IDs!)
    daily_rows = []
    for t in range(308):
        d = dates[t]
        rp = arms_daily["priority2_5_c3"][t]
        re = arms_daily["equal_2_c3"][t]
        ep = p3_exec[t]
        ee = eq2_exec[t]

        p_nav = rp["prev_nav"]
        e_nav = re["prev_nav"]
        p_ex0 = rp["ex"] * 1e4
        e_ex0 = re["ex"] * 1e4
        diff_ex0 = p_ex0 - e_ex0

        # T0-only stress costs (daily bp on each arm's own open NAV)
        p_t0_t1f_bp = ep["t0_tick1_fee"] / p_nav * 1e4
        e_t0_t1f_bp = ee["t0_tick1_fee"] / e_nav * 1e4
        d_t0_t1f_bp = p_t0_t1f_bp - e_t0_t1f_bp

        p_t0_t1p_bp = ep["t0_tick1_px"] / p_nav * 1e4
        e_t0_t1p_bp = ee["t0_tick1_px"] / e_nav * 1e4
        d_t0_t1p_bp = p_t0_t1p_bp - e_t0_t1p_bp

        p_t0_b1f_bp = ep["t0_bp1_fee"] / p_nav * 1e4
        e_t0_b1f_bp = ee["t0_bp1_fee"] / e_nav * 1e4
        d_t0_b1f_bp = p_t0_b1f_bp - e_t0_b1f_bp

        # All-equity-trades (T0 + base Build/Reduce) stress costs
        p_all_t1f_bp = ep["all_tick1_fee"] / p_nav * 1e4
        e_all_t1f_bp = ee["all_tick1_fee"] / e_nav * 1e4
        d_all_t1f_bp = p_all_t1f_bp - e_all_t1f_bp

        p_all_b1f_bp = ep["all_bp1_fee"] / p_nav * 1e4
        e_all_b1f_bp = ee["all_bp1_fee"] / e_nav * 1e4
        d_all_b1f_bp = p_all_b1f_bp - e_all_b1f_bp

        daily_rows.append(dict(
            date=d,
            month=d[:7],
            day_idx=t,
            in_first_154=int(t < 154),
            in_second_154=int(t >= 154),
            in_dev_ex20_ex924=int(t >= 20 and not (EX924_FIRST <= d <= EX924_LAST)),
            in_eval_248=int(t >= 60),
            in_other_188=int(60 <= t < 248),
            in_old_last60=int(t >= 248),
            p3_prev_nav=p_nav,
            eq2_prev_nav=e_nav,
            p3_ex0_bp=p_ex0,
            eq2_ex0_bp=e_ex0,
            diff_ex0_bp=diff_ex0,
            # Arm raw physical shares & values (T0)
            p3_t0_buy_raw=ep["t0_buy_raw"],
            p3_t0_sell_raw=ep["t0_sell_raw"],
            eq2_t0_buy_raw=ee["t0_buy_raw"],
            eq2_t0_sell_raw=ee["t0_sell_raw"],
            p3_t0_buy_val=ep["t0_buy_val"],
            p3_t0_sell_val=ep["t0_sell_val"],
            eq2_t0_buy_val=ee["t0_buy_val"],
            eq2_t0_sell_val=ee["t0_sell_val"],
            # Arm 1-tick & 1-bp added costs (yuan and daily bp)
            p3_t0_tick1_fee_yuan=ep["t0_tick1_fee"],
            eq2_t0_tick1_fee_yuan=ee["t0_tick1_fee"],
            p3_t0_bp1_fee_yuan=ep["t0_bp1_fee"],
            eq2_t0_bp1_fee_yuan=ee["t0_bp1_fee"],
            p3_all_tick1_fee_yuan=ep["all_tick1_fee"],
            eq2_all_tick1_fee_yuan=ee["all_tick1_fee"],
            p3_t0_tick1_fee_bp=p_t0_t1f_bp,
            eq2_t0_tick1_fee_bp=e_t0_t1f_bp,
            diff_t0_tick1_fee_bp=d_t0_t1f_bp,
            p3_t0_tick1_px_bp=p_t0_t1p_bp,
            eq2_t0_tick1_px_bp=e_t0_t1p_bp,
            diff_t0_tick1_px_bp=d_t0_t1p_bp,
            p3_t0_bp1_fee_bp=p_t0_b1f_bp,
            eq2_t0_bp1_fee_bp=e_t0_b1f_bp,
            diff_t0_bp1_fee_bp=d_t0_b1f_bp,
            p3_all_tick1_fee_bp=p_all_t1f_bp,
            eq2_all_tick1_fee_bp=e_all_t1f_bp,
            diff_all_tick1_fee_bp=d_all_t1f_bp,
            p3_all_bp1_fee_bp=p_all_b1f_bp,
            eq2_all_bp1_fee_bp=e_all_b1f_bp,
            diff_all_bp1_fee_bp=d_all_b1f_bp,
            # Stressed paired ex-basis diffs (T0-only primary, fee-consistent)
            diff_ex_t0_tick0_5_bp=diff_ex0 - 0.5 * d_t0_t1f_bp,
            diff_ex_t0_tick1_0_bp=diff_ex0 - 1.0 * d_t0_t1f_bp,
            diff_ex_t0_tick0_5_px_bp=diff_ex0 - 0.5 * d_t0_t1p_bp,
            diff_ex_t0_tick1_0_px_bp=diff_ex0 - 1.0 * d_t0_t1p_bp,
            diff_ex_t0_bp1_0_bp=diff_ex0 - 1.0 * d_t0_b1f_bp,
            # Stressed paired ex-basis diffs (all-equity-trades scope)
            diff_ex_all_tick0_5_bp=diff_ex0 - 0.5 * d_all_t1f_bp,
            diff_ex_all_tick1_0_bp=diff_ex0 - 1.0 * d_all_t1f_bp,
            diff_ex_all_bp1_0_bp=diff_ex0 - 1.0 * d_all_b1f_bp,
        ))

    # Summarize execution-date account paired stress across all 7 slices!
    slices_map = period_rows_7(daily_rows)
    account_stress_by_slice = {}
    for sn in SLICES_7:
        srows = slices_map[sn]
        sdates = [r["date"] for r in srows]
        m_ex0 = fmean(r["diff_ex0_bp"] for r in srows)
        m_t0_t1f = fmean(r["diff_t0_tick1_fee_bp"] for r in srows)
        m_t0_t1p = fmean(r["diff_t0_tick1_px_bp"] for r in srows)
        m_t0_b1f = fmean(r["diff_t0_bp1_fee_bp"] for r in srows)
        m_all_t1f = fmean(r["diff_all_tick1_fee_bp"] for r in srows)
        m_all_b1f = fmean(r["diff_all_bp1_fee_bp"] for r in srows)

        account_stress_by_slice[sn] = dict(
            sessions=len(srows),
            diff_ex0=hac5_card([r["diff_ex0_bp"] for r in srows], sdates),
            t0_only_scope=dict(
                p3_tick1_fee_bp_mean=fmean(r["p3_t0_tick1_fee_bp"] for r in srows),
                eq2_tick1_fee_bp_mean=fmean(r["eq2_t0_tick1_fee_bp"] for r in srows),
                diff_tick1_fee_bp_mean=m_t0_t1f,
                p3_tick1_fee_yuan_sum=sum(r["p3_t0_tick1_fee_yuan"] for r in srows),
                eq2_tick1_fee_yuan_sum=sum(r["eq2_t0_tick1_fee_yuan"] for r in srows),
                diff_tick1_fee_yuan_sum=sum(r["p3_t0_tick1_fee_yuan"] - r["eq2_t0_tick1_fee_yuan"] for r in srows),
                p3_bp1_fee_bp_mean=fmean(r["p3_t0_bp1_fee_bp"] for r in srows),
                eq2_bp1_fee_bp_mean=fmean(r["eq2_t0_bp1_fee_bp"] for r in srows),
                diff_bp1_fee_bp_mean=m_t0_b1f,
                p3_bp1_fee_yuan_sum=sum(r["p3_t0_bp1_fee_yuan"] for r in srows),
                eq2_bp1_fee_yuan_sum=sum(r["eq2_t0_bp1_fee_yuan"] for r in srows),
                diff_bp1_fee_yuan_sum=sum(r["p3_t0_bp1_fee_yuan"] - r["eq2_t0_bp1_fee_yuan"] for r in srows),
                breakeven_ticks_per_leg_fee=(m_ex0 / m_t0_t1f) if abs(m_t0_t1f) > 1e-12 else None,
                breakeven_ticks_per_leg_px=(m_ex0 / m_t0_t1p) if abs(m_t0_t1p) > 1e-12 else None,
                breakeven_bp_per_leg_fee=(m_ex0 / m_t0_b1f) if abs(m_t0_b1f) > 1e-12 else None,
                diff_tick0_5_fee=hac5_card([r["diff_ex_t0_tick0_5_bp"] for r in srows], sdates),
                diff_tick1_0_fee=hac5_card([r["diff_ex_t0_tick1_0_bp"] for r in srows], sdates),
                diff_tick0_5_px=hac5_card([r["diff_ex_t0_tick0_5_px_bp"] for r in srows], sdates),
                diff_tick1_0_px=hac5_card([r["diff_ex_t0_tick1_0_px_bp"] for r in srows], sdates),
                diff_bp1_0_fee=hac5_card([r["diff_ex_t0_bp1_0_bp"] for r in srows], sdates),
            ),
            all_equity_trades_scope=dict(
                p3_tick1_fee_bp_mean=fmean(r["p3_all_tick1_fee_bp"] for r in srows),
                eq2_tick1_fee_bp_mean=fmean(r["eq2_all_tick1_fee_bp"] for r in srows),
                diff_tick1_fee_bp_mean=m_all_t1f,
                p3_tick1_fee_yuan_sum=sum(r["p3_all_tick1_fee_yuan"] for r in srows),
                eq2_tick1_fee_yuan_sum=sum(r["eq2_all_tick1_fee_yuan"] for r in srows),
                diff_tick1_fee_yuan_sum=sum(r["p3_all_tick1_fee_yuan"] - r["eq2_all_tick1_fee_yuan"] for r in srows),
                diff_bp1_fee_bp_mean=m_all_b1f,
                breakeven_ticks_per_leg_fee=(m_ex0 / m_all_t1f) if abs(m_all_t1f) > 1e-12 else None,
                breakeven_bp_per_leg_fee=(m_ex0 / m_all_b1f) if abs(m_all_b1f) > 1e-12 else None,
                diff_tick0_5_fee=hac5_card([r["diff_ex_all_tick0_5_bp"] for r in srows], sdates),
                diff_tick1_0_fee=hac5_card([r["diff_ex_all_tick1_0_bp"] for r in srows], sdates),
                diff_bp1_0_fee=hac5_card([r["diff_ex_all_bp1_0_bp"] for r in srows], sdates),
            ),
        )

    # Open-date lot-level stress breakdown: all 18,486 / head 7,866 / tail 10,620 / head drift / v10 4 groups!
    p3_head_lots = [l for l in p3_lots if l.head == 1]
    p3_tail_lots = [l for l in p3_lots if l.head == 0]

    # Head drift summary (priority2_5_c3 head minus equal_2_c3 head)
    p3_head_card = stress_lot_group(p3_head_lots, p3_lot_stress)
    eq2_head_card = stress_lot_group(eq2_lots, eq2_lot_stress)
    head_drift_stress = dict(
        p3_head_lots=len(p3_head_lots),
        eq2_head_lots=len(eq2_lots),
        p3_head_pnl_0_yuan=p3_head_card["pnl_0_yuan"],
        eq2_head_pnl_0_yuan=eq2_head_card["pnl_0_yuan"],
        head_drift_pnl_0_yuan=p3_head_card["pnl_0_yuan"] - eq2_head_card["pnl_0_yuan"],
        p3_head_tick1_fee_yuan=p3_head_card["tick1_cost_fee_yuan"],
        eq2_head_tick1_fee_yuan=eq2_head_card["tick1_cost_fee_yuan"],
        head_drift_tick1_fee_yuan=p3_head_card["tick1_cost_fee_yuan"] - eq2_head_card["tick1_cost_fee_yuan"],
        p3_head_bp1_fee_yuan=p3_head_card["bp1_cost_fee_yuan"],
        eq2_head_bp1_fee_yuan=eq2_head_card["bp1_cost_fee_yuan"],
        head_drift_bp1_fee_yuan=p3_head_card["bp1_cost_fee_yuan"] - eq2_head_card["bp1_cost_fee_yuan"],
        head_drift_pnl_tick0_5_yuan=(p3_head_card["pnl_0_yuan"] - eq2_head_card["pnl_0_yuan"]) - 0.5 * (p3_head_card["tick1_cost_fee_yuan"] - eq2_head_card["tick1_cost_fee_yuan"]),
        head_drift_pnl_tick1_0_yuan=(p3_head_card["pnl_0_yuan"] - eq2_head_card["pnl_0_yuan"]) - 1.0 * (p3_head_card["tick1_cost_fee_yuan"] - eq2_head_card["tick1_cost_fee_yuan"]),
    )

    # v10 4 groups + unseen_h / seen_h on tail 10,620 lots
    tail_by_v10 = {g: [] for g in ("00", "01", "10", "11", "unseen_h", "seen_h")}
    for l in p3_tail_lots:
        info = v10_assign[l.open_day][l.panel_id]
        tail_by_v10[info["cum_ht"]].append(l)
        tail_by_v10["unseen_h" if info["cum_h"] == 0 else "seen_h"].append(l)

    lot_level_stress = dict(
        p3_all_18486=stress_lot_group(p3_lots, p3_lot_stress),
        p3_head_7866=p3_head_card,
        p3_tail_10620=stress_lot_group(p3_tail_lots, p3_lot_stress),
        eq2_c3_head_7877=eq2_head_card,
        head_drift_p3_minus_eq2=head_drift_stress,
        v10_tail_groups={g: stress_lot_group(ls, p3_lot_stress) for g, ls in tail_by_v10.items()},
    )

    # Conservation check across v10 4 groups
    require(sum(lot_level_stress["v10_tail_groups"][g]["n_lots"] for g in GROUPS_4) == 10620, "v10 4-group lot sum")
    require(
        abs(sum(lot_level_stress["v10_tail_groups"][g]["tick1_cost_fee_yuan"] for g in GROUPS_4)
            - lot_level_stress["p3_tail_10620"]["tick1_cost_fee_yuan"]) < 1e-5,
        "v10 4-group tick1 cost sum",
    )

    # Write anonymous 308-day CSV (ZERO stock IDs!)
    csv_cols = list(daily_rows[0].keys())
    part_csv = out_csv.with_suffix(".tmp")
    with part_csv.open("wt", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=csv_cols)
        w.writeheader()
        for r in daily_rows:
            w.writerow({k: (repr(float(r[k])) if isinstance(r[k], float) else r[k]) for k in csv_cols})
    part_csv.replace(out_csv)
    csv_sha = sha(out_csv)

    report = dict(
        schema="tickstress-v11-report",
        sessions=308,
        initial_capital_yuan=CAP,
        tick_size_yuan=TICK_YUAN,
        stress_sensitivity_only=True,
        no_claim_original_price_omitted_impact=True,
        no_double_counting_existing_impact_or_fees=True,
        verification=dict(
            prefund_full_shas_verified=prefund_shas,
            p3_lot_reconciliation=p3_recon,
            eq2_c3_lot_reconciliation=eq2_recon,
            p3_physical_share_and_price_audit=p3_audit,
            eq2_c3_physical_share_and_price_audit=eq2_audit,
            v9_parity=v9_parity,
            v10_parity=v10_parity,
        ),
        account_stress_by_slice=account_stress_by_slice,
        lot_level_stress=lot_level_stress,
        tickstress_daily_csv=out_csv.name,
        tickstress_daily_csv_sha256=csv_sha,
    )
    part_json = out_json.with_suffix(".tmp")
    part_json.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    part_json.replace(out_json)
    d308 = account_stress_by_slice["dev_308"]["t0_only_scope"]
    print(json.dumps({
        "p3_max_w0_raw_err": p3_audit["max_w0_physical_share_err"],
        "p3_price_anomalies": p3_audit.get("price_le_1tick_anomalies", 0) + p3_audit.get("price_outside_10pct_limit_band", 0),
        "p3_cross_factor_events": p3_audit.get("t0_cross_day_factor_change_events", 0),
        "diff_ex0_308_bp": round(account_stress_by_slice["dev_308"]["diff_ex0"]["mean_bp"], 4),
        "diff_tick0_5_308_bp": round(d308["diff_tick0_5_fee"]["mean_bp"], 4),
        "diff_tick1_0_308_bp": round(d308["diff_tick1_0_fee"]["mean_bp"], 4),
        "breakeven_ticks_308": round(d308["breakeven_ticks_per_leg_fee"], 4),
        "breakeven_bp_per_leg_308": round(d308["breakeven_bp_per_leg_fee"], 4),
        "tail_breakeven_ticks": round(lot_level_stress["p3_tail_10620"]["breakeven_ticks_per_leg_fee"], 4),
        "csv_sha256": csv_sha,
    }))
    return report


if __name__ == "__main__":
    run_tickstress(
        Path(sys.argv[1]),
        Path(sys.argv[2]),
        Path(sys.argv[3]) if sys.argv[3] != "-" else None,
        Path(sys.argv[4]) if sys.argv[4] != "-" else None,
        Path(sys.argv[5]),
        Path(sys.argv[6]),
    )
