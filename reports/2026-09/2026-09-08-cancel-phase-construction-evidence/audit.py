"""Audit all saved stock-days and deterministic construction examples."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd


def ranks(x):
    return pd.Series(x).rank(method="average").to_numpy(copy=True)


def corr(x, y):
    x, y = np.asarray(x), np.asarray(y)
    ok = np.isfinite(x) & np.isfinite(y)
    a, b = ranks(x[ok]), ranks(y[ok])
    a -= a.mean()
    b -= b.mean()
    den = np.sqrt(np.dot(a, a) * np.dot(b, b))
    return float(np.dot(a, b) / den) if den else np.nan


def main():
    p = argparse.ArgumentParser()
    for name in ("raw", "assets", "src", "out"):
        p.add_argument("--" + name, type=Path, required=True)
    a = p.parse_args()
    manifest = json.loads((a.raw / "input-manifest.json").read_text())
    for item in manifest["files"]:
        assert hashlib.sha256((a.raw / item["path"]).read_bytes()).hexdigest() == item["sha256"]
    report = json.loads((a.assets / "report.json").read_text(encoding="utf-8"))
    columns = [f["column"] for f in report["factors"]]
    label = "ret_intraday_vwap_0944_0945_from_d1_0935_last"
    price = "price_d1_0935_last_raw"
    daily, groups, bounds = [], [], []
    max_ratio_error = 0.0
    total = 0
    ratio_rows = 0
    for date in report["dates"]:
        panel = pd.read_parquet(a.raw / f"panel/days/{date}/factors.parquet")
        labels = pd.read_parquet(a.raw / f"labels/intraday_labels/intraday_vwap_0944_0945_from_0935_v1/shards/date={date}.parquet")
        m = panel.merge(labels[["code", "date", label, price]], on=["code", "date"], validate="one_to_one", how="outer", indicator=True)
        assert m["_merge"].eq("both").all()
        x = m[columns].to_numpy()
        y = m[label].to_numpy()
        pr = m[price].to_numpy()
        ratio = np.divide(x[:, 12:16], x[:, :4], out=np.full_like(x[:, :4], np.nan), where=np.abs(x[:, :4]) > 1e-12)
        complete = np.isfinite(ratio).all(axis=1)
        max_ratio_error = max(max_ratio_error, float(np.max(np.ptp(ratio[complete], axis=1))))
        assert (ratio[complete] >= 0).all()
        ratio_rows += int(complete.sum())
        # sqrt(n(n-1))/N is recoverable; n/N and the distinct-order share are not.
        pair_mass_root = np.sqrt(ratio[:, 0])
        total += len(m)
        for j in (2, 10, 14, 21):
            ok = np.isfinite(x[:, j]) & np.isfinite(y) & np.isfinite(pair_mass_root) & np.isfinite(pr)
            v, ret, q, px = x[ok, j], y[ok], pair_mass_root[ok], pr[ok]
            g = np.ceil(ranks(v) / len(v) * 10).astype(int)
            daily.append(dict(date=date, factor=f"F{j+1:02}", n=len(v),
                              rank_with_pair_mass_root=corr(v, q), rank_with_anchor_price=corr(v, px),
                              rank_with_abs_forward_return=corr(v, np.abs(ret)),
                              rank_ic=corr(v, ret)))
            for group in range(1, 11):
                z = g == group
                groups.append(dict(date=date, factor=f"F{j+1:02}", group=group, n=int(z.sum()),
                                   pair_mass_root_mean=float(q[z].mean()), anchor_price_median=float(np.median(px[z])),
                                   abs_forward_return_bps=float(np.abs(ret[z]).mean()*10000),
                                   return_bps=float(ret[z].mean()*10000), negative_factor_fraction=float((v[z]<0).mean())))
        v = x[:, 21]
        finite = np.isfinite(v)
        # Positive Fourier weights imply F22 >= -1/(n-1).
        bounds.append(dict(date=date, finite=int(finite.sum()), negative=int((v[finite]<0).sum()),
                           below_minus_1_19=int((v[finite] < -1/19 - 1e-12).sum()),
                           below_minus_1_99=int((v[finite] < -1/99 - 1e-12).sum())))
    daily = pd.DataFrame(daily)
    groups = pd.DataFrame(groups)
    bounds = pd.DataFrame(bounds)
    assert len(report["dates"]) == 601 and total == 1719612
    assert max_ratio_error < 1e-12
    for j in (2, 10, 14, 21):
        factor = f"F{j+1:02}"
        expected = report["factors"][j]["stats"]["2024-2026Q2"]
        observed = daily.loc[daily.factor.eq(factor)]
        assert int(observed.n.sum()) == expected["paired"]
        assert abs(observed.rank_ic.mean() - expected["rank"]) < 1e-12
        np.testing.assert_allclose(groups.loc[groups.factor.eq(factor)].groupby("group").return_bps.mean(), expected["groups_bps"], atol=1e-10, rtol=0)
    sys.path.insert(0, str(a.src))
    from algobench.cancel_phase_factors import compute_cancel_phase_bank
    examples = []
    cases = [
        ("100 orders at age 3s, N=1000", np.full(100, 3000), 1000),
        ("100 orders at age 3s, N=2000", np.full(100, 3000), 2000),
        ("100 orders at age 3s plus 100 at age 3.25s, N=1000", np.r_[np.full(100, 3000), np.full(100, 3250)], 1000),
        ("100 orders split across ages 3s and 4s, N=1000", np.r_[np.full(50, 3000), np.full(50, 4000)], 1000),
    ]
    for name, ages, orders in cases:
        v = compute_cancel_phase_bank(lag_ns=ages.astype(np.int64)*1_000_000, order_index=np.arange(len(ages),dtype=np.int64), all_order_count=orders)
        examples.append(dict(case=name, constructed_matching_order_share=len(ages)/orders,
                             factors={f"F{i+1:02}": float(z) if np.isfinite(z) else None for i,z in enumerate(v)}))
    assert np.isclose(examples[0]["factors"]["F03"], examples[1]["factors"]["F03"])
    assert np.isclose(examples[0]["factors"]["F15"] / examples[1]["factors"]["F15"], 4)
    assert examples[2]["factors"]["F03"] < examples[0]["factors"]["F03"]
    a.out.mkdir(parents=True, exist_ok=True)
    daily.to_csv(a.out/"daily.csv", index=False)
    groups.to_csv(a.out/"groups.csv", index=False)
    bounds.to_csv(a.out/"negative-value-count-bounds.csv", index=False)
    result = dict(input_files_verified=len(manifest["files"]), stock_days=total, days=len(report["dates"]),
                  ratio_identity_rows=ratio_rows, ratio_max_cross_kernel_difference=max_ratio_error,
                  metrics=daily.groupby("factor").mean(numeric_only=True).to_dict(orient="index"),
                  groups=groups.groupby(["factor","group"]).mean(numeric_only=True).reset_index().to_dict(orient="records"),
                  negative_value_bounds=bounds.sum(numeric_only=True).to_dict(),
                  deterministic_examples=examples,
                  factor_business_revision="e4f11f94037461d26be50554cebed2b7938f181c",
                  source_file_sha256=hashlib.sha256((a.src/"algobench/cancel_phase_factors.py").read_bytes()).hexdigest(),
                  input_manifest_sha256=hashlib.sha256((a.raw/"input-manifest.json").read_bytes()).hexdigest())
    (a.out/"audit.json").write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False), encoding="utf-8")
    print(json.dumps({k:v for k,v in result.items() if k not in ("groups","deterministic_examples")},ensure_ascii=False,indent=2))
    print(json.dumps(examples,ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()
