import importlib.util
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[1] / 'run_sse_public340_factor_production.py'
spec = importlib.util.spec_from_file_location('sse_production_test_entry',PATH)
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)


def test_bounded_entry_rejects_full_period_and_duplicate_or_unordered_days():
    for selected in ([f'2024-01-{n:02}' for n in range(2,6)], ['2024-01-02']*2,
                     ['2024-01-03','2024-01-02']):
        with pytest.raises(ValueError):
            entry.dates(selected)
    assert entry.dates(['2024-01-02','2024-01-03']) == ('2024-01-02','2024-01-03')


def test_stock_and_run_share_one_explicit_resource_and_identity_contract():
    args = entry.parser().parse_args(['stock','--date','2024-10-29','--code','600584',
        '--expected-revision','a'*40])
    assert args.workers == 16 and args.attempt == 'h4-r01'
    assert args.output.is_relative_to(Path('/home/wenjie/hdd-store/outputs/sirui'))
