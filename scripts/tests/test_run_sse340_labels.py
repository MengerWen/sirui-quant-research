from pathlib import Path
import json
import sys

import pytest
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_sse340_labels as run


def trial(seconds):
    return [dict(row=dict(date=day, snapshot_wall_seconds=seconds), receipt=dict(path=day)) for day in run.DAYS]


def test_l2_projects_account_wall_without_dividing_sql_or_cpu_parallelism():
    result = run.l2_gate(trial(15.))
    assert result['passed'] and result['projected_683_seconds'] == 10245.
    assert run.l2_gate(trial(16.))['passed']
    with pytest.raises(run.ContractError, match='三日'):
        run.l2_gate(list(reversed(trial(15.))))


def test_l2_approved_two_sided_absence_reuses_original_receipts():
    rows = trial(10.)
    rows[0]['row']['review_cases'] = [dict(code='688615', window='entry', both_missing_seconds=3.)]
    gate = run.l2_gate(rows)
    assert gate['passed'] and len(gate['days']) == 3
    assert not gate['review_cases'] and gate['approval_revision'] == run.APPROVAL
    rows[0]['row']['review_cases'][0]['crossed_count'] = 1
    assert not run.l2_gate(rows)['passed']


def test_l3_speed_gate_uses_measured_parallel_throughput_and_preserves_elapsed():
    assert run.label_speed_gate(100., 30, .2)['status'] == 'continue'
    assert run.label_speed_gate(100., 30, .05)['status'] == 'optimize'
    assert run.label_speed_gate(100., 30, .05, optimized=True)['status'] == 'continue'
    assert run.label_speed_gate(100., 30, .02, optimized=True)['status'] == 'stop'
    assert run.label_speed_gate(500., 30, .2)['projected_683_seconds'] == 500.+653/.2


def test_quote_science_reuses_signed_core_and_binds_sse_sources():
    value = run.science()
    assert value['collection_sha256'] == run.sources.COLLECTION_SHA
    assert value['windows']['entry'] == ('09:35:00', '09:36:00')
    assert len(value['quote_implementation_sha256']) == 64


def test_h13_preserves_execution_returns_with_missing_mid_and_signed_builder_behavior():
    from sse340_quote_policy import build_h13_labels
    day = run.H13_DAY
    codes = ['603056', '603057', '603058']
    reference = pd.DataFrame(dict(date=day, code=codes, halted=False, new_listing=False,
                                  limit_down=[8., 8., 0.], limit_up=[12., 12., 0.]))
    windows = pd.DataFrame([
        dict(date=day, code=code, window=window, window_seconds=60.,
             missing_quote=False, uncovered_seconds=0., crossed_count=0,
             both_missing_seconds=60. if special else 0.,
             no_bid_seconds=60. if special else 0., no_ask_seconds=60. if special else 0.,
             bid_mean=(8. if code == codes[0] else float('nan')) if special else 10.,
             ask_mean=(12. if code == codes[0] else float('nan')) if special else 10.,
             mid_mean=float('nan') if special else 10.,
             no_limit_price=special and code == codes[2])
        for code in codes for window in run.WINDOWS
        for special in [window == 'close' and code != codes[1]]
    ])
    labels, affected = build_h13_labels(windows, reference, codes, day=day, enforce_floor=False)
    assert affected == [dict(code='603056', window='close')]
    close = labels['close'].set_index('code')
    assert close.loc['603056', 'label_valid']
    assert close.loc['603056', 'raw_return'] == 8./10.-1
    assert close.loc['603056', 'short_return'] == 10./12.-1
    assert pd.isna(close.loc['603056', 'mid_return'])
    assert close.loc['603058', 'exclusion_reason'] == 'no_limit_price'
    regular = windows.loc[windows.code.eq('603057')]
    ref = reference.loc[reference.code.eq('603057')]
    legacy = run.build_quote_labels(regular, ref, ['603057'], day=day, enforce_floor=False)
    for horizon, frame in legacy.items():
        pd.testing.assert_frame_equal(frame, labels[horizon].loc[labels[horizon].code.eq('603057')]
                                      .reset_index(drop=True), check_exact=True)


def test_capacity_decodes_signed_l1_numeric_strings_and_uses_only_prior_values():
    days = ['2024-01-02', '2024-01-03']
    frame = pd.DataFrame(dict(date=days, code='688001', close=['10.0', '99999'],
        circulation_a=['200', '88888888']))
    cap = run.capitalization_for_day(days[-1], ['688001'], days, frame)
    assert cap['688001'] == 2000.


def test_signed_day_recovery_reads_all_four_payloads_and_rejects_changed_identity(monkeypatch):
    day = run.DAYS[0]
    row = dict(date=day, science_hash=run.logical_hash(run.science()), artifacts={
        key:dict(path=str(run.LABELS/'days'/day/(key+'.parquet')), sha256=key)
        for key in ['windows', 'm10', 'morning', 'close']})
    seen = []
    class Publication:
        def read_json(self, path, **kwargs):
            return row, 'receipt'
        def object_size(self, path):
            return 100
        def readback_sha256(self, path):
            seen.append(path)
            return path.stem
    monkeypatch.setattr(run.ObjectPublication, 'for_path', lambda p: Publication())
    assert run.recover(day)['receipt']['sha256'] == 'receipt'
    assert len(seen) == 4
    row['science_hash'] = 'wrong-market'
    with pytest.raises(run.ContractError, match='恢复身份'):
        run.recover(day)


def test_deferred_day_stays_unsigned_while_other_days_have_exact_recovery_coverage():
    dates = ['2024-01-02', '2024-01-03', '2024-01-04']
    rows = [dict(row=dict(date=d, artifacts={}), receipt=dict(path=d, sha256=d)) for d in (dates[0], dates[2])]
    result = run.collection_manifest(rows, dates, dates, {}, [dates[1]], 'unreviewed valuation')
    assert result['complete'] is False and result['dates'] == [dates[0], dates[2]]
    assert result['expected_dates'] == dates and result['deferred_days'] == [dates[1]]
    with pytest.raises(run.ContractError, match='缺口不符'):
        run.collection_manifest(rows, dates, dates, {})
    with pytest.raises(run.ContractError, match='必须记录原因'):
        run.collection_manifest(rows, dates, dates, {}, [dates[1]])


def test_main_fully_retained_partial_resume_publishes_verified_coverage_without_queries(monkeypatch, tmp_path):
    from types import SimpleNamespace
    import sys
    dates = (pd.bdate_range('2024-01-02', periods=425).strftime('%Y-%m-%d').tolist()
        + pd.bdate_range('2025-10-09', periods=258).strftime('%Y-%m-%d').tolist())
    deferred = '2026-01-09'
    def row(day):
        return dict(row=dict(date=day, artifacts={}), receipt=dict(path=day, sha256=day))
    monkeypatch.setattr(sys, 'argv', ['run', '--defer-date', deferred, '--defer-reason', 'pending'])
    monkeypatch.setattr(run, 'CONTROL', tmp_path)
    monkeypatch.setattr(run, 'initialize', lambda: None)
    monkeypatch.setattr(run, '_SOURCES', SimpleNamespace(dates=dates))
    monkeypatch.setattr(run, '_CLOCK', None)
    monkeypatch.setattr(run, 'admission', lambda: None)
    monkeypatch.setattr(run, 'produce_day', row)
    monkeypatch.setattr(run, 'recover', lambda day: None if day == deferred else row(day))
    monkeypatch.setattr(run, 'l2_gate', lambda rows: dict(passed=True))
    monkeypatch.setattr(run, 'prepare_capitalization', lambda: (None, 'cap', {}))
    (tmp_path/'l3-state.json').write_text(json.dumps(dict(science_hash=run.logical_hash(run.science()),
        elapsed_seconds=1., batches=[], benchmarks=[dict(workers=12, throughput_days_per_second=1.)])))
    published = {}
    def put(name, value):
        published[name] = value
        return dict(path=name, sha256=run.logical_hash(value))
    monkeypatch.setattr(run, 'put_json', put)
    run.main()
    partial, = [v for k, v in published.items() if k.startswith('partial-collection-')]
    assert partial['complete'] is False and len(partial['days']) == 682
    assert partial['deferred_days'] == [deferred]
    assert json.loads((tmp_path/'l3-state.json').read_text())['completed'] == 682
