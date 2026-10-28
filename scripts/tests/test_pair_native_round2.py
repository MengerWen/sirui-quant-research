from types import SimpleNamespace

from benchmark_pair_native_round2 import fresh_sinks
from algobench.formal_pair_reducers import PairReducerSink,PairReductionPlan
from algobench.formal_pair_stream import PairStreamSummarySink


def test_measurement_sinks_preserve_production_pruning_audit_and_summary_options(monkeypatch):
    source = PairReducerSink(PairReductionPlan(()),response_execution_mode='optimized',
        capture_exactness_evidence=False,enable_adaptive_response_prelookup=True)
    source._native_artifacts = object()
    bound = []
    monkeypatch.setattr(PairReducerSink,'bind_context',lambda self,value:bound.append(value))
    summary = PairStreamSummarySink(compute_logical_fingerprint=False,collect_replacement_order_ids=False)
    result = fresh_sinks(dict(kwargs=dict(sinks=(summary,source))))
    assert result[0] is not summary and result[1] is not source
    assert not result[0]._compute_logical_fingerprint
    assert not result[0]._collect_replacement_order_ids
    assert result[1].response_execution_mode == source.response_execution_mode
    assert result[1].capture_exactness_evidence == source.capture_exactness_evidence
    assert result[1].enable_adaptive_response_prelookup == source.enable_adaptive_response_prelookup
    assert bound == [source._native_artifacts]


def test_sse_calibration_measurement_constructs_independent_hash_and_histogram_state():
    from algobench.formal_sse_calibration import kernel_config
    from algobench.formal_pairing import CalibrationObservabilitySink
    from run_open5m_kernel_calibration_szse_history import _StreamingCalibrationSummarySink
    source = _StreamingCalibrationSummarySink('.',run_id='measurement',date='2026-06-30',code='603322',
        config=kernel_config(method_version=3))
    wrapped = CalibrationObservabilitySink(source,evidence_start_ns=10,evidence_end_exclusive_ns=30,candidate_window_ns=5)
    result = fresh_sinks(dict(kwargs=dict(sinks=(wrapped,))))[0]
    clone = result._downstream
    assert clone is not source and clone._config is source._config
    assert clone._hasher is not source._hasher and clone._histograms is not source._histograms
    assert not clone._begun and not source._begun
    assert result._evidence_start_ns == 10 and result._evidence_end_exclusive_ns == 30
    assert result._candidate_window_ns == 5


def test_partition_budget_failure_preserves_reference_and_measures_other_partition(monkeypatch,tmp_path):
    import gzip
    import json
    from dataclasses import dataclass
    import benchmark_pair_native_round2 as measurement
    import algobench.formal_pair_stream as stream
    from algobench.formal_pair_native import PairNativeExecution,current_pair_native_execution
    @dataclass
    class Stats:
        accepted: int = 4
    calls = []
    def produce(*args,**kwargs):
        active = current_pair_native_execution()
        calls.append(active.logical_partitions)
        if active.enabled and active.logical_partitions == 1:
            raise RuntimeError('native partition audit output exceeds state budget')
        return SimpleNamespace(stats=Stats(),sink_results=(),telemetry=SimpleNamespace(sinks={}))
    monkeypatch.setattr(stream,'produce_pair_candidate_stream',produce)
    monkeypatch.setattr(measurement,'fresh_sinks',lambda call:(object(),))
    monkeypatch.setattr(measurement,'stream_bit_identity',lambda result:'same')
    monkeypatch.setattr(measurement,'measured',lambda function:(function(),dict(cpu_seconds=0.,wall_seconds=0.)))
    monkeypatch.setattr(measurement,'compare_contexts',lambda *args:dict(passed=True))
    args = SimpleNamespace(hot=tmp_path,code='300059',date='2024-10-10',expected_revision='published',
        profile_only=True,parallel_tail=False,repetitions=1)
    result = measurement.evaluate_context(dict(lifecycle=None,prestate=None,kwargs={},input_identity={'verified':True}),
        PairNativeExecution(enabled=True,build_manifest=str(tmp_path/'BUILD.json')),args)
    assert calls == [0,1,16]
    assert result['runs'][1]['status'] == 'resource_limit'
    assert result['comparisons']['native-p1-profile']['passed'] is False
    assert result['comparisons']['native-p16-profile']['passed'] is True
    saved = json.loads(gzip.decompress((tmp_path/'pair-progress-1.json.gz').read_bytes()))
    assert saved['input_identity'] == {'verified':True}
    assert saved['runs'][0]['mode'] == 'python' and len(saved['runs']) == 3
