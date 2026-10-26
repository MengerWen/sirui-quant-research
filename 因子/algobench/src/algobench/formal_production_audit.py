"""Additive production evidence for the registered adjacent-cluster locality gate."""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping

import numpy as np
import pandas as pd


CENSORING_FIELDS = (
    "nodes", "censored_nodes", "positive_count_numerator",
    "censored_positive_count_numerator",
)


def aggressive_censoring_counts(context, node_ids, scores, observable) -> dict:
    """Use unmasked f26 scores and the same population as the G3 method gate."""
    score = np.asarray(scores, dtype=np.float64)
    observed = np.asarray(observable, dtype=bool)
    if score.shape != (len(context.order_id),) or observed.shape != score.shape:
        raise ValueError("censoring vectors differ from the formal order population")
    nodes = pd.Index(node_ids)
    if not nodes.is_unique:
        raise ValueError("duplicate aggressive-cluster node identity")
    positions = pd.Index(context.order_id).get_indexer(nodes)
    if np.any(positions < 0):
        raise ValueError("cluster node outside formal order population")
    base = context.lifecycle_quality_mask & context.count_base_mask
    positive = base & np.isfinite(score) & (score > 0)
    return {
        "nodes": len(nodes),
        "censored_nodes": int(np.count_nonzero(~observed[positions])),
        "positive_count_numerator": float(score[positive].sum()),
        "censored_positive_count_numerator": float(score[positive & ~observed].sum()),
    }


def sum_censoring_counts(records: Iterable[Mapping]) -> dict:
    """Pool additive counts before applying the registered inclusive 10% limit."""
    rows = list(records)
    for row in rows:
        if any(name not in row for name in CENSORING_FIELDS):
            raise ValueError("incomplete aggressive-censoring evidence")
        if any(type(row[name]) is not int or row[name] < 0 for name in CENSORING_FIELDS[:2]):
            raise ValueError("censoring node counts must be nonnegative integers")
        if any(not math.isfinite(row[name]) or row[name] < 0 for name in CENSORING_FIELDS[2:]):
            raise ValueError("censoring numerators must be finite and nonnegative")
        if (row["censored_nodes"] > row["nodes"] or
                row["censored_positive_count_numerator"] > row["positive_count_numerator"]):
            raise ValueError("censored population exceeds its denominator")
    result = {name: sum(row[name] for row in rows) for name in CENSORING_FIELDS[:2]}
    result.update({name: math.fsum(row[name] for row in rows) for name in CENSORING_FIELDS[2:]})
    result["censored_node_fraction"] = result["censored_nodes"] / result["nodes"] if result["nodes"] else 0.0
    result["censored_positive_numerator_fraction"] = (
        result["censored_positive_count_numerator"] / result["positive_count_numerator"]
        if result["positive_count_numerator"] else 0.0
    )
    result["passed"] = (result["censored_node_fraction"] <= 0.10 and
                        result["censored_positive_numerator_fraction"] <= 0.10)
    return result
