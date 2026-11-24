"""Execution-only admission for bounded production cancellation shards."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, asdict
import math


BBO_INTERVAL_BACKENDS = ('interval_graph', 'interval_csr', 'interval_pruned', 'interval_striped')
BBO_BOUNDED_BATCH_BACKENDS = (*BBO_INTERVAL_BACKENDS, 'interval_clock')
BBO_DIAGNOSTIC_BACKENDS = ('range_index', 'native_graph', 'replacement_overlap', 'coverage_graph', 'packed_slots',
                           *BBO_BOUNDED_BATCH_BACKENDS)


@dataclass(frozen=True)
class PairShardExecution:
    enabled: bool = False
    max_shards: int = 15
    minimum_input_rows: int = 250_000
    minimum_candidate_pairs: int = 100_000_000
    target_pairs_per_shard: int = 100_000_000
    memory_mib_per_shard: int = 3072
    memory_bytes_per_input_row: int = 15000
    memory_reserve_mib: int = 10240
    admission_wait_seconds: int = 30
    serialize_heavy_stocks: bool = False
    bbo_side_partition_minimum_pairs: int = 0
    bbo_parallel_specifications: bool = False
    bbo_native_build_manifest: str | None = None
    bbo_shared_sparse_assignment: bool = False
    bbo_checkpoint_root: str | None = None
    bbo_checkpoint_scratch: str | None = None
    bbo_checkpoint_contract: str | None = None
    bbo_diagnostic_backend: str = 'range_index'
    bbo_first_batch_diagnostic: bool = False
    bbo_diagnostic_target: str | None = None
    bbo_diagnostic_rows: int | None = None
    bbo_diagnostic_replacements: int | None = None
    bbo_diagnostic_batch_count: int = 1
    bbo_diagnostic_cancel_start_percent: int | None = None
    bbo_action_coverage: dict | None = None
    ledger: object = None
    input_rows: int = 0

    def __post_init__(self):
        if type(self.enabled) is not bool:
            raise ValueError('pair sharding enabled must be boolean')
        if type(self.serialize_heavy_stocks) is not bool:
            raise ValueError('heavy stock serialization must be boolean')
        if type(self.bbo_first_batch_diagnostic) is not bool or type(self.bbo_parallel_specifications) is not bool:
            raise ValueError('BBO execution switches must be boolean')
        if self.bbo_native_build_manifest is not None and (not isinstance(self.bbo_native_build_manifest,str) or not self.bbo_native_build_manifest):
            raise ValueError('BBO native execution requires a build manifest path')
        if (type(self.bbo_shared_sparse_assignment) is not bool or
                self.bbo_shared_sparse_assignment and not self.bbo_native_build_manifest):
            raise ValueError('BBO shared sparse assignment requires the native graph build')
        if self.bbo_diagnostic_backend not in BBO_DIAGNOSTIC_BACKENDS:
            raise ValueError('unknown BBO diagnostic backend')
        if self.bbo_diagnostic_target is not None and (
                not self.bbo_first_batch_diagnostic or self.bbo_diagnostic_target not in
                ('own-buy', 'own-sell', 'opposite-buy', 'opposite-sell')):
            raise ValueError('BBO diagnostic target requires a named first-batch quote side')
        if self.bbo_diagnostic_rows is not None and (not self.bbo_first_batch_diagnostic
                or type(self.bbo_diagnostic_rows) is not int or not 1 <= self.bbo_diagnostic_rows <= 250_000):
            raise ValueError('BBO diagnostic row limit requires one through 250000 first-batch rows')
        percent = self.bbo_diagnostic_cancel_start_percent
        if percent is not None and (not self.bbo_first_batch_diagnostic or self.bbo_diagnostic_target is None
                or type(percent) is not int or not 0 <= percent < 100):
            raise ValueError('BBO cancel offset requires a named diagnostic side and an integer percent from 0 to 99')
        if self.bbo_action_coverage is not None and (not self.bbo_first_batch_diagnostic
                or self.bbo_diagnostic_backend not in ('replacement_overlap','coverage_graph')):
            raise ValueError('BBO action coverage requires a first-batch coverage diagnostic')
        checkpoint=(self.bbo_checkpoint_root,self.bbo_checkpoint_scratch,self.bbo_checkpoint_contract)
        if any(value is not None for value in checkpoint) and not all(isinstance(value,str) and value for value in checkpoint):
            raise ValueError('BBO checkpoint requires result root, local scratch and frozen contract together')
        if (self.bbo_first_batch_diagnostic and self.bbo_diagnostic_backend in
                ('native_graph', 'coverage_graph', 'packed_slots', *BBO_INTERVAL_BACKENDS)
                and not self.bbo_native_build_manifest):
            raise ValueError('BBO native diagnostic requires a build manifest')
        if self.bbo_diagnostic_backend in BBO_BOUNDED_BATCH_BACKENDS and (
                not self.bbo_first_batch_diagnostic or self.bbo_diagnostic_target is None
                or self.bbo_diagnostic_rows is None or self.bbo_diagnostic_rows > 50_000):
            raise ValueError('BBO interval diagnostic requires one named side and up to 50000 candidate rows')
        replacements = self.bbo_diagnostic_replacements
        if replacements is not None and (self.bbo_diagnostic_backend not in BBO_INTERVAL_BACKENDS
                or type(replacements) is not int or not 1 <= replacements <= self.bbo_diagnostic_rows):
            raise ValueError('BBO replacement sample must be inside the candidate row budget of an interval graph diagnostic')
        if (type(self.bbo_diagnostic_batch_count) is not int or not 1 <= self.bbo_diagnostic_batch_count <= 3
                or self.bbo_diagnostic_batch_count > 1 and self.bbo_diagnostic_backend not in BBO_BOUNDED_BATCH_BACKENDS):
            raise ValueError('only interval graph diagnostics accept up to three input batches')
        if self.bbo_diagnostic_backend == 'coverage_graph' and self.bbo_action_coverage is None:
            raise ValueError('BBO graph coverage diagnostic requires an action coverage library')
        for name in ('max_shards', 'minimum_input_rows', 'minimum_candidate_pairs',
                     'target_pairs_per_shard', 'memory_mib_per_shard', 'memory_bytes_per_input_row',
                     'memory_reserve_mib', 'admission_wait_seconds'):
            if type(getattr(self, name)) is not int or getattr(self, name) < 1:
                raise ValueError('pair sharding limits must be positive integers')
        if not 2 <= self.max_shards <= 15:
            raise ValueError('production shards reserve one parent CPU within sixteen cores')
        if self.memory_mib_per_shard > 80*1024 or self.memory_reserve_mib > 100*1024:
            raise ValueError('pair sharding memory limits exceed the 100 GiB scope')
        if self.admission_wait_seconds > 60:
            raise ValueError('pair shard admission may wait at most sixty seconds')
        if type(self.bbo_side_partition_minimum_pairs) is not int or self.bbo_side_partition_minimum_pairs < 0:
            raise ValueError('BBO side partition threshold must be a nonnegative integer')

    def requested_shards(self, estimated_pairs):
        if (not self.enabled or self.input_rows < self.minimum_input_rows
                or estimated_pairs < self.minimum_candidate_pairs):
            return 0
        return min(self.max_shards, max(2, math.ceil(estimated_pairs/self.target_pairs_per_shard)))

    def shard_memory_bytes(self):
        return max(self.memory_mib_per_shard*1024**2, self.input_rows*self.memory_bytes_per_input_row)

    def metadata(self):
        return {name:value for name, value in asdict(self).items() if name not in {'ledger', 'input_rows'}}


_ACTIVE = ContextVar('production_pair_shards', default=None)


def current_pair_shard_execution():
    return _ACTIVE.get() or PairShardExecution()


@contextmanager
def pair_shard_execution(settings):
    token = _ACTIVE.set(settings)
    try:
        yield
    finally:
        _ACTIVE.reset(token)
