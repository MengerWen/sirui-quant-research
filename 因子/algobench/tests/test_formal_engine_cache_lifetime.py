import json

import pandas as pd

from test_formal_calibration_active_groups import corrected_runtime


def test_evicted_engine_recreates_the_same_scientific_results(corrected_runtime, tmp_path, monkeypatch):
    from algobench.formal_panel import _cached_engine
    from algobench.formal_corrected344_manifest import OLD_REGISTRY, DEFAULT_SCOPE
    from algobench.formal_derived_fragments import PreparedRawBankAudit, prepare_raw_bank_audit
    from test_formal_engine import _synthetic_events
    runtime, window = corrected_runtime
    path = tmp_path/'runtime.json'
    path.write_text(json.dumps(runtime), encoding='utf-8')
    options = dict(preregister_path=str(OLD_REGISTRY), frozen_parameters_path=str(path),
        phase='evaluation', train_artifact_mode='sufficient', pair_scoring_mode='stream',
        event_replay_mode='fused', response_execution_mode='optimized', window_spec=window,
        feature_manifest_path=str(DEFAULT_SCOPE), stock_scoring_mode='matrix', capture_exactness_evidence=True)
    events = _synthetic_events()
    day = '2026-03-19'
    events['ts'] = pd.Timestamp(day)+(events.ts-events.ts.dt.normalize())
    _cached_engine.cache_clear()
    try:
        first = _cached_engine(str(tmp_path/'0'), **options)
        with monkeypatch.context() as clocks:
            clocks.setattr('time.perf_counter', lambda: 0.)
            expected = first.run_stock_day(events, code='000001', date=day)
            for number in range(1, 6):
                _cached_engine(str(tmp_path/str(number)), **options)
            rebuilt = _cached_engine(str(tmp_path/'0'), **options)
            actual = rebuilt.run_stock_day(events, code='000001', date=day)
        assert rebuilt is not first and _cached_engine.cache_info().currsize == 4
        pd.testing.assert_frame_equal(expected.row, actual.row, check_exact=True)
        assert expected.telemetry == actual.telemetry
        assert expected.exactness_evidence == actual.exactness_evidence
        for kind in expected.audit_tables:
            prepared = []
            for result in (expected, actual):
                table = result.audit_tables[kind]
                prepared.append(table if isinstance(table, PreparedRawBankAudit) else prepare_raw_bank_audit(
                    kind, table, date=day, code='000001')[0])
            assert prepared[0].logical_fingerprint == prepared[1].logical_fingerprint
    finally:
        _cached_engine.cache_clear()
