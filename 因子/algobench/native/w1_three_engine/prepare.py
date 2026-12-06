"""Bounded Arrow adapter: reuse T5 and the signed N1 IM/T7 readers.

The native W1 program owns rankings, position sizing and trade simulation.
No network or database access. The scratch N1 reader is exported from the
signed local branch commit before invoking this adapter.
"""
from pathlib import Path
import json
import struct
import sys
from hashlib import file_digest

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

if len(sys.argv) not in (3,4):
    raise ValueError("W1 prepare expects work runtime [2025-09-30]")
work, root = map(Path, sys.argv[1:3])
sys.path.insert(0, str(work))
import n1_prepare
from n1_prepare import COMPONENT_SHA, im_data, impact_data, pin, require, signed

max_date = sys.argv[3] if len(sys.argv) == 4 else None
if max_date is not None:
    require(max_date == "2025-09-30", "Dev cutoff is mandatory")
    # A historical signed cross-period container may be opened only at this
    # boundary. Arrow filters before materializing rows in the consumer.
    def signed(path, expected, columns, *, first="2024-07-01", last=max_date):
        pin(path, expected)
        result = pq.read_table(path, columns=columns,
                               filters=[("date", ">=", first), ("date", "<=", min(last, max_date))],
                               use_threads=False).to_pandas()
        require("date" in result and result.date.between(first, max_date).all(), path)
        return result
    n1_prepare.signed = signed  # keep the original pinned IM settlement calculation

def load(path):
    return json.loads(path.read_bytes())

def digest(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()

def dump(path, v):
    path.write_text(json.dumps(v, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")

calendar = (work / "calendar.txt").read_text().split()
codes = (work / "codes.txt").read_text().split()
if max_date:
    require(len(calendar) == 308 and calendar[-1] == max_date and calendar == sorted(set(calendar)), "Dev date fence")
else:
    require(len(calendar) == 566 and calendar[307] == "2025-09-30" and
            calendar[483] == "2026-06-30" and calendar[-1] == "2026-10-30", "date fence")
core = root / "master-plan-ops/n04-arena-phase1"
cp = core / "inputs/component_manifest.json"
pin(cp, COMPONENT_SHA)
component = load(cp)
ref = component["artifacts"]["days"]
sz = signed(core / "inputs" / ref["path"], ref["sha256"],
            ["date", "code", "adv_20d_yuan", "liquidity_rank", "risk_date"])
prior = dict(zip(component["trading_calendar"][1:], component["trading_calendar"]))
require(sz.risk_date.eq(sz.date.map(prior)).all(), "SZ ADV lag identity")
sz = sz.set_index(["date", "code"], verify_integrity=True).sort_index()
im = im_data(core, component, calendar)
if max_date:
    # The prior W5 input receipt retains *only* the nine-Dev impact fit.
    receipt_path = root / "active/w5-three-engine-confluence-20261205/w1-inputs.json"
    receipt_manifest = load(receipt_path.parent / "manifest.json")
    recs = receipt_manifest["artifacts"]
    rec = recs[receipt_path.name] if isinstance(recs, dict) else next(x for x in recs if x.get("path", x.get("name")) == receipt_path.name)
    pin(receipt_path, rec["sha256"] if isinstance(rec, dict) else rec)
    receipt = load(receipt_path)
    impact = receipt["impact"]
    require([(x["slot"], x["liquidity"], x["buy"]) for x in impact] ==
            [(s,g,b) for s in (0,6,9) for g in (1,2,3) for b in (0,1)], "impact ordering")
    packed = [v for row in impact for v in row["values"]]
    require(len(packed) == 126 and np.isfinite(packed).all(), "impact data")
    (work / "impact.bin").write_bytes(struct.pack("<" + "d" * len(packed), *packed))
else:
    impact = impact_data(root, work)  # signed reducer fits only dev_oof

# N7/N3 signed, bounded projection; retain actual exchange board code map.
p = root / "active/n3-sse-audit-and-rqdata-probe-20261205/sse_projection"
rec = load(p / "projection_receipt.json")
s = signed(p / "stocks.parquet", rec["outputs"]["stocks.parquet"]["sha256"], None)
w = signed(p / "windows.parquet", rec["outputs"]["windows.parquet"]["sha256"], None)
require(s.exchange.eq("XSHG").all() and w.exchange.eq("XSHG").all(), "SSE exchange")
mapping = pd.read_csv(p / "code_contract.csv", dtype=str)
require(mapping.exchange.eq("XSHG").all() and mapping.projection_code.is_unique and
        mapping.t5_synthetic_code.is_unique, "SSE mapping")
require(mapping.loc[mapping.board.eq("sse_star"), "t5_synthetic_code"].str.startswith(("688", "689")).all(),
        "STAR mapping")
mapping = mapping.set_index("projection_code")
sc = sorted(mapping.t5_synthetic_code)
require(not set(codes) & set(sc) and len(sc) == 1026, "SSE codes")
(work / "joint-codes.txt").write_text("\n".join(codes + sc) + "\n", encoding="ascii")
for f in (s, w):
    f["code"] = f.code.map(mapping.t5_synthetic_code)
    require(f.code.notna().all() and sorted(f.date.unique()) == calendar, "SSE date/key")
s = s.set_index(["date", "code"], verify_integrity=True).sort_index()
w = w.set_index(["date", "window", "code"], verify_integrity=True).sort_index()
count = {}
index_close = load(root / "active/n1-clean-arch-arena-20261205/im_basis.json")["close"]
if max_date:
    index_close = {d: v for d, v in index_close.items() if d <= max_date}
require(sorted(index_close) == ["2024-06-28"] + calendar, "signed CSI1000 closes")
# The extra entry-leg penalty uses fixed Dev-only signed ask drift. T7 has
# no corresponding delayed Bottom buy-back / SSE observations.
if max_date:
    delay = receipt["delay"]
else:
    t7 = load(root / "active/t7-24day-l5-latency-calib-20261204/metrics.json")["tables"]
    x = pd.DataFrame(t7["execution"]["rows"], columns=t7["execution"]["columns"])
    x = x.loc[(x.period == "dev_oof") & (x.clock == 0) & (x.model == "g2") &
              (x.amount == 50000) & (x.exit_slot.isin([11, 12]))]
    delay = {}
    for horizon, slot in (("morning", 11), ("close", 12)):
        for bp in (100, 500):
            for seconds, lag in ((5, 5), (15, 15)):
                part = x.loc[(x.exit_slot == slot) & (x.top_bp == bp) & (x.lag == lag)]
                require(len(part) == 1 and part.ask_drift_bp_n.iloc[0] > 0, (horizon, bp, seconds))
                delay[f"{horizon}_{bp}_{seconds}"] = float(part.ask_drift_bp_mean.iloc[0])

def f64(a):
    return np.asarray(a, dtype="<f8").tobytes()

with (work / "w1-extra.bin").open("wb") as out:
    out.write(struct.pack("<III", len(calendar), len(codes), len(sc)))
    prev = "2024-06-28"
    for day in calendar:
        out.write(struct.pack("<10s4d", day.encode("ascii"), *im[day],
                              index_close[day] / index_close[prev] - 1))
        prev = day
        st = s.loc[day].reindex(sc)
        require(st.pit_member.notna().all(), day)
        sr = sz.loc[day].reindex(codes)
        out.write(f64(sr[["adv_20d_yuan", "liquidity_rank"]]))
        adv = st.adv_turnover_median_lagged
        out.write(f64(np.column_stack((adv, adv.rank(pct=True)))))
        rows = np.full((len(sc), 52), np.nan)
        fields = ("share_factor","close_mark_economic","reference_price","open_mark_economic",
                  "limit_up","limit_down","daily_traded","retired","executable_reference","pit_member",
                  "high_liquidity_index_local","high_liquidity_market_local")
        rows[:, :12] = st[list(fields)].to_numpy(dtype=float)
        rows[:, 13] = st.size_log_lagged
        rows[:, 16] = st.sseplus_morning
        rows[:, 17] = st.sseplus_close
        support = np.full((len(sc), 12), np.nan)
        aligned = np.full((len(sc), 4), np.nan)
        lag = np.full((len(sc), 4), np.nan)
        direction = np.zeros((len(sc), 3, 2), dtype=np.uint8)
        for j, h in enumerate(("entry", "morning", "close")):
            wh = w.loc[(day, h)].reindex(sc)
            require(wh.window_seconds.eq(60 if j == 0 else 1800).all(), (day, h))
            bid, ask = wh.bid_execution_price.to_numpy(), wh.ask_execution_price.to_numpy()
            # Mid is solely T5 support sentinel. NEVER used to measure gross alpha.
            sentinel = np.where(wh.mid_present, np.where(np.isfinite(bid), bid, ask), np.nan)
            k = 18 + j*8
            rows[:, k:k+8] = np.column_stack((bid, ask, sentinel, wh.no_bid_seconds, wh.no_ask_seconds,
                                              wh.uncovered_seconds, wh.crossed_count, wh.missing_quote))
            support[:, 3+j*3:6+j*3] = np.column_stack((wh.both_missing_seconds,
                wh.bid_qty_positive, wh.ask_qty_positive))
            direction[:, j, :] = np.column_stack((wh.bid_state.eq("usable"), wh.ask_state.eq("usable")))
            count[h] = (np.array(count.get(h, [0, 0])) + direction[:, j, :].sum(axis=0)).tolist()
            a, lo, hi = (wh[k].to_numpy() for k in ("realized_window_amount", "window_price_low",
                                                     "window_price_high"))
            rows[:, 42+j] = a
            rows[:, 46+j*2:48+j*2] = np.column_stack((lo, hi))
            lag[:, j] = wh.prev_20_sessions_same_window_amount_median
            if j == 0:
                support[:, :3] = np.column_stack((a, lo, hi))
                lag[:, 3] = lag[:, 0]
            else:
                aligned[:, (j-1)*2:j*2] = np.column_stack((a, hi))
        for a in (rows, support, aligned, lag):
            out.write(f64(a))
        out.write(direction.tobytes())
dump(work / "w1-inputs.json", dict(sz_adv=ref["sha256"], sse=rec["outputs"],
     sse_code_mapping_sha256=digest(p/"code_contract.csv"), sse_directional_usable=count,
     csi1000_source_sha256=digest(root/"active/n1-clean-arch-arena-20261205/im_basis.json"),
     impact=impact, delay=delay, calendar=calendar, sz_codes=len(codes), sh_codes=len(sc)))
