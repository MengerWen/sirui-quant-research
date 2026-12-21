"""[roomtail] v21 隔离尾部臂 V2（U2 头部逐位不变 + 3% 剩余闲钱向 2%-5% 尾部按 F 规则补手）完整审计、v20 U2 验签复用、尾部逐笔净利与独有新股/净正股数变化事后归因、双口径压力及无损 gzip 匿名日表。"""
from collections import Counter, defaultdict
import csv
from itertools import zip_longest
import json
from pathlib import Path
from statistics import fmean
import sys

from cashfive_report import strip_private
from cashroom_report import load_cr_telemetry, u2_arm_name
from exitcapacity_report import (
    max_drawdown_from_returns,
    series_stats,
    slice_masks,
)
from headcash_report import EPS, summarize_head_constraint, verify_sha_map
from lotrestore_report import compute_continuous_head_drift, load_lr_telemetry
from reservefirst_report import compute_dual_stress_contrast, load_rf_telemetry
from restorescale_report import load_arms_with_caps, write_lossless_gzip
from roomtail_grid import ALL_SCALES
from tickstress_report import (
    BUY_FEE,
    SELL_FEE,
    TICK_YUAN as TICK_SIZE,
    read_projection_factors_and_limits,
)
from verify import key, read, require

TINY = 1.0e-9

EXPECTED_CASHROOM_SHAS = {
    "pilot": {
        "daily.csv": "664d1982efdadd6559f84892222135c8c14f5541cee581e31de7134c07cb9312",
        "daily.csv.cash.csv": "c8cac31fd921a2c4e4695d21c7637971bf77f87fbf9d10f406e261c2573619bd",
        "daily.csv.cashroom.csv": "c4f1d83fe669d6828f5eaf9e48c60adca2cd3371547455ef7edf6fa8d5456326",
        "daily.csv.d5.csv": "0036bfd03751c58a5338122fdc3a070ff6d4e4980521e78e00beb2d3c081ff42",
        "daily.csv.headfirst.csv": "f6fcc8829e97b59b76c0e76dd0b2358fd36a96f4b51cf62794a130716d1af4d0",
        "daily.csv.lotrestore.csv": "8fbcfc93ddb782a3b0d8800229ca2fd9c338c07677a69eeef06f06a7e2f6cc8f",
        "daily.csv.orders.csv": "28e3f48f8c542d6bc99d4b807883b54242061e1cddbc4ee7e9b49f33683366af",
        "daily.csv.reservefirst.csv": "e31b4a88471d52fd4a66b0ee01a1cf07eecfb5e2adc9ae047fbbb0ae263170e3",
        "daily.csv.sales.csv": "09e8a84fe712cd05e71c9cb6dc1489954436eea674d00bf36c69cf8ab4f9bf4b",
        "daily.csv.slots.csv": "7c994f515a2f1cdef1cf479f5cb46fbe8947f72032de097d5c9a8f525f983ea2",
    },
    "full": {
        "daily.csv": "cbf523be49cd69070f153e5e204b1041be5e8b9c667eaa46422290bf1108b9e5",
        "daily.csv.cash.csv": "e48be3c8635efce5cf359582524604b223df4d6e3c3599f4e20926122e957945",
        "daily.csv.cashroom.csv": "2d0c600b5b140d2e55aebae1efca6da1899663a87f994f9c9c13204560f91e9e",
        "daily.csv.d5.csv": "07e6ba7f04d16eea087c99b43569fd6b2c5ac3adc97c8622027d2ee8efc4ee3f",
        "daily.csv.headfirst.csv": "32c9fcc74139c6b38e2882a6ee80860d0683b81807f481fe0b47dba5a62349ff",
        "daily.csv.lotrestore.csv": "5acde854c99a17c9f70f11d43d53b4af4d20e50c75bdcec6dd6dbfec85029582",
        "daily.csv.orders.csv": "37cf8334c01a7d27524770055658ab8fc5c770bbe40736688aacb6d1d045cd19",
        "daily.csv.reservefirst.csv": "2b462470640b3435488900e74523081b6a7e89d805c10e42348d4268a4d190dc",
        "daily.csv.sales.csv": "d9d59175acd05f0c06b4f2f644ebfed2b561eda09e3ba86ecaa40e73dd1bea9f",
        "daily.csv.slots.csv": "420b702eaa716501555da41bd17384684368eea728d4a47b2b49edd2ebd39792",
    },
}

EXPECTED_U2_PATH_TAIL_CAPS_FULL = {
    "20m": (72683488.85, 306),
    "30m": (103847649.76, 303),
    "50m": (93491831.32, 267),
    "100m": (10369335.20, 15),
}


def v2_arm_name(tag):
    return f"roomtailV2_p5_c2_{tag}"


def verify_pilot_prefix_11files(full_root, pilot_root):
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
    require(len(matched) == 11, f"expected 11 prefix ledger files (incl. roomtail.csv), got {len(matched)}")
    return matched


def load_rt_telemetry(rt_root):
    out = {}
    for r in read(rt_root / "daily.csv.roomtail.csv"):
        out[key(r)] = {c: (v if c in ("date", "arm") else float(v)) for c, v in r.items()}
    return out


def audit_arms_with_per_stock_maps(root, arm_cap_map, accounts, proj_by_date):
    """Multi-capital order/cash/lot audit returning BOTH standard summaries AND internal per-stock PnL maps (NEVER exported with IDs!)."""
    daily = {}
    for arm in arm_cap_map:
        for r in accounts[arm]:
            daily[r["date"], arm] = r
            r["t0_tick1_fee_yuan"] = 0.0
            r["t0_tick1_px_yuan"] = 0.0
            r["t0_bp1_fee_yuan"] = 0.0
            r["all_tick1_fee_yuan"] = 0.0
            r["all_bp1_fee_yuan"] = 0.0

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
        if raw > 0:
            order_counts["orders"] += 1
            order_counts[("repair", "reduce", "build", "active")[kind]] += 1
        if filled > 0:
            order_counts["filled"] += 1
            w0_kinds[k].append((i, int(buy), kind, int(order["head"]), filled, flow))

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
        r["t0_tick1_fee_yuan"] += t1_fee
        r["t0_tick1_px_yuan"] += t1_px
        r["t0_bp1_fee_yuan"] += b1_fee

        if buy == 1:
            require(w == 0, f"unexpected buy outside w=0 {k}")
            open_lots[arm][pid].append({
                "open_date": d,
                "pid": pid,
                "head": head_flag,
                "qty_rem": qty,
                "entry_yuan": val,
                "entry_flow": -val - fee,
                "exit_flow": 0.0,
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
                frac = take / qty
                lot["exit_flow"] += (val - fee) * frac
                lot["tick1_fee_yuan"] += t1_fee * frac
                lot["bp1_fee_yuan"] += b1_fee * frac
                if d != lot["open_date"]:
                    lot["carried"] = True
                lot["qty_rem"] -= take
                rem -= take
                if lot["qty_rem"] <= 1e-10:
                    closed_lots[arm].append(lot)
                    q.pop(0)

    for k, lst in w0_kinds.items():
        require(w0_pos[k] == len(lst), f"unconsumed w0 orders {k}")

    lot_summaries = {}
    stock_maps = {}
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
        lots_all = closed_lots[arm]
        ledger_t0_yuan = sum(r["positive_direct"] + r["buy_carry"] for r in arr)
        lots_pnl_yuan = sum(l["entry_flow"] + l["exit_flow"] for l in lots_all)
        if not unclosed:
            require(abs(lots_pnl_yuan - ledger_t0_yuan) < 1e-4, f"lot PnL mismatch {arm}")

        def _agg(sub_lots):
            by_0, by_05, by_10, by_bp1 = defaultdict(float), defaultdict(float), defaultdict(float), defaultdict(float)
            entry_sum = t1_sum = b1_sum = 0.0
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
                "pnl_0_yuan": p0_tot,
                "ret_on_entry_bp": (p0_tot / entry_sum * 1e4) if entry_sum > 0 else 0.0,
                "tick1_fee_yuan": t1_sum,
                "bp1_fee_yuan": b1_sum,
                "breakeven_ticks_per_leg": (p0_tot / t1_sum) if t1_sum > 0 else None,
                "breakeven_bp_per_leg": (p0_tot / b1_sum) if b1_sum > 0 else None,
                "breadth_0": _br(by_0),
                "breadth_tick0_5": _br(by_05),
                "breadth_tick1_0": _br(by_10),
                "breadth_bp1_0": _br(by_bp1),
            }
            return card, {"0": dict(by_0), "0.5t": dict(by_05), "1.0t": dict(by_10), "1bp": dict(by_bp1), "lots": sub_lots}

        all_card, all_maps = _agg(lots_all)
        head_card, head_maps = _agg([l for l in lots_all if l["head"]])
        tail_card, tail_maps = _agg([l for l in lots_all if not l["head"]])
        lot_summaries[arm] = {
            "all": all_card,
            "head": head_card,
            "tail": tail_card,
            "terminal_unclosed_lots": len(unclosed),
            "ledger_t0_yuan": ledger_t0_yuan,
            "unattributable_residual_yuan": abs(lots_pnl_yuan - ledger_t0_yuan),
        }
        stock_maps[arm] = {"all": all_maps, "head": head_maps, "tail": tail_maps}

    audit_info = {
        "order_counts": dict(order_counts),
        "max_over_reserved_yuan": max_over_yuan,
        "t0_events_total": t0_events,
        "base_events_total": base_events,
        "max_w0_physical_share_err": max_w0_raw_err,
        "max_fee_err_yuan": max_fee_err,
        "max_nonint_physical_share_err": max_nonint_err,
        "price_anomalies": price_anomalies,
        "unattributable_events": unattributable,
    }
    return audit_info, lot_summaries, stock_maps


def compute_ex_post_stock_attribution(u2_maps, v2_maps):
    """Strictly anonymous ex-post unique-stock & net-positive stock delta attribution (V2 vs U2)."""
    u2_pids = set(u2_maps["all"]["0"].keys())
    v2_all_pids = set(v2_maps["all"]["0"].keys())
    v2_tail_pids = set(v2_maps["tail"]["0"].keys())
    unique_new_pids = v2_all_pids - u2_pids
    overlap_tail_pids = v2_tail_pids & u2_pids

    def _subset_lot_stats(lots_list, pid_set):
        sub = [l for l in lots_list if l["pid"] in pid_set]
        entry = sum(l["entry_yuan"] for l in sub)
        carried = sum(1 for l in sub if l["carried"])
        by_s = {k: defaultdict(float) for k in ("0", "0.5t", "1.0t", "1bp")}
        for l in sub:
            p0 = l["entry_flow"] + l["exit_flow"]
            t1, b1 = l["tick1_fee_yuan"], l["bp1_fee_yuan"]
            pid = l["pid"]
            by_s["0"][pid] += p0
            by_s["0.5t"][pid] += p0 - 0.5 * t1
            by_s["1.0t"][pid] += p0 - t1
            by_s["1bp"][pid] += p0 - b1
        out = {"distinct_stocks": len(pid_set), "n_lots": len(sub), "carried_lots": carried, "entry_yuan_ex_fee": entry}
        for k, dm in by_s.items():
            pos = sum(1 for v in dm.values() if v > 0.0)
            neg = sum(1 for v in dm.values() if v < 0.0)
            out[f"net_pnl_{k}_yuan"] = sum(dm.values())
            out[f"pos_stocks_{k}"] = pos
            out[f"neg_stocks_{k}"] = neg
        return out

    deltas = {}
    for k in ("0", "0.5t", "1.0t", "1bp"):
        um = u2_maps["all"][k]
        vm = v2_maps["all"][k]
        u_pos = {pid for pid, val in um.items() if val > 0.0}
        v_pos = {pid for pid, val in vm.items() if val > 0.0}
        new_pos = len(v_pos & unique_new_pids)
        flipped_neg_to_pos = len((v_pos - u_pos) - unique_new_pids)
        flipped_pos_to_neg = len(u_pos - v_pos)
        delta_pos = len(v_pos) - len(u_pos)
        require(delta_pos == (new_pos + flipped_neg_to_pos) - flipped_pos_to_neg, f"net_pos delta conservation {k}")
        deltas[k] = {
            "u2_distinct": len(um),
            "v2_distinct": len(vm),
            "delta_distinct": len(vm) - len(um),
            "u2_net_pos": len(u_pos),
            "v2_net_pos": len(v_pos),
            "delta_net_pos": delta_pos,
            "added_via_unique_new_stock_pos": new_pos,
            "flipped_existing_neg_to_pos": flipped_neg_to_pos,
            "flipped_existing_pos_to_neg": flipped_pos_to_neg,
        }

    return {
        "ex_post_attribution_only": True,
        "unique_new_stocks_only_in_v2_not_u2": _subset_lot_stats(v2_maps["all"]["lots"], unique_new_pids),
        "overlap_v2_tail_stocks_also_in_u2": _subset_lot_stats(v2_maps["tail"]["lots"], overlap_tail_pids),
        "cumulative_net_positive_stock_deltas": deltas,
    }


def verify_and_summarize_v2_telemetry(v2_arr, mask):
    sub = [r for r, ok in zip(v2_arr, mask) if ok]
    max_err_extra = max_err_res = max_over_extra = max_over_cap3 = max_over_free = 0.0
    over_res_sum = 0
    extra_pos_days = tail_pos_days = zero_tail_days = extra_pos_sublot_zero_days = 0

    for r in sub:
        z = r["rt"]
        exp_extra = max(0.0, min(z["cap3_yuan"], z["uncapped_free_after_base_yuan"]) - max(z["target2_yuan"], z["orig_head_cap_yuan"]))
        max_err_extra = max(max_err_extra, abs(z["tail_extra_cap_yuan"] - exp_extra))
        max_err_res = max(max_err_res, abs(z["tail_reserved_yuan"] - (z["tail_init_reserved_yuan"] + z["tail_added_reserved_yuan"])))
        max_over_extra = max(max_over_extra, z["tail_reserved_yuan"] - z["tail_extra_cap_yuan"])
        max_over_cap3 = max(max_over_cap3, (z["u2_head_reserved_yuan"] + z["tail_reserved_yuan"]) - z["cap3_yuan"])
        max_over_free = max(max_over_free, (z["p2_base_cash_yuan"] + z["u2_head_reserved_yuan"] + z["tail_reserved_yuan"]) - z["free_cash_yuan"])
        over_res_sum += int(z["active_over_reserved"])
        if int(z["tail_extra_pos"]) == 1:
            extra_pos_days += 1
            if int(z["tail_orders_positive"]) == 1:
                tail_pos_days += 1
            else:
                zero_tail_days += 1
                extra_pos_sublot_zero_days += 1
        else:
            zero_tail_days += 1
            require(int(z["tail_total_lots"]) == 0 and z["tail_reserved_yuan"] == 0.0, f"zero extra emitted tail {r['date']}")

    require(max_err_extra < 1e-4 and max_err_res < 1e-4, f"extra/res err {max_err_extra} {max_err_res}")
    require(max_over_extra <= 1e-5 and max_over_cap3 <= 1e-5 and max_over_free <= 1e-5 and over_res_sum == 0, "V2 cap violated")

    return {
        "sessions": len(sub),
        "tail_extra_positive_days": extra_pos_days,
        "tail_orders_positive_days": tail_pos_days,
        "tail_zero_order_days": zero_tail_days,
        "extra_pos_but_sublot_zero_days": extra_pos_sublot_zero_days,
        "tail_extra_cap_fee_incl_yuan_sum": sum(r["rt"]["tail_extra_cap_yuan"] for r in sub),
        "tail_cap_fee_incl_yuan_sum": sum(r["rt"]["tail_cap_yuan"] for r in sub),
        "tail_init_reserved_fee_incl_yuan_sum": sum(r["rt"]["tail_init_reserved_yuan"] for r in sub),
        "tail_added_reserved_fee_incl_yuan_sum": sum(r["rt"]["tail_added_reserved_yuan"] for r in sub),
        "tail_reserved_fee_incl_yuan_sum": sum(r["rt"]["tail_reserved_yuan"] for r in sub),
        "tail_remaining_slack_fee_incl_yuan_sum": sum(r["rt"]["tail_remaining_slack_yuan"] for r in sub),
        "u2_head_round_slack_unused_fee_incl_yuan_sum": sum(r["rt"]["u2_head_round_slack_unused_yuan"] for r in sub),
        "tail_init_lots_sum": int(sum(r["rt"]["tail_init_lots"] for r in sub)),
        "tail_added_lots_sum": int(sum(r["rt"]["tail_added_lots"] for r in sub)),
        "tail_total_lots_sum": int(sum(r["rt"]["tail_total_lots"] for r in sub)),
        "tail_orders_sum": int(sum(r["rt"]["tail_orders"] for r in sub)),
        "identity_max_abs_errors": {
            "tail_extra_cap_formula": max_err_extra,
            "tail_res_eq_init_plus_added": max_err_res,
            "max_over_tail_extra_cap_yuan": max_over_extra,
            "max_over_cap3_yuan": max_over_cap3,
            "max_over_free_cash_yuan": max_over_free,
            "active_over_reserved_sum": over_res_sum,
        },
    }


def build_report(rt_root, work_ro, cashroom_root, mode, out_json, out_csv=None, pilot_root=None):
    rt_audit = json.loads((rt_root / "d5a-metrics.json").read_bytes())["audit"]
    require(rt_audit["accounts"] == 4, "roomtail run grid has 4 V2 accounts")

    # 1. Verify ALL 10 v20 cashroom SHAs (U2 all 4 scales) & 11-file pilot prefix parity!
    cr_shas = verify_sha_map(cashroom_root, EXPECTED_CASHROOM_SHAS[mode], "cashroom_v20_u2")
    prefix_parity = verify_pilot_prefix_11files(rt_root, pilot_root) if (mode == "full" and pilot_root is not None) else None

    # 2. Load 4 reused U2 accounts + 4 newly simulated V2 accounts
    u2_map = {u2_arm_name(tag): cap for tag, cap in ALL_SCALES}
    v2_map = {v2_arm_name(tag): cap for tag, cap in ALL_SCALES}

    acc_u2 = load_arms_with_caps(cashroom_root, u2_map)
    acc_v2 = load_arms_with_caps(rt_root, v2_map)

    rf_u2, lr_u2, cr_u2 = load_rf_telemetry(cashroom_root), load_lr_telemetry(cashroom_root), load_cr_telemetry(cashroom_root)
    rf_v2, lr_v2, cr_v2, rt_v2 = (
        load_rf_telemetry(rt_root),
        load_lr_telemetry(rt_root),
        load_cr_telemetry(rt_root),
        load_rt_telemetry(rt_root),
    )

    for arm, cap in u2_map.items():
        for r in acc_u2[arm]:
            r["rf"] = rf_u2[r["date"], arm, cap]
            r["lr"] = lr_u2[r["date"], arm, cap]
            r["cr"] = cr_u2[r["date"], arm, cap]
    for arm, cap in v2_map.items():
        for r in acc_v2[arm]:
            r["rf"] = rf_v2[r["date"], arm, cap]
            r["lr"] = lr_v2[r["date"], arm, cap]
            r["cr"] = cr_v2[r["date"], arm, cap]
            r["rt"] = rt_v2[r["date"], arm, cap]

    accounts = {**acc_u2, **acc_v2}
    dates = [r["date"] for r in accounts[u2_arm_name("100m")]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/sessions {mode} {n}")
    for arm, arr in accounts.items():
        require([r["date"] for r in arr] == dates, f"calendar mismatch on {arm}")

    # 3. Single-pass projection read + physical-share, fee, price & lot-breadth audit across all 8 accounts
    n_sz = len((work_ro / "codes.txt").read_text(encoding="utf-8").split())
    factors_list, _refs, lim_dn_list, lim_up_list, _rets = read_projection_factors_and_limits(work_ro, dates, n_sz)
    proj_by_date = {d: (factors_list[i], lim_up_list[i], lim_dn_list[i]) for i, d in enumerate(dates)}

    audit_u2, lots_u2, maps_u2 = audit_arms_with_per_stock_maps(cashroom_root, u2_map, accounts, proj_by_date)
    audit_v2, lots_v2, maps_v2 = audit_arms_with_per_stock_maps(rt_root, v2_map, accounts, proj_by_date)
    lot_summaries = {**lots_u2, **lots_v2}
    stock_maps = {**maps_u2, **maps_v2}
    total_price_anomalies = audit_u2["price_anomalies"] + audit_v2["price_anomalies"]
    total_unattributable = audit_u2["unattributable_events"] + audit_v2["unattributable_events"]
    require(total_price_anomalies == 0 and total_unattributable == 0, "price/unattributable audit failed")

    masks = slice_masks(dates)

    # 4. Per-scale summaries
    scales_out = {}
    u2path_tail_cap_by_scale = {}
    for tag, cap in ALL_SCALES:
        u2_n = u2_arm_name(tag)
        v2_n = v2_arm_name(tag)

        # Verify exact theoretical tail upper bound on reused v20 U2 path!
        u2_th_arr = []
        u2_th_pos = 0
        for r in accounts[u2_n]:
            prev = r["prev_nav"]
            cr = r["cr"]
            uncapped = max(0.0, cr["free_cash_yuan"] - cr["p2_base_cash_yuan"])
            tcap = max(0.0, min(0.03 * prev, uncapped) - max(0.02 * prev, cr["p2_head_cap_yuan"]))
            u2_th_arr.append(tcap)
            if tcap > 1e-6:
                u2_th_pos += 1
        u2path_tail_cap_by_scale[tag] = u2_th_arr
        u2_th_sum = sum(u2_th_arr)
        if mode == "full":
            exp_sum, exp_days = EXPECTED_U2_PATH_TAIL_CAPS_FULL[tag]
            require(abs(u2_th_sum - exp_sum) < 0.015 and u2_th_pos == exp_days, f"{tag} U2-path tail cap mismatch {u2_th_sum:.2f} ({u2_th_pos}d)")

        v2_tel = {sname: verify_and_summarize_v2_telemetry(accounts[v2_n], m) for sname, m in masks.items()}

        profiles = {}
        for short, arm in (("U2", u2_n), ("V2", v2_n)):
            arr = accounts[arm]
            by_slice = {}
            for sname, m in masks.items():
                sub = [r for r, ok in zip(arr, m) if ok]
                sdates = [r["date"] for r in sub]
                mdd_nav, _ = max_drawdown_from_returns([r["ret"] for r in sub])
                mdd_ex, cum_ex = max_drawdown_from_returns([r["ex"] for r in sub])
                by_slice[sname] = {
                    "sessions": len(sub),
                    "opening_nav_mean_yuan": fmean(r["prev_nav"] for r in sub),
                    "ending_nav_last_yuan": sub[-1]["nav"],
                    "ex": series_stats([r["ex_bp"] for r in sub], sdates),
                    "net": series_stats([r["net_bp"] for r in sub], sdates),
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
                        "im_net": fmean(r["im_net_bp"] for r in sub),
                    },
                    "future_contracts_mean": fmean(r["future_contracts"] for r in sub),
                    "opening_cash_ratio_mean": fmean(r["opening_cash_ratio"] for r in sub),
                    "entry_buy_ex_fee_yuan_sum": sum(r["entry_buy"] for r in sub),
                    "exit_sell_ex_fee_yuan_sum": sum(r["exit_sell"] for r in sub),
                    "buy_spent_fee_incl_yuan_sum": sum(r["buy_spent"] for r in sub),
                    "head_paid_fee_incl_yuan_sum": sum(r["head_paid_fee_incl"] for r in sub),
                    "tail_paid_fee_incl_yuan_sum": sum(r["tail_paid_fee_incl"] for r in sub),
                    "tail_orders_sum": int(sum(r["tail_orders"] for r in sub)),
                    "tail_fills_sum": int(sum(r["tail_fills"] for r in sub)),
                    "base_buy_ex_fee_yuan_sum": sum(r["base_buy"] for r in sub),
                    "base_sell_ex_fee_yuan_sum": sum(r["base_sell"] for r in sub),
                    "t0_fee_yuan_sum": sum(r["cost_yuan"] for r in sub),
                    "base_fee_yuan_sum": sum(r["base_fee"] for r in sub),
                    "future_fee_yuan_sum": sum(r["future_fee"] for r in sub),
                    "impact_yuan_sum": sum(r["impact"] for r in sub),
                    "t0_tick1_fee_bp_mean": fmean(r["t0_tick1_fee_bp"] for r in sub),
                    "all_equity_tick1_fee_bp_mean": fmean(r["all_tick1_fee_bp"] for r in sub),
                    "budget_and_head_constraint_fee_incl": summarize_head_constraint(arr, m),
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
            }

        contrasts = {
            "primary_V2_minus_U2": compute_dual_stress_contrast(accounts, v2_n, u2_n, dates, masks),
        }
        drift = compute_continuous_head_drift(accounts[v2_n], accounts[u2_n], lot_summaries[v2_n], lot_summaries[u2_n])
        ex_post_attr = compute_ex_post_stock_attribution(stock_maps[u2_n], stock_maps[v2_n])

        scales_out[tag] = {
            "capital_yuan": cap,
            "u2_source": "reused_readonly_v20_cashroom",
            "u2_path_theoretical_tail_cap": {
                "tail_extra_cap_fee_incl_yuan_sum": u2_th_sum,
                "positive_days": u2_th_pos,
            },
            "v2_continuous_telemetry": v2_tel,
            "continuous_head_drift_V2_vs_U2": drift,
            "ex_post_tail_and_stock_attribution": ex_post_attr,
            "profiles": profiles,
            "contrasts": contrasts,
        }

    # 5. Strictly anonymous compact daily CSV (V2 full columns + minimal U2 pairing cols + V2-U2 contrasts -> <= 1.5 MiB cap!)
    csv_info = None
    if out_csv is not None:
        out_csv_path = Path(out_csv)
        gz_path = Path(str(out_csv_path) + ".gz")
        fieldnames = [
            "date", "month", "day_idx",
            "in_first_154", "in_second_154", "in_dev_ex20_ex924", "in_eval_248", "in_old_last60",
            "index2000_bp",
        ]
        for tag, _cap in ALL_SCALES:
            p = f"s{tag}_V2"
            fieldnames.extend([
                f"s{tag}_u2path_tail_extra_cap_fee_incl",
                f"s{tag}_U2_prev_nav", f"s{tag}_U2_ex_bp", f"s{tag}_U2_t0_tick1_fee_bp", f"s{tag}_U2_all_tick1_fee_bp",
                f"{p}_prev_nav", f"{p}_nav", f"{p}_ex_bp", f"{p}_net_bp",
                f"{p}_t0_direct_bp", f"{p}_t0_carry_bp", f"{p}_base_alpha_bp", f"{p}_cash_drag_bp",
                f"{p}_im_beta_bp", f"{p}_im_basis_bp", f"{p}_future_contracts", f"{p}_opening_cash_ratio",
                f"{p}_p2_base_res_fee_incl", f"{p}_head_cap_fee_incl", f"{p}_head_res_fee_incl",
                f"{p}_tail_extra_cap_fee_incl", f"{p}_tail_cap_fee_incl",
                f"{p}_tail_init_res_fee_incl", f"{p}_tail_added_res_fee_incl", f"{p}_tail_res_fee_incl", f"{p}_tail_rem_slack_fee_incl",
                f"{p}_tail_total_lots", f"{p}_tail_added_lots", f"{p}_tail_orders", f"{p}_tail_fills",
                f"{p}_entry_buy_ex_fee", f"{p}_buy_spent_fee_incl", f"{p}_tail_paid_fee_incl",
                f"{p}_base_buy_ex_fee", f"{p}_base_sell_ex_fee",
                f"{p}_t0_fee_yuan", f"{p}_base_fee_yuan", f"{p}_future_fee_yuan",
                f"{p}_t0_tick1_fee_bp", f"{p}_t0_bp1_fee_bp", f"{p}_all_tick1_fee_bp", f"{p}_all_bp1_fee_bp",
                f"s{tag}_V2_U2_ex0_bp", f"s{tag}_V2_U2_net0_bp",
                f"s{tag}_V2_U2_t0_ex1_0t_bp", f"s{tag}_V2_U2_all_ex0_5t_bp", f"s{tag}_V2_U2_all_ex1_0t_bp", f"s{tag}_V2_U2_all_ex1_0bp_bp",
            ])

        with out_csv_path.open("wt", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for i, d in enumerate(dates):
                row_out = {
                    "date": d, "month": d[:7], "day_idx": i,
                    "in_first_154": int(masks["first_154"][i]) if mode == "full" else 0,
                    "in_second_154": int(masks["second_154"][i]) if mode == "full" else 0,
                    "in_dev_ex20_ex924": int(masks["dev_ex20_ex924"][i]) if mode == "full" else 0,
                    "in_eval_248": int(masks["eval_248"][i]) if mode == "full" else 0,
                    "in_old_last60": int(masks["old_last60"][i]) if mode == "full" else 0,
                    "index2000_bp": accounts[u2_arm_name("100m")][i]["index2000"] * 1e4,
                }
                for tag, _cap in ALL_SCALES:
                    u2_n, v2_n = u2_arm_name(tag), v2_arm_name(tag)
                    ru, rv = accounts[u2_n][i], accounts[v2_n][i]
                    rt = rv["rt"]
                    exd = rv["ex_bp"] - ru["ex_bp"]
                    t0_t1d = rv["t0_tick1_fee_bp"] - ru["t0_tick1_fee_bp"]
                    all_t1d = rv["all_tick1_fee_bp"] - ru["all_tick1_fee_bp"]
                    all_b1d = rv["all_bp1_fee_bp"] - ru["all_bp1_fee_bp"]
                    p = f"s{tag}_V2"
                    row_out.update({
                        f"s{tag}_u2path_tail_extra_cap_fee_incl": u2path_tail_cap_by_scale[tag][i],
                        f"s{tag}_U2_prev_nav": ru["prev_nav"], f"s{tag}_U2_ex_bp": ru["ex_bp"],
                        f"s{tag}_U2_t0_tick1_fee_bp": ru["t0_tick1_fee_bp"], f"s{tag}_U2_all_tick1_fee_bp": ru["all_tick1_fee_bp"],
                        f"{p}_prev_nav": rv["prev_nav"], f"{p}_nav": rv["nav"],
                        f"{p}_ex_bp": rv["ex_bp"], f"{p}_net_bp": rv["net_bp"],
                        f"{p}_t0_direct_bp": rv["direct_bp"], f"{p}_t0_carry_bp": rv["carry_bp"],
                        f"{p}_base_alpha_bp": rv["base_alpha_bp"], f"{p}_cash_drag_bp": rv["cash_drag_bp"],
                        f"{p}_im_beta_bp": rv["im_beta_bp"], f"{p}_im_basis_bp": rv["im_basis_bp"],
                        f"{p}_future_contracts": rv["future_contracts"], f"{p}_opening_cash_ratio": rv["opening_cash_ratio"],
                        f"{p}_p2_base_res_fee_incl": rt["p2_base_cash_yuan"],
                        f"{p}_head_cap_fee_incl": rt["orig_head_cap_yuan"],
                        f"{p}_head_res_fee_incl": rt["u2_head_reserved_yuan"],
                        f"{p}_tail_extra_cap_fee_incl": rt["tail_extra_cap_yuan"],
                        f"{p}_tail_cap_fee_incl": rt["tail_cap_yuan"],
                        f"{p}_tail_init_res_fee_incl": rt["tail_init_reserved_yuan"],
                        f"{p}_tail_added_res_fee_incl": rt["tail_added_reserved_yuan"],
                        f"{p}_tail_res_fee_incl": rt["tail_reserved_yuan"],
                        f"{p}_tail_rem_slack_fee_incl": rt["tail_remaining_slack_yuan"],
                        f"{p}_tail_total_lots": int(rt["tail_total_lots"]),
                        f"{p}_tail_added_lots": int(rt["tail_added_lots"]),
                        f"{p}_tail_orders": int(rt["tail_orders"]),
                        f"{p}_tail_fills": rv["tail_fills"],
                        f"{p}_entry_buy_ex_fee": rv["entry_buy"], f"{p}_buy_spent_fee_incl": rv["buy_spent"],
                        f"{p}_tail_paid_fee_incl": rv["tail_paid_fee_incl"],
                        f"{p}_base_buy_ex_fee": rv["base_buy"], f"{p}_base_sell_ex_fee": rv["base_sell"],
                        f"{p}_t0_fee_yuan": rv["cost_yuan"], f"{p}_base_fee_yuan": rv["base_fee"], f"{p}_future_fee_yuan": rv["future_fee"],
                        f"{p}_t0_tick1_fee_bp": rv["t0_tick1_fee_bp"], f"{p}_t0_bp1_fee_bp": rv["t0_bp1_fee_bp"],
                        f"{p}_all_tick1_fee_bp": rv["all_tick1_fee_bp"], f"{p}_all_bp1_fee_bp": rv["all_bp1_fee_bp"],
                        f"s{tag}_V2_U2_ex0_bp": exd, f"s{tag}_V2_U2_net0_bp": rv["net_bp"] - ru["net_bp"],
                        f"s{tag}_V2_U2_t0_ex1_0t_bp": exd - t0_t1d,
                        f"s{tag}_V2_U2_all_ex0_5t_bp": exd - 0.5 * all_t1d,
                        f"s{tag}_V2_U2_all_ex1_0t_bp": exd - all_t1d,
                        f"s{tag}_V2_U2_all_ex1_0bp_bp": exd - all_b1d,
                    })
                w.writerow(row_out)
        csv_info = write_lossless_gzip(out_csv_path, gz_path)

    report = {
        "schema": "roomtail-v21-report",
        "mode": mode,
        "sessions": n,
        "capitals_yuan": [cap for _, cap in ALL_SCALES],
        "base_stock_target": 0.98,
        "target_cash_pct": 2,
        "v2_total_active_cap_pct": 3,
        "non_independence_and_scope_notice": {
            "shared_dates_not_independent": "All 4 capital tiers share the exact same 308 trading dates and SZ CSI2000 panel; MUST NOT be treated as independent samples.",
            "no_scale_selection": "Implementation evidence only; zero parameter tuning and zero scale selection.",
            "ex_post_stock_identity_disclaimer": "Full-period unique new stock and cumulative net-positive stock deltas are strictly ex-post attribution, not a trading rule.",
            "isolated_v2_only": "Existing baselines and U2/P2/R2/E2 (spare_mode 0..7) assertions remain 100% untouched; U2 reused strictly read-only from SHA-verified v20 ledgers.",
        },
        "fee_labeling_convention": {
            "fee_incl_fields": "p2_base_res, head_cap, head_res, tail_extra_cap, tail_cap, tail_init/added/total_res, tail_rem_slack, buy_spent, tail_paid include buy_fee=0.00009 (含买费 0.9bp)",
            "ex_fee_fields": "entry_buy, exit_sell, base_buy, base_sell are pure trade notional excluding exchange fees (不含费成交额)",
        },
        "dual_stress_convention": {
            "t0_two_leg": "Extra 0.5/1.0 tick or 1bp applied ONLY to T0 entry/exit stock fills",
            "all_equity_incl_base": "Extra 0.5/1.0 tick or 1bp applied to ALL stock fills (T0 + Base Build/Reduce/Repair), zero double-counting",
            "stress_sensitivity_only": True,
        },
        "verification": {
            "d5_independent_audit_roomtail_4arms": rt_audit,
            "reused_v20_cashroom_u2_10files_shas_verified": cr_shas,
            "pilot_prefix_parity_11files": prefix_parity,
            "orders_physical_share_and_price_audit": {
                "newly_simulated_4arms_V2": audit_v2,
                "reused_v20_U2_4arms": audit_u2,
                "total_price_anomalies": total_price_anomalies,
                "total_unattributable_events": total_unattributable,
            },
        },
        "scales": scales_out,
        "daily_csv_export": csv_info,
    }
    Path(out_json).write_text(json.dumps(report, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        summary = {"mode": mode, "sessions": n, "price_anomalies": total_price_anomalies, "unattributable": total_unattributable}
        for tag, _cap in ALL_SCALES:
            sc = scales_out[tag]
            c = sc["contrasts"]["primary_V2_minus_U2"]["dev_308"]
            c1 = sc["contrasts"]["primary_V2_minus_U2"]["first_154"]
            c2 = sc["contrasts"]["primary_V2_minus_U2"]["second_154"]
            vt = sc["v2_continuous_telemetry"]["dev_308"]
            ea = sc["ex_post_tail_and_stock_attribution"]
            summary[tag] = {
                "u2path_tail_cap": round(sc["u2_path_theoretical_tail_cap"]["tail_extra_cap_fee_incl_yuan_sum"], 2),
                "u2path_pos_days": sc["u2_path_theoretical_tail_cap"]["positive_days"],
                "v2_tail_pos_days": vt["tail_orders_positive_days"],
                "v2_tail_res_w": round(vt["tail_reserved_fee_incl_yuan_sum"] / 1e4, 2),
                "V2_U2_ex0_308": round(c["ex_0tick"]["mean_bp"], 4),
                "V2_U2_ex0_t": round(c["ex_0tick"]["t_hac5"], 2),
                "V2_U2_all_1t_308": round(c["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
                "V2_U2_all_1t_t": round(c["all_equity_incl_base_stress"]["ex_1_0tick"]["t_hac5"], 2),
                "V2_U2_h1": round(c1["ex_0tick"]["mean_bp"], 4),
                "V2_U2_h2": round(c2["ex_0tick"]["mean_bp"], 4),
                "uniq_new": ea["unique_new_stocks_only_in_v2_not_u2"]["distinct_stocks"],
                "d_pos0": ea["cumulative_net_positive_stock_deltas"]["0"]["delta_net_pos"],
                "d_pos1t": ea["cumulative_net_positive_stock_deltas"]["1.0t"]["delta_net_pos"],
            }
        summary["csv_gzip_bytes"] = csv_info["gzip_bytes"] if csv_info else None
        summary["report_json_bytes"] = Path(out_json).stat().st_size
        print(json.dumps(summary, indent=2))
    else:
        print(json.dumps({"mode": mode, "sessions": n, "pilot_verified": True, "price_anomalies": total_price_anomalies}))


if __name__ == "__main__":
    rt_root = Path(sys.argv[1])
    work_ro = Path(sys.argv[2])
    cashroom_root = Path(sys.argv[3])
    mode = sys.argv[4]
    out_json = Path(sys.argv[5])
    out_csv = Path(sys.argv[6]) if len(sys.argv) > 6 and sys.argv[6] != "-" else None
    pilot_root = Path(sys.argv[7]) if len(sys.argv) > 7 else None
    build_report(rt_root, work_ro, cashroom_root, mode, out_json, out_csv, pilot_root)
