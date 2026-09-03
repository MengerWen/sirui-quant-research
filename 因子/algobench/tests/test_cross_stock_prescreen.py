from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algobench.cross_stock_prescreen import (
    build_cross_stock_daily_gate,
    circular_shift_pair_null_histograms,
    circular_shift_stocks,
    cross_stock_same_qty_pairs,
    permute_sequence_labels,
    prepare_pair_layout,
    prepare_sequence_layout,
    seq_neighbor_count_arrays,
    seq_neighbor_counts,
    sequence_neighbor_histograms,
    sequence_neighbor_null_histograms,
)
from algobench.prescreen_cuda import (
    _circular_within_stock_pair_histograms,
    circular_shift_pair_null_histograms_cuda,
    local_best_price_null_histograms_cuda,
    local_repair_null_histograms_cuda,
    occupancy_divisibility_null_histograms_cuda,
    prepare_cuda_pair_layout,
)


DAY = "2026-04-01"


def _orders() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": [DAY] * 8,
            "channel_no": [1, 1, 1, 1, 2, 2, 2, 2],
            "seq": [10, 10, 11, 12, 10, 11, 12, 13],
            "code": [
                "000001",
                "000002",
                "000001",
                "000003",
                "000004",
                "000004",
                "000005",
                "000006",
            ],
            "ts": pd.to_datetime(
                [
                    f"{DAY} 09:30:00.000",
                    f"{DAY} 09:30:00.005",
                    f"{DAY} 09:30:00.009",
                    f"{DAY} 09:30:00.018",
                    f"{DAY} 09:30:00.001",
                    f"{DAY} 09:30:00.006",
                    f"{DAY} 09:30:00.011",
                    f"{DAY} 09:30:00.019",
                ]
            ),
            "qty": [100, 100, 200, 333, 100, 100, 100, 333],
        }
    )


def test_cuda_circular_shift_histograms_match_cpu_exactly() -> None:
    torch = pytest.importorskip("torch")
    if not torch.cuda.is_available():
        pytest.skip("CUDA is unavailable")
    orders = _orders()
    cpu_layout = prepare_pair_layout(
        orders,
        window_start=f"{DAY} 09:30:00",
        window_end=f"{DAY} 09:35:00",
    )
    cuda_layout = prepare_cuda_pair_layout(
        orders,
        window_start=f"{DAY} 09:30:00",
        window_end=f"{DAY} 09:35:00",
    )
    seeds = (17, 18, 19)
    expected = circular_shift_pair_null_histograms(
        orders,
        seeds=seeds,
        window_start=f"{DAY} 09:30:00",
        window_end=f"{DAY} 09:35:00",
        tolerances_ms=(10, 20),
        popular_quantities=(100, 200),
        layout=cpu_layout,
    )

    actual = circular_shift_pair_null_histograms_cuda(
        cuda_layout,
        seeds=seeds,
        tolerances_ms=(10, 20),
        popular_quantities=(100, 200),
        batch_size=2,
    )

    np.testing.assert_array_equal(actual, expected)


def test_circular_within_stock_histograms_match_pair_enumeration() -> None:
    orders = pd.DataFrame(
        {
            "code": ["A", "A", "A", "A", "A", "B", "B"],
            "ts": pd.to_datetime(
                [
                    f"{DAY} 09:30:00.000",
                    f"{DAY} 09:30:00.000",
                    f"{DAY} 09:30:00.005",
                    f"{DAY} 09:30:00.097",
                    f"{DAY} 09:30:00.020",
                    f"{DAY} 09:30:00.002",
                    f"{DAY} 09:30:00.012",
                ]
            ),
            "qty": [100, 100, 100, 100, 333, 100, 100],
        }
    )
    layout = prepare_cuda_pair_layout(
        orders,
        window_start=f"{DAY} 09:30:00.000",
        window_end=f"{DAY} 09:30:00.100",
    )
    offsets = np.array([[0, 0], [3_000, 91_000], [99_000, 7_000]])
    tolerances_ms = (5, 10)
    popular_quantities = (100,)
    expected = np.zeros((len(offsets), 6), dtype=np.int64)
    shifted = (
        layout.elapsed_us[None, :]
        + offsets[:, layout.stock_ids]
    ) % layout.duration_us
    for replicate in range(len(offsets)):
        for right in range(len(orders)):
            for left in range(right):
                if (
                    layout.stock_ids[left] != layout.stock_ids[right]
                    or layout.quantity_ids[left] != layout.quantity_ids[right]
                ):
                    continue
                quantity = int(layout.quantity_values[layout.quantity_ids[right]])
                bucket = 0 if quantity == 100 else (1 if quantity % 100 == 0 else 2)
                distance = abs(int(shifted[replicate, right] - shifted[replicate, left]))
                for tolerance_position, tolerance_ms in enumerate(tolerances_ms):
                    if distance <= tolerance_ms * 1_000:
                        expected[replicate, tolerance_position * 3 + bucket] += 1

    actual = _circular_within_stock_pair_histograms(
        layout,
        offsets=offsets,
        tolerances_ms=tolerances_ms,
        popular_quantities=popular_quantities,
    )

    np.testing.assert_array_equal(actual, expected)


def test_cuda_grouped_permutation_histograms_are_deterministic() -> None:
    torch = pytest.importorskip("torch")
    if not torch.cuda.is_available():
        pytest.skip("CUDA is unavailable")
    orders = _orders().assign(
        side=["B", "S"] * 4,
        ord_type="L",
        price_tick=[90, 111, 92, 113, 94, 115, 96, 117],
        same_side_best_tick_pre=[100, 101, 102, 103, 104, 105, 106, 107],
        prestate_observable=True,
    )
    arguments = {
        "seeds": (23, 24, 25),
        "block_ms": 100,
        "min_distance_ticks": 3,
        "batch_size": 2,
    }
    first = local_best_price_null_histograms_cuda(orders, **arguments)
    second = local_best_price_null_histograms_cuda(orders, **arguments)
    np.testing.assert_array_equal(first, second)
    assert first.shape == (3, 10)
    assert np.all(first.sum(axis=1) <= len(orders))

    geometry = pd.DataFrame(
        {
            "date": [DAY] * 4,
            "code": ["000001", "000001", "000002", "000002"],
            "side": ["B", "B", "S", "S"],
            "submit_ts": pd.to_datetime(
                [f"{DAY} 09:30:00.{value:03d}" for value in range(4)]
            ),
            "submit_qty": [50, 100, 150, 200],
            "opponent_best_qty_pre": [100.0, 200.0, 100.0, 200.0],
        }
    )
    repaired = local_repair_null_histograms_cuda(
        geometry, seeds=(23, 24, 25), block_seconds=30, batch_size=2
    )
    assert repaired.shape == (3, 10)
    assert repaired.sum(axis=1).tolist() == [4, 4, 4]

    occupancy_orders = orders.assign(board="main")
    occupancy = occupancy_divisibility_null_histograms_cuda(
        occupancy_orders,
        seeds=(23, 24, 25),
        min_qty=100,
        max_qty=1_000,
        lot_size_by_board={"main": 100},
        divisors=(1, 2, 5),
        batch_size=2,
    )
    assert occupancy.shape == (3, 3)
    np.testing.assert_array_equal(
        occupancy,
        np.full((3, 3), len(orders), dtype=np.int64),
    )


def test_sequence_neighbors_never_cross_channels_or_count_same_stock() -> None:
    result = seq_neighbor_counts(_orders(), k=2)

    first = result.iloc[0]
    assert first["neighbor_count"] == 1
    assert set(first["neighbor_codes"]) == {"000002"}
    repeated_stock = result.iloc[2]
    assert "000001" not in set(repeated_stock["neighbor_codes"])
    assert "000004" not in set(first["neighbor_codes"])


def test_sequence_neighbor_count_only_path_matches_full_result() -> None:
    full = seq_neighbor_counts(_orders(), k=2)
    count_only = seq_neighbor_counts(_orders(), k=2, include_neighbor_codes=False)

    assert "neighbor_codes" not in count_only
    assert count_only["neighbor_count"].tolist() == full["neighbor_count"].tolist()


def test_multiple_sequence_neighbor_widths_match_independent_calls() -> None:
    observed = seq_neighbor_count_arrays(_orders(), ks=(1, 2, 1))
    prepared = prepare_sequence_layout(_orders())
    reused = seq_neighbor_count_arrays(_orders(), ks=(1, 2, 1), layout=prepared)

    assert tuple(observed) == (1, 2)
    for width in observed:
        np.testing.assert_array_equal(reused[width], observed[width])
        expected = seq_neighbor_counts(
            _orders(), k=width, include_neighbor_codes=False
        )["neighbor_count"].to_numpy()
        np.testing.assert_array_equal(observed[width], expected)
    histograms = sequence_neighbor_histograms(
        _orders(), ks=(1, 2), layout=prepared
    )
    for position, width in enumerate((1, 2)):
        buckets = np.where(
            observed[width] <= 5,
            observed[width],
            np.where(observed[width] <= 10, 6, 7),
        )
        np.testing.assert_array_equal(
            histograms[position], np.bincount(buckets, minlength=8)
        )


def test_sequence_layout_matches_stable_lexicographic_order() -> None:
    orders = _orders().iloc[[7, 2, 5, 0, 6, 3, 1, 4]].reset_index(drop=True)
    layout = prepare_sequence_layout(orders)
    expected = np.lexsort(
        (
            np.arange(len(orders), dtype=np.int64),
            orders["seq"].to_numpy(dtype=np.int64),
            pd.factorize(orders["channel_no"], sort=True)[0],
            pd.factorize(orders["date"], sort=True)[0],
        )
    )

    np.testing.assert_array_equal(layout.source_positions, expected)


def test_sequence_neighbor_counts_match_direct_distinct_window_scan() -> None:
    rng = np.random.default_rng(20260903)
    size = 300
    orders = pd.DataFrame(
        {
            "date": [DAY] * size,
            "channel_no": rng.integers(1, 5, size=size),
            "seq": rng.integers(1, 500, size=size),
            "code": [f"{value:06d}" for value in rng.integers(1, 18, size=size)],
            "ts": pd.Timestamp(f"{DAY} 09:30:00")
            + pd.to_timedelta(rng.integers(0, 100_000, size=size), unit="us"),
            "qty": rng.integers(1, 2_000, size=size),
        }
    )

    observed = seq_neighbor_count_arrays(orders, ks=(1, 5, 20))
    ordered = orders.assign(_source_position=np.arange(size)).sort_values(
        ["date", "channel_no", "seq", "_source_position"], kind="mergesort"
    )
    expected = {width: np.zeros(size, dtype=np.int64) for width in observed}
    for _, channel in ordered.groupby(["date", "channel_no"], sort=False):
        codes = channel["code"].to_numpy()
        source_positions = channel["_source_position"].to_numpy()
        for position, source_position in enumerate(source_positions):
            for width in expected:
                left = max(0, position - width)
                right = min(len(channel), position + width + 1)
                expected[width][source_position] = len(
                    set(codes[left:right]).difference({codes[position]})
                )

    for width in expected:
        np.testing.assert_array_equal(observed[width], expected[width])


def test_batched_sequence_null_histograms_are_deterministic_and_conservative() -> None:
    seeds = (101, 102, 103)
    for method in ("full_window", "local_time_block"):
        prepared = prepare_sequence_layout(_orders())
        first = sequence_neighbor_null_histograms(
            _orders(),
            seeds=seeds,
            method=method,
            block_ms=10,
            ks=(1, 2),
            layout=prepared,
        )
        second = sequence_neighbor_null_histograms(
            _orders(), seeds=seeds, method=method, block_ms=10, ks=(1, 2)
        )

        np.testing.assert_array_equal(first, second)
        assert first.shape == (len(seeds), 16)
        np.testing.assert_array_equal(
            first.reshape(len(seeds), 2, 8).sum(axis=2),
            np.full((len(seeds), 2), len(_orders())),
        )


def test_full_window_and_local_block_permutations_preserve_frozen_strata() -> None:
    orders = _orders()
    full = permute_sequence_labels(orders, seed=11, method="full_window")
    local = permute_sequence_labels(
        orders,
        seed=11,
        method="local_time_block",
        block_ms=10,
    )

    for transformed in (full, local):
        assert transformed.groupby(["date", "channel_no"]).size().to_dict() == (
            orders.groupby(["date", "channel_no"]).size().to_dict()
        )
        assert sorted(zip(transformed["code"], transformed["qty"])) == sorted(
            zip(orders["code"], orders["qty"])
        )
    original_blocks = (
        (orders["ts"] - orders["ts"].dt.normalize()).dt.total_seconds() * 1000 // 10
    )
    local_blocks = (
        (local["ts"] - local["ts"].dt.normalize()).dt.total_seconds() * 1000 // 10
    )
    assert original_blocks.tolist() == local_blocks.tolist()


def test_independent_stock_circular_shift_keeps_labels_and_window_membership() -> None:
    orders = _orders()
    shifted = circular_shift_stocks(
        orders,
        seed=4,
        window_start=f"{DAY} 09:30:00",
        window_end=f"{DAY} 09:35:00",
    )

    assert shifted[["code", "qty"]].equals(orders[["code", "qty"]])
    assert shifted["ts"].ge(pd.Timestamp(f"{DAY} 09:30:00")).all()
    assert shifted["ts"].lt(pd.Timestamp(f"{DAY} 09:35:00")).all()
    assert any(
        not group["ts"].equals(orders.loc[group.index, "ts"])
        for _, group in shifted.groupby("code")
    )


def test_batched_shift_pair_histograms_match_individual_shift_tables() -> None:
    seeds = (4, 9, 17)
    prepared = prepare_pair_layout(
        _orders(),
        window_start=f"{DAY} 09:30:00",
        window_end=f"{DAY} 09:35:00",
    )
    observed = circular_shift_pair_null_histograms(
        _orders(),
        seeds=seeds,
        window_start=f"{DAY} 09:30:00",
        window_end=f"{DAY} 09:35:00",
        tolerances_ms=(10, 20),
        popular_quantities=(100, 200, 500, 1000),
        layout=prepared,
    )

    expected_rows = []
    coordinates = ("100", "200", "500", "1000", "other_round", "non_round")
    for seed in seeds:
        shifted = circular_shift_stocks(
            _orders(),
            seed=seed,
            window_start=f"{DAY} 09:30:00",
            window_end=f"{DAY} 09:35:00",
        )
        table = cross_stock_same_qty_pairs(
            shifted,
            tolerances_ms=(10, 20),
            popular_quantities=(100, 200, 500, 1000),
        )
        row = []
        for tolerance in (10, 20):
            selected = table.loc[
                table["tolerance_ms"].eq(tolerance)
                & table["quantity_bucket"].ne("top_quantity")
            ].set_index("quantity_bucket")["pair_count"]
            row.extend(int(selected.get(coordinate, 0)) for coordinate in coordinates)
        expected_rows.append(row)
    np.testing.assert_array_equal(observed, np.asarray(expected_rows))


def test_same_quantity_pairs_separate_popular_round_quantities() -> None:
    orders = _orders()
    prepared = prepare_pair_layout(
        orders,
        window_start=f"{DAY} 09:30:00",
        window_end=f"{DAY} 09:35:00",
    )
    pairs = cross_stock_same_qty_pairs(
        orders,
        tolerances_ms=(10, 20),
        popular_quantities=(100, 200, 500, 1000),
        layout=prepared,
    )
    baseline = cross_stock_same_qty_pairs(
        orders,
        tolerances_ms=(10, 20),
        popular_quantities=(100, 200, 500, 1000),
    )
    pd.testing.assert_frame_equal(pairs, baseline)
    ten = pairs[pairs["tolerance_ms"].eq(10)].set_index("quantity_bucket")
    assert ten.loc["100", "pair_count"] > 0
    assert ten.loc["non_round", "pair_count"] == 1
    assert ten.loc["other_round", "pair_count"] == 0
    assert "333" in set(
        pairs.loc[pairs["quantity_bucket"].eq("top_quantity"), "quantity"].astype(str)
    )


def test_same_quantity_pair_kernel_matches_direct_pair_enumeration() -> None:
    rng = np.random.default_rng(20260902)
    size = 250
    orders = pd.DataFrame(
        {
            "date": [DAY] * size,
            "channel_no": rng.integers(1, 4, size=size),
            "seq": np.arange(size),
            "code": [f"{value:06d}" for value in rng.integers(1, 9, size=size)],
            "ts": pd.Timestamp(f"{DAY} 09:30:00")
            + pd.to_timedelta(rng.integers(0, 100_000, size=size), unit="us"),
            "qty": rng.choice([100, 200, 300, 333, 501], size=size),
        }
    )
    observed = cross_stock_same_qty_pairs(
        orders,
        tolerances_ms=(10, 20),
        popular_quantities=(100, 200),
    )

    for tolerance in (10, 20):
        direct: dict[int, int] = {}
        for left in range(size):
            for right in range(left + 1, size):
                if orders.iloc[left]["qty"] != orders.iloc[right]["qty"]:
                    continue
                if orders.iloc[left]["code"] == orders.iloc[right]["code"]:
                    continue
                delta_ms = abs(
                    (orders.iloc[left]["ts"] - orders.iloc[right]["ts"]).total_seconds()
                    * 1000
                )
                if delta_ms <= tolerance:
                    quantity = int(orders.iloc[left]["qty"])
                    direct[quantity] = direct.get(quantity, 0) + 1
        selected = observed.loc[observed["tolerance_ms"].eq(tolerance)]
        by_quantity = {
            int(row.quantity): int(row.pair_count)
            for row in selected.itertuples(index=False)
            if row.quantity_bucket == "top_quantity"
        }
        for quantity in (300, 333, 501):
            assert by_quantity.get(quantity, 0) == direct.get(quantity, 0)
        assert int(
            selected.loc[selected["quantity_bucket"].eq("100"), "pair_count"].iloc[0]
        ) == direct.get(100, 0)
        assert int(
            selected.loc[selected["quantity_bucket"].eq("200"), "pair_count"].iloc[0]
        ) == direct.get(200, 0)


def test_daily_gate_outputs_actual_null_coverage_and_top_quantities() -> None:
    result = build_cross_stock_daily_gate(
        _orders(),
        seed=13,
        replicates=5,
        neighbor_ks=(1, 2),
        tolerances_ms=(10, 20),
        popular_quantities=(100, 200, 500, 1000),
    )

    assert set(result) == {"actual", "null", "coverage", "top_quantities"}
    assert set(result["null"]["null_id"]) == {
        "channel_day_window_permutation",
        "local_time_block_permutation",
        "independent_stock_circular_shift",
    }
    assert result["coverage"]["eligible_orders"].iloc[0] == len(_orders())
    assert result["coverage"]["stock_count"].iloc[0] == _orders()["code"].nunique()
    assert result["top_quantities"].iloc[0]["qty"] == 100
    assert np.isfinite(result["null"]["null_mean"]).all()
