"""Single-day cross-stock synchronization prescreens for C3.2 and C3.3."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Sequence

import numpy as np
import pandas as pd


_REQUIRED = ("date", "channel_no", "seq", "code", "ts", "qty")


def _require_orders(orders: pd.DataFrame) -> pd.DataFrame:
    missing = sorted(set(_REQUIRED).difference(orders.columns))
    if missing:
        raise ValueError(f"cross-stock orders are missing columns: {missing}")
    frame = orders.copy()
    frame["ts"] = pd.to_datetime(frame["ts"], errors="coerce")
    frame["seq"] = pd.to_numeric(frame["seq"], errors="coerce")
    frame["qty"] = pd.to_numeric(frame["qty"], errors="coerce")
    if frame[["ts", "seq", "qty"]].isna().any().any():
        raise ValueError("cross-stock orders contain invalid timestamps, seq, or qty")
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    return frame


def seq_neighbor_counts(orders: pd.DataFrame, *, k: int) -> pd.DataFrame:
    if int(k) <= 0:
        raise ValueError("k must be positive")
    frame = _require_orders(orders)
    neighbor_counts = np.zeros(len(frame), dtype=np.int64)
    neighbor_codes: list[tuple[str, ...]] = [()] * len(frame)
    working = frame.reset_index(drop=False).rename(columns={"index": "_source_index"})
    for _, group in working.groupby(["date", "channel_no"], sort=True):
        ordered = group.sort_values(["seq", "_source_index"], kind="mergesort")
        positions = ordered.index.to_numpy(dtype=np.int64)
        codes = ordered["code"].to_numpy(dtype=object)
        for local_position, source_position in enumerate(positions):
            start = max(0, local_position - int(k))
            end = min(len(positions), local_position + int(k) + 1)
            own = str(codes[local_position])
            observed = tuple(
                sorted(
                    {
                        str(codes[index])
                        for index in range(start, end)
                        if index != local_position and str(codes[index]) != own
                    }
                )
            )
            neighbor_counts[source_position] = len(observed)
            neighbor_codes[source_position] = observed
    result = frame.copy()
    result["neighbor_count"] = neighbor_counts
    result["neighbor_codes"] = neighbor_codes
    return result


def permute_sequence_labels(
    orders: pd.DataFrame,
    *,
    seed: int,
    method: str,
    block_ms: int = 100,
) -> pd.DataFrame:
    frame = _require_orders(orders)
    if method not in {"full_window", "local_time_block"}:
        raise ValueError("unknown sequence-label permutation method")
    if int(block_ms) <= 0:
        raise ValueError("block_ms must be positive")
    result = frame.copy()
    rng = np.random.default_rng(int(seed))
    strata = ["date", "channel_no"]
    if method == "local_time_block":
        elapsed_ms = (
            (frame["ts"] - frame["ts"].dt.normalize()).dt.total_seconds() * 1000.0
        )
        result["_local_block"] = np.floor(elapsed_ms / int(block_ms)).astype(np.int64)
        strata.append("_local_block")
    grouped = result.groupby(strata, sort=True, dropna=False).indices
    label_columns = ["code", "qty"]
    for positions in grouped.values():
        index = np.asarray(positions, dtype=np.int64)
        labels = result.iloc[index][label_columns].to_numpy(copy=True)
        result.iloc[index, result.columns.get_indexer(label_columns)] = labels[
            rng.permutation(len(index))
        ]
    return result.drop(columns=["_local_block"], errors="ignore")


def circular_shift_stocks(
    orders: pd.DataFrame,
    *,
    seed: int,
    window_start: str | pd.Timestamp,
    window_end: str | pd.Timestamp,
) -> pd.DataFrame:
    frame = _require_orders(orders)
    start = pd.Timestamp(window_start)
    end = pd.Timestamp(window_end)
    duration_us = int((end - start).total_seconds() * 1_000_000)
    if duration_us <= 0:
        raise ValueError("circular-shift window must be positive")
    if not (frame["ts"].ge(start) & frame["ts"].lt(end)).all():
        raise ValueError("orders fall outside the circular-shift window")
    result = frame.copy()
    rng = np.random.default_rng(int(seed))
    for _, positions in frame.groupby("code", sort=True).indices.items():
        index = np.asarray(positions, dtype=np.int64)
        offset = int(rng.integers(0, duration_us))
        elapsed = (frame.iloc[index]["ts"] - start).astype("timedelta64[us]").astype(
            np.int64
        )
        shifted = start + pd.to_timedelta((elapsed + offset) % duration_us, unit="us")
        result.iloc[index, result.columns.get_loc("ts")] = shifted.to_numpy(
            dtype="datetime64[us]"
        )
    return result


def cross_stock_same_qty_pairs(
    orders: pd.DataFrame,
    *,
    tolerances_ms: Sequence[int],
    popular_quantities: Sequence[int],
) -> pd.DataFrame:
    frame = _require_orders(orders).sort_values("ts", kind="mergesort").reset_index(
        drop=True
    )
    tolerances = tuple(int(value) for value in tolerances_ms)
    popular = tuple(int(value) for value in popular_quantities)
    if not tolerances or any(value <= 0 for value in tolerances):
        raise ValueError("pair tolerances must be positive")
    frame["_timestamp_us"] = frame["ts"].to_numpy(
        dtype="datetime64[us]"
    ).astype(np.int64)
    frame["_qty_int"] = np.rint(frame["qty"].to_numpy(dtype=float)).astype(np.int64)
    rows: list[dict[str, object]] = []
    for tolerance in tolerances:
        # pandas 3 stores the parsed timestamps at microsecond resolution.
        threshold = int(tolerance) * 1_000
        counts: Counter[int] = Counter()
        for quantity, qty_group in frame.groupby("_qty_int", sort=False):
            timestamps = np.sort(qty_group["_timestamp_us"].to_numpy(dtype=np.int64))
            left = np.searchsorted(timestamps, timestamps - threshold, side="left")
            total_pairs = int(np.sum(np.arange(len(timestamps), dtype=np.int64) - left))
            same_stock_pairs = 0
            for _, stock_group in qty_group.groupby("code", sort=False):
                stock_timestamps = np.sort(
                    stock_group["_timestamp_us"].to_numpy(dtype=np.int64)
                )
                stock_left = np.searchsorted(
                    stock_timestamps,
                    stock_timestamps - threshold,
                    side="left",
                )
                same_stock_pairs += int(
                    np.sum(
                        np.arange(len(stock_timestamps), dtype=np.int64) - stock_left
                    )
                )
            cross_stock_pairs = total_pairs - same_stock_pairs
            if cross_stock_pairs:
                counts[int(quantity)] = cross_stock_pairs
        total = int(sum(counts.values()))
        for value in popular:
            count = int(counts.get(value, 0))
            rows.append(
                {
                    "tolerance_ms": tolerance,
                    "quantity_bucket": str(value),
                    "quantity": value,
                    "pair_count": count,
                    "total_pair_count": total,
                    "mass": count / total if total else 0.0,
                }
            )
        other_round = sum(
            count
            for value, count in counts.items()
            if value not in popular and value % 100 == 0
        )
        non_round = sum(
            count
            for value, count in counts.items()
            if value not in popular and value % 100 != 0
        )
        for bucket, count in (("other_round", other_round), ("non_round", non_round)):
            rows.append(
                {
                    "tolerance_ms": tolerance,
                    "quantity_bucket": bucket,
                    "quantity": pd.NA,
                    "pair_count": int(count),
                    "total_pair_count": total,
                    "mass": count / total if total else 0.0,
                }
            )
        for value, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
            if value in popular:
                continue
            rows.append(
                {
                    "tolerance_ms": tolerance,
                    "quantity_bucket": "top_quantity",
                    "quantity": value,
                    "pair_count": int(count),
                    "total_pair_count": total,
                    "mass": count / total if total else 0.0,
                }
            )
    return pd.DataFrame(rows)


def _neighbor_metrics(frame: pd.DataFrame, ks: Sequence[int]) -> dict[str, float]:
    return {
        f"k={int(k)}": float(seq_neighbor_counts(frame, k=int(k))["neighbor_count"].mean())
        for k in ks
    }


def _pair_metrics(
    frame: pd.DataFrame,
    tolerances_ms: Sequence[int],
    popular_quantities: Sequence[int],
) -> dict[str, float]:
    table = cross_stock_same_qty_pairs(
        frame,
        tolerances_ms=tolerances_ms,
        popular_quantities=popular_quantities,
    )
    return {
        f"{int(tolerance)}ms": float(
            table.loc[
                table["tolerance_ms"].eq(int(tolerance)), "total_pair_count"
            ].max()
        )
        for tolerance in tolerances_ms
    }


def build_cross_stock_daily_gate(
    orders: pd.DataFrame,
    *,
    seed: int,
    replicates: int,
    neighbor_ks: Sequence[int],
    tolerances_ms: Sequence[int],
    popular_quantities: Sequence[int],
) -> dict[str, pd.DataFrame]:
    frame = _require_orders(orders)
    if int(replicates) <= 0:
        raise ValueError("replicates must be positive")
    actual_rows: list[dict[str, object]] = []
    for coordinate, value in _neighbor_metrics(frame, neighbor_ks).items():
        actual_rows.append(
            {"candidate_id": "C3.2", "metric": "mean_cross_stock_neighbors", "coordinate": coordinate, "actual": value}
        )
    for coordinate, value in _pair_metrics(
        frame, tolerances_ms, popular_quantities
    ).items():
        actual_rows.append(
            {"candidate_id": "C3.3", "metric": "same_qty_pair_count", "coordinate": coordinate, "actual": value}
        )

    null_values: defaultdict[tuple[str, str, str, str], list[float]] = defaultdict(list)
    start = frame["ts"].min().normalize() + pd.Timedelta(hours=9, minutes=30)
    end = start + pd.Timedelta(minutes=5)
    for replicate in range(int(replicates)):
        replicate_seed = int(seed) + replicate
        for null_id, method in (
            ("channel_day_window_permutation", "full_window"),
            ("local_time_block_permutation", "local_time_block"),
        ):
            transformed = permute_sequence_labels(
                frame,
                seed=replicate_seed,
                method=method,
                block_ms=100,
            )
            for coordinate, value in _neighbor_metrics(
                transformed, neighbor_ks
            ).items():
                null_values[("C3.2", null_id, "mean_cross_stock_neighbors", coordinate)].append(value)
        shifted = circular_shift_stocks(
            frame,
            seed=replicate_seed,
            window_start=start,
            window_end=end,
        )
        for coordinate, value in _pair_metrics(
            shifted, tolerances_ms, popular_quantities
        ).items():
            null_values[("C3.3", "independent_stock_circular_shift", "same_qty_pair_count", coordinate)].append(value)
    null_rows = [
        {
            "candidate_id": key[0],
            "null_id": key[1],
            "metric": key[2],
            "coordinate": key[3],
            "null_mean": float(np.mean(values)),
            "replicates": len(values),
        }
        for key, values in sorted(null_values.items())
    ]
    counts = (
        frame.groupby("qty", sort=True).size().rename("order_count").reset_index()
    )
    top = counts.sort_values(["order_count", "qty"], ascending=[False, True]).reset_index(
        drop=True
    )
    top["rank"] = np.arange(1, len(top) + 1)
    coverage = pd.DataFrame(
        [
            {
                "date": str(frame["date"].iloc[0]),
                "eligible_orders": len(frame),
                "stock_count": int(frame["code"].nunique()),
                "channel_count": int(frame["channel_no"].nunique()),
                "duplicate_seq_rows": int(
                    frame.duplicated(["date", "channel_no", "seq"], keep=False).sum()
                ),
            }
        ]
    )
    return {
        "actual": pd.DataFrame(actual_rows),
        "null": pd.DataFrame(null_rows),
        "coverage": coverage,
        "top_quantities": top.loc[:, ["rank", "qty", "order_count"]],
    }


__all__ = [
    "build_cross_stock_daily_gate",
    "circular_shift_stocks",
    "cross_stock_same_qty_pairs",
    "permute_sequence_labels",
    "seq_neighbor_counts",
]
