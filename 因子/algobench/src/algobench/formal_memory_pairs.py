"""有界内存中的既有候选列存，不创建候选明细文件。"""
from pathlib import Path

from .formal_pairing import (
    PairCandidateStore, PAIR_CANDIDATE_BASE_COLUMNS, PAIR_CANDIDATE_DERIVED_COLUMNS,
    derive_pair_candidate_columns, _project_v2_record_batch,
)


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

    def __init__(self, maximum_bytes=512 * 1024**2):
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
