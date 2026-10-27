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
