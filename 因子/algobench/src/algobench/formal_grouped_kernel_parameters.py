"""Reconstruct stock-day kernel parameters from a sealed calibration pack."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
from types import MappingProxyType

import numpy as np
import pandas as pd

from algobench.grouped_calibration_precheck import KERNELS, assign_buckets
from algobench.grouped_kernel_calibration import predict, resolve_parameters
from algobench.grouped_kernel_calibration import file_sha256

TABLE_SCHEMA = "formal_grouped_kernel_parameter_table_v1"
TABLE_REFERENCE_SCHEMA = "formal_grouped_kernel_parameter_table_reference_v1"


class StockDayKernelTable:
    """Verify the manifest and each loaded shard; fail on missing stock-day keys."""

    def __init__(self, root, manifest_sha256, parameter_pack_sha256):
        self.root = Path(root).resolve()
        path = self.root / "manifest.json"
        if file_sha256(path) != manifest_sha256:
            raise ValueError("parameter table manifest hash mismatch")
        self.manifest = json.loads(path.read_text(encoding="utf-8"))
        m = self.manifest
        if m.get("schema_version") != TABLE_SCHEMA or m.get("status") != "complete":
            raise ValueError("parameter table is not complete")
        if m.get("parameter_pack_sha256") != parameter_pack_sha256:
            raise ValueError("parameter table pack hash mismatch")
        self.manifest_sha256 = manifest_sha256
        self.files = {row["date"]: row for row in m["files"]}
        if len(self.files) != len(m["files"]) or sorted(self.files) != m["dates"]:
            raise ValueError("parameter table shard inventory differs")
        if sum(row["rows"] for row in m["files"]) != m["stock_days"]:
            raise ValueError("parameter table row inventory differs")
        if len(self.files) != m["date_count"] or not self.files:
            raise ValueError("parameter table date count differs")
        self._date = None
        self._rows = None

    def resolve(self, date, code):
        date, code = str(date)[:10], str(code).zfill(6)
        if date != self._date:
            receipt = self.files.get(date)
            if receipt is None:
                raise ValueError(f"parameter table is missing stock-day {date}/{code}")
            path = (self.root / receipt["path"]).resolve()
            if path.parent != self.root:
                raise ValueError("parameter shard must be directly inside its table directory")
            if file_sha256(path) != receipt["sha256"]:
                raise ValueError("parameter table shard hash mismatch")
            frame = pd.read_parquet(path, columns=["date", "code", *KERNELS])
            frame["code"] = frame.code.astype(str).str.zfill(6)
            if (len(frame) != receipt["rows"] or frame.code.duplicated().any()
                    or not (frame.date.astype(str).str[:10] == date).all()):
                raise ValueError("parameter table shard key inventory differs")
            values = frame[list(KERNELS)].to_numpy(float)
            if not np.isfinite(values).all() or (values <= 0).any():
                raise ValueError("stock-day kernel scales must be finite and positive")
            self._rows = frame.set_index("code")
            self._date = date
        if code not in self._rows.index:
            raise ValueError(f"parameter table is missing stock-day {date}/{code}")
        return MappingProxyType({name: float(self._rows.at[code, name]) for name in KERNELS})

    def validate_constant(self, parameters):
        expected = np.array([parameters[name] for name in KERNELS], dtype=float)
        for date, receipt in self.files.items():
            path = (self.root / receipt["path"]).resolve()
            if path.parent != self.root or file_sha256(path) != receipt["sha256"]:
                raise ValueError("constant parameter table shard identity mismatch")
            frame = pd.read_parquet(path)
            if frame.empty:
                raise ValueError("constant parameter table must cover its stock universe")
            self.resolve(date, frame.code.iloc[0])
            if not (frame[list(KERNELS)].to_numpy(float) == expected).all():
                raise ValueError("binding regression kernel table differs from R19 constants")


@lru_cache(maxsize=4)
def kernel_table(root, manifest_sha256, parameter_pack_sha256):
    return StockDayKernelTable(root, manifest_sha256, parameter_pack_sha256)


def table_from_reference(reference):
    if file_sha256(Path(reference["directory"]) / "manifest.json") != reference["manifest_sha256"]:
        raise ValueError("parameter table manifest hash mismatch")
    return kernel_table(reference["directory"], reference["manifest_sha256"], reference["parameter_pack_sha256"])


def resolve_stock_day_kernels(reference, date, code):
    # Sealed table identity is checked once per worker; each new date shard is hash-verified on load.
    return kernel_table(reference["directory"], reference["manifest_sha256"], reference["parameter_pack_sha256"]).resolve(date, code)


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
