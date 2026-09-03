from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from algobench.new_factor_prescreen import (
    COVERAGE_COLUMNS,
    DAILY_PERSISTENCE_COLUMNS,
    NULL_SUMMARY_COLUMNS,
    RAW_BIN_COLUMNS,
    TOP_MODE_COLUMNS,
    Decision,
    assign_native_bins,
    canonical_json,
    categorize_native,
    classify_grid_cells,
    divisibility_spectrum,
    entropy_sufficient_statistics,
    far_price_last_digit_histogram,
    grid_cell_histogram,
    last_digit_distribution,
    local_best_price_null_histograms,
    matched_stock_day_sufficient_statistics,
    occupancy_divisibility_null_histograms,
    prepare_local_best_price_null_layout,
    occupancy_null_quantities,
    permute_qty_price_within_strata,
    qualify_far_price_orders,
    qty_price_null_histograms,
    search_actual_and_null,
    validate_stratified_count_conservation,
    validate_machine_frame,
)
from algobench.new_factor_prescreen import _factorized_group_order


def test_factorized_group_order_matches_stable_lexicographic_order() -> None:
    first = pd.Series(["b", "a", "b", "a", "b", "a"])
    second = pd.Series([2, 2, 1, 1, 2, 1])
    order, offsets = _factorized_group_order((first, second))
    expected = np.lexsort(
        (
            np.arange(len(first), dtype=np.int64),
            pd.factorize(second, sort=True)[0],
            pd.factorize(first, sort=True)[0],
        )
    )

    np.testing.assert_array_equal(order, expected)
    np.testing.assert_array_equal(offsets, np.array([0, 2, 3, 4, 6]))


@pytest.mark.parametrize(
    "columns",
    [
        RAW_BIN_COLUMNS,
        NULL_SUMMARY_COLUMNS,
        DAILY_PERSISTENCE_COLUMNS,
        TOP_MODE_COLUMNS,
        COVERAGE_COLUMNS,
    ],
)
def test_machine_table_schemas_require_exact_deterministic_column_order(
    columns: tuple[str, ...],
) -> None:
    frame = pd.DataFrame(columns=columns)
    validate_machine_frame(frame, columns)

    with pytest.raises(ValueError, match="column order"):
        validate_machine_frame(frame.loc[:, list(reversed(columns))], columns)


def test_every_finite_observation_enters_exactly_one_native_bin() -> None:
    values = np.array([-1.0, 0.0, 0.5, 1.0, 2.0, np.nan])
    assigned = assign_native_bins(
        values,
        edges=(-np.inf, 0.0, 1.0, np.inf),
        labels=("negative", "zero_to_one", "one_or_more"),
    )

    assert assigned.tolist() == [
        "negative",
        "zero_to_one",
        "zero_to_one",
        "one_or_more",
        "one_or_more",
        None,
    ]
    assert sum(value is not None for value in assigned) == np.isfinite(values).sum()


def test_every_observation_enters_one_native_category() -> None:
    assigned = categorize_native(
        ["buy", "sell", "auction", None],
        categories=("buy", "sell"),
        other="other",
    )
    assert assigned.tolist() == ["buy", "sell", "other", None]


def test_each_null_replicate_repeats_actual_candidate_max_search() -> None:
    result = search_actual_and_null(
        actual=np.array([1.0, 4.0, 2.0]),
        null_replicates=np.array(
            [
                [5.0, 0.0, 1.0],
                [0.0, 3.0, 7.0],
                [2.0, 1.0, 0.0],
            ]
        ),
        coordinates=("50ms", "100ms", "200ms"),
    )

    assert result.actual_coordinate == "100ms"
    assert result.actual_maximum == 4.0
    assert result.null_coordinates == ("50ms", "200ms", "50ms")
    assert result.null_maxima == (5.0, 7.0, 2.0)
    assert result.null_mean_by_coordinate == pytest.approx((7 / 3, 4 / 3, 8 / 3))
    assert len(result.envelope_lower) == len(result.envelope_upper) == 3


def test_decisions_are_diagnostic_only_and_canonical_json_is_deterministic() -> None:
    assert tuple(item.value for item in Decision) == (
        "advance",
        "revise_null",
        "diagnostic_only",
        "stop",
        "not_run",
    )
    left = canonical_json({"b": 1, "a": [2, 3]})
    right = canonical_json({"a": [2, 3], "b": 1})
    assert left == right == '{"a":[2,3],"b":1}'
    assert json.loads(left) == {"a": [2, 3], "b": 1}
    with pytest.raises(ValueError):
        canonical_json({"not_finite": float("nan")})


def test_qty_price_permutation_keeps_share_mass_but_can_change_notional_mass() -> None:
    orders = pd.DataFrame(
        {
            "date": ["2026-04-01", "2026-04-01"],
            "code": ["000001", "000001"],
            "side": ["B", "B"],
            "ord_type": ["L", "L"],
            "qty": [100, 250],
            "price": [10.0, 12.0],
        }
    )
    actual = classify_grid_cells(
        orders,
        share_grids=(100,),
        notional_grids=(1000.0,),
        notional_relative_tolerance=0.0,
    )
    permuted_orders = permute_qty_price_within_strata(orders, seed=3)
    permuted = classify_grid_cells(
        permuted_orders,
        share_grids=(100,),
        notional_grids=(1000.0,),
        notional_relative_tolerance=0.0,
    )

    assert actual["share_grid"].mean() == permuted["share_grid"].mean() == 0.5
    assert actual["notional_grid"].mean() == 0.5
    assert permuted["notional_grid"].mean() == 0.0
    validate_stratified_count_conservation(
        orders,
        permuted_orders,
        strata=("date", "code", "side", "ord_type"),
    )


def test_batched_qty_price_null_histograms_are_deterministic_and_complete() -> None:
    orders = pd.DataFrame(
        {
            "date": ["2026-04-01"] * 6,
            "code": ["000001"] * 3 + ["000002"] * 3,
            "side": ["B", "B", "S", "B", "S", "S"],
            "ord_type": ["L"] * 6,
            "qty": [100, 250, 500, 100, 200, 333],
            "price": [10.0, 12.0, 8.0, 11.0, 5.0, 3.0],
        }
    )
    seeds = (11, 12, 13)

    first = qty_price_null_histograms(
        orders,
        seeds=seeds,
        strata=("date", "code", "side", "ord_type"),
        share_grids=(100, 500),
        notional_grids=(1000.0, 5000.0),
        notional_relative_tolerance=0.005,
    )
    second = qty_price_null_histograms(
        orders,
        seeds=seeds,
        strata=("date", "code", "side", "ord_type"),
        share_grids=(100, 500),
        notional_grids=(1000.0, 5000.0),
        notional_relative_tolerance=0.005,
    )

    np.testing.assert_array_equal(first, second)
    assert first.shape == (len(seeds), 4)
    np.testing.assert_array_equal(first.sum(axis=1), np.full(len(seeds), len(orders)))


def test_four_grid_cells_divisibility_entropy_and_far_price_boundaries() -> None:
    cells = classify_grid_cells(
        pd.DataFrame(
            {
                "qty": [100, 100, 150, 150],
                "price": [10.0, 11.0, 1000.0 / 150.0, 8.0],
            }
        ),
        share_grids=(100,),
        notional_grids=(1000.0,),
        notional_relative_tolerance=1e-12,
    )
    assert cells["grid_cell"].tolist() == [
        "both",
        "share_only",
        "notional_only",
        "neither",
    ]
    np.testing.assert_array_equal(
        grid_cell_histogram(
            pd.DataFrame(
                {
                    "qty": [100, 100, 150, 150],
                    "price": [10.0, 11.0, 1000.0 / 150.0, 8.0],
                }
            ),
            share_grids=(100,),
            notional_grids=(1000.0,),
            notional_relative_tolerance=1e-12,
        ),
        np.array([1, 1, 1, 1]),
    )

    spectrum = divisibility_spectrum([100, 101, 200], divisors=(2, 5, 100))
    assert spectrum.set_index("divisor")["mass"].to_dict() == {
        2: pytest.approx(2 / 3),
        5: pytest.approx(2 / 3),
        100: pytest.approx(2 / 3),
    }

    entropy = entropy_sufficient_statistics(
        pd.DataFrame(
            {
                "date": ["2026-04-01"] * 6,
                "code": ["000001"] * 3 + ["000002"] * 3,
                "qty": [100, 100, 100, 100, 200, 300],
            }
        )
    ).set_index("code")
    assert entropy.loc["000001", "entropy_group"] == "low"
    assert entropy.loc["000002", "entropy_group"] == "high"

    far = qualify_far_price_orders(
        pd.DataFrame(
            {
                "side": ["B", "B", "S", "S", "B"],
                "ord_type": ["L", "L", "L", "L", "M"],
                "price_tick": [97, 98, 103, 102, 90],
                "same_side_best_tick_pre": [100, 100, 100, 100, 100],
                "prestate_observable": [True, True, True, True, True],
            }
        ),
        min_distance_ticks=3,
    )
    assert far.tolist() == [True, False, True, False, False]
    far_orders = pd.DataFrame(
        {
            "side": ["B", "B", "S", "S", "B"],
            "ord_type": ["L", "L", "L", "L", "M"],
            "price_tick": [97, 98, 103, 102, 90],
            "same_side_best_tick_pre": [100, 100, 100, 100, 100],
            "prestate_observable": [True, True, True, True, True],
        }
    )
    np.testing.assert_array_equal(
        far_price_last_digit_histogram(far_orders, min_distance_ticks=3),
        np.array([0, 0, 0, 1, 0, 0, 0, 1, 0, 0]),
    )
    encoded_far_orders = far_orders.assign(
        _side_code=np.array([1, 1, -1, -1, 1], dtype=np.int8),
        _ord_type_code=np.array([0, 0, 0, 0, 1], dtype=np.int8),
    )
    np.testing.assert_array_equal(
        far_price_last_digit_histogram(
            encoded_far_orders,
            min_distance_ticks=3,
            normalized_strings=True,
        ),
        np.array([0, 0, 0, 1, 0, 0, 0, 1, 0, 0]),
    )
    assert last_digit_distribution([97, 103, 120])["count"].sum() == 3


def _best_price_orders() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": ["2026-04-01"] * 4,
            "code": ["000001"] * 4,
            "side": ["B", "B", "S", "S"],
            "ord_type": ["L"] * 4,
            "ts": pd.to_datetime(
                [
                    "2026-04-01 09:30:00.000",
                    "2026-04-01 09:30:00.100",
                    "2026-04-01 09:30:00.200",
                    "2026-04-01 09:30:00.300",
                ]
            ),
            "price_tick": [95, 96, 105, 106],
            "same_side_best_tick_pre": [100, 101, 100, 101],
            "prestate_observable": [True] * 4,
        }
    )


def test_batched_local_best_price_histograms_are_deterministic() -> None:
    orders = _best_price_orders()
    seeds = (7, 8, 9)

    first = local_best_price_null_histograms(
        orders, seeds=seeds, block_ms=1000, min_distance_ticks=3
    )
    second = local_best_price_null_histograms(
        orders, seeds=seeds, block_ms=1000, min_distance_ticks=3
    )

    np.testing.assert_array_equal(first, second)
    assert first.shape == (len(seeds), 10)
    assert np.all(first.sum(axis=1) <= len(orders))


def test_prepared_local_best_price_layout_matches_default_path() -> None:
    orders = _best_price_orders()
    seeds = (11, 12, 13)
    expected = local_best_price_null_histograms(
        orders, seeds=seeds, block_ms=1000, min_distance_ticks=3
    )
    order, offsets = prepare_local_best_price_null_layout(orders, block_ms=1000)
    prepared = orders.iloc[order].reset_index(drop=True)
    observed = local_best_price_null_histograms(
        prepared,
        seeds=seeds,
        block_ms=1000,
        min_distance_ticks=3,
        group_offsets=offsets,
    )
    np.testing.assert_array_equal(observed, expected)


def test_occupancy_and_matched_stock_day_statistics_are_deterministic() -> None:
    orders = pd.DataFrame(
        {
            "date": ["2026-04-01"] * 6,
            "code": ["000001"] * 3 + ["000002"] * 3,
            "board": ["main"] * 6,
            "side": ["B", "B", "S", "B", "S", "S"],
            "price": [10.0, 10.1, 10.2, 20.0, 20.1, 20.2],
            "qty": [100, 200, 300, 100, 500, 900],
        }
    )
    first = occupancy_null_quantities(
        orders,
        seed=7,
        min_qty=100,
        max_qty=1000,
        lot_size_by_board={"main": 100},
    )
    second = occupancy_null_quantities(
        orders,
        seed=7,
        min_qty=100,
        max_qty=1000,
        lot_size_by_board={"main": 100},
    )
    assert first.tolist() == second.tolist()
    assert len(first) == len(orders)
    assert all(100 <= value <= 1000 and value % 100 == 0 for value in first)

    matched = matched_stock_day_sufficient_statistics(
        orders,
        divisors=(100, 500),
    )
    assert sorted(matched["order_count"].tolist()) == [1, 1, 2, 2]
    assert set(
        [
            "date",
            "code",
            "board",
            "side",
            "order_count",
            "price_median",
            "qty_median",
            "qty_entropy",
            "divisible_100_mass",
            "divisible_500_mass",
        ]
    ).issubset(matched.columns)


def test_batched_occupancy_divisibility_histograms_are_deterministic() -> None:
    orders = pd.DataFrame(
        {
            "board": ["main", "main", "main", "chi_next", "chi_next"],
            "side": ["B", "B", "S", "B", "S"],
            "qty": [100, 200, 300, 500, 900],
        }
    )
    seeds = (21, 22, 23)
    kwargs = {
        "seeds": seeds,
        "min_qty": 100,
        "max_qty": 1000,
        "lot_size_by_board": {"main": 100, "chi_next": 100},
        "divisors": (2, 5, 100, 500),
    }

    first = occupancy_divisibility_null_histograms(orders, **kwargs)
    second = occupancy_divisibility_null_histograms(orders, **kwargs)

    np.testing.assert_array_equal(first, second)
    assert first.shape == (len(seeds), 4)
    assert np.all(first[:, :3] == len(orders))


def test_batched_occupancy_histograms_match_seeded_vectorized_null() -> None:
    orders = pd.DataFrame(
        {
            "board": ["main", "main", "main", "chi_next", "chi_next"],
            "side": ["B", "B", "S", "B", "S"],
            "qty": [100, 200, 300, 500, 900],
        }
    )
    seeds = (21, 22, 23)
    divisors = (2, 5, 100, 500)
    kwargs = {
        "min_qty": 100,
        "max_qty": 1000,
        "lot_size_by_board": {"main": 100, "chi_next": 100},
    }
    expected = np.vstack(
        [
            divisibility_spectrum(
                occupancy_null_quantities(orders, seed=seed, **kwargs),
                divisors=divisors,
            )["count"].to_numpy(dtype=np.int64)
            for seed in seeds
        ]
    )

    observed = occupancy_divisibility_null_histograms(
        orders,
        seeds=seeds,
        divisors=divisors,
        **kwargs,
    )

    np.testing.assert_array_equal(observed, expected)
