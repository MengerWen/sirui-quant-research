from __future__ import annotations

from dataclasses import fields
import gc
from pathlib import Path
from typing import Mapping
import weakref

import pandas as pd
from pandas.testing import assert_frame_equal
import pyarrow as pa
import pytest

from algobench.formal_pair_stream import (
    PairCandidateSink,
    ParquetPairCandidateSink,
    produce_pair_candidate_stream,
)
from algobench.formal_pairing import (
    PairCandidateBatchConfig,
    PairCandidateBuildStats,
    build_pair_candidate_store,
    pair_candidate_fingerprint,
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

    def finish(self, *, stats: PairCandidateBuildStats, summary=None) -> object:
        del summary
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
    def finish(self, *, stats: PairCandidateBuildStats, summary=None) -> object:
        del stats, summary
        raise RuntimeError("finish failed")


class _RejectPythonReplacementCollection:
    def update(self, values) -> None:
        del values
        raise AssertionError("replacement IDs must not be collected row by row in a sink")


class _WeakBatchSink(_RecordingSink):
    def __init__(self) -> None:
        super().__init__()
        self.batches = []
        self.references = []

    def consume(self, batch: pa.RecordBatch) -> None:
        self.references.append(weakref.ref(batch))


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


def test_summary_only_stream_does_not_require_a_business_sink():
    lifecycle, prestate = _inputs()

    result = produce_pair_candidate_stream(lifecycle, prestate, sinks=())

    assert result.store is None
    assert result.sink_results == ()
    assert result.summary.stats.candidate_row_count == 7
    assert result.summary.replacement_order_ids.tolist() == list(range(2, 9))
    assert result.summary.retained_bytes() <= (
        result.summary.stats.order_count * 8
        + len(result.summary.logical_fingerprint.encode("utf-8"))
    )


def test_no_parquet_stream_releases_every_arrow_batch_reference():
    lifecycle, prestate = _inputs(replacements=20)
    sink = _WeakBatchSink()

    result = produce_pair_candidate_stream(
        lifecycle,
        prestate,
        sinks=(sink,),
        batch_config=PairCandidateBatchConfig(max_pairs_per_batch=2),
    )
    gc.collect()

    assert result.store is None
    assert sink.references
    assert all(reference() is None for reference in sink.references)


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
    assert streamed.stats.replacement_id_collect_seconds >= 0.0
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


def test_producer_collects_replacement_ids_once_without_sink_row_iteration(tmp_path):
    lifecycle, prestate = _inputs(replacements=7)
    config = PairCandidateBatchConfig(
        cancel_batch_size=1,
        max_pairs_per_batch=2,
        parquet_row_group_rows=2,
    )
    parquet = ParquetPairCandidateSink(
        target=tmp_path / "pairs.parquet",
        batch_config=config,
    )
    # This is the legacy per-batch Python set path.  Keeping the tripwire on
    # the sink makes the test fail if it is ever reintroduced.
    parquet._replacement_order_ids = _RejectPythonReplacementCollection()  # type: ignore[attr-defined]

    result = produce_pair_candidate_stream(
        lifecycle,
        prestate,
        sinks=(parquet,),
        batch_config=config,
    )
    store = result.sink_results[0]

    expected = list(range(2, 9))
    assert result.summary.replacement_order_ids.tolist() == expected
    assert store.replacement_order_ids().tolist() == expected
    assert result.summary.logical_fingerprint == store._logical_fingerprint
    assert result.summary.logical_fingerprint == pair_candidate_fingerprint(store)
