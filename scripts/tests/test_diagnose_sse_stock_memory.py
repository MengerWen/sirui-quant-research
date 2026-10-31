import diagnose_sse_stock_memory as diagnostic


def test_memory_diagnostic_retains_only_measurements_and_cannot_claim_factor_acceptance():
    result=diagnostic.diagnostic_summary(dict(records=[dict(code='600930',input_rows=1501909,
        passed=True,bitwise_baseline_checked=True,candidate=dict(values=[1.],audit={'passed':True},
        wall_seconds=3.,cpu_seconds=4.))],queries=[]),matching_memo=False)
    assert result['diagnostic'] and not result['factor_production_accepted']
    assert not result['bbo_response_evaluated']
    assert result['records'][0]['timing']['wall_seconds']==3.
    assert set(result['records'][0])=={'code','input_rows','timing'}


def test_memory_stage_emits_transitions_without_repeated_batch_events(monkeypatch,capsys):
    monkeypatch.setattr('algobench.formal_worker_memory._resident_bytes',lambda:123)
    stages=diagnostic.MemoryStages()
    stages.phase('main_engine_begin')
    stages.phase('main_engine_begin')
    stages.phase('cancel_phase_begin',side='buy')
    assert len(capsys.readouterr().out.splitlines())==2
