"""Frozen six-kernel parameter estimation from the sealed SZSE precheck panel."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from algobench.grouped_calibration_precheck import (
    KERNELS, BucketBoundaryCache, assign_buckets, hierarchical_centers, stock_weights,
)

LEVELS = ("cell", "stock_only", "market_only", "shared")
CELL_COLUMNS = ["kernel", "level", "stock_bucket", "market_bucket", "m", "theta",
                "days", "stock_days", "stocks_per_day_median", "stocks_per_day_min",
                "positive_pairs", "center_2024", "center_2025", "center_2026h1"]


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_config(path, repo_root, expected_sha256=None):
    path, root = Path(path), Path(repo_root)
    if expected_sha256 is not None and file_sha256(path) != expected_sha256:
        raise ValueError("configuration hash mismatch")
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    required = {"schema_version", "parameter_pack", "input", "estimator", "models",
                "kernels", "fallback", "acceptance", "market_layer", "stock_layer_boundaries"}
    if not isinstance(config, dict) or not required.issubset(config):
        raise ValueError("incomplete calibration configuration")
    if config["schema_version"] != "grouped_kernel_calibration_szse_v1":
        raise ValueError("unsupported calibration schema")
    if set(config["kernels"]) != set(KERNELS):
        raise ValueError("configuration must define the six kernels")
    fit = config["models"]["fit"]
    rules = {"estimator": "sklearn.linear_model.QuantileRegressor", "quantile": .5,
             "alpha": 0, "solver": "highs-ipm", "subsample": "none",
             "sample": "all_stock_days_with_finite_target_and_features",
             "sample_weight": "one_over_stock_days_in_training_sample",
             "standardize": "full_training_sample_mean_std", "stored_coefficients": "raw_scale",
             "excluded_features": "market_layer"}
    if any(fit.get(key) != value for key, value in rules.items()):
        raise ValueError("unsupported full-sample model fit rule")
    if config["fallback"] != {"levels": list(LEVELS), "missing_stock_feature": "market_only",
                              "missing_market_feature": "stock_only", "missing_both": "shared",
                              "empty_cell": ["market_only", "shared"],
                              "empty_stock_only": ["shared"], "empty_market_only": ["shared"]}:
        raise ValueError("unsupported fallback rule")
    for name in ("dates", "precheck_config"):
        item = config["input"][name]
        if file_sha256(root / item["path"]) != item["sha256"]:
            raise ValueError(f"{name} hash mismatch")
    days = (root / config["input"]["dates"]["path"]).read_text(encoding="utf-8").splitlines()
    if len(days) != config["input"]["dates"]["count"] or days != sorted(set(days)):
        raise ValueError("invalid frozen date list")
    for kernel, rule in config["kernels"].items():
        stock = rule["stock_layer"]
        if stock["k"] < 1 or stock["mode"] not in ("equal_frequency", "prediction_equal_width"):
            raise ValueError(f"invalid stock boundary rule: {kernel}")
        if rule["market_layer"] is not None and rule["market_layer"]["k"] < 1:
            raise ValueError(f"invalid market boundary rule: {kernel}")
    return config


def fit_full_model(frame, model_config, fit_config):
    from sklearn.linear_model import QuantileRegressor

    before = time.perf_counter()
    features = model_config["features"]
    x = frame[features].to_numpy(dtype=float)
    y = frame[model_config["target"]].to_numpy(dtype=float)
    keep = np.isfinite(x).all(axis=1) & np.isfinite(y)
    if not keep.any():
        raise ValueError("model has no finite training sample")
    x, y = x[keep], y[keep]
    mean, std = x.mean(axis=0), x.std(axis=0)
    std = np.where(std > 0, std, 1.)
    model = QuantileRegressor(quantile=fit_config["quantile"], alpha=fit_config["alpha"],
                             solver=fit_config["solver"])
    model.fit((x - mean) / std, y, sample_weight=stock_weights(frame.code.to_numpy()[keep]))
    raw = model.coef_ / std
    return {"features": features, "target": model_config["target"],
            "intercept": float(model.intercept_ - np.dot(mean, raw)),
            "coefficients": raw.tolist(), "standardized_coefficients": model.coef_.tolist(),
            "standardized_intercept": float(model.intercept_), "train_mean": mean.tolist(),
            "train_std": std.tolist(), "train_stock_days": int(keep.sum()),
            "train_stocks": int(frame.code[keep].nunique()),
            "fit_seconds": time.perf_counter() - before}


def predict(frame, model):
    x = frame[model["features"]].to_numpy(dtype=float)
    valid = np.isfinite(x).all(axis=1)
    values = np.full(len(frame), np.nan)
    values[valid] = model["intercept"] + x[valid] @ np.asarray(model["coefficients"])
    return values


def stock_layer_values(frame, kernel, config, models):
    feature = config["kernels"][kernel]["stock_layer"]["feature"]
    return predict(frame, models[feature.split(".", 1)[1]]) if feature.startswith("model.") else frame[feature].to_numpy(float)


def market_boundaries(frame, config):
    feature = config["market_layer"]["feature"]
    daily = frame.groupby("date", sort=True)[feature]
    if (daily.nunique(dropna=False) > 1).any():
        raise ValueError("market feature must have one value per trading day")
    series = daily.first()
    cache = BucketBoundaryCache(series.to_numpy(float), series.index.to_numpy())
    ks = {rule["market_layer"]["k"] for rule in config["kernels"].values() if rule["market_layer"]}
    ks.update(config["acceptance"]["market_edge_nesting"].values())
    return {k: cache.boundaries(k) for k in sorted(ks)}


def kernel_buckets(frame, kernel, config, models, market_edges):
    rule = config["kernels"][kernel]
    values = stock_layer_values(frame, kernel, config, models)
    stock = rule["stock_layer"]
    edges = BucketBoundaryCache(values, frame.code).boundaries(stock["k"], stock["mode"])
    sb = assign_buckets(values, edges)
    if rule["market_layer"]:
        me = market_edges[rule["market_layer"]["k"]]
        mb = assign_buckets(frame[config["market_layer"]["feature"]], me)
    else:
        me, mb = np.array([], float), np.zeros(len(frame), dtype=int)
    return sb, mb, {"stock_edges": edges.tolist(), "stock_requested_k": stock["k"],
                    "stock_actual_k": len(edges) + 1, "market_edges": me.tolist(),
                    "market_actual_k": len(me) + 1,
                    "has_market_layer": bool(rule["market_layer"])}


def level_centers(frame, kernel, stock_buckets, market_buckets, stock_k, market_k):
    base = frame[["date", "code", kernel + "__median", kernel + "__positive_count"]].rename(
        columns={kernel + "__median": "median", kernel + "__positive_count": "positive_count"}).copy()
    sb, mb = np.asarray(stock_buckets), np.asarray(market_buckets)
    groups = {"cell": np.where((sb >= 0) & (mb >= 0), sb * market_k + mb, -1),
              "stock_only": sb, "market_only": mb, "shared": np.zeros(len(frame), dtype=int)}
    grid = {"cell": [(s, m) for s in range(stock_k) for m in range(market_k)],
            "stock_only": [(s, -1) for s in range(stock_k)],
            "market_only": [(-1, m) for m in range(market_k)], "shared": [(-1, -1)]}
    rows = []
    for level in LEVELS:
        f = base.assign(group=np.where(groups[level] >= 0, groups[level], np.nan))
        centers, _ = hierarchical_centers(f, leave_one=False)
        centers = centers.set_index("group")
        positive = f[np.isfinite(f["median"]) & (f["median"] > 0) & f.group.notna()]
        daily = positive.groupby(["group", "date"], sort=True).agg(
            day_center=("median", "median"), stocks=("code", "size"))
        support = daily.groupby("group").stocks.agg(["median", "min"])
        pairs = positive.groupby("group").positive_count.sum()
        annual = daily.reset_index()
        annual["year"] = annual.date.astype(str).str[:4]
        annual = annual.groupby(["group", "year"]).day_center.median()
        for s, m in grid[level]:
            group = s * market_k + m if level == "cell" else s if level == "stock_only" else m if level == "market_only" else 0
            exists = group in centers.index
            center = float(centers.loc[group, "center"]) if exists else np.nan
            rows.append({"kernel": kernel, "level": level, "stock_bucket": s, "market_bucket": m,
                         "m": center, "theta": center / np.log(2),
                         "days": int(centers.loc[group, "days"]) if exists else 0,
                         "stock_days": int(centers.loc[group, "stock_days"]) if exists else 0,
                         "stocks_per_day_median": float(support.loc[group, "median"]) if exists else 0.,
                         "stocks_per_day_min": int(support.loc[group, "min"]) if exists else 0,
                         "positive_pairs": int(pairs.loc[group]) if exists else 0,
                         **{column: float(annual.get((group, year), np.nan)) for column, year in
                            [("center_2024", "2024"), ("center_2025", "2025"), ("center_2026h1", "2026")]}})
    return pd.DataFrame(rows, columns=CELL_COLUMNS)


def resolve_parameters(stock_buckets, market_buckets, cells, fallback, has_market_layer=True, scenario="full"):
    if tuple(fallback["levels"]) != LEVELS:
        raise ValueError("unsupported fallback order")
    sb, mb = np.asarray(stock_buckets), np.asarray(market_buckets)
    n = len(sb)
    if len(mb) != n:
        raise ValueError("bucket lengths differ")
    maps = {}
    for level in LEVELS:
        part = cells[cells.level == level]
        maps[level] = {(int(r.stock_bucket), int(r.market_bucket)): r.m for r in part.itertuples()}
    stock_k = max(key[0] for key in maps["stock_only"]) + 1
    market_k = max(key[1] for key in maps["market_only"]) + 1
    values = {name: np.full(n, np.nan) for name in LEVELS}
    cell_lookup = np.full((stock_k, market_k), np.nan)
    for (s, m), center in maps["cell"].items():
        cell_lookup[s, m] = center
    valid = (sb >= 0) & (sb < stock_k) & (mb >= 0) & (mb < market_k)
    values["cell"][valid] = cell_lookup[sb[valid], mb[valid]]
    for name, buckets, count in [("stock_only", sb, stock_k), ("market_only", mb, market_k)]:
        lookup = np.array([maps[name].get((j, -1) if name == "stock_only" else (-1, j), np.nan) for j in range(count)])
        valid = (buckets >= 0) & (buckets < count)
        values[name][valid] = lookup[buckets[valid]]
    values["shared"][:] = maps["shared"].get((-1, -1), np.nan)
    level = np.full(n, "cell", dtype=object)
    reason = np.full(n, "cell", dtype=object)
    if scenario == "full":
        missing_stock, missing_market = sb < 0, mb < 0
        level[missing_stock] = fallback["missing_stock_feature"] if has_market_layer else "shared"
        reason[missing_stock] = "missing_stock_feature"
        level[missing_market] = fallback["missing_market_feature"]
        reason[missing_market] = "missing_market_feature"
        both = missing_stock & missing_market
        level[both], reason[both] = fallback["missing_both"], "missing_both"
    elif scenario in LEVELS[1:]:
        level[:] = scenario
        reason[:] = scenario
    else:
        raise ValueError("unknown tracking scenario")
    center = np.full(n, np.nan)
    for initial in LEVELS:
        active = level == initial
        center[active] = values[initial][active]
        bad = active & (~np.isfinite(center) | (center <= 0))
        for next_level in fallback.get("empty_" + initial, []):
            center[bad] = values[next_level][bad]
            level[bad] = next_level
            reason[bad] = "empty_" + initial
            bad = bad & (~np.isfinite(center) | (center <= 0))
    if (~np.isfinite(center) | (center <= 0)).any():
        raise ValueError("shared center is unavailable")
    return pd.DataFrame({"level": level, "reason": reason, "m": center, "theta": center / np.log(2)})


def tracking_error(codes, medians, centers):
    medians, centers = np.asarray(medians, float), np.asarray(centers, float)
    valid = np.isfinite(medians) & (medians > 0) & np.isfinite(centers) & (centers > 0)
    errors = pd.DataFrame({"code": np.asarray(codes)[valid],
                           "error": np.abs(np.log(centers[valid]) - np.log(medians[valid]))})
    stocks = errors.groupby("code", sort=True).error.mean()
    return {"stock_equal_mean_abs_log_error": float(stocks.mean()) if len(stocks) else np.nan,
            "positive_stock_days": int(valid.sum()), "stocks": len(stocks)}
