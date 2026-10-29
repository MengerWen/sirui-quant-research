from copy import deepcopy
import json

import numpy as np
import pandas as pd
import pytest

from algobench.formal_raw_bank_diagnostics import verify_in_memory_order_audits, verify_published_order_audits
from algobench.formal_derived_fragments import prepare_raw_bank_audit, write_raw_bank_audit_fragments
from algobench.formal_day_buckets import merge_day_fragments, read_day_bucket_table
from algobench.formal_raw_consensus_audit import maximum_audit
from algobench.formal_model328_manifest import content_hash

DAY, CODE, WINDOW = '2026-01-13', '000001', 'win_0930_0935'


def audit_case():
    from test_formal_f63_scale_audit import example as scale_example
    from test_formal_response_audit import example as response_example
    scale, scale_summary = scale_example('U')
    response, response_summary = response_example()
    pieces = []
    audit = maximum_audit(np.array([3, 1, 2]), ['a', 'b'],
        dict(a=[.5, 0., np.nan], b=[.5, 0., .7]), dict(a=[True]*3, b=[True]*3), [True]*3,
        dict(buy=[True, False, True], sell=[False, True, False], unknown=[False]*3), evidence_sink=pieces.append)
    tables = dict(raw_consensus_orders=pd.DataFrame(dict(mechanism_group=np.zeros(3, dtype=np.int8), **pieces[0])),
        f63_scale_comparison=scale, response_template_winners=response,
        f40_matching_edges=pd.DataFrame(dict(episode_id=[7], source_order_id=[1], replacement_order_id=[3],
            W=[.8], episode_end_seq=[10], replacement_submit_seq=[12])))
    stock = dict(code=CODE, mechanism_audit=dict(order_audit_group_order=['all'], directional_maxima={'all': audit}),
        f63_scale_comparison=scale_summary, response_template_winners=response_summary,
        f40_matching=[dict(matched_edge_count=1)])
    return tables, stock


@pytest.mark.parametrize('already_prepared', [False, True])
def test_memory_and_persisted_audits_have_identical_counts_and_logical_hashes(tmp_path, already_prepared):
    tables, stock = audit_case()
    if already_prepared:
        tables = {kind: prepare_raw_bank_audit(kind, table, date=DAY, code=CODE)[0]
                  for kind, table in tables.items()}
    prepared, summary = verify_in_memory_order_audits(tables, stock, date=DAY, code=CODE, window_token=WINDOW)
    assert summary['passed'] and all(row['anomaly_count'] == 0 for row in summary['tables'].values())
    assert summary['content_sha256'] == content_hash({k: v for k, v in summary.items() if k != 'content_sha256'})
    fragments = write_raw_bank_audit_fragments(tmp_path / 'hot', run_id='audit', date=DAY,
        code=CODE, tables=prepared, metadata={})
    merge_day_fragments(fragments, output_root=tmp_path / 'out', scratch_root=tmp_path / 'hot',
        date=DAY, window_token=WINDOW, bucket_count=1)
    manifest = dict(date=DAY, factor_window_token=WINDOW, stock_proxy_bank_telemetry=[stock])
    persisted = verify_published_order_audits(tmp_path / 'out', manifest)
    assert persisted['row_counts'] == summary['row_counts']
    assert persisted['evidence_sha256'] == summary['evidence_sha256']
    for kind in prepared:
        table, entry = read_day_bucket_table(tmp_path / 'out', kind=kind, date=DAY, code=CODE, window_token=WINDOW)
        assert table.num_rows == summary['tables'][kind]['row_count']
        assert entry['logical_fingerprint'] == summary['tables'][kind]['logical_fingerprint']
    # The retained summary contains no per-order observations.
    assert 'order_id' not in json.dumps(summary)


@pytest.mark.parametrize('kind', ['raw_consensus_orders', 'f63_scale_comparison',
    'response_template_winners', 'f40_matching_edges'])
def test_both_paths_reject_the_same_changed_scientific_counts(tmp_path, kind):
    tables, stock = audit_case()
    prepared, _ = verify_in_memory_order_audits(tables, stock, date=DAY, code=CODE, window_token=WINDOW)
    fragments = write_raw_bank_audit_fragments(tmp_path / 'hot', run_id='audit', date=DAY,
        code=CODE, tables=prepared, metadata={})
    merge_day_fragments(fragments, output_root=tmp_path / 'out', scratch_root=tmp_path / 'hot',
        date=DAY, window_token=WINDOW, bucket_count=1)
    changed = deepcopy(stock)
    if kind == 'raw_consensus_orders':
        changed['mechanism_audit']['directional_maxima']['all']['by_side']['buy']['order_count'] += 1
    elif kind == 'f40_matching_edges':
        changed['f40_matching'][0]['matched_edge_count'] += 1
    else:
        changed[kind]['order_count'] += 1
    with pytest.raises(ValueError):
        verify_in_memory_order_audits(prepared, changed, date=DAY, code=CODE, window_token=WINDOW)
    manifest = dict(date=DAY, factor_window_token=WINDOW, stock_proxy_bank_telemetry=[changed])
    with pytest.raises(ValueError):
        verify_published_order_audits(tmp_path / 'out', manifest)


@pytest.mark.parametrize('mode', ['summary', 'both'])
def test_committed_summary_retains_complete_checks_and_samples_compare_readback(tmp_path, mode):
    from algobench.formal_order_audit_storage import write_stock_order_audits, memory_summary_inventory
    from algobench.formal_raw_bank_diagnostics import validate_order_audit_verification
    from algobench.formal_day_buckets import formal_day_bucket_root
    tables, stock = audit_case()
    _, expected = verify_in_memory_order_audits(tables, stock, date=DAY, code=CODE, window_token=WINDOW)
    fragments = write_stock_order_audits(tmp_path/'hot', run_id='summary', date=DAY, code=CODE,
        tables=tables, stock=stock, mode=mode,
        metadata=dict(factor_window_token=WINDOW, input_status='available'))
    assert {value.kind for value in fragments} == ({'order_audit_summary'} if mode == 'summary'
        else {'order_audit_summary', *tables})
    merge_day_fragments(fragments, output_root=tmp_path/'out', scratch_root=tmp_path/'hot',
        date=DAY, window_token=WINDOW, bucket_count=1)
    manifest = dict(date=DAY, factor_window_token=WINDOW, stock_proxy_bank_telemetry=[stock],
        expected_codes=[CODE], no_evidence_codes=[], order_audit_storage=mode)
    result = verify_published_order_audits(tmp_path/'out', manifest, workers=12 if mode == 'summary' else 1)
    assert result['verification_workers'] == 1
    assert result['row_counts'] == expected['row_counts']
    assert result['evidence_sha256'] == expected['evidence_sha256']
    assert validate_order_audit_verification(tmp_path/'out', manifest, result) == result
    root = formal_day_bucket_root(tmp_path/'out', DAY, window_token=WINDOW)
    bucket = json.loads((root/'manifest.json').read_text(encoding='utf-8'))
    if mode == 'both':
        from pathlib import Path
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[3]/'scripts'))
        from benchmark_factor_speed_gate import comparable_derived_kinds, canonical_science
        from compare_formal_window_outputs import _stable_artifact_payload
        baseline = deepcopy(bucket)
        del baseline['metadata']['entries']['order_audit_summary']
        assert comparable_derived_kinds([baseline, bucket], [{}, result]) == sorted(tables)
        changed_receipt = {**result, 'memory_summary_sha256': '0'*64}
        with pytest.raises(ValueError, match='memory receipt'):
            comparable_derived_kinds([baseline, bucket], [{}, changed_receipt])
        science = dict(exactness=[], calibration=dict(manifests=[dict(path='bucket', stable=_stable_artifact_payload(bucket))]))
        expected_science = deepcopy(science)
        summary_rows = expected_science['calibration']['manifests'][0]['stable']['entries'].pop('order_audit_summary')
        expected_science['calibration']['manifests'][0]['stable']['row_count'] -= sum(row['row_count'] for row in summary_rows.values())
        assert canonical_science(science, memory_summary_bucket=bucket, memory_verification=result) == expected_science
        assert canonical_science(science) != expected_science
        with pytest.raises(ValueError, match='memory receipt'):
            canonical_science(science, memory_summary_bucket=bucket, memory_verification=changed_receipt)
        changed_science = deepcopy(science)
        changed_science['calibration']['manifests'][0]['stable']['row_count'] += 1
        with pytest.raises(ValueError, match='scientific bucket projection'):
            canonical_science(changed_science, memory_summary_bucket=bucket, memory_verification=result)
    changed = deepcopy(manifest)
    changed['stock_proxy_bank_telemetry'][0]['f40_matching'][0]['matched_edge_count'] += 1
    with pytest.raises(ValueError, match='scientific evidence'):
        memory_summary_inventory(changed, bucket)


@pytest.mark.parametrize('mode', ['summary', 'both'])
def test_unavailable_stock_summary_has_no_scored_order_evidence(tmp_path, mode):
    from algobench.formal_order_audit_storage import write_stock_order_audits
    fragments = write_stock_order_audits(tmp_path/'hot', run_id='empty', date=DAY, code=CODE,
        tables={}, stock={}, mode=mode,
        metadata=dict(factor_window_token=WINDOW, input_status='no_evidence'))
    merge_day_fragments(fragments, output_root=tmp_path/'out', scratch_root=tmp_path/'hot',
        date=DAY, window_token=WINDOW, bucket_count=1)
    manifest = dict(date=DAY, factor_window_token=WINDOW, stock_proxy_bank_telemetry=[],
        expected_codes=[CODE], no_evidence_codes=[CODE], order_audit_storage=mode)
    assert all(value == 0 for value in verify_published_order_audits(tmp_path/'out', manifest)['row_counts'].values())


def test_policy_keeps_p75_and_all_speed_dates_on_both_paths():
    from algobench.formal_order_audit_storage import resolve_order_audit_storage, ORDER_AUDIT_SAMPLE_DATES
    assert all(resolve_order_audit_storage('memory_summary', day) == 'both' for day in ORDER_AUDIT_SAMPLE_DATES)
    assert resolve_order_audit_storage('memory_summary', DAY) == 'summary'
    assert resolve_order_audit_storage('full', DAY) == 'full'


def test_summary_day_completion_binds_retained_files_and_is_idempotent(tmp_path, monkeypatch):
    tmp_path = tmp_path.parent/'r'
    import hashlib
    from pathlib import Path
    import sys
    from types import SimpleNamespace
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]/'scripts'))
    import release_model328_order_audits as release
    from algobench.formal_order_audit_storage import write_stock_order_audits, summary_completion, SUMMARY_COMPLETION_NAME
    from algobench.formal_day_buckets import formal_day_bucket_root
    from algobench.formal_corrected344_manifest import load_corrected344_manifest
    from algobench.formal_factor_run_schedule import SOURCES
    from algobench.paths import formal_l2_availability_path, formal_l2_availability_manifest_path
    root = tmp_path/'outputs/sirui/published/szse-model328-factor-bank/summary'
    raw = root/'old256/runs'/DAY/'r01'
    hot = tmp_path/'hot'
    tables, stock = audit_case()
    fragments = write_stock_order_audits(hot, run_id='retain', date=DAY, code=CODE, tables=tables,
        stock=stock, mode='summary', metadata=dict(factor_window_token=WINDOW, input_status='available'))
    merge_day_fragments(fragments, output_root=raw, scratch_root=hot,
        date=DAY, window_token=WINDOW, bucket_count=1)
    manifest = dict(date=DAY, factor_window_token=WINDOW, stock_proxy_bank_telemetry=[stock],
        expected_codes=[CODE], no_evidence_codes=[], order_audit_storage='summary')
    audit = verify_published_order_audits(raw, manifest)
    def digest(path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding='utf-8')
        return digest(path)
    def read(path, *, optional=False, with_sha256=False):
        path = Path(path)
        if optional and not path.is_file():
            return None
        value = json.loads(path.read_text(encoding='utf-8'))
        return (value, digest(path)) if with_sha256 else value
    identity = dict(resource_configs={'order_audit_storage': 'memory_summary'}, stock_keys_sha256={DAY: content_hash([CODE])})
    panel, telemetry = raw/'factors.parquet', raw/'telemetry.json'
    write(panel, {'factor': .5})
    write(telemetry, manifest)
    acceptance = dict(passed=True, business_correctness_passed=True, dates=[DAY], formal_column_count=272,
        order_audits=[audit], state_comparisons=[True], purpose_comparisons=[True], context_comparisons=[True],
        panel_invariants=[True], factor_files=[dict(path=str(panel), sha256=digest(panel))],
        factor_manifest_files=[dict(path=str(telemetry), file_sha256=digest(telemetry))])
    accepted_path = raw/'acceptance.json'
    write(accepted_path, acceptance)
    receipts = {source: dict(attempt='r01', artifacts=[dict(path=str(accepted_path), sha256=digest(accepted_path))])
                for source in (*SOURCES, 'model328')}
    base = lambda day, source: Path('day_receipts')/day/source
    for source in receipts:
        for name in ('receipt.json', 'COMMIT.json'):
            write(root/base(DAY, source)/name, {})
    for path in (formal_l2_availability_path(raw, DAY, window_token=WINDOW),
                 formal_l2_availability_manifest_path(raw, DAY, window_token=WINDOW),
                 raw/'FACTOR_BANK_RESULT.json', root/'run_identity.json'):
        write(path, {})
    store = SimpleNamespace(root=root, hot_root=hot, identity=identity, identity_hash=content_hash(identity),
        manifest=load_corrected344_manifest(), load=lambda day, source: receipts[source], _base=base,
        _hash=digest, publisher=SimpleNamespace(read_json=read),
        write_json=lambda relative, value: write(root/relative, value))
    class Objects:
        def head(self, key):
            return dict(key=key)
        def hash(self, item):
            return digest(tmp_path/item['key'])
    monkeypatch.setattr(release, 'MOUNT', tmp_path.resolve())
    monkeypatch.setattr(release, 'VersioningObjects', Objects)
    monkeypatch.setattr(release, 'read_path', lambda objects, path:
        (read(path), dict(path=str(path), sha256=digest(path))))
    monkeypatch.setattr(release, 'release_day', lambda *args: pytest.fail('summary retention uses its own completion'))
    result = release.finalize_accepted_day(store, DAY, shared_worker_runtime=True)
    assert release.finalize_accepted_day(store, DAY, shared_worker_runtime=True) == result
    bucket = formal_day_bucket_root(raw, DAY, window_token=WINDOW)
    saved = summary_completion(bucket, publisher=store.publisher, run_identity_sha256=store.identity_hash)
    assert saved['original_order_validation'] == audit
    assert any('order_audit_summary' in row['path'] for row in saved['retained'])
    changed = deepcopy(saved)
    changed['retained'][0]['path'] = str(tmp_path/'outside.json')
    changed['content_sha256'] = content_hash({key: value for key, value in changed.items() if key != 'content_sha256'})
    write(bucket/SUMMARY_COMPLETION_NAME, changed)
    with pytest.raises(ValueError, match='completion paths'):
        summary_completion(bucket, publisher=store.publisher, run_identity_sha256=store.identity_hash)
    write(bucket/SUMMARY_COMPLETION_NAME, saved)
    write(panel, {'factor': .6})
    with pytest.raises(ValueError, match='accepted bytes'):
        release.finalize_accepted_day(store, DAY, shared_worker_runtime=True)
