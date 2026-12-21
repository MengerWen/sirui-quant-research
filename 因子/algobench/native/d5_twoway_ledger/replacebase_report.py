"""[replacebase] v25：补齐缺失 20M/30M/50M 原 prefund priority2_5_c2（A2），只读验签复用其余 17 户（100M 全旧账 + 20/30/50M A3/B3/B2/W2）。

主检全 308 日 W2 - A3 整户扣基差日差，同目标现金对照 W2 - A2，
逐日核验精确恒等式 W2 - A3 == (W2 - A2) + [(A2 - B2) - (A3 - B3)] + (B2 - B3)，
直接复用 historylot_report.account_path_metrics 并在全部分段独立以真实 NAV 高水位核验回撤与累计不混。
零新 SQL、零逐股标识外传、零调参、零按规模择优；任务区总计 <= 2.0 MiB。
"""
from collections import Counter, defaultdict
import csv
from itertools import zip_longest
import json
from pathlib import Path
from statistics import fmean
import sys

from cashfive_report import strip_private
from exitcapacity_report import series_stats
from headcash_report import EXPECTED_CASHBRIDGE_SHAS, verify_sha_map
from historylot_report import account_path_metrics, w2_arm_name
from offscale_report import EXPECTED_HISTORYLOT_SHAS, b2_arm_name, offscale_slices
from replacebase_grid import ALL_SCALES, MISSING_A2_SCALES
from reservefirst_report import compute_dual_stress_contrast
from restorescale_report import write_lossless_gzip
from roomtail_report import compute_ex_post_stock_attribution
from tickstress_report import (
    BUY_FEE,
    SELL_FEE,
    TICK_YUAN as TICK_SIZE,
    read_projection_factors_and_limits,
)
from verify import key, nums, read, require

EPS = 1.0e-6

EXPECTED_EXITCAPACITY_SHAS = {
    "pilot": {
        "daily.csv": "01ab63f3b1f0e30f426d7c98db34295fee7b82a877ef9e9e96b4aa4becec890b",
        "daily.csv.cash.csv": "18e37884f3166abc5833d1d3f8dc5542a849c180b965c9b40235989dc8804bbc",
        "daily.csv.d5.csv": "e128012ac1040dc94cb75b86605b296950f29e3db3c18325ebe922393b853937",
        "daily.csv.orders.csv": "557a1c08e8b8745650893fc031ad382cafbd6b0dd9640d2358518c1ce88c13d9",
        "daily.csv.sales.csv": "ecb6f66b9e5ff7f75255025797bf6025b668aed349bd622f9471f17dadf9980a",
        "daily.csv.same_state.csv": "ccc461cb323d62a83d1ff4afff1a3681086a538a1b6697f494bd8d9aa74d27ef",
        "daily.csv.slots.csv": "0d6ba7cfbebb0f46548b7fd3b59c1f4c4dffbd43e1b9561b9527e847d7ebb88b",
    },
    "full": {
        "daily.csv": "ceb214192fc494aac02591c2e61fe51c0d5789f7400e224240be5ec009f43d4c",
        "daily.csv.cash.csv": "3066d06558985c5ac22136608cfaae6d13fef633f4efaa719ef7c8dbde6a2d1f",
        "daily.csv.d5.csv": "b453d034b915394ae5d1c10a905f835c9220cee1853738633e2a9f6d1cef8edd",
        "daily.csv.orders.csv": "ccf77345fa2b62cc7e81e1d2522eac7b386fb55cd815cf6a0321dca304c1685c",
        "daily.csv.sales.csv": "8caca2634f7e1c1f9ad365bf88b2636fac2ee515b78d182df59944e5c1446da4",
        "daily.csv.same_state.csv": "4ac7b2dd6523ad56c06771ad30326f461d269be9c89884f49e295473dfdf718d",
        "daily.csv.slots.csv": "65825f70a17c557d4f7fbdd69ecf7b57bebd117b8b3e8421ebc26a869878b27e",
    },
}

EXPECTED_OFFSCALE_SHAS = {
    "pilot": {
        "daily.csv": "6f83026b436750d5a56d24c54cb7ec197f753ee67220d44940ef7438131c81f7",
        "daily.csv.cash.csv": "17dbc1d3367209218542029226ca6a2bf3b16f7d35895362ff08feb032b05a78",
        "daily.csv.d5.csv": "9181a7765447ead3a69c8006c73af2f83dc79320125a4f836d673e9c0a87033d",
        "daily.csv.orders.csv": "48e743c09e94f8b7c8429c44e31de62adb801308f35ad44769db7dd980e829ae",
        "daily.csv.sales.csv": "f48d7aa7d82bc70e69126f064b8784021087938372f6e9cfc70832b664bfbba5",
    },
    "full": {
        "daily.csv": "0c929bd7d3f5e8321e243941930860249002df73e893382a51a6d3c39b850fcf",
        "daily.csv.cash.csv": "c3b48a23b36b9c6516898e16cac1a83be08462a90d48185f6abe34c24ceed0b8",
        "daily.csv.d5.csv": "33f29d02ebeb35075b20f514176df8a2e600a9661cef7b0793a06ac10a83ec25",
        "daily.csv.orders.csv": "dfb539a672d4bdae3e9f14aff23125fae0867e12bebcb4143e856c96b6e9f9a5",
        "daily.csv.sales.csv": "4d098c08fda3e003042565e0f8a01307e9fbf8213e51362a34e24e63223cc691",
    },
}


def verify_pilot_prefix_6files(full_root, pilot_root):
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
    require(len(matched) == 6, f"expected 6 prefix ledger files for A2, got {len(matched)}")
    return matched


def verify_true_nav_high_watermark_and_path_metrics(rows):
    """直接复用 historylot_report.account_path_metrics，并以真实 NAV 高水位独立核验回撤与累计绝不互换。"""
    pm = account_path_metrics(rows)
    peak = rows[0]["prev_nav"]
    true_nav_dd = 0.0
    for r in rows:
        nav = r["nav"]
        if nav > peak:
            peak = nav
        dd = nav / peak - 1.0
        if dd < true_nav_dd:
            true_nav_dd = dd
    err = abs(true_nav_dd - pm["nav_max_drawdown"])
    require(err < 1e-11, f"true-NAV high-watermark mismatch: {true_nav_dd} vs {pm['nav_max_drawdown']}")
    require(pm["ex_max_drawdown"] <= 1e-15 and pm["nav_max_drawdown"] <= 1e-15, f"positive drawdown {pm}")
    require(pm["ex_max_drawdown"] <= pm["cum_ex_excess"] + 1e-12, f"mdd > cum_ex_excess {pm}")
    return pm, err


def load_alias_accounts(root, specs):
    """Load selected (raw_arm, capital) accounts from root into unique alias keys."""
    pair_to_alias = {(raw_arm, cap): alias for alias, raw_arm, cap in specs}
    rows = {}
    for r in read(root / "daily.csv"):
        p = (r["arm"], int(float(r["capital"])))
        if p not in pair_to_alias:
            continue
        al = pair_to_alias[p]
        k = (r["date"], al)
        require(k not in rows, f"duplicate daily key {k}")
        rows[k] = nums(r)
        rows[k]["_cap"] = float(p[1])
    for r in read(root / "daily.csv.d5.csv"):
        p = (r["arm"], int(float(r["capital"])))
        if p not in pair_to_alias:
            continue
        rows[r["date"], pair_to_alias[p]].update(nums(r))

    accounts = defaultdict(list)
    for (date, al), r in rows.items():
        acc = accounts[al]
        prev = acc[-1]["nav"] if acc else r["_cap"]
        r["prev_nav"] = prev
        r["ret"] = r["nav"] / prev - 1.0
        r["net"] = r["ret"] - r["index2000"]
        r["ex"] = r["net"] - r["future_basis"] / prev
        r["net_bp"] = r["net"] * 1e4
        r["ex_bp"] = r["ex"] * 1e4
        r["direct_bp"] = r["positive_direct"] / prev * 1e4
        r["carry_bp"] = r["buy_carry"] / prev * 1e4
        r["t0_bp"] = r["direct_bp"] + r["carry_bp"]
        r["base_alpha_bp"] = (r["base_pnl"] / prev - (1.0 - r["opening_cash"] / prev) * r["index2000"]) * 1e4
        r["cash_drag_bp"] = -(r["opening_cash"] / prev) * r["index2000"] * 1e4
        r["im_net_bp"] = r["future_pnl"] / prev * 1e4
        r["im_beta_bp"] = r["future_beta"] / prev * 1e4
        r["im_basis_bp"] = r["future_basis"] / prev * 1e4
        r["opening_cash_ratio"] = r["opening_cash"] / prev
        r["cost_yuan"] = r["entry_buy"] * BUY_FEE + r["exit_sell"] * SELL_FEE
        wf = r["base_alpha_bp"] + r["direct_bp"] + r["carry_bp"] + r["cash_drag_bp"] + r["im_net_bp"] - r["net_bp"]
        wf_ex = r["base_alpha_bp"] + r["direct_bp"] + r["carry_bp"] + r["cash_drag_bp"] + r["im_beta_bp"] - r["ex_bp"]
        require(abs(wf) < 1e-8 and abs(wf_ex) < 1e-8, f"waterfall error {date} {al}")
        r["hf"] = {"final_head_reserved": 0.0}
        acc.append(r)

    require(set(accounts.keys()) == {a for a, _, _ in specs}, f"missing aliases in {root}")
    return accounts


def audit_alias_accounts(root, specs, accounts, proj_by_date):
    """Multi-(raw_arm, capital) physical share, fee-split (same-day vs carry), head/tail paid & per-stock audit."""
    pair_to_alias = {(raw_arm, cap): alias for alias, raw_arm, cap in specs}
    aliases = [alias for alias, _, _ in specs]
    daily = {}
    for al in aliases:
        for r in accounts[al]:
            daily[r["date"], al] = r
            r["t0_tick1_fee_yuan"] = 0.0
            r["t0_tick1_px_yuan"] = 0.0
            r["t0_bp1_fee_yuan"] = 0.0
            r["all_tick1_fee_yuan"] = 0.0
            r["all_bp1_fee_yuan"] = 0.0
            r["t0_cash_fee_yuan"] = 0.0
            r["t0_sameday_fee_yuan"] = 0.0
            r["t0_carry_fee_yuan"] = 0.0
            r["t0_unclosed_buy_fee_yuan"] = 0.0
            r["head_paid_fee_incl"] = 0.0
            r["tail_paid_fee_incl"] = 0.0
            r["head_entry_ex_fee"] = 0.0
            r["tail_entry_ex_fee"] = 0.0
            r["head_reserved_fee_incl"] = 0.0
            r["tail_reserved_fee_incl"] = 0.0

    w0_kinds = defaultdict(list)
    order_counts = Counter()
    max_over_yuan = 0.0
    last_k = None
    phase = -1
    resources = {}
    for order in read(root / "daily.csv.orders.csv"):
        p = (order["arm"], int(float(order["capital"])))
        if p not in pair_to_alias:
            continue
        al = pair_to_alias[p]
        k = (order["date"], al)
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
        if kind == 3:
            if head_f:
                daily[k]["head_reserved_fee_incl"] += committed
                daily[k]["hf"]["final_head_reserved"] += committed
            else:
                daily[k]["tail_reserved_fee_incl"] += committed
            if filled > 0.0:
                if head_f:
                    daily[k]["head_paid_fee_incl"] += -flow
                else:
                    daily[k]["tail_paid_fee_incl"] += -flow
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
        p = (ev["arm"], int(float(ev["capital"])))
        if p not in pair_to_alias:
            continue
        al = pair_to_alias[p]
        d = ev["date"]
        k = (d, al)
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
            if head_flag:
                r["head_entry_ex_fee"] += val
            else:
                r["tail_entry_ex_fee"] += val
            open_lots[al][pid].append({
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
            q = open_lots[al][pid]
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
                    daily[lot["open_date"], al]["t0_sameday_fee_yuan"] += buy_fee_part + sell_fee_part
                else:
                    lot["carried"] = True
                    lot["carry_fee"] += buy_fee_part + sell_fee_part
                    daily[lot["open_date"], al]["t0_carry_fee_yuan"] += buy_fee_part + sell_fee_part
                lot["qty_rem"] -= take
                rem -= take
                if lot["qty_rem"] <= 1e-10:
                    closed_lots[al].append(lot)
                    q.pop(0)

    for k, lst in w0_kinds.items():
        require(w0_pos[k] == len(lst), f"unconsumed w0 orders {k}")

    lot_summaries, stock_maps = {}, {}
    for al in aliases:
        arr = accounts[al]
        for r in arr:
            prev = r["prev_nav"]
            r["t0_tick1_fee_bp"] = r["t0_tick1_fee_yuan"] / prev * 1e4
            r["t0_tick1_px_bp"] = r["t0_tick1_px_yuan"] / prev * 1e4
            r["t0_bp1_fee_bp"] = r["t0_bp1_fee_yuan"] / prev * 1e4
            r["all_tick1_fee_bp"] = r["all_tick1_fee_yuan"] / prev * 1e4
            r["all_bp1_fee_bp"] = r["all_bp1_fee_yuan"] / prev * 1e4

        unclosed = [lot for q in open_lots[al].values() for lot in q]
        for lot in unclosed:
            daily[lot["open_date"], al]["t0_unclosed_buy_fee_yuan"] += lot["entry_fee"] * (lot["qty_rem"] / lot["qty_orig"])

        tot_cash = sum(r["t0_cash_fee_yuan"] for r in arr)
        tot_sd = sum(r["t0_sameday_fee_yuan"] for r in arr)
        tot_cy = sum(r["t0_carry_fee_yuan"] for r in arr)
        tot_uc = sum(r["t0_unclosed_buy_fee_yuan"] for r in arr)
        fee_err = abs((tot_sd + tot_cy + tot_uc) - tot_cash)
        require(fee_err < 1e-5, f"fee split conservation {al}: {fee_err}")

        lots_all = closed_lots[al]
        ledger_t0_yuan = sum(r["positive_direct"] + r["buy_carry"] for r in arr)
        lots_pnl_yuan = sum(l["entry_flow"] + l["exit_flow"] for l in lots_all)
        if not unclosed:
            require(abs(lots_pnl_yuan - ledger_t0_yuan) < 1e-4, f"lot PnL mismatch {al}")

        def _agg(sub_lots):
            by_0, by_05, by_10, by_bp1 = defaultdict(float), defaultdict(float), defaultdict(float), defaultdict(float)
            entry_sum = t1_sum = b1_sum = sd_f = cy_f = 0.0
            carried = 0
            for l in sub_lots:
                p0 = l["entry_flow"] + l["exit_flow"]
                t1, b1, pid = l["tick1_fee_yuan"], l["bp1_fee_yuan"], l["pid"]
                by_0[pid] += p0
                by_05[pid] += p0 - 0.5 * t1
                by_10[pid] += p0 - t1
                by_bp1[pid] += p0 - b1
                entry_sum += l["entry_yuan"]
                t1_sum += t1
                b1_sum += b1
                sd_f += l["same_day_fee"]
                cy_f += l["carry_fee"]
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
                "same_day_fee_yuan": sd_f,
                "carry_fee_yuan": cy_f,
                "pnl_0_yuan": p0_tot,
                "ret_on_entry_bp": (p0_tot / entry_sum * 1e4) if entry_sum > 0 else 0.0,
                "tick1_fee_yuan": t1_sum,
                "bp1_fee_yuan": b1_sum,
                "breakeven_ticks_per_leg": (p0_tot / t1_sum) if t1_sum > 0 else None,
                "breadth_0": _br(by_0),
                "breadth_1_0t": _br(by_10),
            }
            return card, {"0": dict(by_0), "0.5t": dict(by_05), "1.0t": dict(by_10), "1bp": dict(by_bp1), "lots": sub_lots}

        c_all, m_all = _agg(lots_all)
        c_head, m_head = _agg([l for l in lots_all if l["head"] == 1])
        c_tail, m_tail = _agg([l for l in lots_all if l["head"] == 0])
        lot_summaries[al] = {
            "all": c_all, "head": c_head, "tail": c_tail,
            "terminal_unclosed_lots": len(unclosed),
            "fee_split_conservation": {
                "t0_cash_fee_total_yuan": tot_cash, "t0_same_day_fee_yuan": tot_sd,
                "t0_carry_fee_yuan": tot_cy, "t0_unclosed_buy_fee_yuan": tot_uc,
                "conservation_abs_err_yuan": fee_err,
            },
        }
        stock_maps[al] = {"all": m_all, "head": m_head, "tail": m_tail}

    audit = {
        "order_counts": dict(order_counts), "max_over_reserved_yuan": max_over_yuan,
        "max_w0_raw_diff_shares": max_w0_raw_err, "max_fee_err_yuan": max_fee_err,
        "max_nonint_raw_shares_err": max_nonint_err, "price_anomalies": price_anomalies,
        "unattributable_events": unattributable, "t0_cash_events": t0_events, "base_cash_events": base_events,
    }
    return audit, lot_summaries, stock_maps


def compute_switch_tier_diff(accounts, a2_k, b2_k, a3_k, b3_k, dates, slices):
    """Compute [(A2 - B2) - (A3 - B3)] across slices (0t, all1t, t0_1t + components, HAC5)."""
    a2, b2, a3, b3 = accounts[a2_k], accounts[b2_k], accounts[a3_k], accounts[b3_k]
    out = {}
    for sk, m in slices.items():
        idxs = [i for i, ok in enumerate(m) if ok]
        sd = [dates[i] for i in idxs]
        ex0 = [(a2[i]["ex_bp"] - b2[i]["ex_bp"]) - (a3[i]["ex_bp"] - b3[i]["ex_bp"]) for i in idxs]
        all1 = [
            ((a2[i]["ex_bp"] - a2[i]["all_tick1_fee_bp"]) - (b2[i]["ex_bp"] - b2[i]["all_tick1_fee_bp"]))
            - ((a3[i]["ex_bp"] - a3[i]["all_tick1_fee_bp"]) - (b3[i]["ex_bp"] - b3[i]["all_tick1_fee_bp"]))
            for i in idxs
        ]
        t01 = [
            ((a2[i]["ex_bp"] - a2[i]["t0_tick1_fee_bp"]) - (b2[i]["ex_bp"] - b2[i]["t0_tick1_fee_bp"]))
            - ((a3[i]["ex_bp"] - a3[i]["t0_tick1_fee_bp"]) - (b3[i]["ex_bp"] - b3[i]["t0_tick1_fee_bp"]))
            for i in idxs
        ]
        comp = {}
        for ck, out_k in (
            ("direct_bp", "t0_direct"), ("carry_bp", "t0_carry"), ("t0_bp", "t0_total"),
            ("base_alpha_bp", "base_alpha"), ("cash_drag_bp", "cash_drag"),
            ("im_beta_bp", "im_beta"), ("im_basis_bp", "im_basis"),
        ):
            comp[out_k] = fmean((a2[i][ck] - b2[i][ck]) - (a3[i][ck] - b3[i][ck]) for i in idxs)
        out[sk] = {
            "ex_0tick": series_stats(ex0, sd),
            "all_equity_incl_base_stress": {"ex_1_0tick": series_stats(all1, sd)},
            "t0_two_leg_stress": {"ex_1_0tick": series_stats(t01, sd)},
            "components_bp_mean": comp,
        }
    return out


def verify_replacebase_daily_identity(w2, a3, a2, b2, b3):
    """Verify W2 - A3 == (W2 - A2) + [(A2 - B2) - (A3 - B3)] + (B2 - B3) on EVERY day (0t, all1t, components)."""
    max_e0 = max_a1 = max_comp = 0.0
    for rw, ra3, ra2, rb2, rb3 in zip(w2, a3, a2, b2, b3, strict=True):
        lhs0 = rw["ex_bp"] - ra3["ex_bp"]
        rhs0 = (rw["ex_bp"] - ra2["ex_bp"]) + ((ra2["ex_bp"] - rb2["ex_bp"]) - (ra3["ex_bp"] - rb3["ex_bp"])) + (rb2["ex_bp"] - rb3["ex_bp"])
        max_e0 = max(max_e0, abs(lhs0 - rhs0))

        def _a1(r):
            return r["ex_bp"] - r["all_tick1_fee_bp"]

        lhs1 = _a1(rw) - _a1(ra3)
        rhs1 = (_a1(rw) - _a1(ra2)) + ((_a1(ra2) - _a1(rb2)) - (_a1(ra3) - _a1(rb3))) + (_a1(rb2) - _a1(rb3))
        max_a1 = max(max_a1, abs(lhs1 - rhs1))

        for ck in ("direct_bp", "carry_bp", "t0_bp", "base_alpha_bp", "cash_drag_bp", "im_beta_bp", "im_basis_bp"):
            lc = rw[ck] - ra3[ck]
            rc = (rw[ck] - ra2[ck]) + ((ra2[ck] - rb2[ck]) - (ra3[ck] - rb3[ck])) + (rb2[ck] - rb3[ck])
            max_comp = max(max_comp, abs(lc - rc))

    require(max(max_e0, max_a1, max_comp) < 1e-11, f"identity violated: {max_e0} {max_a1} {max_comp}")
    return {"max_ex0_identity_err_bp": max_e0, "max_all1t_identity_err_bp": max_a1, "max_component_identity_err_bp": max_comp}


def build_report(rb_root, work_ro, cb_root, ec_root, os_root, hl_root, mode, out_json, out_csv=None, pilot_root=None):
    rb_audit = strip_private(json.loads((rb_root / "d5a-metrics.json").read_bytes()))
    require(rb_audit["audit"]["max_trade_date"] <= "2025-09-30", "dev cutoff")

    # 1. Verify ALL reused ledgers byte-for-byte via SHA-256
    cb_shas = verify_sha_map(cb_root, EXPECTED_CASHBRIDGE_SHAS[mode], "cashbridge_v8")
    ec_shas = verify_sha_map(ec_root, EXPECTED_EXITCAPACITY_SHAS[mode], "exitcapacity_v12")
    os_shas = verify_sha_map(os_root, EXPECTED_OFFSCALE_SHAS[mode], "offscale_v24")
    hl_shas = verify_sha_map(hl_root, EXPECTED_HISTORYLOT_SHAS[mode], "historylot_v23")

    prefix_parity = None
    if mode == "full" and pilot_root is not None:
        prefix_parity = verify_pilot_prefix_6files(rb_root, pilot_root)

    # 2. Define exact source mapping for all 20 accounts (3 newly simulated A2 + 17 read-only reused!)
    rb_specs = [(f"A2_{tag}", f"priority2_5_c2_{tag}", cap) for tag, cap in MISSING_A2_SCALES]
    cb_specs = [
        ("A2_100m", "priority2_5_c2", 100_000_000),
        ("A3_100m", "priority2_5_c3", 100_000_000),
        ("B2_100m", "base_only_c2", 100_000_000),
        ("B3_100m", "base_only_c3", 100_000_000),
    ]
    ec_specs = (
        [(f"A3_{tag}", "priority2_5_am_c3", cap) for tag, cap in MISSING_A2_SCALES]
        + [(f"B3_{tag}", "base_only_c3", cap) for tag, cap in MISSING_A2_SCALES]
        + [("EC_A3_100m_CHK", "priority2_5_am_c3", 100_000_000), ("EC_B3_100m_CHK", "base_only_c3", 100_000_000)]
    )
    os_specs = [(f"B2_{tag}", b2_arm_name(tag), cap) for tag, cap in MISSING_A2_SCALES]
    hl_specs = [(f"W2_{tag}", w2_arm_name(tag), cap) for tag, cap in ALL_SCALES]

    accounts = {}
    for root, sp in ((rb_root, rb_specs), (cb_root, cb_specs), (ec_root, ec_specs), (os_root, os_specs), (hl_root, hl_specs)):
        accounts.update(load_alias_accounts(root, sp))

    dates = [r["date"] for r in accounts["A3_100m"]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/sessions {mode} {n}")
    for al, arr in accounts.items():
        require([r["date"] for r in arr] == dates, f"date align {al}")

    # Cross-verify 100M A3 & B3 between v12 exitcapacity and v8 cashbridge bit-for-bit!
    max_100m_ec_cb_err = 0.0
    for c_al, e_al in (("A3_100m", "EC_A3_100m_CHK"), ("B3_100m", "EC_B3_100m_CHK")):
        for rc, re_ in zip(accounts[c_al], accounts[e_al], strict=True):
            max_100m_ec_cb_err = max(max_100m_ec_cb_err, abs(rc["nav"] - re_["nav"]), abs(rc["ex_bp"] - re_["ex_bp"]))
    require(max_100m_ec_cb_err < 1e-9, f"100M exitcapacity vs cashbridge drift {max_100m_ec_cb_err}")

    # 3. Single-pass projection read & full physical-share + separated-fee audit
    n_sz = len((work_ro / "codes.txt").read_text(encoding="utf-8").split())
    factors_list, _refs, lim_dn_list, lim_up_list, _rets = read_projection_factors_and_limits(work_ro, dates, n_sz)
    proj_by_date = {d: (factors_list[i], lim_up_list[i], lim_dn_list[i]) for i, d in enumerate(dates)}

    audits, lot_summaries, stock_maps = {}, {}, {}
    for label, root, sp in (
        ("newly_simulated_3arms_A2", rb_root, rb_specs),
        ("reused_v8_cashbridge_100m", cb_root, cb_specs),
        ("reused_v12_exitcapacity_A3_B3", ec_root, ec_specs[:6]),
        ("reused_v24_offscale_B2", os_root, os_specs),
        ("reused_v23_historylot_W2", hl_root, hl_specs),
    ):
        au, ls, sm = audit_alias_accounts(root, sp, accounts, proj_by_date)
        audits[label] = au
        lot_summaries.update(ls)
        stock_maps.update(sm)

    total_anom = sum(a["price_anomalies"] for a in audits.values())
    total_unattr = sum(a["unattributable_events"] for a in audits.values())
    require(total_anom == 0 and total_unattr == 0, "price anomalies or unattributable events")

    # Verify B2 & B3 zero T0/Active invariants across all 4 scales
    for tag, _ in ALL_SCALES:
        for pre in ("B2", "B3"):
            al = f"{pre}_{tag}"
            require(lot_summaries[al]["all"]["n_lots"] == 0 and lot_summaries[al]["terminal_unclosed_lots"] == 0, f"{al} nonzero lots")
            for r in accounts[al]:
                require(r["entry_buy"] == 0.0 and r["t0_cash_fee_yuan"] == 0.0 and r["t0_tick1_fee_yuan"] == 0.0, f"{al} nonzero T0")

    # 4. Slices, path-metrics high-watermark verification, exact identity, contrasts & stock attribution
    slices = offscale_slices(n)
    scales_out = {}
    max_nav_hwm_err = 0.0

    for tag, cap in ALL_SCALES:
        a3_k, a2_k, b3_k, b2_k, w2_k = f"A3_{tag}", f"A2_{tag}", f"B3_{tag}", f"B2_{tag}", f"W2_{tag}"
        id_check = verify_replacebase_daily_identity(accounts[w2_k], accounts[a3_k], accounts[a2_k], accounts[b2_k], accounts[b3_k])

        profiles = {}
        for short, al in (("W2", w2_k), ("A3", a3_k), ("A2", a2_k), ("B3", b3_k), ("B2", b2_k)):
            arr = accounts[al]
            by_slice = {}
            for sk, m in slices.items():
                sub = [r for r, ok in zip(arr, m) if ok]
                sd = [d for d, ok in zip(dates, m) if ok]
                pm, hwm_err = verify_true_nav_high_watermark_and_path_metrics(sub)
                max_nav_hwm_err = max(max_nav_hwm_err, hwm_err)
                by_slice[sk] = {
                    "ex_0tick": series_stats([r["ex_bp"] for r in sub], sd),
                    "net_0tick": series_stats([r["net_bp"] for r in sub], sd),
                    "ex_all_1_0tick": series_stats([r["ex_bp"] - r["all_tick1_fee_bp"] for r in sub], sd),
                    "ex_t0_1_0tick": series_stats([r["ex_bp"] - r["t0_tick1_fee_bp"] for r in sub], sd),
                    **pm,
                    "components_bp_mean": {
                        "t0_direct": fmean(r["direct_bp"] for r in sub),
                        "t0_carry": fmean(r["carry_bp"] for r in sub),
                        "t0_total": fmean(r["t0_bp"] for r in sub),
                        "base_alpha": fmean(r["base_alpha_bp"] for r in sub),
                        "cash_drag": fmean(r["cash_drag_bp"] for r in sub),
                        "im_beta": fmean(r["im_beta_bp"] for r in sub),
                        "im_basis": fmean(r["im_basis_bp"] for r in sub),
                    },
                    "head_entry_ex_fee_yuan_sum": sum(r["head_entry_ex_fee"] for r in sub),
                    "tail_entry_ex_fee_yuan_sum": sum(r["tail_entry_ex_fee"] for r in sub),
                    "head_paid_fee_incl_yuan_sum": sum(r["head_paid_fee_incl"] for r in sub),
                    "tail_paid_fee_incl_yuan_sum": sum(r["tail_paid_fee_incl"] for r in sub),
                    "entry_buy_ex_fee_yuan_sum": sum(r["entry_buy"] for r in sub),
                    "base_buy_ex_fee_yuan_sum": sum(r["base_buy"] for r in sub),
                    "base_sell_ex_fee_yuan_sum": sum(r["base_sell"] for r in sub),
                    "t0_same_day_fee_yuan_sum": sum(r["t0_sameday_fee_yuan"] for r in sub),
                    "t0_carry_fee_yuan_sum": sum(r["t0_carry_fee_yuan"] for r in sub),
                    "t0_cash_fee_yuan_sum": sum(r["t0_cash_fee_yuan"] for r in sub),
                    "base_fee_yuan_sum": sum(r["base_fee"] for r in sub),
                    "future_fee_yuan_sum": sum(r["future_fee"] for r in sub),
                    "all_equity_tick1_fee_bp_mean": fmean(r["all_tick1_fee_bp"] for r in sub),
                }
            lb = lot_summaries[al]
            profiles[short] = {
                "by_slice": by_slice,
                "full_lot_breadth_all": lb["all"],
                "full_lot_breadth_head": lb["head"],
                "full_lot_breadth_tail": lb["tail"],
                "terminal_unclosed_lots": lb["terminal_unclosed_lots"],
                "fee_split_conservation": lb["fee_split_conservation"],
            }

        contrasts = {
            "primary_W2_minus_A3": compute_dual_stress_contrast(accounts, w2_k, a3_k, dates, slices),
            "control_W2_minus_A2": compute_dual_stress_contrast(accounts, w2_k, a2_k, dates, slices),
            "switch_A2_minus_B2": compute_dual_stress_contrast(accounts, a2_k, b2_k, dates, slices),
            "switch_A3_minus_B3": compute_dual_stress_contrast(accounts, a3_k, b3_k, dates, slices),
            "leg2_switch_tier_diff_A2B2_minus_A3B3": compute_switch_tier_diff(accounts, a2_k, b2_k, a3_k, b3_k, dates, slices),
            "leg3_pure_tier_shift_B2_minus_B3": compute_dual_stress_contrast(accounts, b2_k, b3_k, dates, slices),
        }

        scales_out[tag] = {
            "capital_yuan": cap,
            "sources": {
                "A2": "reused_v8_cashbridge" if tag == "100m" else "newly_simulated_v25_replacebase",
                "A3": "reused_v8_cashbridge" if tag == "100m" else "reused_v12_exitcapacity",
                "B3": "reused_v8_cashbridge" if tag == "100m" else "reused_v12_exitcapacity",
                "B2": "reused_v8_cashbridge" if tag == "100m" else "reused_v24_offscale",
                "W2": "reused_v23_historylot",
            },
            "daily_identity_verification": id_check,
            "ex_post_stock_attribution_W2_vs_A3": compute_ex_post_stock_attribution(stock_maps[a3_k], stock_maps[w2_k]),
            "ex_post_stock_attribution_W2_vs_A2": compute_ex_post_stock_attribution(stock_maps[a2_k], stock_maps[w2_k]),
            "profiles": profiles,
            "contrasts": contrasts,
        }

    # 5. Strictly anonymous incremental daily CSV (A2/A3/B3 cols + W2-A3, W2-A2, switch_diff, B2-B3; B2/W2 referenced only!)
    csv_info = None
    if out_csv is not None:
        out_csv_path = Path(out_csv)
        gz_path = Path(str(out_csv_path) + ".gz")
        fieldnames = [
            "date", "month", "day_idx",
            "in_warmup_20", "in_ready_288", "in_first_154", "in_second_154", "in_old_last60",
            "index2000_bp",
        ]
        for tag, _ in ALL_SCALES:
            for sh in ("A2", "A3"):
                p = f"s{tag}_{sh}"
                fieldnames.extend([
                    f"{p}_prev_nav", f"{p}_nav", f"{p}_ex_bp", f"{p}_net_bp",
                    f"{p}_t0_dir_bp", f"{p}_t0_cy_bp", f"{p}_base_bp", f"{p}_cash_bp", f"{p}_imb_bp", f"{p}_bs_bp",
                    f"{p}_all1t_bp",
                ])
            p3 = f"s{tag}_B3"
            fieldnames.extend([
                f"{p3}_prev_nav", f"{p3}_nav", f"{p3}_ex_bp", f"{p3}_net_bp",
                f"{p3}_base_bp", f"{p3}_cash_bp", f"{p3}_imb_bp", f"{p3}_bs_bp",
                f"{p3}_all1t_bp",
            ])
            fieldnames.extend([
                f"s{tag}_W2_A3_ex0_bp", f"s{tag}_W2_A3_all1t_bp",
                f"s{tag}_W2_A2_ex0_bp", f"s{tag}_W2_A2_all1t_bp",
                f"s{tag}_SWDIFF_ex0_bp", f"s{tag}_SWDIFF_all1t_bp",
                f"s{tag}_B2_B3_ex0_bp", f"s{tag}_B2_B3_all1t_bp",
            ])

        def _f(v, nd=6):
            return f"{v:.{nd}f}"

        def _a1(r):
            return r["ex_bp"] - r["all_tick1_fee_bp"]

        with out_csv_path.open("wt", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for i, d in enumerate(dates):
                row_out = {
                    "date": d, "month": d[:7], "day_idx": i,
                    "in_warmup_20": int(i < 20), "in_ready_288": int(i >= 20),
                    "in_first_154": int(i < 154), "in_second_154": int(i >= 154), "in_old_last60": int(i >= 248),
                    "index2000_bp": _f(accounts["A3_100m"][i]["index2000"] * 1e4, 6),
                }
                for tag, _ in ALL_SCALES:
                    ra2 = accounts[f"A2_{tag}"][i]
                    ra3 = accounts[f"A3_{tag}"][i]
                    rb2 = accounts[f"B2_{tag}"][i]
                    rb3 = accounts[f"B3_{tag}"][i]
                    rw2 = accounts[f"W2_{tag}"][i]
                    for sh, r_ in (("A2", ra2), ("A3", ra3)):
                        p = f"s{tag}_{sh}"
                        row_out.update({
                            f"{p}_prev_nav": _f(r_["prev_nav"], 2), f"{p}_nav": _f(r_["nav"], 2),
                            f"{p}_ex_bp": _f(r_["ex_bp"], 6), f"{p}_net_bp": _f(r_["net_bp"], 6),
                            f"{p}_t0_dir_bp": _f(r_["direct_bp"], 6), f"{p}_t0_cy_bp": _f(r_["carry_bp"], 6),
                            f"{p}_base_bp": _f(r_["base_alpha_bp"], 6), f"{p}_cash_bp": _f(r_["cash_drag_bp"], 6),
                            f"{p}_imb_bp": _f(r_["im_beta_bp"], 6), f"{p}_bs_bp": _f(r_["im_basis_bp"], 6),
                            f"{p}_all1t_bp": _f(r_["all_tick1_fee_bp"], 6),
                        })
                    p3 = f"s{tag}_B3"
                    row_out.update({
                        f"{p3}_prev_nav": _f(rb3["prev_nav"], 2), f"{p3}_nav": _f(rb3["nav"], 2),
                        f"{p3}_ex_bp": _f(rb3["ex_bp"], 6), f"{p3}_net_bp": _f(rb3["net_bp"], 6),
                        f"{p3}_base_bp": _f(rb3["base_alpha_bp"], 6), f"{p3}_cash_bp": _f(rb3["cash_drag_bp"], 6),
                        f"{p3}_imb_bp": _f(rb3["im_beta_bp"], 6), f"{p3}_bs_bp": _f(rb3["im_basis_bp"], 6),
                        f"{p3}_all1t_bp": _f(rb3["all_tick1_fee_bp"], 6),
                    })
                    row_out.update({
                        f"s{tag}_W2_A3_ex0_bp": _f(rw2["ex_bp"] - ra3["ex_bp"], 6),
                        f"s{tag}_W2_A3_all1t_bp": _f(_a1(rw2) - _a1(ra3), 6),
                        f"s{tag}_W2_A2_ex0_bp": _f(rw2["ex_bp"] - ra2["ex_bp"], 6),
                        f"s{tag}_W2_A2_all1t_bp": _f(_a1(rw2) - _a1(ra2), 6),
                        f"s{tag}_SWDIFF_ex0_bp": _f((ra2["ex_bp"] - rb2["ex_bp"]) - (ra3["ex_bp"] - rb3["ex_bp"]), 6),
                        f"s{tag}_SWDIFF_all1t_bp": _f((_a1(ra2) - _a1(rb2)) - (_a1(ra3) - _a1(rb3)), 6),
                        f"s{tag}_B2_B3_ex0_bp": _f(rb2["ex_bp"] - rb3["ex_bp"], 6),
                        f"s{tag}_B2_B3_all1t_bp": _f(_a1(rb2) - _a1(rb3), 6),
                    })
                w.writerow(row_out)
        csv_info = write_lossless_gzip(out_csv_path, gz_path)

    report = {
        "schema": "replacebase-v25-report",
        "mode": mode,
        "sessions": n,
        "capitals_yuan": [cap for _, cap in ALL_SCALES],
        "non_independence_and_scope_notice": {
            "shared_dates_not_independent": "All 4 capital tiers share the exact same 308 trading dates; MUST NOT be treated as independent samples.",
            "no_tuning_no_scale_selection": True,
            "original_prefund_A2_rule_preserved": "Missing 20M/30M/50M A2 (priority2_5_c2) simulated under exact original prefund priority2 path (spare_mode==0), never replaced by new-arm logic.",
            "path_metrics_source": "Directly reuses historylot_report.account_path_metrics(sub) verified against independent true-NAV high-watermark drawdown on all slices.",
            "ex_post_stock_attribution_disclaimer": "Unique new stock net PnL & cumulative net-positive stock deltas are strictly ex-post attribution.",
        },
        "verification": {
            "d5_independent_audit_replacebase_3arms": rb_audit,
            "reused_v8_cashbridge_6files_shas_verified": cb_shas,
            "reused_v12_exitcapacity_7files_shas_verified": ec_shas,
            "reused_v24_offscale_5files_shas_verified": os_shas,
            "reused_v23_historylot_12files_shas_verified": hl_shas,
            "pilot_prefix_parity_6files": prefix_parity,
            "parity_100m_exitcapacity_vs_cashbridge_max_err": max_100m_ec_cb_err,
            "true_nav_high_watermark_max_err_across_all_slices": max_nav_hwm_err,
            "orders_physical_share_and_fee_audit": {
                **audits,
                "total_price_anomalies": total_anom,
                "total_unattributable_events": total_unattr,
            },
        },
        "scales": scales_out,
        "daily_csv_export": csv_info,
    }
    Path(out_json).write_text(json.dumps(report, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        summary = {"mode": mode, "sessions": n, "anomalies": total_anom, "max_nav_hwm_err": max_nav_hwm_err}
        for tag, _ in ALL_SCALES:
            sc = scales_out[tag]
            wa3 = sc["contrasts"]["primary_W2_minus_A3"]["dev_308"]
            wa2 = sc["contrasts"]["control_W2_minus_A2"]["dev_308"]
            sw = sc["contrasts"]["leg2_switch_tier_diff_A2B2_minus_A3B3"]["dev_308"]
            b23 = sc["contrasts"]["leg3_pure_tier_shift_B2_minus_B3"]["dev_308"]
            summary[tag] = {
                "W2_A3_ex0": round(wa3["ex_0tick"]["mean_bp"], 4),
                "W2_A3_t0": round(wa3["ex_0tick"]["t_hac5"], 2),
                "W2_A3_all1t": round(wa3["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
                "W2_A3_t1": round(wa3["all_equity_incl_base_stress"]["ex_1_0tick"]["t_hac5"], 2),
                "W2_A2_ex0": round(wa2["ex_0tick"]["mean_bp"], 4),
                "W2_A2_all1t": round(wa2["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
                "SWDIFF_ex0": round(sw["ex_0tick"]["mean_bp"], 4),
                "SWDIFF_all1t": round(sw["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
                "B2_B3_ex0": round(b23["ex_0tick"]["mean_bp"], 4),
                "B2_B3_all1t": round(b23["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
                "id_err": sc["daily_identity_verification"]["max_all1t_identity_err_bp"],
            }
        summary["csv_gz_bytes"] = csv_info["gzip_bytes"] if csv_info else None
        summary["report_json_bytes"] = Path(out_json).stat().st_size
        print(json.dumps(summary, indent=2))
    else:
        print(json.dumps({"mode": mode, "sessions": n, "pilot_verified": True, "anomalies": total_anom, "max_nav_hwm_err": max_nav_hwm_err}))


if __name__ == "__main__":
    rb_root = Path(sys.argv[1])
    work_ro = Path(sys.argv[2])
    cb_root = Path(sys.argv[3])
    ec_root = Path(sys.argv[4])
    os_root = Path(sys.argv[5])
    hl_root = Path(sys.argv[6])
    mode = sys.argv[7]
    out_json = Path(sys.argv[8])
    out_csv = Path(sys.argv[9]) if len(sys.argv) > 9 and sys.argv[9] != "-" else None
    pilot_root = Path(sys.argv[10]) if len(sys.argv) > 10 else None
    build_report(rb_root, work_ro, cb_root, ec_root, os_root, hl_root, mode, out_json, out_csv, pilot_root)
