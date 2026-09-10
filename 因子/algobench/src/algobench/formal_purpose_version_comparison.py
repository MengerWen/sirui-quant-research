"""Common-input L5 formula comparisons and recovery coverage from shared arrays."""

import math
import numpy as np
from .formal_exactness import identities_sha256

PURPOSE_COMPARISON_PROTOCOL = {
    "schema_version": "open5m-purpose-comparison-v1",
    "inputs": "same current frozen scorers, contexts, mechanisms and event feed",
    "reference": "historical p03 and p34-p36 formulas on the common order axis",
    "projection": "reference total and buy/sell contributions share the all-order denominator",
    "coverage": "reference finite formula without the new depth gate; current recovery coverage separate",
}
PURPOSE_COMPARISON_NAMES = ("p03_maker_depletion_refill", "p34_maker_minus_taker",
    "p35_refill_minus_withdrawal", "p36_directional_taker_net")


def build_purpose_version_evidence(aggregation, reference, contributions, result,
                                  recovery, positions, refill_valid):
    base = aggregation.count_base_mask
    denominator = float(aggregation.window_count)
    sides = {"buy": base & aggregation.buy_side_mask, "sell": base & aggregation.sell_side_mask,
        "total": base}
    differences = {"p35_refill_minus_withdrawal": ("p28_algo_refill_1000ms", "p29_algo_shock_withdrawal"),
        "p36_directional_taker_net": ("p13_taker_buy_pressure", "p14_taker_sell_pressure")}
    def average(values, mask):
        return float(np.sum(values[mask]) / denominator)
    rows = []
    for side, mask in sides.items():
        for name in PURPOSE_COMPARISON_NAMES:
            value = (average(reference[name], mask) if name in reference else
                average(contributions[differences[name][0]], mask) - average(contributions[differences[name][1]], mask))
            rows.append(dict(version="reference", factor_id=name, side=side, value=value))
            if side != "total":
                value = float(result.values[name+"__side_"+side])
                rows.append(dict(version="current", factor_id=name, side=side,
                    value=value if math.isfinite(value) else None))
    coverage = []
    for side, mask in sides.items():
        available = mask & (positions >= 0)
        locations = positions[available]
        observed = recovery.observed[locations]
        coverage.append(dict(side=side, public_orders=int(base.sum()), side_orders=int(mask.sum()),
            reference_formula_observed_orders=int(np.count_nonzero(mask & np.isfinite(reference["p03_maker_depletion_refill"]))),
            shock_matched_orders=int(np.count_nonzero(recovery.shock_event_positions[locations] >= 0)),
            depth_observed_orders=int(observed.sum()),
            depleted_orders=int(np.count_nonzero(observed & (recovery.depletion[locations] > 0))),
            recovered_orders=int(np.count_nonzero(observed & (recovery.depletion[locations] > 0) & (recovery.added_depth[locations] > 0))),
            right_censored_orders=int(np.count_nonzero(recovery.right_censored[locations])),
            recovery_observed_orders=int(np.count_nonzero(mask & refill_valid))))
    evidence = dict(protocol=PURPOSE_COMPARISON_PROTOCOL, values=rows,
        recovery_coverage=coverage, activities=result.telemetry["activities"])
    return {**evidence, "content_sha256": identities_sha256(evidence)}


def purpose_version_rows(evidence, *, date, code):
    content = {name:value for name,value in evidence.items() if name != "content_sha256"}
    if evidence["protocol"] != PURPOSE_COMPARISON_PROTOCOL or identities_sha256(content) != evidence["content_sha256"]:
        raise ValueError("purpose comparison protocol or content identity differs")
    expected = {("reference",name,side) for name in PURPOSE_COMPARISON_NAMES for side in ("buy","sell","total")}
    expected |= {("current",name,side) for name in PURPOSE_COMPARISON_NAMES for side in ("buy","sell")}
    keys = [(row["version"],row["factor_id"],row["side"]) for row in evidence["values"]]
    if len(keys) != len(set(keys)) or set(keys) != expected:
        raise ValueError("purpose comparison has duplicate or incomplete rows")
    coverage = {row["side"]:row for row in evidence["recovery_coverage"]}
    if len(evidence["recovery_coverage"]) != 3 or set(coverage) != {"buy","sell","total"}:
        raise ValueError("purpose recovery coverage omits a direction")
    for field in set(coverage["total"]) - {"side", "public_orders"}:
        if coverage["buy"][field] + coverage["sell"][field] != coverage["total"][field]:
            raise ValueError("purpose recovery coverage does not conserve order counts")
    for row in coverage.values():
        if not 0 <= row["recovered_orders"] <= row["depleted_orders"] <= row["depth_observed_orders"] <= row["side_orders"] <= row["public_orders"]:
            raise ValueError("purpose recovery counts violate the shared order axis")
        if not 0 <= row["recovery_observed_orders"] <= row["depth_observed_orders"]:
            raise ValueError("purpose recovery observation mask exceeds depth availability")
    for row in evidence["values"]:
        if row["value"] is not None and (not math.isfinite(row["value"]) or not -1 <= row["value"] <= 1):
            raise ValueError("purpose comparison value exceeds the bounded domain")
    return [{"date":date, "code":code, **row, "value":math.nan if row["value"] is None else row["value"]}
        for row in evidence["values"]]


def empty_purpose_version_evidence():
    rows = [dict(version=version, factor_id=name, side=side, value=None)
        for version, sides in (("reference", ("buy","sell","total")), ("current", ("buy","sell")))
        for name in PURPOSE_COMPARISON_NAMES for side in sides]
    coverage = [dict(side=side, **dict.fromkeys(("public_orders", "side_orders", "reference_formula_observed_orders",
        "shock_matched_orders", "depth_observed_orders", "depleted_orders", "recovered_orders",
        "right_censored_orders", "recovery_observed_orders"), 0)) for side in ("buy","sell","total")]
    activities = [dict(side=side, **dict.fromkeys(("p34_activity", "p35_activity", "p36_activity",
        "p34_observed_orders", "p35_observed_orders", "side_orders"), 0)) for side in ("buy","sell")]
    evidence = dict(protocol=PURPOSE_COMPARISON_PROTOCOL, values=rows, recovery_coverage=coverage, activities=activities)
    return {**evidence, "content_sha256":identities_sha256(evidence)}


def verify_current_purpose_projections(frame, stocks, registry):
    columns = dict(zip(registry.purposes, registry.purpose_factor_ids, strict=True))
    panel = frame.set_index("code")
    count = 0
    for stock in stocks:
        code = stock["code"]
        evidence = stock["purposes"]["version_comparison"]
        rows = purpose_version_rows(evidence, date=str(panel.loc[code,"date"]), code=code)
        total = next(row for row in evidence["recovery_coverage"] if row["side"] == "total")
        if total["side_orders"] != stock["all_order_denominator"]:
            raise ValueError("purpose comparison differs from the formal order denominator")
        for row in rows:
            if row["version"] != "current":
                continue
            name = f'{columns[row["factor_id"]]}__side_{row["side"]}__den_all_orders__win_0930_0935'
            actual, expected = float(panel.loc[code,name]), row["value"]
            if not ((math.isnan(actual) and math.isnan(expected)) or actual == expected):
                raise ValueError("current L5 panel differs from shared purpose comparison")
            count += 1
    return dict(passed=True, available_stocks=len(stocks), compared_projections=count)
