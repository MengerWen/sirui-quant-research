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
    ParquetPairCandidateSink,
    produce_pair_candidate_stream,
)
from algobench.formal_pairing import (
    PairCandidateBatchConfig,
    PairCandidateBuildStats,
    build_pair_candidate_store,
)


DAY = "2024-01-02"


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
                "submit_price_tick": 100.0,
                "submit_qty": 100.0,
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
                    "submit_price_tick": 100.0 + order_id,
                    "submit_qty": 50.0 + order_id,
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
                "spread_ticks_pre": 2.0,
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
