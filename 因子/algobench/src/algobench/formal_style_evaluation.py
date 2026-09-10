"""Shared point-in-time style ranks and daily cross-sectional residualisation."""

from pathlib import Path
import numpy as np
import pandas as pd

STYLE_PROTOCOL = {
    "schema_version": "open5m-point-in-time-style-partial-ic-v1",
    "source_protocol": "2026-08-29-open5m-factor-contribution",
    "factor_missing": "pairwise exclusion before daily ranks; never imputed",
    "control_missing": "daily uniform-rank midpoint 0.5, with separate coverage",
    "rank_ic": "factor and label daily average ranks residualised on centred style ranks",
    "pearson_ic": "factor and label raw values residualised on centred style ranks",
    "style_lag": "exact preceding formal trading date",
    "minimum_stocks": 30,
}

STYLE_COLUMNS = (
    "log_price_anchor",
    "log_amount_prev",
    "turnover_prev",
    "log_cap_prev",
    "log_num_trades_prev",
    "log_ordinary_flow",
    "chinext",
)


PREV_STYLE_COLUMNS = (
    "log_amount_prev",
    "turnover_prev",
    "log_cap_prev",
    "log_num_trades_prev",
)


def _uniform_rank(matrix: np.ndarray) -> np.ndarray:
    """Column-wise cross-sectional rank mapped to (0, 1); NaN preserved."""

    frame = pd.DataFrame(np.where(np.isfinite(matrix), matrix, np.nan))
    ranks = frame.rank(axis=0, method="average", na_option="keep").to_numpy(np.float64)
    counts = np.isfinite(ranks).sum(axis=0).astype(np.float64)
    counts[counts < 2] = np.nan
    return (ranks - 0.5) / counts


def _standardise(matrix: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    centred = matrix - matrix.mean(axis=0, keepdims=True)
    scale = np.sqrt((centred**2).mean(axis=0))
    ok = scale > 1e-12
    scaled = np.zeros_like(centred)
    scaled[:, ok] = centred[:, ok] / scale[ok]
    return scaled, ok


def _residualise(target: np.ndarray, design: np.ndarray) -> np.ndarray:
    """OLS residual of ``target`` columns on centred ``design`` (no intercept)."""

    if design.shape[1] == 0:
        return target
    coef, *_ = np.linalg.lstsq(design, target, rcond=None)
    return target - design @ coef


def _prepare_style(bars_path: Path) -> dict[str, pd.DataFrame]:
    raw = pd.read_parquet(bars_path)
    bars = raw.copy()
    bars["code"] = bars["order_book_id"].astype(str).str.slice(0, 6).str.zfill(6)
    bars["date"] = bars["date"].astype(str)
    for column in ("close", "total_turnover", "volume", "num_trades", "circulation_a"):
        bars[column] = pd.to_numeric(bars[column], errors="coerce")
    positive = lambda value: value.where(value.gt(0))
    bars["log_amount"] = np.log1p(bars["total_turnover"].clip(lower=0))
    bars["log_num_trades"] = np.log1p(bars["num_trades"].clip(lower=0))
    bars["turnover"] = bars["volume"] / positive(bars["circulation_a"])
    bars["log_cap"] = np.log(positive(bars["close"] * bars["circulation_a"]))
    bars = bars.sort_values(["code", "date"], kind="mergesort").reset_index(drop=True)
    shifted = bars.groupby("code", sort=False)[
        ["log_amount", "turnover", "log_cap", "log_num_trades"]
    ].shift(1)
    shifted.columns = list(PREV_STYLE_COLUMNS)
    prev = pd.concat([bars[["code", "date"]], shifted], axis=1)
    return {
        day: frame.drop(columns=["date"]).reset_index(drop=True)
        for day, frame in prev.groupby("date", sort=False)
    }


def load_style_controls(bars_path, flow_path, dates):
    """Reuse historical style construction while rejecting stale stock lags."""
    days = list(dates)
    if days != sorted(set(days)):
        raise ValueError("style dates must be the ordered unique formal calendar")
    keys = pd.read_parquet(bars_path, columns=["order_book_id", "date"])
    keys["code"] = keys.order_book_id.astype(str).str.slice(0, 6).str.zfill(6)
    keys["date"] = keys.date.astype(str)
    if keys.duplicated(["date", "code"]).any():
        raise ValueError("style bars contain duplicate stock-days")
    prior = sorted(set(keys.loc[keys.date < days[0], "date"]))
    if not prior:
        raise ValueError("style bars omit the preceding date for the first factor day")
    previous = dict(zip(days, [prior[-1], *days[:-1]]))
    keys = keys.sort_values(["code", "date"], kind="stable")
    keys["style_source_date"] = keys.groupby("code", sort=False).date.shift(1)
    styles = _prepare_style(Path(bars_path))
    rows = []
    for day in days:
        if day not in styles:
            raise ValueError(f"style bars omit formal day {day}")
        frame = styles[day].assign(date=day).merge(
            keys.loc[keys.date.eq(day), ["code", "style_source_date"]], on="code", validate="one_to_one")
        stale = ~frame.style_source_date.eq(previous[day])
        frame.loc[stale, list(PREV_STYLE_COLUMNS)] = np.nan
        frame["required_style_source_date"] = previous[day]
        rows.append(frame)
    controls = pd.concat(rows, ignore_index=True)
    flow = pd.read_parquet(flow_path, columns=["date", "code", "window_order_messages"])
    flow["date"] = flow.date.astype(str)
    flow["code"] = flow.code.astype(str).str.zfill(6)
    if flow.duplicated(["date", "code"]).any() or not set(days).issubset(set(flow.date)):
        raise ValueError("ordinary-flow cache has duplicate stock-days or missing formal dates")
    flow["window_order_messages"] = pd.to_numeric(flow.window_order_messages, errors="coerce")
    if (flow.window_order_messages.dropna() < 0).any():
        raise ValueError("ordinary message counts cannot be negative")
    return controls.merge(flow, on=["date", "code"], how="outer", validate="one_to_one").loc[
        lambda frame: frame.date.isin(days)].reset_index(drop=True)


def daily_style_ics(frame):
    """Partial Pearson/Spearman on each factor's finite factor/label universe."""
    required = {"date", "code", "value", "return", "price_d1_0935_last_raw",
                "window_order_messages", *PREV_STYLE_COLUMNS}
    if required.difference(frame.columns) or frame.duplicated(["date", "code"]).any():
        raise ValueError("daily style input columns or stock-day identity are incomplete")
    records, coverage = [], []
    for day, source in frame.groupby("date", sort=True):
        usable = source.loc[np.isfinite(source.value) & np.isfinite(source["return"])].copy()
        n = len(usable)
        price = usable.price_d1_0935_last_raw.to_numpy(float)
        flow = usable.window_order_messages.to_numpy(float)
        raw_controls = np.column_stack((np.log(np.where(price > 0, price, np.nan)),
            *(usable[name].to_numpy(float) for name in PREV_STYLE_COLUMNS),
            np.log1p(np.where(flow >= 0, flow, np.nan)),
            usable.code.astype(str).str.startswith(("300", "301")).to_numpy(float)))
        for i, name in enumerate(STYLE_COLUMNS):
            count = int(np.isfinite(raw_controls[:, i]).sum())
            coverage.append(dict(date=day, control=name, valid_pairs=n, observed_count=count,
                midpoint_imputed_count=n-count, observed_share=count/n if n else np.nan))
        result = dict(date=day, n=n, pearson_ic=np.nan, rank_ic=np.nan, design_rank=0)
        if n < STYLE_PROTOCOL["minimum_stocks"]:
            records.append(result)
            continue
        if np.any(np.isfinite(raw_controls).sum(axis=0) == 0):
            raise ValueError(f"a required style control has no observations on {day}")
        rank_controls = _uniform_rank(raw_controls)
        rank_controls = np.where(np.isfinite(rank_controls), rank_controls, .5)
        design = rank_controls - rank_controls.mean(axis=0, keepdims=True)
        design = design[:, np.sqrt((design**2).mean(axis=0)) > 1e-12]
        result["design_rank"] = int(np.linalg.matrix_rank(design)) if design.shape[1] else 0
        targets = usable[["value", "return"]].to_numpy(float)
        for statistic, values in (("pearson_ic", targets), ("rank_ic", _uniform_rank(targets))):
            residual = _residualise(values-values.mean(axis=0, keepdims=True), design)
            standard, valid = _standardise(residual)
            if valid.all():
                result[statistic] = float(standard[:, 0] @ standard[:, 1] / n)
        records.append(result)
    return pd.DataFrame(records), pd.DataFrame(coverage)
