"""[profitbreadth] v9：三户账户桥接（原保额/前2%均分/无日内）与 3% 原保额逐股净损益广度复验。

严格只读复用已签收 308 日开发期账簿（prefund + cashbridge）与同机 projection 价格：
- 零新 SQL、零重跑模拟、零调参、零重选、零证券标识导出；
- Part 1：2%/3% 目标现金各冻结三户（priority2_5, equal_2, base_only），主检 3% 原保额减前 2% 均分，
  次检 2% 同差，并用前 2% 均分减无日内拆分头部贡献，精确复原 cashbridge 两档开关差及扩股差中差；
  覆盖 308 全日、前后 154、核心 282、原 248/188/末 60 日，核查非同隔夜引起的头部漂移；
- Part 2：在 priority2_5_c3 内按原 Active 开仓订单逐笔追踪当日平仓、T+k 顺延平仓与期末未平市值
  （净费用与冲击，严防跨样本归属与重复扣费），逐日及全期精确对账至 daily.csv direct+carry，
  分离可核归属与任何余项；按全体、头部/尾部、仅尾部新股（未在 equal_2_c3 成交）、重合股分组统计
  净正/零/负、成交次数分档、去重、金额、集中度与最强 1/10 股贡献；前 154 日仅按已平历史冻结分类，
  检验后 154 日再出现、净正比例、组合贡献并单列未再现与跨 154 边界仓位（描述性覆盖复验，不宣称个股显著）。
"""
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from itertools import zip_longest
import json
import math
from pathlib import Path
from statistics import fmean, median
import struct
import sys

from cash_allocation import COMPONENTS
from cashbridge_report import (
    audit_funds_cashbridge,
    audit_orders_cashbridge,
    excess_drawdown,
    series_contrast,
)
from flowaccount_report import EXPECTED_PREFUND_SHAS, verify_baseline_shas
from prefund_grid import CAP
from verify import EX924_FIRST, EX924_LAST, hac, key, nums, read, require, sha

EPS = 1.0e-6
SIX_ARMS = (
    ("priority2_5_c2", 2, "prefund"),
    ("equal_2_c2",     2, "prefund"),
    ("base_only_c2",   2, "cashbridge"),
    ("priority2_5_c3", 3, "prefund"),
    ("equal_2_c3",     3, "prefund"),
    ("base_only_c3",   3, "cashbridge"),
)
SIX_ARM_NAMES = tuple(a[0] for a in SIX_ARMS)
SIX_CASH_PCT = {a[0]: a[1] for a in SIX_ARMS}
COMP_COLS = (
    ("ex", 1e4),
    ("net", 1e4),
    ("t0_bp", 1.0),
    ("direct_bp", 1.0),
    ("carry_bp", 1.0),
    ("cash_bp", 1.0),
    ("base_bp", 1.0),
    ("im_beta_bp", 1.0),
    ("basis_bp", 1.0),
)
SLICES_7 = ("dev_308", "first_154", "second_154", "dev_ex20_ex924", "eval_248", "other_188", "old_last60")
FILL_BUCKETS = (
    ("1",     lambda n: n == 1),
    ("2-3",   lambda n: 2 <= n <= 3),
    ("4-9",   lambda n: 4 <= n <= 9),
    ("10-19", lambda n: 10 <= n <= 19),
    ("20+",   lambda n: n >= 20),
)


def period_rows_7(arr):
    require(len(arr) == 308, f"expected 308 rows, got {len(arr)}")
    outside = lambda x: not (EX924_FIRST <= x["date"] <= EX924_LAST)
    sl = {
        "dev_308": arr,
        "first_154": arr[:154],
        "second_154": arr[154:],
        "dev_ex20_ex924": [x for x in arr[20:] if outside(x)],
        "eval_248": arr[60:],
        "other_188": arr[60:248],
        "old_last60": arr[248:],
    }
    require(len(sl["first_154"]) == 154 and len(sl["second_154"]) == 154, "halves")
    require(len(sl["dev_ex20_ex924"]) == 282 and len(sl["eval_248"]) == 248, "core/eval")
    require(len(sl["other_188"]) == 188 and len(sl["old_last60"]) == 60, "188/60")
    return sl


def load_six_accounts(prefund_root, cashbridge_root):
    """只读载入 6 账户（来自 prefund 与 cashbridge 原签收账簿），并核验共同账户逐位一致。"""
    prefund_shas = verify_baseline_shas(prefund_root, "full")
    cb_shas = {p.name: sha(p) for p in sorted(cashbridge_root.glob("daily.csv*"))}
    require(len(cb_shas) == 6, "cashbridge 6 ledger files")

    # Verify priority2_5_c2 and priority2_5_c3 match bit-for-bit between prefund and cashbridge
    parity = {}
    for arm_name in ("priority2_5_c2", "priority2_5_c3"):
        p_cnt = {}
        for fname in ("daily.csv", "daily.csv.d5.csv", "daily.csv.cash.csv",
                      "daily.csv.sales.csv", "daily.csv.slots.csv", "daily.csv.orders.csv"):
            def _iter_arm(path):
                with path.open("rt", encoding="utf-8", newline="") as f:
                    yield next(f)
                    for line in f:
                        if line.split(",", 2)[1] == arm_name:
                            yield line
            n = 0
            for a_l, b_l in zip_longest(_iter_arm(prefund_root / fname), _iter_arm(cashbridge_root / fname)):
                require(a_l == b_l, f"prefund vs cashbridge mismatch {arm_name} {fname} row {n}")
                n += 1
            p_cnt[fname] = n - 1
        parity[arm_name] = p_cnt

    # Load daily + d5 + slots for the 6 target accounts
    source_for = {name: (prefund_root if src == "prefund" else cashbridge_root) for name, _, src in SIX_ARMS}
    raw_rows = {}
    for root in (prefund_root, cashbridge_root):
        wanted = {name for name, src in source_for.items() if src == root}
        for r in read(root / "daily.csv"):
            k = key(r)
            if k[1] in wanted and k[2] == CAP:
                require(k not in raw_rows, "unique daily key")
                raw_rows[k] = nums(r)
        for r in read(root / "daily.csv.d5.csv"):
            k = key(r)
            if k[1] in wanted and k[2] == CAP:
                raw_rows[k].update(nums(r))

    slots = defaultdict(dict)
    for root in (prefund_root, cashbridge_root):
        wanted = {name for name, src in source_for.items() if src == root}
        for r in read(root / "daily.csv.slots.csv"):
            k = key(r)
            if k[1] in wanted and k[2] == CAP:
                i = int(r["id"])
                require(i not in slots[k], "unique slot")
                slots[k][i] = tuple(float(r[c]) for c in ("head", "blocked", "submitted", "capacity", "allocation", "spent"))

    accounts = defaultdict(list)
    for (date, arm, cap), r in sorted(raw_rows.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        acct = accounts[arm]
        prev = acct[-1]["nav"] if acct else float(cap)
        r["prev_nav"] = prev
        r["ret"] = r["nav"] / prev - 1.0
        r["net"] = r["ret"] - r["index2000"]
        r["ex"] = r["net"] - r["future_basis"] / prev
        r["direct_bp"] = r["positive_direct"] / prev * 1e4
        r["carry_bp"] = r["buy_carry"] / prev * 1e4
        r["basis_bp"] = r["future_basis"] / prev * 1e4
        r["t0_bp"] = r["carry_bp"] + r["direct_bp"]
        idx = r["index2000"]
        ratio = r["opening_cash"] / prev
        r["cash_bp"] = -ratio * idx * 1e4
        r["base_bp"] = (r["base_pnl"] / prev - (1.0 - ratio) * idx) * 1e4
        r["im_beta_bp"] = (r["future_pnl"] - r["future_basis"]) / prev * 1e4
        require(abs(sum(r[k] for k in COMPONENTS) - r["net"] * 1e4) < 1e-8, f"attribution {arm} {date}")
        g = slots[date, arm, cap]
        r["slots_map"] = g
        r["head_fills"] = sum(1 for v in g.values() if v[0] == 1 and v[5] > 0)
        r["tail_fills"] = sum(1 for v in g.values() if v[0] == 0 and v[5] > 0)
        acct.append(r)

    for name in SIX_ARM_NAMES:
        require(len(accounts[name]) == 308, f"308 days for {name}")
    dates = [r["date"] for r in accounts["priority2_5_c3"]]
    for name in SIX_ARM_NAMES:
        require([r["date"] for r in accounts[name]] == dates, "aligned 308 dates")

    return accounts, dates, prefund_shas, cb_shas, parity


def compute_three_arm_bridge(accounts):
    """计算 7 个分段上的三户桥接分解与扩股差中差，并严格验证精确复原 cashbridge 开关差。"""
    sliced = {name: period_rows_7(accounts[name]) for name in SIX_ARM_NAMES}
    out = {}
    for sn in SLICES_7:
        p2 = sliced["priority2_5_c2"][sn]
        e2 = sliced["equal_2_c2"][sn]
        b2 = sliced["base_only_c2"][sn]
        p3 = sliced["priority2_5_c3"][sn]
        e3 = sliced["equal_2_c3"][sn]
        b3 = sliced["base_only_c3"][sn]
        dates = [r["date"] for r in p3]

        def _diff(left, right):
            return {
                c: [(x[c] - y[c]) * mult for x, y in zip(left, right, strict=True)]
                for c, mult in COMP_COLS
            }

        s_c3_tail = _diff(p3, e3)  # Primary: 3% priority2_5 - equal_2
        s_c2_tail = _diff(p2, e2)  # Secondary: 2% priority2_5 - equal_2
        s_c3_head = _diff(e3, b3)  # 3% head contribution
        s_c2_head = _diff(e2, b2)  # 2% head contribution
        s_c3_on_off = _diff(p3, b3)  # cashbridge 3% ON - OFF
        s_c2_on_off = _diff(p2, b2)  # cashbridge 2% ON - OFF
        s_tail_did = {c: [a - b for a, b in zip(s_c3_tail[c], s_c2_tail[c])] for c, _ in COMP_COLS}
        s_head_did = {c: [a - b for a, b in zip(s_c3_head[c], s_c2_head[c])] for c, _ in COMP_COLS}
        s_total_did = {c: [a - b for a, b in zip(s_c3_on_off[c], s_c2_on_off[c])] for c, _ in COMP_COLS}

        # Exact algebraic bridge identities on EVERY day and EVERY component!
        max_id_err = 0.0
        for c, _ in COMP_COLS:
            for t in range(len(dates)):
                max_id_err = max(
                    max_id_err,
                    abs((s_c3_head[c][t] + s_c3_tail[c][t]) - s_c3_on_off[c][t]),
                    abs((s_c2_head[c][t] + s_c2_tail[c][t]) - s_c2_on_off[c][t]),
                    abs((s_head_did[c][t] + s_tail_did[c][t]) - s_total_did[c][t]),
                )
        require(max_id_err < 1e-11, f"three-arm bridge identity error {max_id_err}")

        out[sn] = dict(
            max_identity_err=max_id_err,
            c3_tail_exp=series_contrast(dates, s_c3_tail),
            c2_tail_exp=series_contrast(dates, s_c2_tail),
            c3_head=series_contrast(dates, s_c3_head),
            c2_head=series_contrast(dates, s_c2_head),
            c3_on_minus_off=series_contrast(dates, s_c3_on_off),
            c2_on_minus_off=series_contrast(dates, s_c2_on_off),
            tail_exp_did=series_contrast(dates, s_tail_did),
            head_did=series_contrast(dates, s_head_did),
            total_did=series_contrast(dates, s_total_did),
        )
    return out


def compute_head_drift(prefund_root, accounts):
    """核查 priority2_5 与 equal_2 因跨日非同隔夜状态引起的头部委托/成交漂移（2% 与 3% 档）。"""
    # Load active orders (kind == 3) for priority2_5_c2, equal_2_c2, priority2_5_c3, equal_2_c3
    wanted = {"priority2_5_c2", "equal_2_c2", "priority2_5_c3", "equal_2_c3"}
    plans = {arm: defaultdict(dict) for arm in wanted}
    for o in read(prefund_root / "daily.csv.orders.csv"):
        arm = o["arm"]
        if arm not in wanted or int(float(o["capital"])) != CAP or int(o["kind"]) != 3:
            continue
        plans[arm][o["date"]][int(o["id"])] = (
            bool(int(o["head"])),
            float(o["raw"]),
            float(o["filled"]),
            float(o["allocation"]),
            -float(o["flow"]),
        )

    dates = [r["date"] for r in accounts["priority2_5_c3"]]
    drift = {}
    for c in (2, 3):
        p_arm, e_arm = f"priority2_5_c{c}", f"equal_2_c{c}"
        st = Counter()
        for d in dates:
            a, b = plans[p_arm][d], plans[e_arm][d]
            h_ids = {i for i, v in b.items()}
            p_head = {i for i, v in a.items() if v[0]}
            require(h_ids == p_head, f"head roster mismatch {p_arm} vs {e_arm} on {d}")
            changed_ord = [i for i in h_ids if a[i][1] != b[i][1]]
            st["head_slots_total"] += len(h_ids)
            st["head_changed_orders"] += len(changed_ord)
            st["head_changed_days"] += int(bool(changed_ord))
            st["head_changed_allocations"] += sum(abs(a[i][3] - b[i][3]) > EPS for i in h_ids)
            st["head_abs_share_delta"] += sum(abs(a[i][1] - b[i][1]) for i in h_ids)
            st["head_abs_paid_delta"] += sum(abs(a[i][4] - b[i][4]) for i in h_ids)
            f_a = {i for i in h_ids if a[i][2] > 0}
            f_b = {i for i in h_ids if b[i][2] > 0}
            st["new_head_fills"] += len(f_a - f_b)
            st["lost_head_fills"] += len(f_b - f_a)
            st["p_head_fills"] += len(f_a)
            st["e_head_fills"] += len(f_b)
            # Also track head paid difference (signed)
            st["head_signed_paid_delta"] += sum(a[i][4] - b[i][4] for i in h_ids)
        drift[f"c{c}"] = dict(st)
    return drift, plans


def read_projection_marks_and_retired(work_root, dates, n_sz):
    """读取 308 日 projection/*.bin 的 close_mark(col 1) 与 retired(col 7)，与 sim.cpp 逐日 mark[i] 完全同源。"""
    header = struct.Struct("<10sII7d")
    marks = []
    retired_sets = []
    running_mark = [0.0] * n_sz
    for d in dates:
        b = (work_root / "projection" / f"{d}.bin").read_bytes()
        bdate, count, width, *_ = header.unpack_from(b)
        require(bdate.decode("ascii") == d and width == 52, f"projection header {d}")
        ids = struct.unpack_from(f"<{count}I", b, header.size)
        off = header.size + 4 * count
        ret_today = set()
        for idx_k, pid in enumerate(ids):
            row_off = off + idx_k * 52 * 8
            close_m = struct.unpack_from("<d", b, row_off + 1 * 8)[0]
            ret_v = struct.unpack_from("<d", b, row_off + 7 * 8)[0]
            if math.isfinite(close_m) and close_m > 0.0:
                running_mark[pid] = close_m
            if math.isfinite(ret_v) and ret_v > 0.0:
                ret_today.add(pid)
        marks.append(list(running_mark))
        retired_sets.append(ret_today)
    return marks, retired_sets


@dataclass
class T0Lot:
    lot_id: int
    open_day: int
    open_date: str
    panel_id: int
    head: int
    open_prev_nav: float
    entry_q: float
    entry_value: float
    entry_fee: float
    entry_flow: float
    rem_q: float
    same_day_exit_q: float = 0.0
    same_day_exit_value: float = 0.0
    same_day_exit_fee: float = 0.0
    same_day_exit_flow: float = 0.0
    carry_exit_q: float = 0.0
    carry_exit_value: float = 0.0
    carry_exit_fee: float = 0.0
    carry_exit_flow: float = 0.0
    terminal_mtm_q: float = 0.0
    terminal_mtm_value: float = 0.0
    retired_writeoff_q: float = 0.0
    close_day: int = -1
    closed_by_retire: bool = False

    @property
    def direct_pnl(self):
        return self.entry_flow * (self.same_day_exit_q / self.entry_q) + self.same_day_exit_flow

    @property
    def carry_realized_pnl(self):
        return self.entry_flow * (self.carry_exit_q / self.entry_q) + self.carry_exit_flow

    @property
    def terminal_mtm_pnl(self):
        return self.entry_flow * (self.terminal_mtm_q / self.entry_q) + self.terminal_mtm_value

    @property
    def retired_pnl(self):
        return self.entry_flow * (self.retired_writeoff_q / self.entry_q)

    @property
    def total_net_pnl(self):
        return self.direct_pnl + self.carry_realized_pnl + self.terminal_mtm_pnl + self.retired_pnl


def reconstruct_exact_t0_lots(prefund_root, work_root, arm_name, daily_rows):
    """从原签收 orders.csv + cash.csv + projection 精确重建每一笔 Active 开仓单的全生命周期净损益。

    - 严禁重复扣费：orders.csv 与 cash.csv 中的 flow 已包含冲击后成交价与买/卖手续费；
    - 严防跨仓归属：校验每只股票开新 Active 单时不存在未平 delta（open_lot[pid] is None）；
    - 逐日核对 sum(direct_pnl) == daily.csv direct、末日未平市值 == daily.csv carry_abs、
      全期 sum(total_net_pnl) == sum(daily.direct + daily.carry)，精确报告可归属部分与任何余项。
    """
    dates = [r["date"] for r in daily_rows]
    date_to_idx = {d: t for t, d in enumerate(dates)}
    n_sz = len((work_root / "codes.txt").read_text().split())
    marks, retired_sets = read_projection_marks_and_retired(work_root, dates, n_sz)

    # Group orders (filled > 0) and cash events by date for target arm
    orders_by_day = defaultdict(list)
    for o in read(prefund_root / "daily.csv.orders.csv"):
        if o["arm"] == arm_name and int(float(o["capital"])) == CAP:
            if float(o["filled"]) > 0.0:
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

    open_lot = {}
    all_lots = []
    daily_lot_stats = []
    max_daily_direct_err = 0.0
    max_daily_carry_abs_err = 0.0
    remaining_name_mismatches = 0
    retired_open_lots = 0
    active_while_carrying_conflicts = 0

    for t, r in enumerate(daily_rows):
        d = r["date"]
        # Step 0: handle any retired stock before window 0 (exact sim.cpp line 354)
        for pid in list(open_lot.keys()):
            if pid in retired_sets[t]:
                lot = open_lot.pop(pid)
                lot.retired_writeoff_q = lot.rem_q
                lot.rem_q = 0.0
                lot.close_day = t
                lot.closed_by_retire = True
                retired_open_lots += 1

        # Step 1: window 0 exact 1-to-1 match between filled orders and cash.csv window=0
        ord_list = orders_by_day[d]
        w0_list = cash_w0_by_day[d]
        require(len(ord_list) == len(w0_list), f"w0 order/cash count mismatch on {d}")
        opened_today = []
        for o, e in zip(ord_list, w0_list, strict=True):
            kind = int(o["kind"])
            pid = int(o["id"])
            buy = 1 if kind >= 2 else 0
            require(int(e["panel_id"]) == pid and int(e["buy"]) == buy, f"w0 key mismatch on {d}")
            q = float(e["qty"])
            val = float(e["value"])
            fee = float(e["fee"])
            flow = (-val if buy else val) - fee
            require(abs(flow - float(o["flow"])) < 1e-6, f"w0 flow mismatch on {d}")

            if kind == 0:  # Repair sell of carried T0 lot
                lot = open_lot.get(pid)
                require(lot is not None and q <= lot.rem_q + 1e-6, f"repair without open lot on {d}")
                lot.carry_exit_q += q
                lot.carry_exit_value += val
                lot.carry_exit_fee += fee
                lot.carry_exit_flow += flow
                lot.rem_q = max(0.0, lot.rem_q - q)
                if lot.rem_q <= 1e-9:
                    lot.rem_q = 0.0
                    lot.close_day = t
                    del open_lot[pid]
            elif kind == 3:  # Active T0 opening buy
                if pid in open_lot:
                    active_while_carrying_conflicts += 1
                    raise ValueError(f"Stock {pid} opened new Active lot while carrying delta on {d}")
                lot = T0Lot(
                    lot_id=len(all_lots),
                    open_day=t,
                    open_date=d,
                    panel_id=pid,
                    head=int(o["head"]),
                    open_prev_nav=r["prev_nav"],
                    entry_q=q,
                    entry_value=val,
                    entry_fee=fee,
                    entry_flow=flow,
                    rem_q=q,
                )
                open_lot[pid] = lot
                all_lots.append(lot)
                opened_today.append(lot)

        # Step 2: windows 1 and 2 sells (all buy == 0, unambiguously closing open_lot[pid])
        for e in cash_w12_by_day[d]:
            require(int(e["buy"]) == 0, f"unexpected buy in w12 on {d}")
            pid = int(e["panel_id"])
            q = float(e["qty"])
            val = float(e["value"])
            fee = float(e["fee"])
            flow = val - fee
            lot = open_lot.get(pid)
            require(lot is not None and q <= lot.rem_q + 1e-6, f"w12 sell without open lot on {d}")
            if lot.open_day == t:
                lot.same_day_exit_q += q
                lot.same_day_exit_value += val
                lot.same_day_exit_fee += fee
                lot.same_day_exit_flow += flow
            else:
                lot.carry_exit_q += q
                lot.carry_exit_value += val
                lot.carry_exit_fee += fee
                lot.carry_exit_flow += flow
            lot.rem_q = max(0.0, lot.rem_q - q)
            if lot.rem_q <= 1e-9:
                lot.rem_q = 0.0
                lot.close_day = t
                del open_lot[pid]

        # Step 3: daily reconciliation against daily.csv direct, carry_abs, remaining_names
        sum_dir_today = sum(l.direct_pnl for l in opened_today)
        dir_err = abs(sum_dir_today - r["direct"])
        if dir_err > max_daily_direct_err:
            max_daily_direct_err = dir_err

        mtm_open = sum(l.rem_q * marks[t][l.panel_id] for l in open_lot.values())
        ca_err = abs(mtm_open - r["carry_abs"])
        if ca_err > max_daily_carry_abs_err:
            max_daily_carry_abs_err = ca_err
        if len(open_lot) != int(round(r["remaining_names"])):
            remaining_name_mismatches += 1

        daily_lot_stats.append(dict(
            date=d,
            head_open_fills=sum(1 for l in opened_today if l.head == 1),
            tail_open_fills=sum(1 for l in opened_today if l.head == 0),
            head_direct_yuan=sum(l.direct_pnl for l in opened_today if l.head == 1),
            tail_direct_yuan=sum(l.direct_pnl for l in opened_today if l.head == 0),
        ))

    # Step 4: end-of-sample (t=307) terminal mark-to-market for any still-unclosed lots
    terminal_unclosed_lots = 0
    for pid, lot in open_lot.items():
        lot.terminal_mtm_q = lot.rem_q
        lot.terminal_mtm_value = lot.rem_q * marks[-1][pid]
        lot.close_day = -1
        terminal_unclosed_lots += 1

    # Verify per-lot cash conservation and grand reconciliation to daily.csv direct + carry
    for l in all_lots:
        q_sum = l.same_day_exit_q + l.carry_exit_q + l.terminal_mtm_q + l.retired_writeoff_q
        require(abs(q_sum - l.entry_q) <= 1e-6 * max(1.0, l.entry_q), "lot share conservation")
        cf_pnl = l.entry_flow + l.same_day_exit_flow + l.carry_exit_flow + l.terminal_mtm_value
        require(abs(l.total_net_pnl - cf_pnl) < 1e-5, "lot pnl formula identity")

    # Fill daily total attributed lot PnL by open day (now that carry/terminal are known)
    by_open_day = defaultdict(list)
    for l in all_lots:
        by_open_day[l.open_day].append(l)
    for t, st in enumerate(daily_lot_stats):
        ls = by_open_day[t]
        st["head_lot_total_yuan"] = sum(l.total_net_pnl for l in ls if l.head == 1)
        st["tail_lot_total_yuan"] = sum(l.total_net_pnl for l in ls if l.head == 0)

    ledger_direct_total = sum(r["direct"] for r in daily_rows)
    ledger_carry_total = sum(r["carry"] for r in daily_rows)
    ledger_t0_total = ledger_direct_total + ledger_carry_total

    lots_direct_total = sum(l.direct_pnl for l in all_lots)
    lots_carry_realized = sum(l.carry_realized_pnl for l in all_lots)
    lots_terminal_mtm = sum(l.terminal_mtm_pnl for l in all_lots)
    lots_retired = sum(l.retired_pnl for l in all_lots)
    lots_carry_total = lots_carry_realized + lots_terminal_mtm + lots_retired
    lots_t0_total = lots_direct_total + lots_carry_total

    recon = dict(
        total_lots=len(all_lots),
        head_lots=sum(1 for l in all_lots if l.head == 1),
        tail_lots=sum(1 for l in all_lots if l.head == 0),
        carried_lots=sum(1 for l in all_lots if (l.carry_exit_q > 0 or l.terminal_mtm_q > 0 or l.retired_writeoff_q > 0)),
        terminal_unclosed_lots=terminal_unclosed_lots,
        retired_open_lots=retired_open_lots,
        active_while_carrying_conflicts=active_while_carrying_conflicts,
        max_daily_direct_err_yuan=max_daily_direct_err,
        max_daily_carry_abs_err_yuan=max_daily_carry_abs_err,
        remaining_name_mismatches=remaining_name_mismatches,
        ledger_direct_yuan=ledger_direct_total,
        lots_direct_yuan=lots_direct_total,
        direct_residual_yuan=ledger_direct_total - lots_direct_total,
        ledger_carry_yuan=ledger_carry_total,
        lots_carry_realized_yuan=lots_carry_realized,
        lots_terminal_mtm_yuan=lots_terminal_mtm,
        lots_retired_yuan=lots_retired,
        lots_carry_total_yuan=lots_carry_total,
        carry_residual_yuan=ledger_carry_total - lots_carry_total,
        ledger_t0_total_yuan=ledger_t0_total,
        lots_t0_total_yuan=lots_t0_total,
        unattributable_residual_yuan=ledger_t0_total - lots_t0_total,
        exact_attribution_verified=bool(
            abs(ledger_t0_total - lots_t0_total) < 1e-3
            and max_daily_direct_err < 1e-4
            and remaining_name_mismatches == 0
        ),
    )
    require(recon["exact_attribution_verified"], f"lot attribution failed reconciliation: {recon}")
    return all_lots, recon, daily_lot_stats


def summarize_stock_group(lots, *, total_portfolio_t0_yuan):
    """无证券标识的按股净损益广度、成交次数分档与集中度统计（严禁导出任何股票 ID）。"""
    by_stock = defaultdict(list)
    for l in lots:
        by_stock[l.panel_id].append(l)

    n_stocks = len(by_stock)
    if n_stocks == 0:
        return dict(n_stocks=0, n_fills=0, entry_yuan=0.0, net_pnl_yuan=0.0)

    stock_stats = []
    for pid, sl in by_stock.items():
        pnl = sum(l.total_net_pnl for l in sl)
        entry = sum(l.entry_value + l.entry_fee for l in sl)
        direct = sum(l.direct_pnl for l in sl)
        carry_r = sum(l.carry_realized_pnl for l in sl)
        term_m = sum(l.terminal_mtm_pnl for l in sl)
        bp_equiv = sum(l.total_net_pnl / l.open_prev_nav * 1e4 for l in sl) / 308.0
        stock_stats.append(dict(
            fills=len(sl),
            entry=entry,
            pnl=pnl,
            direct=direct,
            carry_r=carry_r,
            term_m=term_m,
            bp_equiv=bp_equiv,
        ))

    pnls_sorted = sorted((s["pnl"] for s in stock_stats), reverse=True)
    pnls_asc = list(reversed(pnls_sorted))
    total_pnl = sum(pnls_sorted)
    total_entry = sum(s["entry"] for s in stock_stats)
    total_fills = sum(s["fills"] for s in stock_stats)
    total_direct = sum(s["direct"] for s in stock_stats)
    total_carry_r = sum(s["carry_r"] for s in stock_stats)
    total_term_m = sum(s["term_m"] for s in stock_stats)
    total_bp_equiv = sum(s["bp_equiv"] for s in stock_stats)

    pos_cnt = sum(1 for x in pnls_sorted if x > 1e-9)
    neg_cnt = sum(1 for x in pnls_sorted if x < -1e-9)
    zero_cnt = n_stocks - pos_cnt - neg_cnt
    pos_sum = sum(x for x in pnls_sorted if x > 0.0)
    neg_sum = sum(x for x in pnls_sorted if x < 0.0)

    def _pct(arr_asc, q):
        idx = (len(arr_asc) - 1) * q
        lo = int(math.floor(idx))
        hi = min(len(arr_asc) - 1, lo + 1)
        return arr_asc[lo] * (1.0 - (idx - lo)) + arr_asc[hi] * (idx - lo)

    top1 = pnls_sorted[0]
    top10 = sum(pnls_sorted[:10])
    top20 = sum(pnls_sorted[:20])
    top50 = sum(pnls_sorted[:50])
    bot1 = pnls_asc[0]
    bot10 = sum(pnls_asc[:10])
    top10pct_n = max(1, math.ceil(0.10 * n_stocks))
    top10pct = sum(pnls_sorted[:top10pct_n])

    buckets = {}
    for bname, pred in FILL_BUCKETS:
        sub = [s for s in stock_stats if pred(s["fills"])]
        bn = len(sub)
        b_pnl = sum(s["pnl"] for s in sub)
        b_ent = sum(s["entry"] for s in sub)
        b_pos = sum(1 for s in sub if s["pnl"] > 1e-9)
        b_neg = sum(1 for s in sub if s["pnl"] < -1e-9)
        buckets[bname] = dict(
            n_stocks=bn,
            n_fills=sum(s["fills"] for s in sub),
            entry_yuan=b_ent,
            net_pnl_yuan=b_pnl,
            ret_on_entry_bp=(b_pnl / b_ent * 1e4) if b_ent > 0 else None,
            pos_stocks=b_pos,
            zero_stocks=bn - b_pos - b_neg,
            neg_stocks=b_neg,
            pos_rate=(b_pos / bn) if bn > 0 else None,
        )

    return dict(
        n_stocks=n_stocks,
        n_fills=total_fills,
        entry_yuan=total_entry,
        net_pnl_yuan=total_pnl,
        direct_pnl_yuan=total_direct,
        carry_realized_pnl_yuan=total_carry_r,
        terminal_mtm_pnl_yuan=total_term_m,
        ret_on_entry_bp=(total_pnl / total_entry * 1e4) if total_entry > 0 else None,
        daily_bp_equiv_308=total_bp_equiv,
        share_of_total_t0_pnl=(total_pnl / total_portfolio_t0_yuan) if abs(total_portfolio_t0_yuan) > 1e-9 else None,
        pos_stocks=pos_cnt,
        zero_stocks=zero_cnt,
        neg_stocks=neg_cnt,
        pos_rate=pos_cnt / n_stocks,
        gross_pos_pnl_yuan=pos_sum,
        gross_neg_pnl_yuan=neg_sum,
        per_stock_pnl_mean_yuan=total_pnl / n_stocks,
        per_stock_pnl_median_yuan=median(pnls_asc),
        per_stock_pnl_p10_yuan=_pct(pnls_asc, 0.10),
        per_stock_pnl_p25_yuan=_pct(pnls_asc, 0.25),
        per_stock_pnl_p75_yuan=_pct(pnls_asc, 0.75),
        per_stock_pnl_p90_yuan=_pct(pnls_asc, 0.90),
        concentration=dict(
            top1_pnl_yuan=top1,
            top1_share_of_net=(top1 / total_pnl) if abs(total_pnl) > 1e-9 else None,
            top1_share_of_gross_pos=(top1 / pos_sum) if pos_sum > 0 else None,
            top10_pnl_yuan=top10,
            top10_share_of_net=(top10 / total_pnl) if abs(total_pnl) > 1e-9 else None,
            top10_share_of_gross_pos=(top10 / pos_sum) if pos_sum > 0 else None,
            top20_pnl_yuan=top20,
            top20_share_of_net=(top20 / total_pnl) if abs(total_pnl) > 1e-9 else None,
            top50_pnl_yuan=top50,
            top50_share_of_net=(top50 / total_pnl) if abs(total_pnl) > 1e-9 else None,
            top10pct_n=top10pct_n,
            top10pct_pnl_yuan=top10pct,
            top10pct_share_of_gross_pos=(top10pct / pos_sum) if pos_sum > 0 else None,
            ex_top1_net_pnl_yuan=total_pnl - top1,
            ex_top10_net_pnl_yuan=total_pnl - top10,
            bot1_pnl_yuan=bot1,
            bot10_pnl_yuan=bot10,
        ),
        fill_frequency_buckets=buckets,
    )


def first154_to_second154_stability(lots, *, filter_fn=None, first154_eq2_filled=None):
    """前 154 日仅按已平历史（open_day < 154 且 0 <= close_day < 154）冻结分类，检验后 154 日再出现与组合贡献。

    - 跨 154 日边界仓位（open_day < 154 且 close_day >= 154 或期末未平）严格隔离单列，严禁进入前 154 分类；
    - 后 154 日（open_day >= 154）单列已平与期末未平，并单列未再现股票数。
    """
    use_lots = [l for l in lots if (filter_fn is None or filter_fn(l))]
    matured_h1 = [l for l in use_lots if l.open_day < 154 and 0 <= l.close_day < 154]
    cross_boundary = [l for l in use_lots if l.open_day < 154 and (l.close_day >= 154 or l.close_day == -1)]
    h2_lots = [l for l in use_lots if l.open_day >= 154]
    h2_closed = [l for l in h2_lots if l.close_day >= 154]
    h2_unclosed = [l for l in h2_lots if l.close_day == -1]

    require(len(matured_h1) + len(cross_boundary) + len(h2_lots) == len(use_lots), "h1/cross/h2 partition")

    h1_matured_pnl = defaultdict(float)
    h1_matured_fills = Counter()
    for l in matured_h1:
        h1_matured_pnl[l.panel_id] += l.total_net_pnl
        h1_matured_fills[l.panel_id] += 1

    cross_only_ids = {l.panel_id for l in cross_boundary} - set(h1_matured_pnl.keys())

    # Optional filter for "new tail stocks not in equal_2_c3 during first 154" (frozen strictly on first 154!)
    if first154_eq2_filled is not None:
        h1_matured_ids = {pid for pid in h1_matured_pnl if pid not in first154_eq2_filled}
        cross_only_ids = {pid for pid in cross_only_ids if pid not in first154_eq2_filled}
    else:
        h1_matured_ids = set(h1_matured_pnl.keys())

    h2_by_stock = defaultdict(list)
    for l in h2_lots:
        h2_by_stock[l.panel_id].append(l)

    classes = {
        "first154_matured_pos": {pid for pid in h1_matured_ids if h1_matured_pnl[pid] > 1e-9},
        "first154_matured_neg": {pid for pid in h1_matured_ids if h1_matured_pnl[pid] < -1e-9},
        "first154_matured_zero": {pid for pid in h1_matured_ids if abs(h1_matured_pnl[pid]) <= 1e-9},
        "first154_cross_boundary_only": cross_only_ids,
    }
    all_h1_classified = set().union(*classes.values())
    if first154_eq2_filled is not None:
        # Also track stocks that were in equal_2_c3 during first 154 separately so h2 total reconciles 100%!
        classes["first154_in_eq2_excluded_from_new"] = (set(h1_matured_pnl.keys()) | {l.panel_id for l in cross_boundary}) & first154_eq2_filled
        all_h1_classified = all_h1_classified | classes["first154_in_eq2_excluded_from_new"]

    classes["second154_new_not_in_first154"] = set(h2_by_stock.keys()) - all_h1_classified
    total_h2_pnl = sum(l.total_net_pnl for l in h2_lots)

    table = {}
    for cname, pid_set in classes.items():
        reapp = pid_set & set(h2_by_stock.keys())
        not_reapp = pid_set - reapp
        h2_sub_lots = [l for pid in reapp for l in h2_by_stock[pid]]
        h2_stock_pnls = [sum(l.total_net_pnl for l in h2_by_stock[pid]) for pid in reapp]
        h2_pos = sum(1 for x in h2_stock_pnls if x > 1e-9)
        h2_neg = sum(1 for x in h2_stock_pnls if x < -1e-9)
        h2_pnl_sum = sum(h2_stock_pnls)
        h2_entry_sum = sum(l.entry_value + l.entry_fee for l in h2_sub_lots)
        h2_term_sum = sum(l.terminal_mtm_pnl for l in h2_sub_lots)
        table[cname] = dict(
            first154_stocks=len(pid_set) if cname != "second154_new_not_in_first154" else 0,
            reappeared_in_second154=len(reapp),
            not_reappeared_in_second154=len(not_reapp) if cname != "second154_new_not_in_first154" else 0,
            reappear_rate=(len(reapp) / len(pid_set)) if (len(pid_set) > 0 and cname != "second154_new_not_in_first154") else None,
            second154_fills=len(h2_sub_lots),
            second154_entry_yuan=h2_entry_sum,
            second154_net_pnl_yuan=h2_pnl_sum,
            second154_closed_pnl_yuan=h2_pnl_sum - h2_term_sum,
            second154_terminal_mtm_pnl_yuan=h2_term_sum,
            second154_ret_on_entry_bp=(h2_pnl_sum / h2_entry_sum * 1e4) if h2_entry_sum > 0 else None,
            second154_pos_stocks=h2_pos,
            second154_zero_stocks=len(reapp) - h2_pos - h2_neg,
            second154_neg_stocks=h2_neg,
            second154_pos_rate=(h2_pos / len(reapp)) if len(reapp) > 0 else None,
            second154_share_of_h2_pnl=(h2_pnl_sum / total_h2_pnl) if abs(total_h2_pnl) > 1e-9 else None,
        )

    # Verify conservation of second_154 stocks & PnL across all classes
    require(sum(v["reappeared_in_second154"] for v in table.values()) == len(h2_by_stock), "h2 stock conservation")
    require(abs(sum(v["second154_net_pnl_yuan"] for v in table.values()) - total_h2_pnl) < 1e-5, "h2 pnl conservation")

    return dict(
        descriptive_only_no_stock_significance_claim=True,
        matured_first154_lots=len(matured_h1),
        matured_first154_pnl_yuan=sum(l.total_net_pnl for l in matured_h1),
        cross_boundary_lots=len(cross_boundary),
        cross_boundary_pnl_yuan=sum(l.total_net_pnl for l in cross_boundary),
        second154_total_lots=len(h2_lots),
        second154_closed_lots=len(h2_closed),
        second154_terminal_unclosed_lots=len(h2_unclosed),
        second154_total_pnl_yuan=total_h2_pnl,
        classes=table,
    )


def analyze_p3_stock_breadth(all_lots, recon, prefund_plans, dates):
    """在 priority2_5_c3 上完成全部广度分组、Venn 守恒与前后 154 日描述性稳定度复验。"""
    total_t0_yuan = recon["lots_t0_total_yuan"]

    # Reference set: stocks filled in equal_2_c3 across 308d (and strictly on first 154d for H1/H2)
    eq2_c3_filled_308 = set()
    eq2_c3_filled_h1 = set()
    for t, d in enumerate(dates):
        for pid, v in prefund_plans["equal_2_c3"][d].items():
            if v[2] > 0.0:  # filled > 0
                eq2_c3_filled_308.add(pid)
                if t < 154:
                    eq2_c3_filled_h1.add(pid)

    p3_head_ids = {l.panel_id for l in all_lots if l.head == 1}
    p3_tail_ids = {l.panel_id for l in all_lots if l.head == 0}
    p3_all_ids = p3_head_ids | p3_tail_ids

    # Disjoint Venn partition vs equal_2_c3 (sums strictly to len(p3_all_ids)!)
    tail_only_new_vs_eq2 = (p3_tail_ids - p3_head_ids) - eq2_c3_filled_308
    head_drift_new_vs_eq2 = p3_head_ids - eq2_c3_filled_308  # stocks filled in p3 head but not eq2_c3
    overlap_with_eq2 = p3_all_ids & eq2_c3_filled_308
    eq2_only_lost_in_p3 = eq2_c3_filled_308 - p3_all_ids

    require(
        len(tail_only_new_vs_eq2) + len(head_drift_new_vs_eq2) + len(overlap_with_eq2) == len(p3_all_ids),
        "Venn vs eq2_c3 conservation",
    )
    # Disjoint internal head/tail partition inside priority2_5_c3 (sums strictly to len(p3_all_ids)!)
    p3_head_only_ids = p3_head_ids - p3_tail_ids
    p3_tail_only_ids = p3_tail_ids - p3_head_ids
    p3_both_ids = p3_head_ids & p3_tail_ids
    require(
        len(p3_head_only_ids) + len(p3_tail_only_ids) + len(p3_both_ids) == len(p3_all_ids),
        "internal head/tail partition conservation",
    )

    # Disjoint sub-partition of overlap_with_eq2
    ov_head_only = overlap_with_eq2 & p3_head_only_ids
    ov_both = overlap_with_eq2 & p3_both_ids
    ov_tail_only = overlap_with_eq2 & p3_tail_only_ids
    require(len(ov_head_only) + len(ov_both) + len(ov_tail_only) == len(overlap_with_eq2), "overlap split")

    venn_conservation = dict(
        p3_all_distinct=len(p3_all_ids),
        eq2_c3_all_distinct=len(eq2_c3_filled_308),
        p3_head_distinct=len(p3_head_ids),
        p3_tail_distinct=len(p3_tail_ids),
        vs_eq2_disjoint=dict(
            tail_only_new_not_in_eq2=len(tail_only_new_vs_eq2),
            head_drift_new_not_in_eq2=len(head_drift_new_vs_eq2),
            overlap_with_eq2=len(overlap_with_eq2),
            overlap_in_p3_head_only=len(ov_head_only),
            overlap_in_p3_both_head_and_tail=len(ov_both),
            overlap_in_p3_tail_only=len(ov_tail_only),
            sum_check=len(tail_only_new_vs_eq2) + len(head_drift_new_vs_eq2) + len(overlap_with_eq2),
            eq2_only_not_filled_in_p3=len(eq2_only_lost_in_p3),
        ),
        internal_disjoint=dict(
            p3_head_only=len(p3_head_only_ids),
            p3_tail_only=len(p3_tail_only_ids),
            p3_both_head_and_tail=len(p3_both_ids),
            sum_check=len(p3_head_only_ids) + len(p3_tail_only_ids) + len(p3_both_ids),
        ),
    )

    groups = dict(
        all_filled=summarize_stock_group(all_lots, total_portfolio_t0_yuan=total_t0_yuan),
        head_sleeve_lots=summarize_stock_group([l for l in all_lots if l.head == 1], total_portfolio_t0_yuan=total_t0_yuan),
        tail_sleeve_lots=summarize_stock_group([l for l in all_lots if l.head == 0], total_portfolio_t0_yuan=total_t0_yuan),
        tail_only_new_vs_eq2=summarize_stock_group(
            [l for l in all_lots if l.panel_id in tail_only_new_vs_eq2], total_portfolio_t0_yuan=total_t0_yuan
        ),
        head_drift_new_vs_eq2=summarize_stock_group(
            [l for l in all_lots if l.panel_id in head_drift_new_vs_eq2], total_portfolio_t0_yuan=total_t0_yuan
        ),
        overlap_with_eq2_all_lots=summarize_stock_group(
            [l for l in all_lots if l.panel_id in overlap_with_eq2], total_portfolio_t0_yuan=total_t0_yuan
        ),
        overlap_with_eq2_head_lots=summarize_stock_group(
            [l for l in all_lots if l.panel_id in overlap_with_eq2 and l.head == 1], total_portfolio_t0_yuan=total_t0_yuan
        ),
        overlap_with_eq2_tail_lots=summarize_stock_group(
            [l for l in all_lots if l.panel_id in overlap_with_eq2 and l.head == 0], total_portfolio_t0_yuan=total_t0_yuan
        ),
    )

    # Verify exact PnL conservation across disjoint stock groups (tail_only_new + head_drift_new + overlap == all_filled)
    pnl_vs_eq2_sum = (
        groups["tail_only_new_vs_eq2"]["net_pnl_yuan"]
        + groups["head_drift_new_vs_eq2"]["net_pnl_yuan"]
        + groups["overlap_with_eq2_all_lots"]["net_pnl_yuan"]
    )
    require(abs(pnl_vs_eq2_sum - groups["all_filled"]["net_pnl_yuan"]) < 1e-4, "disjoint stock PnL conservation")
    pnl_sleeve_sum = groups["head_sleeve_lots"]["net_pnl_yuan"] + groups["tail_sleeve_lots"]["net_pnl_yuan"]
    require(abs(pnl_sleeve_sum - groups["all_filled"]["net_pnl_yuan"]) < 1e-4, "head+tail sleeve PnL conservation")

    # Cross-period stability: strictly frozen first-154 matured classification -> second-154 evaluation
    stability = dict(
        all_lots=first154_to_second154_stability(all_lots),
        head_sleeve_lots=first154_to_second154_stability(all_lots, filter_fn=lambda l: l.head == 1),
        tail_sleeve_lots=first154_to_second154_stability(all_lots, filter_fn=lambda l: l.head == 0),
        tail_sleeve_new_vs_first154_eq2=first154_to_second154_stability(
            all_lots, filter_fn=lambda l: l.head == 0, first154_eq2_filled=eq2_c3_filled_h1
        ),
    )

    return dict(
        reconciliation=recon,
        venn_conservation=venn_conservation,
        groups=groups,
        first154_to_second154_stability=stability,
    )


def write_profitbreadth_daily_csv(out_path, accounts, daily_lot_stats):
    """写出 308 日无证券维度逐日配对 CSV（6 账户分量 + 9 项三户桥接配对 + p3 逐日头尾开仓归属）。"""
    short = {
        "priority2_5_c2": "p2",
        "equal_2_c2":     "e2",
        "base_only_c2":   "b2",
        "priority2_5_c3": "p3",
        "equal_2_c3":     "e3",
        "base_only_c3":   "b3",
    }
    comp_names = ("ex_bp", "net_bp", "t0_bp", "direct_bp", "carry_bp", "cash_bp", "base_bp", "im_beta_bp", "basis_bp")
    fieldnames = [
        "date", "month", "day_idx",
        "in_first_154", "in_second_154", "in_dev_ex20_ex924", "in_eval_248", "in_other_188", "in_old_last60",
        "index2000_bp",
    ]
    for arm in SIX_ARM_NAMES:
        t = short[arm]
        for col in ("prev_nav", *comp_names, "head_fills", "tail_fills"):
            fieldnames.append(f"{t}_{col}")
    for cname in ("c3_tail_exp", "c2_tail_exp", "c3_head", "c2_head", "c3_on_minus_off", "c2_on_minus_off",
                  "tail_exp_did", "head_did", "total_did"):
        for col in comp_names:
            fieldnames.append(f"{cname}_{col}")
    fieldnames.extend([
        "p3_lot_head_open_fills", "p3_lot_tail_open_fills",
        "p3_lot_head_direct_yuan", "p3_lot_tail_direct_yuan",
        "p3_lot_head_total_by_open_day_yuan", "p3_lot_tail_total_by_open_day_yuan",
    ])

    part = out_path.with_suffix(".tmp")
    with part.open("wt", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for t in range(308):
            ref = accounts["priority2_5_c3"][t]
            d = ref["date"]
            row = dict(
                date=d,
                month=d[:7],
                day_idx=t,
                in_first_154=int(t < 154),
                in_second_154=int(t >= 154),
                in_dev_ex20_ex924=int(t >= 20 and not (EX924_FIRST <= d <= EX924_LAST)),
                in_eval_248=int(t >= 60),
                in_other_188=int(60 <= t < 248),
                in_old_last60=int(t >= 248),
                index2000_bp=repr(float(ref["index2000"] * 1e4)),
            )
            vals = {}
            for arm in SIX_ARM_NAMES:
                r = accounts[arm][t]
                tag = short[arm]
                v = dict(
                    prev_nav=r["prev_nav"],
                    ex_bp=r["ex"] * 1e4,
                    net_bp=r["net"] * 1e4,
                    t0_bp=r["t0_bp"],
                    direct_bp=r["direct_bp"],
                    carry_bp=r["carry_bp"],
                    cash_bp=r["cash_bp"],
                    base_bp=r["base_bp"],
                    im_beta_bp=r["im_beta_bp"],
                    basis_bp=r["basis_bp"],
                    head_fills=int(r["head_fills"]),
                    tail_fills=int(r["tail_fills"]),
                )
                vals[tag] = v
                for col, x in v.items():
                    row[f"{tag}_{col}"] = repr(float(x)) if isinstance(x, float) else x

            for col in comp_names:
                c3_tail = vals["p3"][col] - vals["e3"][col]
                c2_tail = vals["p2"][col] - vals["e2"][col]
                c3_head = vals["e3"][col] - vals["b3"][col]
                c2_head = vals["e2"][col] - vals["b2"][col]
                c3_on_off = vals["p3"][col] - vals["b3"][col]
                c2_on_off = vals["p2"][col] - vals["b2"][col]
                tail_did = c3_tail - c2_tail
                head_did = c3_head - c2_head
                tot_did = c3_on_off - c2_on_off
                require(abs((c3_head + c3_tail) - c3_on_off) < 1e-11, "csv c3 bridge")
                require(abs((c2_head + c2_tail) - c2_on_off) < 1e-11, "csv c2 bridge")
                require(abs((head_did + tail_did) - tot_did) < 1e-11, "csv did bridge")
                row[f"c3_tail_exp_{col}"] = repr(float(c3_tail))
                row[f"c2_tail_exp_{col}"] = repr(float(c2_tail))
                row[f"c3_head_{col}"] = repr(float(c3_head))
                row[f"c2_head_{col}"] = repr(float(c2_head))
                row[f"c3_on_minus_off_{col}"] = repr(float(c3_on_off))
                row[f"c2_on_minus_off_{col}"] = repr(float(c2_on_off))
                row[f"tail_exp_did_{col}"] = repr(float(tail_did))
                row[f"head_did_{col}"] = repr(float(head_did))
                row[f"total_did_{col}"] = repr(float(tot_did))

            ls = daily_lot_stats[t]
            row["p3_lot_head_open_fills"] = ls["head_open_fills"]
            row["p3_lot_tail_open_fills"] = ls["tail_open_fills"]
            row["p3_lot_head_direct_yuan"] = repr(float(ls["head_direct_yuan"]))
            row["p3_lot_tail_direct_yuan"] = repr(float(ls["tail_direct_yuan"]))
            row["p3_lot_head_total_by_open_day_yuan"] = repr(float(ls["head_lot_total_yuan"]))
            row["p3_lot_tail_total_by_open_day_yuan"] = repr(float(ls["tail_lot_total_yuan"]))
            w.writerow(row)
    part.replace(out_path)
    return sha(out_path)


def run_profitbreadth(prefund_root, cashbridge_root, work_root, out_json, out_csv):
    accounts, dates, prefund_shas, cb_shas, parity = load_six_accounts(prefund_root, cashbridge_root)
    three_arm_bridge = compute_three_arm_bridge(accounts)
    head_drift, prefund_plans = compute_head_drift(prefund_root, accounts)

    all_lots, recon, daily_lot_stats = reconstruct_exact_t0_lots(
        prefund_root, work_root, "priority2_5_c3", accounts["priority2_5_c3"]
    )
    stock_breadth = analyze_p3_stock_breadth(all_lots, recon, prefund_plans, dates)

    # Also build equal_2_c3 stock breadth for transparent side-by-side comparison
    eq2_lots, eq2_recon, _ = reconstruct_exact_t0_lots(
        prefund_root, work_root, "equal_2_c3", accounts["equal_2_c3"]
    )
    eq2_breadth = summarize_stock_group(eq2_lots, total_portfolio_t0_yuan=eq2_recon["lots_t0_total_yuan"])

    csv_sha = write_profitbreadth_daily_csv(out_csv, accounts, daily_lot_stats)

    report = dict(
        schema="profitbreadth-v9-report",
        sessions=308,
        initial_capital_yuan=CAP,
        return_denominator="daily_opening_nav (prev_nav); daily_bp = (value / prev_nav) * 1e4; annual_pct = daily_bp * 242 / 100",
        benchmark="index2000 (external CSI2000 equal-weight daily return)",
        descriptive_breadth_only=True,
        individual_stock_significance_claimed=False,
        verification=dict(
            prefund_full_shas_verified=prefund_shas,
            cashbridge_full_shas=cb_shas,
            prefund_vs_cashbridge_exact_parity=parity,
            p3_lot_reconciliation=recon,
            eq2_c3_lot_reconciliation=eq2_recon,
        ),
        part_1_three_arm_bridge=three_arm_bridge,
        part_1_head_drift_priority2_vs_equal2=head_drift,
        part_2_p3_stock_breadth=stock_breadth,
        part_2_eq2_c3_stock_breadth_reference=eq2_breadth,
        profitbreadth_daily_csv=out_csv.name,
        profitbreadth_daily_csv_sha256=csv_sha,
    )
    part = out_json.with_suffix(".tmp")
    part.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    part.replace(out_json)
    print(json.dumps({
        "exact_attribution_verified": recon["exact_attribution_verified"],
        "unattributable_residual_yuan": recon["unattributable_residual_yuan"],
        "p3_total_lots": recon["total_lots"],
        "p3_distinct": stock_breadth["venn_conservation"]["p3_all_distinct"],
        "tail_only_new_vs_eq2": stock_breadth["venn_conservation"]["vs_eq2_disjoint"]["tail_only_new_not_in_eq2"],
        "c3_tail_exp_308_ex_bp": round(three_arm_bridge["dev_308"]["c3_tail_exp"]["ex"], 4),
        "c2_tail_exp_308_ex_bp": round(three_arm_bridge["dev_308"]["c2_tail_exp"]["ex"], 4),
        "tail_exp_did_308_ex_bp": round(three_arm_bridge["dev_308"]["tail_exp_did"]["ex"], 4),
        "csv_sha256": csv_sha,
    }))
    return report


if __name__ == "__main__":
    run_profitbreadth(
        Path(sys.argv[1]),
        Path(sys.argv[2]),
        Path(sys.argv[3]),
        Path(sys.argv[4]),
        Path(sys.argv[5]),
    )
