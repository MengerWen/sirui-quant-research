"""Read-only daily-bar extraction and exact-calendar precheck panel assembly."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import numpy as np
import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.grouped_calibration_precheck import FORBIDDEN, KERNELS, previous_dates, sha256, validate_panel
from algobench.cancel_lag_distribution import _offline_reference_config
from algobench.formal_reference import _read_l1_dataset
from algobench.paths import rqdata_batch_manifest_path


def positive_log(x):
    return np.log(x.where(x > 0))


def daily_features(bars, days, calendar, min_valid=10, window=20):
    bars = bars.copy()
    bars.date = pd.to_datetime(bars.date).dt.strftime("%Y-%m-%d")
    if bars.duplicated(["date", "code"]).any():
        raise ValueError("duplicate daily bar keys")
    output = []
    calendar = [d for d in calendar if d >= "2023-11-01" and d <= max(days)]
    for code, group in bars.groupby("code", sort=True):
        f = group.set_index("date").reindex(calendar)
        g = pd.DataFrame(index=f.index)
        g["log_prev_close"] = positive_log(f.prev_close)
        sources = {"log_trades_20d": positive_log(f.num_trades), "log_amount_20d": positive_log(f.total_turnover),
                   "range_20d": ((f.high - f.low) / f.prev_close).where(f.prev_close > 0),
                   "log_lots_per_trade_20d": positive_log(f.volume / f.num_trades.where(f.num_trades > 0) / 100)}
        for name, values in sources.items():
            roll = values.replace([np.inf, -np.inf], np.nan).rolling(window, min_periods=min_valid)
            g[name] = (roll.median() if name == "range_20d" else roll.mean()).shift(1)
            g[name + "__valid_days"] = values.replace([np.inf, -np.inf], np.nan).rolling(window, min_periods=1).count().shift(1)
        g = g.reindex(days)
        g["code"] = code
        output.append(g.reset_index(names="date"))
    return pd.concat(output, ignore_index=True)


def market_features(market, days, calendar):
    mapping = previous_dates(days, calendar)
    f = market.copy()
    f.date = pd.to_datetime(f.date).dt.strftime("%Y-%m-%d")
    f = f.set_index("date").reindex([d for d in calendar if "2023-11-01" <= d <= max(days)])
    out = pd.DataFrame(index=f.index)
    for name, values in {"log_trades": f.trades, "log_amount": f.amount, "log_range": f.med_range,
                         "log_gap": f.med_abs_gap, "log_lots": f.volume / f.trades / 100}.items():
        x = positive_log(values)
        out[name + "_t1"] = x
        out[name + "_mean5_t1"] = x.rolling(5, min_periods=5).mean()
    out = out.reindex([mapping[d] for d in days])
    out.index = days
    return out.reset_index(names="date")


def assemble_panel(l2, features, market, rq, instruments, mapping):
    f = l2.merge(features, on=["date", "code"], how="left", validate="one_to_one")
    f["rq_date"] = f.date.map(mapping)
    if not set(rq.rq_date).issubset(set(mapping.values())):
        raise ValueError("RQData dates are outside requested t-1 dates")
    # Unused descriptors with return-like names remain in raw vendor files only.
    rq = rq.drop(columns=[c for c in rq.columns if FORBIDDEN.search(str(c))])
    f = f.merge(rq, on=["rq_date", "code"], how="left", validate="many_to_one")
    f = f.merge(instruments[["code", "board_type"]].rename(columns={"board_type": "board"}),
                on="code", how="left", validate="many_to_one")
    f = f.merge(market, on="date", how="left", validate="many_to_one")
    f["log_specific_risk"] = positive_log(f.specific_risk)
    f["log_tick_move"] = f.log_specific_risk + f.log_prev_close - np.log(.01)
    f["log_price_above_5"] = np.maximum(f.log_prev_close - np.log(5), 0)
    f = f.drop(columns=["specific_risk"])
    for k in KERNELS:
        f["y_" + k] = positive_log(f[k + "__median"])
    validate_panel(f)
    for k in KERNELS:
        total = f[[k + "__" + name for name in ("positive_count", "zero_count", "missing_count")]].sum(axis=1)
        if (total != f.candidate_edge_count).any() if k in KERNELS[:3] else (total > f.candidate_edge_count).any():
            raise ValueError(f"count conservation failed: {k}")
    return f


def extract_inputs(run_root, reference_root):
    conf = _offline_reference_config(reference_root)
    instruments = _read_l1_dataset(conf, "instruments", required_columns=["code", "board_type"])
    calendar = _read_l1_dataset(conf, "trading_calendar", required_columns=["date"])
    folder = run_root / "inputs/instruments"
    folder.mkdir(parents=True, exist_ok=True)
    instruments.to_parquet(folder / "instruments.parquet", index=False)
    calendar.to_parquet(folder / "calendar.parquet", index=False)
    manifest = rqdata_batch_manifest_path(reference_root)
    (folder / "manifest.json").write_text(json.dumps({"accepted_manifest": str(manifest), "accepted_manifest_sha256": sha256(manifest),
        "snapshot_sha256": sha256(folder / "instruments.parquet"), "calendar_sha256": sha256(folder / "calendar.parquet")}, indent=2) + "\n")
    folder = run_root / "inputs/daily_bar"
    folder.mkdir(exist_ok=True)
    sql = 'SELECT date, code, prev_close, open, high, low, close, volume, total_turnover, num_trades FROM l1.daily_bar WHERE exchange="XSHE" AND code REGEXP "^[03][0-9]{5}$" AND date BETWEEN "2023-11-01" AND "2026-06-30" ORDER BY code, date;\n'
    market_sql = (ROOT / "reports/2026-10/2026-10-08-market-layer-precheck-evidence/szse_market_daily.sql").read_text(encoding="utf-8")
    for name, query in [("bars", sql), ("market", market_sql)]:
        (folder / (name + ".sql")).write_text(query)
        with (folder / (name + ".tsv")).open("wb") as sink:
            subprocess.run(["mysql", "--login-path=" + os.environ["SIRUI_DB_LOGIN_PATH"], "--batch", "-e", query], stdout=sink, check=True)
        f = pd.read_csv(folder / (name + ".tsv"), sep="\t", dtype={"code": str}, na_values=["NULL", "\\N"])
        f.to_parquet(folder / (name + ".parquet"), index=False)
    (folder / "manifest.json").write_text(json.dumps({p.name: sha256(p) for p in folder.iterdir() if p.is_file() and p.name != "manifest.json"}, indent=2) + "\n")


def build(run_root, days):
    calendar = pd.read_parquet(run_root / "inputs/instruments/calendar.parquet").date.tolist()
    l2 = pd.concat([pd.read_parquet(run_root / "l2/stock_day_medians" / f"date={d}.parquet") for d in days], ignore_index=True)
    columns = ["date", "code", "candidate_edge_count"] + [k + "__" + c for k in KERNELS for c in ["median", "positive_count", "zero_count", "missing_count"]]
    l2 = l2[columns]
    l2.code = l2.code.astype(str).str.zfill(6)
    mapping = previous_dates(days, calendar)
    rq = pd.concat([pd.read_parquet(run_root / "inputs/rq" / f"date={mapping[d]}/normalized.parquet") for d in days], ignore_index=True)
    bars = pd.read_parquet(run_root / "inputs/daily_bar/bars.parquet")
    bars.code = bars.code.astype(str).str.zfill(6)
    features = daily_features(bars, days, calendar)
    market = market_features(pd.read_parquet(run_root / "inputs/daily_bar/market.parquet"), days, calendar)
    panel = assemble_panel(l2, features, market, rq, pd.read_parquet(run_root / "inputs/instruments/instruments.parquet"), mapping)
    out = run_root / "panel"
    out.mkdir(exist_ok=True)
    panel.to_parquet(out / "precheck_panel.parquet", index=False)
    (out / "manifest.json").write_text(json.dumps({"stock_days": len(panel), "date_count": len(days), "sha256": sha256(out / "precheck_panel.parquet"),
        "missing_by_column": panel.isna().sum().to_dict(), "validations": {"unique_keys": True, "forbidden_fields_absent": True, "counts_conserved": True}}, indent=2) + "\n")
    return panel


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-root", type=Path, required=True)
    p.add_argument("--reference-root", type=Path)
    p.add_argument("--extract", action="store_true")
    p.add_argument("--days", nargs="+")
    args = p.parse_args()
    start = time.perf_counter()
    if args.extract:
        extract_inputs(args.run_root, args.reference_root)
    if args.days:
        build(args.run_root, args.days)
    print(json.dumps({"stage": "panel", "seconds": time.perf_counter() - start}))


if __name__ == "__main__":
    main()
