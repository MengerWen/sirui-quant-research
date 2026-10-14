from __future__ import annotations

from dataclasses import fields
import math
from pathlib import Path
import time
from typing import Mapping

import pandas as pd
from pandas.testing import assert_frame_equal
import pyarrow as pa
import pytest

from algobench.formal_pair_stream import (
    PAIR_STREAM_TELEMETRY_PHASES,
    PairCandidateSink,
    PairStreamSummarySink,
    ParquetPairCandidateSink,
    ReducedPairCandidateSource,
    produce_pair_candidate_stream,
)
from algobench.formal_pairing import (
    PAIR_CANDIDATE_ARROW_SCHEMA_V5,
    PairCandidateBatchConfig,
    PairCandidateBuildStats,
    build_pair_candidate_store,
    pair_candidate_fingerprint,
)


DAY = "2024-01-02"
RAW_UNITS_PER_TICK = 100


def _ts(milliseconds: int) -> pd.Timestamp:
    return pd.Timestamp(DAY) + pd.Timedelta(
        hours=9, minutes=30, milliseconds=milliseconds
    )


def _inputs(replacements: int = 7) -> tuple[pd.DataFrame, pd.DataFrame]:
    lifecycle = pd.DataFrame(
        [
            {
                "date": DAY,
                "code": "000001",
                "channel_no": 2014,
                "order_id": 1,
                "submit_seq": 1,
                "submit_ts": _ts(0),
                "side": "B",
                "ord_type": "L",
                "submit_price_tick": 100.0 * RAW_UNITS_PER_TICK,
                "submit_qty": 100.0,
                "pre_best_bid_tick": 99.0 * RAW_UNITS_PER_TICK,
                "pre_best_ask_tick": 1000.0 * RAW_UNITS_PER_TICK,
                "effective_price_tick_pre": 100.0 * RAW_UNITS_PER_TICK,
                "trade_events": [],
                "cancel_events": [
                    {
                        "seq": 10,
                        "ts": _ts(10),
                        "qty": 100.0,
                        "remaining_before": 100.0,
                        "remaining_after": 0.0,
                    }
                ],
            },
            *[
                {
                    "date": DAY,
                    "code": "000001",
                    "channel_no": 2014,
                    "order_id": order_id,
                    "submit_seq": 10 + order_id,
                    "submit_ts": _ts(10 + order_id),
                    "side": "B",
                    "ord_type": "L",
                    "submit_price_tick": (
                        100.0 + order_id
                    ) * RAW_UNITS_PER_TICK,
                    "submit_qty": 50.0 + order_id,
                    "pre_best_bid_tick": 99.0 * RAW_UNITS_PER_TICK,
                    "pre_best_ask_tick": 1000.0 * RAW_UNITS_PER_TICK,
                    "effective_price_tick_pre": (
                        100.0 + order_id
                    ) * RAW_UNITS_PER_TICK,
                    "trade_events": [],
                    "cancel_events": [],
                }
                for order_id in range(2, replacements + 2)
            ],
        ]
    )
    prestate = pd.DataFrame(
        [
            {
                "seq": 10,
                "event_leg": "cancel",
                "action_order_id": 1,
                "spread_ticks_pre": 2.0 * RAW_UNITS_PER_TICK,
            }
        ]
    )
    return lifecycle, prestate


class _RecordingSink(PairCandidateSink):
    def __init__(self) -> None:
        self.metadata: Mapping[str, object] | None = None
        self.batches: list[pa.RecordBatch] = []
        self.finished = False
        self.aborted = False

    def begin(self, *, schema: pa.Schema, metadata: Mapping[str, object]) -> None:
        assert schema.names
        self.metadata = metadata

    def consume(self, batch: pa.RecordBatch) -> None:
        self.batches.append(batch)

    def finish(self, *, stats: PairCandidateBuildStats) -> object:
        self.finished = True
        return stats.candidate_row_count

    def abort(self, exc: BaseException) -> None:
        del exc
        self.aborted = True


class _FailingSink(_RecordingSink):
    def consume(self, batch: pa.RecordBatch) -> None:
        super().consume(batch)
        if len(self.batches) == 2:
            raise RuntimeError("sink failed")


class _FinishFailingSink(_RecordingSink):
    def finish(self, *, stats: PairCandidateBuildStats) -> object:
        del stats
        raise RuntimeError("finish failed")


def test_sinks_observe_same_bounded_immutable_batches_in_order():
    lifecycle, prestate = _inputs()
    first = _RecordingSink()
    second = _RecordingSink()
    config = PairCandidateBatchConfig(
        cancel_batch_size=1,
        max_pairs_per_batch=2,
        parquet_row_group_rows=2,
    )

    result = produce_pair_candidate_stream(
        lifecycle,
        prestate,
        sinks=(first, second),
        batch_config=config,
    )

    assert result.sink_results == (7, 7)
    assert len(first.batches) >= 3
    assert [batch.num_rows for batch in first.batches] == [
        batch.num_rows for batch in second.batches
    ]
    assert all(batch.num_rows <= 2 for batch in first.batches + second.batches)
    assert all(left is not right for left, right in zip(first.batches, second.batches))
    assert pa.Table.from_batches(first.batches).equals(
        pa.Table.from_batches(second.batches)
    )
    assert first.metadata == second.metadata
    with pytest.raises(TypeError):
        first.metadata["date"] = "mutated"  # type: ignore[index]

    assert set(result.telemetry.phase_seconds) == set(
        PAIR_STREAM_TELEMETRY_PHASES
    )
    assert all(
        math.isfinite(value) and value >= 0.0
        for value in result.telemetry.phase_seconds.values()
    )
    recording = result.telemetry.sinks["recording"]
    assert recording["instance_count"] == 2
    assert recording["consume_calls"] == result.stats.batch_count * 2
    assert recording["consume_rows"] == result.stats.candidate_row_count * 2
    assert recording["consume_seconds"] >= 0.0
    assert recording["finish_seconds"] >= 0.0
    assert recording["retained_bytes"] == 0
    assert (
        result.telemetry.phase_seconds["pair_dispatch_total"]
        >= result.telemetry.phase_seconds["pair_dispatch_remainder"]
    )


def test_stream_defaults_to_three_seconds_and_no_event_cap():
    lifecycle, prestate = _inputs()
    sink = _RecordingSink()

    result = produce_pair_candidate_stream(
        lifecycle,
        prestate,
        sinks=(sink,),
    )

    assert result.stats.candidate_row_count == 7
    assert sink.metadata["pair_candidate_window_seconds"] == 3.0
    assert sink.metadata["pair_candidate_window_events"] is None


def test_telemetry_toggle_preserves_logical_stream_output():
    lifecycle, prestate = _inputs()
    config = PairCandidateBatchConfig(
        cancel_batch_size=1,
        max_pairs_per_batch=2,
        parquet_row_group_rows=2,
    )
    enabled_sink = _RecordingSink()
    started = time.perf_counter()
    enabled = produce_pair_candidate_stream(
        lifecycle,
        prestate,
        sinks=(enabled_sink,),
        batch_config=config,
        telemetry_enabled=True,
    )
    enabled_wall_seconds = time.perf_counter() - started
    disabled_sink = _RecordingSink()
    started = time.perf_counter()
    disabled = produce_pair_candidate_stream(
        lifecycle,
        prestate,
        sinks=(disabled_sink,),
        batch_config=config,
        telemetry_enabled=False,
    )
    disabled_wall_seconds = time.perf_counter() - started

    assert pa.Table.from_batches(enabled_sink.batches).equals(
        pa.Table.from_batches(disabled_sink.batches)
    )
    timing = {
        field.name
        for field in fields(PairCandidateBuildStats)
        if field.name.endswith("_seconds")
    }
    for field in fields(PairCandidateBuildStats):
        if field.name not in timing:
            assert getattr(enabled.stats, field.name) == getattr(
                disabled.stats, field.name
            )
    assert enabled.sink_results == disabled.sink_results
    assert enabled.telemetry.enabled is True
    assert disabled.telemetry.enabled is False
    assert disabled.telemetry.sinks == {}
    assert all(
        seconds == 0.0
        for seconds in disabled.telemetry.phase_seconds.values()
    )
    wall_observation = {
        "enabled_seconds": enabled_wall_seconds,
        "disabled_seconds": disabled_wall_seconds,
        "delta_seconds": enabled_wall_seconds - disabled_wall_seconds,
    }
    assert all(math.isfinite(value) for value in wall_observation.values())


def test_sink_failure_aborts_all_started_sinks_and_does_not_publish(tmp_path):
    lifecycle, prestate = _inputs()
    target = tmp_path / "pairs.parquet"
    parquet = ParquetPairCandidateSink(
        target=target,
        batch_config=PairCandidateBatchConfig(max_pairs_per_batch=2),
    )
    failing = _FailingSink()

    with pytest.raises(RuntimeError, match="sink failed"):
        produce_pair_candidate_stream(
            lifecycle,
            prestate,
            sinks=(parquet, failing),
            batch_config=PairCandidateBatchConfig(max_pairs_per_batch=2),
        )

    assert failing.aborted
    assert not target.exists()
    assert not list(tmp_path.glob("*.tmp-*"))


def test_first_sink_failure_aborts_later_started_sinks():
    lifecycle, prestate = _inputs()
    failing = _FailingSink()
    later = _RecordingSink()

    with pytest.raises(RuntimeError, match="sink failed"):
        produce_pair_candidate_stream(
            lifecycle,
            prestate,
            sinks=(failing, later),
            batch_config=PairCandidateBatchConfig(max_pairs_per_batch=2),
        )

    assert failing.aborted
    assert later.aborted
    assert later.finished is False


def test_finish_failure_happens_before_any_publishing_sink(tmp_path):
    lifecycle, prestate = _inputs()
    target = tmp_path / "pairs.parquet"
    parquet = ParquetPairCandidateSink(
        target=target,
        batch_config=PairCandidateBatchConfig(max_pairs_per_batch=2),
    )
    failing = _FinishFailingSink()

    with pytest.raises(RuntimeError, match="finish failed"):
        produce_pair_candidate_stream(
            lifecycle,
            prestate,
            sinks=(parquet, failing),
            batch_config=PairCandidateBatchConfig(max_pairs_per_batch=2),
        )

    assert failing.aborted
    assert not target.exists()


def test_zero_row_stream_finishes_every_sink():
    lifecycle, prestate = _inputs(replacements=0)
    first = _RecordingSink()
    second = _RecordingSink()

    result = produce_pair_candidate_stream(
        lifecycle, prestate, sinks=(first, second)
    )

    assert result.stats.candidate_row_count == 0
    assert result.sink_results == (0, 0)
    assert first.finished and second.finished
    assert first.batches == second.batches == []


def test_parquet_wrapper_preserves_rows_metadata_and_audit_funnel(tmp_path):
    lifecycle, prestate = _inputs()
    config = PairCandidateBatchConfig(
        cancel_batch_size=1,
        max_pairs_per_batch=2,
        parquet_row_group_rows=2,
    )
    direct = build_pair_candidate_store(
        lifecycle,
        prestate,
        staging_path=tmp_path / "direct.parquet",
        batch_config=config,
    )
    recording = _RecordingSink()
    streamed = produce_pair_candidate_stream(
        lifecycle,
        prestate,
        sinks=(
            recording,
            ParquetPairCandidateSink(
                target=tmp_path / "streamed.parquet", batch_config=config
            ),
        ),
        batch_config=config,
    ).sink_results[1]

    assert_frame_equal(
        pa.Table.from_batches(recording.batches).to_pandas(),
        pa.Table.from_batches(list(direct.iter_record_batches())).to_pandas(),
        check_exact=True,
    )
    assert_frame_equal(
        pa.Table.from_batches(list(streamed.iter_record_batches())).to_pandas(),
        pa.Table.from_batches(list(direct.iter_record_batches())).to_pandas(),
        check_exact=True,
    )
    timing = {field.name for field in fields(PairCandidateBuildStats) if field.name.endswith("_seconds")}
    for field in fields(PairCandidateBuildStats):
        if field.name not in timing:
            assert getattr(streamed.stats, field.name) == getattr(direct.stats, field.name)
    assert streamed.date == direct.date == DAY
    assert streamed.code == direct.code == "000001"


def test_summary_matches_parquet_without_creating_an_artifact(tmp_path):
    lifecycle, prestate = _inputs()
    config = PairCandidateBatchConfig(
        cancel_batch_size=1,
        max_pairs_per_batch=2,
        parquet_row_group_rows=2,
    )
    summary_sink = PairStreamSummarySink()
    result = produce_pair_candidate_stream(
        lifecycle,
        prestate,
        sinks=(
            summary_sink,
            ParquetPairCandidateSink(
                target=tmp_path / "reference.parquet",
                batch_config=config,
            ),
        ),
        batch_config=config,
    )
    summary, store = result.sink_results

    assert summary.stats == store.stats == result.stats
    assert summary.replacement_order_ids.tolist() == [2, 3, 4, 5, 6, 7, 8]
    assert summary.replacement_order_ids.tolist() == store.replacement_order_ids().tolist()
    assert summary.logical_fingerprint == pair_candidate_fingerprint(store)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["reference.parquet"]
    assert result.telemetry.sinks["summary"]["instance_count"] == 1
    assert result.telemetry.sinks["summary"]["consume_rows"] == 7
    assert result.stats.fingerprint_seconds >= 0.0
    store.close()


def test_engine_stream_projection_preserves_complete_exactness_fingerprint():
    from algobench.formal_engine import _produce_pair_candidate_source
    from algobench.formal_pair_execution import plan_pair_execution
    from algobench.formal_pair_reducers import PAIR_REDUCER_STREAM_COLUMNS
    lifecycle, prestate = _inputs()
    execution = plan_pair_execution(phase="score", train_artifact_mode="sufficient",
        pair_scoring_mode="stream", has_active_pair_specs=True)
    def run(columns):
        return _produce_pair_candidate_source(lifecycle, prestate, execution=execution,
            pair_scoring_mode="stream", pair_candidate_staging_path=None,
            pair_candidate_sinks=(), date=DAY, code="000001", projected_columns=columns,
            compute_logical_fingerprint=True)
    reference = run(None)
    projected = run(PAIR_REDUCER_STREAM_COLUMNS)
    assert projected.logical_fingerprint == reference.logical_fingerprint
    assert projected.stats.accepted_pair_count == reference.stats.accepted_pair_count > 0


def test_array_stream_reuses_fixed_label_objects_and_preserves_unicode_row_hashes():
    import numpy as np
    lifecycle, prestate = _inputs(200)
    cancel = lifecycle.iloc[0].cancel_events[0]
    cancel.update(qty=60., remaining_after=40.)
    lifecycle.loc[lifecycle.order_id.ne(1), "submit_qty"] = np.where(
        lifecycle.loc[lifecycle.order_id.ne(1), "order_id"].to_numpy() % 2, 70., 90.)
    observed = []
    class Sink(_RecordingSink):
        def consume_view(self, view):
            mode, quantity = view.array("sequence_mode"), view.array("qty_reference_selected")
            assert mode.dtype == quantity.dtype == np.dtype(object)
            assert mode.nbytes == view.num_rows * np.dtype(object).itemsize
            assert len({id(value) for value in mode}) <= 2
            assert len({id(value) for value in quantity}) <= 3
            reference = pd.DataFrame({name: view.array(name) for name in view.column_names})
            reference["sequence_mode"] = np.asarray(mode, dtype="U13")
            reference["qty_reference_selected"] = np.asarray(quantity, dtype="U9").astype(object)
            expected = pd.util.hash_pandas_object(reference, index=False).to_numpy(dtype="uint64").astype("<u8").tobytes()
            assert view.pandas_row_hash_bytes(view.column_names) == expected
            observed.append(view.num_rows)
    result = produce_pair_candidate_stream(lifecycle, prestate, sinks=(Sink(),))
    assert result.stats.accepted_pair_count == sum(observed) > 0


def test_v5_fingerprint_binds_policy_and_quote_metadata_identity(tmp_path):
    lifecycle, prestate = _inputs(replacements=1)
    store = build_pair_candidate_store(
        lifecycle,
        prestate,
        staging_path=tmp_path / "pairs.parquet",
    )
    frame = store.to_frame(
        include_derived=True,
        include_file_metadata=True,
    )
    original = pair_candidate_fingerprint(frame)
    altered = frame.copy()
    altered.attrs.update(frame.attrs)
    altered.attrs["pair_candidate_quote_metadata_hash"] = "f" * 64

    assert pair_candidate_fingerprint(altered) != original
    store.close()


def test_summary_retained_bytes_scale_with_unique_order_ids_not_edges():
    lifecycle, prestate = _inputs(replacements=1)
    recording = _RecordingSink()
    produce_pair_candidate_stream(lifecycle, prestate, sinks=(recording,))
    batch = recording.batches[0]
    assert recording.metadata is not None

    one = PairStreamSummarySink()
    one.begin(
        schema=PAIR_CANDIDATE_ARROW_SCHEMA_V5,
        metadata=recording.metadata,
    )
    one.consume(batch)
    one_bytes = one.retained_bytes()

    repeated = PairStreamSummarySink()
    repeated.begin(
        schema=PAIR_CANDIDATE_ARROW_SCHEMA_V5,
        metadata=recording.metadata,
    )
    for _ in range(100):
        repeated.consume(batch)

    assert repeated.retained_bytes() == one_bytes


def test_summary_can_skip_row_fingerprint_without_losing_identity_evidence():
    lifecycle, prestate = _inputs(replacements=2)
    summary = PairStreamSummarySink(compute_logical_fingerprint=False)

    stream = produce_pair_candidate_stream(
        lifecycle,
        prestate,
        sinks=(summary,),
        projected_columns=("replacement_order_id",),
    )
    result = stream.sink_results[0]

    assert result.logical_fingerprint is None
    assert result.replacement_order_ids.tolist() == [2, 3]
    assert result.stats.fingerprint_seconds == 0.0
    assert stream.telemetry.phase_seconds["pair_fingerprint"] == 0.0
    assert result.stats.arrow_bytes == (
        result.stats.candidate_row_count * 8
    )


def test_summary_can_skip_replacement_identity_collection():
    lifecycle, prestate = _inputs(replacements=2)
    summary = PairStreamSummarySink(
        compute_logical_fingerprint=False,
        collect_replacement_order_ids=False,
    )

    stream = produce_pair_candidate_stream(
        lifecycle,
        prestate,
        sinks=(summary,),
        projected_columns=("cancel_seq",),
    )
    result = stream.sink_results[0]

    assert result.logical_fingerprint is None
    assert result.replacement_order_ids.size == 0
    assert result.stats.candidate_row_count == 2
    assert result.stats.arrow_bytes == result.stats.candidate_row_count * 8


def test_group_prefiltered_audit_preserves_candidate_stream():
    lifecycle, prestate = _inputs(replacements=7)
    full_sink = _RecordingSink()
    fast_sink = _RecordingSink()
    config = PairCandidateBatchConfig(
        cancel_batch_size=1,
        max_pairs_per_batch=2,
        parquet_row_group_rows=2,
    )

    full = produce_pair_candidate_stream(
        lifecycle,
        prestate,
        sinks=(full_sink,),
        batch_config=config,
        full_enumeration_audit=True,
    )
    fast = produce_pair_candidate_stream(
        lifecycle,
        prestate,
        sinks=(fast_sink,),
        batch_config=config,
        full_enumeration_audit=False,
        candidate_batch_workers=2,
        candidate_batch_queue_depth=2,
    )

    assert pa.Table.from_batches(full_sink.batches).equals(
        pa.Table.from_batches(fast_sink.batches)
    )
    assert full.stats.candidate_row_count == fast.stats.candidate_row_count
    assert full_sink.metadata["pair_enumeration_audit_scope"] == "full_window_v1"
    assert (
        fast_sink.metadata["pair_enumeration_audit_scope"]
        == "group_prefiltered_v1"
    )
    assert fast_sink.metadata["pair_candidate_batch_workers"] == 2


def test_cancel_shards_form_an_exact_ordered_partition():
    lifecycle, prestate = _inputs(replacements=4)
    second_cancel = {
        "seq": 11,
        "ts": _ts(11),
        "qty": 100.0,
        "remaining_before": 100.0,
        "remaining_after": 0.0,
    }
    lifecycle.at[0, "cancel_events"] = [
        *lifecycle.at[0, "cancel_events"],
        second_cancel,
    ]
    prestate = pd.concat(
        [
            prestate,
            pd.DataFrame(
                [
                    {
                        "seq": 11,
                        "event_leg": "cancel",
                        "action_order_id": 1,
                        "spread_ticks_pre": 2.0 * RAW_UNITS_PER_TICK,
                    }
                ]
            ),
        ],
        ignore_index=True,
    )
    full_sink = _RecordingSink()
    full = produce_pair_candidate_stream(
        lifecycle,
        prestate,
        sinks=(full_sink,),
        full_enumeration_audit=False,
    )
    shard_sinks = [_RecordingSink(), _RecordingSink()]
    shards = [
        produce_pair_candidate_stream(
            lifecycle,
            prestate,
            sinks=(shard_sinks[index],),
            full_enumeration_audit=False,
            cancel_shard_index=index,
            cancel_shard_count=2,
        )
        for index in range(2)
    ]

    assert pa.Table.from_batches(full_sink.batches).equals(
        pa.Table.from_batches(
            [batch for sink in shard_sinks for batch in sink.batches]
        )
    )
    assert full.stats.candidate_row_count == sum(
        shard.stats.candidate_row_count for shard in shards
    )


def test_interleaved_cancel_shards_form_an_exact_partition():
    lifecycle, prestate = _inputs(replacements=4)
    for sequence in (11, 12):
        lifecycle.at[0, "cancel_events"] = [
            *lifecycle.at[0, "cancel_events"],
            {
                "seq": sequence,
                "ts": _ts(sequence),
                "qty": 100.0,
                "remaining_before": 100.0,
                "remaining_after": 0.0,
            },
        ]
        prestate = pd.concat(
            [
                prestate,
                pd.DataFrame(
                    [
                        {
                            "seq": sequence,
                            "event_leg": "cancel",
                            "action_order_id": 1,
                            "spread_ticks_pre": 2.0 * RAW_UNITS_PER_TICK,
                        }
                    ]
                ),
            ],
            ignore_index=True,
        )
    full_sink = _RecordingSink()
    full = produce_pair_candidate_stream(
        lifecycle,
        prestate,
        sinks=(full_sink,),
        full_enumeration_audit=False,
    )
    shard_sinks = [_RecordingSink(), _RecordingSink()]
    shards = [
        produce_pair_candidate_stream(
            lifecycle,
            prestate,
            sinks=(shard_sinks[index],),
            full_enumeration_audit=False,
            cancel_shard_index=index,
            cancel_shard_count=2,
            cancel_shard_mode="interleaved",
        )
        for index in range(2)
    ]
    sort_keys = [
        ("cancel_seq", "ascending"),
        ("replacement_submit_seq", "ascending"),
    ]
    expected = pa.Table.from_batches(full_sink.batches).sort_by(sort_keys)
    actual = pa.Table.from_batches(
        [batch for sink in shard_sinks for batch in sink.batches]
    ).sort_by(sort_keys)

    assert expected.equals(actual)
    assert full.stats.candidate_row_count == sum(
        shard.stats.candidate_row_count for shard in shards
    )
    assert all(
        sink.metadata["pair_cancel_shard_mode"] == "interleaved"
        for sink in shard_sinks
    )


def test_summary_abort_clears_mutable_state():
    lifecycle, prestate = _inputs(replacements=1)
    recording = _RecordingSink()
    produce_pair_candidate_stream(lifecycle, prestate, sinks=(recording,))
    summary = PairStreamSummarySink()
    assert recording.metadata is not None
    summary.begin(
        schema=PAIR_CANDIDATE_ARROW_SCHEMA_V5,
        metadata=recording.metadata,
    )
    summary.consume(recording.batches[0])

    summary.abort(RuntimeError("synthetic"))

    assert summary.retained_bytes() == 0
    assert summary.result is None


def test_reduced_source_exposes_only_summary_contract(tmp_path):
    lifecycle, prestate = _inputs()
    sink = PairStreamSummarySink()
    stream = produce_pair_candidate_stream(lifecycle, prestate, sinks=(sink,))
    summary = stream.sink_results[0]
    source = ReducedPairCandidateSource(
        summary=summary,
        _pair_scoring_mode="stream",
        _pair_reduction_result={"synthetic": True},
    )

    assert source.stats == stream.stats
    assert source.replacement_order_ids().tolist() == [2, 3, 4, 5, 6, 7, 8]
    returned = source.replacement_order_ids()
    returned[0] = -1
    assert source.replacement_order_ids()[0] == 2
    assert source.empty is False
    assert source.logical_fingerprint == summary.logical_fingerprint
    with pytest.raises(RuntimeError, match="non-materialized pair source"):
        next(source.iter_record_batches())
    with pytest.raises(RuntimeError, match="non-materialized pair source"):
        next(source.iter_frames())
    with pytest.raises(RuntimeError, match="non-materialized pair source"):
        source.to_frame()
    assert not list(tmp_path.iterdir())
