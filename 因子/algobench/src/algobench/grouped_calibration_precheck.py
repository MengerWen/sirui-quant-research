"""Exact stock-equal diagnostics for the frozen SZSE calibration precheck."""
from __future__ import annotations

import hashlib
from concurrent.futures import ProcessPoolExecutor
import multiprocessing
import os
import re
import time
from pathlib import Path

import numpy as np
import pandas as pd

KERNELS = ("theta_wall_seconds", "theta_events", "theta_qty", "theta_price_ticks",
           "theta_bbo_ticks", "theta_marketability_ticks")
INTEGER_KERNELS = ("theta_events", "theta_price_ticks", "theta_bbo_ticks", "theta_marketability_ticks")
FORBIDDEN = re.compile(r"(?:return|(^|_)ret($|_)|label|target|forward|future|收益|(^|_)ic($|_))", re.I)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def selected_dates(path, expected_hash, frozen_dates, expected_count=200):
    path = Path(path)
    if sha256(path) != expected_hash:
        raise ValueError("selected date file hash mismatch")
    days = path.read_text(encoding="utf-8").splitlines()
    if len(days) != expected_count or days != sorted(set(days)):
        raise ValueError("selected dates must have the frozen count, ascending and unique")
    if not set(days).issubset(set(frozen_dates)):
        raise ValueError("selected date is outside the frozen calendar")
    return days


def previous_dates(days, calendar):
    calendar = list(calendar)
    if calendar != sorted(set(calendar)):
        raise ValueError("calendar must be ascending and unique")
    positions = {day: j for j, day in enumerate(calendar)}
    if any(day not in positions or positions[day] == 0 for day in days):
        raise ValueError("previous trading day unavailable")
    return {day: calendar[positions[day] - 1] for day in days}


def validate_panel(frame):
    forbidden = [str(c) for c in frame.columns if FORBIDDEN.search(str(c))]
    if forbidden:
        raise ValueError(f"forbidden panel columns: {forbidden}")
    if frame[["date", "code"]].isna().any().any() or frame.duplicated(["date", "code"]).any():
        raise ValueError("panel keys must be nonmissing and unique")


def validate_l2_counts(frame):
    candidates = frame.candidate_edge_count.to_numpy(float)
    if not np.isfinite(candidates).all() or (candidates < 0).any() or (candidates % 1 != 0).any():
        raise ValueError("invalid candidate edge counts")
    for kernel in KERNELS:
        counts = frame[[kernel + "__" + name for name in ("positive_count", "zero_count", "missing_count")]].to_numpy(float)
        if not np.isfinite(counts).all() or (counts < 0).any() or (counts % 1 != 0).any():
            raise ValueError(f"invalid support counts: {kernel}")
        total = counts.sum(axis=1)
        bad = total != candidates if kernel in KERNELS[:3] else total > candidates
        if bad.any():
            raise ValueError(f"count conservation failed: {kernel}")


def validate_analysis_acceptance(acceptance, canary=False):
    if canary:
        return
    required = ("l2_complete", "timing_gate", "counts_conserved", "rq_dates_verified")
    missing = [name for name in required if (acceptance or {}).get(name) is not True]
    if missing:
        raise ValueError(f"analysis preconditions failed: {missing}")


def stock_weights(codes):
    s = pd.Series(np.asarray(codes))
    return (1.0 / s.map(s.value_counts())).to_numpy()


def weighted_quantiles(values, weights, probabilities):
    x, w = np.asarray(values, float), np.asarray(weights, float)
    keep = np.isfinite(x) & np.isfinite(w) & (w > 0)
    if not keep.any():
        return np.full(len(probabilities), np.nan)
    order = np.argsort(x[keep], kind="stable")
    x, w = x[keep][order], w[keep][order]
    cdf = np.cumsum(w)
    indices = np.searchsorted(cdf, np.asarray(probabilities) * cdf[-1], side="left")
    return x[np.minimum(indices, len(x) - 1)]


def bucket_boundaries(values, codes, k, mode="equal_frequency"):
    values = np.asarray(values, float)
    keep = np.isfinite(values)
    values, codes = values[keep], np.asarray(codes)[keep]
    weights = stock_weights(codes)
    if k < 1:
        raise ValueError("K must be positive")
    if k == 1:
        return np.array([], float)
    if mode == "equal_frequency":
        edges = weighted_quantiles(values, weights, np.arange(1, k) / k)
    elif mode == "prediction_equal_width":
        lo, hi = weighted_quantiles(values, weights, [0.01, 0.99])
        edges = np.linspace(lo, hi, k + 1)[1:-1]
    else:
        raise ValueError(f"unknown boundary mode: {mode}")
    return np.unique(edges[np.isfinite(edges)])


class BucketBoundaryCache:
    """同一有效样本和股票权重的稳定排序只计算一次。"""
    def __init__(self, values, codes):
        values = np.asarray(values, float)
        keep = np.isfinite(values)
        values, codes = values[keep], np.asarray(codes)[keep]
        weights = stock_weights(codes)
        keep = np.isfinite(weights) & (weights > 0)
        order = np.argsort(values[keep], kind="stable")
        self.values = values[keep][order]
        self.cdf = np.cumsum(weights[keep][order])

    def quantiles(self, probabilities):
        if not len(self.values):
            return np.full(len(probabilities), np.nan)
        indices = np.searchsorted(self.cdf, np.asarray(probabilities) * self.cdf[-1], side="left")
        return self.values[np.minimum(indices, len(self.values) - 1)]

    def boundaries(self, k, mode="equal_frequency"):
        if k < 1:
            raise ValueError("K must be positive")
        if k == 1:
            return np.array([], float)
        if mode == "equal_frequency":
            edges = self.quantiles(np.arange(1, k) / k)
        elif mode == "prediction_equal_width":
            lo, hi = self.quantiles([.01, .99])
            edges = np.linspace(lo, hi, k + 1)[1:-1]
        else:
            raise ValueError(f"unknown boundary mode: {mode}")
        return np.unique(edges[np.isfinite(edges)])


def assign_buckets(values, edges):
    x = np.asarray(values, float)
    return np.where(np.isfinite(x), np.searchsorted(edges, x, side="left"), -1)


def _deletion_medians(values):
    """All one-element deletions in sorted sample order, including empty support."""
    n = len(values)
    if n == 1:
        return np.full(1, np.nan)
    ranks = np.arange(n)
    a, b = (n - 2) // 2, (n - 1) // 2
    return (values[a + (ranks <= a)] + values[b + (ranks <= b)]) / 2


def hierarchical_centers(frame, value="median", group="group", leave_one=True):
    """Daily stock median then date median; delete a stock from every day in its group."""
    f = frame[["date", "code", group, value]].copy()
    f = f[np.isfinite(f[value]) & (f[value] > 0) & f[group].notna()]
    rows, centers = [], []
    for label, gf in f.groupby(group, sort=True, observed=True):
        medians, deleted_values, deleted_codes, deleted_days = [], [], [], []
        code_ids, codes = pd.factorize(gf.code, sort=True)
        date_ids, dates = pd.factorize(gf.date, sort=True)
        x = gf[value].to_numpy(float)
        order = np.lexsort((x, date_ids))
        sorted_dates = date_ids[order]
        bounds = np.r_[0, np.flatnonzero(np.diff(sorted_dates)) + 1, len(order)]
        for j, (a, b) in enumerate(zip(bounds[:-1], bounds[1:])):
            indices = order[a:b]
            values = x[indices]
            medians.append(float(np.median(values)))
            deleted_values.append(_deletion_medians(values))
            deleted_codes.append(code_ids[indices])
            deleted_days.append(np.full(len(indices), j, dtype=int))
        medians = np.array(medians)
        center = float(np.median(medians))
        centers.append({group: label, "center": center, "stock_count": gf.code.nunique(),
                        "stock_days": len(gf), "days": len(medians)})
        if leave_one:
            other = np.tile(medians, (len(codes), 1))
            other[np.concatenate(deleted_codes), np.concatenate(deleted_days)] = np.concatenate(deleted_values)
            valid = np.isfinite(other).any(axis=1)
            centers_loo = np.full(len(codes), np.nan)
            centers_loo[valid] = np.nanmedian(other[valid], axis=1)
            rows.extend({group: label, "code": code, "loo_center": center_loo}
                        for code, center_loo in zip(codes, centers_loo))
    return (pd.DataFrame(centers, columns=[group, "center", "stock_count", "stock_days", "days"]),
            pd.DataFrame(rows, columns=[group, "code", "loo_center"]))


def shared_leave_one_centers(frame, kernel):
    f = frame[["date", "code", f"{kernel}__median"]].rename(columns={f"{kernel}__median": "median"})
    _, centers = hierarchical_centers(f.assign(group=0))
    return centers[["code", "loo_center"]]


def evaluate_scheme(frame, groups, kernel, shared_loo=None):
    f = frame[["date", "code", f"{kernel}__median", f"{kernel}__positive_count"]].rename(
        columns={f"{kernel}__median": "median", f"{kernel}__positive_count": "positive_count"}).copy()
    f["group"] = np.asarray(groups)
    f.loc[f.group == -1, "group"] = np.nan
    centers, loo = hierarchical_centers(f)
    if shared_loo is None:
        shared_loo = shared_leave_one_centers(frame, kernel)
    f = f.merge(loo, on=["group", "code"], how="left", validate="many_to_one")
    f = f.merge(shared_loo[["code", "loo_center"]].rename(columns={"loo_center": "shared_center"}),
                on="code", how="left", validate="many_to_one")
    f["fallback_reason"] = np.where(f.group.isna(), "missing_feature",
                                     np.where(f.loo_center.isna(), "empty_loo_group", ""))
    f["evaluation_center"] = f.loo_center.fillna(f.shared_center)
    stocks, metrics = evaluation_metrics(f["code"], f["median"], f["evaluation_center"])
    metrics.update(fallback_stock_day_fraction=float((f.fallback_reason != "").mean()),
                   fallback_reasons=f.fallback_reason[f.fallback_reason != ""].value_counts().to_dict(),
                   distinct_centers=int(centers.center.nunique()),
                   half_integer_groups=int(np.isclose(centers.center % 1, .5, atol=0, rtol=0).sum())
                       if kernel in INTEGER_KERNELS else 0)
    support = f.groupby("group", dropna=False, observed=True).agg(
        positive_pairs=("positive_count", "sum"), all_stock_days=("code", "size")).reset_index()
    centers = centers.merge(support, on="group", how="outer")
    return metrics, centers, stocks, f


def evaluation_metrics(codes, medians, centers):
    x, m = np.asarray(medians, float), np.asarray(centers, float)
    keep = np.isfinite(x) & (x > 0) & np.isfinite(m) & (m > 0)
    f = pd.DataFrame({"code": np.asarray(codes)[keep], "error": np.log(m[keep]) - np.log(x[keep]),
                      "lt": x[keep] < m[keep], "le": x[keep] <= m[keep]})
    stocks = f.groupby("code", sort=True).agg(e_i=("error", "median"),
                                             g_lt=("lt", "mean"), g_le=("le", "mean"),
                                             valid_days=("error", "size")).reset_index()
    stocks["v_i"] = np.maximum(stocks.g_lt - .5, 0) - np.maximum(.5 - stocks.g_le, 0)
    metrics = {"valid_stocks": len(stocks), "valid_stock_days": len(f)}
    for label, w in (("stock_equal", np.ones(len(stocks))), ("stock_day_weighted", stocks.valid_days)):
        e, v = np.abs(stocks.e_i.to_numpy()), np.abs(stocks.v_i.to_numpy())
        metrics[label] = {"abs_e_median": float(np.median(e)) if label == "stock_equal" and len(e) else float(weighted_quantiles(e, w, [.5])[0]),
                          "abs_e_mean": float(np.average(e, weights=w)) if len(e) else np.nan,
                          "abs_e_p90": float(np.quantile(e, .9)) if label == "stock_equal" and len(e) else float(weighted_quantiles(e, w, [.9])[0]),
                          "abs_v_median": float(np.median(v)) if label == "stock_equal" and len(v) else float(weighted_quantiles(v, w, [.5])[0]),
                          "v_zero_fraction": float(np.average(v == 0, weights=w)) if len(v) else np.nan}
    return stocks, metrics


def variance_decomposition(frame, value, stock_key="code"):
    f = frame[list(dict.fromkeys(["date", "code", stock_key, value]))].dropna().copy()
    f = f[np.isfinite(f[value])]
    f["date_effect"] = f.groupby("date")[value].transform("median")
    f["stock_effect"] = (f[value] - f.date_effect).groupby(f[stock_key]).transform("mean")
    f["residual"] = f[value] - f.date_effect - f.stock_effect
    rows = []
    for label, w in (("stock_equal", stock_weights(f.code)), ("stock_day_equal", np.ones(len(f)))):
        def var(x):
            return float(np.average((x - np.average(x, weights=w)) ** 2, weights=w)) if len(x) else np.nan
        variances = {name: var(f[name]) for name in ("date_effect", "stock_effect", "residual")}
        total = var(f[value])
        rows.append({"weighting": label, "total_variance": total,
                     **{name + "_variance": v for name, v in variances.items()},
                     **{name + "_share": v / total if total > 0 else np.nan for name, v in variances.items()},
                     "covariance_remainder_share": 1 - sum(variances.values()) / total if total > 0 else np.nan})
    return rows


def market_bucket_error(x, y, blocks, k, cross_validated=True):
    """Use the archived 601-day convention: linear quantiles, boundary to upper bin."""
    x, y, blocks = np.asarray(x, float), np.asarray(y, float), np.asarray(blocks)
    keep = np.isfinite(x) & np.isfinite(y)
    x, y, blocks = x[keep], y[keep], blocks[keep]
    def predict(a, b, q):
        if not len(a):
            return np.full(len(q), np.nan)
        edges = np.quantile(a, np.arange(1, k) / k)
        buckets = np.searchsorted(edges, a, side="right")
        centers = np.array([np.median(b[buckets == j]) if (buckets == j).any() else np.median(b)
                            for j in range(k)])
        return centers[np.searchsorted(edges, q, side="right")]
    if not cross_validated:
        return float(np.mean(np.abs(y - predict(x, y, x))))
    errors = [np.abs(y[blocks == b] - predict(x[blocks != b], y[blocks != b], x[blocks == b]))
              for b in np.unique(blocks)]
    return float(np.mean(np.concatenate(errors))) if errors else np.nan


_QUANTILE_CONTEXT = None


def _quantile_context(context):
    global _QUANTILE_CONTEXT
    _QUANTILE_CONTEXT = context


def _prepare_quantile_fold(context, fold, seed, max_train):
    f, _, held_fold, _, weights, _, x, _ = context
    train = np.flatnonzero(held_fold != fold)
    original_count = len(train)
    if original_count == 0:
        return train, original_count, None, None, None
    mu, sd = np.mean(x[train], axis=0), np.std(x[train], axis=0)
    rng = np.random.default_rng(seed + fold)
    if len(train) > max_train:
        train = np.sort(rng.choice(train, max_train, replace=False, p=weights[train] / weights[train].sum()))
    train_weights = stock_weights(f.code.to_numpy()[train])
    return train, original_count, mu, np.where(sd > 0, sd, 1), train_weights


def _quantile_fold(job, context=None):
    from sklearn.linear_model import QuantileRegressor

    alpha, fold, features, solver = job
    context = context if context is not None else _QUANTILE_CONTEXT
    f, evaluation, held_fold, evaluation_fold, weights, y, x, evaluation_x, prepared = context
    coefficients = []
    fit_start = time.perf_counter()
    train, original_count, mu, sd, train_weights = prepared[fold]
    if original_count == 0:
        fit = {"alpha": alpha, "fold": fold, "train_available": 0,
                     "train_used": 0, "status": "no_training_support", "seconds": time.perf_counter() - fit_start}
        return alpha, fold, [], [], [], fit
    model = QuantileRegressor(quantile=.5, alpha=alpha, solver=solver)
    model.fit((x[train] - mu) / sd, y[train], sample_weight=train_weights)
    test = evaluation_fold == fold
    predicted = np.array([], float)
    if test.any():
        predicted = model.predict((evaluation_x[test] - mu) / sd)
    coef = model.coef_ / sd
    for name, raw, standard, mean, scale in zip(features, coef, model.coef_, mu, sd):
        coefficients.append({"alpha": alpha, "fold": fold, "feature": name, "coefficient": float(raw),
                             "standardized_coefficient": float(standard), "train_mean": float(mean),
                             "train_std": float(scale)})
    coefficients.append({"alpha": alpha, "fold": fold, "feature": "intercept",
                         "coefficient": float(model.intercept_ - np.dot(mu, coef)),
                         "standardized_coefficient": float(model.intercept_), "train_mean": 0., "train_std": 1.})
    fit = {"alpha": alpha, "fold": fold, "train_available": original_count, "train_used": len(train),
                 "training_sample_sha256": hashlib.sha256(np.asarray(f.index[train], dtype="int64").tobytes()).hexdigest(),
                 "train_stocks": f.code.iloc[train].nunique(), "test_stocks": evaluation.code[test].nunique(),
                 "seconds": time.perf_counter() - fit_start}
    return alpha, fold, np.flatnonzero(test), predicted, coefficients, fit


def crossfit_prediction(frame, target, features, alphas=(0,), seed=20261008, max_train=60000, folds=5, workers=1, solver="highs"):
    """Stock-held-out median regression; predict every feature-complete stock-day."""
    from sklearn.model_selection import KFold

    start = time.perf_counter()
    if solver not in ("highs", "highs-ds", "highs-ipm"):
        raise ValueError("unsupported median regression solver")
    f = frame[["code", target, *features]].replace([np.inf, -np.inf], np.nan).dropna()
    evaluation = frame[["code", *features]].replace([np.inf, -np.inf], np.nan).dropna()
    codes = np.array(sorted(frame.code.unique()))
    predictions = pd.DataFrame(index=frame.index)
    coefficients, fits = [], []
    if len(codes) < folds:
        return predictions, coefficients, fits
    code_fold = {}
    for fold, (_, test) in enumerate(KFold(folds, shuffle=True, random_state=seed).split(codes)):
        code_fold.update({code: fold for code in codes[test]})
    held_fold = f.code.map(code_fold).to_numpy()
    evaluation_fold = evaluation.code.map(code_fold).to_numpy()
    weights = stock_weights(f.code)
    y = f[target].to_numpy(float)
    x = f[features].to_numpy(float)
    evaluation_x = evaluation[features].to_numpy(float)
    context = (f, evaluation, held_fold, evaluation_fold, weights, y, x, evaluation_x)
    prepared = {fold: _prepare_quantile_fold(context, fold, seed, max_train) for fold in range(folds)}
    context = (*context, prepared)
    jobs = [(alpha, fold, features, solver) for alpha in alphas for fold in range(folds)]
    if workers > 1:
        method = "fork" if os.name == "posix" else "spawn"
        with ProcessPoolExecutor(max_workers=min(workers, len(jobs)), mp_context=multiprocessing.get_context(method),
                                 initializer=_quantile_context, initargs=(context,)) as pool:
            results = list(pool.map(_quantile_fold, jobs))
    else:
        results = [_quantile_fold(job, context) for job in jobs]
    for alpha in alphas:
        pred = np.full(len(evaluation), np.nan)
        for result_alpha, fold, indices, predicted, coefs, fit in results:
            if result_alpha != alpha:
                continue
            pred[indices] = predicted
            coefficients.extend(coefs)
            fits.append(fit)
        predictions.loc[evaluation.index, str(alpha)] = pred
        baseline = weighted_quantiles(y, weights, [.5])[0]
        denominator = np.sum(weights * np.abs(y - baseline))
        target_predictions = predictions.loc[f.index, str(alpha)].to_numpy(float)
        score = 1 - np.sum(weights * np.abs(y - target_predictions)) / denominator if denominator > 0 else np.nan
        fits.append({"alpha": alpha, "fold": -1, "oof_fit": float(score), "seconds": time.perf_counter() - start})
    return predictions, coefficients, fits
