"""Read committed scorer telemetry without replaying orders or matching edges."""

import json
import numpy as np
import pandas as pd


def condition_groups(values):
    """Daily terciles use average ranks; missing conditions keep a separate code."""
    values = pd.Series(values, dtype=float)
    finite = np.isfinite(values)
    result = np.full(len(values), -1, dtype=np.int8)
    ranks = values.loc[finite].rank(method="average", pct=True).to_numpy()
    result[finite] = np.minimum(2, np.ceil(3 * ranks).astype(np.int8) - 1)
    return result


def diagnostic_tables(manifest):
    day = manifest["date"]
    stock_records = {row["code"]: row for row in manifest["stock_proxy_bank_telemetry"]}
    if len(stock_records) != len(manifest["stock_proxy_bank_telemetry"]) or set(stock_records) != set(manifest["available_codes"]):
        raise ValueError("stock diagnostics differ from available factor inputs")
    conditions, maxima, winners, ties, degrees, templates, coverage = [], [], [], [], [], [], []
    missing = []
    for code in manifest["expected_codes"]:
        stock = stock_records.get(code)
        identity = dict(date=day, code=code)
        condition = dict(**identity, available=stock is not None,
            all_order_count=np.nan, activity_orders_per_second=np.nan,
            spread_ticks=np.nan, two_sided_depth_shares=np.nan, mechanism_coverage=np.nan)
        if stock is None:
            conditions.append(condition)
            continue
        states = stock["window_states"]
        condition.update(all_order_count=stock["all_order_denominator"],
            activity_orders_per_second=stock["all_order_denominator"] / 300.,
            spread_ticks=states.get("time_weighted_spread_ticks", np.nan),
            two_sided_depth_shares=states.get("time_weighted_two_sided_topn_depth_shares", np.nan),
            mechanism_coverage=stock["mechanism_consensus_observable_share"])
        conditions.append(condition)
        for kind, values in (("context", stock["order_contexts"]["coverage_by_context"]),
                             ("window_state", states["coverage_by_state"])):
            coverage.extend(dict(**identity, kind=kind, component=name, observable_share=float(value))
                for name, value in values.items())
        for group, audit in stock["mechanism_audit"]["directional_maxima"].items():
            for side, row in audit["by_side"].items():
                key = dict(**identity, mechanism_group=group, side=side)
                observed = row["observable_count"]
                if sum(row["canonical_winner_counts"].values()) != observed or sum(item["count"] for item in row["tied_member_sets"]) != observed:
                    raise ValueError("winner and complete tie-set counts do not conserve observable orders")
                if sum(row["observed_member_count_histogram"]) != row["order_count"]:
                    raise ValueError("observable member counts do not conserve the public order universe")
                summary = dict(**key, order_count=row["order_count"], observable_count=observed,
                    positive_count=row["positive_count"], order_winner_sha256=row["order_winner_sha256"])
                for statistic in ("maximum", "runner_up", "winner_gap"):
                    summary[f"{statistic}_count"] = row[statistic]["count"]
                    summary[f"{statistic}_sum"] = row[statistic]["total"]
                    summary[f"{statistic}_stock_quantiles"] = json.dumps(row[statistic]["quantiles"], sort_keys=True)
                maxima.append(summary)
                winners.extend(dict(**key, member=member, winning_orders=count,
                    observable_orders=observed, public_orders=row["order_count"])
                    for member, count in row["canonical_winner_counts"].items())
                ties.extend(dict(**key, members=json.dumps(item["members"], separators=(",", ":")),
                    winner_tie_count=len(item["members"]), order_count=item["count"])
                    for item in row["tied_member_sets"])
        if not stock.get("f40_matching"):
            missing.append(dict(**identity, evidence="f40_candidate_degrees"))
        for matching in stock.get("f40_matching", []):
            records = matching.get("positive_candidate_degree_by_side")
            if records is None:
                missing.append(dict(**identity, evidence="f40_candidate_degrees"))
                continue
            for row in records:
                for axis in ("episode", "replacement_order"):
                    histogram = row[axis]["histogram"]
                    if (sum(item["nodes"] for item in histogram) != row[axis]["node_count"]
                        or sum(item["nodes"] * item["degree"] for item in histogram) != row[axis]["edge_count"]):
                        raise ValueError("candidate degree histogram does not conserve nodes and edges")
                    degrees.extend(dict(**identity, side=row["side"], graph="f40_weight_above_frozen_lambda",
                        node_axis=axis, degree=item["degree"], node_count=item["nodes"])
                        for item in histogram)
        if not stock.get("response_templates"):
            missing.append(dict(**identity, evidence="response_template_candidate_counts"))
        for bank in stock.get("response_templates", []):
            templates.extend(dict(**identity, factor_id=factor, candidate_count=count,
                nonzero_order_count=bank["nonzero_order_count"][factor],
                event_count=bank["event_count"], action_count=bank["action_count"])
                for factor, count in bank["candidate_count"].items())
    conditions = pd.DataFrame(conditions)
    for name in ("activity_orders_per_second", "spread_ticks", "two_sided_depth_shares", "mechanism_coverage"):
        conditions[f"{name}_tercile"] = condition_groups(conditions[name])
    return dict(stock_conditions=conditions, mechanism_maxima=pd.DataFrame(maxima),
        mechanism_winners=pd.DataFrame(winners), mechanism_ties=pd.DataFrame(ties),
        candidate_degrees=pd.DataFrame(degrees), response_templates=pd.DataFrame(templates),
        component_coverage=pd.DataFrame(coverage), missing_evidence=pd.DataFrame(missing,
            columns=["date", "code", "evidence"]))
