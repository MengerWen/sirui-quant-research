from pathlib import Path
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
    assert not run.l2_gate(trial(16.))['passed']
    with pytest.raises(run.ContractError, match='三日'):
        run.l2_gate(list(reversed(trial(15.))))


def test_l2_preserves_all_independent_days_but_blocks_l3_on_unreviewed_quotes():
    rows = trial(10.)
    rows[0]['row']['review_cases'] = [dict(code='688615', window='entry', both_missing_seconds=3.)]
    gate = run.l2_gate(rows)
    assert not gate['passed'] and len(gate['days']) == 3
    assert gate['review_cases'] == [dict(date=run.DAYS[0], code='688615', window='entry', both_missing_seconds=3.)]


def test_quote_science_reuses_signed_core_and_binds_sse_sources():
    value = run.science()
    assert value['collection_sha256'] == run.sources.COLLECTION_SHA
    assert value['windows']['entry'] == ('09:35:00', '09:36:00')
    assert len(value['quote_implementation_sha256']) == 64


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
