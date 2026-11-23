from pathlib import Path
import json
import os
import sys

import numpy as np
import pandas as pd
import pytest
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_visible_tables import frames
from snapshot.scheduler import CodeDayInput
import benchmark_open5m_kernel_shards as benchmark


@pytest.fixture(autouse=True)
def canonical_kernel_module(monkeypatch):
    # 跨进程函数和归约类型须来自模块注册表中的同一个实例。
    monkeypatch.setattr(benchmark, 'kernel', sys.modules['run_open5m_kernel_calibration_szse_history'])


@pytest.mark.parametrize('consumer_shards', (1, 4))
def test_corrected_prestate_shards_preserve_every_sufficient_statistic(tmp_path, monkeypatch, consumer_shards):
    if consumer_shards > 1 and os.name != 'posix':
        pytest.skip('真实进程分片在Linux验收')
    source = frames([(1, 1, 'B', 100, 9.9, 'L', '09:24:00'),
        (2, 2, 'S', 100, 10.1, 'L', '09:24:00'),
        (3, 10, 'B', 200, 9.9, 'L', '09:30:00'),
        (5, 20, 'B', 200, 9.91, 'L', '09:30:00.500'),
        (7, 30, 'B', 200, 9.92, 'L', '09:30:01')], cancels=[
        (4, 10, 'B', 200, '09:30:00.400'), (6, 20, 'B', 200, '09:30:00.600'),
        (8, 30, 'B', 200, '09:30:01.100')])
    config = benchmark.kernel.load_full_period_calibration_config(benchmark.kernel.REPO_ROOT/
        '因子/algobench/configs/formal_kernel_calibration_open5m_corrected_344_v1.yaml')
    item = CodeDayInput('2026-06-30', '000001', *source)
    context = benchmark.prepare_context(item, config)
    consumer = benchmark.kernel.CalibrationStockDayConsumer(str(benchmark.kernel.REPO_ROOT/
        '因子/algobench/configs/formal_kernel_calibration_open5m_corrected_344_v1.yaml'),
        str(tmp_path/'output'), str(tmp_path/'scratch'), 'reference', 'a'*40,
        candidate_retention_policy='none')
    consumer(item)
    marker = json.loads(benchmark.kernel.completion_marker_path(tmp_path/'output', item.date, item.code).read_text())
    if consumer_shards > 1:
        monkeypatch.setattr(benchmark.kernel, 'LARGE_STOCK_EVENT_THRESHOLD', 0)
        parallel = benchmark.kernel.CalibrationStockDayConsumer(consumer.config_path,
            str(tmp_path/'parallel'), str(tmp_path/'parallel-scratch'), 'parallel', 'a'*40,
            candidate_retention_policy='none', large_stock_shards=consumer_shards,
            cpu_slot_root=str(tmp_path/'cpu-slots'))
        payload = parallel(item).payload
        actual = json.loads(benchmark.kernel.completion_marker_path(tmp_path/'parallel', item.date, item.code).read_text())
        np.testing.assert_equal(actual['summary_row'], marker['summary_row'])
        assert payload['compute_process_shards'] == consumer_shards
        assert payload['child_cpu_seconds'] > 0
        assert payload['calibration_lineage']['status'] == 'observed'
    old = benchmark.kernel._PARALLEL_CALIBRATION_CONTEXT
    benchmark.kernel._PARALLEL_CALIBRATION_CONTEXT = context
    try:
        whole, _ = benchmark.kernel._run_parallel_calibration_shard(0, 1)
        shards = [benchmark.kernel._run_parallel_calibration_shard(i, 4)[0] for i in range(4)]
        expected = benchmark.merge_states([whole], context)
        assert expected['candidate_edge_count'] > 0
        np.testing.assert_equal(expected, marker['summary_row'])
        np.testing.assert_equal(benchmark.merge_states(shards, context), expected)
    finally:
        benchmark.kernel._PARALLEL_CALIBRATION_CONTEXT = old


def test_benchmark_uses_verified_compact_date_receipt(monkeypatch):
    from algobench import artifact_io
    config = benchmark.kernel.load_full_period_calibration_config(benchmark.kernel.REPO_ROOT/
        '因子/algobench/configs/formal_kernel_calibration_open5m_corrected_344_v1.yaml')
    row = {'date': '2026-06-30', 'code': '000001', 'candidate_edge_count': 3,
        'sequence_cancel_first_count': 1, 'sequence_replace_first_count': 2,
        'input_identity': 'input-hash'}
    for name in config.scale_names:
        row.update({name+'__median': 1., name+'__positive_count': 3,
            name+'__zero_count': 0, name+'__missing_count': 0})
    class Publication:
        def __init__(self, *a, **kw):
            assert kw['native_control_reads']
        def read_json(self, path, **kw):
            assert kw['with_sha256']
            return {'date': row['date'], 'candidate_retention_policy': 'none', 'revision': 'a'*40,
                'summary_path': 'summary', 'summary_sha256': 'summary-hash'}, 'receipt-hash'
        def stage_verified(self, path, destination, **kw):
            assert kw == {'expected_sha256': 'summary-hash', 'maximum_bytes': 64*1024**2}
            pd.DataFrame([row]).to_parquet(destination, index=False)
    monkeypatch.setattr(artifact_io, 'ObjectPublication', Publication)
    reference, identity = benchmark.load_reference(SimpleNamespace(reference_receipt=Path('receipt'),
        date=row['date'], code=row['code']), config)
    assert reference['input_identity'] == 'input-hash'
    assert reference['summary_row']['candidate_edge_count'] == 3
    assert identity['receipt_sha256'] == 'receipt-hash'


def test_large_stock_cpu_budget_is_explicit():
    with pytest.raises(ValueError, match='共享CPU'):
        benchmark.kernel.CalibrationStockDayConsumer('config', 'output', 'scratch', 'run', 'revision',
            large_stock_shards=16)


def test_kernel_consumer_retries_only_unavailable_native_tick_projection(monkeypatch):
    from algobench.formal_pair_native import current_pair_native_execution
    from algobench.formal_pair_native_stock import NativeTickProjectionUnavailable
    runner = benchmark.kernel
    consumer = runner.CalibrationStockDayConsumer('config', 'output', 'scratch', 'run', 'revision',
        pair_native_build='native/BUILD.json')
    observed = []

    def consume(worker, item, *, native_tick_fallback=None):
        native = current_pair_native_execution().enabled
        observed.append((item, native))
        if native:
            raise NativeTickProjectionUnavailable('unavailable tick projection')
        assert worker.pair_native_build is None
        assert native_tick_fallback['reason']=='stock_tick_projection_unavailable'
        return item

    item = SimpleNamespace(date='2024-12-27',code='000938')
    monkeypatch.setattr(runner.CalibrationStockDayConsumer, '_consume', consume)
    assert consumer(item) is item
    assert observed==[(item,True),(item,False)]

    def fail(worker, item):
        raise ValueError('invalid replay')

    monkeypatch.setattr(runner.CalibrationStockDayConsumer, '_consume', fail)
    with pytest.raises(ValueError,match='invalid replay'):
        consumer(item)
