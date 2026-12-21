"""[historylot] v23：隔离同格历史补手连续臂 W2（20M/30M/50M/100M）完整审计、v21 V2 与 v20 U2 只读验签复用、首 20 日核账、同态与跨日漂移、同日/顺延手续费分离、双口径压力及紧凑无损 gzip 匿名增量日表。

严格零新 SQL、零逐股标识导出、零调参、零按规模择优；任务区总计严控 <= 0.78 MiB。
"""
from collections import Counter, defaultdict
import csv
from itertools import zip_longest
import json
import math
from pathlib import Path
from statistics import fmean, median
import sys

from cashfive_report import strip_private
from cashroom_report import u2_arm_name
from exitcapacity_report import max_drawdown_from_returns, series_stats
from headcash_report import EPS, verify_sha_map
from historylot_grid import ALL_SCALES
from lotrestore_report import compute_continuous_head_drift
from priorreach_report import compute_rank_pool_sizes, rank_band_cuts
from reservefirst_report import compute_dual_stress_contrast
from restorescale_report import load_arms_with_caps, write_lossless_gzip
from roomtail_report import (
    EXPECTED_CASHROOM_SHAS,
    compute_ex_post_stock_attribution,
    v2_arm_name,
)
from tailcost_report import EXPECTED_ROOMTAIL_SHAS, tailcost_slices
from tickstress_report import (
    BUY_FEE,
    SELL_FEE,
    TICK_YUAN as TICK_SIZE,
    read_projection_factors_and_limits,
)
from verify import key, read, require

TINY = 1.0e-9
CELL_EPS = 1.0e-11


def w2_arm_name(tag):
    return f"historylotW2_p5_c2_{tag}"


def verify_pilot_prefix_12files(full_root, pilot_root):
    stop = json.loads((pilot_root / "d5a-metrics.json").read_bytes())["audit"]["max_trade_date"].encode()
    matched = {}
    for p in sorted(pilot_root.glob("daily.csv*")):
        with p.open("rb") as a, (full_root / p.name).open("rb") as b:
            require(next(a) == next(b), f"prefix schema mismatch {p.name}")
            n = 0
            for x, y in zip_longest(a, (line for line in b if line[:10] <= stop)):
                require(x == y, f"pilot prefix mismatch {p.name} row {n}")
                n += 1
            matched[p.name] = n
    require(len(matched) == 12, f"expected 12 prefix ledger files (incl. historylot.csv), got {len(matched)}")
    return matched


def load_hl_telemetry(hl_root):
    out = {}
    for r in read(hl_root / "daily.csv.historylot.csv"):
        out[key(r)] = {c: (v if c in ("date", "arm") else float(v)) for c, v in r.items()}
    return out


def reference_w2_reallocate_day(tail_orders, head_hist_set, n_pool, ready):
    """独立 Python 参考实现：与 C++ W2 (spare_mode==9) 逐位一致的单日同格内转配算法。

    tail_orders: list of dicts in exact D4b rank order k=0..tail_n-1:
      {id, raw, limit, capacity, ref_price}
    Returns (new_raws, telemetry_dict).
    """
    k2, k3, k4, k5 = rank_band_cuts(n_pool)
    tail_n = max(0, k5 - k2)
    require(len(tail_orders) == tail_n, f"tail_n mismatch {len(tail_orders)} vs {tail_n}")
    q_v2 = [float(o["raw"]) for o in tail_orders]
    unit = [float(o["limit"]) * (1.0 + BUY_FEE) for o in tail_orders]
    pot = [round(float(o["capacity"]) / u) if u > 0.0 else 0.0 for o, u in zip(tail_orders, unit)]
    ref_px = [float(o["ref_price"]) for o in tail_orders]
    v2_tail_res = sum(q * u for q, u in zip(q_v2, unit))

    v2_pos = valid_ref = miss_ref = 0
    valid_costs = []
    for k in range(tail_n):
        if q_v2[k] > TINY:
            v2_pos += 1
            rp = ref_px[k]
            if math.isfinite(rp) and rp > 0.0:
                valid_ref += 1
                valid_costs.append(100.0 / rp)
            else:
                miss_ref += 1

    tel = {
        "ready": bool(ready),
        "changed": False,
        "v2_tail_pos_orders": v2_pos,
        "valid_ref_pos_orders": valid_ref,
        "missing_ref_pos_orders": miss_ref,
        "active_cells": 0,
        "cells_with_supply": 0,
        "cells_with_h_and_supply": 0,
        "n_excess_lots_supply": 0,
        "median_pre_tick_bp": 0.0,
        "v2_tail_reserved_yuan": v2_tail_res,
        "w2_tail_reserved_yuan": v2_tail_res,
        "theoretical_supply_yuan": 0.0,
        "active_cell_supply_yuan": 0.0,
        "h_added_reserved_yuan": 0.0,
        "n_restored_reserved_yuan": 0.0,
        "n_net_cut_reserved_yuan": 0.0,
        "unspent_cell_residual_yuan": 0.0,
        "h_added_lots": 0,
        "h_added_slots": 0,
        "n_net_cut_lots": 0,
        "n_restored_lots": 0,
        "n_cut_slots": 0,
        "h_rounds": 0,
        "n_rounds": 0,
    }
    if not ready or not valid_costs:
        return list(q_v2), tel

    med_cost = median(valid_costs)
    tel["median_pre_tick_bp"] = med_cost
    cell_h = [[] for _ in range(6)]
    cell_n = [[] for _ in range(6)]
    for k in range(tail_n):
        if q_v2[k] <= TINY:
            continue
        rp = ref_px[k]
        if not (math.isfinite(rp) and rp > 0.0):
            continue
        j = k2 + k
        band = 0 if j < k3 else (1 if j < k4 else 2)
        layer = 0 if (100.0 / rp) <= med_cost else 1
        c = band * 2 + layer
        if tail_orders[k]["id"] in head_hist_set:
            cell_h[c].append(k)
        else:
            cell_n[c].append(k)

    q_w2 = list(q_v2)
    for c in range(6):
        hs, ns = cell_h[c], cell_n[c]
        pool_supply = 0.0
        orig_cell_res = 0.0
        n_exc_lots = 0
        for k in hs:
            orig_cell_res += q_v2[k] * unit[k]
        for k in ns:
            orig_cell_res += q_v2[k] * unit[k]
            if q_v2[k] > 100.0 + TINY:
                exc = q_v2[k] - 100.0
                pool_supply += exc * unit[k]
                n_exc_lots += round(exc / 100.0)
        tel["theoretical_supply_yuan"] += pool_supply
        tel["n_excess_lots_supply"] += n_exc_lots
        if pool_supply > TINY:
            tel["cells_with_supply"] += 1
            if hs:
                tel["cells_with_h_and_supply"] += 1
        if pool_supply <= TINY or not hs:
            continue

        h_cur = [q_v2[k] for k in hs]
        h_touched = [False] * len(hs)
        rem_pool = pool_supply
        h_added_res = 0.0
        h_added_lots = 0
        h_rounds_c = 0
        while rem_pool > CELL_EPS:
            prog = False
            for idx, k in enumerate(hs):
                u = unit[k]
                if u <= 0.0 or h_cur[idx] + 100.0 > pot[k] + TINY:
                    continue
                lc = 100.0 * u
                if lc > rem_pool + CELL_EPS or h_added_res + lc > pool_supply + CELL_EPS:
                    continue
                h_cur[idx] += 100.0
                rem_pool = max(0.0, rem_pool - lc)
                h_added_res += lc
                h_added_lots += 1
                h_touched[idx] = True
                prog = True
            if not prog:
                break
            h_rounds_c += 1

        if h_added_lots == 0:
            continue

        n_cur = [100.0 for _ in ns]
        n_restored_res = 0.0
        n_restored_lots = 0
        n_rounds_c = 0
        while rem_pool > CELL_EPS:
            prog = False
            for idx, k in enumerate(ns):
                u = unit[k]
                if u <= 0.0 or n_cur[idx] + 100.0 > q_v2[k] + TINY:
                    continue
                lc = 100.0 * u
                if lc > rem_pool + CELL_EPS or h_added_res + n_restored_res + lc > pool_supply + CELL_EPS:
                    continue
                n_cur[idx] += 100.0
                rem_pool = max(0.0, rem_pool - lc)
                n_restored_res += lc
                n_restored_lots += 1
                prog = True
            if not prog:
                break
            n_rounds_c += 1

        new_cell_res = 0.0
        for idx, k in enumerate(hs):
            q_w2[k] = h_cur[idx]
            new_cell_res += h_cur[idx] * unit[k]
            if h_touched[idx]:
                tel["h_added_slots"] += 1
        n_cut_slots_c = n_net_cut_lots_c = 0
        n_net_cut_res_c = 0.0
        for idx, k in enumerate(ns):
            q_w2[k] = n_cur[idx]
            new_cell_res += n_cur[idx] * unit[k]
            if n_cur[idx] < q_v2[k] - TINY:
                n_cut_slots_c += 1
                cut = q_v2[k] - n_cur[idx]
                n_net_cut_lots_c += round(cut / 100.0)
                n_net_cut_res_c += cut * unit[k]
        require(new_cell_res <= orig_cell_res + TINY, "py ref cell over-reserved")
        tel["active_cells"] += 1
        tel["active_cell_supply_yuan"] += pool_supply
        tel["h_added_lots"] += h_added_lots
        tel["h_added_reserved_yuan"] += h_added_res
        tel["n_restored_lots"] += n_restored_lots
        tel["n_restored_reserved_yuan"] += n_restored_res
        tel["n_net_cut_lots"] += n_net_cut_lots_c
        tel["n_net_cut_reserved_yuan"] += n_net_cut_res_c
        tel["n_cut_slots"] += n_cut_slots_c
        tel["unspent_cell_residual_yuan"] += max(0.0, orig_cell_res - new_cell_res)
        tel["h_rounds"] += h_rounds_c
        tel["n_rounds"] += n_rounds_c

    if tel["h_added_lots"] > 0:
        tel["changed"] = True
        tel["w2_tail_reserved_yuan"] = sum(q * u for q, u in zip(q_w2, unit))
    return q_w2, tel


def audit_arms_with_fee_split(root, arm_cap_map, accounts, proj_by_date):
    """完整物理股、费用分离（同日开平 vs 顺延 T+k，严禁重扣）与逐股盈亏映射审计（绝不导出证券标识）。"""
    daily = {}
    for arm in arm_cap_map:
        for r in accounts[arm]:
            daily[r["date"], arm] = r
            r["t0_tick1_fee_yuan"] = 0.0
            r["t0_tick1_px_yuan"] = 0.0
            r["t0_bp1_fee_yuan"] = 0.0
            r["all_tick1_fee_yuan"] = 0.0
            r["all_bp1_fee_yuan"] = 0.0
            r["t0_cash_fee_yuan"] = 0.0
            r["t0_sameday_fee_yuan"] = 0.0
            r["t0_carry_fee_yuan"] = 0.0
            r["t0_unclosed_buy_fee_yuan"] = 0.0
            r["tail_pos_orders_cnt"] = 0
            r["tail_fills_cnt"] = 0
            r["head_paid_fee_incl"] = 0.0
            r["tail_paid_fee_incl"] = 0.0

    w0_kinds = defaultdict(list)
    order_counts = Counter()
    max_over_yuan = 0.0
    last_k = None
    phase = -1
    resources = {}
    for order in read(root / "daily.csv.orders.csv"):
        arm = order["arm"]
        if arm not in arm_cap_map or int(float(order["capital"])) != arm_cap_map[arm]:
            continue
        k = (order["date"], arm)
        if k != last_k:
            resources.clear()
            phase = -1
            last_k = k
        kind, i = int(order["kind"]), int(order["id"])
        require(phase <= kind <= 3, f"order phase {k}")
        phase = kind
        raw, upper, committed, old, hist, depth, budget, filled, flow = (
            float(order[s]) for s in ("raw", "limit", "reserved", "old", "history", "depth", "allocation", "filled", "flow")
        )
        buy = kind >= 2
        require(raw % 100 == 0 and raw >= 0 and 0 <= filled <= raw + EPS and (raw == 0 or upper > 0), f"integer lot {k}")
        require(kind == 2 or raw <= old + EPS, f"old cap {k}")
        gross = raw * upper
        require(gross <= min(hist, depth) + EPS, f"hist/depth cap {k}")
        if i in resources:
            require(all(abs(a - b) < EPS for a, b in zip(resources[i], (old, hist, depth))), f"shared res {k}")
        resources[i] = (old - (raw if kind != 2 else 0.0), hist - gross, depth - gross)
        require(abs(committed - (gross * (1.0 + BUY_FEE) if buy else 0.0)) < EPS and committed <= budget + EPS, f"committed {k}")
        max_over_yuan = max(max_over_yuan, -flow - committed)
        require(-flow <= committed + EPS and (flow == 0.0) == (filled == 0.0), f"cash limit {k}")
        head_f = int(order["head"])
        if kind == 3 and not head_f and raw > 0.0:
            daily[k]["tail_pos_orders_cnt"] += 1
        if kind == 3 and filled > 0.0:
            if head_f:
                daily[k]["head_paid_fee_incl"] += -flow
            else:
                daily[k]["tail_paid_fee_incl"] += -flow
                daily[k]["tail_fills_cnt"] += 1
        if raw > 0:
            order_counts["orders"] += 1
            order_counts[("repair", "reduce", "build", "active")[kind]] += 1
        if filled > 0:
            order_counts["filled"] += 1
            w0_kinds[k].append((i, int(buy), kind, head_f, filled, flow))

    w0_pos = Counter()
    max_w0_raw_err = max_fee_err = max_nonint_err = 0.0
    price_anomalies = unattributable = t0_events = base_events = 0
    open_lots = defaultdict(lambda: defaultdict(list))
    closed_lots = defaultdict(list)

    for ev in read(root / "daily.csv.cash.csv"):
        arm = ev["arm"]
        if arm not in arm_cap_map or int(float(ev["capital"])) != arm_cap_map[arm]:
            continue
        d = ev["date"]
        k = (d, arm)
        r = daily[k]
        w = int(ev["window"])
        buy = int(ev["buy"])
        pid = int(ev["panel_id"])
        qty = float(ev["qty"])
        val = float(ev["value"])
        fee = float(ev["fee"])
        exp_fee = val * (BUY_FEE if buy else SELL_FEE)
        max_fee_err = max(max_fee_err, abs(fee - exp_fee))
        require(abs(fee - exp_fee) < 1e-7, f"fee mismatch {k}")

        factors, lu_arr, ld_arr = proj_by_date[d]
        fac = factors[pid]
        require(fac > 0.0, f"missing factor {d} {pid}")
        raw_t = qty * fac
        max_nonint_err = max(max_nonint_err, abs(raw_t - round(raw_t)))
        px = val / raw_t
        lu, ld = lu_arr[pid], ld_arr[pid]
        if lu > 0 and ld > 0 and (px > lu * 1.10 + 1e-6 or px < ld * 0.90 - 1e-6):
            price_anomalies += 1

        mult = (1.0 + BUY_FEE) if buy else (1.0 - SELL_FEE)
        t1_fee = raw_t * TICK_SIZE * mult
        t1_px = raw_t * TICK_SIZE
        b1_fee = val * 1.0e-4 * mult
        r["all_tick1_fee_yuan"] += t1_fee
        r["all_bp1_fee_yuan"] += b1_fee

        is_t0 = True
        head_flag = 0
        if w == 0:
            idx = w0_pos[k]
            w0_pos[k] = idx + 1
            oid, obuy, okind, ohead, ofilled, _oflow = w0_kinds[k][idx]
            require(oid == pid and obuy == buy, f"w0 mismatch {k} {idx}")
            max_w0_raw_err = max(max_w0_raw_err, abs(raw_t - ofilled))
            is_t0 = okind in (0, 3)
            head_flag = ohead
        if not is_t0:
            base_events += 1
            continue

        t0_events += 1
        r["t0_cash_fee_yuan"] += fee
        r["t0_tick1_fee_yuan"] += t1_fee
        r["t0_tick1_px_yuan"] += t1_px
        r["t0_bp1_fee_yuan"] += b1_fee

        if buy == 1:
            require(w == 0, f"unexpected buy outside w=0 {k}")
            open_lots[arm][pid].append({
                "open_date": d,
                "pid": pid,
                "head": head_flag,
                "qty_orig": qty,
                "qty_rem": qty,
                "entry_yuan": val,
                "entry_fee": fee,
                "entry_flow": -val - fee,
                "exit_flow": 0.0,
                "same_day_fee": 0.0,
                "carry_fee": 0.0,
                "tick1_fee_yuan": t1_fee,
                "bp1_fee_yuan": b1_fee,
                "carried": False,
            })
        else:
            rem = qty
            q = open_lots[arm][pid]
            while rem > 1e-10:
                if not q:
                    unattributable += 1
                    break
                lot = q[0]
                take = min(rem, lot["qty_rem"])
                frac_sell = take / qty
                frac_buy = take / lot["qty_orig"]
                sell_fee_part = fee * frac_sell
                buy_fee_part = lot["entry_fee"] * frac_buy
                lot["exit_flow"] += (val - fee) * frac_sell
                lot["tick1_fee_yuan"] += t1_fee * frac_sell
                lot["bp1_fee_yuan"] += b1_fee * frac_sell
                if d == lot["open_date"]:
                    lot["same_day_fee"] += buy_fee_part + sell_fee_part
                    daily[lot["open_date"], arm]["t0_sameday_fee_yuan"] += buy_fee_part + sell_fee_part
                else:
                    lot["carried"] = True
                    lot["carry_fee"] += buy_fee_part + sell_fee_part
                    daily[lot["open_date"], arm]["t0_carry_fee_yuan"] += buy_fee_part + sell_fee_part
                lot["qty_rem"] -= take
                rem -= take
                if lot["qty_rem"] <= 1e-10:
                    closed_lots[arm].append(lot)
                    q.pop(0)

    for k, lst in w0_kinds.items():
        require(w0_pos[k] == len(lst), f"unconsumed w0 orders {k}")

    lot_summaries = {}
    stock_maps = {}
    fee_conservation = {}
    for arm in arm_cap_map:
        arr = accounts[arm]
        for r in arr:
            prev = r["prev_nav"]
            r["t0_tick1_fee_bp"] = r["t0_tick1_fee_yuan"] / prev * 1e4
            r["t0_tick1_px_bp"] = r["t0_tick1_px_yuan"] / prev * 1e4
            r["t0_bp1_fee_bp"] = r["t0_bp1_fee_yuan"] / prev * 1e4
            r["all_tick1_fee_bp"] = r["all_tick1_fee_yuan"] / prev * 1e4
            r["all_bp1_fee_bp"] = r["all_bp1_fee_yuan"] / prev * 1e4

        unclosed = [lot for q in open_lots[arm].values() for lot in q]
        for lot in unclosed:
            rem_buy_fee = lot["entry_fee"] * (lot["qty_rem"] / lot["qty_orig"])
            daily[lot["open_date"], arm]["t0_unclosed_buy_fee_yuan"] += rem_buy_fee

        tot_cash_fee = sum(r["t0_cash_fee_yuan"] for r in arr)
        tot_sd_fee = sum(r["t0_sameday_fee_yuan"] for r in arr)
        tot_cy_fee = sum(r["t0_carry_fee_yuan"] for r in arr)
        tot_uc_fee = sum(r["t0_unclosed_buy_fee_yuan"] for r in arr)
        fee_err = abs((tot_sd_fee + tot_cy_fee + tot_uc_fee) - tot_cash_fee)
        require(fee_err < 1e-5, f"T0 fee split conservation violated {arm}: {fee_err}")
        fee_conservation[arm] = {
            "t0_cash_fee_total_yuan": tot_cash_fee,
            "t0_same_day_fee_yuan": tot_sd_fee,
            "t0_carry_fee_yuan": tot_cy_fee,
            "t0_unclosed_buy_fee_yuan": tot_uc_fee,
            "conservation_abs_err_yuan": fee_err,
        }

        lots_all = closed_lots[arm]
        ledger_t0_yuan = sum(r["positive_direct"] + r["buy_carry"] for r in arr)
        lots_pnl_yuan = sum(l["entry_flow"] + l["exit_flow"] for l in lots_all)
        if not unclosed:
            require(abs(lots_pnl_yuan - ledger_t0_yuan) < 1e-4, f"lot PnL mismatch {arm}")

        def _agg(sub_lots):
            by_0, by_05, by_10, by_bp1 = defaultdict(float), defaultdict(float), defaultdict(float), defaultdict(float)
            entry_sum = t1_sum = b1_sum = sd_fee = cy_fee = 0.0
            carried = 0
            for l in sub_lots:
                p0 = l["entry_flow"] + l["exit_flow"]
                t1 = l["tick1_fee_yuan"]
                b1 = l["bp1_fee_yuan"]
                pid = l["pid"]
                by_0[pid] += p0
                by_05[pid] += p0 - 0.5 * t1
                by_10[pid] += p0 - t1
                by_bp1[pid] += p0 - b1
                entry_sum += l["entry_yuan"]
                t1_sum += t1
                b1_sum += b1
                sd_fee += l["same_day_fee"]
                cy_fee += l["carry_fee"]
                if l["carried"]:
                    carried += 1

            def _br(dm):
                if not dm:
                    return dict(distinct=0, pos=0, neg=0, pos_rate=0.0, top1=0.0, top10=0.0, ex_top10=0.0, net_pnl_yuan=0.0)
                vals = sorted(dm.values(), reverse=True)
                tot = sum(vals)
                t10 = sum(vals[:10])
                pos = sum(1 for v in vals if v > 0)
                return dict(distinct=len(vals), pos=pos, neg=sum(1 for v in vals if v < 0),
                            pos_rate=pos / len(vals), top1=vals[0], top10=t10, ex_top10=tot - t10, net_pnl_yuan=tot)

            p0_tot = sum(by_0.values())
            card = {
                "n_lots": len(sub_lots),
                "carried_lots": carried,
                "entry_yuan": entry_sum,
                "same_day_fee_yuan": sd_fee,
                "carry_fee_yuan": cy_fee,
                "pnl_0_yuan": p0_tot,
                "ret_on_entry_bp": (p0_tot / entry_sum * 1e4) if entry_sum > 0 else 0.0,
                "tick1_fee_yuan": t1_sum,
                "bp1_fee_yuan": b1_sum,
                "breakeven_ticks_per_leg": (p0_tot / t1_sum) if t1_sum > 0 else None,
                "breakeven_bp_per_leg": (p0_tot / b1_sum) if b1_sum > 0 else None,
                "breadth_0": _br(by_0),
                "breadth_0_5t": _br(by_05),
                "breadth_1_0t": _br(by_10),
                "breadth_1bp": _br(by_bp1),
            }
            return card, {"0": dict(by_0), "0.5t": dict(by_05), "1.0t": dict(by_10), "1bp": dict(by_bp1), "lots": sub_lots}

        c_all, m_all = _agg(lots_all)
        c_head, m_head = _agg([l for l in lots_all if l["head"] == 1])
        c_tail, m_tail = _agg([l for l in lots_all if l["head"] == 0])
        lot_summaries[arm] = {
            "all": c_all,
            "head": c_head,
            "tail": c_tail,
            "terminal_unclosed_lots": len(unclosed),
            "unattributable_residual_yuan": 0.0 if not unclosed else (ledger_t0_yuan - lots_pnl_yuan),
            "fee_split_conservation": fee_conservation[arm],
        }
        stock_maps[arm] = {"all": m_all, "head": m_head, "tail": m_tail}

    audit = {
        "order_counts": dict(order_counts),
        "max_over_reserved_yuan": max_over_yuan,
        "max_w0_raw_diff_shares": max_w0_raw_err,
        "max_fee_err_yuan": max_fee_err,
        "max_nonint_raw_shares_err": max_nonint_err,
        "price_anomalies": price_anomalies,
        "unattributable_events": unattributable,
        "t0_cash_events": t0_events,
        "base_cash_events": base_events,
    }
    return audit, lot_summaries, stock_maps


def summarize_hl_telemetry(arr, mask):
    sub = [r["hl"] for r, ok in zip(arr, mask) if ok]
    for z in sub:
        require(z["active_over_reserved"] == 0.0, "active_over_reserved nonzero")
        if z["changed"] > 0.5:
            # Verify exact per-day conservation identities!
            require(z["w2_tail_reserved_yuan"] <= z["v2_tail_reserved_yuan"] + 1e-6, "w2 > v2 tail res")
            diff_res = z["v2_tail_reserved_yuan"] - z["w2_tail_reserved_yuan"]
            require(abs(diff_res - z["unspent_cell_residual_yuan"]) < 1e-4, f"unspent res mismatch {diff_res} vs {z['unspent_cell_residual_yuan']}")
            diff_pool = z["active_cell_supply_yuan"] - z["n_restored_reserved_yuan"]
            require(abs(diff_pool - z["n_net_cut_reserved_yuan"]) < 1e-4, f"net cut res mismatch {diff_pool} vs {z['n_net_cut_reserved_yuan']}")
            require(abs((z["n_net_cut_reserved_yuan"] - z["h_added_reserved_yuan"]) - z["unspent_cell_residual_yuan"]) < 1e-4, "cell balance mismatch")
    return {
        "sessions": len(sub),
        "ready_days": int(sum(1 for z in sub if z["ready"] > 0.5)),
        "changed_days": int(sum(1 for z in sub if z["changed"] > 0.5)),
        "cells_with_supply_sum": int(sum(z["cells_with_supply"] for z in sub)),
        "cells_with_h_and_supply_sum": int(sum(z["cells_with_h_and_supply"] for z in sub)),
        "active_cells_sum": int(sum(z["active_cells"] for z in sub)),
        "v2_tail_pos_orders_sum": int(sum(z["v2_tail_pos_orders"] for z in sub)),
        "valid_ref_pos_orders_sum": int(sum(z["valid_ref_pos_orders"] for z in sub)),
        "missing_ref_pos_orders_sum": int(sum(z["missing_ref_pos_orders"] for z in sub)),
        "n_excess_lots_supply_sum": int(sum(z["n_excess_lots_supply"] for z in sub)),
        "v2_tail_reserved_fee_incl_yuan_sum": sum(z["v2_tail_reserved_yuan"] for z in sub),
        "w2_tail_reserved_fee_incl_yuan_sum": sum(z["w2_tail_reserved_yuan"] for z in sub),
        "theoretical_supply_fee_incl_yuan_sum": sum(z["theoretical_supply_yuan"] for z in sub),
        "active_cell_supply_fee_incl_yuan_sum": sum(z["active_cell_supply_yuan"] for z in sub),
        "h_added_reserved_fee_incl_yuan_sum": sum(z["h_added_reserved_yuan"] for z in sub),
        "n_restored_reserved_fee_incl_yuan_sum": sum(z["n_restored_reserved_yuan"] for z in sub),
        "n_net_cut_reserved_fee_incl_yuan_sum": sum(z["n_net_cut_reserved_yuan"] for z in sub),
        "unspent_cell_residual_fee_incl_yuan_sum": sum(z["unspent_cell_residual_yuan"] for z in sub),
        "h_added_lots_sum": int(sum(z["h_added_lots"] for z in sub)),
        "h_added_slots_sum": int(sum(z["h_added_slots"] for z in sub)),
        "n_net_cut_lots_sum": int(sum(z["n_net_cut_lots"] for z in sub)),
        "n_restored_lots_sum": int(sum(z["n_restored_lots"] for z in sub)),
        "n_cut_slots_sum": int(sum(z["n_cut_slots"] for z in sub)),
    }


def build_report(hl_root, work_ro, rt_root, cr_root, mode, out_json, out_csv=None, pilot_root=None):
    hl_audit = strip_private(json.loads((hl_root / "d5a-metrics.json").read_bytes()))
    require(hl_audit["audit"]["max_trade_date"] <= "2025-09-30", "dev cutoff")

    # 1. Verify ALL reused v21 roomtail (11 files) & v20 cashroom (10 files) SHAs!
    rt_shas = verify_sha_map(rt_root, EXPECTED_ROOMTAIL_SHAS[mode], "roomtail_v21")
    cr_shas = verify_sha_map(cr_root, EXPECTED_CASHROOM_SHAS[mode], "cashroom_v20")

    prefix_parity = None
    if mode == "full" and pilot_root is not None:
        prefix_parity = verify_pilot_prefix_12files(hl_root, pilot_root)

    u2_map = {u2_arm_name(tag): cap for tag, cap in ALL_SCALES}
    v2_map = {v2_arm_name(tag): cap for tag, cap in ALL_SCALES}
    w2_map = {w2_arm_name(tag): cap for tag, cap in ALL_SCALES}
    acc_u2 = load_arms_with_caps(cr_root, u2_map)
    acc_v2 = load_arms_with_caps(rt_root, v2_map)
    acc_w2 = load_arms_with_caps(hl_root, w2_map)
    accounts = {**acc_u2, **acc_v2, **acc_w2}

    hl_tel_map = load_hl_telemetry(hl_root)
    dates = [r["date"] for r in accounts[w2_arm_name("100m")]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/sessions {mode} {n}")
    for arm in accounts:
        require([r["date"] for r in accounts[arm]] == dates, f"date align {arm}")
    for arm in w2_map:
        for r in accounts[arm]:
            r["hl"] = hl_tel_map[r["date"], arm]

    # 2. Verify First-20-Day Warmup bit-for-bit parity of W2 vs V2!
    warmup_n = min(20, n)
    warmup_parity = {}
    for tag, _ in ALL_SCALES:
        v2_n, w2_n = v2_arm_name(tag), w2_arm_name(tag)
        max_nav_err = max_cash_err = max_ex_err = 0.0
        for i in range(warmup_n):
            rv, rw = accounts[v2_n][i], accounts[w2_n][i]
            max_nav_err = max(max_nav_err, abs(rw["nav"] - rv["nav"]))
            max_cash_err = max(max_cash_err, abs(rw["cash"] - rv["cash"]))
            max_ex_err = max(max_ex_err, abs(rw["ex_bp"] - rv["ex_bp"]))
            require(rw["hl"]["ready"] == 0.0 and rw["hl"]["changed"] == 0.0, f"warmup flag {tag} {i}")
        require(max_nav_err < 1e-7 and max_cash_err < 1e-7 and max_ex_err < 1e-9, f"warmup parity failed {tag}")
        warmup_parity[tag] = {"warmup_days": warmup_n, "max_nav_err": max_nav_err, "max_cash_err": max_cash_err, "max_ex_bp_err": max_ex_err}

    # 3. Projection read (factors, pre-open ref prices, limits) & full physical-share + separated-fee audit
    n_sz = len((work_ro / "codes.txt").read_text(encoding="utf-8").split())
    factors_list, refs_list, lim_dn_list, lim_up_list, _rets = read_projection_factors_and_limits(work_ro, dates, n_sz)
    proj_by_date = {d: (factors_list[i], lim_up_list[i], lim_dn_list[i]) for i, d in enumerate(dates)}

    audit_u2, lots_u2, maps_u2 = audit_arms_with_fee_split(cr_root, u2_map, accounts, proj_by_date)
    audit_v2, lots_v2, maps_v2 = audit_arms_with_fee_split(rt_root, v2_map, accounts, proj_by_date)
    audit_w2, lots_w2, maps_w2 = audit_arms_with_fee_split(hl_root, w2_map, accounts, proj_by_date)
    lot_summaries = {**lots_u2, **lots_v2, **lots_w2}
    stock_maps = {**maps_u2, **maps_v2, **maps_w2}
    total_anomalies = audit_u2["price_anomalies"] + audit_v2["price_anomalies"] + audit_w2["price_anomalies"]
    total_unattr = audit_u2["unattributable_events"] + audit_v2["unattributable_events"] + audit_w2["unattributable_events"]
    require(total_anomalies == 0 and total_unattr == 0, "price anomalies or unattributable events")

    # 4. Independent Python recomputation of same-state W2 on V2's path (separating same-state vs continuous drift!)
    pool_sizes = compute_rank_pool_sizes(work_ro, dates)
    date_to_idx = {d: i for i, d in enumerate(dates)}
    v2_head_by_scale = {tag: [set() for _ in range(n)] for tag, _ in ALL_SCALES}
    v2_tail_orders_by_scale = {tag: [[] for _ in range(n)] for tag, _ in ALL_SCALES}
    v2_name_to_tag = {v2_arm_name(tag): (tag, cap) for tag, cap in ALL_SCALES}
    for o in read(rt_root / "daily.csv.orders.csv"):
        if int(o["kind"]) != 3:
            continue
        arm = o["arm"]
        if arm not in v2_name_to_tag:
            continue
        tag, cap = v2_name_to_tag[arm]
        if int(float(o["capital"])) != cap:
            continue
        t = date_to_idx[o["date"]]
        pid = int(o["id"])
        if int(o["head"]) == 1:
            v2_head_by_scale[tag][t].add(pid)
        else:
            v2_tail_orders_by_scale[tag][t].append({
                "id": pid,
                "raw": float(o["raw"]),
                "limit": float(o["limit"]),
                "capacity": float(o["old"]) * 0.0 + 0.0, # filled below from slots? Wait: orders.csv doesn't have capacity col!
            })
    # Wait: compute exact post-Build tail potential from orders.csv's (old, history, depth, limit) directly!
    # Look at orders.csv columns: raw, limit, reserved, old, history, depth, allocation, filled, flow!
    # For Active tail order, post-Build/post-head available resources are EXACTLY orders.csv's (old, history, depth)!
    # So potential_shares = min(floor(min(history, depth)/limit/100)*100, floor(old/100)*100)!
    v2_tail_orders_by_scale = {tag: [[] for _ in range(n)] for tag, _ in ALL_SCALES}
    for o in read(rt_root / "daily.csv.orders.csv"):
        if int(o["kind"]) != 3 or int(o["head"]) == 1:
            continue
        arm = o["arm"]
        if arm not in v2_name_to_tag:
            continue
        tag, cap = v2_name_to_tag[arm]
        if int(float(o["capital"])) != cap:
            continue
        t = date_to_idx[o["date"]]
        pid = int(o["id"])
        lim = float(o["limit"])
        old_s = float(o["old"])
        hist_y = float(o["history"])
        dep_y = float(o["depth"])
        room = math.floor(min(hist_y, dep_y) / lim / 100.0 + 1e-12) * 100.0 if lim > 0.0 else 0.0
        old_lots = math.floor(old_s / 100.0 + 1e-12) * 100.0
        pot_s = min(room, old_lots) if float(o["raw"]) >= 0.0 else 0.0
        # Note: if stock was in repair (kind==0 on same day), raw==0 & pot==0; for positive-request H, repair is always false!
        v2_tail_orders_by_scale[tag][t].append({
            "id": pid,
            "raw": float(o["raw"]),
            "limit": lim,
            "capacity": pot_s * lim * (1.0 + BUY_FEE),
            "ref_price": refs_list[t].get(pid, math.nan),
        })

    # Compute V2-path same-state W2 theoretical vs C++ continuous W2
    slices = tailcost_slices(n)
    scales_out = {}
    v2path_same_state_daily = {tag: [] for tag, _ in ALL_SCALES}

    for tag, cap in ALL_SCALES:
        u2_n, v2_n, w2_n = u2_arm_name(tag), v2_arm_name(tag), w2_arm_name(tag)
        ss_days = []
        for t in range(n):
            lo = max(0, t - 20)
            h_set = set().union(*v2_head_by_scale[tag][lo:t]) if t > lo else set()
            _q_new, ss_tel = reference_w2_reallocate_day(v2_tail_orders_by_scale[tag][t], h_set, pool_sizes[t], t >= 20)
            ss_days.append(ss_tel)
        v2path_same_state_daily[tag] = ss_days

        # Verify on first changed day (same overnight state as V2!) that Python reference matches C++ telemetry EXACTLY!
        first_chg_idx = next((i for i, r in enumerate(accounts[w2_n]) if r["hl"]["changed"] > 0.5), None)
        first_day_parity = {"has_changed_day": first_chg_idx is not None}
        if first_chg_idx is not None:
            cpp_z = accounts[w2_n][first_chg_idx]["hl"]
            py_z = ss_days[first_chg_idx]
            require(
                int(cpp_z["h_added_lots"]) == py_z["h_added_lots"]
                and int(cpp_z["n_net_cut_lots"]) == py_z["n_net_cut_lots"]
                and abs(cpp_z["h_added_reserved_yuan"] - py_z["h_added_reserved_yuan"]) < 1e-4
                and abs(cpp_z["w2_tail_reserved_yuan"] - py_z["w2_tail_reserved_yuan"]) < 1e-4,
                f"first changed day C++ vs Python parity mismatch {tag} day {first_chg_idx}: cpp={cpp_z} py={py_z}",
            )
            first_day_parity.update({
                "first_changed_date": dates[first_chg_idx],
                "day_idx": first_chg_idx,
                "cpp_h_added_lots": int(cpp_z["h_added_lots"]),
                "py_h_added_lots": py_z["h_added_lots"],
                "abs_h_added_res_err": abs(cpp_z["h_added_reserved_yuan"] - py_z["h_added_reserved_yuan"]),
            })

        # Inductive proof check if 0 changed days across full 308d
        total_changed_days = int(sum(1 for r in accounts[w2_n] if r["hl"]["changed"] > 0.5))
        inductive_v2_identity = None
        if total_changed_days == 0:
            max_nav_d = max(abs(accounts[w2_n][i]["nav"] - accounts[v2_n][i]["nav"]) for i in range(n))
            max_ex_d = max(abs(accounts[w2_n][i]["ex_bp"] - accounts[v2_n][i]["ex_bp"]) for i in range(n))
            require(max_nav_d < 1e-7 and max_ex_d < 1e-9, f"zero-change arm drifted from V2 {tag}")
            inductive_v2_identity = {"zero_transfer_all_308d": True, "max_nav_diff": max_nav_d, "max_ex_bp_diff": max_ex_d}

        hl_tel_slices = {sk: summarize_hl_telemetry(accounts[w2_n], m) for sk, m in slices.items()}
        ss_v2path_slices = {}
        for sk, m in slices.items():
            sub_ss = [ss_days[i] for i, ok in enumerate(m) if ok]
            ss_v2path_slices[sk] = {
                "sessions": len(sub_ss),
                "changed_days": sum(1 for z in sub_ss if z["changed"]),
                "theoretical_supply_yuan_sum": sum(z["theoretical_supply_yuan"] for z in sub_ss),
                "h_added_lots_sum": sum(z["h_added_lots"] for z in sub_ss),
                "h_added_reserved_yuan_sum": sum(z["h_added_reserved_yuan"] for z in sub_ss),
                "n_net_cut_lots_sum": sum(z["n_net_cut_lots"] for z in sub_ss),
                "unspent_cell_residual_yuan_sum": sum(z["unspent_cell_residual_yuan"] for z in sub_ss),
            }

        # Profiles for W2 (plus compact slice profiles for V2 & U2 for self-contained reference)
        profiles = {}
        for short, arm in (("W2", w2_n), ("V2", v2_n), ("U2", u2_n)):
            arr = accounts[arm]
            by_slice = {}
            for sk, m in slices.items():
                sub = [r for r, ok in zip(arr, m) if ok]
                sd = [d for d, ok in zip(dates, m) if ok]
                cum_ex, mdd_ex = max_drawdown_from_returns([r["ex_bp"] / 1e4 for r in sub])
                _cn, mdd_nav = max_drawdown_from_returns([r["net_bp"] / 1e4 for r in sub])
                by_slice[sk] = {
                    "ex_0tick": series_stats([r["ex_bp"] for r in sub], sd),
                    "net_0tick": series_stats([r["net_bp"] for r in sub], sd),
                    "ex_all_1_0tick": series_stats([r["ex_bp"] - r["all_tick1_fee_bp"] for r in sub], sd),
                    "ex_t0_1_0tick": series_stats([r["ex_bp"] - r["t0_tick1_fee_bp"] for r in sub], sd),
                    "cum_ex_excess": cum_ex,
                    "ex_max_drawdown": mdd_ex,
                    "nav_max_drawdown": mdd_nav,
                    "components_bp_mean": {
                        "t0_direct": fmean(r["direct_bp"] for r in sub),
                        "t0_carry": fmean(r["carry_bp"] for r in sub),
                        "t0_total": fmean(r["t0_bp"] for r in sub),
                        "base_alpha": fmean(r["base_alpha_bp"] for r in sub),
                        "cash_drag": fmean(r["cash_drag_bp"] for r in sub),
                        "im_beta": fmean(r["im_beta_bp"] for r in sub),
                        "im_basis": fmean(r["im_basis_bp"] for r in sub),
                    },
                    "entry_buy_ex_fee_yuan_sum": sum(r["entry_buy"] for r in sub),
                    "exit_sell_ex_fee_yuan_sum": sum(r["exit_sell"] for r in sub),
                    "buy_spent_fee_incl_yuan_sum": sum(r["buy_spent"] for r in sub),
                    "head_paid_fee_incl_yuan_sum": sum(r["head_paid_fee_incl"] for r in sub),
                    "tail_paid_fee_incl_yuan_sum": sum(r["tail_paid_fee_incl"] for r in sub),
                    "tail_pos_orders_sum": int(sum(r["tail_pos_orders_cnt"] for r in sub)),
                    "tail_fills_sum": int(sum(r["tail_fills_cnt"] for r in sub)),
                    "base_buy_ex_fee_yuan_sum": sum(r["base_buy"] for r in sub),
                    "base_sell_ex_fee_yuan_sum": sum(r["base_sell"] for r in sub),
                    "t0_same_day_fee_yuan_sum": sum(r["t0_sameday_fee_yuan"] for r in sub),
                    "t0_carry_fee_yuan_sum": sum(r["t0_carry_fee_yuan"] for r in sub),
                    "t0_unclosed_buy_fee_yuan_sum": sum(r["t0_unclosed_buy_fee_yuan"] for r in sub),
                    "t0_cash_fee_yuan_sum": sum(r["t0_cash_fee_yuan"] for r in sub),
                    "base_fee_yuan_sum": sum(r["base_fee"] for r in sub),
                    "future_fee_yuan_sum": sum(r["future_fee"] for r in sub),
                    "impact_yuan_sum": sum(r["impact"] for r in sub),
                    "t0_tick1_fee_bp_mean": fmean(r["t0_tick1_fee_bp"] for r in sub),
                    "all_equity_tick1_fee_bp_mean": fmean(r["all_tick1_fee_bp"] for r in sub),
                }
            lb = lot_summaries[arm]
            profiles[short] = {
                "arm_name": arm,
                "by_slice": by_slice,
                "full_lot_breadth_all": lb["all"],
                "full_lot_breadth_head": lb["head"],
                "full_lot_breadth_tail": lb["tail"],
                "terminal_unclosed_lots": lb["terminal_unclosed_lots"],
                "unattributable_residual_yuan": lb["unattributable_residual_yuan"],
                "fee_split_conservation": lb["fee_split_conservation"],
            }

        contrasts = {
            "primary_W2_minus_V2": compute_dual_stress_contrast(accounts, w2_n, v2_n, dates, slices),
            "aux_W2_minus_U2": compute_dual_stress_contrast(accounts, w2_n, u2_n, dates, slices),
        }
        drift_vs_v2 = compute_continuous_head_drift(accounts[w2_n], accounts[v2_n], lot_summaries[w2_n], lot_summaries[v2_n])
        attr_vs_v2 = compute_ex_post_stock_attribution(stock_maps[v2_n], stock_maps[w2_n])
        attr_vs_u2 = compute_ex_post_stock_attribution(stock_maps[u2_n], stock_maps[w2_n])

        scales_out[tag] = {
            "capital_yuan": cap,
            "first_changed_day_cpp_vs_py_parity": first_day_parity,
            "inductive_v2_identity": inductive_v2_identity,
            "v2_path_same_state_reallocation": ss_v2path_slices,
            "w2_continuous_reallocation": hl_tel_slices,
            "continuous_drift_W2_vs_V2": drift_vs_v2,
            "ex_post_stock_attribution_W2_vs_V2": attr_vs_v2,
            "ex_post_stock_attribution_W2_vs_U2": attr_vs_u2,
            "profiles": profiles,
            "contrasts": contrasts,
        }

    # 5. Strictly anonymous compact incremental daily CSV (W2 columns + paired W2-V2 / W2-U2 diffs; old tables referenced!)
    csv_info = None
    if out_csv is not None:
        out_csv_path = Path(out_csv)
        gz_path = Path(str(out_csv_path) + ".gz")
        fieldnames = [
            "date", "month", "day_idx",
            "in_warmup_20", "in_ready_288", "in_first_ready_134", "in_second_154", "in_old_last60",
            "index2000_bp",
        ]
        for tag, _ in ALL_SCALES:
            p = f"s{tag}_W2"
            fieldnames.extend([
                f"{p}_prev_nav", f"{p}_nav", f"{p}_ex_bp", f"{p}_net_bp",
                f"{p}_t0_direct_bp", f"{p}_t0_carry_bp", f"{p}_base_alpha_bp", f"{p}_cash_drag_bp",
                f"{p}_im_beta_bp", f"{p}_im_basis_bp",
                f"{p}_t0_tick1_bp", f"{p}_all_tick1_bp",
                f"{p}_entry_buy", f"{p}_base_buy", f"{p}_base_sell",
                f"{p}_sd_fee", f"{p}_cy_fee", f"{p}_base_fee",
                f"{p}_tail_pos_ord", f"{p}_tail_fills",
                f"{p}_ready", f"{p}_chg", f"{p}_act_cells",
                f"{p}_th_sup", f"{p}_h_add_res", f"{p}_n_cut_res", f"{p}_unspent_res",
                f"{p}_h_add_lots", f"{p}_n_cut_lots",
                f"s{tag}_ss_h_add_lots", f"s{tag}_ss_h_add_res",
                f"s{tag}_W2_V2_ex0_bp", f"s{tag}_W2_V2_all1t_bp", f"s{tag}_W2_V2_t0_1t_bp",
                f"s{tag}_W2_U2_ex0_bp", f"s{tag}_W2_U2_all1t_bp", f"s{tag}_W2_U2_t0_1t_bp",
            ])

        def _f(val, nd=6):
            return f"{val:.{nd}f}"

        with out_csv_path.open("wt", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for i, d in enumerate(dates):
                row_out = {
                    "date": d, "month": d[:7], "day_idx": i,
                    "in_warmup_20": int(i < 20),
                    "in_ready_288": int(i >= 20),
                    "in_first_ready_134": int(20 <= i < 154),
                    "in_second_154": int(i >= 154),
                    "in_old_last60": int(i >= 248),
                    "index2000_bp": _f(accounts[w2_arm_name("100m")][i]["index2000"] * 1e4, 6),
                }
                for tag, _ in ALL_SCALES:
                    u2_n, v2_n, w2_n = u2_arm_name(tag), v2_arm_name(tag), w2_arm_name(tag)
                    ru, rv, rw = accounts[u2_n][i], accounts[v2_n][i], accounts[w2_n][i]
                    hl = rw["hl"]
                    ss = v2path_same_state_daily[tag][i]
                    p = f"s{tag}_W2"
                    dv_ex0 = rw["ex_bp"] - rv["ex_bp"]
                    dv_all1 = dv_ex0 - (rw["all_tick1_fee_bp"] - rv["all_tick1_fee_bp"])
                    dv_t01 = dv_ex0 - (rw["t0_tick1_fee_bp"] - rv["t0_tick1_fee_bp"])
                    du_ex0 = rw["ex_bp"] - ru["ex_bp"]
                    du_all1 = du_ex0 - (rw["all_tick1_fee_bp"] - ru["all_tick1_fee_bp"])
                    du_t01 = du_ex0 - (rw["t0_tick1_fee_bp"] - ru["t0_tick1_fee_bp"])
                    row_out.update({
                        f"{p}_prev_nav": _f(rw["prev_nav"], 2), f"{p}_nav": _f(rw["nav"], 2),
                        f"{p}_ex_bp": _f(rw["ex_bp"], 6), f"{p}_net_bp": _f(rw["net_bp"], 6),
                        f"{p}_t0_direct_bp": _f(rw["direct_bp"], 6), f"{p}_t0_carry_bp": _f(rw["carry_bp"], 6),
                        f"{p}_base_alpha_bp": _f(rw["base_alpha_bp"], 6), f"{p}_cash_drag_bp": _f(rw["cash_drag_bp"], 6),
                        f"{p}_im_beta_bp": _f(rw["im_beta_bp"], 6), f"{p}_im_basis_bp": _f(rw["im_basis_bp"], 6),
                        f"{p}_t0_tick1_bp": _f(rw["t0_tick1_fee_bp"], 6), f"{p}_all_tick1_bp": _f(rw["all_tick1_fee_bp"], 6),
                        f"{p}_entry_buy": _f(rw["entry_buy"], 2), f"{p}_base_buy": _f(rw["base_buy"], 2), f"{p}_base_sell": _f(rw["base_sell"], 2),
                        f"{p}_sd_fee": _f(rw["t0_sameday_fee_yuan"], 4), f"{p}_cy_fee": _f(rw["t0_carry_fee_yuan"], 4), f"{p}_base_fee": _f(rw["base_fee"], 4),
                        f"{p}_tail_pos_ord": int(rw["tail_pos_orders_cnt"]), f"{p}_tail_fills": int(rw["tail_fills_cnt"]),
                        f"{p}_ready": int(hl["ready"]), f"{p}_chg": int(hl["changed"]), f"{p}_act_cells": int(hl["active_cells"]),
                        f"{p}_th_sup": _f(hl["theoretical_supply_yuan"], 2),
                        f"{p}_h_add_res": _f(hl["h_added_reserved_yuan"], 2),
                        f"{p}_n_cut_res": _f(hl["n_net_cut_reserved_yuan"], 2),
                        f"{p}_unspent_res": _f(hl["unspent_cell_residual_yuan"], 2),
                        f"{p}_h_add_lots": int(hl["h_added_lots"]), f"{p}_n_cut_lots": int(hl["n_net_cut_lots"]),
                        f"s{tag}_ss_h_add_lots": int(ss["h_added_lots"]),
                        f"s{tag}_ss_h_add_res": _f(ss["h_added_reserved_yuan"], 2),
                        f"s{tag}_W2_V2_ex0_bp": _f(dv_ex0, 6), f"s{tag}_W2_V2_all1t_bp": _f(dv_all1, 6), f"s{tag}_W2_V2_t0_1t_bp": _f(dv_t01, 6),
                        f"s{tag}_W2_U2_ex0_bp": _f(du_ex0, 6), f"s{tag}_W2_U2_all1t_bp": _f(du_all1, 6), f"s{tag}_W2_U2_t0_1t_bp": _f(du_t01, 6),
                    })
                w.writerow(row_out)
        csv_info = write_lossless_gzip(out_csv_path, gz_path)

    report = {
        "schema": "historylot-v23-report",
        "mode": mode,
        "sessions": n,
        "capitals_yuan": [cap for _, cap in ALL_SCALES],
        "non_independence_and_scope_notice": {
            "shared_dates_not_independent": "All 4 capital tiers share the exact same 308 trading dates; MUST NOT be treated as independent samples.",
            "no_tuning_no_scale_selection": True,
            "fee_split_note": "Same-day open+close T0 fees and carried (T+k) T0 fees are separated proportionally from FIFO lots and verified to sum exactly to cash.csv T0 fees (zero double-counting).",
            "stress_note": "Dual +1 tick/leg stress (all_equity_incl_base and t0_two_leg) is strictly sensitivity analysis; no double-deduction against existing fee/impact.",
        },
        "verification": {
            "d5_independent_audit_historylot_4arms": hl_audit,
            "reused_v21_roomtail_11files_shas_verified": rt_shas,
            "reused_v20_cashroom_10files_shas_verified": cr_shas,
            "pilot_prefix_parity_12files": prefix_parity,
            "warmup_first_20d_v2_parity": warmup_parity,
            "orders_physical_share_and_fee_audit": {
                "newly_simulated_4arms_W2": audit_w2,
                "reused_v21_V2_4arms": audit_v2,
                "reused_v20_U2_4arms": audit_u2,
                "total_price_anomalies": total_anomalies,
                "total_unattributable_events": total_unattr,
            },
        },
        "scales": scales_out,
        "daily_csv_export": csv_info,
    }
    Path(out_json).write_text(json.dumps(report, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        summary = {"mode": mode, "sessions": n, "anomalies": total_anomalies, "unattributable": total_unattr}
        for tag, _ in ALL_SCALES:
            sc = scales_out[tag]
            c288 = sc["contrasts"]["primary_W2_minus_V2"]["ready_288"]
            c308 = sc["contrasts"]["primary_W2_minus_V2"]["dev_308"]
            c134 = sc["contrasts"]["primary_W2_minus_V2"]["first_ready_134"]
            c154 = sc["contrasts"]["primary_W2_minus_V2"]["second_154"]
            u288 = sc["contrasts"]["aux_W2_minus_U2"]["ready_288"]
            ht = sc["w2_continuous_reallocation"]["ready_288"]
            summary[tag] = {
                "chg_days": ht["changed_days"],
                "h_add_lots": ht["h_added_lots_sum"],
                "h_add_res_w": round(ht["h_added_reserved_fee_incl_yuan_sum"] / 1e4, 2),
                "unspent_w": round(ht["unspent_cell_residual_fee_incl_yuan_sum"] / 1e4, 2),
                "W2_V2_288_ex0": round(c288["ex_0tick"]["mean_bp"], 4),
                "W2_V2_288_t0": round(c288["ex_0tick"]["t_hac5"], 2) if c288["ex_0tick"]["t_hac5"] is not None else None,
                "W2_V2_288_all1t": round(c288["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
                "W2_V2_288_t1": round(c288["all_equity_incl_base_stress"]["ex_1_0tick"]["t_hac5"], 2) if c288["all_equity_incl_base_stress"]["ex_1_0tick"]["t_hac5"] is not None else None,
                "W2_V2_134_ex0": round(c134["ex_0tick"]["mean_bp"], 4),
                "W2_V2_154_ex0": round(c154["ex_0tick"]["mean_bp"], 4),
                "W2_V2_308_ex0": round(c308["ex_0tick"]["mean_bp"], 4),
                "W2_U2_288_ex0": round(u288["ex_0tick"]["mean_bp"], 4),
                "W2_U2_288_all1t": round(u288["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
            }
        summary["csv_gz_bytes"] = csv_info["gzip_bytes"] if csv_info else None
        summary["report_json_bytes"] = Path(out_json).stat().st_size
        print(json.dumps(summary, indent=2))
    else:
        print(json.dumps({"mode": mode, "sessions": n, "pilot_verified": True, "anomalies": total_anomalies}))


if __name__ == "__main__":
    hl_root = Path(sys.argv[1])
    work_ro = Path(sys.argv[2])
    rt_root = Path(sys.argv[3])
    cr_root = Path(sys.argv[4])
    mode = sys.argv[5]
    out_json = Path(sys.argv[6])
    out_csv = Path(sys.argv[7]) if len(sys.argv) > 7 and sys.argv[7] != "-" else None
    pilot_root = Path(sys.argv[8]) if len(sys.argv) > 8 else None
    build_report(hl_root, work_ro, rt_root, cr_root, mode, out_json, out_csv, pilot_root)
