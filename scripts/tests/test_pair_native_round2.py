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
    import pytest
    def fail_comparison(*args):
        raise ValueError('comparison failed')
    monkeypatch.setattr(measurement,'compare_contexts',fail_comparison)
    args.hot = tmp_path/'comparison-failure'
    args.hot.mkdir()
    with pytest.raises(ValueError,match='comparison failed'):
        measurement.evaluate_context(dict(lifecycle=None,prestate=None,kwargs={},input_identity={'verified':True}),
            PairNativeExecution(enabled=True,build_manifest=str(tmp_path/'BUILD.json')),args)
    saved = json.loads(gzip.decompress((args.hot/'pair-progress-1.json.gz').read_bytes()))
    assert saved['runs'][-1]['mode'] == 'native-p16-profile' and saved['runs'][-1]['bits'] == 'same'
    assert saved['comparisons']['native-p16-profile']['comparison'] == 'pending'


def test_saved_native_reference_requires_scientific_counts_bbo_counts_and_output_bytes():
    from copy import deepcopy
    import pytest
    from benchmark_pair_native_round2 import check_reference_output
    source = dict(stats=dict(accepted_pair_count=7,batch_count=1,build_seconds=2.),bits={'winner':'abc'},
        bbo=[dict(identity='own',telemetry=dict(positive_response_candidates=9,penalty_rejected_candidates=2,
            matching_graph_edges=6,matched_edges=3))])
    same = deepcopy(source)
    same['stats'].update(batch_count=16,build_seconds=1.)
    check_reference_output(same,source)
    changes = [lambda r:r['stats'].update(accepted_pair_count=8),lambda r:r['bits'].update(winner='different'),
        lambda r:r['bbo'][0]['telemetry'].update(matching_graph_edges=5)]
    for change in changes:
        current = deepcopy(source)
        change(current)
        with pytest.raises(ValueError,match='new Python comparison'):
            check_reference_output(current,source)


def test_saved_python_reference_rejects_changed_scientific_source(monkeypatch,tmp_path):
    import gzip
    import hashlib
    import json
    import pytest
    import benchmark_pair_native_round2 as measurement
    runtime = tmp_path/'runtime.json'
    runtime.write_bytes(b'{}')
    reference = tmp_path/'reference.json.gz'
    reference.write_bytes(gzip.compress(json.dumps(dict(market='szse',code='300059',date='2024-10-10',
        revision='base',result=dict(runtime_sha256=hashlib.sha256(b'{}').hexdigest(),input_identity={'order':'same'},
            diagnostic=dict(runs=[dict(mode='python')],comparisons={
                'native-p16-profile':dict(passed=True,tables=[],boundaries=None)})))).encode()))
    monkeypatch.setattr(measurement.subprocess,'check_output',
        lambda *args,**kwargs:'因子/algobench/src/algobench/formal_pair_stream.py\n')
    args = SimpleNamespace(market='szse',code='300059',date='2024-10-10',profile_only=True,parallel_tail=False,
        reuse_reference=reference,runtime=runtime)
    with pytest.raises(ValueError,match='scientific code differs'):
        measurement.load_reusable_reference(args)
    monkeypatch.setattr(measurement.subprocess,'check_output',lambda *args,**kwargs:'')
    args.parallel_tail = True
    result = measurement.load_reusable_reference(args)
    assert result['source']['result']['input_identity'] == {'order':'same'}
    assert result['diagnostic']['comparisons'] == {'native-p16-profile':{'passed':True}}
    assert result['identity']['python_scientific_code_unchanged']
