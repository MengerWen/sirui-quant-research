#!/usr/bin/env python3
"""Measure the standardized-label tail to choose the soft-compression knee c.

Label: VWAP([09:45, 09:46)) / VWAP([09:35, 09:36)) - 1 for XSHE ordinary A
shares on the formal L1 calendar.  A stock-day enters the regression sample
exactly when both minute VWAPs exist; suspension and minutes without trades
leave the label missing.  Entry limit seals only block one direction (a
limit-up seal blocks longs, a limit-down seal blocks shorts), so they stay in
the regression sample and are applied per direction at portfolio
construction.  Exit seals happen after the position is open and stay in the
sample with the exit-minute VWAP.

Each day is standardized with the project's robust same-day transform
(median, 1.4826 * MAD, IQR/std fallbacks) without clipping.  The soft
compression under study keeps |z| <= c and maps the excess to
sign(z) * (c + ln(1 + |z| - c)).
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Iterable, Sequence

import numpy as np
import pandas as pd

from algobench.anchors.l1_io import run_l1_query
from algobench.ml.preprocessing import minimum_cross_section_count, robust_transform_1d

ROOT = Path(__file__).resolve().parents[1]
FORMAL_START, FORMAL_END, FORMAL_DAYS = "2024-01-02", "2026-06-30", 601
ENTRY_WINDOW = ("09:35:00", "09:36:00")
EXIT_WINDOW = ("09:45:00", "09:46:00")
# SZSE A-share prices tick at 0.01 CNY; half a tick separates a limit-price
# print from the adjacent tradable price without float-equality fragility.
LIMIT_TOLERANCE = 0.005
NEW_LISTING_SESSIONS = 5
C_CANDIDATES = (2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 6.0, 8.0, 10.0)
ABS_Z_QUANTILES = (0.5, 0.75, 0.9, 0.95, 0.975, 0.99, 0.995, 0.999, 0.9999)
SIGNED_Z_QUANTILES = (0.0001, 0.001, 0.005, 0.01, 0.99, 0.995, 0.999, 0.9999)
HARD_CLIP = 10.0
ANNOTATIONS = (
    "long_blocked_at_entry", "short_blocked_at_entry",
    "exit_limit_up_sealed", "exit_limit_down_sealed", "limit_unknown", "new_listing",
)

DAY_COLUMNS = (
    "date", "code", "board_type", "special_type", "listed_date", "listing_session",
    "prev_close", "limit_up", "limit_down", "daily_volume",
    "entry_vwap", "entry_qty", "entry_trades", "entry_min", "entry_max",
    "exit_vwap", "exit_qty", "exit_trades", "exit_min", "exit_max",
    "duplicate_trade_keys", "ret", "suspended", "no_entry_trade", "no_exit_trade",
    *ANNOTATIONS,
)


def soft_compress(z: np.ndarray, c: float) -> np.ndarray:
    z = np.asarray(z, dtype=np.float64)
    magnitude = np.abs(z)
    excess = np.maximum(magnitude - c, 0.0)
    return np.where(magnitude <= c, z, np.sign(z) * (c + np.log1p(excess)))


def sql_reference(day: str) -> str:
    return f"""
SELECT i.code, i.board_type, i.special_type, i.listed_date, i.de_listed_date,
       b.prev_close, b.limit_up, b.limit_down, b.volume AS daily_volume
FROM l1.instrument_daily i
LEFT JOIN l1.daily_bar b
  ON b.date = i.date AND b.code = i.code AND b.exchange = 'XSHE'
WHERE i.date = '{day}' AND i.exchange = 'XSHE'
  AND LEFT(i.code, 1) IN ('0', '3') AND LENGTH(i.code) = 6
"""


def _window_aggregates(prefix: str, predicate: str) -> str:
    return (
        f"SUM(IF({predicate}, price * qty, 0)) AS {prefix}_notional, "
        f"SUM(IF({predicate}, qty, 0)) AS {prefix}_qty, "
        f"SUM(IF({predicate}, 1, 0)) AS {prefix}_trades, "
        f"MIN(IF({predicate}, price, NULL)) AS {prefix}_min, "
        f"MAX(IF({predicate}, price, NULL)) AS {prefix}_max"
    )


def sql_trades(day: str) -> str:
    entry = f"data_time >= '{day} {ENTRY_WINDOW[0]}' AND data_time < '{day} {ENTRY_WINDOW[1]}'"
    exit_ = f"data_time >= '{day} {EXIT_WINDOW[0]}' AND data_time < '{day} {EXIT_WINDOW[1]}'"
    return f"""
SELECT code, {_window_aggregates('entry', entry)}, {_window_aggregates('exit', exit_)},
       COUNT(*) - COUNT(DISTINCT channel_no, seq) AS duplicate_trade_keys
FROM l2.trade
WHERE date = '{day}' AND LEFT(code, 1) IN ('0', '3')
  AND (({entry}) OR ({exit_}))
  AND price > 0 AND qty > 0
GROUP BY code
"""


def sql_calendar() -> str:
    return (
        "SELECT date FROM l1.trading_days WHERE market = 'cn' "
        f"AND date <= '{FORMAL_END}' ORDER BY date"
    )


def _numeric(frame: pd.DataFrame, columns: Iterable[str]) -> None:
    for column in columns:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")


def assemble_day(day: str, reference: pd.DataFrame, trades: pd.DataFrame,
                 calendar: Sequence[str]) -> pd.DataFrame:
    """Join one day's reference rows with window aggregates and annotations."""
    ref = reference.copy()
    ref["code"] = ref["code"].astype(str).str.strip()
    listed = ref["listed_date"].fillna("").astype(str).str.slice(0, 10)
    delisted = ref["de_listed_date"].fillna("").astype(str).str.slice(0, 10)
    if listed.eq("").any():
        raise ValueError(f"{day}: instrument rows without listed_date")
    ref = ref.loc[listed.le(day) & (delisted.eq("") | delisted.ge(day))].copy()
    ref["listed_date"] = listed.loc[ref.index]
    if ref.empty or ref["code"].duplicated().any():
        raise ValueError(f"{day}: empty or duplicated XSHE universe")
    _numeric(ref, ("prev_close", "limit_up", "limit_down", "daily_volume"))

    trade = trades.copy()
    if trade.empty:
        trade = pd.DataFrame(columns=["code"])
    trade["code"] = trade["code"].astype(str).str.strip()
    if trade["code"].duplicated().any():
        raise ValueError(f"{day}: duplicated trade aggregates")
    _numeric(trade, [c for c in trade.columns if c != "code"])
    frame = ref.merge(trade, on="code", how="left", validate="one_to_one")

    def column(name: str, fill: object = np.nan) -> pd.Series:
        return frame[name] if name in frame else pd.Series(fill, index=frame.index)

    for prefix in ("entry", "exit"):
        qty = column(f"{prefix}_qty").fillna(0.0).astype(float)
        notional = column(f"{prefix}_notional").astype(float)
        frame[f"{prefix}_qty"] = qty
        frame[f"{prefix}_trades"] = column(f"{prefix}_trades", 0).fillna(0).astype("int64")
        for bound in ("min", "max"):
            frame[f"{prefix}_{bound}"] = column(f"{prefix}_{bound}").astype(float)
        frame[f"{prefix}_vwap"] = notional / qty.where(qty > 0)
        frame[f"no_{prefix}_trade"] = ~(qty > 0)
    frame["duplicate_trade_keys"] = column("duplicate_trade_keys", 0).fillna(0).astype("int64")
    frame["suspended"] = ~frame["daily_volume"].gt(0)
    valid = frame["entry_vwap"].gt(0) & frame["exit_vwap"].gt(0)
    frame["ret"] = (frame["exit_vwap"] / frame["entry_vwap"] - 1.0).where(valid)

    up, down = frame["limit_up"], frame["limit_down"]
    known = up.gt(0) & down.gt(0)
    frame["limit_unknown"] = ~known
    # A minute is sealed when every print sits on the limit price.
    frame["long_blocked_at_entry"] = known & frame["entry_min"].ge(up - LIMIT_TOLERANCE)
    frame["short_blocked_at_entry"] = known & frame["entry_max"].le(down + LIMIT_TOLERANCE)
    frame["exit_limit_up_sealed"] = known & frame["exit_min"].ge(up - LIMIT_TOLERANCE)
    frame["exit_limit_down_sealed"] = known & frame["exit_max"].le(down + LIMIT_TOLERANCE)

    sessions = np.asarray(sorted(calendar))
    if day not in set(sessions):
        raise ValueError(f"{day}: outside the L1 calendar")
    day_pos = int(np.searchsorted(sessions, day))
    listed_dates = frame["listed_date"].to_numpy(str)
    listed_pos = np.searchsorted(sessions, listed_dates)
    # Listings before the calendar's first session only have a lower bound on
    # their session count, and are old by construction.
    before_calendar = listed_dates < sessions[0]
    frame["listing_session"] = np.where(before_calendar, -1, day_pos - listed_pos + 1)
    frame["new_listing"] = ~before_calendar & frame["listing_session"].le(NEW_LISTING_SESSIONS)
    frame["date"] = day
    return frame.loc[:, list(DAY_COLUMNS)].sort_values("code", kind="mergesort").reset_index(drop=True)


def standardize(frame: pd.DataFrame) -> pd.DataFrame:
    """Return labelled rows with same-day robust z; days below the size floor are dropped."""
    parts = []
    for _, rows in frame.groupby("date", sort=True):
        kept = rows.loc[rows["ret"].notna(), ["date", "code", "ret", *ANNOTATIONS]]
        result = robust_transform_1d(
            kept["ret"].to_numpy(float),
            min_finite_count=minimum_cross_section_count(len(rows)),
            clip=None,
            constant_is_invalid=True,
        )
        if result.telemetry.insufficient_flag:
            continue
        parts.append(kept.assign(z=result.values, center=result.telemetry.center,
                                 scale=result.telemetry.scale,
                                 scale_source=result.telemetry.scale_source))
    columns = ["date", "code", "ret", *ANNOTATIONS, "z", "center", "scale", "scale_source"]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=columns)


def _quantiles(values: np.ndarray, probabilities: Sequence[float]) -> dict[str, float]:
    points = np.quantile(values, probabilities) if values.size else [math.nan] * len(probabilities)
    return {f"{p:g}": float(v) for p, v in zip(probabilities, points)}


def _distribution(values: np.ndarray) -> dict[str, float]:
    return _quantiles(values, (0.0, 0.05, 0.25, 0.5, 0.75, 0.95, 1.0))


def _energy_share(z: np.ndarray, mask: np.ndarray) -> float:
    total = float(np.sum(z * z))
    return float(np.sum(z[mask] ** 2) / total) if total > 0 else math.nan


def _top_share(z: np.ndarray, fraction: float) -> float:
    energy = np.sort(z * z)[::-1]
    k = max(1, int(math.ceil(fraction * energy.size)))
    total = float(energy.sum())
    return float(energy[:k].sum() / total) if total > 0 else math.nan


def summarize(frame: pd.DataFrame, standardized: pd.DataFrame) -> dict[str, object]:
    z = standardized["z"].to_numpy(float)
    abs_z = np.abs(z)
    by_day = standardized.groupby("date", sort=True)
    day_p99 = by_day["z"].apply(lambda s: float(np.quantile(np.abs(s), 0.99)))
    year = standardized["date"].str.slice(0, 4)
    per_year = {
        y: {"rows": int(m.sum()), "abs_z_p99": float(np.quantile(abs_z[m], 0.99)),
            "abs_z_p995": float(np.quantile(abs_z[m], 0.995))}
        for y in sorted(year.unique()) for m in [year.eq(y).to_numpy()]
    }
    candidates = []
    for c in C_CANDIDATES:
        over = abs_z > c
        compressed = soft_compress(z, c)
        day_rate = by_day["z"].apply(lambda s, c=c: float(np.mean(np.abs(s) > c)))
        candidates.append({
            "c": c,
            "rows_compressed_rate": float(over.mean()),
            "rows_compressed": int(over.sum()),
            "days_with_compression_rate": float(day_rate.gt(0).mean()),
            "daily_compressed_rate": _distribution(day_rate.to_numpy(float)),
            "raw_energy_share_above_c": _energy_share(z, over),
            "compressed_energy_share_above_c": _energy_share(compressed, over),
            "compressed_top1pct_energy_share": _top_share(compressed, 0.01),
            "compressed_max_abs": float(np.max(np.abs(compressed))),
        })
    tail = abs_z > np.quantile(abs_z, 0.99)
    labelled = frame["ret"].notna()
    return {
        "universe_rows": int(len(frame)),
        "missing_label": {
            "suspended": int(frame["suspended"].sum()),
            "no_entry_trade_not_suspended": int((frame["no_entry_trade"] & ~frame["suspended"]).sum()),
            "no_exit_trade_only": int((frame["no_exit_trade"] & ~frame["no_entry_trade"]).sum()),
            "total": int((~labelled).sum()),
        },
        "labelled_annotations": {a: int((labelled & frame[a]).sum()) for a in ANNOTATIONS},
        "duplicate_trade_keys": int(frame["duplicate_trade_keys"].sum()),
        "sample_rows": int(len(standardized)),
        "days": int(standardized["date"].nunique()),
        "days_below_size_floor": sorted(set(frame["date"]) - set(standardized["date"])),
        "scale_source_days": {
            str(k): int(v) for k, v in
            by_day["scale_source"].first().value_counts().sort_index().items()},
        "daily_raw_return_scale": _distribution(by_day["scale"].first().to_numpy(float)),
        "raw_return_quantiles": _quantiles(
            standardized["ret"].to_numpy(float), (0.0001, 0.001, 0.01, 0.5, 0.99, 0.999, 0.9999)),
        "abs_z_quantiles": _quantiles(abs_z, ABS_Z_QUANTILES),
        "abs_z_max": float(abs_z.max()),
        "signed_z_quantiles": _quantiles(z, SIGNED_Z_QUANTILES),
        "positive_share_of_abs_z_above_3": float(np.sum(z > 3) / max(int(np.sum(abs_z > 3)), 1)),
        "daily_abs_z_p99": _distribution(day_p99.to_numpy(float)),
        "per_year": per_year,
        "top1pct_rows": int(tail.sum()),
        "top1pct_annotation_rates": {
            a: float(standardized.loc[tail, a].astype(bool).mean()) for a in ANNOTATIONS},
        "raw_top1pct_energy_share": _top_share(z, 0.01),
        "hard_clip_10_rate": float(np.mean(abs_z > HARD_CLIP)),
        "c_candidates": candidates,
    }


def _atomic_json(path: Path, payload: object) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=True))
    os.replace(tmp, path)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git(*args: str) -> str:
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()


def _extract_day(day: str, calendar: Sequence[str], out: Path, retries: int = 3) -> None:
    for attempt in range(1, retries + 1):
        try:
            reference = run_l1_query(sql_reference(day), database="l1")
            trades = run_l1_query(sql_trades(day), database="l2")
            frame = assemble_day(day, reference, trades, calendar)
            tmp = out.with_suffix(".parquet.tmp")
            frame.to_parquet(tmp, index=False)
            os.replace(tmp, out)
            return
        except Exception:
            if attempt == retries:
                raise
            time.sleep(10 * attempt)


def run(out_root: Path, workers: int) -> dict[str, object]:
    started = time.perf_counter()
    revision = _git("rev-parse", "HEAD")
    if _git("status", "--porcelain=v1"):
        raise SystemExit("business runs require a clean checkout")
    days_dir = out_root / "days"
    days_dir.mkdir(parents=True, exist_ok=True)
    calendar = run_l1_query(sql_calendar(), database="l1")["date"].astype(str).str.slice(0, 10).tolist()
    dates = [d for d in calendar if FORMAL_START <= d <= FORMAL_END]
    if len(dates) != FORMAL_DAYS:
        raise SystemExit(f"formal calendar has {len(dates)} days, expected {FORMAL_DAYS}")
    pending = [d for d in dates if not (days_dir / f"{d}.parquet").exists()]
    progress = out_root / "progress.json"
    done = len(dates) - len(pending)
    _atomic_json(progress, {"phase": "extract", "completed_days": done, "total_days": len(dates)})
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_extract_day, d, calendar, days_dir / f"{d}.parquet"): d
                   for d in pending}
        for future in as_completed(futures):
            future.result()
            done += 1
            _atomic_json(progress, {"phase": "extract", "completed_days": done,
                                    "total_days": len(dates), "last_date": futures[future],
                                    "elapsed_seconds": time.perf_counter() - started})
            print(f"day={futures[future]} completed={done}/{len(dates)}", flush=True)
    extract_seconds = time.perf_counter() - started
    frame = pd.concat([pd.read_parquet(days_dir / f"{d}.parquet") for d in dates], ignore_index=True)
    if frame.duplicated(["date", "code"]).any() or sorted(frame["date"].unique()) != dates:
        raise SystemExit("stock-day panel keys are incomplete or duplicated")
    panel = out_root / "label_panel.parquet"
    frame.to_parquet(panel, index=False)
    _atomic_json(progress, {"phase": "summarize", "completed_days": len(dates), "total_days": len(dates)})
    standardized = standardize(frame)
    standardized_path = out_root / "standardized_labels.parquet"
    standardized.to_parquet(standardized_path, index=False)
    result = {
        "status": "success",
        "business_revision": revision,
        "script_sha256": _sha256(Path(__file__)),
        "label": "VWAP[09:45,09:46) / VWAP[09:35,09:36) - 1; missing when either minute has no trade",
        "universe": "XSHE ordinary A shares (codes 0*/3*), listed_date <= d <= de_listed_date",
        "sample": "every stock-day with both minute VWAPs; entry and exit seals are annotations",
        "dates": {"first": dates[0], "last": dates[-1], "count": len(dates)},
        "standardization": "same-day median / (1.4826*MAD), IQR/std fallback, no clip; "
                           "min count max(1000, ceil(0.5 * universe rows))",
        "soft_compression": "|z|<=c: z; else sign(z)*(c+ln(1+|z|-c))",
        "limit_tolerance": LIMIT_TOLERANCE,
        "new_listing_sessions": NEW_LISTING_SESSIONS,
        "panel": {"path": str(panel), "sha256": _sha256(panel), "rows": int(len(frame))},
        "standardized": {"path": str(standardized_path), "sha256": _sha256(standardized_path),
                         "rows": int(len(standardized))},
        **summarize(frame, standardized),
        "extract_seconds": extract_seconds,
        "wall_seconds": time.perf_counter() - started,
    }
    _atomic_json(out_root / "result.json", result)
    _atomic_json(progress, {"phase": "complete", "completed_days": len(dates), "total_days": len(dates)})
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-root", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)
    result = run(args.out_root, args.workers)
    print(json.dumps({k: result[k] for k in ("status", "business_revision", "dates", "wall_seconds")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
