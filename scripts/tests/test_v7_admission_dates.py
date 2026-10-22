import pytest

from benchmark_open5m_calibration_v7 import DATES, parse_args


def arguments(tmp_path):
    names = ('config', 'kernel-bundle', 'dates-file', 'output-root', 'hot-root', 'formal-seed-root')
    args = [part for name in names for part in ('--'+name, str(tmp_path/name))]
    return args + ['--expected-revision', 'a'*40, '--expected-dates-sha256', 'b'*64]


def test_default_admission_requires_both_complete_dates(tmp_path):
    assert tuple(parse_args(arguments(tmp_path)).benchmark_dates) == DATES


def test_authorized_pressure_date_can_resume_independently(tmp_path):
    assert parse_args(arguments(tmp_path)+['--benchmark-dates', '2024-12-30']).benchmark_dates == ['2024-12-30']


@pytest.mark.parametrize('dates', [('2024-01-02',), ('2024-12-30', '2024-12-30')])
def test_invalid_admission_date_inventory_is_rejected(tmp_path, dates):
    with pytest.raises(SystemExit):
        parse_args(arguments(tmp_path)+['--benchmark-dates', *dates])
