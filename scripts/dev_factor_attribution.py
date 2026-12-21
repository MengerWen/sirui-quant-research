"""Frozen SZSE development diagnosis of cross-sectional rank and spread effects."""
import argparse
from pathlib import Path
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.dev_factor_clock import check, sha, statistics
from scripts.dev_factor_width import breadth, load_inputs, past_rank

import numpy as np
import pandas as pd
from scipy.stats import rankdata

BASELINE = "509b9503ba677ae8404bef7e5aa95e996702909e776e0c761f6395a9eab600f3"


def lagged(x):
    return pd.DataFrame(x).shift().rolling(20, min_periods=10).mean().to_numpy()


def components(ask0, bid0, ask1, bid1, net):
    opened = np.isfinite(ask0)
    mid0, mid1 = (ask0+bid0)/2, (ask1+bid1)/2
    valid = np.isfinite(mid0) & np.isfinite(mid1)
    gross = 1e4 * (mid1/mid0 - 1)
    friction = 1e4 * (bid1/ask0 - mid1/mid0)
    fee = -6.8 * opened
    other = np.where(valid, 0., net-fee)
    parts = dict(price=np.where(valid, gross, 0.), friction=np.where(valid, friction, 0.),
                 fee=fee, delayed=np.where(np.isfinite(bid1), 0., other),
                 single=np.where(np.isfinite(bid1), other, 0.))
    np.testing.assert_allclose(sum(parts.values()), net, atol=1e-8, rtol=0)
    return valid, parts


def groups(*arrays):
    g = np.zeros(len(arrays[0]), dtype=int)
    for a in arrays:
        check(np.isfinite(a).all(), "incomplete control")
        g = g*3 + np.floor(3*(rankdata(a)-.5)/len(a)).astype(int)
    return g


def within(x, g):
    size = np.bincount(g)
    return x - np.bincount(g, weights=x)[g]/size[g]


def conditional(current, anchor):
    """Rank among peers in the same daily anchor decile."""
    bins = np.floor(10*(rankdata(anchor)-.5)/len(anchor)).astype(int)
    ranks = pd.Series(current).groupby(bins).rank().to_numpy()
    return (ranks-.5)/np.bincount(bins)[bins]


def peer_signals(current, prior, spread, mask):
    output = {k: np.full_like(current, np.nan) for k in ("by_spread", "by_prior")}
    for t, sel in enumerate(mask):
        if sel.any():
            for name, anchor in (("by_spread", spread), ("by_prior", prior)):
                output[name][t, sel] = conditional(current[t, sel], anchor[t, sel])
    return dict(current=current, prior=prior, cheap=-spread, **output)


def coverage(days, signals, mask, y):
    halves = ((days >= "2024-10-01") & (days < "2025-04-01"), days >= "2025-04-01")
    def pct(a):
        rank = rankdata(np.where(mask, a, np.nan), axis=1, nan_policy="omit")
        return (rank-.5)/np.maximum(mask.sum(axis=1, keepdims=True), 1)
    pred = np.stack([pct(x) for x in signals.values()])
    target = pct(y)
    corr = np.stack([breadth(pred[:, h], target[h]) for h in halves])
    corr = corr[:, :, np.isfinite(corr).all(axis=(0, 1))]
    base = corr[:, list(signals).index("current")]
    return pd.DataFrame([dict(arm=k, eligible=a.shape[1],
        early=np.median(a[0]), late=np.median(a[1]), both=(a > 0).all(axis=0).sum(),
        up=(a > base).all(axis=0).sum(), down=(a < base).all(axis=0).sum())
        for k, a in zip(signals, corr.transpose(1, 0, 2), strict=True)])


def paired_ic(score, metrics, group):
    a = rankdata(score)
    result = {}
    for k, y in metrics.items():
        b = rankdata(y)
        result[k] = np.corrcoef(a, b)[0, 1]
        result["within_"+k] = np.corrcoef(within(a, group), within(b, group))[0, 1]
    return result


def buckets(pred, full):
    n = len(pred)
    top = pred >= .9*n + .5
    yield "top10", top
    if full:
        head = pred >= .95*n + .5
        yield "top5", head
        yield "next5", top & ~head


def compare(days, signals, pools, controls, buy, y, maturity, valid, parts):
    rows, diagnostics = [], []
    for t in np.flatnonzero(days >= "2024-10-01"):
        for pool, mask in pools.items():
            m = mask[t]
            complete = m & valid[t]
            for c in controls:
                complete &= np.isfinite(c[t]) & (c[t] > 0)
            g = groups(*(c[t, complete] for c in controls))
            outcomes = {k: parts[k][t, complete] for k in ("price", "friction")}
            outcomes["net"] = y[t, complete]
            r = y[t, m]
            actual = rankdata(r)
            for arm, score in signals.items():
                pred = rankdata(score[t, m])
                check(np.isfinite(pred).all(), "missing score")
                base = dict(date=days[t], pool=pool, arm=arm, n=len(r))
                ic = np.corrcoef(pred, actual)[0, 1]
                diagnostics.append(dict(**base, matched=len(g), ic=ic,
                    **paired_ic(score[t, complete], outcomes, g)))
                for bucket, sel in buckets(pred, pool == "all"):
                    rows.append(dict(**base, bucket=bucket, selected=sel.sum(),
                        cash=(~np.isfinite(buy[t, m]) & sel).sum(),
                        carry=((maturity[t, m] > t) & sel).sum(),
                        marked=((maturity[t, m] == len(days)) & sel).sum(),
                        incomplete=(~valid[t, m] & sel).sum(), net=r[sel].mean(),
                        **{k: v[t, m][sel].mean() for k, v in parts.items()}))
    return pd.DataFrame(rows), pd.DataFrame(diagnostics)


def verify(ref, rows, diag):
    keys = ["date", "pool", "arm"]
    old = ref[ref.arm.isin(["current", "prior"])].set_index(keys).sort_index()
    new = rows.query("bucket == 'top10'").set_index(keys).join(diag.set_index(keys)[["ic"]])
    new = new.loc[old.index, old.columns]
    check(len(old) == 244*4 and new.index.is_unique, "history keys")
    np.testing.assert_allclose(old, new, atol=1e-9, rtol=0)


def summary(table, keys, cols, a="prior", b="current"):
    result = []
    for name, chunk in table.groupby(keys):
        for col in cols:
            p = chunk.pivot(index="date", columns="arm", values=col)
            v = p[a]-p[b]
            check(len(v) == 244 and np.isfinite(v).all(), "incomplete pair")
            st = statistics(v)
            quarters = v.groupby(pd.to_datetime(v.index).to_period("Q")).mean()
            result.append(dict(**dict(zip(keys, name, strict=True)), metric=col,
                **{b: p[b].mean(), a: p[a].mean()}, delta=st["mean"], se=st["hac_se"],
                **{str(q): x for q, x in quarters.items()}))
    return pd.DataFrame(result)


def run(out, history):
    start = perf_counter()
    check(sha(history) == BASELINE, "baseline receipt")
    days, original, mid, _, buy, y, maturity, f = load_inputs(("prev_close", "adv20_tminus1"))
    current, prior = past_rank(original)
    common = np.isfinite(current) & np.isfinite(prior)
    valid, parts = components(buy, f["early_bid"], f["late_ask"], f["bid"], y)
    spread = lagged(2e4*(buy-f["early_bid"])/(buy+f["early_bid"]))
    controls = [f["prev_close"], f["adv20_tminus1"], spread]
    rows, diag = compare(days, dict(current=current, prior=prior),
        dict(all=common, middle=mid & common), controls, buy, y, maturity, valid, parts)
    verify(pd.read_csv(history), rows, diag)
    decomp = summary(rows, ["pool", "bucket"], ["net", *parts])
    ic = summary(diag, ["pool"], ["ic", "net", "within_net", "price", "within_price",
                                   "friction", "within_friction"])
    matched = common & np.isfinite(spread) & (spread > 0)
    signals = peer_signals(current, prior, spread, matched)
    comp, ranks = compare(days, signals, dict(all=matched, middle=mid & matched),
        controls, buy, y, maturity, valid, parts)
    counts = pd.concat([coverage(days, signals, m, y).assign(pool=k)
        for k, m in (("all", matched), ("middle", matched & mid))])
    out.mkdir(parents=True, exist_ok=True)
    for name, data in dict(components=rows, diagnostic=diag, delta=decomp, rank=ic,
                           peer=comp, peer_rank=ranks, counts=counts).items():
        data.to_csv(out / (name+".csv"), mode="x", index=False)
    print(ic.round(5).to_string(index=False), decomp.round(3).to_string(index=False), sep="\n")
    print("elapsed", perf_counter()-start)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("history", type=Path)
    args = parser.parse_args()
    run(args.output, args.history)
