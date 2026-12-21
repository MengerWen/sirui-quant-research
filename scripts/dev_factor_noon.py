"""Decompose development-only 13:00 path reversal with frozen morning ranks."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.dev_factor_clock import CLOCK, check, minute_inputs, minute_matrix, panel

import numpy as np
import pandas as pd


def tails(x, mask):
    # Independent implementation of cutoffs in the minute scan.
    ranks = pd.Series(np.where(mask, x, np.nan)).rank(method="average")
    n = ranks.count()
    return (ranks <= .1*n + .5).to_numpy(), (ranks >= .9*n + .5).to_numpy()


def decompose(day, op, px, prev, adv, score, upper, lower):
    morning = px[CLOCK.searchsorted(690)]
    path = np.divide(morning, op, out=np.full_like(op, np.nan), where=op > 0)
    all_stocks = (op > 0) & (prev > 0) & np.isfinite(path) & np.isfinite(prev)
    pct = pd.Series(score).rank(pct=True).to_numpy()
    masks = {"all": all_stocks,
             "liquid": all_stocks & (adv >= np.nanquantile(adv, 2/3)),
             "middle": all_stocks & (pct >= .1) & (pct <= .9)}
    result = []
    for name, mask in masks.items():
        low, high = tails(path, mask)
        for minute in (781, 782, 786):
            entry, exit_ = px[CLOCK.searchsorted(minute)], px[CLOCK.searchsorted(796)]
            y = 1e4 * (exit_ / entry - 1)
            mean = np.nanmean(y[mask])
            buy = np.nanmean(y[low])-mean
            sell = mean-np.nanmean(y[high])
            # Sell-first stress diagnostic. Keep unresolved repurchases separate.
            priced = high & np.isfinite(y)
            opened = high & (entry > lower) & (upper > lower) & (lower > 0)
            closed = opened & (exit_ < upper)
            locked = opened & ~closed
            # Zero on entry failure. The boundary scenario marks a failed buyback
            # at today's upper limit, without attributing a fill or an overnight return.
            net = np.where(closed, -y - 6.8, 0.)
            net[locked] = 1e4 * (1 - upper[locked] / entry[locked]) - 6.8
            tick = np.divide(100., entry, out=np.zeros_like(entry), where=opened)
            result.append(dict(date=day, pool=name, minute=minute-780,
                               buy=buy, sell=sell, spread=buy+sell, reference=mean,
                               sell_count=int(high.sum()), sell_priced=int(priced.sum()),
                               sell_open=int(opened.sum()), unresolved=int(locked.sum()),
                               fee_bp=net[high].mean(), tick_bp=tick[high].mean(),
                               one_tick_bp=(net-tick)[high].mean(),
                               selected=int((low | high).sum()),
                               missing=int(((low | high) & ~np.isfinite(y)).sum())))
    return result


def run(root):
    ref = panel("reference_panel_dev308", ["prev_close", "adv20_tminus1",
                                         "g2_morning_oof_score", "limit_up", "limit_down"])
    dates = list(ref.index.levels[0])
    inputs, receipt = minute_inputs(dates)

    def one(day):
        ids, op, px = minute_matrix(day, inputs[day])
        return decompose(day, op, px, *ref.loc[day].loc[ids].to_numpy(float).T)

    with ThreadPoolExecutor(max_workers=3) as pool:
        df = pd.DataFrame(r for batch in pool.map(one, dates) for r in batch)
    with np.load(root / "clock.npz") as z:
        check(receipt == z["receipt"].item() and list(z["dates"]) == dates, "input identity")
        origin = z["values"][:, z["minutes"] == 780, 1, 1, 0].ravel()
    np.testing.assert_allclose(df.query("pool == 'all' and minute == 1").spread,
                               origin, atol=1e-8, rtol=0)
    with (root / "noon.csv").open("x", encoding="utf8", newline="") as f:
        df.to_csv(f, index=False)
    print(df.groupby(["pool", "minute"])[["buy", "sell", "spread", "missing"]].mean())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    run(parser.parse_args().output)
