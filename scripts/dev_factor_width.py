"""Compare pooled and decomposed opening signals on frozen development scores."""
import argparse
import json
import sys
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.dev_factor_clock import check, panel, statistics

import numpy as np
import pandas as pd
from scipy.stats import rankdata

ARMS = {"score": 1, "total": 2, "split": 3, "volume": 6}


def valid_quote(q, h, side):
    def col(k):
        return q[f"quote_{h}_{k}"].to_numpy(float, na_value=np.nan)
    px = col(side + "_mean")
    duration = col("window_seconds")
    valid = ((duration > 0) & (col("uncovered_seconds") == 0) &
             (col("both_missing_seconds") == 0) & (col("no_" + side + "_seconds") == 0)
             & (col(side + "_qty_mean") > 0) & np.isfinite(px) & (px > 0))
    return np.where(valid, px, np.nan)


def settle(entry, bid, later, marks):
    """Prices in common adjusted units, in date by symbol order."""
    n, m = entry.shape
    value = np.zeros_like(entry)
    mature = np.broadcast_to(np.arange(n)[:, None], entry.shape).copy()
    due = np.full(m, n)
    price = np.full(m, np.nan)
    for t in range(n - 1, -1, -1):
        bought = np.isfinite(entry[t])
        carry = bought & ~np.isfinite(bid[t])
        mature[t, carry] = due[carry]
        sale = np.where(carry, price, bid[t])
        value[t, bought] = 1e4 * (sale[bought] / entry[t, bought] - 1) - 6.8
        tradable = np.isfinite(later[t])
        price[tradable] = later[t, tradable]
        due[tradable] = t
    pending = mature == n
    for t, i in zip(*np.where(pending)):
        seen = marks[t:, i]
        seen = seen[np.isfinite(seen)]
        check(len(seen) > 0, "missing terminal mark")
        value[t, i] = 1e4 * (seen[-1] / entry[t, i] - 1) - 6.8
    return value, mature


def scores(g2, gap, path, amount):
    valid = np.isfinite(g2) & (gap > -1) & (path > -1) & (amount > 0)
    valid &= np.isfinite(gap) & np.isfinite(path) & np.isfinite(amount)
    rank = rankdata(np.where(valid, g2, np.nan), axis=1, nan_policy="omit")
    pct = (rank - .5) / valid.sum(axis=1)[:, None]
    mid = (pct >= .1) & (pct <= .9)
    a = np.log1p(np.where(valid, gap, np.nan))
    b = np.log1p(np.where(valid, path, np.nan))
    v = np.log(np.where(valid, amount, np.nan))
    # Given the total log change, the gap uniquely determines the post-open change.
    raw = np.stack([pct, a+b, a, v, a*v, b*v], axis=2)
    raw[~mid] = np.nan
    z = raw - np.nanmean(raw, axis=1, keepdims=True)
    return mid, z / np.maximum(1e-10, np.nanstd(z, axis=1, keepdims=True))


def reach(original):
    n = np.isfinite(original).sum(axis=1)
    top = rankdata(-original, axis=1, method="min", nan_policy="omit") <= np.ceil(.05*n[:, None])
    hits = top.sum(axis=0)
    for minimum in (1, 250):
        eligible = np.isfinite(original).sum(axis=0) >= minimum
        print("reach", minimum, eligible.sum(), (hits[eligible] > 0).sum(),
              np.median(hits[eligible]), hits[eligible].sum())
    print("day retention", (top[:-1] & top[1:]).sum()/top[:-1].sum())


def breadth(pred, realised):
    """Time correlation of daily cross-sectional ranks, by half and stock."""
    common = np.isfinite(realised)
    check(np.array_equal(np.isfinite(pred), np.broadcast_to(common, pred.shape)), "rank masks")
    n = common.sum(axis=0)
    def center(a):
        x = np.where(common, a, 0.)
        return np.where(common, x-x.sum(axis=-2, keepdims=True)/np.maximum(n, 1), 0.)
    p, y = center(pred), center(realised)
    scale = np.sqrt((p*p).sum(axis=1)*(y*y).sum(axis=0))
    return np.divide((p*y).sum(axis=1), scale, out=np.full_like(scale, np.nan),
                     where=(scale > 0) & (n >= 40))


def rank_parts(pred, realised):
    """Decompose mean daily rank IC into stock means and within-stock changes."""
    mask = np.isfinite(realised)
    w = mask / mask.sum(axis=1, keepdims=True)
    def normalized(a):
        x = np.where(mask, a-.5, 0.)
        x /= np.sqrt((w*x*x).sum(axis=1, keepdims=True))
        mean = (w*x).sum(axis=0)/np.maximum(w.sum(axis=0), 1e-12)
        return mean, x-mean
    p, dp = normalized(pred)
    y, dy = normalized(realised)
    return (w*p*y).sum()/len(w), (w*dp*dy).sum()/len(w)


def past_rank(score):
    ranks = rankdata(score, axis=1, nan_policy="omit")
    current = (ranks-.5)/np.isfinite(score).sum(axis=1, keepdims=True)
    prior = pd.DataFrame(current).shift().rolling(20, min_periods=10).mean()
    return current, prior.to_numpy()


def history_check(original, mid, y, buy, maturity, days):
    current, prior = past_rank(original)
    common = np.isfinite(current) & np.isfinite(prior)
    rows = []
    for t in np.flatnonzero(days >= "2024-10-01"):
        for pool, m in (("all", common[t]), ("middle", mid[t] & common[t])):
            r = y[t, m]
            check(np.isfinite(r).all(), "unpriced target")
            actual = rankdata(r)
            for name, x in (("current", current[t]), ("prior", prior[t]),
                            ("reversal", prior[t]-current[t])):
                pred = rankdata(x[m])
                sel = pred >= .9*len(r) + .5
                rows.append(dict(date=days[t], pool=pool, arm=name, n=len(r),
                                 selected=sel.sum(), cash=(sel & ~np.isfinite(buy[t, m])).sum(),
                                 carry=(sel & (maturity[t, m] > t)).sum(),
                                 marked=(sel & (maturity[t, m] == len(days))).sum(),
                                 ic=np.corrcoef(pred, actual)[0, 1], net=r[sel].mean()))
    return pd.DataFrame(rows)


def load_inputs(extra=(), checkpoints=()):
    ref = panel("reference_panel_dev308", ["g2_morning_oof_score", "cum_adj_factor",
                                         "econ_close", "halt_known", "halted", *extra])
    ft = panel("daily_minute_features_base", ["early4_open_gap", "early4_return",
                                             "early4_amount_vs_prev_day"])
    columns = ["ask_mean", "ask_qty_mean", "bid_mean", "bid_qty_mean", "no_ask_seconds",
               "no_bid_seconds", "both_missing_seconds", "window_seconds", "uncovered_seconds"]
    quotes = [f"quote_{h}_{c}" for h in ("0935", "1100") for c in columns]
    if checkpoints:
        quotes.extend(f"quote_1427_{c}" for c in columns)
    q = panel("intraday_checkpoints", [*checkpoints, *quotes])
    check(ref.index.equals(ft.index) and ref.index.equals(q.index), "panel mismatch")
    days, ids = ref.index.levels
    idx = pd.MultiIndex.from_product([days, ids], names=["date", "code"])
    shape = (len(days), len(ids))

    def mat(s):
        return s.reindex(idx).to_numpy(float, na_value=np.nan).reshape(shape)

    original = mat(ref.g2_morning_oof_score)
    mid, x = scores(original, mat(ft.early4_open_gap), mat(ft.early4_return),
                    mat(ft.early4_amount_vs_prev_day))
    adj = mat(ref.cum_adj_factor)
    active = (mat(ref.halt_known) == 1) & (mat(ref.halted) == 0)

    def price(h, side):
        raw = mat(pd.Series(valid_quote(q, h, side), index=q.index))
        return np.where(active & (adj > 0), raw * adj, np.nan)

    buy = price("0935", "ask")
    bid = price("1100", "bid")
    early_bid = price("0935", "bid")
    y, maturity = settle(buy, bid, early_bid, mat(ref.econ_close))
    check(np.isfinite(y[mid]).all(), "unpriced target")
    print("scores, active, middle", np.isfinite(original).sum(), active.sum(),
          mid.sum(), flush=True)
    fields = {k: mat(ref[k]) for k in extra}
    fields.update({k: mat(q[k]) for k in checkpoints})
    if checkpoints:
        fields.update(index=ref.index, afternoon=price("1427", "bid"), marks=mat(ref.econ_close),
                      window=mat(q.quote_1100_bid_mean)*adj, adj=adj)
        for key in ("no_bid_seconds", "window_seconds", "bid_qty_mean", "uncovered_seconds"):
            fields[key] = mat(q["quote_1100_"+key])
    fields.update(early_bid=early_bid, bid=bid, late_ask=price("1100", "ask"))
    return days, original, mid, x, buy, y, maturity, fields


def compute(out):
    tic = perf_counter()
    days, original, mid, x, buy, y, maturity, _ = load_inputs()
    shape = original.shape
    reach(original)
    month = days.str[:7].to_numpy()
    predicted = np.full((len(ARMS), *shape), np.nan)
    realised = np.full(shape, np.nan)
    obs = []
    for mo in sorted(set(month)):
        if mo < "2024-10":
            continue
        test = np.flatnonzero(month == mo)
        first = test[0]
        train = mid & (maturity < first) & (np.arange(len(days))[:, None] < first)
        check(np.all(maturity[train] < first), "label cutoff")
        design = x[train]
        gram = design.T @ design
        xy = design.T @ y[train]
        for j, (arm, p) in enumerate(ARMS.items()):
            coef = np.linalg.solve(gram[:p, :p]+np.eye(p), xy[:p])
            if arm == "score":
                check(coef[0] > 0, "score ordering inverted")
            for t in test:
                mask = mid[t]
                z = x[t, mask, :p] @ coef
                outcome = y[t, mask]
                priceable = np.isfinite(buy[t, mask])
                deferred = maturity[t, mask] > t
                sel = rankdata(-z) <= .1 * len(z) + .5
                check(sel.any(), "empty selection")
                ic = np.corrcoef(rankdata(z), rankdata(outcome))[0, 1]
                predicted[j, t, mask] = (rankdata(z)-.5)/len(z)
                if j == 0:
                    realised[t, mask] = (rankdata(outcome)-.5)/len(z)
                obs.append(dict(date=days[t], arm=arm, training=int(len(design)), n=len(z),
                                selected=int(sel.sum()), cash=int((~priceable & sel).sum()),
                                carry=int((deferred & sel).sum()),
                                marked=int((sel & (maturity[t, mask] == len(days))).sum()),
                                ic=ic, net=outcome[sel].mean(), pool=outcome.mean(),
                                carry_bp=np.where(deferred, outcome, 0.)[sel].mean()))
    df = pd.DataFrame(obs)
    halves = ((month >= "2024-10") & (month < "2025-04"), month >= "2025-04")
    corr = np.stack([breadth(predicted[:, h], realised[h]) for h in halves])
    corr = corr[:, :, np.isfinite(corr).all(axis=(0, 1))]
    print("breadth eligible", corr.shape[-1])
    for j, arm in enumerate(ARMS):
        a = corr[:, j]
        for h in halves:
            parts = rank_parts(predicted[j, h], realised[h])
            rows = (df.arm == arm) & df.date.isin(days[h])
            np.testing.assert_allclose(sum(parts), df.loc[rows, "ic"].mean(), atol=1e-10)
            print(arm, "between/within", *parts)
        print(arm, "median by half", np.median(a, axis=1), "positive both",
              (a > 0).all(axis=0).sum(), "up/down vs score",
              (a > corr[:, 0]).all(axis=0).sum(), (a < corr[:, 0]).all(axis=0).sum())
    summary = {}
    for col in ("ic", "net", "carry_bp"):
        tab = df.pivot(index="date", columns="arm", values=col)
        for a, b in (("total", "score"), ("split", "total"), ("volume", "split"),
                     ("volume", "score")):
            tab[a+"-"+b] = tab[a]-tab[b]
        summary[col] = {}
        for name, values in tab.items():
            st = statistics(values)
            means = values.groupby(pd.to_datetime(values.index).to_period("Q")).mean()
            summary[col][name] = [st["mean"], st["hac_se"], st["hac_t"], *means.tolist()]
    print(df.groupby("arm")[["selected", "cash", "carry", "marked"]].sum())
    print(json.dumps(summary, allow_nan=False))
    out.mkdir(parents=True, exist_ok=True)
    with (out / "width.csv").open("x", encoding="utf8", newline="") as f:
        df.to_csv(f, index=False)
    history_check(original, mid, y, buy, maturity, days).to_csv(
        out / "history.csv", index=False, mode="x")
    print("elapsed", perf_counter()-tic)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    compute(parser.parse_args().output)
