from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_open5m_kernel_campaign import validate_v7_date_exceptions
from run_open5m_v7_admission import Admission, select_cold_replicates


def cutoff():
    return dict(cutoff_truncated_blocks=1, cutoff_unpublished_quantity=3400,
        cutoff_truncations=[dict(code='002838', blocks=1, quantity=3400,
            source_identity='6c8c76eed6481aff163dde0cb75d3e293aa4d0f2021403e18f781d721be5ea37')])


def test_only_the_authorized_cutoff_identity_can_be_signed():
    validate_v7_date_exceptions('2025-09-02', cutoff())
    validate_v7_date_exceptions('2024-01-02', {})
    for day, changes in [('2025-09-03', {}), ('2025-09-02', dict(cutoff_truncated_blocks=2)),
                         ('2025-09-02', dict(cutoff_unpublished_quantity=3401))]:
        bad = {**cutoff(), **changes}
        with pytest.raises(ValueError, match='unexpected cutoff'):
            validate_v7_date_exceptions(day, bad)
    bad = deepcopy(cutoff())
    bad['cutoff_truncations'][0]['code'] = '000001'
    with pytest.raises(ValueError, match='unexpected cutoff'):
        validate_v7_date_exceptions('2025-09-02', bad)


def test_cold_admission_command_keeps_the_complete_pool_and_resources(tmp_path):
    args = SimpleNamespace(output_root=tmp_path/'out', hot_root=tmp_path/'hot', config=tmp_path/'config',
        expected_revision='r'*40, reference_root=tmp_path/'reference', source_gap_registry=tmp_path/'gaps',
        source_gap_registry_sha256='g'*64)
    admission = Admission(args)
    command = admission.command('2026-04-22', tmp_path/'out', tmp_path/'hot')
    assert '--codes' not in command and '--reuse-root' not in command
    assert command[command.index('--replay-version')+1] == 'szse-matching-episodes-v7'
    assert command[command.index('--compute-workers-after-extraction')+1] == '16'


def test_two_distinct_cold_runs_must_both_be_strictly_below_sixty_seconds():
    slow = dict(admitted=False, whole_command_seconds=72., guard_path='slow')
    first = dict(admitted=True, whole_command_seconds=58., guard_path='a')
    second = dict(admitted=True, whole_command_seconds=59., guard_path='b')
    assert select_cold_replicates([slow, first]) is None
    assert select_cold_replicates([first, first]) is None
    selected = select_cold_replicates([slow, first, second])
    assert selected['whole_command_seconds'] == 59. and len(selected['cold_replicates']) == 2
    assert select_cold_replicates([first, {**second, 'whole_command_seconds': 60.}]) is None
