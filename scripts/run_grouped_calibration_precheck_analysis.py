"""All registered SZSE precheck diagnostics, without selecting final bucket counts."""
from __future__ import annotations
import argparse
from concurrent.futures import ProcessPoolExecutor
import multiprocessing
import os
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy.stats import spearmanr
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.grouped_calibration_precheck import (
    KERNELS, INTEGER_KERNELS, BucketBoundaryCache, assign_buckets, bucket_boundaries, crossfit_prediction,
    evaluate_scheme, evaluation_metrics, hierarchical_centers, market_bucket_error,
    selected_dates, sha256, shared_leave_one_centers, stock_weights, validate_panel, validate_l2_counts,
    validate_analysis_acceptance, variance_decomposition)
from fetch_grouped_calibration_precheck_rqdata import STYLES
from _grouped_calibration_checkpoints import AnalysisCheckpoints, checkpoint_identity, restore_predictions


def family(kernel):
    return ("activity" if kernel in KERNELS[:2] else "quantity" if kernel == KERNELS[2]
            else "price" if kernel in KERNELS[3:5] else "marketability")


def flatten_metrics(metrics):
    out = {}
    for name, value in metrics.items():
        if isinstance(value, dict):
            if name == "fallback_reasons":
                out[name] = json.dumps(value, sort_keys=True)
            else:
                out.update({name + "__" + k: v for k, v in value.items()})
        else:
            out[name] = value
    return out


def reference_metrics(f, kernel, ordinal, fixed_price=False, shared_loo=None):
    value = kernel + "__median"
    base = f[["date", "code", value]].rename(columns={value: "median"}).copy()
    base["group"] = base.code.astype(str)
    if fixed_price:
        price = assign_buckets(f.log_prev_close, np.log([5, 10, 20, 40]))
        base["group"] = base.group + ":" + pd.Series(price, index=base.index).astype(str)
        base.loc[price == -1, "group"] = np.nan
    base["parity"] = base.date.map(ordinal) % 2
    centers = []
    for held in [0, 1]:
        train = base[(base.parity != held) & np.isfinite(base["median"]) & (base["median"] > 0)]
        center = train.groupby("group", observed=True).median(numeric_only=True)[["median"]].rename(columns={"median": "center"})
        evaluated = base[base.parity == held].merge(center, on="group", how="left")
        centers.append(evaluated)
    joined = pd.concat(centers, ignore_index=True)
    shared = shared_loo if shared_loo is not None else shared_leave_one_centers(f, kernel)
    joined = joined.merge(shared[["code", "loo_center"]], on="code", how="left")
    absent = joined.center.isna()
    joined["center"] = joined.center.fillna(joined.loo_center)
    stocks, metrics = evaluation_metrics(joined.code, joined["median"], joined.center)
    metrics.update(fallback_stock_day_fraction=float(absent.mean()), fallback_reasons={"missing_opposite_half": int(absent.sum())})
    return metrics, stocks


def fit_predictions(f, conf):
    coefficients, fits, stability, scores, saved_predictions = [], [], [], [], []
    for kernel in KERNELS[:5]:
        group = family(kernel)
        models = ["slim"] + (["full"] if group in ["activity", "price"] else [])
        if group == "activity":
            models += ["daily", "slim_market"]
        for model in models:
            if model == "full":
                features = ["rq_" + s for s in STYLES] + [c for c in f if c.startswith("industry__")]
                alphas = conf["regression"]["full_alphas"]
            else:
                key = ("daily_activity" if model == "daily" else "slim_activity" if group == "activity"
                       else "slim_price" if group == "price" else "slim_qty")
                features = conf["regression"][key] + (["log_trades_t1"] if model == "slim_market" else [])
                alphas = [0]
            predictions, coefs, fit_rows = crossfit_prediction(f, "y_" + kernel, features, alphas,
                conf["seed"], conf["regression"]["max_train"], conf["regression"]["folds"], workers=int(os.environ.get("SIRUI_PRECHECK_FIT_WORKERS", "1")),
                # 完整行业哑变量与截距共线；系数审计需要固定同一求解器选解。
                solver="highs" if model == "full" else os.environ.get("SIRUI_PRECHECK_FIT_SOLVER", "highs"))
            for row in coefs:
                row.update(kernel=kernel, model=model)
            for row in fit_rows:
                row.update(kernel=kernel, model=model)
            coefficients.extend(coefs)
            fits.extend(fit_rows)
            score_rows = [row for row in fit_rows if row["fold"] == -1]
            chosen = max(score_rows, key=lambda row: (np.nan_to_num(row["oof_fit"], nan=-np.inf), -row["alpha"]))["alpha"] if score_rows else None
            for row in score_rows:
                scores.append({**row, "selected_penalty": row["alpha"] == chosen})
            name = "pred_" + kernel + "__" + model
            f[name] = predictions[str(chosen)] if chosen is not None else np.nan
            for alpha in predictions:
                pred = f[["date", "code"]].copy()
                pred["prediction"] = predictions[alpha]
                pred["kernel"], pred["model"], pred["alpha"] = kernel, model, float(alpha)
                saved_predictions.append(pred)
    c = pd.DataFrame(coefficients)
    if not c.empty:
        stability = c.groupby(["kernel", "model", "alpha", "feature"], sort=False).coefficient.agg(["min", "max"]).reset_index().to_dict("records")
    return coefficients, fits, stability, scores, pd.concat(saved_predictions, ignore_index=True) if saved_predictions else pd.DataFrame()


def scheme_groups(f, kernel, scheme, k, mode, boundary_cache=None):
    if scheme in ["board", "rq_industry"]:
        return pd.factorize(f[scheme], sort=True)[0], []
    if scheme == "price_fixed":
        edges = np.log([5, 10, 20, 40])
        return assign_buckets(f.log_prev_close, edges), edges.tolist()
    if scheme == "size_liquidity_grid":
        size_edges = bucket_boundaries(f.rq_size, f.code, 2)
        liquidity_edges = bucket_boundaries(f.rq_liquidity, f.code, 3)
        a, b = assign_buckets(f.rq_size, size_edges), assign_buckets(f.rq_liquidity, liquidity_edges)
        return np.where((a >= 0) & (b >= 0), a * (len(liquidity_edges) + 1) + b, -1), [size_edges.tolist(), liquidity_edges.tolist()]
    col = "pred_" + kernel + "__" + scheme.split("_", 1)[1] if scheme.startswith("pred_") else scheme
    if boundary_cache is None:
        edges = bucket_boundaries(f[col], f.code, k, mode)
    else:
        if col not in boundary_cache:
            boundary_cache[col] = BucketBoundaryCache(f[col], f.code)
        edges = boundary_cache[col].boundaries(k, mode)
    return assign_buckets(f[col], edges), edges.tolist()


_ANALYSIS_CONTEXT = None
_SHARED_CENTERS = {}


def _analysis_context(frame, conf, ordinal, extra=None):
    global _ANALYSIS_CONTEXT, _SHARED_CENTERS
    _ANALYSIS_CONTEXT = (frame, conf, ordinal, extra)
    _SHARED_CENTERS = {}


def _parallel_jobs(function, jobs, frame, conf, ordinal=None, extra=None):
    workers = int(os.environ.get("SIRUI_PRECHECK_ANALYSIS_WORKERS", "1"))
    if workers <= 1:
        return [function(job, (frame, conf, ordinal, extra)) for job in jobs]
    method = "fork" if os.name == "posix" else "spawn"
    with ProcessPoolExecutor(max_workers=min(workers, len(jobs)), mp_context=multiprocessing.get_context(method),
                             initializer=_analysis_context, initargs=(frame, conf, ordinal, extra)) as pool:
        return list(pool.map(function, jobs))


def _stock_kernel(kernel, context=None):
    f, conf, ordinal = (context if context is not None else _ANALYSIS_CONTEXT)[:3]
    curves, support, errors, boundaries, annual = [], [], [], [], []
    boundary_cache = {} if os.environ.get("SIRUI_PRECHECK_CACHE", "1") == "1" else None
    shared = shared_leave_one_centers(f, kernel)
    for reference in ["shared", "single_stock"] + (["single_stock_price"] if kernel in KERNELS[2:5] else []):
        if reference == "shared":
            metrics, _, stocks, _ = evaluate_scheme(f, np.zeros(len(f)), kernel, shared)
        else:
            metrics, stocks = reference_metrics(f, kernel, ordinal, reference == "single_stock_price", shared)
        tag = dict(kernel=kernel, scheme_id=reference, requested_k=1, mode="reference")
        curves.append({**tag, **flatten_metrics(metrics)})
        errors.append(stocks.assign(**tag))
    for registration, scheme in enumerate(conf["scheme_registry"][family(kernel)]):
        categorical = scheme in ["board", "rq_industry", "price_fixed", "size_liquidity_grid"]
        for mode in (["equal_frequency", "prediction_equal_width"] if scheme.startswith("pred_") else ["equal_frequency"]):
            for k in ([1] if categorical else conf["stock_k"]):
                groups, edges = scheme_groups(f, kernel, scheme, k, mode, boundary_cache)
                metrics, centers, stocks, rows = evaluate_scheme(f, groups, kernel, shared)
                tag = dict(kernel=kernel, scheme_id=scheme, registration=registration, requested_k=k, mode=mode)
                curves.append({**tag, "actual_k": len(np.unique(groups[groups >= 0])), **flatten_metrics(metrics)})
                support.append(centers.assign(**tag))
                errors.append(stocks.assign(**tag))
                boundaries.append({**tag, "edges": json.dumps(edges), "actual_k": len(np.unique(groups[groups >= 0]))})
                for year in ["2024", "2025", "2026H1"]:
                    yf = rows[rows.date.astype(str).str.startswith(year[:4])]
                    yc, _ = hierarchical_centers(yf, leave_one=False)
                    if not yc.empty:
                        positive = yf[yf["median"] > 0].groupby("group", observed=True).positive_count.sum()
                        yc["positive_pairs"] = yc.group.map(positive)
                        annual.append(yc.assign(year=year, **tag))
    return {"stock_curves": pd.DataFrame(curves), "group_support": pd.concat(support, ignore_index=True),
            "stock_errors": pd.concat(errors, ignore_index=True), "boundaries": pd.DataFrame(boundaries),
            "annual_centers": pd.concat(annual, ignore_index=True) if annual else pd.DataFrame()}



def analyze_stock(f, conf, ordinal):
    results = _parallel_jobs(_stock_kernel, list(KERNELS), f, conf, ordinal)
    return {name: pd.concat([result[name] for result in results], ignore_index=True) for name in results[0]}


def _price_slope(job, context=None):
    f = (context if context is not None else _ANALYSIS_CONTEXT)[0]
    kernel, side = job
    keep = f.log_prev_close < np.log(5) if side == "lt5" else f.log_prev_close >= np.log(5)
    a = f.loc[keep, ["code", "log_prev_close", "y_" + kernel]].dropna()
    if len(a) <= 1:
        return None
    solver = os.environ.get("SIRUI_PRECHECK_MECHANISM_SOLVER", "highs")
    if solver not in ("highs", "highs-ds", "highs-ipm"):
        raise ValueError("unsupported mechanism regression solver")
    before = time.perf_counter()
    reg = __import__("sklearn.linear_model", fromlist=["QuantileRegressor"]).QuantileRegressor(alpha=0, solver=solver)
    reg.fit(a[["log_prev_close"]], a["y_" + kernel], sample_weight=stock_weights(a.code))
    print(json.dumps({"task": "price_slope", "kernel": kernel, "price_range": side,
                      "stock_days": len(a), "seconds": time.perf_counter() - before}), flush=True)
    return {"kernel": kernel, "price_range": side, "slope": float(reg.coef_[0]),
            "intercept": float(reg.intercept_), "stock_days": len(a)}


def mechanisms(f):
    rows, bins, frequencies = [], [], []
    for kernel in KERNELS:
        xs = (["log_trades_20d", "log_amount_20d", "rq_one_month_share_turnover", "rq_size"] if kernel in KERNELS[:2]
              else ["log_prev_close", "log_lots_per_trade_20d"] if kernel == KERNELS[2] else ["log_prev_close"])
        for outcome in ["y_" + kernel] + (["qty_zero_fraction"] if kernel == KERNELS[2] else []):
            for x in xs:
                keep = np.isfinite(f[x]) & np.isfinite(f[outcome])
                a = f.loc[keep, list(dict.fromkeys(["code", x, outcome]))]
                rho = float(spearmanr(a[x], a[outcome]).statistic) if len(a) > 1 else np.nan
                rows.append({"kernel": kernel, "outcome": outcome, "feature": x, "spearman": rho, "stock_days": len(a)})
                edges = bucket_boundaries(a[x], a.code, 20)
                grouped = a.assign(bin=assign_buckets(a[x], edges)).groupby("bin", observed=True)
                bf = grouped.agg(x=(x, "median"), y=(outcome, "median"), stock_days=("code", "size")).reset_index()
                bins.extend(bf.assign(kernel=kernel, outcome=outcome, feature=x).to_dict("records"))
    jobs = [(kernel, side) for kernel in KERNELS[3:5] for side in ("lt5", "ge5")]
    slope_frame = f[["code", "log_prev_close", *["y_" + k for k in KERNELS[3:5]]]]
    slopes = [row for row in _parallel_jobs(_price_slope, jobs, slope_frame, {}) if row is not None]
    for value, count in f["theta_qty__median"].value_counts().head(20).items():
        candidates = np.arange(1, 10001)
        matching = candidates[np.abs(np.log1p(1 / candidates) - value) <= 1e-12]
        frequencies.append({"median": value, "stock_days": count, "ln_ratio_k": int(matching[0]) if len(matching) else None})
    return {"mechanism_correlations": pd.DataFrame(rows), "mechanism_bins": pd.DataFrame(bins),
            "price_slopes": pd.DataFrame(slopes), "quantity_atoms": pd.DataFrame(frequencies)}


def market_analysis(f, conf):
    columns = [k + "__median" for k in KERNELS]
    clean = f[["date", *columns]].copy()
    clean[columns] = clean[columns].where(clean[columns] > 0)
    centers = clean.groupby("date", sort=True)[columns].median().reset_index()
    market = f[["date", *conf["market_features"]]].drop_duplicates("date")
    centers = centers.merge(market, on="date", validate="one_to_one")
    blocks = pd.to_datetime(centers.date).dt.to_period("Q").astype(str)
    correlations, curves = [], []
    for kernel in KERNELS:
        y = np.log(centers[kernel + "__median"].where(centers[kernel + "__median"] > 0))
        for feature in conf["market_features"]:
            x = centers[feature]
            keep = np.isfinite(x) & np.isfinite(y)
            correlations.append({"kernel": kernel, "feature": feature, "pearson": float(np.corrcoef(x[keep], y[keep])[0, 1]) if keep.sum() > 1 else np.nan,
                                 "days": int(keep.sum())})
            for k in conf["market_k"]:
                curves.append({"kernel": kernel, "feature": feature, "requested_k": k,
                               "quarter_loo_abs_log_error": market_bucket_error(x, y, blocks, k),
                               "in_sample_abs_log_error": market_bucket_error(x, y, blocks, k, False)})
    return {"daily_centers": centers, "market_correlations": pd.DataFrame(correlations), "market_curves": pd.DataFrame(curves)}


def _cell_scheme(job, context=None, shared_loo=None):
    context = context if context is not None else _ANALYSIS_CONTEXT
    f, conf, _ = context[:3]
    extra = context[3] if len(context) > 3 else None
    kernel, scheme, mode, k = job
    rows, errors = [], []
    if shared_loo is None:
        if extra is not None:
            shared_loo = extra["shared"][kernel]
        elif context is not None:
            shared_loo = shared_leave_one_centers(f, kernel)
        else:
            if kernel not in _SHARED_CENTERS:
                _SHARED_CENTERS[kernel] = shared_leave_one_centers(f, kernel)
            shared_loo = _SHARED_CENTERS[kernel]
    stocks, _ = scheme_groups(f, kernel, scheme, k, mode,
        extra["boundaries"] if extra is not None else None)
    market = ["log_trades_t1"] if kernel in KERNELS[:2] else conf["market_features"]
    single_market = None
    for variable in market:
        day_features = f[["date", variable]].drop_duplicates("date")
        for km in conf["cell_market_k"]:
            if extra is None:
                edges = bucket_boundaries(day_features[variable], day_features.date, km)
                markets = assign_buckets(f[variable], edges)
                eligible = {m: f.loc[markets == m, "date"].unique() for m in range(len(edges) + 1)}
            else:
                edges, markets, eligible = extra["markets"][(variable, km)]
            groups = np.where((stocks >= 0) & (markets >= 0), stocks * (len(edges) + 1) + markets, -1)
            if extra is not None and km == 1 and single_market is not None and np.array_equal(markets, single_market[0]):
                metrics, centers, stock_errors, evaluated = single_market[1]
            else:
                metrics, centers, stock_errors, evaluated = evaluate_scheme(f, groups, kernel, shared_loo)
                if extra is not None and km == 1 and single_market is None:
                    single_market = (markets, (metrics, centers, stock_errors, evaluated))
            tag = dict(kernel=kernel, scheme_id=scheme, requested_k=k, mode=mode, market_feature=variable, market_k=km)
            errors.append({**tag, **flatten_metrics(metrics)})
            positive = evaluated[np.isfinite(evaluated["median"]) & (evaluated["median"] > 0) & evaluated.group.notna()]
            grouped = positive.groupby(["group", "date"], observed=True).agg(stocks=("code", "nunique"), pairs=("positive_count", "sum"))
            support_by_group = {g: sub.droplevel("group") for g, sub in grouped.groupby(level="group", sort=False)}
            evaluated_by_group = dict(tuple(evaluated.groupby("group", observed=True, sort=False)))
            empty_support = pd.DataFrame(columns=["stocks", "pairs"])
            empty_evaluation = evaluated.iloc[:0]
            for g in range(max(int(stocks.max()) + 1, 1) * (len(edges) + 1)):
                eligible_days = eligible[g % (len(edges) + 1)]
                sub = support_by_group.get(g, empty_support)
                values = sub.reindex(eligible_days, fill_value=0)
                er = evaluated_by_group.get(g, empty_evaluation)
                _, cell_metrics = evaluation_metrics(er.code, er["median"], er.evaluation_center)
                rows.append({**tag, "group": g, "selected_days": len(eligible_days), "supported_days": len(sub),
                             "unsupported_cell_days": len(eligible_days) - len(sub),
                             "stocks_median": float(values.stocks.median()), "stocks_min": float(values.stocks.min()),
                             "pairs_median": float(values.pairs.median()), "pairs_min": float(values.pairs.min()),
                             **flatten_metrics(cell_metrics)})
    return rows, errors


def cell_analysis(f, conf):
    jobs = []
    for kernel in KERNELS:
        schemes = [s for s in conf["scheme_registry"][family(kernel)] if s not in ["board", "rq_industry", "size_liquidity_grid", "price_fixed"]]
        for scheme in schemes:
            for mode in (["equal_frequency", "prediction_equal_width"] if scheme.startswith("pred_") else ["equal_frequency"]):
                for k in conf["cell_stock_k"]:
                    jobs.append((kernel, scheme, mode, k))
    extra = None
    if os.environ.get("SIRUI_PRECHECK_CACHE", "1") == "1":
        features = set(conf["market_features"]) | {"log_trades_t1"}
        boundaries, markets = {}, {}
        for kernel, scheme, _, _ in jobs:
            col = "pred_" + kernel + "__" + scheme.split("_", 1)[1] if scheme.startswith("pred_") else scheme
            features.add(col)
            if col not in boundaries:
                boundaries[col] = BucketBoundaryCache(f[col], f.code)
        for variable in sorted(set(conf["market_features"]) | {"log_trades_t1"}):
            days = f[["date", variable]].drop_duplicates("date")
            cache = BucketBoundaryCache(days[variable], days.date)
            for km in conf["cell_market_k"]:
                edges = cache.boundaries(km)
                labels = assign_buckets(f[variable], edges)
                eligible = {m: f.loc[labels == m, "date"].unique() for m in range(len(edges) + 1)}
                markets[(variable, km)] = (edges, labels.astype(np.int32), eligible)
        shared = {kernel: shared_leave_one_centers(f, kernel) for kernel in KERNELS}
        extra = {"boundaries": boundaries, "markets": markets, "shared": shared}
        columns = ["date", "code", *sorted(features),
                   *[kernel + suffix for kernel in KERNELS for suffix in ("__median", "__positive_count")]]
        f = f[list(dict.fromkeys(columns))]
    results = _parallel_jobs(_cell_scheme, jobs, f, conf, extra=extra)
    return {"cell_support": pd.DataFrame([row for rows, _ in results for row in rows]),
            "cell_errors": pd.DataFrame([error for _, errors in results for error in errors])}


def baseline_check(f, archive):
    existing = {r["date"]: r for r in archive["daily_values"]}
    differences = []
    for day, df in f.groupby("date", sort=True):
        old = existing[day]
        counts = len(df)
        mismatch = {"stock_day_count": {"new": counts, "archive": old["stock_day_count"]}} if counts != old["stock_day_count"] else {}
        for kernel in KERNELS[:2]:
            new = float(df.loc[df[kernel + "__median"] > 0, kernel + "__median"].median())
            if new != old[kernel + "__median"]:
                mismatch[kernel] = {"new": new, "archive": old[kernel + "__median"]}
        if mismatch:
            differences.append({"date": day, "differences": mismatch})
    return {"consistent": not differences, "differences": differences, "compared_dates": f.date.nunique()}


def plots(tables, out):
    for name in ["stock_curves", "market_curves"]:
        data = tables[name]
        fig, axes = plt.subplots(3, 2, figsize=(13, 12))
        for kernel, ax in zip(KERNELS, axes.flat):
            sub = data[data.kernel == kernel]
            key = "scheme_id" if name == "stock_curves" else "feature"
            y = "stock_equal__abs_e_median" if name == "stock_curves" else "quarter_loo_abs_log_error"
            grouping = [key, "mode"] if name == "stock_curves" else key
            for label, group in sub.groupby(grouping, sort=False):
                if name == "stock_curves":
                    scheme, mode = label
                    if mode == "reference":
                        ax.axhline(group[y].iloc[0], linestyle=":", label=scheme)
                    else:
                        ax.plot(group.requested_k, group[y], marker=".",
                                linestyle="--" if mode == "prediction_equal_width" else "-",
                                label=scheme + " / " + mode)
                else:
                    ax.plot(group.requested_k, group[y], marker=".", label=label)
            ax.set_title(kernel); ax.set_xlabel("K"); ax.set_ylabel(y); ax.legend(fontsize=6)
        fig.tight_layout(); fig.savefig(out / (name + ".png"), dpi=130); plt.close(fig)
    for kernel in KERNELS:
        bins = tables["mechanism_bins"]
        sub = bins[bins.kernel == kernel]
        fig, ax = plt.subplots(figsize=(8, 5))
        for (outcome, feature), g in sub.groupby(["outcome", "feature"], sort=False):
            ax.plot(g.x, g.y, marker=".", label=outcome + " / " + feature)
        ax.legend(fontsize=7); ax.set_title(kernel); fig.tight_layout()
        fig.savefig(out / ("mechanism_" + kernel + ".png"), dpi=130); plt.close(fig)
    fig, axes = plt.subplots(3, 2, figsize=(12, 10))
    daily = tables["daily_centers"]
    for kernel, ax in zip(KERNELS, axes.flat):
        ax.scatter(daily.log_trades_t1, np.log(daily[kernel + "__median"]), s=8)
        ax.set_title(kernel); ax.set_xlabel("t-1 log total trades"); ax.set_ylabel("log daily center")
    fig.tight_layout(); fig.savefig(out / "market_scatter.png", dpi=130); plt.close(fig)


def run_analysis(panel, conf, output, revision, canary=False, acceptance=None, config_path=None, checkpoints=None):
    start = time.perf_counter()
    f = panel.copy().reset_index(drop=True)
    validate_panel(f)
    validate_l2_counts(f)
    validate_analysis_acceptance(acceptance, canary)
    archive = json.loads((ROOT / conf["baseline"]).read_text(encoding="utf-8"))
    dates = selected_dates(ROOT / conf["dates"]["path"], conf["dates"]["sha256"], [x["date"] for x in archive["daily_values"]], conf["dates"]["count"])
    if not set(f.date).issubset(dates) or (not canary and set(f.date) != set(dates)):
        raise ValueError("panel does not cover required selected dates")
    ordinal = {day: j for j, day in enumerate(dates)}
    for label in sorted(f.rq_industry.dropna().unique()):
        f["industry__" + label] = f.rq_industry.eq(label).astype(float).where(f.rq_industry.notna())
    denominator = f.theta_qty__positive_count + f.theta_qty__zero_count
    f["qty_zero_fraction"] = f.theta_qty__zero_count / denominator.where(denominator > 0)
    output.mkdir(parents=True, exist_ok=True)
    stages, tables, resumed_stages, checkpoint_seconds = {}, {}, [], {}
    for name, function in [("predictions", lambda: fit_predictions(f, conf)), ("stock", lambda: analyze_stock(f, conf, ordinal)),
                            ("mechanisms", lambda: mechanisms(f)), ("market", lambda: market_analysis(f, conf)),
                            ("cells", lambda: cell_analysis(f, conf))]:
        before = time.perf_counter()
        cached = checkpoints.load(name) if checkpoints is not None else None
        if cached is not None:
            payload, stages[name] = cached
            if name == "predictions":
                restore_predictions(f, payload.pop("selected_predictions"))
            tables.update(payload)
            resumed_stages.append(name)
            print(json.dumps({"stage": name, "resumed": True, "original_seconds": stages[name]}), flush=True)
            (output / "progress.json").write_text(json.dumps({"stage": name, "resumed": True,
                "updated_at": datetime.now(timezone.utc).isoformat()}) + "\n")
            continue
        result = function()
        if name == "predictions":
            coefficients, fits, stability, scores, predictions = result
            payload = dict(coefficients=pd.DataFrame(coefficients), prediction_fits=pd.DataFrame(fits), coefficient_stability=pd.DataFrame(stability),
                           prediction_scores=pd.DataFrame(scores), predictions=predictions)
        else:
            payload = result
        tables.update(payload)
        stages[name] = time.perf_counter() - before
        if checkpoints is not None:
            saving = time.perf_counter()
            saved = dict(payload)
            if name == "predictions":
                saved["selected_predictions"] = f[["date", "code", *[c for c in f if c.startswith("pred_")]]]
            checkpoints.save(name, saved, stages[name])
            checkpoint_seconds[name] = time.perf_counter() - saving
        print(json.dumps({"stage": name, "seconds": stages[name]}), flush=True)
        (output / "progress.json").write_text(json.dumps({"stage": name, "updated_at": datetime.now(timezone.utc).isoformat()}) + "\n")
    before = time.perf_counter()
    variance, distribution = [], []
    for kernel in KERNELS:
        for stock_key in ["code"] + (["stock_price"] if kernel in KERNELS[2:5] else []):
            f["stock_price"] = f.code + ":" + pd.Series(assign_buckets(f.log_prev_close, np.log([5, 10, 20, 40]))).astype(str)
            valid = f if stock_key == "code" else f[np.isfinite(f.log_prev_close)]
            variance.extend({"kernel": kernel, "stock_key": stock_key, **row} for row in variance_decomposition(valid, "y_" + kernel, stock_key))
        x = f[kernel + "__median"]
        distribution.append({"kernel": kernel, "stock_days": len(f), "positive_days": int((x > 0).sum()), "missing_days": int(x.isna().sum()),
                             "positive_pairs": int(f[kernel + "__positive_count"].sum()), "zero_pairs": int(f[kernel + "__zero_count"].sum()),
                             "missing_pairs": int(f[kernel + "__missing_count"].sum()), "distinct_stock_day_centers": int(x.nunique()),
                             **{f"p{p}": float(x.quantile(p / 100)) for p in [0, 1, 10, 50, 90, 99, 100]}})
    tables.update(variance=pd.DataFrame(variance), distributions=pd.DataFrame(distribution))
    folder = output / "tables"; folder.mkdir(exist_ok=True)
    for name, table in tables.items():
        table.to_parquet(folder / (name + ".parquet"), index=False)
        table.to_csv(folder / (name + ".csv"), index=False)
    stages["variance_and_publication"] = time.perf_counter() - before
    before = time.perf_counter()
    (output / "plots").mkdir(exist_ok=True)
    plots(tables, output / "plots")
    stages["plots"] = time.perf_counter() - before
    baseline = baseline_check(f, archive)
    checks = dict(acceptance or {})
    checks.update(unique_keys=True, forbidden_fields_absent=True, required_dates=set(f.date) == set(dates))
    required = ["l2_complete", "timing_gate", "counts_conserved", "rq_dates_verified", "unique_keys", "forbidden_fields_absent", "required_dates", "guard_success"]
    result = {"status": "canary_complete" if canary else "complete" if all(checks.get(c) is True for c in required) else "awaiting_acceptance",
              "revision": revision, "date_count": int(f.date.nunique()), "expected_date_count": len(dates), "completed_dates": sorted(f.date.unique()), "stock_days": len(f),
              "checks": checks, "baseline_consistency": baseline, "input_coverage": {c: float(f[c].notna().mean()) for c in conf["market_features"] + ["log_prev_close", "rq_industry", "log_specific_risk", "raw_beta"]},
              "defaults": {"mechanism_weighting": "stock_day_equal Spearman; stock_equal boundaries and regression", "variance_shares": "divide by total; covariance remainder reported",
                           "cell_schemes": "all registered numeric and prediction schemes, both boundary modes", "full_prediction_styles": STYLES,
                           "omitted_panel_descriptors": ["rq_returns_on_asset"], "single_stock_empty_reference": "shared stock leave-one center",
                           "market_boundaries": "archived linear quantiles; equality to upper bin for market error; lower bin for cross cells",
                           "cell_market_boundaries": "day equal weighted inverted CDF", "full_alpha_selection": "highest outer OOF fit; smaller alpha on ties", "seed": conf["seed"], "analysis_workers": int(os.environ.get("SIRUI_PRECHECK_ANALYSIS_WORKERS", "1")),
                           "fit_workers": int(os.environ.get("SIRUI_PRECHECK_FIT_WORKERS", "1")),
                           "fit_solver": os.environ.get("SIRUI_PRECHECK_FIT_SOLVER", "highs"),
                           "full_fit_solver": "highs",
                           "mechanism_solver": os.environ.get("SIRUI_PRECHECK_MECHANISM_SOLVER", "highs"),
                           "cached_preprocessing": os.environ.get("SIRUI_PRECHECK_CACHE", "1") == "1",
                           "standardization": "complete training fold before sampling", "stock_folds": "all L2 pool stocks",
                           "stock_equal_boundaries": "each stock has total weight one over finite feature days",
                           "conditional_variance_weighting": "physical stock code; effects may use stock by price",
                           "quantity_zero_fraction": "zero/(positive+zero); missing pairs excluded"},
              "tables": list(tables), "performance": {"stages": stages, "total_seconds": time.perf_counter() - start,
                  "resumed_stages": resumed_stages, "checkpoint_seconds": checkpoint_seconds}, "config_sha256": sha256(config_path or ROOT / "因子/algobench/configs/grouped_calibration_precheck_szse_v1.yaml")}
    (output / "RESULT.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, default=lambda x: int(x) if isinstance(x, np.integer) else str(x)) + "\n")
    return result


def benchmark_training_cap(panel, conf, run_root, revision):
    """Measure all capped fits on replicated canary rows; publish performance only."""
    start = time.perf_counter()
    repetitions = 40
    f = pd.concat([panel] * repetitions, ignore_index=True)
    for label in sorted(f.rq_industry.dropna().unique()):
        f["industry__" + label] = f.rq_industry.eq(label).astype(float).where(f.rq_industry.notna())
    coefficients, fits, _, _, _ = fit_predictions(f, conf)
    folds = [row for row in fits if row["fold"] >= 0]
    complete = bool(folds) and all(row["train_used"] == conf["regression"]["max_train"] for row in folds)
    result = {"status": "complete" if complete else "insufficient_cap_support", "revision": revision,
              "purpose": "performance only; repeated canary rows do not estimate full-period coefficients",
              "source_stock_days": len(panel), "replications": repetitions, "benchmark_rows": len(f),
              "training_cap": conf["regression"]["max_train"], "fit_workers": int(os.environ.get("SIRUI_PRECHECK_FIT_WORKERS", "1")),
              "panel_sha256": sha256(run_root / "panel/precheck_panel.parquet"),
              "seconds": time.perf_counter() - start, "fits": fits, "coefficients": coefficients}
    (run_root / "performance/training-cap-benchmark.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({key: result[key] for key in ["status", "seconds", "benchmark_rows", "training_cap"]}), flush=True)
    if not complete:
        raise ValueError("every benchmark training fold must reach the frozen cap")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-root", type=Path, required=True)
    p.add_argument("--output", type=Path)
    p.add_argument("--config", type=Path, default=ROOT / "因子/algobench/configs/grouped_calibration_precheck_szse_v1.yaml")
    p.add_argument("--revision", required=True)
    p.add_argument("--canary", action="store_true")
    p.add_argument("--acceptance", type=Path)
    p.add_argument("--benchmark-training-cap", action="store_true")
    p.add_argument("--resume-checkpoints", action="store_true")
    p.add_argument("--checkpoint-root", type=Path)
    args = p.parse_args()
    conf = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    checks = json.loads(args.acceptance.read_text()) if args.acceptance else None
    panel = pd.read_parquet(args.run_root / "panel/precheck_panel.parquet")
    if args.benchmark_training_cap:
        benchmark_training_cap(panel, conf, args.run_root, args.revision)
        return
    checkpoints = AnalysisCheckpoints(args.checkpoint_root or (args.output or args.run_root) / "analysis_checkpoints",
        checkpoint_identity(args.run_root / "panel/precheck_panel.parquet", args.config, args.revision),
        resume=args.resume_checkpoints)
    run_analysis(panel, conf,
                 args.output or args.run_root, args.revision, args.canary, checks, args.config, checkpoints)


if __name__ == "__main__":
    main()
