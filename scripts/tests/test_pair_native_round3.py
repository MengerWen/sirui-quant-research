from dataclasses import dataclass
from types import SimpleNamespace

import numpy as np
import pytest


def test_diagnostic_clocks_restore_functions_and_trace_actual_projected_batches():
    from benchmark_pair_native_round3 import stage_clocks
    from algobench.formal_pair_stream import _PairSinkDispatcher
    original = _PairSinkDispatcher.consume_view
    class Sink:
        def begin(self, **kwargs):
            pass
        def consume_view(self, view):
            assert view.num_rows == 3
    dispatcher = _PairSinkDispatcher((Sink(),), telemetry_enabled=False)
    dispatcher.begin(schema=None, metadata={})
    view = SimpleNamespace(num_rows=3, column_names=('cancel_order_id',), array=lambda name: np.arange(3))
    with pytest.raises(RuntimeError, match='test cleanup'):
        with stage_clocks() as clocks:
            dispatcher.consume_view(view)
            assert clocks['trace']['rows'] == [3]
            assert clocks['phases']['dispatch']['calls'] == 1
            assert clocks['phases']['dispatch']['cpu_seconds'] >= clocks['phases']['dispatch']['exclusive_cpu_seconds']
            raise RuntimeError('test cleanup')
    assert _PairSinkDispatcher.consume_view is original


def test_uninstrumented_total_uses_interleaved_complete_single_streams(monkeypatch, tmp_path):
    import benchmark_pair_native_round3 as measurement
    import algobench.formal_pair_stream as stream
    from algobench.formal_pair_native import PairNativeExecution, current_pair_native_execution
    @dataclass
    class Stats:
        candidate_row_count: int = 7
        batch_count: int = 2
        build_seconds: float = 1.
    calls = []
    def produce(*args, **kwargs):
        settings = current_pair_native_execution()
        calls.append((settings.enabled, kwargs['telemetry_enabled'], kwargs['sinks']))
        return SimpleNamespace(stats=Stats(), sink_results=())
    monkeypatch.setattr(stream, 'produce_pair_candidate_stream', produce)
    monkeypatch.setattr(measurement, 'fresh_sinks', lambda call: (object(),))
    monkeypatch.setattr(measurement, 'current_native_library', lambda: object())
    monkeypatch.setattr(measurement, 'measured', lambda function: (function(), dict(cpu_seconds=1., wall_seconds=1.)))
    monkeypatch.setattr(measurement, 'stream_bit_identity', lambda result: dict(winner='same'))
    monkeypatch.setattr(measurement, 'compare_contexts', lambda *args: dict(passed=True))
    args = SimpleNamespace(hot=tmp_path, code='300076', repetitions=3, no_profile=True)
    result = measurement.evaluate_context(dict(lifecycle=None, prestate=None, kwargs=dict(sinks=(object(),))),
        PairNativeExecution(enabled=True, build_manifest='explicit', production_algorithms=True), args)
    assert [value[:2] for value in calls] == [(False, False), (True, False)]*3
    assert len({id(value[2][0]) for value in calls}) == 6
    assert len(result['runs']) == 6
    assert all(row['single_thread'] and row['logical_partitions'] == 1 for row in result['runs'])
    assert all(row['passed'] for row in result['comparisons'].values())
