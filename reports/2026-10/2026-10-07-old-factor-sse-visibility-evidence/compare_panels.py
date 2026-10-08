"""Column-by-column agreement of old-factor daily panels (stock-day values only)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

KEYS = ("date", "code")


def load(root: Path, day: str) -> pd.DataFrame:
    path = root / "panel_win0930_0935" / "shards" / f"date={day}.parquet"
    frame = pd.read_parquet(path)
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    frame["date"] = frame["date"].astype(str)
    if frame.duplicated(list(KEYS)).any():
        raise ValueError(f"duplicate stock-day keys in {path}")
    return frame.set_index(list(KEYS)).sort_index()


def compare(left: pd.DataFrame, right: pd.DataFrame, columns) -> pd.DataFrame:
    rows = []
    for column in columns:
        a, b = left[column].to_numpy(float), right[column].to_numpy(float)
        both = np.isfinite(a) & np.isfinite(b)
        equal = (np.isclose(a, b, rtol=0, atol=1e-12) & both) | (~np.isfinite(a) & ~np.isfinite(b))
        if both.sum() > 2 and np.nanstd(a[both]) > 0 and np.nanstd(b[both]) > 0:
            spearman = pd.Series(a[both]).rank().corr(pd.Series(b[both]).rank())
            pearson = float(np.corrcoef(a[both], b[both])[0, 1])
        else:
            spearman = pearson = np.nan
        rows.append(dict(column=column, stocks=len(a), finite_both=int(both.sum()),
                         nan_mismatch=int(np.sum(np.isfinite(a) != np.isfinite(b))),
                         equal_share=float(equal.mean()), spearman=float(spearman), pearson=pearson,
                         left_constant=bool(both.any() and np.nanstd(a[both]) == 0),
                         right_constant=bool(both.any() and np.nanstd(b[both]) == 0)))
    return pd.DataFrame(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True)
    parser.add_argument("--original", type=Path, required=True)
    parser.add_argument("--masked", type=Path, required=True)
    parser.add_argument("--production", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    original, masked = load(args.original, args.date), load(args.masked, args.date)
    if not original.index.equals(masked.index):
        raise ValueError("original and masked panels cover different stock-days")
    columns = [c for c in original.columns if c in masked.columns
               and pd.api.types.is_numeric_dtype(original[c]) and pd.api.types.is_numeric_dtype(masked[c])]
    table = compare(original, masked, columns).assign(date=args.date, comparison="original_vs_masked")
    summary = dict(date=args.date, stocks=len(original), columns=len(columns))
    if args.production is not None:
        production = load(args.production, args.date).reindex(original.index)
        shared = [c for c in columns if c in production.columns]
        check = compare(production, original, shared)
        summary.update(production_columns=len(shared),
                       production_equal_columns=int((check.equal_share == 1).sum()),
                       production_min_equal_share=float(check.equal_share.min()))
        table = pd.concat([table, check.assign(date=args.date, comparison="production_vs_original")])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(args.output, index=False)
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
