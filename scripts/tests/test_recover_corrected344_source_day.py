import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import recover_corrected344_source_day as recovery
import run_open5m_raw_bank as raw_runner


def test_resume_arguments_preserve_frozen_scheduler_and_stock_priority(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[2]
    resources = json.loads((root / '因子/algobench/configs/szse_model328_resources_speed_v6.json').read_text())
    saved = dict(base_config=dict(path='base.yaml'), feature_manifest=dict(path='scope.json'),
        runtime=dict(path='runtime.json'), quote_tick_validation_root='quotes',
        scratch_root='scratch', range_priority_codes=['300059', '000001'])
    args = SimpleNamespace(expected_revision='frozen', object_publication_prefix='alias/bucket',
        object_publication_mount=tmp_path / 'mount')
    monkeypatch.setattr(raw_runner, 'run', lambda parsed: parsed)
    parsed = raw_runner.main(recovery.raw_resume_arguments(args, saved, resources,
        tmp_path / 'raw', tmp_path / 'hot', '2024-07-31'))
    assert parsed.resume and parsed.date == '2024-07-31'
    assert parsed.expected_revision == 'frozen'
    assert parsed.range_priority_code == saved['range_priority_codes']
    assert parsed.compute_workers == parsed.compute_workers_after_extraction == 16
    assert parsed.compute_memory_budget_gib * 1024**3 == resources['scheduler']['streaming_memory_budget_bytes']
    assert parsed.parser_threads == resources['scheduler']['parser_threads_per_stream']
    assert parsed.order_audit_storage == resources['order_audit_storage']
    assert parsed.stock_scoring_mode == resources['stock_scoring_mode']
    assert parsed.local_spool_root == tmp_path / 'hot/spool'


def test_production_arguments_keep_existing_business_attempt(tmp_path):
    script = str(tmp_path / 'scripts/run_corrected344_factor_production.py')
    argv = ['python', script, 'run', '--method', 'v3', '--resume-existing']
    for name in ('input-preflight', 'resource-config', 'output-root', 'hot-root', 'scratch-root', 'object-publication-mount'):
        argv.extend(['--' + name, name])
    argv.extend(['--attempt', 'production-r07', '--expected-revision', 'frozen',
        '--object-publication-prefix', 'alias/bucket'])
    args = recovery.production_arguments(argv, tmp_path)
    assert args.attempt == 'production-r07' and args.expected_revision == 'frozen'
    assert args.input_preflight == Path('input-preflight')
    with pytest.raises(ValueError):
        recovery.production_arguments(argv, tmp_path / 'different-checkout')


def test_completed_unsigned_output_is_accepted_without_recomputing():
    saved = dict(business_revision='frozen')
    result = dict(business_revision='frozen', dates=['2024-07-31'], passed=True)
    assert recovery.raw_recovery_mode(saved, result, 'frozen', '2024-07-31') == 'accept_completed'
    result.update(passed=False, error_type='ConnectionResetError')
    assert recovery.raw_recovery_mode(saved, result, 'frozen', '2024-07-31') == 'resume_interrupted'
    result['error_type'] = 'ValueError'
    with pytest.raises(ValueError):
        recovery.raw_recovery_mode(saved, result, 'frozen', '2024-07-31')
    result['passed'] = True
    with pytest.raises(ValueError):
        recovery.raw_recovery_mode(saved, result, 'different', '2024-07-31')
