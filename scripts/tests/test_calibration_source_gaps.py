import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_cutoff_truncation import terminal_source, V7
from test_szse_visible_tables import DAY
import run_open5m_kernel_calibration_szse_history as runner
from algobench.formal_calibration_source_gaps import (
    load_source_gap_registry, match_source_gap, IDENTITY_FIELDS,
)
from algobench.formal_calibration_lineage import (
    observed_replay_lineage, reduce_worker_replay_lineages,
    validate_date_replay_lineage,
)
from snapshot.scheduler import CodeDayInput
from snapshot.replay.szse import replay_source_identity


def registry(tmp_path, **override):
    source = terminal_source('M')
    block = runner.build_calibration_event_block(*source, date=DAY, code='000001', include_preopen_context=True)
    row = dict(date=DAY, code='000001', source_identity=replay_source_identity(block.frame),
        rejection_reason='corrected replay has unknown order references', status='pending',
        evidence=[dict(path='proof.json', sha256='e'*64)])
    row.update(override)
    path = tmp_path/'gaps.json'
    path.write_text(json.dumps(dict(schema_version='open5m-calibration-source-gaps-v1', entries=[row])), encoding='utf-8')
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    return load_source_gap_registry(path, sha), row, source


@pytest.mark.parametrize('field', [None, *IDENTITY_FIELDS])
def test_gap_requires_exact_date_code_source_and_reason(tmp_path, field):
    registered, row, _ = registry(tmp_path)
    key = {k: row[k] for k in IDENTITY_FIELDS}
    if field:
        key[field] = 'mismatch'
    match = match_source_gap(registered, **key)
    if field:
        assert match is None
    else:
        assert match['status'] == 'data_source_gap_unavailable'
        assert match['registry_sha256'] == registered['sha256']


def test_modified_registry_is_rejected(tmp_path):
    registered, _, _ = registry(tmp_path)
    with Path(registered['path']).open('a', encoding='utf-8') as stream:
        stream.write(' ')
    with pytest.raises(ValueError, match='SHA-256'):
        load_source_gap_registry(registered['path'], registered['sha256'])


def test_registered_rejection_produces_a_complete_unavailable_stock_day(tmp_path, monkeypatch):
    registered, row, source = registry(tmp_path)
    config = runner.REPO_ROOT/'因子/algobench/configs/formal_kernel_calibration_open5m_corrected_344_v1.yaml'
    consumer = runner.CalibrationStockDayConsumer(str(config), str(tmp_path/'out'), str(tmp_path/'scratch'),
        'test', 'r'*40, candidate_retention_policy='none', replay_version=V7.version,
        source_gap_registry_path=registered['path'], source_gap_registry_sha256=registered['sha256'])
    def reject(item):
        raise ValueError(row['rejection_reason'])
    monkeypatch.setattr(consumer, '_consume', reject)
    result = consumer(CodeDayInput(date=DAY, code='000001', order=source[0], trade=source[1], cancel=source[2]))
    marker = json.loads(Path(result.artifact_paths[0]).read_text(encoding='utf-8'))
    assert marker['status'] == 'complete'
    assert marker['metrics']['stock_day_status'] == 'data_source_gap_unavailable'
    assert marker['summary_row']['candidate_edge_count'] == 0
    assert all(marker['summary_row'][key] == 0 for key in marker['summary_row'] if key.endswith('_count'))
    lineage = marker['metrics']['calibration_lineage']
    # A regular worker and a gap worker both remain in the expected population.
    import pandas as pd
    frame = pd.DataFrame()
    frame.attrs.update(replay_options=V7.metadata(), trade_price_source='execution-v1',
        cutoff_truncation_diagnostics=dict(contract=V7.cutoff_truncation, blocks=0, quantity=0))
    regular = dict(code='000002', status='observed', feature_scope_identity=lineage['feature_scope_identity'],
        **observed_replay_lineage(frame, replay_options=V7))
    rows = [dict(code='000001', **lineage), regular]
    daily = reduce_worker_replay_lineages(rows, feature_scope_identity=lineage['feature_scope_identity'],
        replay_options=V7, source_gap_registry=registered)
    assert daily['worker_count'] == 2 and daily['observed_worker_count'] == 1
    assert daily['data_source_gap_stock_days'] == 1 and daily['no_evidence_codes'] == []
    validate_date_replay_lineage(daily, feature_scope_identity=lineage['feature_scope_identity'],
        replay_options=V7, source_gap_registry=registered)
    with pytest.raises(ValueError, match='registry'):
        validate_date_replay_lineage(daily, feature_scope_identity=lineage['feature_scope_identity'], replay_options=V7)


@pytest.mark.parametrize('change', ['source_identity', 'code', 'rejection_reason'])
def test_different_rejection_remains_failed(tmp_path, monkeypatch, change):
    registered, row, source = registry(tmp_path, **{change: 'a'*64 if change == 'source_identity'
        else '000999' if change == 'code' else 'some other error'})
    config = runner.REPO_ROOT/'因子/algobench/configs/formal_kernel_calibration_open5m_corrected_344_v1.yaml'
    consumer = runner.CalibrationStockDayConsumer(str(config), str(tmp_path/'out'), str(tmp_path/'scratch'),
        'test', 'r'*40, candidate_retention_policy='none', replay_version=V7.version,
        source_gap_registry_path=registered['path'], source_gap_registry_sha256=registered['sha256'])
    def reject(item):
        raise ValueError('corrected replay has unknown order references')
    monkeypatch.setattr(consumer, '_consume', reject)
    with pytest.raises(ValueError, match='unknown order references'):
        consumer(CodeDayInput(date=DAY, code='000001', order=source[0], trade=source[1], cancel=source[2]))
