import pickle
from types import SimpleNamespace

import pytest
from snapshot.scheduler import ConsumerOutput
from algobench.formal_source_cpu import SourceCpuConsumer, worker_cpu_summary


class Echo:
    profile_code = '000001'
    def __call__(self, item):
        return ConsumerOutput(payload=item)


@pytest.mark.parametrize('payload', [{'value':2**60+1}, ({'value':-0.}, {'count':7}, {'input_rows':2})])
def test_consumer_cpu_measurement_preserves_payload_and_pickle_protocol(payload):
    wrapper = pickle.loads(pickle.dumps(SourceCpuConsumer(Echo())))
    assert wrapper.profile_code == '000001'
    result = wrapper(payload)
    metrics = result.payload if isinstance(result.payload, dict) else result.payload[2]
    record = metrics['source_worker_cpu']
    assert record['process_cpu_seconds'] >= 0 and record['pid'] > 0
    restored = {k:v for k,v in metrics.items() if k != 'source_worker_cpu'}
    assert restored == (payload if isinstance(payload, dict) else payload[2])
    if isinstance(payload, tuple):
        assert result.payload[:2] == payload[:2]
    assert 'source_worker_cpu' not in (payload if isinstance(payload, dict) else payload[2])


def test_cpu_summary_separates_consumers_and_worker_reuse():
    tasks = [SimpleNamespace(status='done', consumer='main', payload=dict(
        source_worker_cpu=dict(pid=17, process_cpu_seconds=.25),
        worker_lifecycle=dict(first_stock_for_worker=True, first_stock_for_date=True,
            allocator_reclaim_attempted=True, allocator_reclaimed=False))),
        SimpleNamespace(status='done', consumer='depth', payload=({}, {}, dict(
            source_worker_cpu=dict(pid=17, process_cpu_seconds=.5)))),
        SimpleNamespace(status='skipped_no_data')]
    result = worker_cpu_summary('2026-03-19', tasks)
    assert result['process_cpu_seconds'] == .75 and result['workers_used'] == 1
    assert result['new_worker_starts'] == result['allocator_reclaim_attempts'] == 1
    assert result['allocator_reclaims'] == 0 and result['skipped_no_data_tasks'] == 1
