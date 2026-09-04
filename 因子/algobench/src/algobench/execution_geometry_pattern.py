"""Sparse descriptive tables for the C7 exact-depth market pattern."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np
import pandas as pd


Q_RELATIONS = ("Q<D", "Q=D", "Q>D")
EXECUTION_STATUSES = (
    "no_exact_depletion_no_penetration",
    "exact_best_depletion",
    "penetrated_next_level",
)
EVENT_SUBSETS: tuple[tuple[str, str, str], ...] = (
    ("all_joint_orders_submit_qty", "submit_qty", "submit_qty"),
    ("ratio_exact_submit_qty", "submit_qty", "common_qty"),
    ("exact_depletion_depth_qty", "opponent_best_qty_pre", "depth_qty"),
    ("exact_depletion_submit_qty", "submit_qty", "submit_qty"),
    ("ratio_exact_and_depletion_qty", "submit_qty", "common_qty"),
    ("ratio_exact_not_depleted_qty", "submit_qty", "common_qty"),
    ("depletion_with_q_gt_d_depth_qty", "opponent_best_qty_pre", "depth_qty"),
    ("depletion_with_q_gt_d_submit_qty", "submit_qty", "submit_qty"),
)
FORBIDDEN_SCHEMA_TOKENS = ("factor", "return", "rank_ic", "null")


def _require(frame: pd.DataFrame, columns: Sequence[str], *, name: str) -> None:
    missing = sorted(set(columns).difference(frame.columns))
    if missing:
        raise ValueError(f"{name} is missing required columns: {missing}")


def add_quantity_relation(geometry: pd.DataFrame) -> pd.DataFrame:
    """Add Q/D relation using exact integer comparisons."""

    _require(
        geometry,
        ("submit_qty", "opponent_best_qty_pre"),
        name="geometry",
    )
    result = geometry.copy()
    q = pd.to_numeric(result["submit_qty"], errors="coerce")
    d = pd.to_numeric(result["opponent_best_qty_pre"], errors="coerce")
    valid = q.notna() & d.notna() & q.gt(0) & d.gt(0)
    relation = np.full(len(result), "indeterminate", dtype=object)
    q_int = q.fillna(0).to_numpy(dtype=np.int64)
    d_int = d.fillna(0).to_numpy(dtype=np.int64)
    valid_values = valid.to_numpy(dtype=bool)
    relation[valid_values & (q_int < d_int)] = "Q<D"
    relation[valid_values & (q_int == d_int)] = "Q=D"
    relation[valid_values & (q_int > d_int)] = "Q>D"
    result["q_relation"] = relation
    return result


def _joint_orders(geometry: pd.DataFrame) -> pd.DataFrame:
    result = add_quantity_relation(geometry)
    status_source = (
        result["execution_status"]
        if "execution_status" in result
        else result["geometry_status"]
    )
    status = status_source.astype(str).replace(
        {"blocked_by_best": "no_exact_depletion_no_penetration"}
    )
    result["execution_status"] = status
    eligible = result["q_relation"].isin(Q_RELATIONS) & status.isin(
        EXECUTION_STATUSES
    )
    if "trade_message_count" in result:
        eligible &= pd.to_numeric(
            result["trade_message_count"], errors="coerce"
        ).fillna(0).gt(0)
    return result.loc[eligible].reset_index(drop=True)


def _period(values: pd.Series) -> pd.Series:
    dates = pd.to_datetime(values, errors="coerce")
    labels = np.where(
        dates.dt.year.eq(2024),
        "2024",
        np.where(dates.dt.year.eq(2025), "2025", "2026H1"),
    )
    return pd.Series(labels, index=values.index, dtype="object")


def _open_minute(values: pd.Series) -> pd.Series:
    timestamps = pd.to_datetime(values, errors="coerce")
    return timestamps.dt.strftime("%H:%M")


def _scope_views(frame: pd.DataFrame):
    yield "all", "all", frame
    dimensions = (
        ("side", "side"),
        ("ord_type", "ord_type"),
        ("price_reach", "price_reach"),
        ("period", "_period"),
        ("open_minute", "_open_minute"),
    )
    working = frame.copy()
    if "date" in working:
        working["_period"] = _period(working["date"])
    if "submit_ts" in working:
        working["_open_minute"] = _open_minute(working["submit_ts"])
    for scope_type, column in dimensions:
        if column not in working:
            continue
        for value, selected in working.groupby(column, dropna=False, sort=True):
            scope_value = "unknown" if pd.isna(value) or str(value) == "" else str(value)
            yield scope_type, scope_value, selected


def build_joint_relation_execution(geometry: pd.DataFrame) -> pd.DataFrame:
    joint = _joint_orders(geometry)
    rows: list[dict[str, object]] = []
    for scope_type, scope_value, selected in _scope_views(joint):
        denominator = int(len(selected))
        counts = selected.groupby(
            ["q_relation", "execution_status"], sort=False
        ).size()
        for relation in Q_RELATIONS:
            for status in EXECUTION_STATUSES:
                count = int(counts.get((relation, status), 0))
                rows.append(
                    {
                        "scope_type": scope_type,
                        "scope_value": scope_value,
                        "q_relation": relation,
                        "execution_status": status,
                        "order_count": count,
                        "order_mass": count / denominator if denominator else 0.0,
                    }
                )
    result = pd.DataFrame(rows)
    if not result.empty:
        result["order_count"] = result["order_count"].astype("int64")
    return result


def _event_mask(frame: pd.DataFrame, event_subset: str) -> pd.Series:
    relation = frame["q_relation"]
    exact = frame["execution_status"].eq("exact_best_depletion")
    masks = {
        "all_joint_orders_submit_qty": pd.Series(True, index=frame.index),
        "ratio_exact_submit_qty": relation.eq("Q=D"),
        "exact_depletion_depth_qty": exact,
        "exact_depletion_submit_qty": exact,
        "ratio_exact_and_depletion_qty": relation.eq("Q=D") & exact,
        "ratio_exact_not_depleted_qty": relation.eq("Q=D") & ~exact,
        "depletion_with_q_gt_d_depth_qty": relation.eq("Q>D") & exact,
        "depletion_with_q_gt_d_submit_qty": relation.eq("Q>D") & exact,
    }
    return masks[event_subset]


def build_exact_quantity_frequencies(geometry: pd.DataFrame) -> pd.DataFrame:
    joint = _joint_orders(geometry)
    rows: list[dict[str, object]] = []
    for scope_type, scope_value, selected in _scope_views(joint):
        for event_subset, source_column, quantity_role in EVENT_SUBSETS:
            event_rows = selected.loc[_event_mask(selected, event_subset)]
            quantities = pd.to_numeric(
                event_rows[source_column], errors="coerce"
            )
            if quantities.isna().any() or quantities.le(0).any():
                raise ValueError(f"{event_subset} contains invalid quantities")
            counts = quantities.astype("int64").value_counts(sort=False)
            ordered = sorted(
                ((int(qty), int(count)) for qty, count in counts.items()),
                key=lambda item: (-item[1], item[0]),
            )
            denominator = sum(count for _, count in ordered)
            for rank, (qty, count) in enumerate(ordered, start=1):
                rows.append(
                    {
                        "scope_type": scope_type,
                        "scope_value": scope_value,
                        "event_subset": event_subset,
                        "quantity_role": quantity_role,
                        "qty": qty,
                        "order_count": count,
                        "order_mass": count / denominator,
                        "qty_rank": rank,
                    }
                )
    result = pd.DataFrame(rows)
    for column in ("qty", "order_count", "qty_rank"):
        if column in result:
            result[column] = result[column].astype("int64")
    return result


def build_order_type_price_reach_table(geometry: pd.DataFrame) -> pd.DataFrame:
    joint = _joint_orders(geometry)
    rows: list[dict[str, object]] = []
    for dimension in ("ord_type", "price_reach"):
        if dimension not in joint:
            continue
        working = joint.assign(
            dimension_value=joint[dimension].fillna("unknown").astype(str)
        )
        grouped = working.groupby(
            ["side", "dimension_value", "q_relation", "execution_status"],
            dropna=False,
        ).size()
        denominators = working.groupby(
            ["side", "dimension_value"], dropna=False
        ).size()
        for key, count in grouped.items():
            side, value, relation, status = key
            denominator = int(denominators.loc[(side, value)])
            rows.append(
                {
                    "dimension_type": dimension,
                    "side": str(side),
                    "dimension_value": str(value),
                    "q_relation": str(relation),
                    "execution_status": str(status),
                    "order_count": int(count),
                    "order_mass": int(count) / denominator,
                }
            )
    result = pd.DataFrame(rows)
    if not result.empty:
        result["order_count"] = result["order_count"].astype("int64")
    return result


def validate_pattern_bundle(bundle: Mapping[str, pd.DataFrame]) -> None:
    if not bundle:
        raise ValueError("pattern bundle cannot be empty")
    for name, frame in bundle.items():
        lowered = [str(column).lower() for column in frame.columns]
        forbidden = sorted(
            column
            for column in lowered
            if any(token in column for token in FORBIDDEN_SCHEMA_TOKENS)
        )
        if forbidden:
            raise ValueError(f"{name} has forbidden output columns: {forbidden}")
        if frame.isna().any().any():
            raise ValueError(f"{name} contains null values")
        if "order_count" in frame:
            counts = pd.to_numeric(frame["order_count"], errors="raise")
            if counts.lt(0).any() or not pd.api.types.is_integer_dtype(counts):
                raise ValueError(f"{name} order_count must be non-negative int64")
            if counts.dtype != np.dtype("int64"):
                raise ValueError(f"{name} order_count must be int64")
    joint = bundle.get("joint_relation_execution")
    if joint is not None and not joint.empty:
        masses = joint.groupby(["scope_type", "scope_value"])["order_mass"].sum()
        if not np.allclose(masses.to_numpy(), 1.0):
            raise ValueError("joint table scope mass does not conserve")
    frequencies = bundle.get("qty_frequency_exact")
    if frequencies is not None and not frequencies.empty:
        groups = ["scope_type", "scope_value", "event_subset", "quantity_role"]
        masses = frequencies.groupby(groups)["order_mass"].sum()
        if not np.allclose(masses.to_numpy(), 1.0):
            raise ValueError("exact quantity frequency mass does not conserve")


__all__ = [
    "add_quantity_relation",
    "build_exact_quantity_frequencies",
    "build_joint_relation_execution",
    "build_order_type_price_reach_table",
    "validate_pattern_bundle",
]
