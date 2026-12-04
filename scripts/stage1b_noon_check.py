"""Independently check daily midranks, style projection, and selected baskets."""
import argparse
from pathlib import Path
import struct
import subprocess

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from stage1b_noon_summary import matrix


def read_rows(binary, values):
    raw = subprocess.check_output([str(binary)], input=struct.pack("<I", values.shape[1]) + values.tobytes())
    return {tuple(map(int, row[:5])): np.array(row[5:], dtype=float)
            for row in (line.split("\t") for line in raw.decode().splitlines())}


def design(values, ids):
    group = values[0, ids].astype(int)
    categories = np.unique(group)
    indicators = group[:, None] == categories
    return np.column_stack([indicators, values[1:5, ids].T])


def regress(regressors, y):
    fitted = np.linalg.lstsq(regressors, y, rcond=None)[0]
    return y - regressors @ fitted


def check(values, binary, label):
    rows = read_rows(binary, values)
    n = values.shape[1]
    eligible = np.flatnonzero(
        (values[0] >= 1) & np.isfinite(values[0:5]).all(axis=0) & np.isfinite(values[11]))
    target = 1e4 * (values[8] / values[5] - 1)
    pair_ids = eligible[np.isfinite(target[eligible])]
    if len(pair_ids) < 30:
        raise ValueError(f"{label} has fewer than 30 fully controlled stock outcomes")
    raw = rows[(0, 1, 0, 0, 1)]
    x_res = regress(design(values, eligible), values[11, eligible])
    y = target[pair_ids]
    y_res = regress(design(values, pair_ids), y)
    ic = spearmanr(values[11, pair_ids], y).statistic
    raw_scale = max(1e-12, abs(ic) * 1e-11)
    np.testing.assert_allclose(raw[:2], [len(eligible), len(pair_ids)])
    np.testing.assert_allclose(raw[2], ic, atol=raw_scale)
    residual = rows[(0, 2, 0, 0, 1)]
    r_ic = spearmanr(x_res[np.searchsorted(eligible, pair_ids)], y_res).statistic
    np.testing.assert_allclose(residual[2], r_ic, atol=3e-10)
    k = int(np.ceil(len(eligible) * 0.05))
    ids = eligible[np.argsort(x_res)[-k:]]
    return_bp = target[ids]
    present = np.isfinite(return_bp)
    np.testing.assert_allclose(residual[17:20], [present.sum(), k, k])
    covered = np.mean(return_bp[present]) - y.mean() if present.any() else np.nan
    np.testing.assert_allclose(residual[13], covered)
    assert (np.isfinite(residual[12])) == (present.sum() == k)
    liq = values[2, np.isfinite(values[2])]
    cutoff = np.sort(liq)[-((len(liq) + 2) // 3)]
    assert rows[(1, 0, 0, 0, 1)][0] == ((values[2] >= cutoff) & np.isfinite(values[11])).sum()
    print(f"{label}: stocks={n} paired={len(pair_ids)} raw_ic_error={abs(raw[2]-ic):.3g} "
          f"residual_ic_error={abs(residual[2]-r_ic):.3g} top5={k} valued={present.sum()}")


def synthetic():
    rng = np.random.default_rng(188)
    v = rng.normal(size=(19, 165))
    v[0] = rng.integers(1, 7, size=165)
    v[5:7] = 20 + rng.uniform(size=(2, 165))
    v[7:11] = v[5] * (1 + rng.normal(scale=.008, size=(4, 165)))
    v[11] = (10 * v[1] + 2 * v[4] + v[0] + rng.normal(size=165)).round(1)
    v[8] += .005 * v[11]
    v[8, ::9] = np.nan
    v[0, ::21] = np.nan
    v[2, ::25] = np.nan
    return v.astype("<f8")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--binary", required=True, type=Path)
    p.add_argument("--day-dir", type=Path)
    args = p.parse_args()
    check(synthetic(), args.binary, "synthetic")
    if args.day_dir:
        for day in ("2024-07-01", "2025-04-07", "2025-09-29"):
            f = pd.read_parquet(args.day_dir / (day + ".parquet"))
            check(matrix(f), args.binary, day)


if __name__ == "__main__":
    main()
