"""Compare z06 from production (buy-order price at trade rows) with z06 from actual trade prices."""
import gzip, json, math
import numpy as np, pandas as pd
EXP = "/home/wenjie/hdd-store/outputs/sirui/old-factor-sse-visibility-20261007"
DAY = "2026-06-30"
SUF = "__den_all_orders__win_0930_0935"
def z06_from(variant):
    f = pd.read_parquet(f"{EXP}/{variant}-{DAY}/panel_win0930_0935/shards/date={DAY}.parquet")
    f["code"] = f["code"].astype(str).str.zfill(6); f = f.set_index("code")
    d = json.load(gzip.open(f"{EXP}/{variant}-{DAY}/panel_win0930_0935/shards/date={DAY}.telemetry.json.gz"))
    a = pd.Series({str(e["code"]).zfill(6): e.get("window_state_attention", {}).get("buy", np.nan) for e in d["stock_proxy_bank_telemetry"]})
    return f[f"f91_algo_trade_price_concentration__side_buy{SUF}"] / a.reindex(f.index)
t = pd.read_csv("z06_true_price.tsv", sep="\t", dtype={"code": str})
t["code"] = t["code"].str.zfill(6)
def conc(g):
    p = g.n.to_numpy(float); p = p / p.sum(); k = len(p)
    return 1.0 if k == 1 else min(max(1 + float(np.dot(p, np.log(p))) / math.log(k), 0.0), 1.0)
true = t.groupby("code").apply(conc)
z = pd.DataFrame(dict(orig=z06_from("orig"), masked=z06_from("masked"), true=true)).dropna()
r = z.rank()
print(json.dumps(dict(stocks=len(z),
    spearman_orig_true=float(r.orig.corr(r.true)), spearman_masked_true=float(r.masked.corr(r.true)),
    spearman_orig_masked=float(r.orig.corr(r.masked)),
    abs_diff_masked_true_quantiles=[float(q) for q in np.quantile((z.masked - z.true).abs(), [0.5, 0.9, 0.99])],
    abs_diff_orig_true_quantiles=[float(q) for q in np.quantile((z.orig - z.true).abs(), [0.5, 0.9, 0.99])]), indent=1))
