"""Evaluate a pre-entry limit/volume screen using fixed daily slots."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.dev_factor_clock import check, sha, SOURCE, START, END
from scripts.dev_factor_width import load_inputs, past_rank, settle
from scripts.dev_factor_attribution import buckets, summary

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from scipy.stats import rankdata


def special(index):
    root = SOURCE.parent / "n04-arena-phase1/source-receipts"
    source = root / "daily.json"
    check(sha(source) == "ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a",
          "daily manifest")
    frames = []
    for row in json.loads(source.read_bytes())["files"]:
        month = row["month"]
        if not START[:7] <= month <= END[:7]:
            continue
        path = root / ("daily-"+month+".parquet")
        check(sha(path) == row["sha256"], "daily hash")
        a = pq.read_table(path, columns=["date", "code", "market", "is_st"]).to_pandas()
        a = a[a.market == "szse"].copy()
        a.date = a.date.astype(str)
        check(a.date.str.startswith(month).all() and a.date.between(START, END).all(), "dates")
        a.code = a.code.astype(str).str.removesuffix(".XSHE").str.zfill(6)
        frames.append(a)
    s = pd.concat(frames).set_index(["date", "code"], verify_integrity=True).is_st.sort_index()
    check(s.index.equals(index) and s.dropna().isin([0, 1]).all(), "ST panel")
    return s.unstack().to_numpy(float, na_value=np.nan)


def screen(px, volume, limit):
    return (np.isfinite(px) & np.isfinite(volume) & (volume > 0)
            & (limit > 0) & np.isfinite(limit) & (np.round(px, 6) > np.round(limit, 6)))


def choose(order, budget, allowed, refill):
    original = order[:budget]
    return order[allowed[order]][:budget] if refill else original[allowed[original]]


def evaluate(days, x, good, buy, y, maturity, sizes, name):
    # With no active position, exit day is -1. On the morning of an exit we
    # cannot yet use the outcome of the next 60-second window for a new order.
    modes = ("base", "screen", "busy", "both", "refill")
    busy = {k: np.full(x.shape[1], -1) for k in modes}
    touched = {k: set() for k in modes}
    rows = []
    for t in np.flatnonzero(days >= "2024-10-01"):
        mask = np.isfinite(x[t])
        pred = rankdata(x[t, mask])
        rank = np.flatnonzero(mask)[np.argsort(-pred, kind="stable")]
        cuts = dict(buckets(pred, True))
        n = int(cuts["top5"].sum())
        check(pred[cuts["top5"]].min() > pred[~cuts["top5"]].max(), "split ties")
        for mode in modes:
            allowed = mask.copy()
            if mode in ("both", "screen", "refill"):
                allowed &= good[t]
            if mode in ("busy", "both", "refill"):
                allowed &= busy[mode] < t
            idx = choose(rank, n, allowed, mode == "refill")
            bought = idx[np.isfinite(buy[t, idx])]
            busy[mode][bought] = maturity[t, bought]
            new = len(set(bought)-touched[mode])
            touched[mode].update(bought)
            replacement = ~np.isin(idx, rank[:n])
            overdue = maturity[t, idx] > t
            result = y[t, idx]
            rows.append(dict(date=days[t], signal=name, arm=mode, budget=n,
                chosen=len(idx), bought=len(bought), unique_new=new, carry=overdue.sum(),
                marked=(maturity[t, idx] == len(days)).sum(), net=result.sum()/n,
                delayed=result[overdue].sum()/n, same_day=result[~overdue].sum()/n,
                replaced=replacement.sum(), added=result[replacement].sum()/n))
        tail = rank[n:int(cuts["top10"].sum())]
        for mode in ("base", "screen"):
            idx = tail[good[t, tail]] if mode == "screen" else tail
            sizes.append(dict(date=days[t], signal=name, arm=mode, budget=len(tail),
                chosen=len(idx), bought=np.isfinite(buy[t, idx]).sum(),
                carry=(maturity[t, idx] > t).sum(), net=y[t, idx].sum()/len(tail)))
    return rows


def observed_bid(full, limit, duration, missing):
    return np.divide(full*duration-limit*missing, duration-missing,
                     out=np.full_like(full, np.nan), where=(duration > missing) & (missing >= 0))


def sensitivity(days, score, buy, y, good, f, st):
    n = np.isfinite(score).sum(axis=1, keepdims=True)
    selected = rankdata(-score, axis=1, nan_policy="omit") <= .05*n+.5
    budget = selected.sum(axis=1)
    rejected = selected & ~good
    traded = (f["bar_0934_volume"] > 0) & (f["bar_0934_close"] > 0)
    limit = (f["limit_down"] > 0) & np.isfinite(f["limit_down"])
    late, _ = settle(buy, f["afternoon"], f["early_bid"], f["marks"])
    duration, missing = f["window_seconds"], f["no_bid_seconds"]
    check((duration[np.isfinite(score)] == 1800).all(), "exit window duration")
    partial = (missing > 0) & (missing < duration) & (f["uncovered_seconds"] == 0)
    locked = (missing == duration) & (f["uncovered_seconds"] == 0)
    available = observed_bid(f["window"], f["limit_down"]*f["adj"], duration, missing)
    relax = partial & (f["bid_qty_mean"] > 0) & (available > 0) & np.isfinite(available)
    relaxed = np.where(relax, available, f["bid"])
    partial_y, _ = settle(buy, relaxed, f["early_bid"], f["marks"])
    def reprice(px):
        # Keep the original settlement when a stress mark is unavailable.
        ok = np.isfinite(buy) & np.isfinite(px) & (px > 0)
        return np.where(ok, 1e4*(px/buy-1)-6.8, y)
    keep = days >= "2024-10-01"
    def effect(m, result):
        return np.where(m[keep], -result[keep], 0.)/budget[keep, None]
    by_stock = effect(rejected, y)
    indices = np.argsort(-by_stock.sum(axis=0))
    report = pd.DataFrame(dict(date=days[keep], total=by_stock.sum(axis=1),
        removed=rejected[keep].sum(axis=1), without_one=by_stock[:, indices[1:]].sum(axis=1),
        locked=effect(rejected & locked, y).sum(axis=1),
        locked_n=(rejected & locked)[keep].sum(axis=1),
        partial=effect(rejected & partial, y).sum(axis=1),
        partial_n=(rejected & partial)[keep].sum(axis=1),
        observed=effect(rejected, partial_y).sum(axis=1),
        without_five=by_stock[:, indices[5:]].sum(axis=1),
        window=effect(rejected, reprice(f["window"])).sum(axis=1),
        close=effect(rejected, reprice(f["marks"])).sum(axis=1),
        afternoon=effect(rejected, late).sum(axis=1)))
    for name, mask in (("no_trade", ~traded), ("floor", traded & limit),
                       ("no_limit", traded & ~limit), ("special", st == 1),
                       ("regular", st == 0), ("unknown", ~np.isfinite(st))):
        report[name] = effect(rejected & mask, y).sum(axis=1)
        report[name+"_n"] = (rejected & mask)[keep].sum(axis=1)
    np.testing.assert_allclose(report.total, report.no_trade + report.floor + report.no_limit)
    np.testing.assert_allclose(report.total, report.special + report.regular + report.unknown)
    return report


def run(out, first):
    days, raw, _, _, buy, y, maturity, f = load_inputs(
        ("limit_down",), ("bar_0934_close", "bar_0934_volume"))
    now, past = past_rank(raw)
    common = np.isfinite(now) & np.isfinite(past)
    good = screen(f["bar_0934_close"], f["bar_0934_volume"], f["limit_down"])
    tail = []
    df = pd.DataFrame(r for k, x in (("current", now), ("prior", past))
        for r in evaluate(days, np.where(common, x, np.nan), good, buy, y, maturity, tail, k))
    tail = pd.DataFrame(tail)
    st = special(f["index"])
    print("ST status", [(int((st == k).sum()), int(((st == k) & common).sum())) for k in (0, 1)])
    stress = sensitivity(days, np.where(common, now, np.nan), buy, y, good, f, st)
    lag = np.vstack([np.full(st.shape[1], np.nan), st[:-1]])
    extra = []
    filtered = pd.DataFrame(r for name, state in (("regular", st), ("lagged", lag))
        for r in evaluate(days, np.where(common & (state == 0), now, np.nan),
                          good, buy, y, maturity, extra, name))
    arms = df[df.signal == "current"].pivot(index="date", columns="arm", values="net")
    np.testing.assert_allclose(stress.total, arms.screen-arms.base, atol=1e-9)
    original = pd.read_csv(first).query("pool == 'all'").rename(columns={"arm": "signal"})
    for group, frame in (("top5", df), ("next5", tail)):
        keys = ["date", "signal"]
        base = original[original.bucket == group].set_index(keys).sort_index()
        new = frame[frame.arm == "base"].set_index(keys).sort_index()
        check(len(base) == 488 and base.index.equals(new.index), "dates or arm")
        np.testing.assert_array_equal(base.selected, new.budget)
        np.testing.assert_array_equal(base.selected-base.cash, new.bought)
        np.testing.assert_array_equal(base.carry, new.carry)
        np.testing.assert_allclose(base.net, new.net, atol=1e-9, rtol=0)
    df = pd.concat([df, filtered])
    tail = pd.concat([tail, pd.DataFrame(extra)])
    paired = pd.concat([summary(df, ["signal"], ["net", "delayed", "same_day"], arm, "base")
        .rename(columns={arm:"screened"}).assign(rule=arm)
        for arm in ("screen", "busy", "both", "refill")])
    out.mkdir(parents=True, exist_ok=True)
    for k, table in dict(exit_daily=df, exit_compare=paired, marginal=tail, stress=stress).items():
        table.to_csv(out / (k+".csv"), mode="x", index=False)
    print(paired.query("metric == 'net'").round(3).to_string(index=False))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    p.add_argument("baseline", type=Path)
    args = p.parse_args()
    run(args.output, args.baseline)
