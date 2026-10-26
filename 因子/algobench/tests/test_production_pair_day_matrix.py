from copy import deepcopy
import json
from pathlib import Path

import pytest

from benchmark_production_pair_days import selected_dates, execution_variants, verify_selection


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
