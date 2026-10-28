from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import pickle
import threading
from types import SimpleNamespace

import pytest

from snapshot.resource_ledger import ResourceLedger
from snapshot.scheduler import ConsumerOutput
from algobench import formal_factor_native_execution as module
from algobench.formal_pair_native import PairNativeExecution, current_pair_native_execution, pair_native_execution


def resources():
    result = json.loads((Path(__file__).parents[1]/'configs/szse_model328_resources_speed_v5.json').read_text())
    result['native_pair_engine'] = dict(enabled=True, fused_stock=True, build_manifest='/build/BUILD.json',
        threads=16, maximum_state_bytes=1600, root_state_bytes=400, partition_state_bytes=100,
        finalization_state_bytes=800, maximum_workspace_bytes=50, parent_memory_bytes=1400)
    return result


def test_parent_memory_and_extra_threads_contend_in_one_ledger(tmp_path):
    ledger = ResourceLedger(str(tmp_path/'ledger'), 4, 5000)
    ready, release = threading.Event(), threading.Event()
    def stock():
        ready.set()
        assert release.wait(3)
    with ThreadPoolExecutor(max_workers=4) as executor:
        pool = module.NativeFactorCompute(executor, workers=4, memory_bytes=5000,
            resource_ledger=ledger, native_parent_bytes=1400)
        first = pool.try_submit(100, stock)
        assert ready.wait(2)
        assert ledger.snapshot()['active_slots'] == 1
        assert ledger.snapshot()['reserved_bytes'] == 1500
        children = ledger.acquire(3, 900, label='native partitions')
        assert children is not None
        assert pool.try_submit(100, stock) is None
        assert ledger.acquire(1, label='parser') is None
        children.release()
        release.set()
        first.result(timeout=2)
    assert ledger.snapshot()['active_slots'] == ledger.snapshot()['reserved_bytes'] == 0


@pytest.mark.parametrize('change', [
    {'parent_memory_bytes':1399}, {'fused_stock':False}, {'ledger':object()},
])
def test_incomplete_or_external_resource_reservations_fail(change):
    config = resources()
    config['native_pair_engine'].update(change)
    with pytest.raises((ValueError, TypeError)):
        module.native_factor_settings(config)


def test_native_cannot_overlap_other_pair_engines():
    config = resources()
    config['production_pair_sharding']['enabled'] = True
    with pytest.raises(ValueError, match='exclusive'):
        module.native_factor_settings(config)


def test_consumer_restores_serialized_native_context_in_worker(monkeypatch, tmp_path):
    from algobench.formal.panel import FormalPanelConsumer
    monkeypatch.setattr(FormalPanelConsumer, '_consume', lambda self,item:
        ConsumerOutput(payload={'native':current_pair_native_execution()}))
    native = PairNativeExecution(enabled=True, build_manifest='/build/BUILD.json', fused_stock=True, threads=4)
    with pair_native_execution(native):
        consumer = FormalPanelConsumer(cfg=None, output_root=tmp_path/'output',
            derived_scratch_root=tmp_path/'scratch', derived_run_id='native-worker')
    restored = pickle.loads(pickle.dumps(consumer))
    assert current_pair_native_execution().enabled is False
    result = restored(SimpleNamespace(date='2026-03-19',code='000988',input_rows=100))
    assert result.payload['native'] == native
    assert current_pair_native_execution().enabled is False


def test_build_identity_changes_business_identity(tmp_path, monkeypatch):
    from algobench import formal_factor_performance_contract as contract
    monkeypatch.setattr(contract.subprocess, 'check_output', lambda *a,**k:b'')
    identity = {'source_sha256':'source', 'library_sha256':'library', 'flags':['frozen']}
    monkeypatch.setattr(module, 'NativePairLibrary', lambda path:SimpleNamespace(identity=dict(identity)))
    config = resources()
    first = contract.business_code_identity(tmp_path, config)
    identity['library_sha256'] = 'different-library'
    second = contract.business_code_identity(tmp_path, config)
    assert first['sha256'] != second['sha256']
    assert module.native_factor_identity({}) is None
    assert set(contract.business_code_identity(tmp_path)) == {'files','sha256'}
