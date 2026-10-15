from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal
import pytest

import algobench.formal_pairing as pairing
from algobench.formal_candidate_gates import CandidateGateConfig
from algobench.formal_artifact_commit import (
    begin_artifact_generation,
    resolve_artifact_components,
)
from algobench.formal_pairing import build_pair_candidates

from _formal_pairing_reference import (
    REFERENCE_COLUMNS,
    reference_build_pair_candidates as _frozen_reference_build_pair_candidates,
)


DAY = "2024-01-02"
RAW_UNITS_PER_TICK = 100


def reference_build_pair_candidates(*args, **kwargs):
    """Use frozen candidate identities with source-precision clock distances."""
    frame = _frozen_reference_build_pair_candidates(*args, **kwargs)
    frame["abs_delta_t_seconds"] = (
        pd.to_datetime(frame["replacement_submit_ts"])
        - pd.to_datetime(frame["cancel_ts"])
    ).dt.total_seconds().abs()
    return frame


def _ts(offset_ms: int) -> pd.Timestamp:
    return pd.Timestamp(DAY) + pd.Timedelta(hours=9, minutes=30, milliseconds=offset_ms)


def _order(
    order_id: int,
    submit_seq: int,
    submit_ms: int,
    *,
    side: str = "B",
    qty: float = 100.0,
    price: float = 100.0,
    trades: list[dict[str, object]] | None = None,
    cancels: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "date": DAY,
        "code": "000001",
        "channel_no": 2014,
        "order_id": order_id,
        "submit_seq": submit_seq,
        "submit_ts": _ts(submit_ms),
        "side": side,
        "ord_type": "L",
        "submit_price_tick": price * RAW_UNITS_PER_TICK,
        "submit_qty": qty,
        "pre_best_bid_tick": 98 * RAW_UNITS_PER_TICK,
        "pre_best_ask_tick": 102 * RAW_UNITS_PER_TICK,
        "effective_price_tick_pre": price * RAW_UNITS_PER_TICK,
        "trade_events": trades or [],
        "cancel_events": cancels or [],
    }


def _cancel(seq: int, time_ms: int, before: float, after: float) -> dict[str, object]:
    return {
        "seq": seq,
        "ts": _ts(time_ms),
        "qty": before - after,
        "remaining_before": before,
        "remaining_after": after,
    }


def _prestate(cancel_seq: int, order_id: int, spread: float = 2.0) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "seq": cancel_seq,
                "event_leg": "cancel",
                "action_order_id": order_id,
                "spread_ticks_pre": spread * RAW_UNITS_PER_TICK,
            }
        ]
    )


def test_frozen_reference_matches_bbb9125_random_small_inputs():
    rng = np.random.default_rng(20260720)
    for _ in range(50):
        cancel_seq = 100
        cancel_ms = 10_000
        orders = [
            _order(
                1,
                10,
                1_000,
                qty=100.0,
                price=100.0,
                cancels=[_cancel(cancel_seq, cancel_ms, 100.0, 0.0)],
            )
        ]
        count = int(rng.integers(1, 9))
        for index in range(count):
            submit_seq = int(rng.integers(11, 150))
            submit_ms = int(rng.integers(1_001, 20_000))
            orders.append(
                _order(
                    index + 2,
                    submit_seq,
                    submit_ms,
                    side=str(rng.choice(["B", "S", "X"])),
                    qty=float(rng.choice([0, 25, 100, 200])),
                    price=float(rng.choice([0, 99, 100, 101])),
                )
            )
        lifecycle = pd.DataFrame(orders)
        expected = reference_build_pair_candidates(
            lifecycle,
            _prestate(cancel_seq, 1),
            max_wall_seconds=10.0,
            max_event_count=50,
        )
        actual = build_pair_candidates(
            lifecycle,
            _prestate(cancel_seq, 1),
            max_wall_seconds=10.0,
            max_event_count=50,
        )
        assert_frame_equal(
            actual[list(pairing.PAIR_CANDIDATE_BASE_COLUMNS_V2)],
            expected[list(pairing.PAIR_CANDIDATE_BASE_COLUMNS_V2)],
            check_like=False,
            check_exact=True,
        )
        assert_frame_equal(
            actual[list(pairing.PAIR_CANDIDATE_DERIVED_COLUMNS)],
            expected[list(pairing.PAIR_CANDIDATE_DERIVED_COLUMNS)],
            check_like=False,
            check_exact=True,
        )
        assert actual["schema_version"].unique().tolist() in (
            [],
            [pairing.PAIR_CANDIDATE_SCHEMA_VERSION],
        )
        assert actual["date"].tolist() == expected["date"].tolist()
        assert actual["code"].tolist() == expected["code"].tolist()


def test_frozen_reference_preserves_closed_wall_and_event_boundaries():
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, 1_000, cancels=[_cancel(100, 10_000, 100, 0)]),
            _order(2, 103, 11_000),
            _order(3, 104, 11_001),
        ]
    )
    result = reference_build_pair_candidates(
        lifecycle,
        _prestate(100, 1),
        max_wall_seconds=1.0,
        max_event_count=2,
    )
    assert result["replacement_order_id"].tolist() == [2]
    assert tuple(result.columns) == REFERENCE_COLUMNS


def test_prepare_order_columns_is_stable_and_uses_fixed_numpy_dtypes():
    lifecycle = pd.DataFrame(
        [
            _order(3, 20, 2_000),
            _order(1, 10, 1_000),
            _order(2, 20, 1_500, side="S"),
        ]
    )

    orders = pairing._prepare_order_columns(lifecycle)

    assert orders.order_id.tolist() == [1, 3, 2]
    assert orders.order_id.dtype == np.dtype("int64")
    assert orders.submit_seq.dtype == np.dtype("int64")
    assert orders.submit_ts_ns.dtype == np.dtype("int64")
    assert orders.side_code.dtype == np.dtype("int8")
    assert orders.side_code.tolist() == [1, 1, -1]
    assert orders.canonical_position.tolist() == [0, 1, 2]


def test_prepare_order_columns_rejects_duplicate_identity():
    lifecycle = pd.DataFrame([_order(1, 10, 1_000), _order(1, 20, 2_000)])

    with pytest.raises(ValueError, match="unique order_id"):
        pairing._prepare_order_columns(lifecycle)


def test_flatten_cancel_columns_keeps_event_order_and_drops_invalid_cancels():
    lifecycle = pd.DataFrame(
        [
            _order(
                1,
                10,
                1_000,
                cancels=[
                    _cancel(100, 10_000, 100, 50),
                    _cancel(101, 10_100, 50, 50),
                    _cancel(102, 10_200, 50, 0),
                ],
            ),
            _order(2, 20, 2_000, side="X", cancels=[_cancel(103, 10_300, 10, 0)]),
        ]
    )
    orders = pairing._prepare_order_columns(lifecycle)

    cancels = pairing._flatten_cancel_columns(orders)

    assert cancels.cancel_old_position.tolist() == [0, 0]
    assert cancels.cancel_original_ordinal.tolist() == [0, 2]
    assert cancels.cancel_seq.tolist() == [100, 102]
    assert cancels.cancel_event_qty.tolist() == [50.0, 50.0]


def test_child_event_csr_preserves_sorted_overlap_semantics():
    lifecycle = pd.DataFrame(
        [
            _order(
                1,
                10,
                1_000,
                qty=100,
                trades=[
                    {"seq": 30, "ts": _ts(3_000), "qty": 25},
                    {"seq": 20, "ts": _ts(2_000), "qty": 10},
                ],
                cancels=[_cancel(20, 2_000, 90, 80)],
            )
        ]
    )
    orders = pairing._prepare_order_columns(lifecycle)
    csr = pairing._build_child_event_csr(orders)

    live, traded = pairing._overlap_from_csr(
        orders,
        csr,
        replacement_positions=np.array([0, 0, 0], dtype=np.int64),
        cancel_seq=np.array([19, 20, 30], dtype=np.int64),
    )

    assert live.tolist() == [True, True, True]
    assert traded.tolist() == [False, True, True]
    assert csr.child_seq.tolist() == [20, 20, 30]


def test_child_event_lookup_vectorizes_many_unique_replacements():
    replacement_count = 20_000
    keys = np.empty(
        replacement_count * 2,
        dtype=pairing._CHILD_EVENT_KEY_DTYPE,
    )
    keys["replacement_position"] = np.repeat(
        np.arange(replacement_count, dtype=np.int64),
        2,
    )
    keys["child_seq"] = np.tile(np.array([10, 20], dtype=np.int64), replacement_count)
    lookup = pairing._ChildEventLookup(
        keys=keys,
        cumulative_consumed=np.tile(
            np.array([5.0, 9.0], dtype=np.float64),
            replacement_count,
        ),
        cumulative_trade_count=np.tile(
            np.array([0, 1], dtype=np.int64),
            replacement_count,
        ),
    )
    replacements = np.arange(replacement_count, dtype=np.int64)

    consumed, traded = lookup.predecessor(
        replacements,
        np.full(replacement_count, 20, dtype=np.int64),
    )
    before, no_trade = lookup.predecessor(
        replacements,
        np.full(replacement_count, 9, dtype=np.int64),
    )

    assert consumed.tolist() == [9.0] * replacement_count
    assert traded.tolist() == [1] * replacement_count
    assert np.count_nonzero(before) == 0
    assert np.count_nonzero(no_trade) == 0


def test_structured_segment_and_spread_lookup_rejects_conflicts():
    conflicting = pd.DataFrame(
        [
            {"seq": 10, "segment_id": "A"},
            {"seq": 10, "segment_id": "B"},
        ]
    )
    with pytest.raises(ValueError, match="conflicting trading segment"):
        pairing._encode_segments(conflicting)

    duplicate_spread = pd.DataFrame(
        [
            {
                "seq": 100,
                "event_leg": "cancel",
                "action_order_id": 1,
                "spread_ticks_pre": 2,
            },
            {
                "seq": 100,
                "event_leg": "cancel",
                "action_order_id": 1,
                "spread_ticks_pre": 3,
            },
        ]
    )
    with pytest.raises(ValueError, match="duplicate cancellation pre-state"):
        pairing._prepare_spread_lookup(duplicate_spread)


def test_searchsorted_windows_intersect_non_monotonic_time_and_event_ranges():
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, 1_000, cancels=[_cancel(100, 10_000, 100, 0)]),
            _order(2, 98, 10_500),
            _order(3, 99, 20_000),
            _order(4, 101, 9_500),
            _order(5, 104, 10_100),
            _order(6, 102, 11_001),
        ]
    )
    orders = pairing._prepare_order_columns(lifecycle)
    cancels = pairing._flatten_cancel_columns(orders)

    windows = list(
        pairing._iter_candidate_pair_windows(
            orders,
            cancels,
            wall_limit_ns=1_000_000_000,
            event_limit=2,
            batch_config=pairing.PairCandidateBatchConfig(
                cancel_batch_size=2,
                max_pairs_per_batch=2,
                parquet_row_group_rows=2,
            ),
        )
    )

    pairs = [
        (int(cancel), int(replacement))
        for cancel_positions, replacement_positions in windows
        for cancel, replacement in zip(cancel_positions, replacement_positions)
    ]
    assert pairs == [(0, 1), (0, 3)]
    assert all(len(cancel) <= 2 for cancel, _ in windows)


def test_time_only_searchsorted_window_ignores_event_distance_when_cap_is_none():
    lifecycle = pd.DataFrame(
        [
            _order(
                1,
                10,
                1_000,
                cancels=[_cancel(1_000_000, 10_000, 100, 0)],
            ),
            _order(2, 2_000_000, 13_000),
            _order(3, 2_000_001, 13_001),
        ]
    )
    orders = pairing._prepare_order_columns(lifecycle)
    cancels = pairing._flatten_cancel_columns(orders)

    windows = list(
        pairing._iter_candidate_pair_windows(
            orders,
            cancels,
            wall_limit_ns=3_000_000_000,
            event_limit=None,
            batch_config=pairing.PairCandidateBatchConfig(),
        )
    )

    replacements = np.concatenate(
        [replacement for _, replacement in windows]
    )
    assert replacements.tolist() == [1]


def test_time_only_searchsorted_window_keeps_exact_311_second_edges():
    cancel = _cancel(1_000_000, 10_000, 100, 0)
    cancel["ts"] = pd.Timestamp(f"{DAY} 09:30:10.000000000")
    rows = [
        _order(1, 10, 1_000, cancels=[cancel]),
        _order(2, 2_000_000, 0),
        _order(3, 2_000_001, 0),
        _order(4, 2_000_002, 0),
        _order(5, 500_000, 0),
        _order(6, 499_999, 0),
    ]
    for row, timestamp in zip(
        rows[1:],
        (
            "09:30:13.109999999",
            "09:30:13.110000000",
            "09:30:13.110000001",
            "09:30:06.890000000",
            "09:30:06.889999999",
        ),
        strict=True,
    ):
        row["submit_ts"] = pd.Timestamp(f"{DAY} {timestamp}")
    lifecycle = pd.DataFrame(
        rows
    )
    orders = pairing._prepare_order_columns(lifecycle)
    cancels = pairing._flatten_cancel_columns(orders)

    windows = list(
        pairing._iter_candidate_pair_windows(
            orders,
            cancels,
            wall_limit_ns=3_110_000_000,
            event_limit=None,
            batch_config=pairing.PairCandidateBatchConfig(),
        )
    )

    replacements = np.concatenate(
        [replacement for _, replacement in windows]
    )
    assert orders.order_id[replacements].tolist() == [5, 2, 3]


def test_single_cancel_window_is_sliced_at_hard_pair_bound():
    lifecycle = pd.DataFrame(
        [
            _order(1, 1, 1, cancels=[_cancel(100, 100, 100, 0)]),
            *[_order(order_id, 100 + order_id, 100 + order_id) for order_id in range(2, 12)],
        ]
    )
    orders = pairing._prepare_order_columns(lifecycle)
    cancels = pairing._flatten_cancel_columns(orders)
    config = pairing.PairCandidateBatchConfig(
        cancel_batch_size=1,
        max_pairs_per_batch=3,
        parquet_row_group_rows=3,
    )

    windows = list(
        pairing._iter_candidate_pair_windows(
            orders,
            cancels,
            wall_limit_ns=60_000_000_000,
            event_limit=100,
            batch_config=config,
        )
    )

    assert [len(cancel) for cancel, _ in windows] == [3, 3, 3, 2]
    assert np.concatenate([replacement for _, replacement in windows]).tolist() == list(
        range(11)
    )


def test_columnar_builder_matches_reference_across_multiple_output_batches(tmp_path):
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, 1_000, qty=100, cancels=[_cancel(100, 10_000, 100, 0)]),
            *[
                _order(
                    order_id,
                    100 + order_id,
                    10_000 + order_id,
                    qty=50 + order_id,
                    price=99 + (order_id % 3),
                )
                for order_id in range(2, 12)
            ],
        ]
    )
    expected = reference_build_pair_candidates(lifecycle, _prestate(100, 1))
    staging = tmp_path / "pairs.staging.parquet"

    store = pairing.build_pair_candidate_store(
        lifecycle,
        _prestate(100, 1),
        staging_path=staging,
        batch_config=pairing.PairCandidateBatchConfig(
            cancel_batch_size=1,
            max_pairs_per_batch=3,
            parquet_row_group_rows=2,
        ),
    )
    actual = store.to_frame(include_derived=True, include_file_metadata=True)

    assert store.stats.candidate_row_count == len(expected)
    assert store.stats.batch_count == 4
    assert store.stats.max_raw_pair_count <= 3
    assert store.stats.max_output_batch_rows <= 3
    assert store.stats.arrow_bytes > 0
    for value in (
        store.stats.writer_open_seconds,
        store.stats.arrow_encode_seconds,
        store.stats.parquet_write_seconds,
        store.stats.writer_close_seconds,
        store.stats.internal_finalize_seconds,
    ):
        assert value >= 0.0
    assert_frame_equal(
        actual[list(pairing.PAIR_CANDIDATE_BASE_COLUMNS_V2)],
        expected[list(pairing.PAIR_CANDIDATE_BASE_COLUMNS_V2)],
        check_like=False,
        check_exact=True,
    )
    assert_frame_equal(
        actual[list(pairing.PAIR_CANDIDATE_DERIVED_COLUMNS)],
        expected[list(pairing.PAIR_CANDIDATE_DERIVED_COLUMNS)],
        check_like=False,
        check_exact=True,
    )


def test_generation_pair_store_publishes_without_component_rename(
    tmp_path,
    monkeypatch,
):
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, 1_000, qty=100, cancels=[_cancel(100, 10_000, 100, 0)]),
            _order(2, 101, 10_100, qty=100),
        ]
    )
    artifact_root = tmp_path / "pair-artifact"
    generation = begin_artifact_generation(artifact_root)
    component = generation.component_path("components.parquet")
    real_replace = Path.replace

    def reject_component_replace(source, target):
        if Path(source).resolve() == component.resolve():
            raise AssertionError("generation component must not be renamed")
        return real_replace(source, target)

    monkeypatch.setattr(Path, "replace", reject_component_replace)
    store = pairing.build_pair_candidate_store(
        lifecycle,
        _prestate(100, 1),
        staging_path=pairing.PairCandidateBuildTarget(
            path=component,
            is_uncommitted_unique_component=True,
        ),
    )
    with pytest.raises(FileNotFoundError):
        resolve_artifact_components(artifact_root)

    manifest = pairing.write_pair_candidates(store, artifact_root)
    restored = pairing.read_pair_candidate_store(artifact_root)
    try:
        assert manifest == artifact_root / "manifest.json"
        assert restored.stats.candidate_row_count == store.stats.candidate_row_count
        assert pairing.pair_candidate_fingerprint(restored) == pairing.pair_candidate_fingerprint(
            store
        )
        store.close(remove_owned_staging=True)
        assert component.is_file()
    finally:
        restored.close(remove_owned_staging=False)


def test_uncommitted_generation_owned_by_store_is_removed_on_close(tmp_path):
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, 1_000, qty=100, cancels=[_cancel(100, 10_000, 100, 0)]),
            _order(2, 101, 10_100, qty=100),
        ]
    )
    artifact_root = tmp_path / "score-only-pair"
    generation = begin_artifact_generation(artifact_root)
    store = pairing.build_pair_candidate_store(
        lifecycle,
        _prestate(100, 1),
        staging_path=pairing.PairCandidateBuildTarget(
            path=generation.component_path("components.parquet"),
            is_uncommitted_unique_component=True,
        ),
    )

    store.close(remove_owned_staging=True)

    assert not (artifact_root / "manifest.json").exists()
    assert not generation.generation_root.exists()


def test_columnar_builder_records_segment_and_replace_first_audit_counts(tmp_path):
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, 1_000, qty=100, cancels=[_cancel(100, 10_000, 100, 0)]),
            _order(2, 90, 9_000, qty=100),
            _order(3, 101, 10_100, qty=100),
            _order(4, 102, 10_200, qty=100),
        ]
    )
    segments = pd.DataFrame(
        [
            {"seq": 10, "segment_id": "A"},
            {"seq": 90, "segment_id": "A"},
            {"seq": 100, "segment_id": "A"},
            {"seq": 101, "segment_id": "B"},
        ]
    )

    store = pairing.build_pair_candidate_store(
        lifecycle,
        _prestate(100, 1),
        source_events=segments,
        staging_path=tmp_path / "pairs.parquet",
    )

    assert store.to_frame()["replacement_order_id"].tolist() == [2]
    assert store.stats.replace_first_live_count == 1
    assert store.stats.segment_rejected_count >= 1
    assert store.stats.missing_segment_rejected_count >= 1


def test_grouped_window_pruning_matches_reference_with_mixed_segments(tmp_path):
    lifecycle = pd.DataFrame(
        [
            _order(
                1,
                10,
                1_000,
                side="B",
                cancels=[
                    _cancel(100, 10_000, 100, 50),
                    _cancel(110, 11_000, 50, 0),
                ],
            ),
            _order(2, 90, 9_000, side="B"),
            _order(3, 101, 10_100, side="B"),
            _order(4, 102, 10_200, side="S"),
            _order(5, 109, 10_900, side="B"),
            _order(6, 111, 11_100, side="B"),
            _order(7, 112, 11_200, side="B"),
        ]
    )
    segments = pd.DataFrame(
        [
            {"seq": 10, "segment_id": "A"},
            {"seq": 90, "segment_id": "A"},
            {"seq": 100, "segment_id": "A"},
            {"seq": 101, "segment_id": "A"},
            {"seq": 102, "segment_id": "A"},
            {"seq": 109, "segment_id": "B"},
            {"seq": 110, "segment_id": "B"},
            {"seq": 111, "segment_id": "B"},
        ]
    )
    prestate = pd.concat(
        [_prestate(100, 1), _prestate(110, 1)],
        ignore_index=True,
    )
    expected = reference_build_pair_candidates(
        lifecycle,
        prestate,
        source_events=segments,
        max_wall_seconds=2.0,
        max_event_count=20,
    )

    store = pairing.build_pair_candidate_store(
        lifecycle,
        prestate,
        source_events=segments,
        max_wall_seconds=2.0,
        max_event_count=20,
        staging_path=tmp_path / "pairs.parquet",
    )
    actual = store.to_frame(
        include_derived=True,
        include_file_metadata=True,
    )

    comparable = [
        *pairing.PAIR_CANDIDATE_BASE_COLUMNS_V2,
        *pairing.PAIR_CANDIDATE_DERIVED_COLUMNS,
        "date",
        "code",
    ]
    assert_frame_equal(
        actual[comparable],
        expected[comparable],
        check_like=False,
        check_exact=True,
    )
    stats = store.stats
    assert stats.raw_pair_count == (
        stats.basic_rejected_count
        + stats.segment_rejected_count
        + stats.missing_segment_rejected_count
        + stats.overlap_checked_count
    )
    assert stats.overlap_checked_count < stats.raw_pair_count


def test_build_time_replacement_ids_do_not_read_back_parquet(
    tmp_path,
    monkeypatch,
):
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, 1_000, cancels=[_cancel(100, 10_000, 100, 0)]),
            _order(2, 101, 10_100),
            _order(3, 102, 10_200),
        ]
    )
    store = pairing.build_pair_candidate_store(
        lifecycle,
        _prestate(100, 1),
        staging_path=tmp_path / "pairs.parquet",
    )

    monkeypatch.setattr(
        pairing.pq,
        "ParquetFile",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("build-time replacement IDs must remain in memory")
        ),
    )

    assert store.replacement_order_ids().tolist() == [2, 3]


def test_quantity_and_price_gates_run_before_overlap_lookup(
    tmp_path,
    monkeypatch,
):
    lifecycle = pd.DataFrame(
        [
            _order(
                1,
                10,
                1_000,
                qty=100,
                cancels=[_cancel(100, 10_000, 100, 0)],
            ),
            *[
                _order(
                    order_id,
                    100 + order_id,
                    10_000 + order_id,
                    qty=10 if order_id <= 91 else 100,
                    price=100,
                )
                for order_id in range(2, 102)
            ],
        ]
    )
    observed_overlap_rows: list[int] = []
    observed_gate_input_rows: list[int] = []
    original = pairing._overlap_from_csr
    original_batch = pairing._candidate_record_batch

    def observed(*args, replacement_positions, cancel_seq, **kwargs):
        observed_overlap_rows.append(len(replacement_positions))
        return original(
            *args,
            replacement_positions=replacement_positions,
            cancel_seq=cancel_seq,
            **kwargs,
        )

    monkeypatch.setattr(pairing, "_overlap_from_csr", observed)

    def observed_batch(*args, cancel_positions, **kwargs):
        observed_gate_input_rows.append(len(cancel_positions))
        return original_batch(
            *args,
            cancel_positions=cancel_positions,
            **kwargs,
        )

    monkeypatch.setattr(pairing, "_candidate_record_batch", observed_batch)
    store = pairing.build_pair_candidate_store(
        lifecycle,
        _prestate(100, 1),
        staging_path=tmp_path / "gated.parquet",
        candidate_gate_config=CandidateGateConfig(
            pair_horizon_seconds=3.0,
            quantity_gate_fraction=0.01,
            limit_price_gate_ticks=0,
        ),
    )

    assert observed_gate_input_rows == [10]
    assert observed_overlap_rows == [10]
    assert store.stats.raw_pair_count == 100
    assert store.stats.pair_qty_gate_rejected_count == 90
    assert store.stats.pair_gate_accepted_count == 10
    assert store.stats.overlap_checked_count == 10
    assert store.stats.candidate_row_count == 10
    assert store.stats.pair_gate_seconds >= 0.0


def test_vector_gate_keeps_observable_special_marketability_underflow(
    tmp_path,
):
    cancelled = _order(
        1,
        10,
        1_000,
        qty=100,
        cancels=[_cancel(100, 10_000, 100, 0)],
    )
    cancelled["ord_type"] = "M"
    replacement = _order(2, 101, 10_100, qty=100, price=100)
    replacement["pre_best_ask_tick"] = 1_100 * RAW_UNITS_PER_TICK

    store = pairing.build_pair_candidate_store(
        pd.DataFrame([cancelled, replacement]),
        _prestate(100, 1),
        staging_path=tmp_path / "underflow.parquet",
        candidate_gate_config=CandidateGateConfig(
            pair_horizon_seconds=3.0,
            quantity_gate_fraction=1.0,
            limit_price_gate_ticks=10,
        ),
    )
    frame = store.to_frame(include_derived=True)

    assert store.stats.pair_special_price_unobservable_rejected_count == 0
    assert store.stats.pair_gate_accepted_count == 1
    assert frame["price_gate_lane"].tolist() == ["special_or_marketable"]
    assert frame["replacement_marketability"].tolist() == [math.ulp(0.0)]


def test_market_order_vendor_price_payload_does_not_enter_tick_distance(
    tmp_path,
):
    cancelled = _order(
        1,
        10,
        1_000,
        qty=100,
        price=100,
        cancels=[_cancel(100, 10_000, 100, 0)],
    )
    replacement = _order(2, 101, 10_100, qty=100, price=100)
    replacement["ord_type"] = "M"
    replacement["submit_price_tick"] = 151_074
    replacement["effective_price_tick_pre"] = 151_074

    store = pairing.build_pair_candidate_store(
        pd.DataFrame([cancelled, replacement]),
        _prestate(100, 1),
        staging_path=tmp_path / "market-price-payload.parquet",
        candidate_gate_config=CandidateGateConfig(
            pair_horizon_seconds=3.0,
            quantity_gate_fraction=0.10,
            limit_price_gate_ticks=None,
        ),
    )
    frame = store.to_frame(include_derived=True)

    assert store.stats.pair_gate_accepted_count == 1
    assert store.stats.pair_special_price_unobservable_rejected_count == 0
    assert frame["price_gate_lane"].tolist() == ["special_or_marketable"]
    assert frame["replacement_marketability"].tolist() == [1.0]
    assert frame["old_price_tick"].tolist() == [100.0]
    assert frame["directed_price_change_ticks"].isna().all()
    assert frame["special_marketability_tick_gap"].tolist() == [0.0]


def test_deleted_v1_fields_are_exactly_reconstructible_from_v2_base():
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, 1_000, qty=100, price=100, cancels=[_cancel(100, 10_000, 100, 25)]),
            _order(2, 101, 10_100, qty=75, price=102),
        ]
    )
    expected = reference_build_pair_candidates(lifecycle, _prestate(100, 1))
    actual = pairing.build_pair_candidates(lifecycle, _prestate(100, 1))

    assert (actual["replacement_submit_ts"] - actual["cancel_ts"]).dt.total_seconds().tolist() == expected[
        "delta_t_seconds"
    ].tolist()
    assert (
        actual["cancel_remaining_before"] - actual["cancel_event_qty"]
    ).tolist() == expected["cancel_remaining_after"].tolist()
    reconstructed_change = np.where(
        actual["side"].eq("B"),
        actual["directed_price_change_ticks"],
        -actual["directed_price_change_ticks"],
    )
    assert reconstructed_change.tolist() == expected["price_change_ticks"].tolist()


def test_iter_scored_pair_frames_never_exceeds_store_batch_bound(tmp_path):
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, 1_000, qty=100, cancels=[_cancel(100, 10_000, 100, 0)]),
            *[_order(order_id, 100 + order_id, 10_000 + order_id) for order_id in range(2, 10)],
        ]
    )
    store = pairing.build_pair_candidate_store(
        lifecycle,
        _prestate(100, 1),
        staging_path=tmp_path / "pairs.parquet",
        batch_config=pairing.PairCandidateBatchConfig(
            cancel_batch_size=1,
            max_pairs_per_batch=2,
            parquet_row_group_rows=2,
        ),
    )

    frames = list(
        pairing.iter_scored_pair_frames(
            store,
            sequence="both",
            theta_wall_seconds=2.0,
            theta_events=3.0,
            theta_qty=4.0,
            theta_price=5.0,
        )
    )

    assert sum(map(len, frames)) == store.stats.candidate_row_count
    assert max(map(len, frames)) <= 2
    assert all("edge_score" in frame for frame in frames)


def test_reduce_local_best_preserves_cross_batch_tie_break_order():
    first = pd.DataFrame(
        {
            "cancel_order_id": [1, 2],
            "cancel_seq": [10, 20],
            "replacement_order_id": [101, 201],
            "replacement_submit_seq": [101, 201],
            "abs_delta_t_seconds": [0.2, 0.4],
            "edge_score": [0.9, 0.8],
        }
    )
    second = pd.DataFrame(
        {
            "cancel_order_id": [1, 2],
            "cancel_seq": [10, 20],
            "replacement_order_id": [102, 202],
            "replacement_submit_seq": [100, 202],
            "abs_delta_t_seconds": [0.2, 0.1],
            "edge_score": [0.9, 0.8],
        }
    )

    reduced = pairing.reduce_local_best(first, second)
    oracle = pairing.match_candidate_edges(
        pd.concat([first, second], ignore_index=True),
        mode="local_best",
    )

    assert_frame_equal(reduced, oracle, check_like=False, check_exact=True)
