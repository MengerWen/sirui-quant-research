"""Reconstruct stock-day kernel parameters from a sealed calibration pack."""
from __future__ import annotations

import numpy as np
import pandas as pd

from algobench.grouped_calibration_precheck import KERNELS, assign_buckets
from algobench.grouped_kernel_calibration import LEVELS, predict, resolve_parameters

TABLE_SCHEMA = "formal_grouped_kernel_parameter_table_v1"


def feature_columns(pack):
    columns = {"date", "code", pack["feature_definitions"]["market_layer"]["feature"]}
    for rule in pack["kernels"].values():
        feature = rule["stock_layer"]["feature"]
        if feature.startswith("model."):
            columns.update(pack["models"][feature.split(".", 1)[1]]["features"])
        else:
            columns.add(feature)
    return sorted(columns)


def reconstruct_parameters(frame, pack, cells):
    if set(pack["kernels"]) != set(KERNELS) or set(pack["boundaries"]) != set(KERNELS):
        raise ValueError("pack must define exactly six kernels and their frozen boundaries")
    if pack["feature_definitions"]["market_layer"]["equal_to_edge"] != "lower_bucket":
        raise ValueError("unsupported boundary equality rule")
    if cells.duplicated(["kernel", "level", "stock_bucket", "market_bucket"]).any():
        raise ValueError("duplicate parameter cell")
    result = frame[["date", "code"]].copy().reset_index(drop=True)
    result["date"] = pd.to_datetime(result.date).dt.strftime("%Y-%m-%d")
    result["code"] = result.code.astype(str).str.zfill(6)
    if not result.code.str.fullmatch(r"[03]\d{5}").all():
        raise ValueError("parameter table contains non-SZSE stock codes")
    if result.duplicated(["date", "code"]).any():
        raise ValueError("duplicate stock-day in precheck panel")
    market_feature = pack["feature_definitions"]["market_layer"]["feature"]
    if (frame.assign(date=result.date).groupby("date")[market_feature].nunique(dropna=False) > 1).any():
        raise ValueError("market feature must be constant within each date")
    usage = []
    for kernel in KERNELS:
        rule, boundary = pack["kernels"][kernel], pack["boundaries"][kernel]
        feature = rule["stock_layer"]["feature"]
        values = (predict(frame, pack["models"][feature.split(".", 1)[1]])
                  if feature.startswith("model.") else frame[feature].to_numpy(float))
        sb = assign_buckets(values, boundary["stock_edges"])
        has_market = bool(rule["market_layer"])
        if has_market != boundary["has_market_layer"]:
            raise ValueError(f"market boundary contract differs: {kernel}")
        mb = (assign_buckets(frame[market_feature], boundary["market_edges"])
              if has_market else np.zeros(len(frame), dtype=int))
        part = cells[cells.kernel == kernel]
        resolved = resolve_parameters(sb, mb, part, pack["fallback"], has_market_layer=has_market)
        # The effective cell depends on the selected fallback level, not the original missing bucket.
        effective_sb = np.where(resolved.level.isin(["cell", "stock_only"]), sb, -1)
        effective_mb = np.where(resolved.level.isin(["cell", "market_only"]), mb, -1)
        keys = pd.MultiIndex.from_arrays([resolved.level, effective_sb, effective_mb])
        source = part.set_index(["level", "stock_bucket", "market_bucket"]).theta.reindex(keys).to_numpy(float)
        if not np.isfinite(source).all() or not np.array_equal(source, resolved.theta.to_numpy(float)):
            raise ValueError(f"theta does not equal its sealed parameter cell: {kernel}")
        result[kernel] = resolved.theta.to_numpy(float)
        result[kernel + "__level"] = resolved.level.astype("category")
        result[kernel + "__stock_bucket"] = sb.astype(np.int16)
        result[kernel + "__market_bucket"] = mb.astype(np.int16)
        for (level, reason), count in resolved.groupby(["level", "reason"]).size().items():
            usage.append({"kernel": kernel, "level": level, "reason": reason, "stock_days": int(count)})
    return result.sort_values(["date", "code"], kind="stable").reset_index(drop=True), usage


def validate_full_inventory(table, usage, pack, dates):
    if len(table) != pack["input"]["stock_days"]:
        raise ValueError("stock-day count differs from the sealed precheck panel")
    if sorted(table.date.unique()) != list(dates):
        raise ValueError("parameter table date inventory differs")
    def counts(rows):
        return {(r["kernel"], r["level"], r["reason"]): int(r["stock_days"])
                for r in rows if int(r["stock_days"])}
    if counts(usage) != counts(pack["fallback_usage"]):
        raise ValueError("fallback usage differs from the sealed parameter pack")
