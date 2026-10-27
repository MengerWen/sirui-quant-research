"""Compare registered Open5m outputs and publish column summaries only."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))


def compare_registered(reference, actual, columns, *, relative_tolerance=1e-12, bitwise=False):
    frames = []
    keys = ["date", "code"]
    for source in (reference, actual):
        if set(keys + list(columns)).difference(source.columns):
            raise ValueError("registered panel columns are missing")
        frame = source.loc[:, keys + list(columns)].copy()
        frame["date"] = frame.date.astype(str)
        frame["code"] = frame.code.astype(str).str.zfill(6)
        if frame.duplicated(keys).any():
            raise ValueError("duplicate stock-day keys")
        frames.append(frame.set_index(keys).sort_index())
    left, right = frames
    if left.empty or not left.index.equals(right.index):
        raise ValueError("stock-day keys differ or are empty")
    if not np.isfinite(relative_tolerance) or not 0 <= relative_tolerance <= 1e-12:
        raise ValueError("relative tolerance must be within the accepted 1e-12 bound")
    if bitwise and relative_tolerance != 0:
        raise ValueError('bitwise comparison requires zero tolerance')
    rows = []
    for column in columns:
        if bitwise and left[column].dtype != right[column].dtype:
            raise ValueError('registered panel dtype differs: ' + column)
        x = left[column].to_numpy(dtype=float)
        y = right[column].to_numpy(dtype=float)
        nx, ny = np.isnan(x), np.isnan(y)
        if np.isinf(x).any() or np.isinf(y).any():
            raise ValueError("registered panel values must be finite or NaN")
        paired = ~nx & ~ny
        exact = (nx & ny) | (paired & (x.view(np.uint64) == y.view(np.uint64) if bitwise else x == y))
        delta = np.abs(y[paired] - x[paired])
        within = delta <= relative_tolerance * np.abs(x[paired])
        accepted = exact.copy()
        if not bitwise:
            accepted[paired] |= within
        relative = delta[x[paired] != 0] / np.abs(x[paired][x[paired] != 0])
        correlation = None
        if paired.sum() > 1 and np.std(x[paired]) > 0 and np.std(y[paired]) > 0:
            correlation = float(np.corrcoef(x[paired], y[paired])[0, 1])
        rows.append(dict(column=column, stock_days=len(x), exact_cells=int(exact.sum()),
            accepted_cells=int(accepted.sum()), nan_mismatches=int((nx != ny).sum()),
            outside_tolerance_cells=int((~accepted).sum()),
            changed_stock_day_fraction=float((~exact).mean()), correlation=correlation,
            median_absolute_change=float(np.median(delta)) if len(delta) else None,
            max_absolute_change=float(delta.max()) if len(delta) else None,
            median_relative_change=float(np.median(relative)) if len(relative) else None,
            max_relative_change=float(relative.max()) if len(relative) else None,
            zero_reference_changed_cells=int(((x[paired] == 0) & (delta != 0)).sum())))
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--actual", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--relative-tolerance", type=float, default=1e-12)
    parser.add_argument("--statistics-only", action="store_true")
    args = parser.parse_args(argv)
    from algobench.formal_preregister_loader import load_count_proxy_registry
    from algobench.ml.artifacts import atomic_write_json, sha256_file
    registry_path = ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml"
    columns = list(load_count_proxy_registry(registry_path).factor_ids)
    rows = compare_registered(pd.read_parquet(args.reference, columns=["date", "code", *columns]),
        pd.read_parquet(args.actual, columns=["date", "code", *columns]), columns,
        relative_tolerance=args.relative_tolerance)
    args.output.mkdir(parents=True, exist_ok=False)
    pd.DataFrame(rows).to_csv(args.output / "columns.csv", index=False)
    summary = dict(schema_version="open5m-registered-panel-comparison-v1", reference=str(args.reference),
        actual=str(args.actual), registered_columns=len(columns), stock_days=rows[0]["stock_days"],
        relative_tolerance=args.relative_tolerance, nan_mismatches=sum(r["nan_mismatches"] for r in rows),
        outside_tolerance_cells=sum(r["outside_tolerance_cells"] for r in rows),
        exact_columns=sum(r["exact_cells"] == r["stock_days"] for r in rows),
        accepted_columns=sum(r["accepted_cells"] == r["stock_days"] for r in rows),
        hashes={"reference": sha256_file(args.reference), "actual": sha256_file(args.actual),
                "registry": sha256_file(registry_path)},
        statistics_only=args.statistics_only, raw_factor_values_written=False)
    summary["passed"] = summary["outside_tolerance_cells"] == 0
    atomic_write_json(args.output / "comparison.json", summary)
    print(json.dumps(summary), flush=True)
    return 0 if summary["passed"] or args.statistics_only else 1


if __name__ == "__main__":
    raise SystemExit(main())
