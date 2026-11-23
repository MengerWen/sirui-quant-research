"""有界内存中的既有候选列存，不创建候选明细文件。"""
from pathlib import Path
from dataclasses import fields, replace
from time import perf_counter

import pyarrow as pa

from .formal_pairing import (
    PairCandidateStore, PAIR_CANDIDATE_BASE_COLUMNS, PAIR_CANDIDATE_DERIVED_COLUMNS,
    derive_pair_candidate_columns, _project_v2_record_batch,
    PairCandidateBatchView, PAIR_CANDIDATE_ARROW_SCHEMA_V5,
)


class CurrentRunPairReplay:
    """同一不可变输入所有者内，交接已验收候选；预算不足则完整重算。"""

    _pair_sink_kind = 'candidate_memory_replay'

    def __init__(self, owner, *, window, quote, columns, budget, capture_candidates=True):
        self.owner, self.window_hash, self.quote_hash = owner, window.spec_hash, quote.metadata_hash
        self.columns, self.budget = tuple(columns), budget
        self.capture_candidates = capture_candidates
        self.views, self.byte_count = [], 0
        self.ready, self.overflowed = False, False
        self.canonical_events = self.prepared_inputs = None
        self.source_frames = (owner.events, owner.lifecycle, owner.event_prestate)

    def require_owner(self, owner, *, window, quote):
        if (owner is not self.owner or window.spec_hash != self.window_hash
                or quote.metadata_hash != self.quote_hash
                or any(a is not b for a, b in zip(self.source_frames,
                    (owner.events, owner.lifecycle, owner.event_prestate)))):
            raise ValueError('candidate replay requires the original current-run input')

    def begin(self, *, schema, metadata):
        if hasattr(self, 'metadata'):
            raise RuntimeError('candidate capture has already begun')
        if not set(self.columns).issubset(schema.names):
            raise ValueError('candidate capture is missing required replay columns')
        self.metadata = dict(metadata)

    def consume_view(self, view):
        if self.overflowed or not self.capture_candidates:
            return
        arrays = {name: view.array(name) for name in self.columns}
        size = int(sum(array.nbytes for array in arrays.values()))
        if not self.budget.reserve(size):
            self.close()
            self.overflowed = True
            return
        self.byte_count += size
        self.views.append(PairCandidateBatchView.from_arrays(arrays, metadata=self.metadata))

    def consume(self, batch):
        self.consume_view(PairCandidateBatchView.create(batch, metadata=self.metadata))

    def finish(self, *, stats):
        self.stats = stats
        self.ready = self.capture_candidates and not self.overflowed
        if self.ready and sum(view.num_rows for view in self.views) != stats.candidate_row_count:
            raise ValueError('candidate replay inventory differs from accepted stream')

    def abort(self, exc):
        self.close()

    def close(self):
        self.views.clear()
        self.budget.release(self.byte_count)
        self.byte_count = 0
        self.ready = False
        self.canonical_events = self.prepared_inputs = None

    def replay(self, *, sinks, lifecycle, event_prestate, gate, quote, date, code,
               cancel_shard_index, cancel_shard_count, cancel_shard_mode, projected_columns):
        from .formal_pair_stream import (
            _PairSinkDispatcher, PairCandidateStreamResult, PairStreamTelemetry,
            PAIR_STREAM_TELEMETRY_PHASES,
        )
        if not self.ready or lifecycle is not self.source_frames[1] or event_prestate is not self.source_frames[2]:
            raise ValueError('candidate replay requires a complete original stock stream')
        expected = dict(date=date, code=code, candidate_gate_config_hash=gate.config_hash,
            quote_metadata_hash=quote.metadata_hash, pair_cancel_shard_index=cancel_shard_index,
            pair_cancel_shard_count=cancel_shard_count, pair_cancel_shard_mode=cancel_shard_mode,
            factor_window_spec_hash=lifecycle.attrs.get('factor_window_spec_hash', ''))
        if any(self.metadata.get(key) != value for key, value in expected.items()):
            raise ValueError('candidate replay contract differs from producer')
        if projected_columns is None or not set(projected_columns).issubset(self.columns):
            raise ValueError('candidate replay projection exceeds captured fields')
        started = perf_counter()
        dispatcher = _PairSinkDispatcher(sinks, telemetry_enabled=True)
        schema = pa.schema([PAIR_CANDIDATE_ARROW_SCHEMA_V5.field(name) for name in self.columns])
        try:
            dispatcher.begin(schema=schema, metadata=self.metadata)
            dispatch = sum(dispatcher.consume_view(view) for view in self.views)
            timings = {field.name: 0. for field in fields(self.stats) if field.name.endswith('_seconds')}
            stats = replace(self.stats, **{**timings, 'build_seconds': perf_counter()-started,
                'dispatch_seconds': dispatch})
            results, finish = dispatcher.finish(stats=stats)
            stats = replace(stats, build_seconds=perf_counter()-started, sink_finish_seconds=finish)
            phases = dict.fromkeys(PAIR_STREAM_TELEMETRY_PHASES, 0.)
            phases.update(pair_dispatch_total=dispatch, pair_sink_finish=finish)
            telemetry = PairStreamTelemetry(True, phases, dispatcher.telemetry(), {})
            return PairCandidateStreamResult(stats, results, telemetry)
        except BaseException as error:
            dispatcher.abort(error)
            raise


class MemoryPairCandidateStore(PairCandidateStore):
    def __init__(self, batches, *, stats, metadata):
        self.batches = tuple(batches)
        self.stats = stats
        self.date = str(metadata['date'])
        self.code = str(metadata['code'])
        self.schema_version = str(metadata['schema_version'])
        self.batch_size = 250000
        self.path = Path('memory-only-pair-candidates')
        self._closed = False
        self._owns_path = False
        self._metadata = dict(metadata)
        self._replacement_order_ids = None
        self._artifact_root = self._generation_id = None
        self._logical_fingerprint = self._pair_reduction_result = None
        self._pair_scoring_mode = 'store'
        self._stream_telemetry = {}
        if sum(b.num_rows for b in self.batches) != stats.candidate_row_count:
            raise ValueError('memory pair inventory differs from producer statistics')

    def iter_record_batches(self, *, columns=None, batch_size=None, phase_sink=None):
        self._ensure_open()
        requested = tuple(columns) if columns is not None else PAIR_CANDIDATE_BASE_COLUMNS
        needed = tuple(c for c in requested if c in PAIR_CANDIDATE_DERIVED_COLUMNS)
        for batch in self.batches:
            derived = derive_pair_candidate_columns(batch, columns=needed) if needed else {}
            projected = _project_v2_record_batch(batch, requested=requested,
                derived=derived, metadata=self._metadata)
            size = batch_size or self.batch_size
            for offset in range(0, projected.num_rows, size):
                yield projected.slice(offset, size)

    def close(self, *, remove_owned_staging=True):
        self.batches = ()
        self._closed = True


class MemoryPairCandidateSink:
    _pair_sink_kind = 'bounded_memory'

    def __init__(self, maximum_bytes=2 * 1024**3):
        self.maximum_bytes = maximum_bytes
        self.batches, self.byte_count = [], 0

    def begin(self, *, schema, metadata):
        self.metadata = dict(metadata)

    def consume(self, batch):
        self.byte_count += batch.nbytes
        if self.byte_count > self.maximum_bytes:
            raise MemoryError('stock-local memory pair budget exceeded; no candidate rows persisted')
        self.batches.append(batch)

    def finish(self, *, stats):
        value = MemoryPairCandidateStore(self.batches, stats=stats, metadata=self.metadata)
        self.batches = []
        return value

    def abort(self, exc):
        self.batches = []
