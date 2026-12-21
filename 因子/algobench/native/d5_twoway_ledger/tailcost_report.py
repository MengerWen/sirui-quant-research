"""[tailcost] v22：只读复用 v21 V2 与 v20 U2 旧账，检验尾部新增收益能否由事前 20 日头部入选史（H/N）与事前一跳相对成本（100/参考价）辨别。

严格只读（零新臂、零重跑、零训练、零新 SQL、零调参、零逐股标识导出）：
- 验签复用 v21 roomtail（11 文件）与 v20 cashroom（10 文件）全四档（20M/30M/50M/100M）；
- 精确复现 v21 V2 尾部 11,146 / 11,241 / 9,210 / 445 笔（含顺延），逐日对拍 v21，并核查全期独有新股是否含 V2 头部成交（若含则分拆）；
- 事前 H/N 定义：过去 20 交易日 [t-20..t-1] 中至少一次入选原 D4b 完整前 2% 头部名额为 H，否则 N（每日先冻结再更新，禁用成交与未来身份；前 20 日单列）；
- 事前一跳成本定义：当日发单前可验的原参考价 pre_tick_bp = 100.0 / ref_price_yuan（严禁事后成交价；缺失严格隔离；按全日尾部正申请中位数分层，等于中位归低）；
- 主对照（满 20 日后 288 天）：同日同排名段（2-3%/3-4%/4-5%）× 成本高低两层内 H 减 N，按较小含费申请总额等额缩放，保留未成交与空日，按开仓日原 V2 prev_nav 计 bp，报 0 跳与额外各 1 跳（及 0.5t/1bp）；
- 辅助对照：同日同排名段 × H/N 内低成本减高成本（同法匹配），以及未控成本同日同排名段内 H 减 N；
- 报告共同支持名额/金额与未匹配损益、分组独立盈利覆盖、前半有史 134 日与后半 154 日及末 60 日 HAC5，输出无损 gzip 匿名日表（任务区 <= 0.85 MiB）。
"""
from collections import defaultdict
import csv
from dataclasses import dataclass
import json
import math
from pathlib import Path
from statistics import fmean, median
import sys

from cashroom_report import u2_arm_name
from exitcapacity_report import series_stats
from headcash_report import verify_sha_map
from priorreach_report import RANK_BANDS, compute_rank_pool_sizes, rank_band_cuts
from restorescale_report import load_arms_with_caps, write_lossless_gzip
from roomtail_grid import ALL_SCALES
from roomtail_report import (
    EXPECTED_CASHROOM_SHAS,
    audit_arms_with_per_stock_maps,
    v2_arm_name,
)
from tickstress_report import BUY_FEE, SELL_FEE, TICK_YUAN, read_projection_factors_and_limits
from verify import read, require

EXPECTED_ROOMTAIL_SHAS = {
    "pilot": {
        "daily.csv": "354442780fd17159a3df9e9d768ed28d620b2e7971239f444a4a28662e3b3d66",
        "daily.csv.cash.csv": "ef96ae3912172ae67fb2c46ccec5a9bc03fd9152bdb1357657d20824051017a2",
        "daily.csv.cashroom.csv": "3ef0ab05a73b563c68c1f7ebf3b645da80b32c18fe1c6e712c1ed134a0813860",
        "daily.csv.d5.csv": "8e72c0fffe2d37b8d46c895605b4012648887bcb4bd926b79eeec02c2e6f86ce",
        "daily.csv.headfirst.csv": "7f6a4cc61306b7b5c60ef418f6d4935c7ee7f599e671632f3ed0e132ed5398af",
        "daily.csv.lotrestore.csv": "b985da6b8d1f7d2bca219633797725fcb99c23fdb916c1e4546c9703359c9f80",
        "daily.csv.orders.csv": "9768c357ee989b1fd4d85c0145614082b4a1c93adad0638dd6d999b85971bcd3",
        "daily.csv.reservefirst.csv": "78b4c42130aaec491453b7115a4b53fe5cdd5b87b07c8e0703b0499e18485f55",
        "daily.csv.roomtail.csv": "f3022f749a6c30f326be3c8afe4f5c092ad163791c7785fb78f50ceffbb06f08",
        "daily.csv.sales.csv": "162dc6baf920582eea14f192600c681611b14c37be760da466c31bd945aba47f",
        "daily.csv.slots.csv": "17cfe0ea1a654de636a54ce0440a9bbbead3cb864093b47434a0f33bd83be0c3",
    },
    "full": {
        "daily.csv": "57c571c425aba85ed84ef336154196bb3d9418d6d4fb8079fd44f0f8ac84e5c4",
        "daily.csv.cash.csv": "022793129d07afde83fccc9e28879901e462050ebebd2abf7112252217fc847b",
        "daily.csv.cashroom.csv": "344d578225059bc6eec1bb3ac828dd7cd6afef0c2596bc3a9afada8641888464",
        "daily.csv.d5.csv": "3d9366b9cd6a34f79b972a3175038c88cad9b317cbb953a93a6024f2e2960cbc",
        "daily.csv.headfirst.csv": "06c256fe3fdd777659f3fe16a959499de33d5408dc738c4e4f864e310574fc27",
        "daily.csv.lotrestore.csv": "3902976559fc65f98d40741daab7b7abb58c1f2a29062361095d508bc9ac7c6b",
        "daily.csv.orders.csv": "5955a30862a62314687dcdce0f8d7c806df77a73058bfc8dac4394931382c58d",
        "daily.csv.reservefirst.csv": "bb986aa4316a1e291221a0ccf60b49a613cce64d6bb422d10f3da3cd3efe9176",
        "daily.csv.roomtail.csv": "08aa3b34abafeb271cd0bd3c366434e4edb1b3efd36d2bb5dd58a7b7977d9b0c",
        "daily.csv.sales.csv": "96037b64926ec0a14f90676d11a97694adc9471b357a9f4f7824e2a47cad8650",
        "daily.csv.slots.csv": "4876103c6f2226d1ddafb5569ae7ca8bc1253fba2e93f41397d2fb67a92fdc67",
    },
}

EXPECTED_V2_TAIL_LOTS_FULL = {"20m": 11146, "30m": 11241, "50m": 9210, "100m": 445}
EXPECTED_V2_UNIQ_NEW_FULL = {"20m": 216, "30m": 218, "50m": 201, "100m": 16}


@dataclass
class V2TailSlot:
    day_idx: int
    date: str
    panel_id: int
    rank_band: str
    prev_nav: float
    raw_req_shares: float
    req_yuan: float       # pre-order reserved fee-incl = raw * limit * (1 + buy_fee)
    limit_yuan: float
    ref_price_yuan: float # pre-order projection reference price (NaN if missing)
    filled_shares: float
    entry_yuan_ex_fee: float
    net_pnl_0_yuan: float
    tick1_fee_yuan: float
    bp1_fee_yuan: float
    carried: bool

    @property
    def is_zero_req(self):
        return self.raw_req_shares <= 0.0

    @property
    def is_pos_req(self):
        return self.raw_req_shares > 0.0 and self.req_yuan > 0.0

    @property
    def is_filled(self):
        return self.filled_shares > 0.0

    @property
    def has_valid_ref(self):
        return math.isfinite(self.ref_price_yuan) and self.ref_price_yuan > 0.0

    @property
    def pre_tick_bp(self):
        return (100.0 / self.ref_price_yuan) if self.has_valid_ref else math.nan

    @property
    def net_pnl_05t_yuan(self):
        return self.net_pnl_0_yuan - 0.5 * self.tick1_fee_yuan

    @property
    def net_pnl_1t_yuan(self):
        return self.net_pnl_0_yuan - self.tick1_fee_yuan

    @property
    def net_pnl_1bp_yuan(self):
        return self.net_pnl_0_yuan - self.bp1_fee_yuan


def assign_rolling_head_roster_hn(n_days, head_roster_by_day, tail_slots_by_day, *, window=20):
    """严格先冻结再更新（仅用 [t-window .. t-1] 完整前 2% 头部名额，禁用成交与未来信息）。"""
    out = []
    for t in range(n_days):
        lo = max(0, t - window)
        win_set = set().union(*head_roster_by_day[lo:t]) if t > lo else set()
        ready = (t >= window)
        day_map = {}
        for s in tail_slots_by_day[t]:
            day_map[s.panel_id] = ("H" if s.panel_id in win_set else "N", ready)
        out.append(day_map)
    return out


def assign_day_cost_layers(day_slots):
    """按当日全日尾部正申请的事前一跳成本（100/参考价）中位数分层；等于中位归 low，缺失隔离。"""
    pos_valid = [s for s in day_slots if s.is_pos_req and s.has_valid_ref]
    if not pos_valid:
        return None, {s.panel_id: ("zero_req" if s.is_zero_req else "missing_ref") for s in day_slots}
    med_cost = median(s.pre_tick_bp for s in pos_valid)
    layer_map = {}
    for s in day_slots:
        if s.is_zero_req:
            layer_map[s.panel_id] = "zero_req"
        elif not s.has_valid_ref:
            layer_map[s.panel_id] = "missing_ref"
        else:
            layer_map[s.panel_id] = "low" if s.pre_tick_bp <= med_cost else "high"
    return med_cost, layer_map


def _matched_day_contrast(day_slots, prev_nav, strata_fn, side_fn, left_val, right_val):
    """通用单日分层等额缩放匹配器（仅双侧均有正申请的格按 min(R_L, R_R) 等额缩放，保留未成与空日）。"""
    cells = defaultdict(lambda: {left_val: [], right_val: []})
    zero_req = missing_ref = 0
    for s in day_slots:
        if s.is_zero_req:
            zero_req += 1
            continue
        st = strata_fn(s)
        if st is None:
            missing_ref += 1
            continue
        sd = side_fn(s)
        if sd in (left_val, right_val):
            cells[st][sd].append(s)

    m_cells = u_cells = 0
    m_l_slots = m_r_slots = u_l_slots = u_r_slots = 0
    m_req = u_l_req = u_r_req = 0.0
    m0_l = m0_r = m05_l = m05_r = m1_l = m1_r = mb1_l = mb1_r = 0.0
    u0_l = u0_r = u1_l = u1_r = 0.0

    for st_key, buckets in cells.items():
        ls, rs = buckets[left_val], buckets[right_val]
        rl = sum(s.req_yuan for s in ls)
        rr = sum(s.req_yuan for s in rs)
        p0l, p0r = sum(s.net_pnl_0_yuan for s in ls), sum(s.net_pnl_0_yuan for s in rs)
        p05l, p05r = sum(s.net_pnl_05t_yuan for s in ls), sum(s.net_pnl_05t_yuan for s in rs)
        p1l, p1r = sum(s.net_pnl_1t_yuan for s in ls), sum(s.net_pnl_1t_yuan for s in rs)
        pb1l, pb1r = sum(s.net_pnl_1bp_yuan for s in ls), sum(s.net_pnl_1bp_yuan for s in rs)
        if rl > 0.0 and rr > 0.0:
            mr = min(rl, rr)
            fl, fr = mr / rl, mr / rr
            m_cells += 1
            m_l_slots += len(ls)
            m_r_slots += len(rs)
            m_req += mr
            m0_l += p0l * fl
            m0_r += p0r * fr
            m05_l += p05l * fl
            m05_r += p05r * fr
            m1_l += p1l * fl
            m1_r += p1r * fr
            mb1_l += pb1l * fl
            mb1_r += pb1r * fr
        elif rl > 0.0 or rr > 0.0:
            u_cells += 1
            u_l_slots += len(ls)
            u_r_slots += len(rs)
            u_l_req += rl
            u_r_req += rr
            u0_l += p0l
            u0_r += p0r
            u1_l += p1l
            u1_r += p1r

    inv = 1e4 / prev_nav
    return {
        "matched_cells": m_cells,
        "unmatched_cells": u_cells,
        "zero_req_slots": zero_req,
        "missing_ref_slots": missing_ref,
        "matched_left_slots": m_l_slots,
        "matched_right_slots": m_r_slots,
        "unmatched_left_slots": u_l_slots,
        "unmatched_right_slots": u_r_slots,
        "matched_req_per_side_yuan": m_req,
        "unmatched_left_req_yuan": u_l_req,
        "unmatched_right_req_yuan": u_r_req,
        "unmatched_left_pnl0_yuan": u0_l,
        "unmatched_right_pnl0_yuan": u0_r,
        "unmatched_left_pnl1t_yuan": u1_l,
        "unmatched_right_pnl1t_yuan": u1_r,
        "diff_0t_bp": (m0_l - m0_r) * inv,
        "diff_05t_bp": (m05_l - m05_r) * inv,
        "diff_1t_bp": (m1_l - m1_r) * inv,
        "diff_1bp_bp": (mb1_l - mb1_r) * inv,
        "left_0t_bp": m0_l * inv,
        "right_0t_bp": m0_r * inv,
        "left_1t_bp": m1_l * inv,
        "right_1t_bp": m1_r * inv,
    }


def summarize_matched_series(day_recs, dates, mask):
    idxs = [i for i, ok in enumerate(mask) if ok]
    sub = [day_recs[i] for i in idxs]
    sdates = [dates[i] for i in idxs]
    return {
        "sessions": len(sub),
        "common_support_days": sum(1 for r in sub if r["matched_cells"] > 0),
        "matched_cells_sum": sum(r["matched_cells"] for r in sub),
        "unmatched_cells_sum": sum(r["unmatched_cells"] for r in sub),
        "zero_req_slots_sum": sum(r["zero_req_slots"] for r in sub),
        "missing_ref_slots_sum": sum(r["missing_ref_slots"] for r in sub),
        "matched_left_slots_sum": sum(r["matched_left_slots"] for r in sub),
        "matched_right_slots_sum": sum(r["matched_right_slots"] for r in sub),
        "unmatched_left_slots_sum": sum(r["unmatched_left_slots"] for r in sub),
        "unmatched_right_slots_sum": sum(r["unmatched_right_slots"] for r in sub),
        "matched_req_per_side_fee_incl_yuan_sum": sum(r["matched_req_per_side_yuan"] for r in sub),
        "unmatched_left_req_fee_incl_yuan_sum": sum(r["unmatched_left_req_yuan"] for r in sub),
        "unmatched_right_req_fee_incl_yuan_sum": sum(r["unmatched_right_req_yuan"] for r in sub),
        "unmatched_left_pnl0_yuan_sum": sum(r["unmatched_left_pnl0_yuan"] for r in sub),
        "unmatched_right_pnl0_yuan_sum": sum(r["unmatched_right_pnl0_yuan"] for r in sub),
        "unmatched_left_pnl1t_yuan_sum": sum(r["unmatched_left_pnl1t_yuan"] for r in sub),
        "unmatched_right_pnl1t_yuan_sum": sum(r["unmatched_right_pnl1t_yuan"] for r in sub),
        "diff_0t": series_stats([r["diff_0t_bp"] for r in sub], sdates),
        "diff_05t": series_stats([r["diff_05t_bp"] for r in sub], sdates),
        "diff_1t": series_stats([r["diff_1t_bp"] for r in sub], sdates),
        "diff_1bp": series_stats([r["diff_1bp_bp"] for r in sub], sdates),
        "left_0t_bp_mean": fmean(r["left_0t_bp"] for r in sub) if sub else 0.0,
        "right_0t_bp_mean": fmean(r["right_0t_bp"] for r in sub) if sub else 0.0,
        "left_1t_bp_mean": fmean(r["left_1t_bp"] for r in sub) if sub else 0.0,
        "right_1t_bp_mean": fmean(r["right_1t_bp"] for r in sub) if sub else 0.0,
    }


def summarize_group_independent(slots_by_day, dates, mask, predicate):
    idxs = [i for i, ok in enumerate(mask) if ok]
    sdates = [dates[i] for i in idxs]
    by0, by1 = defaultdict(float), defaultdict(float)
    n_slots = zero_req = sub_unfilled = filled = carried = 0
    req_sum = entry_sum = p0_sum = p1_sum = t1_sum = 0.0
    daily_0, daily_1 = [], []
    costs = []

    for i in idxs:
        day_s = [s for s in slots_by_day[i] if predicate(i, s)]
        pnav = slots_by_day[i][0].prev_nav if slots_by_day[i] else 1.0
        d0 = d1 = 0.0
        for s in day_s:
            n_slots += 1
            if s.is_zero_req:
                zero_req += 1
            elif not s.is_filled:
                sub_unfilled += 1
            if s.is_pos_req and s.has_valid_ref:
                costs.append(s.pre_tick_bp)
            req_sum += s.req_yuan
            if s.is_filled:
                filled += 1
                if s.carried:
                    carried += 1
                entry_sum += s.entry_yuan_ex_fee
                p0_sum += s.net_pnl_0_yuan
                p1_sum += s.net_pnl_1t_yuan
                t1_sum += s.tick1_fee_yuan
                by0[s.panel_id] += s.net_pnl_0_yuan
                by1[s.panel_id] += s.net_pnl_1t_yuan
                d0 += s.net_pnl_0_yuan
                d1 += s.net_pnl_1t_yuan
        daily_0.append(d0 / pnav * 1e4)
        daily_1.append(d1 / pnav * 1e4)

    dist = len(by0)
    pos0 = sum(1 for v in by0.values() if v > 0.0)
    pos1 = sum(1 for v in by1.values() if v > 0.0)
    return {
        "sessions": len(idxs),
        "slots": n_slots,
        "zero_req_slots": zero_req,
        "submitted_unfilled_slots": sub_unfilled,
        "filled_lots": filled,
        "carried_lots": carried,
        "req_fee_incl_yuan_sum": req_sum,
        "entry_ex_fee_yuan_sum": entry_sum,
        "net_pnl_0_yuan_sum": p0_sum,
        "net_pnl_1t_yuan_sum": p1_sum,
        "tick1_fee_yuan_sum": t1_sum,
        "ret_on_entry_0t_bp": (p0_sum / entry_sum * 1e4) if entry_sum > 0 else None,
        "ret_on_entry_1t_bp": (p1_sum / entry_sum * 1e4) if entry_sum > 0 else None,
        "breakeven_ticks_per_leg": (p0_sum / t1_sum) if t1_sum > 0 else None,
        "pre_tick_bp_median": median(costs) if costs else None,
        "pre_tick_bp_mean": fmean(costs) if costs else None,
        "distinct_filled_stocks": dist,
        "pos_stocks_0t": pos0,
        "pos_rate_0t": (pos0 / dist) if dist > 0 else None,
        "pos_stocks_1t": pos1,
        "pos_rate_1t": (pos1 / dist) if dist > 0 else None,
        "daily_bp_0t": series_stats(daily_0, sdates),
        "daily_bp_1t": series_stats(daily_1, sdates),
    }


def tailcost_slices(n):
    if n == 24:
        return {
            "pilot_24": [True] * 24,
            "warmup_20": [i < 20 for i in range(24)],
            "ready_4": [i >= 20 for i in range(24)],
        }
    require(n == 308, f"expected 24 or 308 days, got {n}")
    return {
        "dev_308": [True] * 308,
        "warmup_20": [i < 20 for i in range(308)],
        "ready_288": [i >= 20 for i in range(308)],
        "first_ready_134": [20 <= i < 154 for i in range(308)],
        "second_154": [i >= 154 for i in range(308)],
        "old_last60": [i >= 248 for i in range(308)],
    }


def build_report(rt_root, cr_root, work_ro, mode, out_json, out_csv=None, v21_daily_gz=None):
    # 1. Verify ALL reused v21 roomtail (11 files) & v20 cashroom (10 files) SHAs!
    rt_shas = verify_sha_map(rt_root, EXPECTED_ROOMTAIL_SHAS[mode], "roomtail_v21")
    cr_shas = verify_sha_map(cr_root, EXPECTED_CASHROOM_SHAS[mode], "cashroom_v20")

    u2_map = {u2_arm_name(tag): cap for tag, cap in ALL_SCALES}
    v2_map = {v2_arm_name(tag): cap for tag, cap in ALL_SCALES}
    acc_u2 = load_arms_with_caps(cr_root, u2_map)
    acc_v2 = load_arms_with_caps(rt_root, v2_map)
    accounts = {**acc_u2, **acc_v2}

    dates = [r["date"] for r in accounts[v2_arm_name("100m")]]
    n = len(dates)
    require((mode == "pilot" and n == 24) or (mode == "full" and n == 308), f"mode/sessions {mode} {n}")
    date_to_idx = {d: i for i, d in enumerate(dates)}

    # 2. Single-pass projection read (factors, pre-open reference prices, limits) & exact lot audit
    n_sz = len((work_ro / "codes.txt").read_text(encoding="utf-8").split())
    factors_list, refs_list, lim_dn_list, lim_up_list, _rets = read_projection_factors_and_limits(work_ro, dates, n_sz)
    proj_by_date = {d: (factors_list[i], lim_up_list[i], lim_dn_list[i]) for i, d in enumerate(dates)}

    audit_u2, lots_u2, maps_u2 = audit_arms_with_per_stock_maps(cr_root, u2_map, accounts, proj_by_date)
    audit_v2, lots_v2, maps_v2 = audit_arms_with_per_stock_maps(rt_root, v2_map, accounts, proj_by_date)
    require(audit_u2["price_anomalies"] + audit_v2["price_anomalies"] == 0, "price anomalies")
    require(audit_u2["unattributable_events"] + audit_v2["unattributable_events"] == 0, "unattributable events")

    # 3. Exact pool cuts for 2%-3% / 3%-4% / 4%-5% bands
    pool_sizes = compute_rank_pool_sizes(work_ro, dates)

    # 4. Read ALL V2 Active orders (kind == 3) across all 4 scales to capture:
    #    - full original D4b top-2% head roster per day (verified identical across all 4 scales!)
    #    - full V2 tail slot records with exact pre-order reference price, req_yuan, rank_band, and matched FIFO lot!
    head_roster_by_scale = {tag: [set() for _ in range(n)] for tag, _ in ALL_SCALES}
    tail_slots_by_scale = {tag: [[] for _ in range(n)] for tag, _ in ALL_SCALES}

    # Index closed tail lots by (arm, open_date, panel_id)
    tail_lot_lookup = {}
    for tag, _ in ALL_SCALES:
        arm = v2_arm_name(tag)
        for lot in maps_v2[arm]["tail"]["lots"]:
            k_lot = (arm, lot["open_date"], lot["pid"])
            require(k_lot not in tail_lot_lookup, f"duplicate tail lot {k_lot}")
            tail_lot_lookup[k_lot] = lot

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
            head_roster_by_scale[tag][t].add(pid)
        else:
            k2, k3, k4, k5 = rank_band_cuts(pool_sizes[t])
            j = k2 + len(tail_slots_by_scale[tag][t])
            require(k2 <= j < k5, f"tail index out of range {tag} {o['date']} {j}")
            band = "2-3%" if j < k3 else ("3-4%" if j < k4 else "4-5%")
            filled = float(o["filled"])
            lot = tail_lot_lookup.get((arm, o["date"], pid))
            require((lot is not None) == (filled > 0.0), f"lot/filled mismatch {tag} {o['date']} {pid}")
            ref_px = refs_list[t].get(pid, math.nan)
            tail_slots_by_scale[tag][t].append(V2TailSlot(
                day_idx=t,
                date=o["date"],
                panel_id=pid,
                rank_band=band,
                prev_nav=accounts[arm][t]["prev_nav"],
                raw_req_shares=float(o["raw"]),
                req_yuan=float(o["reserved"]),
                limit_yuan=float(o["limit"]),
                ref_price_yuan=ref_px,
                filled_shares=filled,
                entry_yuan_ex_fee=lot["entry_yuan"] if lot is not None else 0.0,
                net_pnl_0_yuan=(lot["entry_flow"] + lot["exit_flow"]) if lot is not None else 0.0,
                tick1_fee_yuan=lot["tick1_fee_yuan"] if lot is not None else 0.0,
                bp1_fee_yuan=lot["bp1_fee_yuan"] if lot is not None else 0.0,
                carried=bool(lot["carried"]) if lot is not None else False,
            ))

    # Verify head roster identical across all 4 scales & matches pool cuts on every day!
    canonical_head_roster = head_roster_by_scale["100m"]
    for t in range(n):
        k2, _k3, _k4, k5 = rank_band_cuts(pool_sizes[t])
        for tag, _ in ALL_SCALES:
            require(head_roster_by_scale[tag][t] == canonical_head_roster[t], f"head roster diff across scales day {t}")
            require(len(head_roster_by_scale[tag][t]) == k2, f"head cut mismatch {tag} day {t}")
            require(len(tail_slots_by_scale[tag][t]) == k5 - k2, f"tail cut mismatch {tag} day {t}")

    # Verify daily parity against v21 roomtail-daily.csv if supplied
    v21_daily_parity = {"checked": False}
    if v21_daily_gz is not None and Path(v21_daily_gz).exists():
        import gzip as _gz
        import io as _io
        raw_t = _gz.decompress(Path(v21_daily_gz).read_bytes()).decode("utf-8") if str(v21_daily_gz).endswith(".gz") else Path(v21_daily_gz).read_text(encoding="utf-8")
        v21_rows = list(csv.DictReader(_io.StringIO(raw_t)))
        require(len(v21_rows) == n, "v21 daily row count")
        max_pnav_err = max_tfills_err = 0.0
        for t, vr in enumerate(v21_rows):
            require(vr["date"] == dates[t], "v21 date align")
            for tag, _ in ALL_SCALES:
                arm = v2_arm_name(tag)
                max_pnav_err = max(max_pnav_err, abs(float(vr[f"s{tag}_V2_prev_nav"]) - accounts[arm][t]["prev_nav"]))
                tf_calc = sum(1 for s in tail_slots_by_scale[tag][t] if s.is_filled)
                max_tfills_err = max(max_tfills_err, abs(int(vr[f"s{tag}_V2_tail_fills"]) - tf_calc))
        require(max_pnav_err < 1e-6 and max_tfills_err == 0.0, "v21 daily parity failed")
        v21_daily_parity = {"checked": True, "max_prev_nav_err": max_pnav_err, "max_tail_fills_err": max_tfills_err}

    slices = tailcost_slices(n)
    scales_out = {}
    daily_export_by_scale = {}

    for tag, cap in ALL_SCALES:
        u2_n = u2_arm_name(tag)
        v2_n = v2_arm_name(tag)
        tslots = tail_slots_by_scale[tag]
        filled_total = sum(1 for day_s in tslots for s in day_s if s.is_filled)
        if mode == "full":
            require(filled_total == EXPECTED_V2_TAIL_LOTS_FULL[tag], f"{tag} tail lots {filled_total} != {EXPECTED_V2_TAIL_LOTS_FULL[tag]}")

        # Audit whether v21 full-period unique_new stocks (V2_all - U2_all) contain ANY V2 head fills!
        u2_all_pids = set(maps_u2[u2_n]["all"]["0"].keys())
        v2_all_pids = set(maps_v2[v2_n]["all"]["0"].keys())
        v2_head_pids = set(maps_v2[v2_n]["head"]["0"].keys())
        v2_tail_pids = set(maps_v2[v2_n]["tail"]["0"].keys())
        uniq_new = v2_all_pids - u2_all_pids
        if mode == "full":
            require(len(uniq_new) == EXPECTED_V2_UNIQ_NEW_FULL[tag], f"{tag} uniq_new {len(uniq_new)}")
        uniq_new_with_v2_head = uniq_new & v2_head_pids
        uniq_new_tail_only = uniq_new - v2_head_pids
        require(uniq_new_tail_only <= v2_tail_pids, "tail_only subset")

        def _uniq_sub(pid_set, lots_src):
            sub = [l for l in lots_src if l["pid"] in pid_set]
            p0 = sum(l["entry_flow"] + l["exit_flow"] for l in sub)
            t1 = sum(l["tick1_fee_yuan"] for l in sub)
            return {
                "distinct_stocks": len(pid_set),
                "n_lots": len(sub),
                "entry_ex_fee_yuan": sum(l["entry_yuan"] for l in sub),
                "net_pnl_0_yuan": p0,
                "net_pnl_1t_yuan": p0 - t1,
            }

        uniq_new_split = {
            "total_unique_new_v2_minus_u2": _uniq_sub(uniq_new, maps_v2[v2_n]["all"]["lots"]),
            "contains_v2_head_fills": len(uniq_new_with_v2_head) > 0,
            "unique_new_tail_only": _uniq_sub(uniq_new_tail_only, maps_v2[v2_n]["all"]["lots"]),
            "unique_new_with_v2_head_all_lots": _uniq_sub(uniq_new_with_v2_head, maps_v2[v2_n]["all"]["lots"]),
            "unique_new_with_v2_head_head_lots_only": _uniq_sub(uniq_new_with_v2_head, maps_v2[v2_n]["head"]["lots"]),
            "unique_new_with_v2_head_tail_lots_only": _uniq_sub(uniq_new_with_v2_head, maps_v2[v2_n]["tail"]["lots"]),
        }

        # Strict PIT rolling-20d H/N assignment & daily full-tail positive-request pre_tick_bp median stratification
        hn_assign = assign_rolling_head_roster_hn(n, canonical_head_roster, tslots, window=20)
        med_costs = []
        cost_layers = []
        missing_ref_total = 0
        for t in range(n):
            mc, lmap = assign_day_cost_layers(tslots[t])
            med_costs.append(mc)
            cost_layers.append(lmap)
            missing_ref_total += sum(1 for v in lmap.values() if v == "missing_ref")

        # Daily matched contrasts:
        # 1) PRIMARY: H - N matched within (rank_band, cost_layer)
        # 2) AUX 1: LowCost - HighCost matched within (rank_band, H/N)
        # 3) AUX 2: Uncontrolled-cost H - N matched within (rank_band)
        hn_cost_days = []
        lh_hn_days = []
        hn_nocost_days = []
        daily_rows_scale = []
        max_add_err = 0.0

        for t in range(n):
            pnav = accounts[v2_n][t]["prev_nav"]
            day_s = tslots[t]
            hmap = hn_assign[t]
            cmap = cost_layers[t]

            r_hn_cost = _matched_day_contrast(
                day_s, pnav,
                strata_fn=lambda s, cm=cmap: (s.rank_band, cm[s.panel_id]) if cm[s.panel_id] in ("low", "high") else None,
                side_fn=lambda s, hm=hmap: hm[s.panel_id][0],
                left_val="H", right_val="N",
            )
            r_lh_hn = _matched_day_contrast(
                day_s, pnav,
                strata_fn=lambda s, hm=hmap, cm=cmap: (s.rank_band, hm[s.panel_id][0]) if cm[s.panel_id] in ("low", "high") else None,
                side_fn=lambda s, cm=cmap: cm[s.panel_id],
                left_val="low", right_val="high",
            )
            r_hn_nocost = _matched_day_contrast(
                day_s, pnav,
                strata_fn=lambda s: s.rank_band,
                side_fn=lambda s, hm=hmap: hm[s.panel_id][0],
                left_val="H", right_val="N",
            )
            hn_cost_days.append(r_hn_cost)
            lh_hn_days.append(r_lh_hn)
            hn_nocost_days.append(r_hn_nocost)

            # Verify exact daily additive conservation: H + N == all_tail, Low + High == valid_pos_tail!
            inv = 1e4 / pnav
            all_0 = sum(s.net_pnl_0_yuan for s in day_s) * inv
            all_1 = sum(s.net_pnl_1t_yuan for s in day_s) * inv
            h_0 = sum(s.net_pnl_0_yuan for s in day_s if hmap[s.panel_id][0] == "H") * inv
            n_0 = sum(s.net_pnl_0_yuan for s in day_s if hmap[s.panel_id][0] == "N") * inv
            h_1 = sum(s.net_pnl_1t_yuan for s in day_s if hmap[s.panel_id][0] == "H") * inv
            n_1 = sum(s.net_pnl_1t_yuan for s in day_s if hmap[s.panel_id][0] == "N") * inv
            lo_0 = sum(s.net_pnl_0_yuan for s in day_s if cmap[s.panel_id] == "low") * inv
            hi_0 = sum(s.net_pnl_0_yuan for s in day_s if cmap[s.panel_id] == "high") * inv
            val_0 = sum(s.net_pnl_0_yuan for s in day_s if cmap[s.panel_id] in ("low", "high")) * inv
            max_add_err = max(max_add_err, abs((h_0 + n_0) - all_0), abs((h_1 + n_1) - all_1), abs((lo_0 + hi_0) - val_0))

            daily_rows_scale.append({
                "prev_nav": pnav,
                "tail_slots": len(day_s),
                "zero_req": sum(1 for s in day_s if s.is_zero_req),
                "pos_req": sum(1 for s in day_s if s.is_pos_req),
                "filled": sum(1 for s in day_s if s.is_filled),
                "med_pre_tick_bp": med_costs[t] if med_costs[t] is not None else "",
                "all_0t_bp": all_0, "all_1t_bp": all_1,
                "H_0t_bp": h_0, "N_0t_bp": n_0, "H_1t_bp": h_1, "N_1t_bp": n_1,
                "HN_cost_mcells": r_hn_cost["matched_cells"],
                "HN_cost_mreq": r_hn_cost["matched_req_per_side_yuan"],
                "HN_cost_0t_bp": r_hn_cost["diff_0t_bp"],
                "HN_cost_1t_bp": r_hn_cost["diff_1t_bp"],
                "HN_nocost_mcells": r_hn_nocost["matched_cells"],
                "HN_nocost_0t_bp": r_hn_nocost["diff_0t_bp"],
                "HN_nocost_1t_bp": r_hn_nocost["diff_1t_bp"],
                "LH_hn_mcells": r_lh_hn["matched_cells"],
                "LH_hn_mreq": r_lh_hn["matched_req_per_side_yuan"],
                "LH_hn_0t_bp": r_lh_hn["diff_0t_bp"],
                "LH_hn_1t_bp": r_lh_hn["diff_1t_bp"],
            })

        require(max_add_err < 1e-10, f"{tag} additive conservation err {max_add_err}")
        daily_export_by_scale[tag] = daily_rows_scale

        # Summarize all contrasts & independent group profiles across slices
        contrasts_out = {
            "primary_H_minus_N_cost_matched": {sn: summarize_matched_series(hn_cost_days, dates, m) for sn, m in slices.items()},
            "aux_LowCost_minus_HighCost_hn_matched": {sn: summarize_matched_series(lh_hn_days, dates, m) for sn, m in slices.items()},
            "aux_H_minus_N_uncontrolled_cost": {sn: summarize_matched_series(hn_nocost_days, dates, m) for sn, m in slices.items()},
        }
        groups_out = {}
        target_slices = ("warmup_20", "ready_288", "first_ready_134", "second_154", "old_last60") if mode == "full" else ("warmup_20", "ready_4")
        for gname, pred in (
            ("all_tail", lambda i, s: True),
            ("H", lambda i, s, hm=hn_assign: hm[i][s.panel_id][0] == "H"),
            ("N", lambda i, s, hm=hn_assign: hm[i][s.panel_id][0] == "N"),
            ("low_cost", lambda i, s, cm=cost_layers: cm[i][s.panel_id] == "low"),
            ("high_cost", lambda i, s, cm=cost_layers: cm[i][s.panel_id] == "high"),
            ("H_low", lambda i, s, hm=hn_assign, cm=cost_layers: hm[i][s.panel_id][0] == "H" and cm[i][s.panel_id] == "low"),
            ("H_high", lambda i, s, hm=hn_assign, cm=cost_layers: hm[i][s.panel_id][0] == "H" and cm[i][s.panel_id] == "high"),
            ("N_low", lambda i, s, hm=hn_assign, cm=cost_layers: hm[i][s.panel_id][0] == "N" and cm[i][s.panel_id] == "low"),
            ("N_high", lambda i, s, hm=hn_assign, cm=cost_layers: hm[i][s.panel_id][0] == "N" and cm[i][s.panel_id] == "high"),
        ):
            groups_out[gname] = {sn: summarize_group_independent(tslots, dates, slices[sn], pred) for sn in target_slices}

        scales_out[tag] = {
            "capital_yuan": cap,
            "v2_tail_lots_reproduced": filled_total,
            "missing_reference_price_pos_req_slots": missing_ref_total,
            "daily_additive_conservation_max_err_bp": max_add_err,
            "ex_post_unique_new_v2_head_split": uniq_new_split,
            "contrasts": contrasts_out,
            "independent_groups": groups_out,
        }

    # 5. Export compact strictly anonymous daily CSV + lossless gzip (kept <= 0.85 MiB local cap!)
    csv_info = None
    if out_csv is not None:
        out_csv_path = Path(out_csv)
        gz_path = Path(str(out_csv_path) + ".gz")
        fieldnames = ["date", "month", "day_idx", "in_warmup_20", "in_ready_288", "in_first_ready_134", "in_second_154", "in_old_last60"]
        per_scale_cols = (
            "prev_nav", "tail_slots", "zero_req", "pos_req", "filled", "med_pre_tick_bp",
            "all_0t_bp", "all_1t_bp", "H_0t_bp", "N_0t_bp", "H_1t_bp", "N_1t_bp",
            "HN_cost_mcells", "HN_cost_mreq", "HN_cost_0t_bp", "HN_cost_1t_bp",
            "HN_nocost_mcells", "HN_nocost_0t_bp", "HN_nocost_1t_bp",
            "LH_hn_mcells", "LH_hn_mreq", "LH_hn_0t_bp", "LH_hn_1t_bp",
        )
        for tag, _ in ALL_SCALES:
            for col in per_scale_cols:
                fieldnames.append(f"s{tag}_{col}")

        with out_csv_path.open("wt", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for t, d in enumerate(dates):
                row_out = {
                    "date": d, "month": d[:7], "day_idx": t,
                    "in_warmup_20": int(t < 20),
                    "in_ready_288": int(t >= 20) if mode == "full" else 0,
                    "in_first_ready_134": int(20 <= t < 154) if mode == "full" else 0,
                    "in_second_154": int(t >= 154) if mode == "full" else 0,
                    "in_old_last60": int(t >= 248) if mode == "full" else 0,
                }
                for tag, _ in ALL_SCALES:
                    dr = daily_export_by_scale[tag][t]
                    for col in per_scale_cols:
                        row_out[f"s{tag}_{col}"] = dr[col]
                w.writerow(row_out)
        csv_info = write_lossless_gzip(out_csv_path, gz_path)

    report = {
        "schema": "tailcost-v22-report",
        "mode": mode,
        "sessions": n,
        "capitals_yuan": [cap for _, cap in ALL_SCALES],
        "diagnostic_scope_and_disclaimers": {
            "readonly_no_new_arm_no_training": True,
            "no_new_strategy_claim": "Strictly post-hoc diagnostic of pre-order H/N and pre-order 1-tick cost within frozen V2 tail slots; NOT a new strategy or threshold optimization.",
            "shared_dates_not_independent": "All 4 capital tiers share the exact same 308 trading dates; MUST NOT be treated as independent samples.",
            "pre_order_reference_price_verified": "pre_tick_bp = 100.0 / projection.reference (strictly pre-open reference price; zero realized fill price used; missing isolated).",
        },
        "verification": {
            "reused_v21_roomtail_11files_shas_verified": rt_shas,
            "reused_v20_cashroom_10files_shas_verified": cr_shas,
            "v21_daily_parity": v21_daily_parity,
            "head_roster_identical_across_all_4_scales": True,
            "price_anomalies": 0,
            "unattributable_events": 0,
        },
        "scales": scales_out,
        "daily_csv_export": csv_info,
    }
    Path(out_json).write_text(json.dumps(report, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")

    if mode == "full":
        summary = {"mode": mode, "sessions": n}
        for tag, _ in ALL_SCALES:
            sc = scales_out[tag]
            p = sc["contrasts"]["primary_H_minus_N_cost_matched"]["ready_288"]
            a1 = sc["contrasts"]["aux_LowCost_minus_HighCost_hn_matched"]["ready_288"]
            a2 = sc["contrasts"]["aux_H_minus_N_uncontrolled_cost"]["ready_288"]
            us = sc["ex_post_unique_new_v2_head_split"]
            summary[tag] = {
                "tail_lots": sc["v2_tail_lots_reproduced"],
                "miss_ref": sc["missing_reference_price_pos_req_slots"],
                "uniq_new_has_v2_head": us["unique_new_with_v2_head_all_lots"]["distinct_stocks"],
                "HN_cost_0t": round(p["diff_0t"]["mean_bp"], 4),
                "HN_cost_0t_t": round(p["diff_0t"]["t_hac5"], 2),
                "HN_cost_1t": round(p["diff_1t"]["mean_bp"], 4),
                "HN_cost_1t_t": round(p["diff_1t"]["t_hac5"], 2),
                "LH_hn_0t": round(a1["diff_0t"]["mean_bp"], 4),
                "LH_hn_0t_t": round(a1["diff_0t"]["t_hac5"], 2),
                "LH_hn_1t": round(a1["diff_1t"]["mean_bp"], 4),
                "LH_hn_1t_t": round(a1["diff_1t"]["t_hac5"], 2),
                "HN_nocost_0t": round(a2["diff_0t"]["mean_bp"], 4),
                "HN_nocost_1t": round(a2["diff_1t"]["mean_bp"], 4),
            }
        summary["csv_gzip_bytes"] = csv_info["gzip_bytes"] if csv_info else None
        summary["report_json_bytes"] = Path(out_json).stat().st_size
        print(json.dumps(summary, indent=2))
    else:
        print(json.dumps({"mode": mode, "sessions": n, "pilot_verified": True}))


if __name__ == "__main__":
    rt_root = Path(sys.argv[1])
    cr_root = Path(sys.argv[2])
    work_ro = Path(sys.argv[3])
    mode = sys.argv[4]
    out_json = Path(sys.argv[5])
    out_csv = Path(sys.argv[6]) if len(sys.argv) > 6 and sys.argv[6] != "-" else None
    v21_daily_gz = Path(sys.argv[7]) if len(sys.argv) > 7 and sys.argv[7] != "-" else None
    build_report(rt_root, cr_root, work_ro, mode, out_json, out_csv, v21_daily_gz)
