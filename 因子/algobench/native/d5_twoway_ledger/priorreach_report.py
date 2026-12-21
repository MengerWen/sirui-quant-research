"""[priorreach] v10：当日事先未见头部（<=T-1）vs 全期事后未见头部的边际名额诊断、滚动20日与同段同额匹配。

严格只读复用已签收 308 日开发期 prefund 账簿与同机输入（零新 SQL、零重跑模拟、零调参、零逐股标识导出）：
- 沿用 profitbreadth@c6b3c716b 精确逐笔开仓 lot 净损益归属（残差 2.19e-8 元），逐日对拍 v9；
- 仅考察 priority2_5_c3 全部第 2%-5% 原名额（11,586 槽位，含零申请、未成交、当日平仓、顺延）；
- 交易日 T 先按截至 T-1 的 equal_2_c3 成交(h) 与 priority2_5_c3 尾部成交(t) 冻结四组 00/01/10/11，
  再更新当日成交（严格按股票键，禁当天及未来信息）；
- 同步报告过去 20 交易日固定敏感性（历史不足 t<20 单列）及前 2% 入选替代成交暴露诊断
  （严格区分历史从未入选 vs 曾入选前 2% 但未成交）；
- 核查 v9 218 股/526 笔与后半首次边际 254 股中有多少已在前半头部成交/入选；
- 事后分解（仅归因，绝不入规则）：当日未见 h 中“未来才见 h”与“全期始终未见 h”各自贡献；
- 同日同原排名段（2%-3%、3%-4%、4%-5%）× 事前正申请额中位数上下两档匹配（仅双侧有正申请格按较小总申请额等额缩放），
  报告未匹配覆盖与零申请槽位（描述性诊断，不宣称可重新配仓）。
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
from profitbreadth_report import (
    SLICES_7,
    T0Lot,
    period_rows_7,
    reconstruct_exact_t0_lots,
    summarize_stock_group,
)
from verify import EX924_FIRST, EX924_LAST, hac, key, nums, read, require, sha

GROUPS_4 = ("00", "01", "10", "11")
GROUPS_EXT = ("00", "01", "10", "11", "unseen_h", "seen_h", "all_tail")
RANK_BANDS = ("2-3%", "3-4%", "4-5%")


@dataclass
class TailSlotRecord:
    day_idx: int
    date: str
    panel_id: int
    rank_in_pool: int   # j in [k2, k5)
    rank_band: str      # "2-3%", "3-4%", "4-5%"
    prev_nav: float
    raw_req_shares: float
    req_yuan: float     # pre-trade reserved = raw * limit * (1+buy_fee)
    alloc_yuan: float   # pre-trade slot budget
    filled_shares: float
    entry_yuan: float   # actual filled buy outlay (value + fee, 0 if unfilled)
    lot: object         # T0Lot or None if unfilled

    @property
    def is_zero_req(self):
        return self.raw_req_shares <= 0.0

    @property
    def is_submitted(self):
        return self.raw_req_shares > 0.0

    @property
    def is_filled(self):
        return self.lot is not None

    @property
    def is_carried(self):
        if self.lot is None:
            return False
        return (self.lot.carry_exit_q > 0.0 or self.lot.terminal_mtm_q > 0.0 or self.lot.retired_writeoff_q > 0.0)

    @property
    def net_pnl_yuan(self):
        return 0.0 if self.lot is None else self.lot.total_net_pnl

    @property
    def direct_pnl_yuan(self):
        return 0.0 if self.lot is None else self.lot.direct_pnl

    @property
    def carry_pnl_yuan(self):
        return 0.0 if self.lot is None else (self.lot.carry_realized_pnl + self.lot.terminal_mtm_pnl + self.lot.retired_pnl)


def assign_point_in_time_groups(
    n_days,
    eq2_filled_by_day,
    eq2_selected_by_day,
    tail_slots_by_day,
    *,
    rolling_window=20,
):
    """严格先冻结再更新（仅用 <= T-1 历史）的逐日分组引擎。

    严禁任何当天或未来信息进入当日分组：
    - cum_ht: 截至 T-1 的累计 (h_filled, t_filled) -> '00'/'01'/'10'/'11'
    - cum_sel_ht: 截至 T-1 的累计 (h_selected, t_filled) -> '00'/'01'/'10'/'11'
    - r20_ht: 过去 20 交易日 [T-20..T-1] 的 (h_filled, t_filled) -> '00'/'01'/'10'/'11'（t<20 另标 history_ready=False）
    - 同时记录 h_sel_prior（此前是否曾入选前 2%）以区分“从未入选前 2%”与“曾入选前 2% 但未成交”。
    """
    cum_h_fill = set()
    cum_h_sel = set()
    cum_t_fill = set()

    # Track per-day sets for exact rolling-20d lookback [t - W, t - 1]
    hist_h_fill = []
    hist_t_fill = []

    assignments = []  # list of dicts per day: {panel_id -> info}
    for t in range(n_days):
        # Step 1: FREEZE using ONLY days 0 .. t-1!
        r20_ready = t >= rolling_window
        if t > 0:
            lo = max(0, t - rolling_window)
            win_h = set().union(*hist_h_fill[lo:t])
            win_t = set().union(*hist_t_fill[lo:t])
        else:
            win_h = set()
            win_t = set()

        day_map = {}
        for slot in tail_slots_by_day[t]:
            pid = slot.panel_id
            h = 1 if pid in cum_h_fill else 0
            hs = 1 if pid in cum_h_sel else 0
            tf = 1 if pid in cum_t_fill else 0
            rh = 1 if pid in win_h else 0
            rt = 1 if pid in win_t else 0
            day_map[pid] = dict(
                cum_ht=f"{h}{tf}",
                cum_h=h,
                cum_t=tf,
                cum_h_sel=hs,
                cum_sel_ht=f"{hs}{tf}",
                r20_ready=r20_ready,
                r20_ht=f"{rh}{rt}",
                r20_h=rh,
                r20_t=rt,
            )
        assignments.append(day_map)

        # Step 2: ONLY AFTER freezing day t, UPDATE histories with day t realized sets!
        h_fill_t = set(eq2_filled_by_day[t])
        h_sel_t = set(eq2_selected_by_day[t])
        t_fill_t = {slot.panel_id for slot in tail_slots_by_day[t] if slot.is_filled}

        cum_h_fill.update(h_fill_t)
        cum_h_sel.update(h_sel_t)
        cum_t_fill.update(t_fill_t)
        hist_h_fill.append(h_fill_t)
        hist_t_fill.append(t_fill_t)

    return assignments


def compute_rank_pool_sizes(work_root, dates):
    """从签收 projection + d4b.scores 精确还原每日 SZSE 可交易排池容量 N_pool（用于精确 2%/3%/4%/5% ceil 切点）。"""
    codes = (work_root / "codes.txt").read_text().split()
    n_sz = len(codes)
    code_to_id = {c: i for i, c in enumerate(codes)}
    date_set = set(dates)

    # Load finite morning D4b scores per date
    scored = {d: set() for d in dates}
    with (work_root / "d4b.scores").open("rb") as f:
        for line in f:
            d = line[:10].decode("ascii")
            if d not in date_set:
                continue
            parts = line.decode("ascii").split()
            if parts[3] == "morning" and parts[1] == "XSHE":
                val = float(parts[4])
                if math.isfinite(val):
                    scored[d].add(code_to_id[parts[2]])

    header = struct.Struct("<10sII7d")
    prior_member = [False] * n_sz
    pool_sizes = []
    for t, d in enumerate(dates):
        b = (work_root / "projection" / f"{d}.bin").read_bytes()
        bdate, count, width, *_ = header.unpack_from(b)
        require(bdate.decode("ascii") == d and width == 52, f"proj header {d}")
        ids = struct.unpack_from(f"<{count}I", b, header.size)
        off = header.size + 4 * count
        cur_member = [False] * n_sz
        n_pool = 0
        sc_d = scored[d]
        for k, pid in enumerate(ids):
            ro = off + k * 52 * 8
            fac = struct.unpack_from("<d", b, ro + 0 * 8)[0]
            ref = struct.unpack_from("<d", b, ro + 2 * 8)[0]
            ret = struct.unpack_from("<d", b, ro + 7 * 8)[0]
            exe = struct.unpack_from("<d", b, ro + 8 * 8)[0]
            widx = struct.unpack_from("<d", b, ro + 9 * 8)[0]
            if math.isfinite(widx) and widx > 0.0:
                cur_member[pid] = True
            if (
                t > 0
                and prior_member[pid]
                and math.isfinite(exe) and exe > 0.0
                and not (math.isfinite(ret) and ret > 0.0)
                and math.isfinite(ref) and ref > 0.0
                and math.isfinite(fac) and fac > 0.0
                and pid in sc_d
            ):
                n_pool += 1
        prior_member = cur_member
        pool_sizes.append(n_pool)
    return pool_sizes


def rank_band_cuts(n_pool):
    k2 = (n_pool * 2 + 99) // 100
    k3 = (n_pool * 3 + 99) // 100
    k4 = (n_pool * 4 + 99) // 100
    k5 = (n_pool * 5 + 99) // 100
    return k2, k3, k4, k5


def hac5_card(vals, dates):
    n = len(vals)
    m = fmean(vals) if n else 0.0
    h = hac(vals) if n >= 2 else {"annual": 0.0, "hac95": [0.0, 0.0], "days": n}
    ci = [v / 242.0 for v in h["hac95"]]
    se = (ci[1] - m) / 1.959963984540054 if n >= 2 else None
    t_stat = (m / se) if (se is not None and se > 1e-15) else None
    months = defaultdict(list)
    for d, v in zip(dates, vals, strict=True):
        months[d[:7]].append(v)
    reduced = [
        (sum(vals) - sum(mv)) / (len(vals) - len(mv))
        for mv in months.values() if len(mv) < len(vals)
    ]
    return dict(
        days=n,
        mean_bp=m,
        hac95_bp=ci,
        annual_pct=h["annual"] / 100.0,
        annual_ci_pct=[v / 100.0 for v in h["hac95"]],
        t_hac5=t_stat,
        positive_days=sum(v > 0.0 for v in vals),
        negative_days=sum(v < 0.0 for v in vals),
        zero_days=sum(v == 0.0 for v in vals),
        nonzero_days=sum(v != 0.0 for v in vals),
        months=len(months),
        positive_months=sum(sum(mv) > 0.0 for mv in months.values()),
        months_bp={mk: fmean(mv) for mk, mv in sorted(months.items())},
        omit_month_bp=[min(reduced), max(reduced)] if reduced else None,
    )


def summarize_slot_group(slots, *, total_tail_pnl_yuan):
    """汇总任意尾部名额集合（含零申请、未成交、已成交、顺延）的完整匿名统计。"""
    n_slots = len(slots)
    zero_req = sum(1 for s in slots if s.is_zero_req)
    sub_unfilled = sum(1 for s in slots if s.is_submitted and not s.is_filled)
    filled_slots = [s for s in slots if s.is_filled]
    carried_cnt = sum(1 for s in filled_slots if s.is_carried)

    distinct_slots = len({s.panel_id for s in slots})
    distinct_filled = len({s.panel_id for s in filled_slots})
    req_yuan = sum(s.req_yuan for s in slots)
    alloc_yuan = sum(s.alloc_yuan for s in slots)
    entry_yuan = sum(s.entry_yuan for s in filled_slots)
    net_pnl = sum(s.net_pnl_yuan for s in filled_slots)
    direct_pnl = sum(s.direct_pnl_yuan for s in filled_slots)
    carry_pnl = sum(s.carry_pnl_yuan for s in filled_slots)

    # Stock-level breadth & concentration on filled lots (ZERO stock IDs!)
    filled_lots = [s.lot for s in filled_slots]
    breadth = summarize_stock_group(filled_lots, total_portfolio_t0_yuan=total_tail_pnl_yuan) if filled_lots else None

    return dict(
        slots=n_slots,
        zero_req_slots=zero_req,
        submitted_unfilled_slots=sub_unfilled,
        filled_stock_days=len(filled_slots),
        carried_lots=carried_cnt,
        distinct_slot_stocks=distinct_slots,
        distinct_filled_stocks=distinct_filled,
        req_yuan=req_yuan,
        alloc_yuan=alloc_yuan,
        entry_yuan=entry_yuan,
        net_pnl_yuan=net_pnl,
        direct_pnl_yuan=direct_pnl,
        carry_pnl_yuan=carry_pnl,
        net_pnl_per_yuan=(net_pnl / entry_yuan) if entry_yuan > 0.0 else None,
        net_pnl_per_yuan_bp=(net_pnl / entry_yuan * 1e4) if entry_yuan > 0.0 else None,
        net_pnl_per_req_yuan_bp=(net_pnl / req_yuan * 1e4) if req_yuan > 0.0 else None,
        share_of_tail_pnl=(net_pnl / total_tail_pnl_yuan) if abs(total_tail_pnl_yuan) > 1e-9 else None,
        pos_stocks=breadth["pos_stocks"] if breadth else 0,
        zero_stocks=breadth["zero_stocks"] if breadth else 0,
        neg_stocks=breadth["neg_stocks"] if breadth else 0,
        pos_rate=breadth["pos_rate"] if breadth else None,
        concentration=breadth["concentration"] if breadth else None,
    )


def compute_rank_size_matched_day(day_slots, day_assign, *, key_h="cum_h"):
    """单日同原排名段（2%-3%、3%-4%、4%-5%）× 事前正申请额中位数上下两档的等额缩放对照。

    仅在双侧（unseen_h 与 seen_h）均存在正申请额的格内，按 M = min(R_U, R_S) 等额缩放两边已实现净损益；
    零申请槽位与单侧空格严格单独计入 zero_req / unmatched 覆盖。描述性诊断，不宣称可重新配仓。
    """
    prev_nav = day_slots[0].prev_nav if day_slots else float(CAP)
    zero_req_slots = [s for s in day_slots if s.is_zero_req]
    pos_slots = [s for s in day_slots if not s.is_zero_req]

    by_band = defaultdict(list)
    for s in pos_slots:
        by_band[s.rank_band].append(s)

    matched_u_pnl = 0.0
    matched_s_pnl = 0.0
    matched_req_yuan = 0.0
    matched_cells = 0
    unmatched_cells = 0
    matched_u_slots = 0
    matched_s_slots = 0
    unmatched_u_slots = 0
    unmatched_s_slots = 0
    unmatched_u_req_yuan = 0.0
    unmatched_s_req_yuan = 0.0
    unmatched_u_pnl = 0.0
    unmatched_s_pnl = 0.0

    band_detail = {}
    for band in RANK_BANDS:
        bslots = by_band[band]
        b_mu = b_ms = b_mreq = 0.0
        b_mc = b_uc = 0
        if bslots:
            med_req = median(s.req_yuan for s in bslots)
            strata = (
                ("low",  [s for s in bslots if s.req_yuan <= med_req]),
                ("high", [s for s in bslots if s.req_yuan > med_req]),
            )
            for _, sslots in strata:
                if not sslots:
                    continue
                u_list = [s for s in sslots if day_assign[s.panel_id][key_h] == 0]
                s_list = [s for s in sslots if day_assign[s.panel_id][key_h] == 1]
                r_u = sum(s.req_yuan for s in u_list)
                r_s = sum(s.req_yuan for s in s_list)
                p_u = sum(s.net_pnl_yuan for s in u_list)
                p_s = sum(s.net_pnl_yuan for s in s_list)
                if r_u > 0.0 and r_s > 0.0:
                    m_req = min(r_u, r_s)
                    sc_u = p_u * (m_req / r_u)
                    sc_s = p_s * (m_req / r_s)
                    matched_u_pnl += sc_u
                    matched_s_pnl += sc_s
                    matched_req_yuan += m_req
                    matched_cells += 1
                    matched_u_slots += len(u_list)
                    matched_s_slots += len(s_list)
                    b_mu += sc_u
                    b_ms += sc_s
                    b_mreq += m_req
                    b_mc += 1
                else:
                    unmatched_cells += 1
                    unmatched_u_slots += len(u_list)
                    unmatched_s_slots += len(s_list)
                    unmatched_u_req_yuan += r_u
                    unmatched_s_req_yuan += r_s
                    unmatched_u_pnl += p_u
                    unmatched_s_pnl += p_s
                    b_uc += 1
        band_detail[band] = dict(
            matched_cells=b_mc,
            unmatched_cells=b_uc,
            matched_req_yuan=b_mreq,
            matched_u_bp=b_mu / prev_nav * 1e4,
            matched_s_bp=b_ms / prev_nav * 1e4,
            matched_diff_bp=(b_mu - b_ms) / prev_nav * 1e4,
        )

    return dict(
        matched_cells=matched_cells,
        unmatched_cells=unmatched_cells,
        zero_req_slots=len(zero_req_slots),
        zero_req_u_slots=sum(1 for s in zero_req_slots if day_assign[s.panel_id][key_h] == 0),
        zero_req_s_slots=sum(1 for s in zero_req_slots if day_assign[s.panel_id][key_h] == 1),
        matched_u_slots=matched_u_slots,
        matched_s_slots=matched_s_slots,
        unmatched_u_slots=unmatched_u_slots,
        unmatched_s_slots=unmatched_s_slots,
        matched_req_yuan_per_side=matched_req_yuan,
        unmatched_u_req_yuan=unmatched_u_req_yuan,
        unmatched_s_req_yuan=unmatched_s_req_yuan,
        matched_u_pnl_yuan=matched_u_pnl,
        matched_s_pnl_yuan=matched_s_pnl,
        matched_diff_pnl_yuan=matched_u_pnl - matched_s_pnl,
        unmatched_u_pnl_yuan=unmatched_u_pnl,
        unmatched_s_pnl_yuan=unmatched_s_pnl,
        matched_u_bp=matched_u_pnl / prev_nav * 1e4,
        matched_s_bp=matched_s_pnl / prev_nav * 1e4,
        matched_diff_bp=(matched_u_pnl - matched_s_pnl) / prev_nav * 1e4,
        by_band=band_detail,
    )


def run_priorreach(prefund_root, work_root, v9_daily_csv, out_json, out_csv):
    prefund_shas = verify_baseline_shas(prefund_root, "full")

    # Load priority2_5_c3 daily rows (to get prev_nav and reconstruct exact T0 lots)
    p3_daily = []
    for r in read(prefund_root / "daily.csv"):
        if r["arm"] == "priority2_5_c3" and int(float(r["capital"])) == CAP:
            d = nums(r)
            prev = p3_daily[-1]["nav"] if p3_daily else float(CAP)
            d["prev_nav"] = prev
            p3_daily.append(d)
    require(len(p3_daily) == 308, "308 daily rows")
    dates = [r["date"] for r in p3_daily]
    date_to_idx = {d: t for t, d in enumerate(dates)}

    # Exact v9 T0 lot reconstruction & reconciliation
    all_lots, recon, daily_lot_stats = reconstruct_exact_t0_lots(
        prefund_root, work_root, "priority2_5_c3", p3_daily
    )
    tail_lot_map = {(l.open_day, l.panel_id): l for l in all_lots if l.head == 0}
    require(len(tail_lot_map) == recon["tail_lots"] == 10620, "exact 10620 tail lots")

    # Verify exact parity with v9 profitbreadth-daily.csv if supplied
    v9_parity = dict(checked=False)
    if v9_daily_csv is not None and Path(v9_daily_csv).exists():
        v9_rows = list(csv.DictReader(Path(v9_daily_csv).open("r", encoding="utf-8")))
        require(len(v9_rows) == 308, "v9 csv 308 rows")
        max_nav_diff = max_tail_pnl_diff = 0.0
        for t, vr in enumerate(v9_rows):
            require(vr["date"] == dates[t], "v9 date align")
            max_nav_diff = max(max_nav_diff, abs(float(vr["p3_prev_nav"]) - p3_daily[t]["prev_nav"]))
            max_tail_pnl_diff = max(
                max_tail_pnl_diff,
                abs(float(vr["p3_lot_tail_total_by_open_day_yuan"]) - daily_lot_stats[t]["tail_lot_total_yuan"]),
            )
        require(max_nav_diff < 1e-6 and max_tail_pnl_diff < 1e-6, "v9 daily parity")
        v9_parity = dict(
            checked=True,
            v9_csv_sha256=sha(Path(v9_daily_csv)),
            max_prev_nav_diff=max_nav_diff,
            max_tail_total_yuan_diff=max_tail_pnl_diff,
        )

    # Exact N_pool per day for pre-trade 2%-3% / 3%-4% / 4%-5% cuts
    pool_sizes = compute_rank_pool_sizes(work_root, dates)

    # Read ALL active orders (kind == 3) for priority2_5_c3 and equal_2_c3 from orders.csv
    eq2_selected_by_day = [set() for _ in range(308)]
    eq2_filled_by_day = [set() for _ in range(308)]
    p3_head_count_by_day = [0] * 308
    tail_slots_by_day = [[] for _ in range(308)]

    for o in read(prefund_root / "daily.csv.orders.csv"):
        if int(float(o["capital"])) != CAP or int(o["kind"]) != 3:
            continue
        arm = o["arm"]
        t = date_to_idx[o["date"]]
        pid = int(o["id"])
        filled = float(o["filled"])
        if arm == "equal_2_c3":
            eq2_selected_by_day[t].add(pid)
            if filled > 0.0:
                eq2_filled_by_day[t].add(pid)
        elif arm == "priority2_5_c3":
            head = int(o["head"])
            if head == 1:
                p3_head_count_by_day[t] += 1
            else:
                k2, k3, k4, k5 = rank_band_cuts(pool_sizes[t])
                j = k2 + len(tail_slots_by_day[t])
                require(k2 <= j < k5, f"tail rank index out of range on {o['date']}: j={j}, cuts={(k2,k3,k4,k5)}")
                band = "2-3%" if j < k3 else ("3-4%" if j < k4 else "4-5%")
                lot = tail_lot_map.get((t, pid))
                require((lot is not None) == (filled > 0.0), "filled flag matches T0Lot")
                tail_slots_by_day[t].append(TailSlotRecord(
                    day_idx=t,
                    date=o["date"],
                    panel_id=pid,
                    rank_in_pool=j,
                    rank_band=band,
                    prev_nav=p3_daily[t]["prev_nav"],
                    raw_req_shares=float(o["raw"]),
                    req_yuan=float(o["reserved"]),
                    alloc_yuan=float(o["allocation"]),
                    filled_shares=filled,
                    entry_yuan=(-float(o["flow"])) if filled > 0.0 else 0.0,
                    lot=lot,
                ))

    # Verify exact slot counts against N_pool cuts on ALL 308 days!
    for t in range(308):
        k2, k3, k4, k5 = rank_band_cuts(pool_sizes[t])
        require(p3_head_count_by_day[t] == k2, f"head cut mismatch day {t}")
        require(len(tail_slots_by_day[t]) == k5 - k2, f"tail cut mismatch day {t}")

    all_tail_slots = [s for day_s in tail_slots_by_day for s in day_s]
    require(len(all_tail_slots) == 11586, f"expected 11586 tail slots, got {len(all_tail_slots)}")
    total_tail_pnl_yuan = sum(s.net_pnl_yuan for s in all_tail_slots)

    # STRICT POINT-IN-TIME ASSIGNMENT (freeze <= T-1 BEFORE update!)
    assign = assign_point_in_time_groups(
        308, eq2_filled_by_day, eq2_selected_by_day, tail_slots_by_day, rolling_window=20
    )

    # Ex-post ever-filled / ever-selected in equal_2_c3 (STRICTLY FOR EX-POST ATTRIBUTION ONLY!)
    eq2_ever_filled_308 = set().union(*eq2_filled_by_day)
    eq2_ever_selected_308 = set().union(*eq2_selected_by_day)
    eq2_first154_filled = set().union(*eq2_filled_by_day[:154])
    eq2_first154_selected = set().union(*eq2_selected_by_day[:154])

    # Audit v9 numbers:
    # (1) v9's 218 tail_only_new_vs_eq2 stocks / 526 fills
    p3_head_ids_308 = {l.panel_id for l in all_lots if l.head == 1}
    p3_tail_ids_308 = {l.panel_id for l in all_lots if l.head == 0}
    v9_218_ids = (p3_tail_ids_308 - p3_head_ids_308) - eq2_ever_filled_308
    v9_218_slots = [s for s in all_tail_slots if s.panel_id in v9_218_ids and s.is_filled]
    require(len(v9_218_ids) == 218 and len(v9_218_slots) == 526, "v9 218/526 anchor")
    v9_218_ever_selected_in_eq2 = len(v9_218_ids & eq2_ever_selected_308)
    v9_218_all_pit_h0 = all(assign[s.day_idx][s.panel_id]["cum_h"] == 0 for s in v9_218_slots)

    # (2) v9's 254 stocks first appearing in tail during second_154 (not filled in tail during first_154)
    p3_tail_h1_filled = {l.panel_id for l in all_lots if l.head == 0 and l.open_day < 154}
    p3_tail_h2_filled = {l.panel_id for l in all_lots if l.head == 0 and l.open_day >= 154}
    v9_254_ids = p3_tail_h2_filled - p3_tail_h1_filled
    require(len(v9_254_ids) == 254, f"v9 254 anchor got {len(v9_254_ids)}")
    v9_254_in_h1_eq2_filled = v9_254_ids & eq2_first154_filled
    v9_254_in_h1_eq2_sel_unfilled = (v9_254_ids & eq2_first154_selected) - eq2_first154_filled
    v9_254_never_h1_eq2_sel = v9_254_ids - eq2_first154_selected

    v9_254_h2_lots = [l for l in all_lots if l.head == 0 and l.open_day >= 154 and l.panel_id in v9_254_ids]
    v9_reconciliation_audit = dict(
        v9_218_tail_only_new=dict(
            distinct_stocks=len(v9_218_ids),
            fills=len(v9_218_slots),
            net_pnl_yuan=sum(s.net_pnl_yuan for s in v9_218_slots),
            all_fills_had_pit_h0=v9_218_all_pit_h0,
            ever_selected_in_eq2_but_unfilled=v9_218_ever_selected_in_eq2,
            never_selected_in_eq2_ever=len(v9_218_ids) - v9_218_ever_selected_in_eq2,
        ),
        v9_254_second154_first_tail=dict(
            distinct_stocks=len(v9_254_ids),
            already_filled_in_first154_eq2=len(v9_254_in_h1_eq2_filled),
            selected_in_first154_eq2_but_unfilled=len(v9_254_in_h1_eq2_sel_unfilled),
            never_selected_in_first154_eq2=len(v9_254_never_h1_eq2_sel),
            sum_check=len(v9_254_in_h1_eq2_filled) + len(v9_254_in_h1_eq2_sel_unfilled) + len(v9_254_never_h1_eq2_sel),
            h2_pnl_already_filled_in_h1_eq2_yuan=sum(l.total_net_pnl for l in v9_254_h2_lots if l.panel_id in v9_254_in_h1_eq2_filled),
            h2_pnl_sel_unfilled_in_h1_eq2_yuan=sum(l.total_net_pnl for l in v9_254_h2_lots if l.panel_id in v9_254_in_h1_eq2_sel_unfilled),
            h2_pnl_never_sel_in_h1_eq2_yuan=sum(l.total_net_pnl for l in v9_254_h2_lots if l.panel_id in v9_254_never_h1_eq2_sel),
            h2_pnl_total_yuan=sum(l.total_net_pnl for l in v9_254_h2_lots),
        ),
    )

    # Build daily anonymous time series across all 308 days
    daily_rows = []
    for t in range(308):
        d = dates[t]
        prev_nav = p3_daily[t]["prev_nav"]
        dslots = tail_slots_by_day[t]
        da = assign[t]

        rec = dict(
            date=d,
            month=d[:7],
            day_idx=t,
            in_first_154=int(t < 154),
            in_second_154=int(t >= 154),
            in_dev_ex20_ex924=int(t >= 20 and not (EX924_FIRST <= d <= EX924_LAST)),
            in_eval_248=int(t >= 60),
            in_other_188=int(60 <= t < 248),
            in_old_last60=int(t >= 248),
            r20_history_ready=int(t >= 20),
            n_pool=pool_sizes[t],
            tail_slots=len(dslots),
            prev_nav=prev_nav,
        )

        # Primary cumulative 00/01/10/11 + unseen_h / seen_h / all_tail
        for g in GROUPS_4:
            gs = [s for s in dslots if da[s.panel_id]["cum_ht"] == g]
            pnl_y = sum(s.net_pnl_yuan for s in gs)
            rec[f"cum_{g}_slots"] = len(gs)
            rec[f"cum_{g}_fills"] = sum(1 for s in gs if s.is_filled)
            rec[f"cum_{g}_req_yuan"] = sum(s.req_yuan for s in gs)
            rec[f"cum_{g}_entry_yuan"] = sum(s.entry_yuan for s in gs)
            rec[f"cum_{g}_pnl_yuan"] = pnl_y
            rec[f"cum_{g}_bp"] = pnl_y / prev_nav * 1e4

        rec["cum_unseen_h_bp"] = rec["cum_00_bp"] + rec["cum_01_bp"]
        rec["cum_seen_h_bp"] = rec["cum_10_bp"] + rec["cum_11_bp"]
        rec["cum_all_tail_bp"] = rec["cum_unseen_h_bp"] + rec["cum_seen_h_bp"]
        rec["cum_unseen_h_pnl_yuan"] = rec["cum_00_pnl_yuan"] + rec["cum_01_pnl_yuan"]
        rec["cum_seen_h_pnl_yuan"] = rec["cum_10_pnl_yuan"] + rec["cum_11_pnl_yuan"]
        rec["cum_all_tail_pnl_yuan"] = rec["cum_unseen_h_pnl_yuan"] + rec["cum_seen_h_pnl_yuan"]
        require(
            abs(rec["cum_all_tail_pnl_yuan"] - daily_lot_stats[t]["tail_lot_total_yuan"]) < 1e-6,
            f"daily tail sum conservation failed on {d}",
        )

        # Ex-post split of point-in-time unseen_h (STRICTLY EX-POST ATTRIBUTION ONLY!)
        u_slots = [s for s in dslots if da[s.panel_id]["cum_h"] == 0]
        u_later = [s for s in u_slots if s.panel_id in eq2_ever_filled_308]
        u_never = [s for s in u_slots if s.panel_id not in eq2_ever_filled_308]
        rec["expost_unseen_reaches_later_slots"] = len(u_later)
        rec["expost_unseen_reaches_later_fills"] = sum(1 for s in u_later if s.is_filled)
        rec["expost_unseen_reaches_later_pnl_yuan"] = sum(s.net_pnl_yuan for s in u_later)
        rec["expost_unseen_reaches_later_bp"] = rec["expost_unseen_reaches_later_pnl_yuan"] / prev_nav * 1e4
        rec["expost_unseen_never_reaches_slots"] = len(u_never)
        rec["expost_unseen_never_reaches_fills"] = sum(1 for s in u_never if s.is_filled)
        rec["expost_unseen_never_reaches_pnl_yuan"] = sum(s.net_pnl_yuan for s in u_never)
        rec["expost_unseen_never_reaches_bp"] = rec["expost_unseen_never_reaches_pnl_yuan"] / prev_nav * 1e4
        require(
            abs((rec["expost_unseen_reaches_later_bp"] + rec["expost_unseen_never_reaches_bp"]) - rec["cum_unseen_h_bp"]) < 1e-11,
            "expost unseen split additivity",
        )

        # Selection-based exposure diagnostic (h_sel == 0 vs h_sel == 1 & h == 0)
        u_never_sel = [s for s in u_slots if da[s.panel_id]["cum_h_sel"] == 0]
        u_sel_unfilled = [s for s in u_slots if da[s.panel_id]["cum_h_sel"] == 1]
        rec["sel_never_selected_h_bp"] = sum(s.net_pnl_yuan for s in u_never_sel) / prev_nav * 1e4
        rec["sel_selected_but_unfilled_h_bp"] = sum(s.net_pnl_yuan for s in u_sel_unfilled) / prev_nav * 1e4
        require(
            abs((rec["sel_never_selected_h_bp"] + rec["sel_selected_but_unfilled_h_bp"]) - rec["cum_unseen_h_bp"]) < 1e-11,
            "sel split additivity",
        )

        # Rolling-20d sensitivity
        for g in GROUPS_4:
            gs = [s for s in dslots if da[s.panel_id]["r20_ht"] == g]
            rec[f"r20_{g}_bp"] = sum(s.net_pnl_yuan for s in gs) / prev_nav * 1e4
        rec["r20_unseen_h_bp"] = rec["r20_00_bp"] + rec["r20_01_bp"]
        rec["r20_seen_h_bp"] = rec["r20_10_bp"] + rec["r20_11_bp"]

        # Same-day, same-rank-band, pre-trade size-matched comparison (cumulative h)
        m_cum = compute_rank_size_matched_day(dslots, da, key_h="cum_h")
        rec["matched_cells"] = m_cum["matched_cells"]
        rec["unmatched_cells"] = m_cum["unmatched_cells"]
        rec["matched_zero_req_slots"] = m_cum["zero_req_slots"]
        rec["matched_req_yuan_per_side"] = m_cum["matched_req_yuan_per_side"]
        rec["unmatched_u_req_yuan"] = m_cum["unmatched_u_req_yuan"]
        rec["unmatched_s_req_yuan"] = m_cum["unmatched_s_req_yuan"]
        rec["matched_u_bp"] = m_cum["matched_u_bp"]
        rec["matched_s_bp"] = m_cum["matched_s_bp"]
        rec["matched_diff_bp"] = m_cum["matched_diff_bp"]
        rec["_m_cum"] = m_cum
        daily_rows.append(rec)

    # Slice summaries (7 standard slices + rolling-20d ready 288d vs warmup 20d)
    slices_map = period_rows_7(daily_rows)
    slices_map["r20_warmup_20"] = daily_rows[:20]
    slices_map["r20_ready_288"] = daily_rows[20:]

    def _summarize_slice_series(srows, cols):
        sdates = [r["date"] for r in srows]
        return {col: hac5_card([r[col] for r in srows], sdates) for col in cols}

    primary_cols = (
        "cum_unseen_h_bp", "cum_00_bp", "cum_01_bp", "cum_10_bp", "cum_11_bp",
        "cum_seen_h_bp", "cum_all_tail_bp",
        "expost_unseen_reaches_later_bp", "expost_unseen_never_reaches_bp",
        "sel_never_selected_h_bp", "sel_selected_but_unfilled_h_bp",
        "matched_u_bp", "matched_s_bp", "matched_diff_bp",
    )
    r20_cols = ("r20_unseen_h_bp", "r20_00_bp", "r20_01_bp", "r20_10_bp", "r20_11_bp", "r20_seen_h_bp")

    slice_inference = {sn: _summarize_slice_series(slices_map[sn], primary_cols) for sn in SLICES_7}
    rolling20_inference = {
        sn: _summarize_slice_series(slices_map[sn], r20_cols)
        for sn in ("r20_warmup_20", "r20_ready_288", "dev_308", "first_154", "second_154", "dev_ex20_ex924", "eval_248", "old_last60")
    }

    # Aggregate slot/fill/yuan/breadth/concentration tables across full 308d (and r20_ready_288)
    def _group_table(slots_list, assign_key, group_pred_map):
        tot_pnl = sum(s.net_pnl_yuan for s in slots_list)
        out = {}
        for gname, pred in group_pred_map.items():
            sub = [s for s in slots_list if pred(assign[s.day_idx][s.panel_id])]
            out[gname] = summarize_slot_group(sub, total_tail_pnl_yuan=tot_pnl)
        # Verify 4-way slot/fill/pnl conservation
        require(sum(out[g]["slots"] for g in GROUPS_4) == len(slots_list), f"4-way slot conservation {assign_key}")
        require(abs(sum(out[g]["net_pnl_yuan"] for g in GROUPS_4) - tot_pnl) < 1e-5, f"4-way pnl conservation {assign_key}")
        return out

    cum_group_stats = _group_table(
        all_tail_slots, "cum_ht",
        {
            "00": lambda a: a["cum_ht"] == "00",
            "01": lambda a: a["cum_ht"] == "01",
            "10": lambda a: a["cum_ht"] == "10",
            "11": lambda a: a["cum_ht"] == "11",
            "unseen_h": lambda a: a["cum_h"] == 0,
            "seen_h": lambda a: a["cum_h"] == 1,
            "all_tail": lambda a: True,
        },
    )
    sel_group_stats = _group_table(
        all_tail_slots, "cum_sel_ht",
        {
            "00": lambda a: a["cum_sel_ht"] == "00",
            "01": lambda a: a["cum_sel_ht"] == "01",
            "10": lambda a: a["cum_sel_ht"] == "10",
            "11": lambda a: a["cum_sel_ht"] == "11",
            "unseen_h_sel": lambda a: a["cum_h_sel"] == 0,
            "seen_h_sel": lambda a: a["cum_h_sel"] == 1,
            "h_unfilled_but_previously_selected": lambda a: a["cum_h"] == 0 and a["cum_h_sel"] == 1,
            "all_tail": lambda a: True,
        },
    )
    r20_ready_slots = [s for s in all_tail_slots if s.day_idx >= 20]
    r20_warmup_slots = [s for s in all_tail_slots if s.day_idx < 20]
    r20_group_stats = dict(
        warmup_lt20_days=20,
        warmup_lt20_slots=len(r20_warmup_slots),
        warmup_lt20_fills=sum(1 for s in r20_warmup_slots if s.is_filled),
        warmup_lt20_pnl_yuan=sum(s.net_pnl_yuan for s in r20_warmup_slots),
        ready_288d=_group_table(
            r20_ready_slots, "r20_ht_ready_288",
            {
                "00": lambda a: a["r20_ht"] == "00",
                "01": lambda a: a["r20_ht"] == "01",
                "10": lambda a: a["r20_ht"] == "10",
                "11": lambda a: a["r20_ht"] == "11",
                "unseen_h": lambda a: a["r20_h"] == 0,
                "seen_h": lambda a: a["r20_h"] == 1,
                "all_tail": lambda a: True,
            },
        ),
    )

    # Ex-post decomposition stats on point-in-time unseen_h (STRICTLY ATTRIBUTION ONLY!)
    pit_unseen_slots = [s for s in all_tail_slots if assign[s.day_idx][s.panel_id]["cum_h"] == 0]
    expost_unseen_decomp = dict(
        attribution_only_not_a_rule=True,
        total_pit_unseen_h=summarize_slot_group(pit_unseen_slots, total_tail_pnl_yuan=total_tail_pnl_yuan),
        reaches_eq2_later=summarize_slot_group(
            [s for s in pit_unseen_slots if s.panel_id in eq2_ever_filled_308],
            total_tail_pnl_yuan=total_tail_pnl_yuan,
        ),
        never_reaches_eq2_ever=summarize_slot_group(
            [s for s in pit_unseen_slots if s.panel_id not in eq2_ever_filled_308],
            total_tail_pnl_yuan=total_tail_pnl_yuan,
        ),
    )
    require(
        expost_unseen_decomp["reaches_eq2_later"]["slots"] + expost_unseen_decomp["never_reaches_eq2_ever"]["slots"]
        == expost_unseen_decomp["total_pit_unseen_h"]["slots"],
        "expost unseen slot conservation",
    )

    # Matched comparison aggregate coverage & per-band breakdown
    matched_coverage = dict(
        descriptive_only_no_reallocation_claim=True,
        pre_trade_fields_used="rank band from exact pre-trade N_pool ceil cuts (2%/3%/4%/5%); size strata from pre-trade orders.csv reserved yuan median",
        days_with_any_matched_cell=sum(1 for r in daily_rows if r["matched_cells"] > 0),
        total_matched_cells=sum(r["matched_cells"] for r in daily_rows),
        total_unmatched_cells=sum(r["unmatched_cells"] for r in daily_rows),
        total_zero_req_slots=sum(r["matched_zero_req_slots"] for r in daily_rows),
        zero_req_unseen_h_slots=sum(r["_m_cum"]["zero_req_u_slots"] for r in daily_rows),
        zero_req_seen_h_slots=sum(r["_m_cum"]["zero_req_s_slots"] for r in daily_rows),
        matched_unseen_h_slots=sum(r["_m_cum"]["matched_u_slots"] for r in daily_rows),
        matched_seen_h_slots=sum(r["_m_cum"]["matched_s_slots"] for r in daily_rows),
        unmatched_unseen_h_slots=sum(r["_m_cum"]["unmatched_u_slots"] for r in daily_rows),
        unmatched_seen_h_slots=sum(r["_m_cum"]["unmatched_s_slots"] for r in daily_rows),
        matched_req_yuan_per_side=sum(r["matched_req_yuan_per_side"] for r in daily_rows),
        unmatched_unseen_h_req_yuan=sum(r["unmatched_u_req_yuan"] for r in daily_rows),
        unmatched_seen_h_req_yuan=sum(r["unmatched_s_req_yuan"] for r in daily_rows),
        matched_unseen_h_pnl_yuan=sum(r["_m_cum"]["matched_u_pnl_yuan"] for r in daily_rows),
        matched_seen_h_pnl_yuan=sum(r["_m_cum"]["matched_s_pnl_yuan"] for r in daily_rows),
        matched_diff_pnl_yuan=sum(r["_m_cum"]["matched_diff_pnl_yuan"] for r in daily_rows),
        unmatched_unseen_h_pnl_yuan=sum(r["_m_cum"]["unmatched_u_pnl_yuan"] for r in daily_rows),
        unmatched_seen_h_pnl_yuan=sum(r["_m_cum"]["unmatched_s_pnl_yuan"] for r in daily_rows),
        by_rank_band={
            b: dict(
                matched_cells=sum(r["_m_cum"]["by_band"][b]["matched_cells"] for r in daily_rows),
                unmatched_cells=sum(r["_m_cum"]["by_band"][b]["unmatched_cells"] for r in daily_rows),
                matched_req_yuan_per_side=sum(r["_m_cum"]["by_band"][b]["matched_req_yuan"] for r in daily_rows),
                matched_u_bp=hac5_card([r["_m_cum"]["by_band"][b]["matched_u_bp"] for r in daily_rows], dates),
                matched_s_bp=hac5_card([r["_m_cum"]["by_band"][b]["matched_s_bp"] for r in daily_rows], dates),
                matched_diff_bp=hac5_card([r["_m_cum"]["by_band"][b]["matched_diff_bp"] for r in daily_rows], dates),
            )
            for b in RANK_BANDS
        },
    )
    # Conservation check: zero_req + matched_u + matched_s + unmatched_u + unmatched_s == 11,586!
    mc_sum = (
        matched_coverage["total_zero_req_slots"]
        + matched_coverage["matched_unseen_h_slots"]
        + matched_coverage["matched_seen_h_slots"]
        + matched_coverage["unmatched_unseen_h_slots"]
        + matched_coverage["unmatched_seen_h_slots"]
    )
    require(mc_sum == 11586, f"matched slot conservation {mc_sum} != 11586")

    # Write anonymous 308-day CSV (ZERO stock IDs!)
    csv_cols = [k for k in daily_rows[0].keys() if not k.startswith("_")]
    part_csv = out_csv.with_suffix(".tmp")
    with part_csv.open("wt", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=csv_cols)
        w.writeheader()
        for r in daily_rows:
            w.writerow({k: (repr(float(r[k])) if isinstance(r[k], float) else r[k]) for k in csv_cols})
    part_csv.replace(out_csv)
    csv_sha = sha(out_csv)

    report = dict(
        schema="priorreach-v10-report",
        sessions=308,
        initial_capital_yuan=CAP,
        return_denominator="open-day prev_nav of priority2_5_c3 (daily_bp = sum_lot_net_pnl / prev_nav * 1e4; empty day = 0.0)",
        descriptive_only_no_reallocation_claim=True,
        verification=dict(
            prefund_full_shas_verified=prefund_shas,
            p3_lot_reconciliation=recon,
            v9_daily_parity=v9_parity,
            total_tail_slots_conserved=11586,
            total_tail_fills_conserved=10620,
        ),
        v9_reconciliation_audit=v9_reconciliation_audit,
        cumulative_group_stats=cum_group_stats,
        selection_exposure_stats=sel_group_stats,
        rolling20_group_stats=r20_group_stats,
        expost_unseen_h_decomposition=expost_unseen_decomp,
        matched_rank_size_coverage=matched_coverage,
        slice_inference=slice_inference,
        rolling20_slice_inference=rolling20_inference,
        priorreach_daily_csv=out_csv.name,
        priorreach_daily_csv_sha256=csv_sha,
    )
    part_json = out_json.with_suffix(".tmp")
    part_json.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    part_json.replace(out_json)
    print(json.dumps({
        "exact_lot_residual_yuan": recon["unattributable_residual_yuan"],
        "v9_218_verified": v9_reconciliation_audit["v9_218_tail_only_new"]["distinct_stocks"],
        "v9_254_already_in_h1_eq2": v9_reconciliation_audit["v9_254_second154_first_tail"]["already_filled_in_first154_eq2"],
        "unseen_h_308_bp": round(slice_inference["dev_308"]["cum_unseen_h_bp"]["mean_bp"], 4),
        "seen_h_308_bp": round(slice_inference["dev_308"]["cum_seen_h_bp"]["mean_bp"], 4),
        "matched_diff_308_bp": round(slice_inference["dev_308"]["matched_diff_bp"]["mean_bp"], 4),
        "csv_sha256": csv_sha,
    }))
    return report


if __name__ == "__main__":
    run_priorreach(
        Path(sys.argv[1]),
        Path(sys.argv[2]),
        Path(sys.argv[3]) if sys.argv[3] != "-" else None,
        Path(sys.argv[4]),
        Path(sys.argv[5]),
    )
