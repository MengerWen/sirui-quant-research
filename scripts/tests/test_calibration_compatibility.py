from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from algobench.formal_calibration_compatibility import load_compatibility_declaration, require_declared_compatibility
from algobench.replay_options import DEFAULT_REPLAY_OPTIONS, CUTOFF_REPLAY, ReplayOptions
from compare_open5m_calibration_compatibility import comparable_lineage, canonical_statistics_sha256, compare_compatibility_date
import run_open5m_kernel_calibration_szse_history as runner


def declaration(tmp_path):
    proof = tmp_path/'proof.json'
    proof.write_text('{"status":"exact"}\n', encoding='utf-8')
    evidence = dict(path=str(proof), sha256=hashlib.sha256(proof.read_bytes()).hexdigest())
    row = dict(source_scientific_code_sha256='a'*64, target_scientific_code_sha256='b'*64,
        config_hash='c'*64, feature_scope_identity={'content_sha256': 'd'*64},
        source_replay_options=DEFAULT_REPLAY_OPTIONS.metadata(),
        target_replay_options=ReplayOptions(CUTOFF_REPLAY, True).metadata(), proofs=dict(logical=evidence, empirical=evidence))
    path = tmp_path/'declaration.json'
    path.write_text(json.dumps(dict(schema_version='open5m-calibration-compatibility-v1', pairs=[row])), encoding='utf-8')
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    return path, sha, row


@pytest.mark.parametrize('source,target', [('a'*64, 'b'*64), ('e'*64, 'b'*64), ('a'*64, 'e'*64)])
def test_only_declared_identity_pair_is_eligible(tmp_path, source, target):
    path, sha, row = declaration(tmp_path)
    loaded = load_compatibility_declaration(path, sha)
    if source == 'a'*64 and target == 'b'*64:
        assert require_declared_compatibility(loaded, source, target, config_hash='c'*64,
            feature_scope_identity=row['feature_scope_identity']) == row
    else:
        with pytest.raises(ValueError, match='not declared'):
            require_declared_compatibility(loaded, source, target, config_hash='c'*64,
                feature_scope_identity=row['feature_scope_identity'])


@pytest.mark.parametrize('target', ['declaration', 'proof'])
def test_tampered_declaration_or_proof_is_rejected(tmp_path, target):
    path, sha, _ = declaration(tmp_path)
    changed = path if target == 'declaration' else tmp_path/'proof.json'
    with changed.open('a', encoding='utf-8') as stream:
        stream.write(' ')
    with pytest.raises(ValueError, match='SHA-256'):
        load_compatibility_declaration(path, sha)


def test_structural_compatibility_binds_both_calculation_contracts_and_portable_evidence(tmp_path, monkeypatch):
    import algobench.formal_calibration_compatibility as module
    path, _, pair = declaration(tmp_path)
    document = json.loads(path.read_text())
    document['pairs'][0].update(source_calculation_contract_hash='1'*64, target_calculation_contract_hash='2'*64)
    path.write_text(json.dumps(document))
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(module, 'REPO', tmp_path)
    loaded = load_compatibility_declaration(path.name, sha)
    assert module.compatibility_reference(loaded) == dict(path=path.name, sha256=sha)
    kwargs = dict(config_hash=pair['config_hash'], feature_scope_identity=pair['feature_scope_identity'],
        source_calculation_contract_hash='1'*64, target_calculation_contract_hash='2'*64)
    require_declared_compatibility(loaded, 'a'*64, 'b'*64, **kwargs)
    for field in ('source_calculation_contract_hash', 'target_calculation_contract_hash'):
        with pytest.raises(ValueError, match='calculation contracts'):
            require_declared_compatibility(loaded, 'a'*64, 'b'*64, **{**kwargs, field: '3'*64})


def test_statistics_digest_is_exact_for_numeric_values():
    frame = pd.DataFrame(dict(date=['2026-04-22'], code=['000001'], median=[1.]))
    assert canonical_statistics_sha256(frame) == canonical_statistics_sha256(frame.copy())
    changed = frame.copy()
    changed.loc[0, 'median'] = 1.0000000000000002
    assert canonical_statistics_sha256(changed) != canonical_statistics_sha256(frame)


def test_structural_resume_preserves_source_receipts_and_requires_contract_proof(tmp_path, monkeypatch):
    import run_open5m_selected_date_calibration as selected
    import algobench.formal_calibration_lineage as lineage_module
    path, _, pair = declaration(tmp_path)
    document = json.loads(path.read_text())
    options = ReplayOptions(CUTOFF_REPLAY, True).metadata()
    document['pairs'][0].update(source_calculation_contract_hash='1'*64,
        target_calculation_contract_hash='2'*64, source_replay_options=options)
    path.write_text(json.dumps(document))
    loaded = load_compatibility_declaration(path, hashlib.sha256(path.read_bytes()).hexdigest())
    identity = dict(business_revision='e'*40, config_hash='c'*64,
        calculation_contract_hash='2'*64, date='2026-04-22')
    lineage = dict(scientific_code_sha256='a'*64, replay_options=options,
        feature_scope_identity=pair['feature_scope_identity'])
    receipt = {**identity, 'business_revision':'f'*40, 'calculation_contract_hash':'1'*64,
        'selected_dates_sha256':'3'*64, 'input_receipt_sha256':'4'*64,
        'pack_sha256':'5'*64, 'calibration_lineage':lineage}
    original = deepcopy(receipt)
    input_receipt = {name:receipt[name] for name in identity}
    records = {'receipt.json':receipt, 'input_receipt.json':input_receipt,
        'day_summary.json':dict(status='complete', business_revision='f'*40)}
    monkeypatch.setattr(lineage_module, 'scientific_code_identity', lambda:dict(content_sha256='b'*64))
    monkeypatch.setattr(selected, '_load_mapping', lambda path, label:records[path.name])
    monkeypatch.setattr(selected, '_sha256_file', lambda path:'4'*64)
    monkeypatch.setattr(selected, '_manifest_row', lambda *args, **kwargs:dict(date=identity['date']))
    def load_pack(*args, expected_identity, **kwargs):
        assert expected_identity['calculation_contract_hash'] == '1'*64
        return dict(calibration_lineage=lineage)
    monkeypatch.setattr(selected.day_runner, 'load_reusable_day_pack', load_pack)
    kwargs = dict(output_root=tmp_path, day=identity['date'], expected_identity=identity,
        selected_dates_sha256='3'*64)
    assert selected._validate_completed_day(**kwargs) is None
    row = selected._validate_completed_day(**kwargs, compatibility_declaration=loaded)
    assert row['scientific_compatibility']['source_calculation_contract_hash'] == '1'*64
    assert row['scientific_compatibility']['target_calculation_contract_hash'] == '2'*64
    assert row['source_business_revision'] == 'f'*40
    assert row['compatible_for_business_revision'] == 'e'*40
    assert receipt == original
    assert identity['calculation_contract_hash'] == '2'*64


def test_lineage_allows_only_identity_changes_and_zero_truncation_accounting():
    old = dict(scientific_code_sha256='a'*64, worker_lineage_sha256='h'*64,
        replay_options=DEFAULT_REPLAY_OPTIONS.metadata(),
        resolved_replay_options=DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False).metadata(), worker_count=3)
    new = deepcopy(old)
    new.update(scientific_code_sha256='b'*64, worker_lineage_sha256='i'*64,
        replay_options=ReplayOptions(CUTOFF_REPLAY, True).metadata(),
        resolved_replay_options=ReplayOptions(CUTOFF_REPLAY, True).metadata(),
        cutoff_truncated_blocks=0, cutoff_unpublished_quantity=0,
        cutoff_truncation_contract=ReplayOptions(CUTOFF_REPLAY, True).cutoff_truncation)
    assert comparable_lineage(old) == comparable_lineage(new)
    new['cutoff_truncated_blocks'] = 1
    with pytest.raises(ValueError, match='truncation'):
        comparable_lineage(new)


def test_import_preserves_source_lineage_and_attests_the_target(tmp_path, monkeypatch):
    from algobench import formal_calibration_lineage
    monkeypatch.setattr(formal_calibration_lineage, 'scientific_code_identity', lambda: dict(content_sha256='b'*64))
    path, sha, pair = declaration(tmp_path)
    declared = load_compatibility_declaration(path, sha)
    source = tmp_path/'source'
    source.mkdir()
    for name in ('summary', 'date_median'):
        (source/(name+'.parquet')).write_bytes(name.encode())
    receipt = dict(status='complete', revision='r'*40, config_hash='c'*64, date='2026-04-22',
        source_universe_sha256='u'*64, candidate_retention_policy='none', archive_retained=False,
        archive_path=None, archive_sha256=None, archive_bytes=0,
        calibration_lineage=dict(scientific_code_sha256='a'*64,
            feature_scope_identity=pair['feature_scope_identity'], replay_options=DEFAULT_REPLAY_OPTIONS.metadata(),
            resolved_replay_options=DEFAULT_REPLAY_OPTIONS.resolve(is_sse=False).metadata(),
            trade_price_source='execution-v1', evidence_window='[09:30:00,09:35:00)',
            worker_count=1, observed_worker_count=1, no_evidence_codes=[]))
    for name in ('summary', 'date_median'):
        receipt[name+'_path'] = str(source/(name+'.parquet'))
        receipt[name+'_sha256'] = runner.sha256_file(Path(receipt[name+'_path']))
    runner.atomic_write_json(runner.completed_date_receipt_path(source, receipt['date']), receipt)
    kwargs = dict(source_root=source, output_root=tmp_path/'target', day=receipt['date'],
        config_hash='c'*64, revision='t'*40, source_universe_sha256='u'*64,
        candidate_retention_policy='none', archive_required=False, compatible_revisions=['r'*40],
        calibration_provenance=dict(feature_scope_identity=pair['feature_scope_identity']),
        replay_options=ReplayOptions(CUTOFF_REPLAY, True))
    with pytest.raises(ValueError, match='no compatibility declaration'):
        runner.import_compatible_completed_date(**kwargs)
    imported = runner.import_compatible_completed_date(**kwargs, compatibility_declaration=declared)
    assert imported['calibration_lineage'] == receipt['calibration_lineage']
    assert imported['reuse']['source_scientific_code_sha256'] == 'a'*64
    assert imported['reuse']['target_scientific_code_sha256'] == 'b'*64
    assert imported['reuse']['compatibility_declaration_sha256'] == sha
    runner.load_completed_date_receipt(runner.completed_date_receipt_path(tmp_path/'target', receipt['date']),
        runner.completed_date_identity(imported), calibration_provenance=kwargs['calibration_provenance'],
        replay_options=kwargs['replay_options'], candidate_retention_policy='none', archive_required=False,
        compatibility_declaration=declared)


def test_exact_thirty_fields_ignore_only_execution_and_archive_location_metadata(tmp_path):
    day = '2026-04-22'
    roots = [tmp_path/'s1', tmp_path/'s2']
    for index, root in enumerate(roots):
        root.mkdir()
        row = dict(date=day, code='000001', candidate_edge_count=0,
            sequence_cancel_first_count=0, sequence_replace_first_count=0)
        for name in runner.REGISTERED_SCALE_DEFAULTS:
            row.update({name+'__median': float('nan'), name+'__positive_count': 0,
                        name+'__zero_count': 0, name+'__missing_count': 0})
        row.update(input_identity='i'*64, fragment_sha256='f'*64, fragment_logical_fingerprint='l'*64,
            fragment_logical_fingerprint_kind='sufficient_histograms_v1', fragment_bytes=0,
            fragment_archive_member='date='+day+'/code=000001/candidates.parquet',
            metrics_json=json.dumps(dict(seconds=index+1)))
        summary, median = root/'summary.parquet', root/'date.parquet'
        pd.DataFrame([row]).to_parquet(summary, index=False)
        pd.DataFrame([dict(date=day, stock_day_count=1)]).to_parquet(median, index=False)
        options = DEFAULT_REPLAY_OPTIONS if index == 0 else ReplayOptions(CUTOFF_REPLAY, True)
        lineage = dict(scientific_code_sha256=str(index)*64, worker_lineage_sha256='w'*64,
            replay_options=options.metadata(), resolved_replay_options=options.resolve(is_sse=False).metadata(),
            worker_count=1, observed_worker_count=1, no_evidence_codes=[])
        receipt = dict(date=day, config_hash='c'*64, source_universe_sha256='u'*64,
            stock_day_count=1, candidate_edge_count=0, candidate_columns=['qty'],
            candidate_fingerprint_manifest_sha256='p'*64, calibration_lineage=lineage)
        for name, path in [('summary', summary), ('date_median', median)]:
            receipt[name+'_path'], receipt[name+'_sha256'] = str(path), runner.sha256_file(path)
        runner.atomic_write_json(runner.completed_date_receipt_path(root, day), receipt)
    result = compare_compatibility_date(*roots, day)
    assert result['status'] == 'exact' and len(result['statistics_columns']) == 30
    assert result['components']['source']['statistics_sha256'] == result['components']['target']['statistics_sha256']
    assert result['components']['source']['raw_summary_sha256'] != result['components']['target']['raw_summary_sha256']
