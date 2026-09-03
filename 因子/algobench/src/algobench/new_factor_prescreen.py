"""Shared sufficient statistics for label-free new-factor prescreens."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import Enum
import json
import math
from typing import Sequence

import numpy as np
import pandas as pd

from .prescreen_random import random_index, seed_state

try:
    from numba import get_num_threads, njit, prange
except ImportError:  # pragma: no cover - production environment includes Numba.
    njit = None
    prange = range

    def get_num_threads() -> int:
        return 1


RAW_BIN_COLUMNS = (
    "candidate_id",
    "date",
    "period",
    "stratum",
    "coordinate",
    "count",
    "total",
    "mass",
)
ACTUAL_SUMMARY_COLUMNS = (
    "candidate_id",
    "coordinate",
    "actual",
    "actual_mass",
    "rank",
)
NULL_SUMMARY_COLUMNS = (
    "candidate_id",
    "null_id",
    "coordinate",
    "actual",
    "null_mean",
    "envelope_lower_99",
    "envelope_upper_99",
    "excess",
    "ratio",
    "replicates",
)
DAILY_PERSISTENCE_COLUMNS = (
    "candidate_id",
    "date",
    "coordinate",
    "actual_mass",
)
TOP_MODE_COLUMNS = (
    "candidate_id",
    "rank",
    "coordinate",
    "actual",
    "actual_mass",
    "coverage",
    "cross_period_direction",
)
COVERAGE_COLUMNS = (
    "candidate_id",
    "date",
    "eligible_count",
    "decidable_count",
    "indeterminate_count",
    "right_censored_count",
    "stock_count",
    "stock_day_count",
    "coverage",
)


class Decision(str, Enum):
    ADVANCE = "advance"
    REVISE_NULL = "revise_null"
    DIAGNOSTIC_ONLY = "diagnostic_only"
    STOP = "stop"
    NOT_RUN = "not_run"


@dataclass(frozen=True)
class NullSearchResult:
    coordinates: tuple[object, ...]
    actual_coordinate: object
    actual_maximum: float
    null_coordinates: tuple[object, ...]
    null_maxima: tuple[float, ...]
    null_mean_by_coordinate: tuple[float, ...]
    envelope_lower: tuple[float, ...]
    envelope_upper: tuple[float, ...]


def canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def validate_machine_frame(
    frame: pd.DataFrame,
    expected_columns: Sequence[str],
) -> None:
    expected = tuple(str(value) for value in expected_columns)
    actual = tuple(str(value) for value in frame.columns)
    if actual != expected:
        raise ValueError(
            f"machine table column order mismatch: expected={expected}, actual={actual}"
        )


def assign_native_bins(
    values: Sequence[float] | np.ndarray,
    *,
    edges: Sequence[float],
    labels: Sequence[object],
) -> np.ndarray:
    observations = np.asarray(values, dtype=np.float64)
    boundaries = np.asarray(edges, dtype=np.float64)
    names = tuple(labels)
    if (
        boundaries.ndim != 1
        or len(boundaries) != len(names) + 1
        or not np.all(np.diff(boundaries) > 0)
        or not np.isneginf(boundaries[0])
        or not np.isposinf(boundaries[-1])
    ):
        raise ValueError("native bin edges must be increasing and cover all finite values")
    result = np.empty(observations.shape, dtype=object)
    result[:] = None
    finite = np.isfinite(observations)
    positions = np.searchsorted(boundaries, observations[finite], side="right") - 1
    positions = np.minimum(positions, len(names) - 1)
    result[finite] = np.asarray(names, dtype=object)[positions]
    if int(np.count_nonzero(result[finite] != None)) != int(finite.sum()):  # noqa: E711
        raise RuntimeError("finite observation was not assigned to exactly one bin")
    return result


def categorize_native(
    values: Sequence[object],
    *,
    categories: Sequence[object],
    other: object,
) -> np.ndarray:
    allowed = set(categories)
    result = np.empty(len(values), dtype=object)
    for index, value in enumerate(values):
        if value is None or pd.isna(value):
            result[index] = None
        else:
            result[index] = value if value in allowed else other
    return result


def search_actual_and_null(
    *,
    actual: Sequence[float] | np.ndarray,
    null_replicates: Sequence[Sequence[float]] | np.ndarray,
    coordinates: Sequence[object],
    simultaneous_level: float = 0.99,
) -> NullSearchResult:
    actual_values = np.asarray(actual, dtype=np.float64)
    null_values = np.asarray(null_replicates, dtype=np.float64)
    coordinate_values = tuple(coordinates)
    if actual_values.ndim != 1 or null_values.ndim != 2:
        raise ValueError("actual must be 1-D and null_replicates must be 2-D")
    if len(actual_values) != len(coordinate_values) or null_values.shape[1] != len(
        coordinate_values
    ):
        raise ValueError("actual, null, and coordinate shapes do not match")
    if not np.isfinite(actual_values).all() or not np.isfinite(null_values).all():
        raise ValueError("candidate search requires finite statistics")
    if not 0.0 < simultaneous_level < 1.0 or null_values.shape[0] < 1:
        raise ValueError("simultaneous envelope level and replicate count are invalid")

    actual_position = int(np.argmax(actual_values))
    null_positions = np.argmax(null_values, axis=1)
    null_mean = null_values.mean(axis=0)
    maximum_deviations = np.max(np.abs(null_values - null_mean), axis=1)
    radius = float(
        np.quantile(maximum_deviations, simultaneous_level, method="higher")
    )
    lower = null_mean - radius
    upper = null_mean + radius
    return NullSearchResult(
        coordinates=coordinate_values,
        actual_coordinate=coordinate_values[actual_position],
        actual_maximum=float(actual_values[actual_position]),
        null_coordinates=tuple(coordinate_values[int(value)] for value in null_positions),
        null_maxima=tuple(float(value) for value in null_values.max(axis=1)),
        null_mean_by_coordinate=tuple(float(value) for value in null_mean),
        envelope_lower=tuple(float(value) for value in lower),
        envelope_upper=tuple(float(value) for value in upper),
    )


def _require_columns(frame: pd.DataFrame, columns: Sequence[str], *, name: str) -> None:
    missing = sorted(set(columns).difference(frame.columns))
    if missing:
        raise ValueError(f"{name} is missing required columns: {missing}")


def _stable_counting_group_order_impl(
    groups: np.ndarray,
    group_count: int,
) -> tuple[np.ndarray, np.ndarray]:
    counts = np.zeros(int(group_count), dtype=np.int64)
    for group in groups:
        counts[int(group)] += 1
    starts = np.zeros(int(group_count) + 1, dtype=np.int64)
    for group in range(int(group_count)):
        starts[group + 1] = starts[group] + counts[group]
    cursors = starts[:-1].copy()
    order = np.empty(len(groups), dtype=np.int64)
    for position in range(len(groups)):
        group = int(groups[position])
        order[cursors[group]] = position
        cursors[group] += 1
    nonempty = 0
    for count in counts:
        if count > 0:
            nonempty += 1
    offsets = np.empty(nonempty + 1, dtype=np.int64)
    offsets[0] = 0
    output_position = 1
    total = 0
    for count in counts:
        if count > 0:
            total += count
            offsets[output_position] = total
            output_position += 1
    return order, offsets


_stable_counting_group_order = (
    njit(cache=True, nogil=True)(_stable_counting_group_order_impl)
    if njit is not None
    else _stable_counting_group_order_impl
)


def _factorized_group_order(
    keys: Sequence[Sequence[object] | np.ndarray | pd.Series],
) -> tuple[np.ndarray, np.ndarray]:
    """Return a stable lexicographic order and contiguous group offsets."""

    if not keys:
        raise ValueError("group keys must not be empty")
    size = len(keys[0])
    if any(len(values) != size for values in keys):
        raise ValueError("group keys must have equal lengths")
    group_ids = np.zeros(size, dtype=np.int64)
    group_count = 1
    for values in keys:
        codes, labels = pd.factorize(values, sort=True, use_na_sentinel=False)
        category_count = max(1, len(labels))
        group_ids = group_ids * category_count + codes.astype(
            np.int64, copy=False
        )
        group_count *= category_count
    return _stable_counting_group_order(group_ids, group_count)


def permute_qty_price_within_strata(
    orders: pd.DataFrame,
    *,
    seed: int,
    strata: Sequence[str] = ("date", "code", "side", "ord_type"),
    validate: bool = True,
) -> pd.DataFrame:
    """Re-pair prices with fixed quantities inside frozen stock-day strata."""

    required = (*strata, "qty", "price")
    _require_columns(orders, required, name="orders")
    result = orders.copy()
    rng = np.random.default_rng(int(seed))
    if validate:
        grouped = orders.groupby(list(strata), sort=True, dropna=False).indices
        for positions in grouped.values():
            index = np.asarray(positions, dtype=np.int64)
            prices = pd.to_numeric(
                orders.iloc[index]["price"], errors="coerce"
            ).to_numpy()
            result.iloc[index, result.columns.get_loc("price")] = prices[
                rng.permutation(len(index))
            ]
        validate_stratified_count_conservation(orders, result, strata=strata)
        return result
    result["_source_position"] = np.arange(len(result), dtype=np.int64)
    result["_random_order"] = rng.random(len(result))
    target = result.sort_values(
        [*strata, "_source_position"], kind="mergesort"
    )["_source_position"].to_numpy(dtype=np.int64)
    prices = result.sort_values(
        [*strata, "_random_order", "_source_position"], kind="mergesort"
    )["price"].to_numpy(copy=True)
    result.iloc[target, result.columns.get_loc("price")] = prices
    result = result.drop(columns=["_source_position", "_random_order"])
    return result


def validate_stratified_count_conservation(
    original: pd.DataFrame,
    transformed: pd.DataFrame,
    *,
    strata: Sequence[str],
) -> None:
    _require_columns(original, strata, name="original")
    _require_columns(transformed, strata, name="transformed")
    expected = original.groupby(list(strata), sort=True, dropna=False).size()
    actual = transformed.groupby(list(strata), sort=True, dropna=False).size()
    try:
        pd.testing.assert_series_equal(expected, actual)
    except AssertionError as exc:
        raise ValueError("stratified order counts are not conserved") from exc


def classify_grid_cells(
    orders: pd.DataFrame,
    *,
    share_grids: Sequence[int],
    notional_grids: Sequence[float],
    notional_relative_tolerance: float,
) -> pd.DataFrame:
    _require_columns(orders, ("qty", "price"), name="orders")
    shares = np.asarray(tuple(int(value) for value in share_grids), dtype=np.int64)
    notionals = np.asarray(tuple(float(value) for value in notional_grids), dtype=float)
    if (
        shares.size == 0
        or notionals.size == 0
        or np.any(shares <= 0)
        or np.any(notionals <= 0)
        or float(notional_relative_tolerance) < 0.0
    ):
        raise ValueError("grid coordinates and tolerance must be positive")
    qty = pd.to_numeric(orders["qty"], errors="coerce").to_numpy(dtype=float)
    price = pd.to_numeric(orders["price"], errors="coerce").to_numpy(dtype=float)
    finite = np.isfinite(qty) & np.isfinite(price) & (qty > 0) & (price > 0)
    integer_qty = np.zeros(len(qty), dtype=np.int64)
    integer_qty[finite] = np.rint(qty[finite]).astype(np.int64)
    share_grid = finite & np.any(
        integer_qty[:, None] % shares[None, :] == 0,
        axis=1,
    )
    amount = qty * price
    relative_distance = np.full((len(qty), len(notionals)), np.inf, dtype=float)
    relative_distance[finite] = np.abs(
        amount[finite, None] - notionals[None, :]
    ) / notionals[None, :]
    notional_grid = finite & np.any(
        relative_distance <= float(notional_relative_tolerance), axis=1
    )
    cell = np.full(len(qty), "neither", dtype=object)
    cell[share_grid & ~notional_grid] = "share_only"
    cell[~share_grid & notional_grid] = "notional_only"
    cell[share_grid & notional_grid] = "both"
    return pd.DataFrame(
        {
            "share_grid": share_grid,
            "notional_grid": notional_grid,
            "grid_cell": cell,
            "notional": amount,
        },
        index=orders.index,
    )


def _grid_cell_histogram_kernel_impl(
    quantities: np.ndarray,
    prices: np.ndarray,
    share_grids: np.ndarray,
    notional_grids: np.ndarray,
    tolerance: float,
) -> np.ndarray:
    notional_only = 0
    share_only = 0
    both = 0
    neither = 0
    for position in prange(len(quantities)):
        quantity = quantities[position]
        price = prices[position]
        valid = (
            np.isfinite(quantity)
            and np.isfinite(price)
            and quantity > 0
            and price > 0
        )
        share = False
        notional = False
        if valid:
            integer_quantity = int(np.rint(quantity))
            for grid in share_grids:
                if integer_quantity % int(grid) == 0:
                    share = True
                    break
            amount = quantity * price
            for grid in notional_grids:
                if abs(amount - grid) / grid <= tolerance:
                    notional = True
                    break
        if notional and not share:
            bucket = 0
        elif share and not notional:
            bucket = 1
        elif share and notional:
            bucket = 2
        else:
            bucket = 3
        if bucket == 0:
            notional_only += 1
        elif bucket == 1:
            share_only += 1
        elif bucket == 2:
            both += 1
        else:
            neither += 1
    return np.asarray((notional_only, share_only, both, neither), dtype=np.int64)


_grid_cell_histogram_kernel = (
    njit(cache=True, nogil=True, parallel=True)(_grid_cell_histogram_kernel_impl)
    if njit is not None
    else _grid_cell_histogram_kernel_impl
)


def grid_cell_histogram(
    orders: pd.DataFrame,
    *,
    share_grids: Sequence[int],
    notional_grids: Sequence[float],
    notional_relative_tolerance: float,
) -> np.ndarray:
    """Count C1.1 cells without materializing one object label per order."""

    _require_columns(orders, ("qty", "price"), name="orders")
    shares = np.asarray(tuple(int(value) for value in share_grids), dtype=np.int64)
    notionals = np.asarray(tuple(float(value) for value in notional_grids), dtype=float)
    if (
        not len(shares)
        or not len(notionals)
        or np.any(shares <= 0)
        or np.any(notionals <= 0)
        or float(notional_relative_tolerance) < 0
    ):
        raise ValueError("grid coordinates and tolerance must be positive")
    return _grid_cell_histogram_kernel(
        pd.to_numeric(orders["qty"], errors="coerce").to_numpy(dtype=float),
        pd.to_numeric(orders["price"], errors="coerce").to_numpy(dtype=float),
        shares,
        notionals,
        float(notional_relative_tolerance),
    )


def _qty_price_null_histogram_kernel_impl(
    quantities: np.ndarray,
    grouped_prices: np.ndarray,
    group_offsets: np.ndarray,
    seeds: np.ndarray,
    share_grids: np.ndarray,
    notional_grids: np.ndarray,
    tolerance: float,
) -> np.ndarray:
    result = np.zeros((len(seeds), 4), dtype=np.int64)
    for replicate in prange(len(seeds)):
        random_state = seed_state(int(seeds[replicate]))
        prices = grouped_prices.copy()
        for group_position in range(len(group_offsets) - 1):
            start = int(group_offsets[group_position])
            end = int(group_offsets[group_position + 1])
            for position in range(end - 1, start, -1):
                random_state, offset = random_index(
                    random_state, position - start + 1
                )
                other = start + offset
                temporary = prices[position]
                prices[position] = prices[other]
                prices[other] = temporary
        for position in range(len(prices)):
            quantity = quantities[position]
            price = prices[position]
            valid = (
                np.isfinite(quantity)
                and np.isfinite(price)
                and quantity > 0
                and price > 0
            )
            share = False
            notional = False
            if valid:
                integer_quantity = int(np.rint(quantity))
                for grid in share_grids:
                    if integer_quantity % int(grid) == 0:
                        share = True
                        break
                amount = quantity * price
                for grid in notional_grids:
                    if abs(amount - grid) / grid <= tolerance:
                        notional = True
                        break
            if notional and not share:
                bucket = 0
            elif share and not notional:
                bucket = 1
            elif share and notional:
                bucket = 2
            else:
                bucket = 3
            result[replicate, bucket] += 1
    return result


_qty_price_null_histogram_kernel = (
    njit(cache=True, nogil=True, parallel=True)(_qty_price_null_histogram_kernel_impl)
    if njit is not None
    else _qty_price_null_histogram_kernel_impl
)


def qty_price_null_histograms(
    orders: pd.DataFrame,
    *,
    seeds: Sequence[int],
    strata: Sequence[str],
    share_grids: Sequence[int],
    notional_grids: Sequence[float],
    notional_relative_tolerance: float,
) -> np.ndarray:
    """Run all C1.1 within-stratum price permutations on compact arrays."""

    required = (*strata, "qty", "price")
    _require_columns(orders, required, name="orders")
    seed_values = np.asarray(tuple(int(value) for value in seeds), dtype=np.int64)
    shares = np.asarray(tuple(int(value) for value in share_grids), dtype=np.int64)
    notionals = np.asarray(tuple(float(value) for value in notional_grids), dtype=float)
    if (
        not len(seed_values)
        or not len(shares)
        or not len(notionals)
        or np.any(shares <= 0)
        or np.any(notionals <= 0)
        or float(notional_relative_tolerance) < 0
    ):
        raise ValueError("C1.1 null seeds, grids, and tolerance are invalid")
    order, offsets = _factorized_group_order(
        tuple(orders[column] for column in strata)
    )
    return _qty_price_null_histogram_kernel(
        pd.to_numeric(orders["qty"], errors="coerce").to_numpy(dtype=float)[order],
        pd.to_numeric(orders["price"], errors="coerce").to_numpy(dtype=float)[order],
        offsets,
        seed_values,
        shares,
        notionals,
        float(notional_relative_tolerance),
    )


def divisibility_spectrum(
    quantities: Sequence[int] | np.ndarray,
    *,
    divisors: Sequence[int],
) -> pd.DataFrame:
    qty = np.asarray(quantities, dtype=float)
    divisor_values = np.asarray(tuple(int(value) for value in divisors), dtype=np.int64)
    if divisor_values.size == 0 or np.any(divisor_values <= 0):
        raise ValueError("divisors must be positive")
    finite = np.isfinite(qty) & (qty > 0) & np.equal(qty, np.rint(qty))
    integers = np.rint(qty[finite]).astype(np.int64)
    common_modulus = math.lcm(*(int(value) for value in divisor_values))
    if common_modulus <= 1_000_000:
        remainder_counts = np.bincount(
            np.remainder(integers, common_modulus), minlength=common_modulus
        )
        counts = np.asarray(
            [
                int(remainder_counts[:: int(divisor)].sum())
                for divisor in divisor_values
            ],
            dtype=np.int64,
        )
    else:
        counts = _divisibility_count_kernel(integers, divisor_values)
    total = len(integers)
    return pd.DataFrame(
        {
            "divisor": divisor_values,
            "count": counts.astype(np.int64),
            "total": total,
            "mass": counts / total if total else np.nan,
        }
    )


def _divisibility_count_kernel_impl(
    integers: np.ndarray,
    divisors: np.ndarray,
) -> np.ndarray:
    result = np.zeros(len(divisors), dtype=np.int64)
    for position in prange(len(divisors)):
        count = 0
        for quantity in integers:
            if quantity % divisors[position] == 0:
                count += 1
        result[position] = count
    return result


_divisibility_count_kernel = (
    njit(cache=True, nogil=True, parallel=True)(_divisibility_count_kernel_impl)
    if njit is not None
    else _divisibility_count_kernel_impl
)


def _shannon_entropy(values: pd.Series) -> float:
    counts = values.value_counts(dropna=True).to_numpy(dtype=float)
    if counts.size == 0:
        return float("nan")
    probabilities = counts / counts.sum()
    return float(-np.sum(probabilities * np.log2(probabilities)))


def entropy_sufficient_statistics(orders: pd.DataFrame) -> pd.DataFrame:
    _require_columns(orders, ("date", "code", "qty"), name="orders")
    rows: list[dict[str, object]] = []
    for (date, code), group in orders.groupby(["date", "code"], sort=True):
        entropy = _shannon_entropy(group["qty"])
        rows.append(
            {
                "date": str(date),
                "code": str(code),
                "order_count": len(group),
                "unique_qty_count": int(group["qty"].nunique(dropna=True)),
                "qty_entropy": entropy,
            }
        )
    result = pd.DataFrame(rows)
    if result.empty:
        result["entropy_group"] = pd.Series(dtype="string")
        return result
    threshold = float(result["qty_entropy"].median())
    result["entropy_group"] = np.where(
        result["qty_entropy"] <= threshold,
        "low",
        "high",
    )
    return result


def qualify_far_price_orders(
    orders: pd.DataFrame,
    *,
    min_distance_ticks: int = 3,
) -> pd.Series:
    required = (
        "side",
        "ord_type",
        "price_tick",
        "same_side_best_tick_pre",
        "prestate_observable",
    )
    _require_columns(orders, required, name="orders")
    if int(min_distance_ticks) <= 0:
        raise ValueError("min_distance_ticks must be positive")
    side = orders["side"].astype("string").str.upper()
    order_type = orders["ord_type"].astype("string").str.upper()
    price = pd.to_numeric(orders["price_tick"], errors="coerce")
    best = pd.to_numeric(orders["same_side_best_tick_pre"], errors="coerce")
    observable = orders["prestate_observable"].fillna(False).astype(bool)
    distance = pd.Series(np.nan, index=orders.index, dtype=float)
    distance.loc[side.eq("B")] = best.loc[side.eq("B")] - price.loc[side.eq("B")]
    distance.loc[side.eq("S")] = price.loc[side.eq("S")] - best.loc[side.eq("S")]
    return (
        observable
        & order_type.eq("L")
        & side.isin(["B", "S"])
        & price.gt(0)
        & best.gt(0)
        & distance.ge(int(min_distance_ticks))
    )


def far_price_last_digit_histogram(
    orders: pd.DataFrame,
    *,
    min_distance_ticks: int = 3,
    normalized_strings: bool = False,
) -> np.ndarray:
    """Count eligible C1.4 price digits without an intermediate filtered frame."""

    required = (
        "side",
        "ord_type",
        "price_tick",
        "same_side_best_tick_pre",
        "prestate_observable",
    )
    _require_columns(orders, required, name="orders")
    if int(min_distance_ticks) <= 0:
        raise ValueError("min_distance_ticks must be positive")
    if {"_side_code", "_ord_type_code"}.issubset(orders.columns):
        return _far_price_last_digit_histogram_kernel(
            orders["_side_code"].to_numpy(dtype=np.int8, copy=False),
            orders["_ord_type_code"].to_numpy(dtype=np.int8, copy=False),
            pd.to_numeric(orders["price_tick"], errors="coerce").to_numpy(
                dtype=float
            ),
            pd.to_numeric(
                orders["same_side_best_tick_pre"], errors="coerce"
            ).to_numpy(dtype=float),
            orders["prestate_observable"].fillna(False).to_numpy(dtype=bool),
            int(min_distance_ticks),
        )
    if normalized_strings:
        side = orders["side"]
        order_type = orders["ord_type"]
    else:
        side = orders["side"].astype("string").str.upper()
        order_type = orders["ord_type"].astype("string").str.upper()
    buy = side.eq("B").to_numpy()
    sell = side.eq("S").to_numpy()
    price = pd.to_numeric(orders["price_tick"], errors="coerce").to_numpy(
        dtype=float
    )
    best = pd.to_numeric(
        orders["same_side_best_tick_pre"], errors="coerce"
    ).to_numpy(dtype=float)
    distance = np.where(buy, best - price, price - best)
    eligible = (
        orders["prestate_observable"].fillna(False).to_numpy(dtype=bool)
        & order_type.eq("L").to_numpy()
        & (buy | sell)
        & np.isfinite(price)
        & np.isfinite(best)
        & (price > 0)
        & (best > 0)
        & (distance >= int(min_distance_ticks))
    )
    digits = np.mod(np.rint(price[eligible]).astype(np.int64), 10)
    return np.bincount(digits, minlength=10).astype(np.int64, copy=False)


def _far_price_last_digit_histogram_kernel_impl(
    side: np.ndarray,
    order_type: np.ndarray,
    price: np.ndarray,
    best: np.ndarray,
    observable: np.ndarray,
    min_distance_ticks: int,
) -> np.ndarray:
    counts = np.zeros(10, dtype=np.int64)
    for position in range(len(price)):
        if not observable[position] or order_type[position] != 0:
            continue
        side_value = side[position]
        if side_value == 0:
            continue
        price_value = price[position]
        best_value = best[position]
        if (
            not np.isfinite(price_value)
            or not np.isfinite(best_value)
            or price_value <= 0
            or best_value <= 0
        ):
            continue
        distance = (
            best_value - price_value
            if side_value == 1
            else price_value - best_value
        )
        if distance >= min_distance_ticks:
            counts[int(np.rint(price_value)) % 10] += 1
    return counts


_far_price_last_digit_histogram_kernel = (
    njit(cache=True, nogil=True)(_far_price_last_digit_histogram_kernel_impl)
    if njit is not None
    else _far_price_last_digit_histogram_kernel_impl
)


def last_digit_distribution(price_ticks: Sequence[int] | np.ndarray) -> pd.DataFrame:
    values = np.asarray(price_ticks, dtype=float)
    finite = np.isfinite(values) & np.equal(values, np.rint(values))
    digits = np.mod(np.rint(values[finite]).astype(np.int64), 10)
    counts = np.bincount(digits, minlength=10)
    total = int(counts.sum())
    return pd.DataFrame(
        {
            "last_digit": np.arange(10, dtype=np.int64),
            "count": counts.astype(np.int64),
            "total": total,
            "mass": counts / total if total else np.nan,
        }
    )


def _best_price_null_histogram_kernel_impl(
    price_ticks: np.ndarray,
    grouped_best_ticks: np.ndarray,
    sides: np.ndarray,
    eligible_base: np.ndarray,
    group_offsets: np.ndarray,
    seeds: np.ndarray,
    min_distance_ticks: int,
) -> np.ndarray:
    result = np.zeros((len(seeds), 10), dtype=np.int64)
    for replicate in prange(len(seeds)):
        random_state = seed_state(int(seeds[replicate]))
        shifted_best = grouped_best_ticks.copy()
        for group_position in range(len(group_offsets) - 1):
            start = int(group_offsets[group_position])
            end = int(group_offsets[group_position + 1])
            for position in range(end - 1, start, -1):
                random_state, offset = random_index(
                    random_state, position - start + 1
                )
                other = start + offset
                temporary = shifted_best[position]
                shifted_best[position] = shifted_best[other]
                shifted_best[other] = temporary
        for position in range(len(shifted_best)):
            if not eligible_base[position]:
                continue
            best = shifted_best[position]
            if not np.isfinite(best) or best <= 0:
                continue
            price = price_ticks[position]
            distance = best - price if sides[position] == 0 else price - best
            if distance >= min_distance_ticks:
                result[replicate, int(price) % 10] += 1
    return result


_best_price_null_histogram_kernel = (
    njit(cache=True, nogil=True, parallel=True)(_best_price_null_histogram_kernel_impl)
    if njit is not None
    else _best_price_null_histogram_kernel_impl
)


def _variable_group_mask_impl(
    values: np.ndarray,
    group_offsets: np.ndarray,
) -> np.ndarray:
    variable = np.zeros(len(group_offsets) - 1, dtype=np.bool_)
    for group_position in range(len(group_offsets) - 1):
        start = int(group_offsets[group_position])
        end = int(group_offsets[group_position + 1])
        first = values[start]
        first_finite = np.isfinite(first)
        for position in range(start + 1, end):
            value = values[position]
            finite = np.isfinite(value)
            if finite != first_finite or (finite and value != first):
                variable[group_position] = True
                break
    return variable


_variable_group_mask = (
    njit(cache=True, nogil=True)(_variable_group_mask_impl)
    if njit is not None
    else _variable_group_mask_impl
)


def local_best_price_null_histograms(
    orders: pd.DataFrame,
    *,
    seeds: Sequence[int],
    block_ms: int,
    min_distance_ticks: int,
    group_offsets: Sequence[int] | np.ndarray | None = None,
    normalized_strings: bool = False,
) -> np.ndarray:
    """Run all C1.4 local best-price shifts on compact arrays."""

    required = (
        "date",
        "code",
        "side",
        "ord_type",
        "ts",
        "price_tick",
        "same_side_best_tick_pre",
        "prestate_observable",
    )
    _require_columns(orders, required, name="orders")
    seed_values = np.asarray(tuple(int(value) for value in seeds), dtype=np.int64)
    if (
        int(block_ms) <= 0
        or int(min_distance_ticks) <= 0
        or not len(seed_values)
    ):
        raise ValueError("positive block, distance, and null seeds are required")
    if group_offsets is None:
        order, offsets = prepare_local_best_price_null_layout(
            orders, block_ms=int(block_ms)
        )
        selected = orders.iloc[order]
    else:
        offsets = np.asarray(tuple(int(value) for value in group_offsets), dtype=np.int64)
        if (
            len(offsets) < 2
            or offsets[0] != 0
            or offsets[-1] != len(orders)
            or np.any(offsets[1:] <= offsets[:-1])
        ):
            raise ValueError("local best-price group offsets are invalid")
        selected = orders
    side = (
        selected["side"]
        if normalized_strings
        else selected["side"].astype(str).str.upper()
    )
    side_codes = np.where(side.eq("B"), 0, 1).astype(np.int8)
    price = pd.to_numeric(selected["price_tick"], errors="coerce").to_numpy(
        dtype=float
    )
    order_type = (
        selected["ord_type"]
        if normalized_strings
        else selected["ord_type"].astype(str).str.upper()
    )
    eligible_base = (
        selected["prestate_observable"].fillna(False).to_numpy(dtype=bool)
        & order_type.eq("L").to_numpy()
        & side.isin(["B", "S"]).to_numpy()
        & np.isfinite(price)
        & (price > 0)
    )
    best = pd.to_numeric(
        selected["same_side_best_tick_pre"], errors="coerce"
    ).to_numpy(dtype=float)
    variable_groups = _variable_group_mask(best, offsets)
    group_lengths = np.diff(offsets)
    variable_rows = np.repeat(variable_groups, group_lengths)
    constant_rows = ~variable_rows
    constant_eligible = constant_rows & eligible_base & np.isfinite(best) & (best > 0)
    constant_distance = np.where(
        side_codes == 0,
        best - price,
        price - best,
    )
    constant_digits = np.mod(
        price[constant_eligible & (constant_distance >= int(min_distance_ticks))]
        .astype(np.int64),
        10,
    )
    constant_histogram = np.bincount(constant_digits, minlength=10).astype(
        np.int64, copy=False
    )
    if not variable_rows.any():
        return np.repeat(constant_histogram[None, :], len(seed_values), axis=0)
    variable_lengths = group_lengths[variable_groups]
    variable_offsets = np.concatenate(
        (
            np.array([0], dtype=np.int64),
            np.cumsum(variable_lengths, dtype=np.int64),
        )
    )
    result = _best_price_null_histogram_kernel(
        price[variable_rows],
        best[variable_rows],
        side_codes[variable_rows],
        eligible_base[variable_rows],
        variable_offsets,
        seed_values,
        int(min_distance_ticks),
    )
    return result + constant_histogram


def prepare_local_best_price_null_layout(
    orders: pd.DataFrame,
    *,
    block_ms: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Return the stable group order used by the C1.4 local-shift null."""

    _require_columns(orders, ("date", "code", "side", "ts"), name="orders")
    if int(block_ms) <= 0:
        raise ValueError("block_ms must be positive")
    timestamp = pd.to_datetime(orders["ts"], errors="coerce")
    elapsed_ms = (
        (timestamp - timestamp.dt.normalize()).dt.total_seconds() * 1000.0
    )
    blocks = np.floor(elapsed_ms / int(block_ms)).astype(np.int64)
    return _factorized_group_order(
        (orders["date"], orders["code"], orders["side"], blocks)
    )


def occupancy_null_quantities(
    orders: pd.DataFrame,
    *,
    seed: int,
    min_qty: int,
    max_qty: int,
    lot_size_by_board: dict[str, int],
) -> np.ndarray:
    """Draw a smoothed log-quantity occupancy null within board and side."""

    _require_columns(orders, ("board", "side", "qty"), name="orders")
    if int(min_qty) <= 0 or int(max_qty) < int(min_qty):
        raise ValueError("occupancy quantity bounds are invalid")
    rng = np.random.default_rng(int(seed))
    result = np.empty(len(orders), dtype=np.int64)
    grouped = orders.groupby(["board", "side"], sort=True, dropna=False).indices
    for key, positions in grouped.items():
        board = str(key[0])
        lot = int(lot_size_by_board.get(board, 1))
        if lot <= 0:
            raise ValueError(f"invalid lot size for board {board!r}")
        index = np.asarray(positions, dtype=np.int64)
        source = pd.to_numeric(orders.iloc[index]["qty"], errors="coerce").to_numpy()
        source = source[np.isfinite(source) & (source > 0)]
        if not len(source):
            raise ValueError(f"occupancy stratum {key!r} has no positive quantities")
        log_source = np.log(source)
        base = rng.choice(log_source, size=len(index), replace=True)
        bandwidth = max(float(np.std(log_source, ddof=0)) * 0.25, 0.08)
        sampled = np.exp(base + rng.normal(0.0, bandwidth, size=len(index)))
        clipped = np.clip(sampled, int(min_qty), int(max_qty))
        rounded = np.rint(clipped / lot).astype(np.int64) * lot
        result[index] = np.clip(rounded, int(min_qty), int(max_qty))
    return result


def occupancy_divisibility_null_histograms(
    orders: pd.DataFrame,
    *,
    seeds: Sequence[int],
    min_qty: int,
    max_qty: int,
    lot_size_by_board: dict[str, int],
    divisors: Sequence[int],
) -> np.ndarray:
    """Run all C1.3 occupancy-null divisibility replicates in one batch."""

    _require_columns(orders, ("board", "side", "qty"), name="orders")
    seed_values = np.asarray(tuple(int(value) for value in seeds), dtype=np.int64)
    divisor_values = np.asarray(tuple(int(value) for value in divisors), dtype=np.int64)
    if (
        not len(seed_values)
        or int(min_qty) <= 0
        or int(max_qty) < int(min_qty)
        or not len(divisor_values)
        or np.any(divisor_values <= 0)
    ):
        raise ValueError("occupancy null seeds, bounds, or divisors are invalid")
    quantities = pd.to_numeric(orders["qty"], errors="coerce").to_numpy(dtype=float)
    if not (np.isfinite(quantities) & (quantities > 0)).all():
        raise ValueError("occupancy strata require positive finite quantities")
    groups: list[tuple[np.ndarray, int, float]] = []
    grouped = orders.groupby(["board", "side"], sort=True, dropna=False).indices
    for key, positions in grouped.items():
        index = np.asarray(positions, dtype=np.int64)
        log_quantities = np.log(quantities[index])
        lot = int(lot_size_by_board.get(str(key[0]), 1))
        if lot <= 0:
            raise ValueError(f"invalid lot size for board {key[0]!r}")
        bandwidth = max(float(np.std(log_quantities, ddof=0)) * 0.25, 0.08)
        groups.append((log_quantities, lot, bandwidth))

    modulus = int(np.lcm.reduce(divisor_values))
    residues = np.arange(modulus, dtype=np.int64)
    divisibility_lookup = np.asarray(
        [residues % int(divisor) == 0 for divisor in divisor_values],
        dtype=np.int64,
    )

    def histogram(seed: int) -> np.ndarray:
        rng = np.random.default_rng(int(seed))
        result = np.zeros(len(divisor_values), dtype=np.int64)
        for log_quantities, lot, bandwidth in groups:
            base = rng.choice(log_quantities, size=len(log_quantities), replace=True)
            sampled = np.exp(
                base + rng.normal(0.0, bandwidth, size=len(log_quantities))
            )
            clipped = np.clip(sampled, int(min_qty), int(max_qty))
            rounded = np.rint(clipped / lot).astype(np.int64) * lot
            rounded = np.clip(rounded, int(min_qty), int(max_qty))
            residue_counts = np.bincount(
                np.remainder(rounded, modulus), minlength=modulus
            )
            result += divisibility_lookup @ residue_counts
        return result

    workers = min(16, max(1, int(get_num_threads())), len(seed_values))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        return np.vstack(list(executor.map(histogram, seed_values)))


def matched_stock_day_sufficient_statistics(
    orders: pd.DataFrame,
    *,
    divisors: Sequence[int],
) -> pd.DataFrame:
    required = ("date", "code", "board", "side", "price", "qty")
    _require_columns(orders, required, name="orders")
    divisor_values = tuple(int(value) for value in divisors)
    if not divisor_values or any(value <= 0 for value in divisor_values):
        raise ValueError("matched-stock-day divisors must be positive")
    rows: list[dict[str, object]] = []
    group_columns = ["date", "code", "board", "side"]
    for keys, group in orders.groupby(group_columns, sort=True, dropna=False):
        qty = pd.to_numeric(group["qty"], errors="coerce")
        price = pd.to_numeric(group["price"], errors="coerce")
        valid_qty = qty[np.isfinite(qty) & qty.gt(0)]
        row: dict[str, object] = dict(zip(group_columns, keys, strict=True))
        row.update(
            {
                "order_count": len(group),
                "price_median": float(price.median()),
                "qty_median": float(valid_qty.median()),
                "qty_entropy": _shannon_entropy(valid_qty),
            }
        )
        for divisor in divisor_values:
            row[f"divisible_{divisor}_mass"] = float(
                (np.rint(valid_qty).astype(np.int64) % divisor == 0).mean()
            )
        rows.append(row)
    return pd.DataFrame(rows)


__all__ = [
    "ACTUAL_SUMMARY_COLUMNS",
    "COVERAGE_COLUMNS",
    "DAILY_PERSISTENCE_COLUMNS",
    "Decision",
    "NULL_SUMMARY_COLUMNS",
    "NullSearchResult",
    "RAW_BIN_COLUMNS",
    "TOP_MODE_COLUMNS",
    "assign_native_bins",
    "canonical_json",
    "categorize_native",
    "classify_grid_cells",
    "divisibility_spectrum",
    "entropy_sufficient_statistics",
    "far_price_last_digit_histogram",
    "grid_cell_histogram",
    "last_digit_distribution",
    "local_best_price_null_histograms",
    "matched_stock_day_sufficient_statistics",
    "occupancy_null_quantities",
    "prepare_local_best_price_null_layout",
    "occupancy_divisibility_null_histograms",
    "permute_qty_price_within_strata",
    "qualify_far_price_orders",
    "qty_price_null_histograms",
    "search_actual_and_null",
    "validate_stratified_count_conservation",
    "validate_machine_frame",
]
