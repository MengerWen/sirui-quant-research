from __future__ import annotations

import math
import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal
import pyarrow as pa
import pytest


@pytest.mark.parametrize('sequences,segments',[
    ([3,1,2,2,4,-1],[' 午后 ','早盘','早盘',' 早盘 ','',None]),
    ([2**53,1,-2**53],['边界',pd.NA,' 边界 ']),
    ([],[]),([3,1,3],['连续',' 连续 ','连续']),
    ([1,2,3],[None,np.nan,pd.NA]),
    ([1,1],['甲','乙']),
])
def test_integer_segment_sources_preserve_scalar_normalization(sequences,segments):
    from algobench.formal_pairing import _encode_segments
    numeric=pd.DataFrame(dict(seq=pd.Series(sequences,dtype=np.int64),phase=pd.Series(segments,dtype=object)))
    scalar=numeric.assign(seq=numeric.seq.map(str).astype(object))
    if sequences==[1,1]:
        for frame in (numeric,scalar):
            with pytest.raises(ValueError,match='conflicting trading segment for seq=1'):
                _encode_segments(frame)
    else:
        a,b=_encode_segments(numeric),_encode_segments(scalar)
        assert a.labels==b.labels and a.explicit==b.explicit and a.suspended==b.suspended
        np.testing.assert_array_equal(a.seq,b.seq)
        np.testing.assert_array_equal(a.code,b.code)

from algobench.formal_pairing import (
    CalibrationObservabilitySink,
    PairCandidateBatchView,
    PAIR_CANDIDATE_CANONICAL_COLUMNS,
    PAIR_CANDIDATE_ARROW_SCHEMA_V2,
    _record_batch_array,
    PAIR_CANDIDATE_BASE_COLUMNS,
    PAIR_CANDIDATE_BASE_COLUMNS_V2,
    PAIR_CANDIDATE_DERIVED_COLUMNS,
    PAIR_CANDIDATE_COLUMNS,
    PAIR_CANDIDATE_SCHEMA_VERSION,
    PairCandidateBatchView,
    build_pair_candidates,
    score_candidate_components,
    match_candidate_edges,
    read_pair_candidates,
    write_pair_candidates,
)
from algobench.formal_primitives import (
    link_score_full,
    link_score_minus_price,
    stretched_exponential_kernel,
)
from _formal_pairing_reference import REFERENCE_COLUMNS


DAY = "2024-01-02"
RAW_UNITS_PER_TICK = 100


def test_record_batch_array_collapses_arrow_backed_chunks() -> None:
    value = _record_batch_array(
        pa.chunked_array(
            [pa.array([1.0]), pa.array([2.0])],
            type=pa.float64(),
        )
    )

    assert isinstance(value, pa.Array)
    assert value.to_pylist() == [1.0, 2.0]
    assert pa.RecordBatch.from_arrays([value], names=["value"]).num_rows == 2


def _ts(value: str) -> pd.Timestamp:
    return pd.Timestamp(f"{DAY} {value}")


def _order(
    order_id: int,
    submit_seq: int,
    submit_time: str,
    *,
    side: str = "B",
    qty: int = 100,
    price: int = 100,
    trades: list[dict[str, object]] | None = None,
    cancels: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    trades = trades or []
    cancels = cancels or []
    return {
        "date": DAY,
        "code": "000001",
        "channel_no": 2014,
        "order_id": order_id,
        "submit_seq": submit_seq,
        "submit_ts": _ts(submit_time),
        "side": side,
        "ord_type": "L",
        "submit_price_tick": price * RAW_UNITS_PER_TICK,
        "submit_qty": qty,
        "pre_best_bid_tick": 98 * RAW_UNITS_PER_TICK,
        "pre_best_ask_tick": 102 * RAW_UNITS_PER_TICK,
        "effective_price_tick_pre": price * RAW_UNITS_PER_TICK,
        "trade_events": trades,
        "cancel_events": cancels,
    }


def _cancel(seq: int, wall_time: str, before: int, after: int) -> dict[str, object]:
    return {
        "seq": seq,
        "ts": _ts(wall_time),
        "qty": before - after,
        "remaining_before": before,
        "remaining_after": after,
    }


def _trade(seq: int, wall_time: str, qty: int) -> dict[str, object]:
    return {
        "seq": seq,
        "ts": _ts(wall_time),
        "qty": qty,
        "price_tick": 100 * RAW_UNITS_PER_TICK,
    }


def _prestate(cancel_seq: int, order_id: int, spread: int = 2) -> pd.DataFrame:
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


def _segments(values: dict[int, str]) -> pd.DataFrame:
    return pd.DataFrame(
        [{"seq": seq, "segment_id": segment, "is_suspended": False} for seq, segment in values.items()]
    )


def test_shared_columnar_view_reproduces_pandas_hash_without_frame_conversion():
    base = pd.DataFrame(
        {
            "channel_no": [2014, 2014, 2014],
            "cancel_order_id": [1, 1, 2],
            "cancel_seq": [10, 10, 20],
            "cancel_ts": pd.to_datetime([f"{DAY} 09:30:00"] * 3),
            "replacement_order_id": [3, 4, 5],
            "replacement_submit_seq": [11, 12, 25],
            "replacement_submit_ts": pd.to_datetime(
                [f"{DAY} 09:30:00.001", f"{DAY} 09:30:00.002", f"{DAY} 09:30:01"],
                format="mixed",
            ),
            "side": ["B", "B", "S"],
            "sequence_mode": ["cancel_first", "cancel_first", "cancel_first"],
            "cancel_event_qty": [100.0, np.inf, 0.0],
            "cancel_remaining_before": [100.0, np.inf, 1.0],
            "replacement_submit_qty": [90.0, 50.0, np.nan],
            "old_price_tick": [100.0, 100.0, 99.0],
            "directed_price_change_ticks": [1.0, -2.0, np.nan],
            "cancel_spread_ticks_pre": [2.0, np.nan, 0.0],
        }
    )
    batch = pa.Table.from_pandas(
        base,
        schema=PAIR_CANDIDATE_ARROW_SCHEMA_V2,
        preserve_index=False,
        safe=True,
    ).to_batches()[0]
    view = PairCandidateBatchView.create(
        batch,
        metadata={
            "schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
            "date": DAY,
            "code": "000001",
        },
    )
    canonical = pd.DataFrame(
            {
                column: view.array(column)
                for column in (
                    *PAIR_CANDIDATE_BASE_COLUMNS_V2,
                    *PAIR_CANDIDATE_DERIVED_COLUMNS,
                    "schema_version",
                    "date",
                    "code",
                )
            }
    )
    expected = (
        pd.util.hash_pandas_object(canonical, index=False)
        .to_numpy(dtype="<u8")
        .tobytes()
    )

    assert view.pandas_row_hash_bytes(
        (
            *PAIR_CANDIDATE_BASE_COLUMNS_V2,
            *PAIR_CANDIDATE_DERIVED_COLUMNS,
            "schema_version",
            "date",
            "code",
        )
    ) == expected
    first = view.array("abs_delta_t_seconds")
    assert view.array("abs_delta_t_seconds") is first
    assert not first.flags.writeable


@pytest.mark.parametrize("mask", [None, [True, True, True], [False, True, False], [False, False, False]])
def test_candidate_fingerprint_reuses_complete_immutable_projection(monkeypatch, mask):
    arrays = {"integer": np.array([2**62, -1, 7], dtype=np.int64),
        "score": np.array([np.nan, -0., np.inf]),
        "side": np.array(["B", "S", "B"], dtype=object)}
    view = PairCandidateBatchView.from_arrays(arrays, metadata={})
    frame = pd.DataFrame(arrays)
    expected = pd.util.hash_pandas_object(frame if mask is None else frame.loc[mask], index=False).to_numpy(dtype="<u8").tobytes()
    import algobench.formal_numeric_hash as hashing
    original, observed = hashing.combined_array_hashes, []
    def record(values, num_items):
        columns = list(values)
        observed.extend(any(value is item for item in arrays.values()) for value in columns)
        return original(iter(columns), num_items)
    monkeypatch.setattr(hashing, "combined_array_hashes", record)
    assert view.pandas_row_hash_bytes(tuple(arrays), mask=mask) == expected
    assert observed == [mask is None or all(mask)] * len(arrays)
    assert all(not value.flags.writeable for value in arrays.values())


@pytest.mark.parametrize("mask", [None, [True, False, True], [False, False, False]])
def test_candidate_metadata_hash_covers_every_selected_row_without_expanding_strings(mask):
    metadata = dict(date=DAY, code="000001", schema_version=PAIR_CANDIDATE_SCHEMA_VERSION)
    values = np.array([1, -2, 2**60], dtype=np.int64)
    view = PairCandidateBatchView.from_arrays({"integer": values}, metadata=metadata)
    frame = pd.DataFrame(dict(integer=values, **metadata))
    selected = frame if mask is None else frame.loc[mask]
    expected = pd.util.hash_pandas_object(selected, index=False).to_numpy(dtype="<u8").tobytes()
    assert view.pandas_row_hash_bytes(tuple(frame.columns), mask=mask) == expected
    assert not any(column in view._arrays for column in metadata)


def test_metadata_row_hash_uses_materialized_values_and_keeps_broadcast_storage():
    metadata = dict(date=DAY, code="000001", schema_version=PAIR_CANDIDATE_SCHEMA_VERSION)
    view = PairCandidateBatchView.from_arrays({"integer": np.arange(3)}, metadata=metadata)
    for column in metadata:
        value = view.array(column)
        assert value.strides == (0,) and not value.flags.writeable
    expected = pd.util.hash_pandas_object(pd.DataFrame(dict(integer=np.arange(3), **metadata)), index=False)
    assert view.pandas_row_hash_bytes(("integer", *metadata)) == expected.to_numpy(dtype="<u8").tobytes()
    explicit = PairCandidateBatchView.from_arrays({"date": np.array(["a", "b", "c"], dtype=object)}, metadata=metadata)
    expected = pd.util.hash_pandas_object(pd.DataFrame({"date": ["a", "b", "c"]}), index=False)
    assert explicit.pandas_row_hash_bytes(("date",)) == expected.to_numpy(dtype="<u8").tobytes()


def test_cancel_first_and_replace_first_legality_uses_overlap_state():
    old_cancel = _cancel(100, "09:30:10.000", 60, 0)
    dead_cancel = _cancel(95, "09:30:09.500", 100, 0)
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, "09:30:01.000", qty=60, cancels=[old_cancel]),
            _order(2, 101, "09:30:10.100", qty=60),  # legal cancel_first
            _order(3, 90, "09:30:09.000", qty=60),  # live at old cancellation
            _order(4, 91, "09:30:09.100", qty=60, cancels=[dead_cancel]),  # dead, no fill
            _order(
                5,
                92,
                "09:30:09.200",
                qty=60,
                trades=[_trade(94, "09:30:09.400", 60)],
            ),  # filled during overlap remains a legal replacement
            _order(6, 102, "09:30:10.200", side="S", qty=60),
        ]
    )
    segments = _segments({10: "A", 90: "A", 91: "A", 92: "A", 100: "A", 101: "A", 102: "A"})

    result = build_pair_candidates(
        lifecycle,
        _prestate(100, 1),
        source_events=segments,
        max_wall_seconds=60.0,
        max_event_count=1_000,
    )

    by_replacement = result.set_index("replacement_order_id")
    assert set(by_replacement.index) == {2, 3, 5}
    assert by_replacement.loc[2, "sequence_mode"] == "cancel_first"
    assert by_replacement.loc[3, "sequence_mode"] == "replace_first"
    assert by_replacement.loc[2, "abs_log_qty_ratio_cancelled"] == pytest.approx(0.0)
    assert by_replacement.loc[2, "cancel_spread_ticks_pre"] == pytest.approx(2.0)


def test_calibration_311_second_boundary_is_inclusive_for_both_sequences():
    lifecycle = pd.DataFrame(
        [
            _order(
                1,
                10,
                "09:30:01.000000000",
                cancels=[
                    _cancel(1_000_000, "09:30:10.000000000", 100, 0)
                ],
            ),
            _order(2, 2_000_000, "09:30:13.109999999"),
            _order(3, 2_000_001, "09:30:13.110000000"),
            _order(4, 2_000_002, "09:30:13.110000001"),
            _order(5, 500_000, "09:30:06.890000001"),
            _order(6, 499_999, "09:30:06.890000000"),
            _order(7, 499_998, "09:30:06.889999999"),
        ]
    )

    result = build_pair_candidates(
        lifecycle,
        _prestate(1_000_000, 1),
        max_wall_seconds=3.11,
        max_event_count=None,
    )

    assert set(result["replacement_order_id"]) == {2, 3, 5, 6}
    by_replacement = result.set_index("replacement_order_id")
    assert by_replacement.loc[2, "abs_delta_t_seconds"] == pytest.approx(3.109999999)
    assert by_replacement.loc[3, "abs_delta_t_seconds"] == pytest.approx(3.11)
    assert by_replacement.loc[5, "sequence_mode"] == "replace_first"
    assert by_replacement.loc[6, "abs_delta_t_seconds"] == pytest.approx(3.11)
    assert result["abs_delta_event_count"].min() > 100_000


def test_observability_filter_changes_only_the_calibration_sink_view():
    class RecordingCalibrationSink:
        _pair_sink_kind = "gate_calibration"

        def __init__(self):
            self.rows = []

        def begin(self, *, schema, metadata):
            del schema, metadata

        def consume_view(self, view):
            self.rows.extend(view.array("replacement_order_id").tolist())

        def finish(self, *, stats):
            del stats
            return tuple(self.rows)

        def abort(self, exc):
            del exc

    start = pd.Timestamp("2024-01-02 09:30:00").value
    end = pd.Timestamp("2024-01-02 09:35:00").value
    window = 3_110_000_000
    arrays = {
        "cancel_ts": np.asarray(
            [end - window - 1, end - window, start + window, start + window - 1],
            dtype="datetime64[ns]",
        ),
        "sequence_mode": np.asarray(
            ["cancel_first", "cancel_first", "replace_first", "replace_first"],
            dtype=object,
        ),
        "replacement_order_id": np.asarray([1, 2, 3, 4], dtype=np.int64),
    }
    view = PairCandidateBatchView.from_arrays(arrays, metadata={"date": "2024-01-02"})
    downstream = RecordingCalibrationSink()
    sink = CalibrationObservabilitySink(
        downstream,
        evidence_start_ns=start,
        evidence_end_exclusive_ns=end,
        candidate_window_ns=window,
    )

    sink.begin(schema=None, metadata=view.metadata)
    sink.consume_view(view)

    assert downstream.rows == [1, 3]
    assert view.array("replacement_order_id").tolist() == [1, 2, 3, 4]
    assert view.num_rows == 4


def test_candidate_edges_never_cross_explicit_trading_segments_or_suspension():
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, "09:30:01.000", cancels=[_cancel(100, "09:30:10.000", 100, 0)]),
            _order(2, 101, "09:30:10.100"),
        ]
    )
    prestate = _prestate(100, 1)

    crossed = build_pair_candidates(
        lifecycle,
        prestate,
        source_events=_segments({10: "A", 100: "A", 101: "B"}),
    )
    assert crossed.empty

    suspended = _segments({10: "A", 100: "A", 101: "A"})
    suspended.loc[suspended["seq"].eq(100), "is_suspended"] = True
    assert build_pair_candidates(lifecycle, prestate, source_events=suspended).empty


def _scored_edges() -> pd.DataFrame:
    rows = [
        (1, 10, 101, 0.90, 0.20),
        (1, 10, 102, 0.80, 0.10),
        (2, 20, 101, 0.85, 0.30),
        (2, 20, 102, 0.10, 0.40),
    ]
    return pd.DataFrame(
        rows,
        columns=[
            "cancel_order_id",
            "cancel_seq",
            "replacement_order_id",
            "edge_score",
            "abs_delta_t_seconds",
        ],
    ).assign(replacement_submit_seq=lambda x: x["replacement_order_id"])


def test_matching_modes_are_deterministic_and_obey_their_uniqueness_contracts():
    edges = _scored_edges()
    local = match_candidate_edges(edges, mode="local_best")
    assert list(zip(local["cancel_order_id"], local["replacement_order_id"])) == [
        (1, 101),
        (2, 101),
    ]
    assert not local.duplicated(["cancel_order_id", "cancel_seq"]).any()

    mutual = match_candidate_edges(edges, mode="mutual_best")
    assert list(zip(mutual["cancel_order_id"], mutual["replacement_order_id"])) == [(1, 101)]

    global_match = match_candidate_edges(edges, mode="global1to1")
    assert set(zip(global_match["cancel_order_id"], global_match["replacement_order_id"])) == {
        (1, 102),
        (2, 101),
    }
    assert not global_match["replacement_order_id"].duplicated().any()


def test_component_table_parquet_round_trip_preserves_schema_and_values(tmp_path):
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, "09:30:01.000", cancels=[_cancel(100, "09:30:10.000", 100, 0)]),
            _order(2, 101, "09:30:10.100"),
        ]
    )
    original = build_pair_candidates(lifecycle, _prestate(100, 1))
    path = tmp_path / "components.parquet"

    write_pair_candidates(original, path)
    restored = read_pair_candidates(path)

    assert tuple(restored.columns) == PAIR_CANDIDATE_CANONICAL_COLUMNS
    assert PAIR_CANDIDATE_COLUMNS == REFERENCE_COLUMNS
    assert_frame_equal(restored, original, check_like=False)
    assert (
        restored.attrs["pair_candidate_schema_version"]
        == PAIR_CANDIDATE_SCHEMA_VERSION
    )


@pytest.mark.parametrize("p", [0.5, 1.0, 2.0])
@pytest.mark.parametrize("weights", [(0.0, 0.0, 0.0), (0.5, 1.0, 2.0)])
@pytest.mark.parametrize("include_price", [False, True])
@pytest.mark.parametrize("quantity_component", ["cancelled", "residual"])
def test_vector_component_scoring_matches_scalar_primitives(
    p, weights, include_price, quantity_component
):
    frame = pd.DataFrame(
        {
            "abs_delta_t_seconds": [0.0, 1.5, np.nan],
            "abs_delta_event_count": [2.0, 0.0, 1.0],
            "abs_log_qty_ratio_cancelled": [0.0, 0.5, 1.0],
            "abs_log_qty_ratio_residual": [0.25, 0.0, 2.0],
            "price_distance_spread_units": [1.0, np.nan, 0.0],
        }
    )
    w_t, w_q, w_p = weights

    actual = score_candidate_components(
        frame,
        theta_wall_seconds=2.0,
        theta_events=3.0,
        theta_qty=4.0,
        theta_price=5.0,
        p=p,
        w_t=w_t,
        w_q=w_q,
        w_p=w_p,
        include_price=include_price,
        quantity_component=quantity_component,
    )

    expected = []
    quantity_column = f"abs_log_qty_ratio_{quantity_component}"
    for row in frame.itertuples(index=False):
        if pd.isna(row.abs_delta_t_seconds) or pd.isna(row.abs_delta_event_count):
            expected.append(math.nan)
            continue
        wall = stretched_exponential_kernel(
            row.abs_delta_t_seconds, theta=2.0, p=p
        )
        event = stretched_exponential_kernel(
            row.abs_delta_event_count, theta=3.0, p=p
        )
        time_similarity = math.sqrt(wall * event)
        quantity_similarity = math.exp(-getattr(row, quantity_column) / 4.0)
        price_similarity = (
            math.exp(-row.price_distance_spread_units / 5.0)
            if not pd.isna(row.price_distance_spread_units)
            else math.nan
        )
        if include_price:
            expected.append(
                math.nan
                if pd.isna(price_similarity)
                else link_score_full(
                    True,
                    time_similarity,
                    quantity_similarity,
                    price_similarity,
                    w_t=w_t,
                    w_q=w_q,
                    w_p=w_p,
                )
            )
        else:
            expected.append(
                link_score_minus_price(
                    True,
                    time_similarity,
                    quantity_similarity,
                    w_t=w_t,
                    w_q=w_q,
                )
            )
    np.testing.assert_allclose(
        actual["edge_score"].to_numpy(),
        np.asarray(expected),
        rtol=1e-15,
        atol=1e-15,
        equal_nan=True,
    )


def test_minus_price_scoring_does_not_require_price_distance_column():
    frame = pd.DataFrame(
        {
            "abs_delta_t_seconds": [1.0],
            "abs_delta_event_count": [1.0],
            "abs_log_qty_ratio_cancelled": [0.0],
            "abs_log_qty_ratio_residual": [0.0],
        }
    )
    result = score_candidate_components(
        frame,
        theta_wall_seconds=1.0,
        theta_events=1.0,
        theta_qty=1.0,
        theta_price=1.0,
        quantity_component="cancelled",
        include_price=False,
    )
    assert result["edge_score"].iloc[0] == pytest.approx(math.exp(-1.0))
