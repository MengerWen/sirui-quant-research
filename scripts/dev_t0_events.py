"""Common-budget intraday event diagnostics on frozen development bars."""
import argparse
import hashlib
import sys
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.dev_factor_clock import CLOCK, check, clock_grid, minute_inputs, minute_matrix, panel
import numpy as np
import pandas as pd
import psutil
from scipy.stats import rankdata


class History:
    def __init__(self, shape):
        self.data = np.full((20, *shape), np.nan)
        self.total = np.zeros(shape)
        self.count = np.zeros(shape, dtype=int)
        self.i = 0

    def update(self, x):
        cell = self.data[self.i]
        self.total -= np.where(np.isfinite(cell), cell, 0.)
        self.count -= np.isfinite(cell)
        cell[:] = np.where(np.isfinite(x) & (x >= 0), x, np.nan)
        self.total += np.where(np.isfinite(cell), cell, 0.)
        self.count += np.isfinite(cell)
        self.i = (self.i+1) % 20

    def mean(self):
        return np.divide(self.total, self.count, out=np.full_like(self.total, np.nan),
                         where=self.count >= 10)


def event_score(turn, avg, last, op, floor):
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = turn/np.where(avg > 0, avg, np.nan)
        center = np.nanmedian(ratio, axis=1, keepdims=True)
        rel = ratio/np.where(center > 0, center, np.nan)
        drop = 1-last/op
    valid = ((rel >= 2) & np.isfinite(rel) & (drop >= .01) & (last > floor)
             & (floor > 0) & (op > 0))
    return np.where(valid, rel*drop, 0.)


def triggers(scores, mask, budget):
    # First eligible crossing per stock. Later observations cannot affect priority.
    t, j = np.where((scores > 0) & mask[:, None])
    _, idx = np.unique(j, return_index=True)
    t, j = t[idx], j[idx]
    order = np.lexsort((j, -scores[t, j], t))[:budget]
    return t[order], j[order]


def returns(px, entry, j, upper, lower, *, exit_index=None):
    a, b = px[entry, j], px[entry+15 if exit_index is None else exit_index, j]
    opened = (a < upper[j]) & (upper[j] > lower[j]) & (lower[j] > 0) & (a > 0)
    closed = opened & (b > lower[j])
    gross = np.where(closed, 1e4*(b/a-1), 0.)
    mark = np.where(opened & ~closed, 1e4*(lower[j]/a-1), 0.)
    net = np.where(opened, gross+mark-6.8-100/a, 0.)
    check(np.isfinite(net).all(), "valuation")
    return opened, closed, gross, net


def reserved(scores, minutes, budget):
    morning, first = triggers(scores, minutes < 780, budget//2)
    later = scores.copy()
    later[:, first] = 0
    afternoon, second = triggers(later, minutes >= 780, budget-budget//2)
    return np.r_[morning, afternoon], np.r_[first, second]


def same_exit(day, ids, picks, px, high, low, budget):
    digest = hashlib.sha256("".join(f"{ids[i]}\n" for i in picks).encode("ascii")).hexdigest()
    sell = int(CLOCK.searchsorted(590))
    for minute in (572, 573, 575, 576):
        buy = int(CLOCK.searchsorted(minute))
        check(CLOCK[buy] == minute and CLOCK[sell] == 590, "fixed exit clock")
        opened, closed, gross, net = returns(px, buy, picks, high, low, exit_index=sell)
        yield dict(date=day, buy_minute=minute, sell_minute=590, order_sha256=digest,
                   budget=budget, intents=len(picks), bought=opened.sum(),
                   unclosed=(opened & ~closed).sum(), gross_closed_bp=gross.sum()/budget,
                   net_bp=net.sum()/budget)


def run(out, pilot=False, full_dev=False):
    start = perf_counter()
    ref = panel("reference_panel_dev308", ["member", "limit_down", "limit_up",
                "g2_morning_oof_score", "minute_rows"])
    days, ids = ref.index.levels
    inputs, receipt = minute_inputs(days)
    cut = 0 if full_dev else np.searchsorted(days, "2024-10-01")
    t, known, entry, ends = clock_grid()
    ok = (ends[1] >= 0) & (entry+16 < 237)
    t, known, entry = t[ok], known[ok], entry[ok]
    masks = {"single": t == 575, "grid": ((t >= 575) & ((t-575) % 15 == 0)) | (t == 780),
             "event": np.ones(len(t), bool), "first": t == 572}
    hist = History((240, len(ids)))
    budget = 50
    rows = []
    clock_rows = []
    for k in range(max(0, cut-20), max(10, cut)+3 if pilot else len(days)):
        day = days[k]
        cur = ref.loc[day]
        codes, op, close, amount = minute_matrix(day, inputs[day], with_amount=True)
        check(set(codes) == set(cur.index[cur.minute_rows.eq(240)]), "universe")
        pos = ids.get_indexer(codes)
        check((pos >= 0).all(), "keys")
        turnover = np.full((240, len(ids)), np.nan)
        turnover[:, pos] = np.cumsum(np.where(amount >= 0, amount, np.nan), axis=0)
        if k >= cut:
            q = cur.reindex(ids)
            def array(key):
                return q[key].to_numpy(float, na_value=np.nan)
            member = (ref.loc[days[k-1]].member.reindex(ids).eq(True).fillna(False).to_numpy(bool)
                      if k else np.zeros(len(ids), dtype=bool))
            baseline = array("g2_morning_oof_score")
            heads = rankdata(-baseline, method="min", nan_policy="omit") <= np.ceil(
                .05*np.isfinite(baseline).sum())
            low, high = array("limit_down"), array("limit_up")
            px = np.full_like(turnover, np.nan)
            px[:, pos] = close
            opening = np.full(len(ids), np.nan)
            opening[pos] = op
            score = (event_score(turnover[known], hist.mean()[known], px[known], opening, low)
                     if k >= 10 else np.zeros((len(known), len(ids))))
            fixed = np.zeros(len(ids), bool)
            fixed[triggers(score, masks["single"], budget)[1]] = True
            picks = {arm: triggers(score, mask, budget) for arm, mask in masks.items()}
            if full_dev:
                clock_rows.extend(same_exit(day, ids, picks["first"][1], px, high, low, budget))
            picks["reserved"] = reserved(score, t, budget)
            slots, symbols = picks["event"]
            picks["wait"] = np.maximum(slots, np.flatnonzero(t == 575)[0]), symbols
            for arm, (slots, j) in picks.items():
                check(len(j) == len(set(j)) <= budget, "budget")
                for delay in (0, 1):
                    opened, closed, gross, net = returns(px, entry[slots]+delay, j, high, low)
                    added = ~fixed[j]
                    rows.append(dict(date=day, arm=arm, delay=delay, budget=budget,
                        intents=len(j), bought=opened.sum(), unclosed=(opened & ~closed).sum(),
                        new=added.sum(), displaced=fixed.sum()-(~added).sum(),
                        early=(t[slots] < 575).sum(), after_open=(t[slots] > 575).sum(),
                        afternoon=(t[slots] >= 780).sum(), head=heads[j].sum(),
                        missing_score=(~np.isfinite(baseline[j])).sum(), member=member[j].sum(),
                        new_member=(added & member[j] & opened).sum(),
                        gross_closed_bp=gross.sum()/budget, net_bp=net.sum()/budget,
                        added_bp=net[added].sum()/budget, inventory_bp=net[member[j]].sum()/budget))
                    if full_dev:
                        rows[-1].update(history_days=min(20, k), signal_ready=k >= 10)
                    if not k:
                        rows[-1].update(member=np.nan, new_member=np.nan, inventory_bp=np.nan)
        hist.update(turnover)
    frame = pd.DataFrame(rows)
    print(frame.groupby(["arm", "delay"]).mean(numeric_only=True).round(3).to_string())
    print("input", receipt, "rows", len(frame), "seconds", perf_counter()-start,
          "peak", psutil.Process().memory_info().peak_wset)
    if not pilot:
        check(len(frame) == (308 if full_dev else 244)*12 and
              not frame.duplicated(["date", "arm", "delay"]).any(), "dates")
        out.mkdir(parents=True, exist_ok=True)
        frame.to_csv(out/"events.csv", index=False, mode="x")
        if full_dev:
            check(len(clock_rows) == 308*4, "fixed exit dates")
            pd.DataFrame(clock_rows).to_csv(out/"same_exit.csv", index=False, mode="x")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    p.add_argument("--pilot", action="store_true")
    p.add_argument("--full-dev", action="store_true", help="Account for all 308 dates, including history accumulation")
    args = p.parse_args()
    run(args.output, args.pilot, args.full_dev)
