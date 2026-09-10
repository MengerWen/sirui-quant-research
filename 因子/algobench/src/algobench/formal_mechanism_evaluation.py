"""Aggregate committed mechanism evidence with frozen stock and daily condition strata."""

import json
from pathlib import Path
import tempfile
import numpy as np
import pandas as pd
from .formal_raw_bank_startup import file_identity
from .ml.artifacts import atomic_write_json


TABLE_KEYS = {
    "stock_conditions": [],
    "mechanism_maxima": ["mechanism_group", "side"],
    "mechanism_winners": ["mechanism_group", "side", "member"],
    "mechanism_ties": ["mechanism_group", "side", "members", "winner_tie_count"],
    "candidate_degrees": ["side", "graph", "node_axis", "degree"],
    "candidate_matching": ["side", "graph", "node_axis"],
    "response_templates": ["factor_id"],
    "response_channels": ["factor_id", "side_code", "channel"],
    "response_action_channels": ["side", "action_kind", "channel"],
    "response_action_maxima": ["side", "action_kind"],
    "f63_scale_comparison": ["side"],
    "component_coverage": ["kind", "component"],
    "purpose_recovery_coverage": ["side"],
    "purpose_activities": ["side"],
    "context_version_coverage": ["version","token","context_id","side"],
}
CONDITION_COLUMNS = ("activity_orders_per_second", "spread_ticks", "two_sided_depth_shares", "mechanism_coverage")


def stock_strata(conditions, runtime):
    """Keep missing inputs and frozen-liquidity fallbacks as explicit categories."""
    from .formal_structural_binding import resolve_stock_metadata
    data = conditions.copy()
    if data.duplicated(["date", "code"]).any():
        raise ValueError("condition table repeats a stock-day")
    binding = {"bundle": runtime["structural_calibration"]}
    metadata = [resolve_stock_metadata(binding, code) for code in data.code]
    strata = pd.DataFrame(dict(date=data.date.astype(str), code=data.code.astype(str).str.zfill(6)))
    strata["all"] = "all"
    strata["year"] = strata.date.str[:4].replace({"2026":"2026H1"})
    strata["month"] = strata.date.str[:7]
    strata["stock"] = strata.code
    for name in ("exchange", "board", "liquidity"):
        strata[name] = [str(row[name]) for row in metadata]
    for name in CONDITION_COLUMNS:
        strata[name] = data[name+"_tercile"].astype(str).to_numpy()
    return strata


def _additive_frame(name, frame):
    data = frame.copy()
    if name == "stock_conditions":
        result = data[["date", "code"]].copy()
        result["stock_days"] = 1
        result["available_stock_days"] = data.available.astype(int)
        for metric in ("all_order_count", *CONDITION_COLUMNS):
            valid = np.isfinite(data[metric])
            result[metric+"_sum"] = data[metric].where(valid, 0.)
            result[metric+"_count"] = valid.astype(int)
        return result
    if name == "component_coverage":
        data["observable_share_sum"] = data.pop("observable_share")
        data["available_stock_days"] = 1
    data["source_rows"] = 1
    return data


def reduce_diagnostic_day(name, frame, strata):
    if frame.empty:
        return pd.DataFrame()
    frame = _additive_frame(name, frame)
    semantic = TABLE_KEYS[name]
    metrics = [column for column in frame.select_dtypes(include=["number", "bool"]).columns
        if column not in semantic and column not in {"reference_scale", "current_scale"}]
    data = frame[["date", "code", *semantic, *metrics]].merge(strata, on=["date", "code"],
        how="left", validate="many_to_one", indicator=True)
    if not data._merge.eq("both").all():
        raise ValueError("mechanism evidence contains stocks outside the condition universe")
    pieces = []
    for dimension in strata.columns.difference(["date", "code"], sort=False):
        source = data[[dimension, *semantic, *metrics]].rename(columns={dimension:"stratum"})
        grouped = source.groupby(["stratum", *semantic], sort=True, dropna=False)[metrics].sum(min_count=1)
        grouped["dimension"] = dimension
        pieces.append(grouped.reset_index().set_index(["dimension", "stratum", *semantic]))
    return pd.concat(pieces).sort_index()


def combine_diagnostic_sums(current, addition):
    if addition.empty:
        return current
    if current is None or current.empty:
        return addition
    if list(current.columns) != list(addition.columns):
        raise ValueError("diagnostic numeric schema changed between dates")
    return current.add(addition, fill_value=0).sort_index()


def diagnostic_rates(name, sums, population=None):
    data = sums.reset_index()
    if population is not None:
        data = data.merge(population, on=["dimension", "stratum"], how="left", validate="many_to_one")
    def ratio(output, numerator, denominator):
        if numerator in data and denominator in data:
            data[output] = data[numerator] / data[denominator].where(data[denominator] > 0)
    if name == "mechanism_winners":
        ratio("winner_share_observable", "winning_orders", "observable_orders")
        ratio("winner_share_public", "winning_orders", "public_orders")
    elif name == "mechanism_maxima":
        ratio("observable_share", "observable_count", "order_count")
        ratio("positive_share", "positive_count", "order_count")
    elif name == "candidate_matching":
        for output, numerator, denominator in (
            ("candidate_node_coverage", "nonzero_nodes", "node_count"),
            ("match_rate_all_nodes", "matched_nodes", "node_count"),
            ("match_rate_candidate_nodes", "matched_nodes", "nonzero_nodes"),
            ("conflict_rate_all_nodes", "conflict_nodes", "node_count")):
            ratio(output, numerator, denominator)
    elif name in {"response_channels", "response_action_channels"}:
        ratio("observed_mean", "total", "observed_count")
    elif name == "component_coverage":
        ratio("coverage_all_formal_stock_days", "observable_share_sum", "formal_stock_days")
        ratio("coverage_available_stock_days", "observable_share_sum", "formal_available_stock_days")
    elif name == "purpose_recovery_coverage":
        ratio("recovery_coverage_side_orders", "recovery_observed_orders", "side_orders")
        ratio("reference_coverage_side_orders", "reference_formula_observed_orders", "side_orders")
        ratio("recovery_share_public_orders", "recovery_observed_orders", "public_orders")
    elif name == "purpose_activities":
        for token in ("p34", "p35", "p36"):
            ratio(token+"_zero_activity_stock_day_share", token+"_zero_stock_days", "source_rows")
    elif name == "context_version_coverage":
        ratio("context_coverage_side_orders","context_observed_orders","side_orders")
        ratio("joint_coverage_side_orders","joint_observed_orders","side_orders")
    for column in list(data):
        if column.endswith("_sum"):
            ratio(column[:-4]+"_mean", column, column[:-4]+"_count")
    return data


def panel_dominance(panel):
    from .formal_consensus import FORMAL_SCORER_MEMBER_ORDER
    rows = []
    pairs = [("f55_algo_family_breadth", "f54_algo_union_strength"),
        ("f56_algo_second_strongest_family", "f54_algo_union_strength"),
        ("f57_algo_third_strongest_family", "f56_algo_second_strongest_family")]
    pairs.extend((member, "f54_algo_union_strength") for member in FORMAL_SCORER_MEMBER_ORDER
        if all(member+f"__side_{side}__den_all_orders__win_0930_0935" in panel for side in ("buy","sell")))
    for day, source in panel.groupby("date", sort=True):
        for side in ("buy", "sell"):
            suffix = f"__side_{side}__den_all_orders__win_0930_0935"
            for lower, upper in pairs:
                a, b = source[lower+suffix].to_numpy(float), source[upper+suffix].to_numpy(float)
                valid = np.isfinite(a) & np.isfinite(b)
                rows.append(dict(date=day, side=side, lower=lower, upper=upper,
                    stock_days=len(source), paired_stock_days=int(valid.sum()),
                    equal_stock_days=int(np.count_nonzero(valid & (a == b))),
                    violations=int(np.count_nonzero(valid & (a > b + 1e-12)))))
    result = pd.DataFrame(rows)
    if result.violations.sum():
        raise ValueError("raw nested maximum panel violates algebraic dominance")
    return result


def evaluate_mechanisms(panel, accepted, effective, root, local_temp_root, *, publish_outputs):
    runtime_identity = effective["runtime"]
    if file_identity(runtime_identity["path"])["file_sha256"] != runtime_identity["file_sha256"]:
        raise ValueError("frozen stock metadata source changed after scoring")
    runtime = json.loads(Path(runtime_identity["path"]).read_text(encoding="utf-8"))
    receipts, conditions = {}, {}
    for day in accepted["dates"]:
        directory = root/"diagnostics"/day
        receipt = json.loads((directory/"receipt.json").read_text(encoding="utf-8"))
        if receipt["missing_evidence_rows"]:
            raise ValueError("mechanism evaluation requires complete daily diagnostic evidence")
        receipts[day] = {row["name"]:row["sha256"] for row in receipt["files"]}
        source = directory/"stock_conditions.parquet"
        if file_identity(source)["file_sha256"] != receipts[day][source.name]:
            raise ValueError("diagnostic condition file differs from its receipt")
        frame = pd.read_parquet(source)
        if set(frame.date) != {day}:
            raise ValueError("diagnostic conditions differ from the formal day")
        conditions[day] = stock_strata(frame, runtime)
    from . import formal_structural_binding
    identity = dict(source_dates=accepted["dates"], diagnostic_files=receipts,
        frozen_runtime=runtime_identity, code=file_identity(Path(__file__)),
        stock_metadata_code=file_identity(Path(formal_structural_binding.__file__)))
    destination = root/"mechanism_diagnostics"
    destination.mkdir(exist_ok=True)
    identity_path = destination/"identity.json"
    if identity_path.exists():
        if json.loads(identity_path.read_text(encoding="utf-8")) != identity:
            raise ValueError("mechanism evaluation source identity changed")
    else:
        atomic_write_json(identity_path, identity)
    identity_reference = file_identity(identity_path)
    outputs = []
    population = None
    for name in TABLE_KEYS:
        receipt_path = destination/f"{name}.json"
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            if receipt["identity"] != identity_reference or any(file_identity(destination/row["name"])["file_sha256"] != row["sha256"] for row in receipt["files"]):
                raise ValueError("mechanism summary resume identity or files differ")
        else:
            total = None
            for day in accepted["dates"]:
                source = root/"diagnostics"/day/f"{name}.parquet"
                if file_identity(source)["file_sha256"] != receipts[day][source.name]:
                    raise ValueError("diagnostic evidence differs from its receipt")
                total = combine_diagnostic_sums(total,
                    reduce_diagnostic_day(name, pd.read_parquet(source), conditions[day]))
            if total is None or total.empty:
                raise ValueError(f"required mechanism table has no observations: {name}")
            with tempfile.TemporaryDirectory(prefix="mechanism-summary-", dir=local_temp_root) as local:
                local = Path(local)
                diagnostic_rates(name, total, population).to_parquet(local/f"{name}.parquet", index=False)
                files = publish_outputs(local, destination)
            receipt = dict(identity=identity_reference, files=files, rows=len(total))
            atomic_write_json(receipt_path, receipt)
        outputs.append(dict(table=name, receipt=file_identity(receipt_path), rows=receipt["rows"]))
        if name == "stock_conditions":
            population = pd.read_parquet(destination/f"{name}.parquet",
                columns=["dimension", "stratum", "stock_days", "available_stock_days"]).rename(
                columns={"stock_days":"formal_stock_days", "available_stock_days":"formal_available_stock_days"})
    with tempfile.TemporaryDirectory(prefix="mechanism-dominance-", dir=local_temp_root) as local:
        local = Path(local)
        dominance = panel_dominance(panel)
        dominance.to_parquet(local/"panel_dominance.parquet", index=False)
        files = publish_outputs(local, destination)
    result = dict(passed=True, dates=accepted["dates"], tables=outputs, dominance=files,
        missing_condition_category="-1", liquidity="frozen structural stock metadata; explicit global fallback",
        strata_contract="separate all/year/month/stock/exchange/board/liquidity and daily condition strata; direction retained",
        distribution_contract="additive counts and observed sums; original stock-day quantiles retained in daily diagnostic files, never averaged into pooled quantiles")
    atomic_write_json(destination/"result.json", result)
    return result
