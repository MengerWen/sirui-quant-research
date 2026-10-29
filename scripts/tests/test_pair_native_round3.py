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
    prepared = SimpleNamespace(
        orders=np.rec.array([(1,)], dtype=[('submit_ts_ns', '<i8')]),
        cancels=np.rec.array([(2,)], dtype=[('cancel_ts_ns', '<i8')]))
    result = measurement.evaluate_context(dict(lifecycle=None, prestate=None,
        kwargs=dict(sinks=(object(),), prepared_inputs=prepared, max_wall_seconds=3.)),
        PairNativeExecution(enabled=True, build_manifest='explicit', production_algorithms=True), args)
    assert result['contract']['stock_workload_upper_bound'] == 1
    assert [value[:2] for value in calls] == [(False, False), (True, False)]*3
    assert len({id(value[2][0]) for value in calls}) == 6
    assert len(result['runs']) == 6
    assert all(row['single_thread'] and row['logical_partitions'] == 1 for row in result['runs'])
    assert all(row['passed'] for row in result['comparisons'].values())


def test_f40_measurement_consumes_saved_stage_parameters_and_formal_stage_functions(monkeypatch):
    import pandas as pd
    import benchmark_pair_native_round3 as measurement
    from dataclasses import asdict
    from algobench.formal_pair_native import PairNativeExecution
    from algobench.formal_pair_reducers import PairReducerSink, PairReductionPlan
    from algobench import artifact_io
    from algobench import formal_structural_calibration as structural
    base = pd.Timestamp('2026-06-30 09:30:00')
    orders = pd.DataFrame(dict(order_id=[1, 2], ord_type=['L', 'L'], side=['B', 'B'],
        submit_seq=[1, 4], submit_ts=[base, base+pd.Timedelta(milliseconds=20)],
        submit_price_tick=[100., 100.], submit_qty=[100., 100.]))
    trades = pd.DataFrame(dict(trade_identity=['trade'], order_id=[1], side=['B'], price_tick=[100.],
        trade_ts=[base+pd.Timedelta(milliseconds=10)], trade_seq=[2], qty=[10.]))
    source = PairReducerSink(PairReductionPlan(()))
    source._native_artifacts = SimpleNamespace(lifecycle=orders, canonical_events=pd.DataFrame(),
        quote_tick_metadata=SimpleNamespace(raw_units_per_tick=1))
    parameters = asdict(structural.StructuralCalibrationParameters())
    frozen = dict(stages=[dict(stage=stage, input_parameters=parameters, theta40_L_input=1.)
        for stage in ('episode', 'anchor', 'cost', 'match_1')])
    monkeypatch.setattr(artifact_io, 'ObjectPublication', lambda *args, **kwargs:
        SimpleNamespace(read_json=lambda *args, **kwargs: (frozen, 'verified-source')))
    monkeypatch.setattr(structural, '_f40_passive_trade_frame', lambda *args: trades)
    monkeypatch.setattr(measurement, 'measured', lambda function: (function(), dict(cpu_seconds=1., wall_seconds=1.)))
    args = SimpleNamespace(market='sse', date='2026-06-30', code='603322', sse_f40_reference='saved-stages',
        repetitions=1, no_profile=True)
    result = measurement.evaluate_f40_context(dict(kwargs=dict(sinks=(source,)), canonical_events=pd.DataFrame()), PairNativeExecution(), args)
    assert result['parameter_source'] == dict(path='saved-stages', sha256='verified-source')
    assert set(result['stages']) == {'episode', 'anchor', 'cost', 'match_1'}
    for stage in result['stages'].values():
        assert stage['parameters']['input_parameters'] == parameters
        assert len(stage['runs']) == 2
        assert all(row['passed'] for row in stage['comparisons'])


def test_canonical_handoff_retains_the_final_projected_frame_when_builder_unwinds(monkeypatch):
    import pandas as pd
    import algobench.formal_engine as engine
    from benchmark_pair_native_round3 import capture_canonical_handoff
    initial, projected = pd.DataFrame({'value': [1]}), pd.DataFrame({'value': [2]})
    owner = SimpleNamespace(canonical_events=SimpleNamespace(frame=initial))
    class ContextReady(BaseException):
        pass
    def produce(*args, **kwargs):
        raise ContextReady()
    def build(self):
        self.canonical_events = SimpleNamespace(frame=projected)
        try:
            engine._produce_pair_candidate_source()
        finally:
            self.__dict__.clear()
    monkeypatch.setattr(engine._SharedArtifactBuild, '_build_graph', build)
    monkeypatch.setattr(engine, '_produce_pair_candidate_source', produce)
    with capture_canonical_handoff() as frames:
        with pytest.raises(ContextReady):
            engine._SharedArtifactBuild._build_graph(owner)
        assert frames[0] is projected
        assert not owner.__dict__
    assert engine._SharedArtifactBuild._build_graph is build
    assert engine._produce_pair_candidate_source is produce


def test_cancel_prefix_bounds_work_without_changing_order_or_window():
    from benchmark_pair_native_round3 import cancel_prefix_context
    from algobench.formal_pair_stream import PreparedPairCandidateInputs
    @dataclass
    class Cancels:
        cancel_ts_ns: np.ndarray
        sequence: np.ndarray
        def __len__(self):
            return len(self.sequence)
    orders = np.rec.array([(1,), (2,)], dtype=[('submit_ts_ns','<i8')])
    cancels = Cancels(np.array([1,2,3],dtype=np.int64),np.array([7,8,9]))
    prepared = PreparedPairCandidateInputs(orders,cancels,None)
    source = dict(lifecycle=None,kwargs=dict(prepared_inputs=prepared,max_wall_seconds=3.,sinks=()))
    actual, proof = cancel_prefix_context(source,4)
    assert proof['full_stock_workload'] == 6 and proof['selected_workload'] == 4
    assert proof['selected_cancel_count'] == 2 and proof['complete_stock'] is False
    result = actual['kwargs']['prepared_inputs']
    assert result.orders is orders and result.child_csr is prepared.child_csr
    np.testing.assert_array_equal(result.cancels.sequence,[7,8])
    assert len(prepared.cancels) == 3 and actual['kwargs']['max_wall_seconds'] == 3.
