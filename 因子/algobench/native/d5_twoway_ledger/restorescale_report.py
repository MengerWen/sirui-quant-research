"""[restorescale] v19 四档本金（20M/30M/50M/100M）E2/R2/P2 完整复验、100M 只读验签复用、九文件前缀对齐、逐日同态核验、双口径压力与无损 gzip 匿名日表。"""
from collections import Counter, defaultdict
import csv
import gzip
import json
from pathlib import Path
from statistics import fmean
import sys

from cashfive_report import strip_private
from exitcapacity_report import (
    max_drawdown_from_returns,
    series_stats,
    slice_masks,
)
from headcash_report import (
    EPS,
    summarize_head_constraint,
    verify_sha_map,
)
from lotrestore_report import (
    EXPECTED_RESERVEFIRST_SHAS,
    compute_continuous_head_drift,
    load_lr_telemetry,
    verify_and_summarize_p2_identities,
    verify_pilot_prefix_9files,
)
from reservefirst_report import compute_dual_stress_contrast, load_rf_telemetry
from restorescale_grid import ALL_SCALES, MISSING_SCALES
from tickstress_report import (
    BUY_FEE,
    SELL_FEE,
    TICK_YUAN as TICK_SIZE,
    read_projection_factors_and_limits,
)
from verify import key, nums, read, require, sha

EXPECTED_LOTRESTORE_SHAS = {
    "pilot": {
        "daily.csv": "22b56fc743445aafd5ef718667de5aa8909fc3965aafc245f30dce38e4a58e03",
        "daily.csv.cash.csv": "e7ac30f348b834d17f4ab2ce7f16a5aabca1441f668c61f8d8eed38219b7ecd5",
        "daily.csv.d5.csv": "25ff1ff9b0bd1e1785ece8935608610273036e01a647530580c44b6b9bb45ea9",
        "daily.csv.headfirst.csv": "63a371de2248fcb4024ed01b9c1e04d1ddaf3289f48fa4f057c1706e213cd3b5",
        "daily.csv.lotrestore.csv": "77758abb85316258ca10dfd73188d4c0be99475cf12984ebf967554796688f3e",
        "daily.csv.orders.csv": "924b0adcb2198ebcd441463d9b2bbf7eeac7f711dc582a269a6ed5148011f0e6",
        "daily.csv.reservefirst.csv": "5a91558958cefb949fcd87c415ad104892c38cbca0eeda18d567cd05374c6201",
        "daily.csv.sales.csv": "cdb2930297afd5890c03dc122f232fbca6e3e7683e7a8c44cd0d3396e7fbc3c2",
        "daily.csv.slots.csv": "3b3831072039155f12e0c7335ed05d3b19ffcf56d5bd848fc94fdde99eb39a1b",
    },
    "full": {
        "daily.csv": "8218e0749592303dc88ae18bbef2e06ec33344762cd6bd5fff7bf6dd405c030c",
        "daily.csv.cash.csv": "ad0f55798ee470cdef2086492a9a4caaccd589c9402f2b189cf421d836e9f979",
        "daily.csv.d5.csv": "0b7c541d418cf72fa9822b0ad1147c9f16518bf42ad0880d19c258573e8c3a49",
        "daily.csv.headfirst.csv": "a11b897fdd023525ce8415738008384e077d53084d983b3679f0dbaee26285f6",
        "daily.csv.lotrestore.csv": "2f021de10deec69722e558674a1a8506f8b86c6f0a4958db853dddcdf0d7d259",
        "daily.csv.orders.csv": "845bf25eaf0671e8affd43e02805342e7ebbd3ffa5eaa6384e4667e33a3f3d64",
        "daily.csv.reservefirst.csv": "a5c6a693edef87092acc61d8ac800391d76834548dde624d1a0491252494e19e",
        "daily.csv.sales.csv": "14a4368edc35f112bf921bd9be923c195bc22e0654e640282e07214ac5383639",
        "daily.csv.slots.csv": "0453241fa10ec08c48ded15a87995340d553f496a34519e8e305d1e14ab62473",
    },
}


def scale_arm_name(short, tag):
    base = {
        "E2": "headfirstE_eq2_c2",
        "R2": "reservefirstR2_eq2_c2",
        "P2": "lotrestoreP2_eq2_c2",
    }[short]
    return base if tag == "100m" else f"{base}_{tag}"


def load_arms_with_caps(root, arm_cap_map):
    """Multi-capital version of load_selected_arms (each arm explicitly matched by its frozen capital)."""
    rows = {}
    for r in read(root / "daily.csv"):
        arm = r["arm"]
        if arm not in arm_cap_map or int(float(r["capital"])) != arm_cap_map[arm]:
            continue
        k = key(r)
        require(k not in rows, f"duplicate daily key {k}")
        rows[k] = nums(r)
    for r in read(root / "daily.csv.d5.csv"):
        arm = r["arm"]
        if arm not in arm_cap_map or int(float(r["capital"])) != arm_cap_map[arm]:
            continue
        rows[key(r)].update(nums(r))

    hf_tel = {}
    for r in read(root / "daily.csv.headfirst.csv"):
        arm = r["arm"]
        if arm not in arm_cap_map or int(float(r["capital"])) != arm_cap_map[arm]:
            continue
        hf_tel[key(r)] = {c: (v if c in ("date", "arm") else float(v)) for c, v in r.items()}
    require(hf_tel.keys() == rows.keys(), f"headfirst.csv key coverage in {root}")

    slots = defaultdict(dict)
    for r in read(root / "daily.csv.slots.csv"):
        arm = r["arm"]
        if arm not in arm_cap_map or int(float(r["capital"])) != arm_cap_map[arm]:
            continue
        g = slots[key(r)]
        i = int(r["id"])
        require(i not in g, f"duplicate slot {key(r)} {i}")
        g[i] = tuple(float(r[c]) for c in ("head", "blocked", "submitted", "capacity", "allocation", "spent"))

    accounts = defaultdict(list)
    for (date, arm, cap), r in rows.items():
        acc = accounts[arm]
        prev = acc[-1]["nav"] if acc else float(cap)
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
        require(abs(wf) < 1e-8 and abs(wf_ex) < 1e-8, f"waterfall error on {(date, arm)}")

        g = slots[date, arm, cap]
        require(len(g) == r["selected_top"], f"slot count {(date, arm)}")
        require(abs(sum(v[5] for v in g.values()) - r["buy_spent"]) < 1e-6, f"spent sum {(date, arm)}")
        require(sum(v[5] > 0 for v in g.values()) == r["traded_top"], f"traded_top sum {(date, arm)}")
        r["slots_map"] = g
        for tag, flag in (("head", 1), ("tail", 0)):
            part = [v for v in g.values() if v[0] == flag]
            r[f"{tag}_orders"] = sum(1 for v in part if v[2] > 0)
            r[f"{tag}_fills"] = sum(1 for v in part if v[5] > 0)
            r[f"{tag}_paid_fee_incl"] = sum(v[5] for v in part)

        hf = hf_tel[date, arm, cap]
        require(abs(hf["budget"] - r["buy_budget"]) < 1e-6, f"budget mismatch {(date, arm)}")
        require(
            abs((hf["final_head_reserved"] + hf["final_tail_reserved"]) - hf["final_active_reserved"]) < 1e-4,
            f"head+tail reserved mismatch {(date, arm)}",
        )
        require(
            abs((hf["final_active_reserved"] + hf["remaining_slack"]) - hf["budget"]) < 1e-4,
            f"active+rem mismatch {(date, arm)}",
        )
        require(hf["final_active_reserved"] <= hf["budget"] + 1e-5, f"over-reserved {(date, arm)}")
        alloc_sum = sum(v[4] for v in g.values())
        require(abs(alloc_sum - hf["final_active_reserved"]) < 1e-4 and alloc_sum <= r["buy_budget"] + 1e-5, f"{arm} alloc sum")
        r["hf"] = hf
        acc.append(r)

    require(set(accounts.keys()) == set(arm_cap_map.keys()), f"missing arms in {root}")
    return accounts


def audit_arms_orders_lots_ticks(root, arm_cap_map, accounts, proj_by_date):
    """Multi-capital version of audit_selected_arms_orders_lots_ticks."""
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

        def _summarize_subset(sub_lots):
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
            return {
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
                "_pids": set(by_0.keys()),
            }

        head_lots = [l for l in lots_all if l["head"]]
        tail_lots = [l for l in lots_all if not l["head"]]
        lot_summaries[arm] = {
            "all": _summarize_subset(lots_all),
            "head": _summarize_subset(head_lots),
            "tail": _summarize_subset(tail_lots),
            "terminal_unclosed_lots": len(unclosed),
            "ledger_t0_yuan": ledger_t0_yuan,
            "unattributable_residual_yuan": abs(lots_pnl_yuan - ledger_t0_yuan),
        }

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
    return audit_info, lot_summaries


def summarize_r2_telemetry(r2_arr, mask):
    sub = [r for r, ok in zip(r2_arr, mask) if ok]
    trig = sum(int(r["rf"]["triggered"]) == 1 for r in sub)
    return {
        "sessions": len(sub),
        "r2_triggered_days": trig,
        "build_cut_reserved_fee_incl_yuan_sum": sum(r["rf"]["build_cut_reserved_yuan"] for r in sub),
        "crowded_by_build_fee_incl_yuan_sum": sum(r["rf"]["crowded_by_build_yuan"] for r in sub),
        "crowded_in_target_gap_fee_incl_yuan_sum": sum(r["rf"]["crowded_in_target_gap_yuan"] for r in sub),
        "head_cap_shared_gain_fee_incl_yuan_sum": sum(r["rf"]["head_cap_shared_gain_yuan"] for r in sub),
        "shared_build_head_slots_sum": int(sum(r["rf"]["shared_build_head_slots"] for r in sub)),
    }


def write_lossless_gzip(raw_path, gz_path):
    raw_bytes = Path(raw_path).read_bytes()
    gz_bytes = gzip.compress(raw_bytes, compresslevel=9, mtime=0)
    Path(gz_path).write_bytes(gz_bytes)
    rt_bytes = gzip.decompress(gz_bytes)
    require(rt_bytes == raw_bytes, f"gzip lossless round-trip failed for {gz_path}")
    return {
        "uncompressed_name": Path(raw_path).name,
        "uncompressed_bytes": len(raw_bytes),
        "uncompressed_sha256": sha(raw_path),
        "gzip_name": Path(gz_path).name,
        "gzip_bytes": len(gz_bytes),
        "gzip_sha256": sha(gz_path),
        "lossless_roundtrip_verified": True,
    }


def build_report(rs_root, work_ro, reservefirst_root, lotrestore_root, mode, out_json, out_csv=None, pilot_root=None):
    rs_audit = json.loads((rs_root / "d5a-metrics.json").read_bytes())["audit"]
    require(rs_audit["accounts"] == 9, "restorescale run grid has 9 accounts (20M/30M/50M x E2/R2/P2)")

    # 1. Verify ALL 8 v17 reservefirst SHAs (E2_100m) and ALL 9 v18 lotrestore SHAs (R2_100m & P2_100m)!
    rf_shas = verify_sha_map(reservefirst_root, EXPECTED_RESERVEFIRST_SHAS[mode], "reservefirst_v17_100m")
    lr_shas = verify_sha_map(lotrestore_root, EXPECTED_LOTRESTORE_SHAS[mode], "lotrestore_v18_100m")
    prefix_parity = verify_pilot_prefix_9files(rs_root, pilot_root) if (mode == "full" and pilot_root is not None) else None

    # 2. Load 9 newly simulated accounts (20M/30M/50M) + 3 read-only reused 100M accounts
    rs_cap_map = {}
    for tag, cap in MISSING_SCALES:
        for short in ("E2", "R2", "P2"):
            rs_cap_map[scale_arm_name(short, tag)] = cap
    e2_100_map = {"headfirstE_eq2_c2": 100_000_000}
    lr_100_map = {"reservefirstR2_eq2_c2": 100_000_000, "lotrestoreP2_eq2_c2": 100_000_000}

    acc_rs = load_arms_with_caps(rs_root, rs_cap_map)
    acc_e2_100 = load_arms_with_caps(reservefirst_root, e2_100_map)
    acc_lr_100 = load_arms_with_caps(lotrestore_root, lr_100_map)

    rf_tel_rs = load_rf_telemetry(rs_root)
    lr_tel_rs = load_lr_telemetry(rs_root)
    rf_tel_v17 = load_rf_telemetry(reservefirst_root)
    rf_tel_v18 = load_rf_telemetry(lotrestore_root)
    lr_tel_v18 = load_lr_telemetry(lotrestore_root)

    for arm, cap in rs_cap_map.items():
        for r in acc_rs[arm]:
            r["rf"] = rf_tel_rs[r["date"], arm, cap]
            r["lr"] = lr_tel_rs[r["date"], arm, cap]
    for r in acc_e2_100["headfirstE_eq2_c2"]:
        r["rf"] = rf_tel_v17[r["date"], "headfirstE_eq2_c2", 100_000_000]
    for arm in lr_100_map:
        for r in acc_lr_100[arm]:
            r["rf"] = rf_tel_v18[r["date"], arm, 100_000_000]
            r["lr"] = lr_tel_v18[r["date"], arm, 100_000_000]

    accounts = {**acc_rs, **acc_e2_100, **acc_lr_100}
    require(len(accounts) == 12, "all 12 continuous accounts loaded (4 scales x 3 arms)")

    dates = [r["date"] for r in accounts["lotrestoreP2_eq2_c2"]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/sessions {mode} {n}")
    for arm, arr in accounts.items():
        require([r["date"] for r in arr] == dates, f"calendar mismatch on {arm}")
        for i in range(n):
            require(
                abs(arr[i]["index2000"] - accounts["lotrestoreP2_eq2_c2"][i]["index2000"]) < 1e-12,
                f"index2000 mismatch on {arm} day {i}",
            )

    # 3. Single-pass projection read + physical-share, fee, price & lot-breadth audit across all 12 accounts
    n_sz = len((work_ro / "codes.txt").read_text(encoding="utf-8").split())
    factors_list, _refs, lim_dn_list, lim_up_list, _rets = read_projection_factors_and_limits(work_ro, dates, n_sz)
    proj_by_date = {d: (factors_list[i], lim_up_list[i], lim_dn_list[i]) for i, d in enumerate(dates)}

    audit_rs, lots_rs = audit_arms_orders_lots_ticks(rs_root, rs_cap_map, accounts, proj_by_date)
    audit_e2_100, lots_e2_100 = audit_arms_orders_lots_ticks(reservefirst_root, e2_100_map, accounts, proj_by_date)
    audit_lr_100, lots_lr_100 = audit_arms_orders_lots_ticks(lotrestore_root, lr_100_map, accounts, proj_by_date)
    lot_summaries = {**lots_rs, **lots_e2_100, **lots_lr_100}
    total_price_anomalies = audit_rs["price_anomalies"] + audit_e2_100["price_anomalies"] + audit_lr_100["price_anomalies"]
    total_unattributable = audit_rs["unattributable_events"] + audit_e2_100["unattributable_events"] + audit_lr_100["unattributable_events"]
    require(total_price_anomalies == 0 and total_unattributable == 0, "price/unattributable audit failed")

    masks = slice_masks(dates)

    # 4. Per-scale summaries: profiles, P2 same-state identities, R2 trigger telemetry, head drift, dual-stress contrasts
    scales_out = {}
    for tag, cap in ALL_SCALES:
        e2_name = scale_arm_name("E2", tag)
        r2_name = scale_arm_name("R2", tag)
        p2_name = scale_arm_name("P2", tag)

        p2_id = {sname: verify_and_summarize_p2_identities(accounts[p2_name], m) for sname, m in masks.items()}
        r2_tel = {sname: summarize_r2_telemetry(accounts[r2_name], m) for sname, m in masks.items()}

        profiles = {}
        for short, arm in (("E2", e2_name), ("R2", r2_name), ("P2", p2_name)):
            arr = accounts[arm]
            by_slice = {}
            for sname, m in masks.items():
                sub = [r for r, ok in zip(arr, m) if ok]
                sdates = [r["date"] for r in sub]
                mdd_nav, cum_nav = max_drawdown_from_returns([r["ret"] for r in sub])
                mdd_ex, cum_ex = max_drawdown_from_returns([r["ex"] for r in sub])
                mdd_net, cum_net = max_drawdown_from_returns([r["net"] for r in sub])
                by_slice[sname] = {
                    "sessions": len(sub),
                    "opening_nav_mean_yuan": fmean(r["prev_nav"] for r in sub),
                    "opening_nav_first_yuan": sub[0]["prev_nav"],
                    "ending_nav_last_yuan": sub[-1]["nav"],
                    "ex": series_stats([r["ex_bp"] for r in sub], sdates),
                    "net": series_stats([r["net_bp"] for r in sub], sdates),
                    "cum_nav_return": cum_nav,
                    "nav_max_drawdown": mdd_nav,
                    "cum_ex_excess": cum_ex,
                    "ex_max_drawdown": mdd_ex,
                    "cum_net_excess": cum_net,
                    "net_max_drawdown": mdd_net,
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
                    "base_buy_ex_fee_yuan_sum": sum(r["base_buy"] for r in sub),
                    "base_sell_ex_fee_yuan_sum": sum(r["base_sell"] for r in sub),
                    "total_stock_turnover_ex_fee_yuan_sum": sum(
                        r["entry_buy"] + r["exit_sell"] + r["base_buy"] + r["base_sell"] for r in sub
                    ),
                    "head_orders_sum": int(sum(r["head_orders"] for r in sub)),
                    "head_fills_sum": int(sum(r["head_fills"] for r in sub)),
                    "t0_fee_yuan_sum": sum(r["cost_yuan"] for r in sub),
                    "base_fee_yuan_sum": sum(r["base_fee"] for r in sub),
                    "future_fee_yuan_sum": sum(r["future_fee"] for r in sub),
                    "impact_yuan_sum": sum(r["impact"] for r in sub),
                    "t0_tick1_fee_bp_mean": fmean(r["t0_tick1_fee_bp"] for r in sub),
                    "t0_bp1_fee_bp_mean": fmean(r["t0_bp1_fee_bp"] for r in sub),
                    "all_equity_tick1_fee_bp_mean": fmean(r["all_tick1_fee_bp"] for r in sub),
                    "all_equity_bp1_fee_bp_mean": fmean(r["all_bp1_fee_bp"] for r in sub),
                    "budget_and_head_constraint_fee_incl": summarize_head_constraint(arr, m),
                }
            profiles[short] = {
                "arm_name": arm,
                "by_slice": by_slice,
                "full_lot_breadth": strip_private(lot_summaries[arm]),
            }

        contrasts = {
            "primary_P2_minus_E2": compute_dual_stress_contrast(accounts, p2_name, e2_name, dates, masks),
            "aux_P2_minus_R2": compute_dual_stress_contrast(accounts, p2_name, r2_name, dates, masks),
            "aux_R2_minus_E2": compute_dual_stress_contrast(accounts, r2_name, e2_name, dates, masks),
        }
        drift = {
            "P2_vs_E2_head_drift": compute_continuous_head_drift(
                accounts[p2_name], accounts[e2_name], lot_summaries[p2_name], lot_summaries[e2_name]
            ),
            "P2_vs_R2_head_drift": compute_continuous_head_drift(
                accounts[p2_name], accounts[r2_name], lot_summaries[p2_name], lot_summaries[r2_name]
            ),
        }
        scales_out[tag] = {
            "capital_yuan": cap,
            "source": "reused_readonly_v17_v18" if tag == "100m" else "newly_simulated_v19",
            "p2_same_state_identity_audit": p2_id,
            "r2_telemetry": r2_tel,
            "continuous_head_drift": drift,
            "profiles": profiles,
            "contrasts": contrasts,
        }

    # 5. Strictly anonymous daily CSV (uncompressed kept on server + lossless gzip for <= 4 MiB export)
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
            # Per-scale P2/R2 constraint & restore telemetry
            fieldnames.extend([
                f"s{tag}_R2_triggered",
                f"s{tag}_R2_build_cut_fee_incl",
                f"s{tag}_P2_r2_triggered",
                f"s{tag}_P2_free_cash_fee_incl",
                f"s{tag}_P2_target_fee_incl",
                f"s{tag}_P2_ref_e2_build_res_fee_incl",
                f"s{tag}_P2_ref_r2_build_res_fee_incl",
                f"s{tag}_P2_actual_build_res_fee_incl",
                f"s{tag}_P2_t0_reserve_fee_incl",
                f"s{tag}_P2_restore_budget_fee_incl",
                f"s{tag}_P2_elig_nonhead_gap_fee_incl",
                f"s{tag}_P2_head_excl_fee_incl",
                f"s{tag}_P2_restored_build_res_fee_incl",
                f"s{tag}_P2_rem_restore_cash_fee_incl",
                f"s{tag}_P2_rem_exhausted_fee_incl",
                f"s{tag}_P2_rem_sublot_fee_incl",
                f"s{tag}_P2_restored_lots",
                f"s{tag}_P2_restored_slots",
                f"s{tag}_P2_active_fill_diffs",
            ])
            for short in ("E2", "R2", "P2"):
                p = f"s{tag}_{short}"
                fieldnames.extend([
                    f"{p}_prev_nav", f"{p}_nav", f"{p}_ex_bp", f"{p}_net_bp",
                    f"{p}_t0_direct_bp", f"{p}_t0_carry_bp", f"{p}_base_alpha_bp", f"{p}_cash_drag_bp",
                    f"{p}_im_beta_bp", f"{p}_im_basis_bp", f"{p}_future_contracts", f"{p}_opening_cash_ratio",
                    f"{p}_buffer_fee_incl", f"{p}_head_cap_fee_incl", f"{p}_buf_lt_hcap",
                    f"{p}_budget_fee_incl", f"{p}_head_reserved_fee_incl",
                    f"{p}_entry_buy_ex_fee", f"{p}_exit_sell_ex_fee", f"{p}_buy_spent_fee_incl",
                    f"{p}_base_buy_ex_fee", f"{p}_base_sell_ex_fee",
                    f"{p}_t0_fee_yuan", f"{p}_base_fee_yuan", f"{p}_future_fee_yuan", f"{p}_impact_yuan",
                    f"{p}_head_fills", f"{p}_remaining_names",
                    f"{p}_t0_tick1_fee_bp", f"{p}_t0_bp1_fee_bp",
                    f"{p}_all_tick1_fee_bp", f"{p}_all_bp1_fee_bp",
                ])
            for ctag in ("P2_E2", "P2_R2", "R2_E2"):
                p = f"s{tag}_{ctag}"
                fieldnames.extend([
                    f"{p}_ex0_bp", f"{p}_net0_bp",
                    f"{p}_t0_ex0_5t_bp", f"{p}_t0_ex1_0t_bp", f"{p}_t0_ex1_0bp_bp",
                    f"{p}_all_ex0_5t_bp", f"{p}_all_ex1_0t_bp", f"{p}_all_ex1_0bp_bp",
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
                    "index2000_bp": accounts["lotrestoreP2_eq2_c2"][i]["index2000"] * 1e4,
                }
                for tag, _cap in ALL_SCALES:
                    e2_n = scale_arm_name("E2", tag)
                    r2_n = scale_arm_name("R2", tag)
                    p2_n = scale_arm_name("P2", tag)
                    rfz = accounts[r2_n][i]["rf"]
                    lrz = accounts[p2_n][i]["lr"]
                    row_out.update({
                        f"s{tag}_R2_triggered": int(rfz["triggered"]),
                        f"s{tag}_R2_build_cut_fee_incl": rfz["build_cut_reserved_yuan"],
                        f"s{tag}_P2_r2_triggered": int(lrz["r2_triggered"]),
                        f"s{tag}_P2_free_cash_fee_incl": lrz["free_cash_yuan"],
                        f"s{tag}_P2_target_fee_incl": lrz["target_yuan"],
                        f"s{tag}_P2_ref_e2_build_res_fee_incl": lrz["ref_e2_build_reserved_yuan"],
                        f"s{tag}_P2_ref_r2_build_res_fee_incl": lrz["ref_r2_build_reserved_yuan"],
                        f"s{tag}_P2_actual_build_res_fee_incl": lrz["actual_p2_build_reserved_yuan"],
                        f"s{tag}_P2_t0_reserve_fee_incl": lrz["t0_reserve_yuan"],
                        f"s{tag}_P2_restore_budget_fee_incl": lrz["restore_budget_yuan"],
                        f"s{tag}_P2_elig_nonhead_gap_fee_incl": lrz["eligible_nonhead_gap_yuan"],
                        f"s{tag}_P2_head_excl_fee_incl": lrz["head_trimmed_build_excluded_yuan"],
                        f"s{tag}_P2_restored_build_res_fee_incl": lrz["restored_build_reserved_yuan"],
                        f"s{tag}_P2_rem_restore_cash_fee_incl": lrz["remaining_restore_cash_yuan"],
                        f"s{tag}_P2_rem_exhausted_fee_incl": lrz["rem_reason_exhausted_nonhead_yuan"],
                        f"s{tag}_P2_rem_sublot_fee_incl": lrz["rem_reason_sublot_price_yuan"],
                        f"s{tag}_P2_restored_lots": int(lrz["restored_lots"]),
                        f"s{tag}_P2_restored_slots": int(lrz["restored_slots"]),
                        f"s{tag}_P2_active_fill_diffs": int(lrz["same_state_active_fill_diffs"]),
                    })
                    for short, arm in (("E2", e2_n), ("R2", r2_n), ("P2", p2_n)):
                        p = f"s{tag}_{short}"
                        r = accounts[arm][i]
                        hf = r["hf"]
                        row_out.update({
                            f"{p}_prev_nav": r["prev_nav"], f"{p}_nav": r["nav"],
                            f"{p}_ex_bp": r["ex_bp"], f"{p}_net_bp": r["net_bp"],
                            f"{p}_t0_direct_bp": r["direct_bp"], f"{p}_t0_carry_bp": r["carry_bp"],
                            f"{p}_base_alpha_bp": r["base_alpha_bp"], f"{p}_cash_drag_bp": r["cash_drag_bp"],
                            f"{p}_im_beta_bp": r["im_beta_bp"], f"{p}_im_basis_bp": r["im_basis_bp"],
                            f"{p}_future_contracts": r["future_contracts"], f"{p}_opening_cash_ratio": r["opening_cash_ratio"],
                            f"{p}_buffer_fee_incl": hf["buffer_yuan"], f"{p}_head_cap_fee_incl": hf["head_cap_yuan"],
                            f"{p}_buf_lt_hcap": int(hf["buffer_lt_head_cap"]),
                            f"{p}_budget_fee_incl": hf["budget"], f"{p}_head_reserved_fee_incl": hf["final_head_reserved"],
                            f"{p}_entry_buy_ex_fee": r["entry_buy"], f"{p}_exit_sell_ex_fee": r["exit_sell"],
                            f"{p}_buy_spent_fee_incl": r["buy_spent"],
                            f"{p}_base_buy_ex_fee": r["base_buy"], f"{p}_base_sell_ex_fee": r["base_sell"],
                            f"{p}_t0_fee_yuan": r["cost_yuan"], f"{p}_base_fee_yuan": r["base_fee"],
                            f"{p}_future_fee_yuan": r["future_fee"], f"{p}_impact_yuan": r["impact"],
                            f"{p}_head_fills": r["head_fills"], f"{p}_remaining_names": r["remaining_names"],
                            f"{p}_t0_tick1_fee_bp": r["t0_tick1_fee_bp"], f"{p}_t0_bp1_fee_bp": r["t0_bp1_fee_bp"],
                            f"{p}_all_tick1_fee_bp": r["all_tick1_fee_bp"], f"{p}_all_bp1_fee_bp": r["all_bp1_fee_bp"],
                        })
                    for ctag, lhs, rhs in (("P2_E2", p2_n, e2_n), ("P2_R2", p2_n, r2_n), ("R2_E2", r2_n, e2_n)):
                        la, ra = accounts[lhs][i], accounts[rhs][i]
                        exd = la["ex_bp"] - ra["ex_bp"]
                        t0_t1d = la["t0_tick1_fee_bp"] - ra["t0_tick1_fee_bp"]
                        t0_b1d = la["t0_bp1_fee_bp"] - ra["t0_bp1_fee_bp"]
                        all_t1d = la["all_tick1_fee_bp"] - ra["all_tick1_fee_bp"]
                        all_b1d = la["all_bp1_fee_bp"] - ra["all_bp1_fee_bp"]
                        p = f"s{tag}_{ctag}"
                        row_out.update({
                            f"{p}_ex0_bp": exd,
                            f"{p}_net0_bp": la["net_bp"] - ra["net_bp"],
                            f"{p}_t0_ex0_5t_bp": exd - 0.5 * t0_t1d,
                            f"{p}_t0_ex1_0t_bp": exd - t0_t1d,
                            f"{p}_t0_ex1_0bp_bp": exd - t0_b1d,
                            f"{p}_all_ex0_5t_bp": exd - 0.5 * all_t1d,
                            f"{p}_all_ex1_0t_bp": exd - all_t1d,
                            f"{p}_all_ex1_0bp_bp": exd - all_b1d,
                        })
                w.writerow(row_out)
        csv_info = write_lossless_gzip(out_csv_path, gz_path)

    report = {
        "schema": "restorescale-v19-report",
        "mode": mode,
        "sessions": n,
        "capitals_yuan": [cap for _, cap in ALL_SCALES],
        "target_cash_pct": 2,
        "non_independence_and_scope_notice": {
            "shared_dates_not_independent": "All 4 capital tiers (20M/30M/50M/100M) share the exact same 308 trading dates and SZ CSI2000 panel; they MUST NOT be treated as independent samples.",
            "no_scale_selection": "Implementation evidence only; zero parameter tuning and zero scale selection.",
            "reused_100m_readonly": "100M E2/R2/P2 are strictly reused read-only from SHA-verified v17/v18 ledgers without re-simulation.",
        },
        "fee_labeling_convention": {
            "fee_incl_fields": "free_cash, target, build_reserved, restored_build_reserved, restore_budget, remaining_restore_cash, head_cap, t0_reserve, buffer, budget, reserved, buy_spent include buy_fee=0.00009 (含买费 0.9bp)",
            "ex_fee_fields": "entry_buy, exit_sell, base_buy, base_sell, total_stock_turnover are pure trade notional excluding exchange fees (不含费成交额)",
        },
        "dual_stress_convention": {
            "t0_two_leg": "Extra 0.5/1.0 tick or 1bp applied ONLY to T0 entry/exit stock fills",
            "all_equity_incl_base": "Extra 0.5/1.0 tick or 1bp applied to ALL stock fills (T0 + Base Build/Reduce/Repair), zero double-counting",
            "stress_sensitivity_only": True,
            "no_claim_original_price_omitted_impact": True,
            "no_double_counting_existing_impact_or_fees": True,
        },
        "verification": {
            "d5_independent_audit_restorescale_9arms": rs_audit,
            "reused_v17_reservefirst_100m_8files_shas_verified": rf_shas,
            "reused_v18_lotrestore_100m_9files_shas_verified": lr_shas,
            "pilot_prefix_parity_9files": prefix_parity,
            "orders_physical_share_and_price_audit": {
                "newly_simulated_9arms_20m_30m_50m": audit_rs,
                "reused_v17_E2_100m": audit_e2_100,
                "reused_v18_R2_P2_100m": audit_lr_100,
                "total_price_anomalies": total_price_anomalies,
                "total_unattributable_events": total_unattributable,
            },
        },
        "scales": scales_out,
        "daily_csv_export": csv_info,
    }
    Path(out_json).write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        summary = {"mode": mode, "sessions": n, "price_anomalies": total_price_anomalies, "unattributable": total_unattributable}
        for tag, _cap in ALL_SCALES:
            c = scales_out[tag]["contrasts"]["primary_P2_minus_E2"]["dev_308"]
            c1 = scales_out[tag]["contrasts"]["primary_P2_minus_E2"]["first_154"]
            c2 = scales_out[tag]["contrasts"]["primary_P2_minus_E2"]["second_154"]
            pid = scales_out[tag]["p2_same_state_identity_audit"]["dev_308"]
            summary[tag] = {
                "P2_E2_ex0_308": round(c["ex_0tick"]["mean_bp"], 4),
                "P2_E2_ex0_t": round(c["ex_0tick"]["t_hac5"], 2),
                "P2_E2_all_1t_308": round(c["all_equity_incl_base_stress"]["ex_1_0tick"]["mean_bp"], 4),
                "P2_E2_all_1t_t": round(c["all_equity_incl_base_stress"]["ex_1_0tick"]["t_hac5"], 2),
                "P2_E2_ex0_h1": round(c1["ex_0tick"]["mean_bp"], 4),
                "P2_E2_ex0_h2": round(c2["ex_0tick"]["mean_bp"], 4),
                "P2_trig_days": pid["r2_triggered_days"],
                "P2_restored_days": pid["restored_positive_days"],
                "P2_restored_e8": round(pid["restored_build_reserved_fee_incl_yuan_sum"] / 1e8, 4),
            }
        summary["csv_gzip_bytes"] = csv_info["gzip_bytes"] if csv_info else None
        print(json.dumps(summary, indent=2))
    else:
        print(json.dumps({"mode": mode, "sessions": n, "pilot_verified": True, "price_anomalies": total_price_anomalies}))


if __name__ == "__main__":
    rs_root = Path(sys.argv[1])
    work_ro = Path(sys.argv[2])
    reservefirst_root = Path(sys.argv[3])
    lotrestore_root = Path(sys.argv[4])
    mode = sys.argv[5]
    out_json = Path(sys.argv[6])
    out_csv = Path(sys.argv[7]) if len(sys.argv) > 7 and sys.argv[7] != "-" else None
    pilot_root = Path(sys.argv[8]) if len(sys.argv) > 8 else None
    build_report(rs_root, work_ro, reservefirst_root, lotrestore_root, mode, out_json, out_csv, pilot_root)
