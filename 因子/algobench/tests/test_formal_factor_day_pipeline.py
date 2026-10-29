from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from algobench import formal_factor_day_pipeline as module


def fixture(tmp_path, monkeypatch, *, fail=False, sharding=False,
            resources_name='szse_model328_resources_v1.json'):
    import algobench.formal_raw_bank_startup as startup
    monkeypatch.setattr(startup, 'prepare_worker_parameter_preload', lambda path: None)
    resources=json.loads((Path(__file__).parents[1]/'configs'/resources_name).read_text(encoding='utf-8'))
    resources['production_pair_sharding']['enabled']=sharding
    events=[];saved={};receipts={};second=threading.Event();failed=threading.Event()
    class Monitor:
        def __init__(self,*a):pass
        def start(self):events.append('monitor_start');return self
        def close(self):events.append('monitor_close');return {'peak_bytes':10}
    def pool(**kwargs):events.append(('pool',kwargs));return ThreadPoolExecutor(**kwargs)
    monkeypatch.setattr(module,'HotStagingMonitor',Monitor)
    monkeypatch.setattr(module,'raw_bank_scheduler_factory',lambda:lambda settings:SimpleNamespace(compute_executor_factory=pool))
    monkeypatch.setattr(module,'close_idle_raw_bank_workers',lambda:events.append('worker_close'))
    def adapters(args,*unused):
        args._model_sources=SimpleNamespace(close=lambda:{'borrowed_monitor':True})
        return args
    monkeypatch.setattr(module,'source_adapters',adapters)
    def complete(store,args,day,source,attempt):
        if source==module.SOURCES[0]:
            args.streaming_tail(day)
            if day=='2024-12-30':
                assert second.wait(2)
                if fail:
                    failed.set()
                    raise ValueError('D7 source mismatch')
            else:
                second.set()
                if fail:assert failed.wait(2)
        receipts[day,source]={'source':source}
    store=SimpleNamespace(root=tmp_path/'bank',load=lambda day,source:receipts.get((day,source)),
        write_json=lambda path,value:saved.__setitem__(str(path),copy.deepcopy(value)))
    preflight=tmp_path/'inputs.json'
    preflight.write_text(json.dumps(dict(fixed_inputs=dict(runtime=dict(path='frozen-runtime.json')))))
    args=SimpleNamespace(hot_root=tmp_path/'hot',attempt='r01',input_preflight=preflight)
    stream=module.collect_factor_days(args,{'resource_configs':resources},{},store,
        ['2024-12-30','2024-12-31','2025-01-02'],admit=lambda day:events.append(('admit',day)),
        counters=lambda:{'cpu_seconds':1},complete_source=complete)
    return stream,events,saved,receipts


def test_source_overlap_has_one_pool_monitor_and_canonical_delivery(tmp_path,monkeypatch):
    stream,events,saved,receipts=fixture(tmp_path,monkeypatch)
    rows=list(stream)
    assert [row.day for row in rows]==['2024-12-30','2024-12-31','2025-01-02']
    assert len(receipts)==3*len(module.SOURCES)
    assert events.count('monitor_start')==events.count('monitor_close')==events.count('worker_close')==1
    assert [e for e in events if isinstance(e,tuple) and e[0]=='pool']==[('pool',{'max_workers':16})]
    record=saved['production_pipeline.json']
    assert record['peak_days']==2 and record['unsigned_dates']==[]
    assert record['compute']['workers']==16 and record['compute']['active_tasks']==0


def test_candidate_resources_bind_the_durable_source_backlog(tmp_path, monkeypatch):
    stream, events, saved, receipts = fixture(tmp_path, monkeypatch,
        resources_name='szse_model328_resources_speed_v7.json')
    assert len(list(stream)) == 3
    assert saved['production_pipeline.json']['unsigned_backlog'] == 64
    assert saved['production_pipeline.json']['unsigned_dates'] == []


def test_d7_keeps_unsigned_prefixes_and_stops_third_date(tmp_path,monkeypatch):
    stream,events,saved,receipts=fixture(tmp_path,monkeypatch,fail=True)
    with pytest.raises(ValueError,match='D7'):
        list(stream)
    record=saved['production_pipeline.json']
    assert record['dispatched_dates']==['2024-12-30','2024-12-31']
    assert [row['item'] for row in record['unsigned_dates']]==record['dispatched_dates']
    assert all(row['requires_signed_inventory'] for row in record['unsigned_dates'])
    assert all('r01' in row['raw_bank_prefix'] for row in record['unsigned_dates'])


def test_signing_failure_records_computed_current_day(tmp_path,monkeypatch):
    stream,events,saved,receipts=fixture(tmp_path,monkeypatch)
    assert next(stream).day=='2024-12-30'
    stream.close()
    record=saved['production_pipeline.json']
    assert record['delivered_dates']==[]
    assert record['unsigned_dates'][0]['item']=='2024-12-30'


def test_cleanup_failure_is_recorded_and_does_not_mask_d7(tmp_path,monkeypatch):
    stream,events,saved,receipts=fixture(tmp_path,monkeypatch,fail=True)
    def broken():raise RuntimeError('worker still owns a descriptor')
    monkeypatch.setattr(module,'close_idle_raw_bank_workers',broken)
    with pytest.raises(ValueError,match='D7'):
        list(stream)
    assert saved['production_pipeline.json']['cleanup_errors'][0]['type']=='RuntimeError'


def test_each_pipeline_owns_a_fresh_ledger_after_interrupted_reservations(tmp_path,monkeypatch):
    first=list(fixture(tmp_path,monkeypatch,sharding=True)[0])
    prior=first[0].shared_compute.resource_ledger
    held=prior.acquire(prior.workers,prior.memory_bytes,label='interrupted execution')
    assert held is not None
    try:
        second=list(fixture(tmp_path,monkeypatch,sharding=True)[0])
        current=second[0].shared_compute.resource_ledger
        assert current.path != prior.path
        assert all(row.shared_compute.resource_ledger is current for row in second)
        assert current.snapshot()['active_slots']==0
        assert prior.snapshot()['active_slots']==prior.workers
    finally:
        held.release()


def test_full_compute_budget_is_explicit_and_requires_shared_admission(tmp_path):
    resources=json.loads((Path(__file__).parents[1]/'configs/szse_model328_resources_speed_v5.json').read_text(encoding='utf-8'))
    assert module.resource_settings(resources).compute_workers == 16
    target = resources['streaming_day_bucket_bytes']
    assert resources['derived_bucket_count'] > 2 * resources['hot_derived_limit_bytes'] / target + 1
    resources['shared_compute_budget'] = False
    with pytest.raises(ValueError, match='sixteen-core'):
        module.resource_settings(resources)
