import json
from pathlib import Path
import shutil
import pandas as pd
import pytest

from algobench.c33_day_state import REQUIRED_TABLES, commit_day, day_identity, reusable_day, validate_day_package
from algobench.new_factor_prescreen_history import DayShardValidationError, _sha256


@pytest.fixture
def package(tmp_path):
    root = tmp_path / 'source'
    identity = day_identity(revision='a' * 40, contract_hash='b' * 64, day='2026-04-01', universe_hash='c' * 64)
    def write(name, value):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding='utf-8')
    business = dict(identity, complete_business_run=True, correctness_passed=True,
                    modules=list('QTLAWR'), tables={name: 1 for name in REQUIRED_TABLES})
    write('run_manifest.json', dict(identity, labels_accessed=False, l2_raw_disk_cache=False))
    write('business_result.json', business)
    result = dict(identity, business_revision=identity['revision'], complete_business_run=True, correctness_passed=True,
                  business_exit_code=0, business_wall_seconds=42., performance_passed=False)
    write('RESULT.json', result)
    receipts, contracts = {}, {}
    for name in REQUIRED_TABLES:
        path = root / 'tables' / f'{name}.parquet' / 'part-00000.parquet'
        path.parent.mkdir(parents=True)
        pd.DataFrame({'value': [1]}).to_parquet(path, index=False)
        if name != 'performance_daily':
            receipts[name] = dict(rows=1, row_groups=[{'rows': 1, 'part': path.name}])
            contracts[name] = dict(date=identity['date'], contract_hash=identity['contract_hash'])
    write('quality/table-readback.json', receipts)
    write('quality/table_contracts.json', contracts)
    files = [p for folder in ('tables', 'quality', 'report', 'performance') for p in (root / folder).rglob('*') if p.is_file()]
    files += [root / 'run_manifest.json', root / 'business_result.json']
    write('evidence/business-sha256.json', {p.relative_to(root).as_posix(): _sha256(p) for p in files})
    return root, identity


def test_daily_commit_reuses_verified_outputs_without_rerunning_builder(package, tmp_path):
    root, identity = package
    calls = []
    def build(path):
        calls.append(path)
        shutil.copytree(root, path)
    first = commit_day(output_root=tmp_path / 'result', identity=identity, build=build)
    second = commit_day(output_root=tmp_path / 'result', identity=identity, build=build)
    assert first['resume_used'] is False and second['resume_used'] is True
    assert len(calls) == 1
    assert first['commit_id'] == second['commit_id']
    target = tmp_path / 'result' / 'daily' / 'date=2026-04-01'
    assert reusable_day(target, identity=identity)
    assert not reusable_day(target, identity={**identity, 'revision': 'd' * 40})
    table = target / 'tables' / 'pair_recurrence.parquet' / 'part-00000.parquet'
    pd.DataFrame({'value': [2]}).to_parquet(table, index=False)
    assert not reusable_day(target, identity=identity)


def test_daily_commit_checks_component_inventory_even_when_component_hashes_match(package, tmp_path):
    root, identity = package
    commit_day(output_root=tmp_path / 'result', identity=identity, build=lambda path: shutil.copytree(root, path))
    target = tmp_path / 'result' / 'daily' / 'date=2026-04-01'
    path = target / 'day_commit.json'
    receipt = json.loads(path.read_text())
    receipt['components'][1] = receipt['components'][0]
    path.write_text(json.dumps(receipt))
    assert not reusable_day(target, identity=identity)


def test_partial_daily_run_is_not_committed_and_does_not_become_reusable(package, tmp_path):
    root, identity = package
    result = json.loads((root / 'RESULT.json').read_text())
    result['complete_business_run'] = False
    (root / 'RESULT.json').write_text(json.dumps(result))
    with pytest.raises(DayShardValidationError, match='complete correctly'):
        commit_day(output_root=tmp_path / 'result', identity=identity, build=lambda path: shutil.copytree(root, path))
    assert not (tmp_path / 'result' / 'daily' / 'date=2026-04-01').exists()


def test_daily_identity_rejects_paths_as_dates():
    with pytest.raises(ValueError):
        day_identity(revision='a' * 40, contract_hash='b' * 64, day='../outside', universe_hash='c' * 64)
