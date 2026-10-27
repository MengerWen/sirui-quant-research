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
