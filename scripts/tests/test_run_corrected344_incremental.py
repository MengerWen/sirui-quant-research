import copy
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / '因子/algobench/src'), str(ROOT / 'lv2_snapshot_workspace/src')]
import run_corrected344_incremental as m
from run_corrected344_factor_production import capacity as original_capacity


def inputs():
    return dict(dates=['2026-07-01','2026-07-02','2026-07-03'], status='accepted',
                parameter_estimation_calls=0, identity=dict(runtime_sha256=m.RUNTIME_SHA))


def qualification():
    return dict(schema_version='corrected344-incremental-bank-acceptance-v1', status='accepted',
        phase='qualification', canonical_dates=['2026-07-01'], parent_acceptance_sha256='parent',
        inputs_complete_sha256='inputs', runtime_sha256=m.RUNTIME_SHA, columns=344,
        all_sources_and_merged_native_verified=True, monthly_scientific_audits_passed=True,
        guard_accepted=True, controller_exit=dict(exit_codes=[0]))


def test_qualification_and_bulk_partition_the_complete_increment_without_recomputing_first_day():
    a = m.phase_dates(inputs(), 'qualification', parent_sha='parent', inputs_sha='inputs')
    b = m.phase_dates(inputs(), 'bulk', qualification(), parent_sha='parent', inputs_sha='inputs')
    assert a == ['2026-07-01'] and b == ['2026-07-02','2026-07-03']
    assert a + b == inputs()['dates'] and not set(a) & set(b)


@pytest.mark.parametrize('change', [
    dict(canonical_dates=['2026-07-02']), dict(status='running'), dict(columns=343),
    dict(parent_acceptance_sha256='other'), dict(inputs_complete_sha256='other'),
    dict(runtime_sha256='other'), dict(all_sources_and_merged_native_verified=False),
    dict(monthly_scientific_audits_passed=False), dict(guard_accepted=False),
    dict(controller_exit=dict(exit_codes=[1])),
])
def test_bulk_requires_every_first_day_acceptance_boundary(change):
    receipt = qualification(); receipt.update(change)
    with pytest.raises(ValueError, match='fully accepted'):
        m.phase_dates(inputs(), 'bulk', receipt, parent_sha='parent', inputs_sha='inputs')


def test_increment_requires_frozen_parameters_and_unique_new_dates():
    for change in (dict(parameter_estimation_calls=1), dict(dates=['2026-06-30']),
                   dict(dates=['2026-07-01','2026-07-01']), dict(status='running')):
        value = inputs(); value.update(change)
        with pytest.raises(ValueError):
            m.phase_dates(value, 'qualification', parent_sha='parent', inputs_sha='inputs')
    with pytest.raises(ValueError):
        m.phase_dates(inputs(), 'bulk', parent_sha='parent', inputs_sha='inputs')


def test_reference_config_preserves_all_scientific_and_resource_settings():
    parent = dict(paths=dict(output_root='/old', source='/source'), feature=dict(window=5))
    current = copy.deepcopy(parent); current['paths']['output_root'] = str(Path('/new'))
    m.reference_config_only(parent, current, Path('/new'))
    current['feature']['window'] = 6
    with pytest.raises(ValueError, match='only its output root'):
        m.reference_config_only(parent, current, Path('/new'))
    assert parent['paths']['output_root'] == '/old'


ACCOUNT = dict(size=280_000_000_000, details=dict(quota=dict(quota=500_000_000_000)))
BASELINE = 410_773_425_621


def test_all_incremental_banks_share_the_original_envelope_without_double_counting_external_results():
    capacity = m.combined_capacity(original_capacity, external_retained=40_000_000_000, total=81)
    for _ in range(2):
        value = capacity(ACCOUNT, baseline=BASELINE, retained=1_000_000_000,
                         completed=5, daily_bytes=900_000_000, reserve_full_run=True)
        assert value['retained_task_bytes'] == 41_000_000_000
        assert value['planned_peak_bytes'] == 498_773_425_621
        assert value['projected_retained_bytes'] == 41_000_000_000 + 900_000_000 / 5 * 76 * 1.25
        assert value['current_bank_retained_bytes'] == 1_000_000_000


def test_capacity_forecast_uses_only_current_bank_daily_growth():
    capacity = m.combined_capacity(original_capacity, external_retained=40_000_000_000, total=81)
    with pytest.raises(ValueError, match='forecast exceeds'):
        capacity(ACCOUNT, baseline=BASELINE, retained=2_000_000_000,
                 completed=5, daily_bytes=1_900_000_000)


def test_resume_capacity_keeps_native_retained_coverage_while_receipts_are_revalidated():
    capacity = m.combined_capacity(original_capacity, external_retained=40_000_000_000, total=81,
        retained_floor=300_000_000, daily_floor=250_000_000, completed_floor=5)
    value = capacity(ACCOUNT, baseline=BASELINE, retained=0, completed=0, daily_bytes=0, total=601)
    assert value['retained_task_bytes'] == 40_300_000_000 and value['completed_dates'] == 5
    assert value['projected_retained_bytes'] == 40_300_000_000 + 250_000_000 / 5 * 76 * 1.25


def test_resume_before_first_date_keeps_only_its_retained_control_objects():
    capacity = m.combined_capacity(original_capacity, external_retained=40_000_000_000, total=1,
                                  retained_floor=1000)
    value = capacity(ACCOUNT, baseline=BASELINE, retained=0)
    assert value['retained_task_bytes'] == 40_000_001_000
    assert value['completed_dates'] == 0 and value['projected_retained_bytes'] is None


def test_production_arguments_reuse_selection_and_resources_with_independent_task_paths():
    root = Path('/source')
    command = ['python',str(root / 'scripts/run_corrected344_factor_production.py'),'run']
    names = ('input-preflight','accepted-preflight','state-root','resource-config','output-root',
             'scratch-root','hot-root','account-baseline','complete-process-sample',
             'selected-execution-compatibility','object-publication-mount','expected-revision',
             'attempt','expected-sample-sha256','object-publication-prefix')
    for name in names:
        command += ['--'+name, '/original/'+name]
    command += ['--method','v3','--overlap-days','2','--resume-existing','--resume-existing']
    args = m.production_arguments(command, root, 'corrected344-v3-production-20261101T030000Z', 'qualification')
    assert args.overlap_days == 1 and not args.resume_existing
    assert args.attempt == 'incremental-qualification-r01'
    assert args.output_root.parent.name == 'corrected344-v3-production-20261101T030000Z'
    assert args.state_root.name == args.output_root.parent.name
    assert args.scratch_root == args.hot_root / 'scratch'
    assert args.resource_config == Path('/original/resource-config')
    assert args.complete_process_sample == Path('/original/complete-process-sample')
    with pytest.raises(ValueError, match='UTC namespace'):
        m.production_arguments(command, root, 'original-bank', 'bulk')


def test_capacity_context_restores_the_original_function_after_source_failure():
    original, replacement = object(), object()
    production = SimpleNamespace(capacity=original)
    with pytest.raises(RuntimeError):
        with m.capacity_override(production, replacement):
            assert production.capacity is replacement
            raise RuntimeError('source failure')
    assert production.capacity is original
