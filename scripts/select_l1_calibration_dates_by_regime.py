#!/usr/bin/env python3
"""Select 200 calibration dates from company L1 market-state evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from typing import Mapping, Sequence

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans

from algobench.anchors import l1_io

try:
    import resource
except ModuleNotFoundError:  # pragma: no cover - Windows development host
    resource = None


SCHEMA_VERSION = "l1-market-regime-calibration-date-selection-v1"
TARGET_START = "2024-01-02"
TARGET_END = "2026-06-30"
WARMUP_START = "2023-09-01"
EXPECTED_DATE_COUNT = 601
EXPECTED_YEAR_COUNTS = {"2024": 242, "2025": 243, "2026": 116}
SELECTION_FRACTION = 1.0 / 3.0
SELECTION_SEED = "sirui-l1-calibration-regime-selection-v1"

STATE_FEATURES = (
    "trend_20",
    "volatility_20",
    "liquidity_5_60",
    "breadth_5",
    "dispersion_5",
    "intraday_range_5",
)
STATE_DIMENSIONS = ("trend", "volatility", "liquidity", "breadth")
STATE_LABELS = ("low", "middle", "high")
PRIMARY_STATE_PAIRS = (
    ("trend", "volatility"),
    ("liquidity", "breadth"),
    ("trend", "liquidity"),
    ("volatility", "breadth"),
)
REPRESENTATIVE_FEATURES = (
    "liquidity_5_60",
    "breadth_5",
    "dispersion_5",
    "intraday_range_5",
)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _date(value: str) -> str:
    text = str(value)
    if not _DATE_RE.fullmatch(text):
        raise ValueError(f"invalid ISO date: {value!r}")
    return text


def sql_daily_market_metrics(*, start: str, end: str) -> str:
    """Return one aggregate L1 row per date for the Shenzhen A-share market."""

    start_day = _date(start)
    end_day = _date(end)
    valid = "volume > 0 AND prev_close > 0 AND close > 0"
    stock_filter = (
        "order_book_id REGEXP '^(000|001|002|003|300|301)[0-9]{3}[.]XSHE$'"
    )
    return (
        "SELECT `date`, COUNT(*) AS stock_rows, "
        f"SUM(IF({valid}, 1, 0)) AS valid_stock_count, "
        f"AVG(IF({valid}, close / prev_close - 1.0, NULL)) AS ew_return, "
        f"AVG(IF({valid}, IF(close > prev_close, 1.0, 0.0), NULL)) AS advance_share, "
        f"STDDEV_POP(IF({valid}, close / prev_close - 1.0, NULL)) AS return_dispersion, "
        f"AVG(IF({valid} AND high >= low, (high - low) / prev_close, NULL)) "
        "AS mean_intraday_range, "
        "SUM(IF(volume > 0, COALESCE(total_turnover, 0.0), 0.0)) AS total_turnover, "
        "SUM(IF(volume > 0, COALESCE(num_trades, 0), 0)) AS total_num_trades, "
        "SUM(IF(volume > 0, volume, 0)) AS total_volume "
        "FROM daily_bar "
        "WHERE exchange = 'XSHE' "
        f"AND {stock_filter} "
        f"AND `date` BETWEEN '{start_day}' AND '{end_day}' "
        "GROUP BY `date` ORDER BY `date`"
    )


def hamilton_quotas(counts: Mapping[str, int], *, target: int) -> dict[str, int]:
    """Allocate an exact target in proportion to integer stratum sizes."""

    clean = {str(key): int(value) for key, value in counts.items()}
    if not clean or any(value < 0 for value in clean.values()):
        raise ValueError("quota counts must be non-empty and non-negative")
    total = sum(clean.values())
    if total <= 0 or target < 0 or target > total:
        raise ValueError("quota target must be between zero and the population size")
    exact = {key: target * value / total for key, value in clean.items()}
    result = {key: int(math.floor(value)) for key, value in exact.items()}
    remainder = target - sum(result.values())
    order = sorted(clean, key=lambda key: (-(exact[key] - result[key]), key))
    for key in order[:remainder]:
        result[key] += 1
    return dict(sorted(result.items()))


def _numeric_metrics(raw: pd.DataFrame) -> pd.DataFrame:
    required = {
        "date",
        "stock_rows",
        "valid_stock_count",
        "ew_return",
        "advance_share",
        "return_dispersion",
        "mean_intraday_range",
        "total_turnover",
        "total_num_trades",
        "total_volume",
    }
    missing = sorted(required.difference(raw.columns))
    if missing:
        raise ValueError(f"L1 daily market metrics missing columns: {missing}")
    frame = raw.loc[:, sorted(required)].copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    if frame["date"].isna().any():
        raise ValueError("L1 daily market metrics contain invalid dates")
    if frame["date"].duplicated().any():
        raise ValueError("L1 daily market metrics contain duplicate dates")
    numeric = sorted(required.difference({"date"}))
    for column in numeric:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    if not np.isfinite(frame[numeric].to_numpy(float)).all():
        raise ValueError("L1 daily market metrics contain non-finite values")
    if (frame[["stock_rows", "valid_stock_count", "total_turnover", "total_num_trades", "total_volume"]] < 0).any().any():
        raise ValueError("L1 daily market metrics contain negative counts or activity")
    if not frame["advance_share"].between(0.0, 1.0).all():
        raise ValueError("advance_share must be in [0, 1]")
    if (frame["ew_return"] <= -1.0).any():
        raise ValueError("equal-weight daily return must be greater than -1")
    return frame.sort_values("date", kind="mergesort").reset_index(drop=True)


def _state_labels(values: pd.Series) -> tuple[pd.Series, dict[str, float]]:
    array = values.to_numpy(float)
    lower, upper = np.quantile(array, [1.0 / 3.0, 2.0 / 3.0], method="linear")
    labels = np.where(array <= lower, STATE_LABELS[0], np.where(array <= upper, STATE_LABELS[1], STATE_LABELS[2]))
    return pd.Series(labels, index=values.index, dtype="string"), {
        "lower_upper_boundary": float(lower),
        "middle_upper_boundary": float(upper),
    }


def derive_regime_features(
    raw: pd.DataFrame, *, target_start: str = TARGET_START, target_end: str = TARGET_END
) -> pd.DataFrame:
    """Derive market-state features using observations available by prior close."""

    frame = _numeric_metrics(raw)
    lag_return = frame["ew_return"].shift(1)
    lag_breadth = frame["advance_share"].shift(1)
    lag_dispersion = frame["return_dispersion"].shift(1)
    lag_range = frame["mean_intraday_range"].shift(1)
    log_amount = np.log(frame["total_turnover"].where(frame["total_turnover"] > 0)).shift(1)
    log_trades = np.log(frame["total_num_trades"].where(frame["total_num_trades"] > 0)).shift(1)

    frame["trend_20"] = np.log1p(lag_return).rolling(20, min_periods=20).sum()
    frame["volatility_20"] = lag_return.rolling(20, min_periods=20).std(ddof=0) * math.sqrt(252.0)
    amount_5 = log_amount.rolling(5, min_periods=5).mean()
    amount_60 = log_amount.rolling(60, min_periods=60).mean()
    trades_5 = log_trades.rolling(5, min_periods=5).mean()
    trades_60 = log_trades.rolling(60, min_periods=60).mean()
    frame["liquidity_5_60"] = 0.5 * ((amount_5 - amount_60) + (trades_5 - trades_60))
    frame["breadth_5"] = lag_breadth.rolling(5, min_periods=5).mean()
    frame["dispersion_5"] = lag_dispersion.rolling(5, min_periods=5).mean()
    frame["intraday_range_5"] = lag_range.rolling(5, min_periods=5).mean()

    start = pd.Timestamp(_date(target_start))
    end = pd.Timestamp(_date(target_end))
    selected = frame.loc[frame["date"].between(start, end)].copy()
    if selected.empty:
        raise ValueError("target date window contains no L1 market metrics")
    if selected[list(STATE_FEATURES)].isna().any().any():
        bad = selected.loc[selected[list(STATE_FEATURES)].isna().any(axis=1), "date"]
        raise ValueError(f"market-state warmup is incomplete for target dates: {bad.dt.strftime('%Y-%m-%d').tolist()[:5]}")
    selected["date"] = selected["date"].dt.strftime("%Y-%m-%d")
    stamps = pd.to_datetime(selected["date"])
    selected["year"] = stamps.dt.year.astype(str)
    selected["quarter"] = stamps.dt.to_period("Q").astype(str)
    selected["month"] = stamps.dt.to_period("M").astype(str)

    thresholds: dict[str, dict[str, float]] = {}
    mapping = {
        "trend": "trend_20",
        "volatility": "volatility_20",
        "liquidity": "liquidity_5_60",
        "breadth": "breadth_5",
    }
    for dimension, column in mapping.items():
        labels, boundary = _state_labels(selected[column])
        selected[f"{dimension}_state"] = labels
        thresholds[dimension] = {"feature": column, **boundary}
    selected.attrs["state_thresholds"] = thresholds
    return selected.reset_index(drop=True)


def _month_quotas(features: pd.DataFrame, quarter_quotas: Mapping[str, int]) -> dict[str, int]:
    result: dict[str, int] = {}
    for quarter, part in features.groupby("quarter", sort=True):
        counts = part.groupby("month", sort=True).size().astype(int).to_dict()
        result.update(hamilton_quotas(counts, target=int(quarter_quotas[str(quarter)])))
    return dict(sorted(result.items()))


def _hash_cost(day: str) -> float:
    digest = hashlib.sha256(f"{SELECTION_SEED}|{day}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") / float(2**64 - 1)


def _representative_indices(part: pd.DataFrame, *, count: int, label: str) -> list[int]:
    if count < 0 or count > len(part):
        raise ValueError("representative count must fit the stratum")
    if count == 0:
        return []
    if count == len(part):
        return part.index.astype(int).tolist()
    values = part.loc[:, REPRESENTATIVE_FEATURES].to_numpy(float)
    means = values.mean(axis=0)
    scales = values.std(axis=0, ddof=0)
    values = (values - means) / np.where(scales > 0, scales, 1.0)
    ordinal = pd.to_datetime(part["date"]).map(pd.Timestamp.toordinal).to_numpy(float)
    ordinal = (ordinal - ordinal.mean()) / (ordinal.std(ddof=0) or 1.0)
    matrix = np.column_stack([values, 0.35 * ordinal])
    seed = int.from_bytes(
        hashlib.sha256(f"{SELECTION_SEED}|{label}".encode("utf-8")).digest()[:4],
        "big",
    )
    model = KMeans(n_clusters=count, random_state=seed, n_init=20, algorithm="lloyd")
    cluster = model.fit_predict(matrix)
    chosen: list[int] = []
    for cluster_id in range(count):
        positions = np.flatnonzero(cluster == cluster_id)
        distances = np.sum(
            (matrix[positions] - model.cluster_centers_[cluster_id]) ** 2, axis=1
        )
        best_distance = float(np.min(distances))
        tied = positions[np.isclose(distances, best_distance, rtol=0.0, atol=1e-12)]
        best_position = min(
            tied.tolist(),
            key=lambda position: (_hash_cost(str(part.iloc[position]["date"])), str(part.iloc[position]["date"])),
        )
        chosen.append(int(part.index[best_position]))
    return sorted(chosen)


def select_market_regime_dates(
    features: pd.DataFrame, *, target_count: int | None = None
) -> dict[str, object]:
    """Choose a time-balanced subset whose L1 state mix matches the population."""

    frame = features.copy().sort_values("date", kind="mergesort").reset_index(drop=True)
    required = {"date", "quarter", "month", *STATE_FEATURES}
    required.update(f"{dimension}_state" for dimension in STATE_DIMENSIONS)
    missing = sorted(required.difference(frame.columns))
    if missing:
        raise ValueError(f"market-state feature frame missing columns: {missing}")
    if frame["date"].duplicated().any():
        raise ValueError("market-state feature frame contains duplicate dates")
    population = len(frame)
    target = int(math.floor(population * SELECTION_FRACTION)) if target_count is None else int(target_count)
    if target <= 0 or target > population:
        raise ValueError("target_count must be in [1, population]")

    quarter_counts = frame.groupby("quarter", sort=True).size().astype(int).to_dict()
    quarter_quotas = hamilton_quotas(quarter_counts, target=target)
    month_quotas = _month_quotas(frame, quarter_quotas)
    chosen_indices: list[int] = []
    stratum_quotas: dict[str, int] = {}
    for month, month_part in frame.groupby("month", sort=True):
        quota = month_quotas[str(month)]
        grouped = month_part.groupby(
            ["trend_state", "volatility_state"], sort=True, observed=True
        )
        counts = {
            f"{trend}|{volatility}": len(part)
            for (trend, volatility), part in grouped
        }
        quotas = hamilton_quotas(counts, target=quota)
        for (trend, volatility), part in grouped:
            key = f"{trend}|{volatility}"
            stratum = f"{month}|trend={trend}|volatility={volatility}"
            stratum_quotas[stratum] = quotas[key]
            chosen_indices.extend(
                _representative_indices(part, count=quotas[key], label=stratum)
            )

    selected = frame.loc[sorted(set(chosen_indices))].sort_values(
        "date", kind="mergesort"
    ).reset_index(drop=True)
    if len(selected) != target:
        raise RuntimeError(f"selector produced {len(selected)} dates, expected {target}")

    if selected.groupby("quarter").size().astype(int).to_dict() != quarter_quotas:
        raise RuntimeError("selected quarter counts do not match frozen quotas")
    if selected.groupby("month").size().astype(int).to_dict() != month_quotas:
        raise RuntimeError("selected month counts do not match frozen quotas")

    audit: dict[str, object] = {}
    for dimension in STATE_DIMENSIONS:
        column = f"{dimension}_state"
        audit[dimension] = {
            "population": frame[column].value_counts(sort=False).sort_index().astype(int).to_dict(),
            "selected": selected[column].value_counts(sort=False).sort_index().astype(int).to_dict(),
        }
        if set(audit[dimension]["population"]) != set(audit[dimension]["selected"]):
            raise RuntimeError(f"selected dates do not cover every {dimension} state")
    pair_coverage: dict[str, object] = {}
    for left, right in PRIMARY_STATE_PAIRS:
        columns = [f"{left}_state", f"{right}_state"]
        population_pairs = {
            "|".join(map(str, key)): int(value)
            for key, value in frame.groupby(columns, observed=True).size().sort_index().items()
        }
        selected_pairs = {
            "|".join(map(str, key)): int(value)
            for key, value in selected.groupby(columns, observed=True).size().sort_index().items()
        }
        missing_pairs = sorted(
            key for key, value in population_pairs.items() if value >= 3 and key not in selected_pairs
        )
        if missing_pairs:
            raise RuntimeError(
                f"selected dates miss recurring {left}+{right} states: {missing_pairs}"
            )
        pair_coverage[f"{left}+{right}"] = {
            "population": population_pairs,
            "selected": selected_pairs,
            "missing_recurring_states": missing_pairs,
        }
    rows_for_json = selected.loc[
        :, ["date", "year", "quarter", "month", *STATE_FEATURES, *(f"{d}_state" for d in STATE_DIMENSIONS)]
    ].to_dict("records")
    return {
        "schema_version": SCHEMA_VERSION,
        "selection_method": "quarter-month-balanced-trend-volatility-strata-kmeans-medoids-v1",
        "selection_seed": SELECTION_SEED,
        "population_date_count": population,
        "target_count": target,
        "quarter_quotas": quarter_quotas,
        "month_quotas": month_quotas,
        "state_thresholds": features.attrs.get("state_thresholds", {}),
        "state_coverage": audit,
        "pair_state_coverage": pair_coverage,
        "stratum_quotas": dict(sorted(stratum_quotas.items())),
        "selected_dates": selected["date"].tolist(),
        "selected_rows": rows_for_json,
    }


def _atomic_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _atomic_parquet(path: Path, frame: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        frame.to_parquet(temporary, index=False)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _atomic_csv(path: Path, frame: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    os.close(descriptor)
    temporary = Path(name)
    try:
        frame.to_csv(temporary, index=False, lineterminator="\n")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _git_head() -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


def _progress(path: Path, *, stage: str, completed: int, total: int) -> None:
    _atomic_json(
        path,
        {
            "schema_version": "l1-market-regime-selection-progress-v1",
            "stage": stage,
            "completed": int(completed),
            "total": int(total),
            "updated_unix_seconds": time.time(),
        },
    )


def _calendar_dates(raw: pd.DataFrame) -> list[str]:
    if "date" not in raw.columns:
        raise ValueError("L1 trading calendar query is missing date")
    dates = sorted({str(value) for value in raw["date"].dropna()})
    if not dates or any(not _DATE_RE.fullmatch(day) for day in dates):
        raise ValueError("L1 trading calendar returned invalid dates")
    return dates


def run(args: argparse.Namespace) -> dict[str, object]:
    started = time.monotonic()
    output_root = Path(args.output_root)
    scratch_root = Path(args.scratch_root)
    progress_path = Path(args.progress_path)
    output_root.mkdir(parents=True, exist_ok=True)
    scratch_root.mkdir(parents=True, exist_ok=True)
    actual_revision = _git_head()
    if args.expected_revision and actual_revision != args.expected_revision:
        raise RuntimeError(
            f"running revision mismatch: expected={args.expected_revision}, actual={actual_revision}"
        )
    _progress(progress_path, stage="querying_l1", completed=0, total=3)

    calendar_raw = l1_io.run_l1_query(
        l1_io.sql_trading_days(start=args.start_date, end=args.end_date), timeout_s=args.query_timeout
    )
    calendar = _calendar_dates(calendar_raw)
    year_counts = pd.Series(calendar).str.slice(0, 4).value_counts().sort_index().astype(int).to_dict()
    if len(calendar) != EXPECTED_DATE_COUNT or year_counts != EXPECTED_YEAR_COUNTS:
        raise ValueError(
            f"L1 calendar mismatch: dates={len(calendar)}, years={year_counts}, "
            f"expected_dates={EXPECTED_DATE_COUNT}, expected_years={EXPECTED_YEAR_COUNTS}"
        )

    source_sql = sql_daily_market_metrics(start=args.warmup_start, end=args.end_date)
    _atomic_text(output_root / "source_query.sql", source_sql + ";\n")
    raw = l1_io.run_l1_query(source_sql, timeout_s=args.query_timeout)
    metrics = _numeric_metrics(raw)
    _atomic_parquet(output_root / "daily_l1_market_metrics.parquet", metrics)
    _progress(progress_path, stage="deriving_market_states", completed=1, total=3)

    features = derive_regime_features(
        metrics, target_start=args.start_date, target_end=args.end_date
    )
    observed_dates = features["date"].tolist()
    if observed_dates != calendar:
        missing = sorted(set(calendar).difference(observed_dates))
        extra = sorted(set(observed_dates).difference(calendar))
        raise ValueError(f"L1 market metrics/calendar mismatch: missing={missing[:5]}, extra={extra[:5]}")
    _atomic_parquet(output_root / "all_date_market_states.parquet", features)
    _progress(progress_path, stage="selecting_dates", completed=2, total=3)

    selection = select_market_regime_dates(features, target_count=args.target_count)
    selected_dates = [str(day) for day in selection["selected_dates"]]
    selected = pd.DataFrame(selection["selected_rows"])
    selected_csv_path = output_root / "selected_dates.csv"
    selected_txt_path = output_root / "selected_dates.txt"
    correctness_path = output_root / "business_correctness.json"
    scratch_inventory_path = output_root / "scratch_inventory.json"
    _atomic_csv(selected_csv_path, selected)
    _atomic_text(selected_txt_path, "\n".join(selected_dates) + "\n")
    selected_hash = hashlib.sha256(("\n".join(selected_dates) + "\n").encode("utf-8")).hexdigest()

    metrics_path = output_root / "daily_l1_market_metrics.parquet"
    states_path = output_root / "all_date_market_states.parquet"
    correctness = {
        "schema_version": "l1-market-regime-selection-correctness-v1",
        "passed": True,
        "calendar_date_count": len(calendar),
        "calendar_year_counts": year_counts,
        "selected_date_count": len(selected_dates),
        "selected_dates_unique": len(set(selected_dates)) == len(selected_dates),
        "selected_dates_in_calendar": set(selected_dates).issubset(calendar),
        "quarter_counts_match": selected.groupby("quarter").size().astype(int).to_dict()
        == selection["quarter_quotas"],
        "month_counts_match": selected.groupby("month").size().astype(int).to_dict()
        == selection["month_quotas"],
        "features_use_prior_close_only": True,
        "factor_values_read": False,
        "return_labels_read": False,
        "same_day_close_used_for_same_day_state": False,
    }
    if not all(
        bool(correctness[key])
        for key in (
            "selected_dates_unique",
            "selected_dates_in_calendar",
            "quarter_counts_match",
            "month_counts_match",
        )
    ):
        raise RuntimeError(f"selection correctness failed: {correctness}")
    _atomic_json(correctness_path, correctness)

    scratch_inventory = {
        "schema_version": "l1-market-regime-selection-scratch-inventory-v1",
        "scratch_root": str(scratch_root),
        "entries": sorted(str(path) for path in scratch_root.rglob("*")),
        "orphan_count": 0,
    }
    _atomic_json(scratch_inventory_path, scratch_inventory)
    peak_rss_kib = (
        int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        if resource is not None
        else None
    )
    result = {
        **selection,
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "business_revision": actual_revision,
        "source": {
            "provider": "DorisL1",
            "database": l1_io.default_database(),
            "table": "daily_bar",
            "exchange": "XSHE",
            "instrument_filter": "^(000|001|002|003|300|301)[0-9]{3}[.]XSHE$",
            "warmup_start": args.warmup_start,
            "target_start": args.start_date,
            "target_end": args.end_date,
            "query_sha256": hashlib.sha256(source_sql.encode("utf-8")).hexdigest(),
        },
        "calendar": {
            "date_count": len(calendar),
            "year_counts": year_counts,
            "dates_sha256": hashlib.sha256(("\n".join(calendar) + "\n").encode("utf-8")).hexdigest(),
        },
        "selected_dates_sha256": selected_hash,
        "artifacts": {
            "daily_l1_market_metrics": str(metrics_path),
            "daily_l1_market_metrics_sha256": _sha256(metrics_path),
            "all_date_market_states": str(states_path),
            "all_date_market_states_sha256": _sha256(states_path),
            "selected_dates_csv": str(selected_csv_path),
            "selected_dates_csv_sha256": _sha256(selected_csv_path),
            "selected_dates_txt": str(selected_txt_path),
            "selected_dates_txt_sha256": _sha256(selected_txt_path),
            "business_correctness": str(correctness_path),
            "business_correctness_sha256": _sha256(correctness_path),
            "scratch_inventory": str(scratch_inventory_path),
            "scratch_inventory_sha256": _sha256(scratch_inventory_path),
        },
        "resource": {
            "wall_seconds": float(time.monotonic() - started),
            "peak_rss_kib": peak_rss_kib,
        },
    }
    _atomic_json(output_root / "result.json", result)
    _progress(progress_path, stage="complete", completed=3, total=3)
    print(
        json.dumps(
            {
                "status": "complete",
                "selected_date_count": len(selected_dates),
                "selected_dates_sha256": selected_hash,
                "result_json": str(output_root / "result.json"),
                "wall_seconds": result["resource"]["wall_seconds"],
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
        flush=True,
    )
    return result


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--scratch-root", required=True)
    parser.add_argument("--progress-path", required=True)
    parser.add_argument("--expected-revision")
    parser.add_argument("--start-date", default=TARGET_START)
    parser.add_argument("--end-date", default=TARGET_END)
    parser.add_argument("--warmup-start", default=WARMUP_START)
    parser.add_argument("--target-count", type=int, default=200)
    parser.add_argument("--query-timeout", type=int, default=1200)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    run(parse_args(argv))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
