#!/usr/bin/env python3
"""Diagnose why open-3m algorithm-activity factors behave differently in 2026Q2.

The script deliberately separates three interpretations of every count-family
signal:

* ``share``: the published count score (activity_count / determinable_count);
* ``raw_count``: the number of detected signature events;
* ``excess_count``: log raw count residualized on total 09:30--09:33 traffic.

It then measures factor/return relations by calendar period, style bucket and
factor quintile.  Only derived diagnostics are written; source panels and L1
tables are read-only.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from algobench.anchors import l1_io


TARGETS = {
    "d2_open": "ret_d2_open_from_d1_l1_0933_close",
    "d2_vwap3m": "ret_d2_l1_vwap0930_0933_from_d1_l1_0933_close",
    "same_day_vwap0944": "ret_intraday_vwap_0944_0945_from_d1_0933_last",
}

STYLE_COLUMNS = (
    "log_cap",
    "log_amount",
    "log_num_trades",
    "turnover",
    "log_price",
    "day_ret",
    "gap",
    "range",
)


def _period(date: str) -> str:
    stamp = pd.Timestamp(date)
    if stamp.year == 2025:
        return f"2025Q{stamp.quarter}"
    if stamp.year == 2026 and stamp.quarter <= 2:
        return f"2026Q{stamp.quarter}"
    if stamp.year == 2026 and stamp.month == 7:
        return "2026Jul"
    return f"{stamp.year}Q{stamp.quarter}"


def _dated_shards(root: Path) -> dict[str, Path]:
    observed: dict[str, Path] = {}
    for path in root.glob("date=*.parquet"):
        observed[path.stem.removeprefix("date=")] = path
    return dict(sorted(observed.items()))


def _diag_prefix(record_id: str) -> str:
    if not record_id.endswith("_count"):
        raise ValueError(f"not a count record: {record_id}")
    return f"diag__{record_id.removesuffix('_count')}"


def _load_factor_meta(path: Path) -> pd.DataFrame:
    raw = pd.read_csv(path)
    selected = raw.loc[
        (raw["aggregation"] == "count")
        & (raw["label"] == TARGETS["d2_open"])
        & (raw["period"] == "2026q2"),
        ["record_id", "short_alias", "formal_column", "n_days"],
    ].drop_duplicates("record_id")
    selected = selected.loc[selected["n_days"].fillna(0).astype(int).gt(0)].copy()
    selected["diag_prefix"] = selected["record_id"].map(_diag_prefix)
    return selected.sort_values("record_id", kind="mergesort").reset_index(drop=True)


def _read_day(
    day: str,
    panel_path: Path,
    original_label_path: Path,
    factor_columns: Sequence[str],
    activity_columns: Sequence[str],
    diagnostic_columns: Sequence[str],
) -> pd.DataFrame:
    columns = [
        "code",
        "date",
        *factor_columns,
        *activity_columns,
        *diagnostic_columns,
    ]
    panel = pd.read_parquet(panel_path, columns=list(dict.fromkeys(columns)))
    original = pd.read_parquet(
        original_label_path,
        columns=["code", "date", TARGETS["same_day_vwap0944"]],
    )
    panel["code"] = panel["code"].astype(str).str.zfill(6)
    original["code"] = original["code"].astype(str).str.zfill(6)
    panel["date"] = day
    original["date"] = day
    return panel.merge(original, on=["code", "date"], how="left", validate="one_to_one")


def _load_panel(
    *,
    panel_root: Path,
    original_label_root: Path,
    meta: pd.DataFrame,
    workers: int,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    panel_shards = _dated_shards(panel_root)
    original_shards = _dated_shards(original_label_root)
    missing = sorted(set(panel_shards).difference(original_shards))
    if missing:
        raise ValueError(f"missing original label shards: {missing[:5]}")

    factor_columns = meta["formal_column"].tolist()
    activity_columns = [f"{prefix}__activity_count" for prefix in meta["diag_prefix"]]
    diagnostic_columns = [
        "diag__f01_default_v1__window_total_count",
        "diag__f01_default_v1__coverage_count",
        "diag__f40_default_v1__coverage_count",
    ]

    sample_columns = set(pq.ParquetFile(next(iter(panel_shards.values()))).schema_arrow.names)
    required = set(factor_columns + activity_columns + diagnostic_columns)
    absent = sorted(required.difference(sample_columns))
    if absent:
        raise ValueError(f"panel is missing required diagnostics: {absent[:5]}")

    def task(item: tuple[str, Path]) -> pd.DataFrame:
        day, path = item
        return _read_day(
            day,
            path,
            original_shards[day],
            factor_columns,
            activity_columns,
            diagnostic_columns,
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        frames = list(pool.map(task, panel_shards.items()))
    panel = pd.concat(frames, ignore_index=True)

    source_rows = []
    for day, path in panel_shards.items():
        resolved = path.resolve()
        source_rows.append(
            {
                "date": day,
                "period": _period(day),
                "source_run": resolved.parents[3].name,
                "source_path": str(resolved),
            }
        )
    return panel, pd.DataFrame(source_rows)


def _load_l1_bars(*, start: str, end: str, cache: Path) -> pd.DataFrame:
    if cache.exists():
        return pd.read_parquet(cache)
    sql = (
        "SELECT b.order_book_id, b.`date`, b.prev_close, b.`open`, b.`close`, "
        "b.high, b.low, b.limit_up, b.limit_down, b.total_turnover, b.volume, "
        "b.num_trades, s.circulation_a FROM daily_bar b LEFT JOIN share_structure s "
        "ON b.order_book_id = s.order_book_id AND b.`date` = s.`date` "
        "WHERE b.exchange = 'XSHE' "
        f"AND b.`date` BETWEEN '{start}' AND '{end}' "
        "ORDER BY b.order_book_id, b.`date`"
    )
    raw = l1_io.run_l1_query(sql, timeout_s=1200)
    raw.to_parquet(cache, index=False)
    return raw


def _prepare_bars(raw: pd.DataFrame) -> pd.DataFrame:
    bars = raw.rename(columns={"order_book_id": "order_book_id"}).copy()
    bars["code"] = bars["order_book_id"].astype(str).str.slice(0, 6).str.zfill(6)
    bars["date"] = bars["date"].astype(str)
    numeric = [
        "prev_close",
        "open",
        "close",
        "high",
        "low",
        "limit_up",
        "limit_down",
        "total_turnover",
        "volume",
        "num_trades",
        "circulation_a",
    ]
    for column in numeric:
        bars[column] = pd.to_numeric(bars[column], errors="coerce")
    positive = lambda value: value.where(value.gt(0))
    bars["log_cap"] = np.log(positive(bars["close"] * bars["circulation_a"]))
    bars["log_amount"] = np.log1p(bars["total_turnover"].clip(lower=0))
    bars["log_num_trades"] = np.log1p(bars["num_trades"].clip(lower=0))
    bars["turnover"] = bars["volume"] / positive(bars["circulation_a"])
    bars["log_price"] = np.log(positive(bars["close"]))
    bars["day_ret"] = bars["close"] / positive(bars["prev_close"]) - 1.0
    bars["gap"] = bars["open"] / positive(bars["prev_close"]) - 1.0
    bars["range"] = (bars["high"] - bars["low"]) / positive(bars["prev_close"])
    bars["chinext"] = bars["code"].str.startswith(("300", "301")).astype(int)
    keep = ["code", "date", *STYLE_COLUMNS, "chinext"]
    return bars.loc[:, keep].drop_duplicates(["code", "date"])


def _rank_matrix(frame: pd.DataFrame) -> np.ndarray:
    return frame.rank(axis=0, method="average", na_option="keep").to_numpy(float)


def _column_corr(matrix: np.ndarray, vector: np.ndarray) -> np.ndarray:
    x = np.asarray(matrix, float).copy()
    y = np.asarray(vector, float).copy()
    valid_y = np.isfinite(y)
    x[~valid_y, :] = np.nan
    means = np.nanmean(x, axis=0)
    x = np.where(np.isfinite(x), x, means)
    y_mean = np.nanmean(y)
    y = np.where(np.isfinite(y), y, y_mean)
    x -= x.mean(axis=0)
    y -= y.mean()
    denominator = np.sqrt((x * x).sum(axis=0) * float((y * y).sum()))
    return np.divide(x.T @ y, denominator, out=np.full(x.shape[1], np.nan), where=denominator > 0)


def _residualize(matrix: np.ndarray, controls: np.ndarray) -> np.ndarray:
    x = np.asarray(matrix, float).copy()
    z = np.asarray(controls, float).copy()
    x = np.where(np.isfinite(x), x, np.nanmean(x, axis=0))
    z = np.where(np.isfinite(z), z, np.nanmean(z, axis=0))
    design = np.column_stack([np.ones(len(z)), z])
    beta, *_ = np.linalg.lstsq(design, x, rcond=None)
    return x - design @ beta


def _factor_representation(
    day: pd.DataFrame,
    *,
    factor_columns: Sequence[str],
    activity_columns: Sequence[str],
) -> dict[str, np.ndarray]:
    share = day.loc[:, factor_columns].apply(pd.to_numeric, errors="coerce")
    raw = day.loc[:, activity_columns].apply(pd.to_numeric, errors="coerce")
    log_raw = np.log1p(raw.clip(lower=0)).to_numpy(float)
    log_total = np.log1p(
        pd.to_numeric(
            day["diag__f01_default_v1__window_total_count"], errors="coerce"
        ).clip(lower=0)
    ).to_numpy(float)[:, None]
    excess = _residualize(log_raw, log_total)
    return {
        "share": share.to_numpy(float),
        "raw_count": log_raw,
        "excess_count": excess,
    }


def _segment_masks(day: pd.DataFrame) -> dict[str, np.ndarray]:
    cap = day["log_cap"].rank(pct=True).to_numpy(float)
    turnover = day["turnover"].rank(pct=True).to_numpy(float)
    chinext = day["chinext"].eq(1).to_numpy()
    return {
        "all": np.ones(len(day), dtype=bool),
        "main_board": ~chinext,
        "chinext": chinext,
        "cap_low30": cap <= 0.30,
        "cap_mid40": (cap > 0.30) & (cap < 0.70),
        "cap_high30": cap >= 0.70,
        "turnover_low50": turnover <= 0.50,
        "turnover_high50": turnover > 0.50,
    }


def _analyse(
    panel: pd.DataFrame,
    *,
    meta: pd.DataFrame,
) -> dict[str, pd.DataFrame | dict[str, object]]:
    factor_columns = meta["formal_column"].tolist()
    aliases = meta["short_alias"].tolist()
    activity_columns = [f"{prefix}__activity_count" for prefix in meta["diag_prefix"]]
    target_columns = list(TARGETS.values())

    daily_ic_rows: list[dict[str, object]] = []
    leg_rows: list[dict[str, object]] = []
    style_rows: list[dict[str, object]] = []
    segment_rows: list[dict[str, object]] = []
    market_rows: list[dict[str, object]] = []
    stock_rows: list[pd.DataFrame] = []

    for date, day in panel.groupby("date", sort=True):
        day = day.reset_index(drop=True)
        period = _period(str(date))
        representations = _factor_representation(
            day,
            factor_columns=factor_columns,
            activity_columns=activity_columns,
        )
        share_rank = pd.DataFrame(representations["share"]).rank(pct=True).to_numpy(float)
        raw_rank = pd.DataFrame(representations["raw_count"]).rank(pct=True).to_numpy(float)
        transition = day.loc[:, ["code", "date", "chinext", *STYLE_COLUMNS]].copy()
        transition["share_breadth_rank"] = np.nan
        transition["raw_signature_rank"] = np.nan
        share_observed = np.isfinite(share_rank).any(axis=1)
        raw_observed = np.isfinite(raw_rank).any(axis=1)
        transition.loc[share_observed, "share_breadth_rank"] = np.nanmedian(
            share_rank[share_observed], axis=1
        )
        transition.loc[raw_observed, "raw_signature_rank"] = np.nanmedian(
            raw_rank[raw_observed], axis=1
        )
        transition["total_event_rank"] = day[
            "diag__f01_default_v1__window_total_count"
        ].rank(pct=True)
        stock_rows.append(transition)

        styles = day.loc[:, STYLE_COLUMNS].apply(pd.to_numeric, errors="coerce")
        style_ranks = _rank_matrix(styles)
        log_total = np.log1p(
            pd.to_numeric(
                day["diag__f01_default_v1__window_total_count"], errors="coerce"
            ).clip(lower=0)
        ).to_numpy(float)
        price_0933 = np.log(
            pd.to_numeric(day["price_d1_l1_0933_close"], errors="coerce").where(
                lambda value: value.gt(0)
            )
        ).to_numpy(float)
        signal_controls = _rank_matrix(pd.DataFrame({"total": log_total, "price": price_0933}))
        full_controls = style_ranks
        masks = _segment_masks(day)

        market = {
            "date": date,
            "period": period,
            "n_stocks": len(day),
            "median_total_events": float(np.nanmedian(np.expm1(log_total))),
            "median_factor_coverage": float(
                np.nanmedian(
                    pd.to_numeric(
                        day["diag__f01_default_v1__coverage_count"], errors="coerce"
                    )
                )
            ),
            "median_f40_coverage": float(
                np.nanmedian(
                    pd.to_numeric(
                        day["diag__f40_default_v1__coverage_count"], errors="coerce"
                    )
                )
            ),
            "equal_weight_day_ret": float(np.nanmean(day["day_ret"])),
            "breadth_day_ret": float(np.nanmean(pd.to_numeric(day["day_ret"], errors="coerce") > 0)),
            "dispersion_day_ret": float(np.nanstd(day["day_ret"], ddof=1)),
        }

        for target_name, target_column in TARGETS.items():
            target = pd.to_numeric(day[target_column], errors="coerce").to_numpy(float)
            target_rank = pd.Series(target).rank(method="average").to_numpy(float)
            market[f"mean_{target_name}"] = float(np.nanmean(target))
            market[f"breadth_{target_name}"] = float(np.nanmean(target > 0))
            market[f"dispersion_{target_name}"] = float(np.nanstd(target, ddof=1))

            style_ic = _column_corr(style_ranks, target_rank)
            for style, value in zip(STYLE_COLUMNS, style_ic, strict=True):
                style_rows.append(
                    {
                        "date": date,
                        "period": period,
                        "target": target_name,
                        "factor": "__target__",
                        "style": style,
                        "rank_ic": value,
                    }
                )

            for representation, values in representations.items():
                ranks = pd.DataFrame(values).rank(method="average").to_numpy(float)
                observed = _column_corr(ranks, target_rank)
                for alias, value in zip(aliases, observed, strict=True):
                    daily_ic_rows.append(
                        {
                            "date": date,
                            "period": period,
                            "target": target_name,
                            "representation": representation,
                            "factor": alias,
                            "rank_ic": value,
                        }
                    )

                valid_target = np.isfinite(target)
                universe_mean = float(np.nanmean(target))
                pct = pd.DataFrame(values).rank(pct=True).to_numpy(float)
                for index, alias in enumerate(aliases):
                    low = valid_target & (pct[:, index] <= 0.20)
                    high = valid_target & (pct[:, index] >= 0.80)
                    bottom = float(np.nanmean(target[low])) if low.any() else np.nan
                    top = float(np.nanmean(target[high])) if high.any() else np.nan
                    leg_rows.append(
                        {
                            "date": date,
                            "period": period,
                            "target": target_name,
                            "representation": representation,
                            "factor": alias,
                            "bottom_mean": bottom,
                            "top_mean": top,
                            "spread": top - bottom,
                            "top_minus_universe": top - universe_mean,
                            "universe_minus_bottom": universe_mean - bottom,
                        }
                    )

            share_resid_signal = _residualize(share_rank, signal_controls)
            share_resid_full = _residualize(share_rank, full_controls)
            target_resid_signal = _residualize(target_rank[:, None], signal_controls)[:, 0]
            target_resid_full = _residualize(target_rank[:, None], full_controls)[:, 0]
            for representation, values, adjusted_target in (
                ("share_resid_signal", share_resid_signal, target_resid_signal),
                ("share_resid_full_style", share_resid_full, target_resid_full),
            ):
                observed = _column_corr(values, adjusted_target)
                for alias, value in zip(aliases, observed, strict=True):
                    daily_ic_rows.append(
                        {
                            "date": date,
                            "period": period,
                            "target": target_name,
                            "representation": representation,
                            "factor": alias,
                            "rank_ic": value,
                        }
                    )

            factor_style = np.column_stack(
                [_column_corr(share_rank, style_ranks[:, index]) for index in range(len(STYLE_COLUMNS))]
            )
            for factor_index, alias in enumerate(aliases):
                for style_index, style in enumerate(STYLE_COLUMNS):
                    style_rows.append(
                        {
                            "date": date,
                            "period": period,
                            "target": target_name,
                            "factor": alias,
                            "style": style,
                            "rank_ic": factor_style[factor_index, style_index],
                        }
                    )

            for segment, mask in masks.items():
                valid = mask & np.isfinite(target_rank)
                if int(valid.sum()) < 100:
                    continue
                segment_rank = pd.DataFrame(representations["share"][valid]).rank().to_numpy(float)
                segment_target = pd.Series(target[valid]).rank().to_numpy(float)
                observed = _column_corr(segment_rank, segment_target)
                for alias, value in zip(aliases, observed, strict=True):
                    segment_rows.append(
                        {
                            "date": date,
                            "period": period,
                            "target": target_name,
                            "segment": segment,
                            "factor": alias,
                            "rank_ic": value,
                            "n_stocks": int(valid.sum()),
                        }
                    )

        market_rows.append(market)

    daily_ic = pd.DataFrame(daily_ic_rows)
    legs = pd.DataFrame(leg_rows)
    style = pd.DataFrame(style_rows)
    segments = pd.DataFrame(segment_rows)
    market = pd.DataFrame(market_rows)
    stock_daily = pd.concat(stock_rows, ignore_index=True)

    factor_period = (
        daily_ic.groupby(["period", "target", "representation", "factor"], as_index=False)
        .agg(rank_ic=("rank_ic", "mean"), std_rank_ic=("rank_ic", "std"), n_days=("rank_ic", "count"))
    )
    factor_period["icir"] = factor_period["rank_ic"] / factor_period["std_rank_ic"]
    period_summary = (
        factor_period.groupby(["period", "target", "representation"], as_index=False)
        .agg(
            median_rank_ic=("rank_ic", "median"),
            mean_rank_ic=("rank_ic", "mean"),
            positive_factor_share=("rank_ic", lambda value: float(np.mean(value > 0))),
            median_icir=("icir", "median"),
            factor_count=("factor", "nunique"),
        )
    )
    leg_period = (
        legs.groupby(["period", "target", "representation", "factor"], as_index=False)
        .agg(
            bottom_mean=("bottom_mean", "mean"),
            top_mean=("top_mean", "mean"),
            spread=("spread", "mean"),
            top_minus_universe=("top_minus_universe", "mean"),
            universe_minus_bottom=("universe_minus_bottom", "mean"),
        )
    )
    leg_summary = (
        leg_period.groupby(["period", "target", "representation"], as_index=False)
        .agg(
            bottom_mean=("bottom_mean", "median"),
            top_mean=("top_mean", "median"),
            spread=("spread", "median"),
            top_minus_universe=("top_minus_universe", "median"),
            universe_minus_bottom=("universe_minus_bottom", "median"),
        )
    )

    factor_style = style.loc[style["factor"] != "__target__"].copy()
    target_style = style.loc[style["factor"] == "__target__"].copy()
    factor_style_period = (
        factor_style.groupby(["period", "target", "style", "factor"], as_index=False)["rank_ic"].mean()
    )
    factor_style_summary = (
        factor_style_period.groupby(["period", "target", "style"], as_index=False)
        .agg(
            factor_style_loading_median=("rank_ic", "median"),
            factor_style_loading_mean=("rank_ic", "mean"),
        )
    )
    target_style_summary = (
        target_style.groupby(["period", "target", "style"], as_index=False)
        .agg(style_target_ic=("rank_ic", "mean"))
    )
    style_bridge = factor_style_summary.merge(
        target_style_summary, on=["period", "target", "style"], validate="one_to_one"
    )
    style_bridge["loading_x_style_return"] = (
        style_bridge["factor_style_loading_median"] * style_bridge["style_target_ic"]
    )

    segment_period = (
        segments.groupby(["period", "target", "segment", "factor"], as_index=False)
        .agg(rank_ic=("rank_ic", "mean"), n_days=("rank_ic", "count"))
    )
    segment_summary = (
        segment_period.groupby(["period", "target", "segment"], as_index=False)
        .agg(
            median_rank_ic=("rank_ic", "median"),
            positive_factor_share=("rank_ic", lambda value: float(np.mean(value > 0))),
            factor_count=("factor", "nunique"),
        )
    )

    stock_daily["period"] = stock_daily["date"].map(_period)
    stock_period = (
        stock_daily.groupby(["code", "period"], as_index=False)
        .agg(
            chinext=("chinext", "max"),
            share_breadth_rank=("share_breadth_rank", "mean"),
            raw_signature_rank=("raw_signature_rank", "mean"),
            total_event_rank=("total_event_rank", "mean"),
            log_cap=("log_cap", "mean"),
            turnover=("turnover", "mean"),
            log_price=("log_price", "mean"),
            n_days=("date", "count"),
        )
    )

    transition = stock_period.pivot(index="code", columns="period", values="share_breadth_rank")
    transition_rows = []
    for earlier, later in (("2026Q1", "2026Q2"), ("2026Q2", "2026Jul")):
        if earlier not in transition or later not in transition:
            continue
        change = (transition[later] - transition[earlier]).dropna().sort_values()
        for code, value in change.items():
            transition_rows.append(
                {
                    "code": code,
                    "transition": f"{earlier}_to_{later}",
                    "share_breadth_change": value,
                    "direction": "new_attention" if value > 0 else "cooled",
                }
            )

    audit = {
        "rows": len(panel),
        "dates": int(panel["date"].nunique()),
        "codes": int(panel["code"].nunique()),
        "factor_count": len(aliases),
        "date_min": str(panel["date"].min()),
        "date_max": str(panel["date"].max()),
        "targets": TARGETS,
        "representations": [
            "share",
            "raw_count",
            "excess_count",
            "share_resid_signal",
            "share_resid_full_style",
        ],
    }
    return {
        "daily_ic": daily_ic,
        "factor_period": factor_period,
        "period_summary": period_summary,
        "quintile_legs": leg_period,
        "quintile_leg_summary": leg_summary,
        "daily_style_relations": style,
        "style_bridge": style_bridge,
        "segment_period": segment_period,
        "segment_summary": segment_summary,
        "daily_market_state": market,
        "stock_period_attention": stock_period,
        "stock_attention_transitions": pd.DataFrame(transition_rows),
        "audit": audit,
    }


def _atomic_json(payload: dict[str, object], path: Path) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def run(args: argparse.Namespace) -> None:
    output = Path(args.output_root)
    output.mkdir(parents=True, exist_ok=True)
    meta = _load_factor_meta(Path(args.comparison_table))
    panel, sources = _load_panel(
        panel_root=Path(args.panel_root),
        original_label_root=Path(args.original_label_root),
        meta=meta,
        workers=args.workers,
    )
    labels = pd.read_parquet(args.interday_labels)
    labels["code"] = labels["code"].astype(str).str.zfill(6)
    labels["date"] = labels["date"].astype(str)
    keep = ["code", "date", "price_d1_l1_0933_close", TARGETS["d2_open"], TARGETS["d2_vwap3m"]]
    panel = panel.merge(labels.loc[:, keep], on=["code", "date"], how="left", validate="one_to_one")

    raw_bars = _load_l1_bars(
        start=str(panel["date"].min()),
        end=str(panel["date"].max()),
        cache=output / "company_l1_daily_bar_and_shares.parquet",
    )
    bars = _prepare_bars(raw_bars)
    panel = panel.merge(bars, on=["code", "date"], how="left", validate="many_to_one")
    results = _analyse(panel, meta=meta)
    sources.to_csv(output / "panel_source_by_date.csv", index=False)
    meta.to_csv(output / "factor_metadata.csv", index=False)
    for name, value in results.items():
        if isinstance(value, pd.DataFrame):
            value.to_parquet(output / f"{name}.parquet", index=False)
            if len(value) <= 250_000:
                value.to_csv(output / f"{name}.csv", index=False)
        else:
            _atomic_json(value, output / f"{name}.json")
    print(json.dumps(results["audit"], ensure_ascii=False, indent=2), flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--panel-root", required=True)
    parser.add_argument("--original-label-root", required=True)
    parser.add_argument("--interday-labels", required=True)
    parser.add_argument("--comparison-table", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--workers", type=int, default=16)
    return parser


if __name__ == "__main__":
    run(build_parser().parse_args())
