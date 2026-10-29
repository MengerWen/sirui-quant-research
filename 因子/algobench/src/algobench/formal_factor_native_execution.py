"""Native factor execution with parent and child memory in one compute ledger."""
from dataclasses import fields, replace

from snapshot.day_pipeline import SharedCompute

from .formal_pair_native import PairNativeExecution, NativePairLibrary


def native_factor_settings(resources, *, ledger=None):
    config = dict(resources.get('native_pair_engine', {}))
    if 'ledger' in config:
        raise ValueError('native factor ledger belongs to the day pipeline')
    parent_bytes = config.pop('parent_memory_bytes', 0)
    if type(parent_bytes) is not int or parent_bytes < 0:
        raise ValueError('native factor parent memory must be a nonnegative integer')
    settings = PairNativeExecution(**config)
    if settings.enabled and settings.production_algorithms:
        if (not resources.get('shared_compute_budget',False)
                or resources.get('pair_batch_workers',1) != 1
                or resources.get('production_pair_sharding',{}).get('enabled',False)
                or parent_bytes):
            raise ValueError('production native pairs require one shared worker stream without fused parent reservations')
        return replace(settings,ledger=ledger), 0
    if settings.enabled:
        if (not settings.fused_stock or not resources.get('shared_compute_budget', False)
                or resources.get('pair_batch_workers', 1) != 1
                or resources.get('production_pair_sharding', {}).get('enabled', False)):
            raise ValueError('native factors require fused execution and an exclusive shared compute ledger')
        root = settings.root_state_bytes or settings.maximum_state_bytes // 4
        partition = settings.partition_state_bytes or (settings.maximum_state_bytes-root)//settings.threads
        final = settings.finalization_state_bytes or root
        # Root and exported graphs may coexist; the first partition and borrowed
        # response/BBO indices belong to the parent, not its extra thread leases.
        required = root + partition + final + 2*settings.maximum_workspace_bytes
        if parent_bytes < required:
            raise ValueError('native factor parent memory omits root, first partition or final graph copies')
        budget = resources['scheduler']['streaming_memory_budget_bytes']
        if parent_bytes >= budget:
            raise ValueError('native factor parent leaves no shared memory for stock inputs')
    return replace(settings, ledger=ledger), parent_bytes


def native_factor_identity(resources):
    settings, parent_bytes = native_factor_settings(resources)
    if not settings.enabled:
        return None
    identity = native_pair_metadata(settings)
    execution = identity['execution']
    execution['parent_memory_bytes'] = parent_bytes
    return identity


def native_pair_metadata(settings):
    if not settings.enabled:
        return None
    execution = {field.name:getattr(settings, field.name) for field in fields(settings) if field.name != 'ledger'}
    return dict(execution=execution, build=NativePairLibrary(settings.build_manifest).identity)


class NativeFactorCompute(SharedCompute):
    """Reuse stock admission and callbacks while accounting for native parent state."""
    def __init__(self, *args, native_parent_bytes, **kwargs):
        super().__init__(*args, **kwargs)
        if (self.resource_ledger is None or type(native_parent_bytes) is not int
                or not 0 < native_parent_bytes < self.memory_bytes):
            raise ValueError('native factor compute requires parent memory in the shared ledger')
        self.native_parent_bytes = native_parent_bytes

    def try_submit(self, size, fn, /, *args, **kwargs):
        return super().try_submit(size+self.native_parent_bytes, fn, *args, **kwargs)

    def snapshot(self):
        return dict(super().snapshot(), native_parent_bytes_per_stock=self.native_parent_bytes)
