import pytest

from algobench.formal_raw_bank_diagnostics import order_audit_worker_count


@pytest.mark.parametrize('workers', [1, 4, 12])
@pytest.mark.parametrize('mode', ['summary', 'both', 'full', None])
def test_worker_budget_matches_inline_summary_and_parallel_detail_paths(workers, mode):
    manifest = {} if mode is None else dict(order_audit_storage=mode)
    assert order_audit_worker_count(manifest, workers=workers) == (1 if mode == 'summary' else workers)


@pytest.mark.parametrize('workers', [0, 13, True, False, 1.5, '1', None])
def test_summary_keeps_the_configured_worker_validation(workers):
    with pytest.raises(ValueError, match='between one and twelve'):
        order_audit_worker_count(dict(order_audit_storage='summary'), workers=workers)
