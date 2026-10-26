from copy import deepcopy
import json
from pathlib import Path

import pytest

from benchmark_production_pair_days import selected_dates, execution_variants, verify_selection


@pytest.mark.parametrize('nested', [False, True])
def test_matrix_binds_existing_account_capacity_receipt_bytes(tmp_path, nested):
    import hashlib
    from benchmark_production_pair_days import capacity_reference
    budget = dict(conservative_bytes=438_388_839_695, quota_bytes=500_000_000_000,
        planned_peak_bytes=475_304_072_022)
    document = dict(passed=True, time='2026-10-27T00:00:00Z', storage={'budget':budget}) if nested else budget
    path = tmp_path/'capacity.json'
    path.write_text(json.dumps(document))
    matrix = dict(account_capacity_evidence=str(path), expected_capacity_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    reference = capacity_reference(matrix)
    assert reference['conservative_bytes'] == budget['conservative_bytes']
    assert reference['quota_bytes'] == budget['quota_bytes']
    path.write_text(json.dumps(dict(budget, conservative_bytes=200_000_000_000)))
    with pytest.raises(ValueError, match='changed'):
        capacity_reference(matrix)


def test_matrix_capacity_keeps_conservative_floor_when_summary_lags():
    from benchmark_production_pair_days import matrix_capacity_budget, RETAINED_BYTES
    from run_corrected344_factor_production import TEMPORARY_BUDGET, RESERVE
    account = dict(size=265_318_479_772, details={'quota':{'quota':500_000_000_000}})
    reference = dict(conservative_bytes=438_388_839_695, quota_bytes=500_000_000_000)
    before = matrix_capacity_budget(account, 0, reference)
    after = matrix_capacity_budget(account, 1024**3, reference)
    assert before['conservative_bytes'] == reference['conservative_bytes']
    assert after['conservative_bytes'] == reference['conservative_bytes']+1024**3
    assert before['planned_peak_bytes'] == after['planned_peak_bytes'] == reference['conservative_bytes']+RETAINED_BYTES+TEMPORARY_BUDGET+RESERVE
    with pytest.raises(ValueError, match='budget exceeded'):
        matrix_capacity_budget(account, 0, dict(reference, conservative_bytes=480_000_000_000))
    with pytest.raises(ValueError, match='quota'):
        matrix_capacity_budget(account, 0, dict(reference, quota_bytes=600_000_000_000))


def test_bounded_dates_follow_calendar_across_weekend_and_reject_gaps():
    calendar = ['2024-10-10', '2024-10-11', '2024-10-14', '2024-10-15']
    assert selected_dates(calendar, calendar[1:]) == calendar[1:]
    assert selected_dates(calendar, calendar[:2]) == calendar[:2]
    for dates in (calendar, calendar[:1], calendar[::2], calendar[:2][::-1], [calendar[0]]*2):
        with pytest.raises(ValueError):
            selected_dates(calendar, dates)


def test_matrix_changes_only_execution_shard_switch_and_day_overlap():
    root = Path(__file__).resolve().parents[3]
    config = json.loads((root/'因子/algobench/configs/szse_model328_resources_v1.json').read_text())
    original = deepcopy(config)
    rows = execution_variants(config)
    assert [(row['overlap_days'], row['resources']['production_pair_sharding']['enabled']) for row in rows] == [
        (1, False), (1, True), (2, False), (2, True)]
    for row in rows:
        candidate = deepcopy(row['resources'])
        candidate['production_pair_sharding']['enabled'] = False
        assert candidate == config
    assert config == original


def test_matrix_refuses_missing_t1_or_sample_before_any_execution(tmp_path, monkeypatch):
    import run_corrected344_factor_production as production
    import benchmark_corrected344_factors as benchmark
    from algobench.formal_model328_manifest import content_hash
    monkeypatch.setattr(production, 'revision', lambda expected:expected)
    monkeypatch.setattr(benchmark, 'verify_preflight_files', lambda seed:None)
    seed = dict(scope_runtime_mode='z3_c_old_runtime', fixed_inputs={'runtime':{'path':str(tmp_path/'runtime.json')}})
    seed['content_sha256'] = content_hash(seed)
    path = tmp_path/'seed.json'
    path.write_text(json.dumps(seed))
    (tmp_path/'runtime.json').write_text('{}')
    with pytest.raises((ValueError, KeyError)):
        verify_selection(dict(revision='revision', seed_preflight=str(path)))


def test_prepared_matrix_guards_accept_cpu_progress_during_silent_heavy_stocks(tmp_path, monkeypatch):
    import argparse
    import shlex
    import pandas as pd
    import benchmark_production_pair_days as matrix
    import algobench.config as config_module
    import algobench.formal_reference as reference
    import algobench.formal_quote_tick_cache as quotes
    import algobench.formal_raw_bank_startup as startup
    root = Path(__file__).resolve().parents[3]
    resources = json.loads((root/'因子/algobench/configs/szse_model328_resources_v1.json').read_text())
    resources.update(watchdog_idle_seconds=420, watchdog_check_seconds=15)
    resource = tmp_path/'resources.json'
    resource.write_text(json.dumps(resources))
    capacity = tmp_path/'capacity.json'
    capacity.write_text(json.dumps(dict(conservative_bytes=438_388_839_695, quota_bytes=500_000_000_000)))
    import hashlib
    dates = ['2024-10-11', '2024-10-14']
    seed = dict(config={'path':'accepted-config'}, feature_manifest={'path':'accepted-scope'})
    monkeypatch.setattr(matrix, 'verify_selection', lambda _: (seed, {}, {}, {}, {'accepted':True}))
    monkeypatch.setattr(matrix, 'storage_checkpoint', lambda _: {'retained_bytes':0})
    monkeypatch.setattr(config_module, 'load_config', lambda _: object())
    monkeypatch.setattr(reference, 'load_formal_universe', lambda *_: pd.DataFrame(
        {'date':dates, 'code':['000001', '000001']}))
    monkeypatch.setattr(quotes, 'load_cached_quote_tick_validations', lambda *a, **k:
        {day:{'validation_hash':'quote-'+day} for day in dates})
    monkeypatch.setattr(startup, 'python_runtime_identity', lambda: {'test_runtime':True})
    seed['quote_tick_validation_root'] = 'accepted-quotes'
    state = tmp_path/'state'
    matrix.prepare(argparse.Namespace(state_root=state, hot_root=tmp_path/'hot',
        output_root=tmp_path/'outputs', expected_revision='revision', dates=dates,
        seed_preflight=tmp_path/'seed.json', resource_config=resource,
        complete_process_sample=tmp_path/'sample.json', expected_sample_sha256='a'*64,
        account_capacity_evidence=capacity, expected_capacity_sha256=hashlib.sha256(capacity.read_bytes()).hexdigest(),
        object_publication_prefix='test-prefix', object_publication_mount=tmp_path/'mount'))
    commands = [shlex.split(line) for line in (state/'run-matrix.sh').read_text(encoding='utf-8').splitlines()
        if 'run_guarded.py' in line]
    assert len(commands) == 5
    bodies = [command[command.index('--')+1:] for command in commands]
    assert sum('run' in command for command in bodies) == 4
    assert sum('compare' in command for command in bodies) == 1
    for command in commands:
        guard = command[:command.index('--')]
        assert '--watchdog-cpu-progress' in guard
        assert guard[guard.index('--watchdog-timeout')+1] == '420'
        assert guard[guard.index('--watchdog-check-interval')+1] == '15'
        assert guard[guard.index('--lock-name')+1] == 'heavy_task'
        assert guard[guard.index('--trading-window')+1] == 'freeze'
