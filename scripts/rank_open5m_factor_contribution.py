#!/usr/bin/env python3
"""Rank which of the 490 formal Open5m factors actually contribute signal.

The published bank is heavily collinear (PC1 of the daily Rank-IC panel already
explains ~59% of its variance), so a per-column ranking of standalone Rank IC
answers the wrong question.  This script measures *incremental* contribution
under an explicit, pre-registered protocol:

* every factor becomes a daily cross-sectional rank score;
* two variants run side by side -- ``raw`` and ``neutral`` (residualised on
  point-in-time price / size / liquidity / ordinary-flow style ranks);
* per day we cache the factor-vs-label covariance vector and the factor-factor
  covariance matrix, which makes any equal-weight composite's daily IC an exact
  closed-form function of the cached tensors;
* selection (sign and order) is fitted on the development window only
  (2025-01-02..2026-03-31) and additionally cross-validated on contiguous
  blocks, so "how many factors actually help" is not read off the in-sample
  greedy curve;
* 2026Q2 is reported as an *observation* window.  It has been inspected many
  times already and is explicitly NOT treated as a clean out-of-sample test.

Only derived diagnostics are written.  Source panels, labels and L1 caches are
read-only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Sequence

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

REPO_ROOT = Path(__file__).resolve().parents[1]
_ALGOBENCH_SRC = str(REPO_ROOT / "因子" / "algobench" / "src")
if _ALGOBENCH_SRC not in sys.path:
    sys.path.insert(0, _ALGOBENCH_SRC)

from algobench.formal_preregister_loader import load_count_proxy_registry  # noqa: E402

REGISTRY_PATH = REPO_ROOT / "PLAN" / "factor_preregister_intraday_open5m_count_proxy_v2.yaml"
LABEL_COLUMN = "ret_intraday_vwap_0944_0945_from_d1_0935_last"
ANCHOR_PRICE_COLUMN = "price_d1_0935_last_raw"
ORDINARY_FLOW_COLUMN = "window_order_messages"
MIN_NAMES = 30
DEV_END = "2026-03-31"
Q2_START = "2026-04-01"
Q2_END = "2026-06-30"
STYLE_COLUMNS = (
    "log_price_anchor",
    "log_amount_prev",
    "turnover_prev",
    "log_cap_prev",
    "log_num_trades_prev",
    "log_ordinary_flow",
    "chinext",
)
GREEDY_STEPS = 20
CV_BLOCKS = 6
PREV_STYLE_COLUMNS = (
    "log_amount_prev",
    "turnover_prev",
    "log_cap_prev",
    "log_num_trades_prev",
)


# --------------------------------------------------------------------------
# per-day kernel
# --------------------------------------------------------------------------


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


def _day_payload(job):
    day, panel_path, label_path, factor_columns, style_payload = job
    panel = pd.read_parquet(panel_path, columns=["code", *factor_columns])
    label = pd.read_parquet(
        label_path, columns=["code", ANCHOR_PRICE_COLUMN, LABEL_COLUMN]
    )
    panel["code"] = panel["code"].astype(str).str.zfill(6)
    label["code"] = label["code"].astype(str).str.zfill(6)
    frame = panel.merge(label, on="code", how="inner", validate="one_to_one")

    if style_payload["rows"]:
        style_frame = pd.DataFrame(style_payload["rows"])
        style_frame["code"] = style_frame["code"].astype(str).str.zfill(6)
        frame = frame.merge(style_frame, on="code", how="left", validate="one_to_one")
    for column in (*PREV_STYLE_COLUMNS, ORDINARY_FLOW_COLUMN):
        if column not in frame.columns:
            frame[column] = np.nan

    label_values = pd.to_numeric(frame[LABEL_COLUMN], errors="coerce").to_numpy(np.float64)
    keep = np.isfinite(label_values)
    frame = frame.loc[keep].reset_index(drop=True)
    label_values = label_values[keep]
    n_names = int(len(frame))
    if n_names < MIN_NAMES:
        return None

    anchor = pd.to_numeric(frame[ANCHOR_PRICE_COLUMN], errors="coerce").to_numpy(np.float64)
    flow = pd.to_numeric(frame[ORDINARY_FLOW_COLUMN], errors="coerce").to_numpy(np.float64)
    style_raw = np.column_stack(
        [
            np.log(np.where(anchor > 0, anchor, np.nan)),
            frame["log_amount_prev"].to_numpy(np.float64),
            frame["turnover_prev"].to_numpy(np.float64),
            frame["log_cap_prev"].to_numpy(np.float64),
            frame["log_num_trades_prev"].to_numpy(np.float64),
            np.log1p(np.clip(flow, 0.0, None)),
            frame["code"].str.startswith(("300", "301")).to_numpy(np.float64),
        ]
    )
    style_coverage = np.isfinite(style_raw).mean(axis=0)
    style_rank = _uniform_rank(style_raw)
    style_rank = np.where(np.isfinite(style_rank), style_rank, 0.5)
    style_centred = style_rank - style_rank.mean(axis=0, keepdims=True)
    style_scale = np.sqrt((style_centred**2).mean(axis=0))
    style_centred = style_centred[:, style_scale > 1e-12]

    factor_values = frame[factor_columns].to_numpy(np.float64)
    coverage = np.isfinite(factor_values).sum(axis=0).astype(np.int32)
    factor_rank = _uniform_rank(factor_values)
    factor_rank = np.where(np.isfinite(factor_rank), factor_rank, 0.5)

    label_rank = _uniform_rank(label_values.reshape(-1, 1))[:, 0]
    label_bps = (label_values - label_values.mean()) * 1e4

    out: dict[str, Any] = {
        "date": day,
        "n_names": n_names,
        "coverage": coverage,
        "mean_return_bps": float(label_values.mean() * 1e4),
        "style_rank_count": int(style_centred.shape[1]),
        "style_coverage": style_coverage.astype(np.float64),
    }
    for variant in ("raw", "neutral"):
        if variant == "raw":
            factors = factor_rank
            target = label_rank.reshape(-1, 1)
        else:
            factors = _residualise(
                factor_rank - factor_rank.mean(axis=0, keepdims=True), style_centred
            )
            target = _residualise(
                (label_rank - label_rank.mean()).reshape(-1, 1), style_centred
            )
        z_factors, valid = _standardise(factors)
        z_target, target_ok = _standardise(target)
        z_target = z_target[:, 0]
        out[f"{variant}_cov_target"] = (z_factors.T @ z_target / n_names).astype(np.float64)
        out[f"{variant}_cov_matrix"] = (z_factors.T @ z_factors / n_names).astype(np.float32)
        out[f"{variant}_valid"] = valid
        out[f"{variant}_target_ok"] = bool(target_ok[0])
        out[f"{variant}_slope_bps"] = (z_factors.T @ label_bps / n_names).astype(np.float64)

    # pairwise-complete Spearman, for contract reproduction against daily_ic.parquet
    exact = np.full(len(factor_columns), np.nan, dtype=np.float64)
    finite = np.isfinite(factor_values)
    per_column_count = finite.sum(axis=0)
    full_columns = np.flatnonzero(per_column_count == n_names)
    partial_columns = np.flatnonzero(
        (per_column_count < n_names) & (per_column_count >= MIN_NAMES)
    )
    if full_columns.size:
        fr = _uniform_rank(factor_values[:, full_columns])
        lr = label_rank
        fz, fz_ok = _standardise(fr)
        lz = (lr - lr.mean()) / lr.std() if lr.std() > 1e-12 else np.zeros_like(lr)
        values = fz.T @ lz / n_names
        exact[full_columns] = np.where(fz_ok, values, np.nan)
    label_series = pd.Series(label_values)
    for j in partial_columns:
        mask = finite[:, j]
        count = int(mask.sum())
        fr = pd.Series(factor_values[mask, j]).rank(method="average").to_numpy(np.float64)
        lr = label_series[mask].rank(method="average").to_numpy(np.float64)
        fs = fr.std()
        ls = lr.std()
        if fs < 1e-12 or ls < 1e-12:
            continue
        exact[j] = float(np.dot(fr - fr.mean(), lr - lr.mean()) / (count * fs * ls))
    out["exact_rank_ic"] = exact
    return out


def _portfolio_day(payload):
    day, panel_path, label_path, columns = payload
    panel = pd.read_parquet(panel_path, columns=["code", *columns])
    label = pd.read_parquet(label_path, columns=["code", LABEL_COLUMN])
    panel["code"] = panel["code"].astype(str).str.zfill(6)
    label["code"] = label["code"].astype(str).str.zfill(6)
    frame = panel.merge(label, on="code", how="inner", validate="one_to_one")
    values = pd.to_numeric(frame[LABEL_COLUMN], errors="coerce").to_numpy(np.float64)
    keep = np.isfinite(values)
    frame = frame.loc[keep]
    values = values[keep]
    if len(values) < MIN_NAMES:
        return None
    ranks = _uniform_rank(frame[columns].to_numpy(np.float64))
    ranks = np.where(np.isfinite(ranks), ranks, 0.5)
    return {
        "date": day,
        "ranks": ranks.astype(np.float32),
        "demeaned_bps": ((values - values.mean()) * 1e4).astype(np.float64),
    }


# --------------------------------------------------------------------------
# composite algebra on the cached tensors
# --------------------------------------------------------------------------


def composite_daily_ic(
    cov_target: np.ndarray,
    cov_matrix: np.ndarray,
    members: Sequence[int],
    signs: Sequence[float],
) -> np.ndarray:
    """Daily IC of the equal-weight, sign-aligned composite of ``members``."""

    idx = np.asarray(members, dtype=int)
    sgn = np.asarray(signs, dtype=np.float64)
    numerator = (cov_target[:, idx] * sgn).sum(axis=1)
    sub = cov_matrix[:, idx][:, :, idx].astype(np.float64)
    variance = np.einsum("i,dij,j->d", sgn, sub, sgn)
    out = np.full(cov_target.shape[0], np.nan)
    ok = variance > 1e-12
    out[ok] = numerator[ok] / np.sqrt(variance[ok])
    return out


def _ir(series: np.ndarray) -> float:
    values = series[np.isfinite(series)]
    if values.size < 5:
        return float("nan")
    std = values.std(ddof=1)
    if std < 1e-12:
        return float("nan")
    return float(values.mean() / std)


def greedy_select(
    cov_target: np.ndarray,
    cov_matrix: np.ndarray,
    candidates: np.ndarray,
    steps: int,
    component_of: np.ndarray | None = None,
) -> list[dict[str, Any]]:
    """Forward-stepwise selection maximising the composite daily-IC IR."""

    n_days, n_factors = cov_target.shape
    signs = np.sign(np.nanmean(cov_target, axis=0))
    signs[signs == 0] = 1.0

    selected: list[int] = []
    used_components: set[Any] = set()
    numerator = np.zeros(n_days)
    variance = np.zeros(n_days)
    cross = np.zeros((n_days, n_factors))
    trail: list[dict[str, Any]] = []

    for _ in range(steps):
        pool = [
            int(j)
            for j in candidates
            if int(j) not in selected
            and (component_of is None or component_of[int(j)] not in used_components)
        ]
        if not pool:
            break
        pool_idx = np.asarray(pool, dtype=int)
        sgn = signs[pool_idx]
        cand_num = numerator[:, None] + cov_target[:, pool_idx] * sgn
        own = cov_matrix[:, pool_idx, pool_idx].astype(np.float64)
        cand_var = variance[:, None] + own + 2.0 * cross[:, pool_idx] * sgn
        with np.errstate(invalid="ignore", divide="ignore"):
            cand_ic = np.where(cand_var > 1e-12, cand_num / np.sqrt(cand_var), np.nan)
        finite = np.isfinite(cand_ic)
        counts = finite.sum(axis=0)
        totals = np.where(finite, cand_ic, 0.0).sum(axis=0)
        means = np.where(counts > 0, totals / np.maximum(counts, 1), np.nan)
        deviations = np.where(finite, cand_ic - means, 0.0)
        stds = np.sqrt((deviations**2).sum(axis=0) / np.maximum(counts - 1, 1))
        scores = np.where((counts >= 5) & (stds > 1e-12), means / stds, -np.inf)
        scores = np.where(np.isfinite(scores), scores, -np.inf)
        best = int(np.argmax(scores))
        if not np.isfinite(scores[best]):
            break
        pick = int(pool_idx[best])
        pick_sign = float(signs[pick])
        numerator = cand_num[:, best]
        variance = cand_var[:, best]
        cross = cross + pick_sign * cov_matrix[:, :, pick].astype(np.float64)
        selected.append(pick)
        if component_of is not None:
            used_components.add(component_of[pick])
        trail.append(
            {
                "step": len(selected),
                "factor_index": pick,
                "sign": pick_sign,
                "ir": float(scores[best]),
                "mean_ic": float(means[best]),
            }
        )
    return trail


# --------------------------------------------------------------------------
# driver
# --------------------------------------------------------------------------


def _dated_shards(root: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for path in root.glob("date=*.parquet"):
        found[path.name[len("date=") : -len(".parquet")]] = path
    return dict(sorted(found.items()))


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


def _period_masks(dates: np.ndarray) -> dict[str, np.ndarray]:
    return {
        "dev": dates <= DEV_END,
        "q2": (dates >= Q2_START) & (dates <= Q2_END),
        "full": np.ones(len(dates), dtype=bool),
    }


def _factor_stats(cov_target: np.ndarray, mask: np.ndarray) -> pd.DataFrame:
    block = cov_target[mask]
    with np.errstate(invalid="ignore"):
        mean = np.nanmean(block, axis=0)
        std = np.nanstd(block, axis=0, ddof=1)
    count = np.isfinite(block).sum(axis=0)
    ir = np.where(std > 1e-12, mean / std, np.nan)
    return pd.DataFrame(
        {
            "mean_ic": mean,
            "std_ic": std,
            "ir": ir,
            "n_days": count,
            "t_naive": ir * np.sqrt(np.maximum(count, 1)),
        }
    )


def run(args: argparse.Namespace) -> None:
    run_root = Path(args.output_root)
    run_root.mkdir(parents=True, exist_ok=True)
    progress = run_root / "progress.txt"

    registry = load_count_proxy_registry(args.registry_path)
    formal = pd.DataFrame(
        [
            {
                "record_id": str(item["factor_id"]),
                "component_id": str(
                    item.get("component_id") or item.get("logical_factor_id")
                ),
                "logical_factor_id": str(item["logical_factor_id"]),
                "kind": str(item["kind"]),
                "layer": str(item["layer"]),
                "projection": str(item.get("projection", "")),
            }
            for item in registry.manifest
            if str(item["factor_id"]) in set(registry.formal_factor_ids)
        ]
    )
    if len(formal) != 490:
        raise ValueError(f"expected 490 formal factors, got {len(formal)}")
    formal = formal.sort_values("record_id", kind="mergesort").reset_index(drop=True)
    factor_columns = formal["record_id"].tolist()
    if len(factor_columns) != len(set(factor_columns)):
        raise ValueError("duplicate formal columns in registry manifest")

    # The registry snapshot must describe exactly the columns the business run
    # evaluated; otherwise the metadata belongs to a different registry vintage.
    evaluated = pd.read_parquet(args.published_period_summary, columns=["formal_column"])
    evaluated_formal = {
        str(value)
        for value in evaluated["formal_column"].unique()
        if "__status_diagnostic__" not in str(value)
    }
    if evaluated_formal != set(factor_columns):
        raise ValueError(
            "registry snapshot does not match the evaluated run: "
            f"registry_only={sorted(set(factor_columns) - evaluated_formal)[:5]} "
            f"run_only={sorted(evaluated_formal - set(factor_columns))[:5]}"
        )

    panel_root = Path(args.panel_root)
    label_root = Path(args.label_root)
    panel_shards = _dated_shards(panel_root)
    label_shards = _dated_shards(label_root)
    days = sorted(set(panel_shards) & set(label_shards))
    if args.max_days:
        days = days[: args.max_days]
    missing_label = sorted(set(panel_shards) - set(label_shards))

    schema_names = set(pq.ParquetFile(panel_shards[days[0]]).schema_arrow.names)
    absent = [c for c in factor_columns if c not in schema_names]
    if absent:
        raise ValueError(f"panel missing formal columns: {absent[:5]}")

    style_by_day = _prepare_style(Path(args.l1_bars))
    flow_raw = pd.read_parquet(args.order_flow)
    flow_raw["code"] = flow_raw["code"].astype(str).str.zfill(6)
    flow_raw["date"] = flow_raw["date"].astype(str)
    flow_raw[ORDINARY_FLOW_COLUMN] = pd.to_numeric(
        flow_raw[ORDINARY_FLOW_COLUMN], errors="coerce"
    )
    flow_by_day = {
        day: frame.loc[:, ["code", ORDINARY_FLOW_COLUMN]].reset_index(drop=True)
        for day, frame in flow_raw.groupby("date", sort=False)
    }

    jobs = []
    for day in days:
        parts = [f for f in (style_by_day.get(day), flow_by_day.get(day)) if f is not None]
        if parts:
            rows = parts[0]
            for extra in parts[1:]:
                rows = rows.merge(extra, on="code", how="outer", validate="one_to_one")
        else:
            rows = None
        payload = {"rows": rows.to_dict("list") if rows is not None else {}}
        jobs.append(
            (day, str(panel_shards[day]), str(label_shards[day]), factor_columns, payload)
        )

    payloads: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for index, result in enumerate(pool.map(_day_payload, jobs, chunksize=1), start=1):
            if result is not None:
                payloads.append(result)
            if index % 10 == 0 or index == len(jobs):
                print(f"[stage1] {index}/{len(jobs)} days", flush=True)
                progress.write_text(f"stage1 {index}/{len(jobs)}\n", encoding="utf-8")

    payloads.sort(key=lambda item: item["date"])
    dates = np.array([item["date"] for item in payloads])
    n_days = len(dates)
    n_factors = len(factor_columns)
    print(f"[stage1] usable days={n_days} factors={n_factors}", flush=True)

    tensors: dict[str, dict[str, np.ndarray]] = {}
    for variant in ("raw", "neutral"):
        tensors[variant] = {
            "cov_target": np.stack([p[f"{variant}_cov_target"] for p in payloads]),
            "cov_matrix": np.stack([p[f"{variant}_cov_matrix"] for p in payloads]),
            "valid": np.stack([p[f"{variant}_valid"] for p in payloads]),
            "slope_bps": np.stack([p[f"{variant}_slope_bps"] for p in payloads]),
        }
        tensors[variant]["cov_target"][~tensors[variant]["valid"]] = np.nan
    exact_ic = np.stack([p["exact_rank_ic"] for p in payloads])
    coverage = np.stack([p["coverage"] for p in payloads])
    n_names = np.array([p["n_names"] for p in payloads])
    mean_return_bps = np.array([p["mean_return_bps"] for p in payloads])
    style_coverage = np.stack([p["style_coverage"] for p in payloads])
    del payloads

    masks = _period_masks(dates)

    # ---------------------------------------------------------------- contracts
    contracts: dict[str, Any] = {
        "days": int(n_days),
        "formal_factors": int(n_factors),
        "missing_label_shards": missing_label,
        "median_names_per_day": float(np.median(n_names)),
        "median_unconditional_return_bps": float(np.median(mean_return_bps)),
        "min_factor_coverage_share": float((coverage / n_names[:, None]).min()),
        "median_factor_coverage_share": float(np.median(coverage / n_names[:, None])),
        "style_coverage_min_by_column": dict(
            zip(STYLE_COLUMNS, style_coverage.min(axis=0).round(6).tolist())
        ),
        "style_coverage_median_by_column": dict(
            zip(STYLE_COLUMNS, np.median(style_coverage, axis=0).round(6).tolist())
        ),
    }
    thin = {
        name: value
        for name, value in contracts["style_coverage_median_by_column"].items()
        if value < 0.90
    }
    if thin:
        raise ValueError(f"style controls are not populated: {thin}")

    published = pd.read_parquet(
        args.published_daily_ic, columns=["date", "formal_column", "rank_ic"]
    )
    published = published[published["formal_column"].isin(set(factor_columns))]
    pivot = published.pivot(index="date", columns="formal_column", values="rank_ic")
    pivot = pivot.reindex(index=list(dates), columns=factor_columns)
    published_values = pivot.to_numpy(np.float64)
    both = np.isfinite(published_values) & np.isfinite(exact_ic)
    delta = np.where(both, np.abs(published_values - exact_ic), np.nan)
    contracts["published_rank_ic_cells_compared"] = int(both.sum())
    contracts["published_rank_ic_max_abs_diff"] = float(np.nanmax(delta))
    contracts["published_rank_ic_median_abs_diff"] = float(np.nanmedian(delta))

    ic_panel = pd.DataFrame(exact_ic, index=dates, columns=factor_columns).dropna(axis=1)
    ic_values = ic_panel.to_numpy(np.float64)
    singular = np.linalg.svd(ic_values - ic_values.mean(axis=0), compute_uv=False)
    shares = singular**2 / (singular**2).sum()
    contracts["ic_panel_complete_factors"] = int(ic_panel.shape[1])
    contracts["ic_panel_pc1_share"] = float(shares[0])
    contracts["ic_panel_pc5_share"] = float(shares[:5].sum())
    contracts["ic_panel_pc10_share"] = float(shares[:10].sum())
    contracts["ic_panel_participation_effective_rank"] = float(1.0 / np.square(shares).sum())
    pre = ic_panel.loc[ic_panel.index <= DEV_END].mean()
    q2 = ic_panel.loc[(ic_panel.index >= Q2_START) & (ic_panel.index <= Q2_END)].mean()
    contracts["pre_q2_median_rank_ic"] = float(pre.median())
    contracts["q2_median_rank_ic"] = float(q2.median())
    contracts["sign_flip_share"] = float((pre * q2 < 0).mean())
    contracts["pre_q2_correlation"] = float(np.corrcoef(pre.to_numpy(), q2.to_numpy())[0, 1])
    print(json.dumps(contracts, indent=2, ensure_ascii=False), flush=True)
    progress.write_text("stage1 contracts done\n", encoding="utf-8")

    # -------------------------------------------------- factor-value correlation
    structure: dict[str, Any] = {}
    pc1_loading = np.full(n_factors, np.nan)
    for variant in ("raw", "neutral"):
        mean_corr = tensors[variant]["cov_matrix"][masks["dev"]].astype(np.float64).mean(axis=0)
        values, vectors = np.linalg.eigh(mean_corr)
        order = np.argsort(values)[::-1]
        eigenvalues = np.clip(values[order], 0.0, None)
        eig_share = eigenvalues / eigenvalues.sum()
        structure[variant] = {
            "pc1_share": float(eig_share[0]),
            "pc5_share": float(eig_share[:5].sum()),
            "pc10_share": float(eig_share[:10].sum()),
            "participation_effective_rank": float(1.0 / np.square(eig_share).sum()),
            "mean_abs_offdiag_corr": float(
                np.abs(mean_corr[~np.eye(n_factors, dtype=bool)]).mean()
            ),
        }
        if variant == "raw":
            vector = vectors[:, order[0]]
            if vector.sum() < 0:
                vector = -vector
            pc1_loading = vector

    results: dict[str, Any] = {"contracts": contracts, "structure": structure}

    frames: dict[str, pd.DataFrame] = {}
    base = formal[["record_id", "component_id", "layer", "projection"]].reset_index(drop=True)
    for variant in ("raw", "neutral"):
        cov_target = tensors[variant]["cov_target"]
        dev = _factor_stats(cov_target, masks["dev"]).add_prefix("dev_")
        q2f = _factor_stats(cov_target, masks["q2"]).add_prefix("q2_")
        table = pd.concat([base, dev, q2f], axis=1)
        table["variant"] = variant
        table["pc1_loading_raw"] = pc1_loading
        table["dev_slope_bps_per_sd"] = np.nanmean(
            tensors[variant]["slope_bps"][masks["dev"]], axis=0
        )
        table["q2_slope_bps_per_sd"] = np.nanmean(
            tensors[variant]["slope_bps"][masks["q2"]], axis=0
        )
        frames[variant] = table
    pd.concat(frames.values(), ignore_index=True).to_csv(
        run_root / "factor_period_stats.csv", index=False
    )

    attribution = base.copy()
    attribution["dev_mean_ic_raw"] = frames["raw"]["dev_mean_ic"].to_numpy()
    attribution["dev_mean_ic_neutral"] = frames["neutral"]["dev_mean_ic"].to_numpy()
    attribution["dev_ir_raw"] = frames["raw"]["dev_ir"].to_numpy()
    attribution["dev_ir_neutral"] = frames["neutral"]["dev_ir"].to_numpy()
    attribution["q2_mean_ic_raw"] = frames["raw"]["q2_mean_ic"].to_numpy()
    attribution["q2_mean_ic_neutral"] = frames["neutral"]["q2_mean_ic"].to_numpy()
    attribution["pc1_loading_raw"] = pc1_loading
    with np.errstate(invalid="ignore", divide="ignore"):
        attribution["dev_ic_retention"] = (
            attribution["dev_mean_ic_neutral"] / attribution["dev_mean_ic_raw"]
        )
        attribution["q2_ic_retention"] = (
            attribution["q2_mean_ic_neutral"] / attribution["q2_mean_ic_raw"]
        )
    attribution.to_csv(run_root / "style_attribution.csv", index=False)

    # ------------------------------------------------------------- greedy blocks
    component_codes = pd.factorize(formal["component_id"])[0]
    candidates = np.arange(n_factors)
    selection: dict[str, Any] = {}

    for variant in ("raw", "neutral"):
        cov_target = tensors[variant]["cov_target"]
        cov_matrix = tensors[variant]["cov_matrix"]
        dev_target = cov_target[masks["dev"]]
        dev_matrix = cov_matrix[masks["dev"]]
        q2_target = cov_target[masks["q2"]]
        q2_matrix = cov_matrix[masks["q2"]]

        variant_out: dict[str, Any] = {}
        for mode, comp in (("free", None), ("one_per_component", component_codes)):
            trail = greedy_select(dev_target, dev_matrix, candidates, GREEDY_STEPS, comp)
            members = [step["factor_index"] for step in trail]
            signs = [step["sign"] for step in trail]
            curve = []
            for k in range(1, len(members) + 1):
                dev_ic = composite_daily_ic(dev_target, dev_matrix, members[:k], signs[:k])
                q2_ic = composite_daily_ic(q2_target, q2_matrix, members[:k], signs[:k])
                curve.append(
                    {
                        "k": k,
                        "record_id": formal.loc[members[k - 1], "record_id"],
                        "component_id": formal.loc[members[k - 1], "component_id"],
                        "layer": formal.loc[members[k - 1], "layer"],
                        "projection": formal.loc[members[k - 1], "projection"],
                        "sign": signs[k - 1],
                        "dev_mean_ic": float(np.nanmean(dev_ic)),
                        "dev_ir": _ir(dev_ic),
                        "q2_mean_ic_observation": float(np.nanmean(q2_ic)),
                        "q2_ir_observation": _ir(q2_ic),
                    }
                )
            full_ir = _ir(composite_daily_ic(dev_target, dev_matrix, members, signs))
            loo = []
            for drop in range(len(members)):
                kept = [m for i, m in enumerate(members) if i != drop]
                kept_signs = [s for i, s in enumerate(signs) if i != drop]
                ir = _ir(composite_daily_ic(dev_target, dev_matrix, kept, kept_signs))
                loo.append(
                    {
                        "record_id": formal.loc[members[drop], "record_id"],
                        "dev_ir_without": ir,
                        "dev_ir_drop": full_ir - ir,
                    }
                )
            variant_out[mode] = {
                "curve": curve,
                "full_set_dev_ir": full_ir,
                "leave_one_out": sorted(loo, key=lambda r: -r["dev_ir_drop"]),
            }

        dev_dates = dates[masks["dev"]]
        edges = np.linspace(0, len(dev_dates), CV_BLOCKS + 1).astype(int)
        folds = []
        pick_counter: dict[str, list[int]] = {}
        for block in range(CV_BLOCKS):
            test = np.zeros(len(dev_dates), dtype=bool)
            test[edges[block] : edges[block + 1]] = True
            train = ~test
            trail = greedy_select(
                dev_target[train], dev_matrix[train], candidates, GREEDY_STEPS, None
            )
            members = [step["factor_index"] for step in trail]
            signs = [step["sign"] for step in trail]
            for rank, member in enumerate(members, start=1):
                pick_counter.setdefault(formal.loc[member, "record_id"], []).append(rank)
            fold_curve = []
            for k in range(1, len(members) + 1):
                test_ic = composite_daily_ic(
                    dev_target[test], dev_matrix[test], members[:k], signs[:k]
                )
                fold_curve.append(
                    {
                        "k": k,
                        "test_mean_ic": float(np.nanmean(test_ic)),
                        "test_ir": _ir(test_ic),
                    }
                )
            folds.append(
                {
                    "block": block,
                    "test_start": str(dev_dates[edges[block]]),
                    "test_end": str(dev_dates[edges[block + 1] - 1]),
                    "test_days": int(test.sum()),
                    "picks": [formal.loc[m, "record_id"] for m in members],
                    "curve": fold_curve,
                }
            )
        oos_ir = np.array([[c["test_ir"] for c in f["curve"]] for f in folds], dtype=np.float64)
        oos_ic = np.array(
            [[c["test_mean_ic"] for c in f["curve"]] for f in folds], dtype=np.float64
        )
        mean_oos_ir = np.nanmean(oos_ir, axis=0)
        stability = sorted(
            (
                {
                    "record_id": rid,
                    "component_id": str(
                        formal.loc[formal["record_id"] == rid, "component_id"].iloc[0]
                    ),
                    "folds_selected": len(ranks),
                    "best_rank": int(min(ranks)),
                    "mean_rank": float(np.mean(ranks)),
                }
                for rid, ranks in pick_counter.items()
            ),
            key=lambda r: (-r["folds_selected"], r["mean_rank"]),
        )
        variant_out["cv"] = {
            "blocks": CV_BLOCKS,
            "folds": folds,
            "mean_test_ir_by_k": mean_oos_ir.tolist(),
            "mean_test_mean_ic_by_k": np.nanmean(oos_ic, axis=0).tolist(),
            "best_k_by_mean_test_ir": (
                int(np.nanargmax(mean_oos_ir) + 1)
                if np.isfinite(mean_oos_ir).any()
                else None
            ),
            "selection_stability": stability[:40],
        }
        selection[variant] = variant_out

    results["selection"] = selection
    progress.write_text("stage1 selection done\n", encoding="utf-8")

    # ------------------------------------------------------- stage 2: portfolios
    portfolio_specs: dict[str, list[str]] = {}
    sign_lookup: dict[str, dict[str, float]] = {}
    for variant in ("raw", "neutral"):
        for mode in ("free", "one_per_component"):
            curve = selection[variant][mode]["curve"]
            sign_lookup[f"{variant}__{mode}"] = {c["record_id"]: c["sign"] for c in curve}
            for k in (1, 3, 5, 10):
                if len(curve) >= k:
                    portfolio_specs[f"{variant}__{mode}__k{k}"] = [
                        c["record_id"] for c in curve[:k]
                    ]
    needed = sorted({rid for members in portfolio_specs.values() for rid in members})
    stage2_jobs = [
        (day, str(panel_shards[day]), str(label_shards[day]), needed) for day in list(dates)
    ]
    stage2: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for index, item in enumerate(
            pool.map(_portfolio_day, stage2_jobs, chunksize=4), start=1
        ):
            if item is not None:
                stage2.append(item)
            if index % 50 == 0 or index == len(stage2_jobs):
                progress.write_text(
                    f"stage2 {index}/{len(stage2_jobs)}\n", encoding="utf-8"
                )
    stage2.sort(key=lambda item: item["date"])
    s2_dates = np.array([item["date"] for item in stage2])
    s2_masks = _period_masks(s2_dates)
    index_of = {rid: i for i, rid in enumerate(needed)}

    portfolios = []
    for name, members in portfolio_specs.items():
        key = "__".join(name.split("__")[:2])
        sign_map = sign_lookup[key]
        idx = [index_of[rid] for rid in members]
        sgn = np.array([sign_map[rid] for rid in members], dtype=np.float64)
        spreads = np.full(len(stage2), np.nan)
        for position, item in enumerate(stage2):
            score = (item["ranks"][:, idx].astype(np.float64) * sgn).sum(axis=1)
            ret = item["demeaned_bps"]
            order = np.argsort(score)
            cut = max(int(round(0.1 * len(score))), 1)
            spreads[position] = ret[order[-cut:]].mean() - ret[order[:cut]].mean()
        row: dict[str, Any] = {"portfolio": name, "members": members}
        for period in ("dev", "q2"):
            block = spreads[s2_masks[period]]
            block = block[np.isfinite(block)]
            row[f"{period}_days"] = int(block.size)
            row[f"{period}_decile_spread_bps_mean"] = (
                float(block.mean()) if block.size else None
            )
            row[f"{period}_decile_spread_bps_t"] = (
                float(block.mean() / (block.std(ddof=1) / np.sqrt(block.size)))
                if block.size > 5 and block.std(ddof=1) > 0
                else None
            )
        portfolios.append(row)
    results["portfolios"] = portfolios

    results["inputs"] = {
        "panel_root": str(panel_root),
        "label_root": str(label_root),
        "published_daily_ic": str(args.published_daily_ic),
        "published_period_summary": str(args.published_period_summary),
        "l1_bars_cache": str(args.l1_bars),
        "order_flow_cache": str(args.order_flow),
        "registry_path": str(args.registry_path),
        "registry_hash": registry.registry_hash,
        "label_column": LABEL_COLUMN,
        "style_columns": list(STYLE_COLUMNS),
        "dev_window": ["2025-01-02", DEV_END],
        "q2_observation_window": [Q2_START, Q2_END],
        "greedy_steps": GREEDY_STEPS,
        "cv_blocks": CV_BLOCKS,
        "min_names": MIN_NAMES,
        "workers": int(args.workers),
    }
    results["boundaries"] = [
        "2026Q2 is an observation window, not a clean out-of-sample test; it has "
        "been inspected repeatedly by earlier reports.",
        "Style neutralisation is an observational control, not a causal experiment.",
        "Returns are gross of transaction cost and of the 09:35 anchor-age risk "
        "documented in the 2026-08-28 diagnosis.",
    ]
    results["status"] = "success"
    (run_root / "FACTOR_CONTRIBUTION_RESULT.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
    )
    np.savez_compressed(
        run_root / "daily_ic_tensors.npz",
        dates=dates,
        n_names=n_names,
        mean_return_bps=mean_return_bps,
        exact_rank_ic=exact_ic.astype(np.float32),
        raw_cov_target=tensors["raw"]["cov_target"].astype(np.float32),
        neutral_cov_target=tensors["neutral"]["cov_target"].astype(np.float32),
        factor_columns=np.array(factor_columns),
    )
    progress.write_text("done\n", encoding="utf-8")
    print("[done]", run_root / "FACTOR_CONTRIBUTION_RESULT.json", flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel-root", required=True)
    parser.add_argument("--label-root", required=True)
    parser.add_argument("--published-daily-ic", required=True)
    parser.add_argument("--published-period-summary", required=True)
    parser.add_argument("--l1-bars", required=True)
    parser.add_argument("--order-flow", required=True)
    parser.add_argument("--registry-path", default=str(REGISTRY_PATH))
    parser.add_argument("--output-root", required=True)
    parser.add_argument(
        "--workers", type=int, default=int(os.environ.get("SIRUI_COMPUTE_WORKERS", "16"))
    )
    parser.add_argument("--max-days", type=int, default=0)
    return parser


if __name__ == "__main__":
    run(build_parser().parse_args())
