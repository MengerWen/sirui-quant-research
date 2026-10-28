def test_bounded_z3_bank_supports_order_finalization_without_using_production_root(monkeypatch):
    import os
    from pathlib import Path
    from run_factor_computation_z3 import OUTPUT, TASK
    import release_model328_order_audits as retention
    from algobench.formal_accepted_detail_retention import current_production_bank

    monkeypatch.setattr(retention, 'MOUNT', Path(os.path.abspath(retention.MOUNT)))
    assert retention.key(OUTPUT / 'z3-d-r01') == (
        'outputs/sirui/published/szse-model328-factor-bank/' + TASK + '/z3-d-r01')
    assert not current_production_bank(OUTPUT)


def test_empty_input_gap_is_zero_and_observed_gap_remains_explicit():
    from verify_factor_computation_z3 import gap_frame
    manifest = dict(date='2026-03-19', expected_codes=['000001', '000002'], no_evidence_codes=['000002'],
        stock_proxy_bank_telemetry=[dict(code='000001', special_positive_gap_edges=7)])
    frame = gap_frame(manifest).set_index('code')
    assert frame.special_positive_gap_edges.to_dict() == {'000001': 7, '000002': 0}


def test_storage_admission_keeps_one_gib_after_the_remaining_control_writes(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    import pytest
    import cleanup_wangly_s3
    import _open5m_t1_storage
    import run_factor_computation_z3 as z3

    evidence = tmp_path / 'reports/2026-10/2026-10-26-factor-computation-evidence/z2-final-delivery-audit.json'
    evidence.parent.mkdir(parents=True)
    evidence.write_text(json.dumps({'storage': {'budget': {
        'quota_bytes': 500_000_000_000, 'conservative_bytes': 438_388_839_695}}}), encoding='utf-8')
    monkeypatch.setattr(z3, 'ROOT', tmp_path)
    monkeypatch.setattr(cleanup_wangly_s3, 'Objects', lambda **kwargs: SimpleNamespace(account=lambda: {
        'size': 277_511_904_104, 'details': {'quota': {'quota': 500_000_000_000}}}))
    sizes = {z3.CONTROL: 1024**2, z3.HOT: 300 * 1024**2}
    monkeypatch.setattr(_open5m_t1_storage, 'local_bytes', sizes.__getitem__)
    required = 1024**3 + 63 * 1024**2
    available = [required]
    monkeypatch.setattr(z3.subprocess, 'check_output', lambda *args, **kwargs:
        f'/dev/sdi2 {10_000_000-available[0]//1024} 10000000 10000000\n')
    result = z3.checkpoint()
    assert result['system_available_bytes'] == result['required_system_free_bytes'] == required
    assert result['system_free_reserve_bytes'] == 1024**3
    assert result['planned_peak_bytes'] == 487_863_676_175
    available[0] -= 1024
    with pytest.raises(ValueError, match='storage admission failed'):
        z3.checkpoint()
    available[0] = 2 * 1024**3
    sizes[z3.CONTROL] = 64 * 1024**2 + 1
    with pytest.raises(ValueError, match='storage admission failed'):
        z3.checkpoint()
    sizes[z3.CONTROL] = 1024**2
    sizes[z3.HOT] = 8 * 1024**3 + 1
    with pytest.raises(ValueError, match='storage admission failed'):
        z3.checkpoint()
