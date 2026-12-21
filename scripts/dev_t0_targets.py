"""Monthly expanding-window target and held-inventory diagnostics on the signed SZSE slice."""
import argparse
import sys
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.dev_factor_clock import check, panel
from scripts.dev_factor_width import load_inputs, past_rank, settle
from scripts.dev_factor_attribution import lagged, components
from scripts.dev_factor_exit import screen, special
import numpy as np
import pandas as pd
import psutil
from scipy.stats import rankdata


def ridge(x, y):
    check(len(y) > x.shape[1] and np.isfinite(y).all(), "training support")
    gram = x.T @ x
    penalty = np.eye(len(gram)) * (len(y)*.001)
    penalty[0, 0] = 0.
    return np.linalg.solve(gram+penalty, x.T @ y)


def models(x, y, price, valid, due, eligible, start):
    # Unopened slots have zero payoff. Unresolved payoffs never enter training.
    usable = eligible & (due < start) & (np.arange(len(y))[:, None] < start)
    a, b = x[usable], y[usable]
    d = (due > np.arange(len(y))[:, None])[usable]
    m = usable & valid
    return dict(mid=ridge(x[m, :6], price[m]), net=ridge(a[:, :6], b),
                paired=ridge(x[m, :6], y[m]), first=ridge(a[:, :7], b),
                vwap=ridge(a[:, [0, 1, 2, 3, 4, 5, 7]], b),
                spot=ridge(a[:, :5], b), more=ridge(a, b),
                regular=ridge(a[~d, :6], b[~d]), delayed=ridge(a[d, :6], b[d]),
                prob=ridge(a[:, :6], d.astype(float)))


def predict(a, fit):
    s = {k: (a[:, [0, 1, 2, 3, 4, 5, 7]] if k == "vwap" else a[:, :len(v)]) @ v
         for k, v in fit.items()}
    p = np.clip(s.pop("prob"), 0., 1.)
    s["split"] = (1-p)*s.pop("regular")+p*s.pop("delayed")
    s["current"] = a[:, 1]
    return s


def fixed_head(order, head, size):
    return order[~np.isin(order, head)][:size]


def sell_outcomes(bid, ask, next_ask, marks):
    y, due = settle(bid, ask, next_ask, marks)
    return np.where(np.isfinite(bid), -y-13.6, 0.), due


def previous(v):
    return np.vstack([np.full((1, v.shape[1]), np.nan), v[:-1]])


def run(out, pilot):
    tic = perf_counter()
    days, raw, _, _, buy, y, due, f = load_inputs(
        ("limit_down", "limit_up", "member", "prev_close", "adv20_tminus1"),
        ("bar_0934_volume", "bar_0934_close", "bar_0931_open", "bar_0931_close"))
    now, prior = past_rank(raw)
    bid = f["early_bid"]
    valid, parts = components(buy, bid, f["late_ask"], f["bid"], y)
    sell, repaid = sell_outcomes(bid, f["late_ask"], buy, f["marks"])
    member = previous(f["member"]) == 1
    nonst = previous(special(f["index"])) == 0
    px, op = f["bar_0934_close"], f["bar_0931_open"]
    vwap = panel("daily_minute_features_base", ["early4_vwap_vs_close"])
    check(vwap.index.equals(f["index"]), "vwap keys")
    diff = vwap.early4_vwap_vs_close.unstack().to_numpy(float, na_value=np.nan)
    eligible = nonst & screen(px, f["bar_0934_volume"], f["limit_down"])
    with np.errstate(invalid="ignore", divide="ignore"):
        spread = lagged(2*(buy-bid)/(buy+bid))
        data = [now, spread, op/f["prev_close"], px/op, prior, f["bar_0931_close"]/op, diff]
    for val in data:
        eligible &= np.isfinite(val)
    low = f["adv20_tminus1"]
    cutoff = pd.DataFrame(np.where(eligible, low, np.nan)).median(axis=1).to_numpy()
    quiet = low <= cutoff[:, None]
    size = eligible.sum(axis=1, keepdims=True)
    x = np.ones((*raw.shape, 1+len(data)))
    for j, val in enumerate(data, start=1):
        z = rankdata(np.where(eligible, val, np.nan), axis=1, nan_policy="omit")
        x[:, :, j] = (z-.5)/np.maximum(size, 1)-.5
    rows, shorts = [], []
    month = None
    active = np.flatnonzero(days >= "2024-10-01")
    for t in (active[:3] if pilot else active):
        if month != days[t][:7]:
            month = days[t][:7]
            fit = models(x, y, parts["price"], valid, due, eligible, t)
        ids = np.flatnonzero(eligible[t])
        k = int(np.ceil(len(ids)*.05))
        pred = predict(x[t, ids], fit)
        original = ids[np.argsort(-pred["current"], kind="stable")[:2*k]]
        for name, s in pred.items():
            order = ids[np.argsort(-s, kind="stable")]
            extra = fixed_head(order, original[:k], k)
            for bucket, chosen in (("head", order[:k]), ("next", order[k:2*k]), ("extra", extra)):
                h = member[t, chosen]
                q = quiet[t, chosen]
                payoff = y[t, chosen]
                rows.append(dict(date=days[t], arm=name, bucket=bucket, n=k,
                    pool=len(ids), net=payoff.mean(), gross=parts["price"][t, chosen].mean(),
                    missing_mid=(~valid[t, chosen]).sum(), cash=(~np.isfinite(buy[t, chosen])).sum(),
                    carry=(due[t, chosen] > t).sum(), terminal=(due[t, chosen] == len(days)).sum(),
                    held=h.sum(), held_net=payoff[h].sum()/k, quiet=q.sum(),
                    quiet_net=payoff[q].sum()/k, new=(~np.isin(chosen, original)).sum()))
        pool = np.flatnonzero(nonst[t] & np.isfinite(raw[t]) & (px[t] > 0)
                              & (f["bar_0934_volume"][t] > 0))
        k = int(np.ceil(len(pool)*.05))
        pick = pool[np.argsort(raw[t, pool], kind="stable")[:k]]
        safe = (px[t, pick] < f["limit_up"][t, pick])
        for arm, flag in (("all", np.ones(k, bool)), ("screen", safe),
                          ("held", member[t, pick]), ("both", safe & member[t, pick])):
            ids = pick[flag]
            wait = repaid[t, ids] > t
            shorts.append(dict(date=days[t], arm=arm, n=k, allowed=len(ids),
                sold=np.isfinite(bid[t, ids]).sum(), carry=wait.sum(),
                terminal=(repaid[t, ids] == len(days)).sum(), net=sell[t, ids].sum()/k,
                delayed=sell[t, ids[wait]].sum()/k))
    for key, data in (("targets", rows), ("sell", shorts)):
        frame = pd.DataFrame(data)
        check(np.isfinite(frame.select_dtypes("number")).all().all(), "non-finite")
        print(frame.groupby(["arm", "bucket"] if key == "targets" else ["arm"]).mean(
            numeric_only=True).round(3).to_string())
        if not pilot:
            check(len(data) == 244*(27 if key == "targets" else 4), "rows")
            out.mkdir(parents=True, exist_ok=True)
            frame.to_csv(out/(key+".csv"), index=False, mode="x")
    print("seconds", perf_counter()-tic, "peak", psutil.Process().memory_info().peak_wset)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    p.add_argument("--pilot", action="store_true")
    args = p.parse_args()
    run(args.output, args.pilot)
