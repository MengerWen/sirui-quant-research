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
