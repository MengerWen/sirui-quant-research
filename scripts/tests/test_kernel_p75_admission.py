"""正式任务只能使用当前合同、完整P75参照日的60秒凭证。"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_open5m_kernel_campaign as campaign


def evidence():
    expected = dict(scientific_code_sha256='s'*64, config_hash='c'*64,
        source_universe_sha256='u'*64, stock_day_count=2889)
    proof = dict(schema_version='open5m-kernel-p75-admission-v1',
        date='2026-04-22', fresh_empty_numba_cache=True, reused_daily_results=False,
        statistics_exact=True, input_identity_exact=True, candidate_fingerprints_exact=True,
        revision='a'*40)
    receipt = dict(date='2026-04-22', status='complete', revision='a'*40,
        config_hash='c'*64, source_universe_sha256='u'*64, stock_day_count=2889,
        candidate_retention_policy='none', archive_retained=False,
        calibration_lineage=dict(scientific_code_sha256='s'*64))
    guard = dict(exit_code=0, git_revision='a'*40, killed_by_guard=False,
        resource_usage=dict(wall_seconds=59., memory_peak_bytes=9*1024**3, swap_peak_bytes=0),
        cpu_quota='1600%', memory_max='100G', watchdog=dict(triggered=False),
        scope=dict(events_delta=dict(oom=0, oom_kill=0, max=0)),
        argv=['python', 'scripts/run_open5m_kernel_calibration_szse_history.py',
            '--revision', 'a'*40, '--extract-workers', '1', '--compute-queue-depth', '32',
            '--start-date', '2026-04-22', '--end-date', '2026-04-22',
            '--compute-workers', '12', '--compute-workers-after-extraction', '16',
            '--parser-threads', '4', '--materialized-day-limit', '1',
            '--candidate-retention', 'none', '--large-stock-shards', '16',
            '--compute-memory-budget-gib', '64', '--compute-memory-bytes-per-input-row', '26000'])
    return proof, guard, receipt, expected


def test_complete_p75_command_under_sixty_seconds_is_admitted():
    assert campaign.validate_p75_performance(*evidence())['whole_command_seconds'] == 59.


@pytest.mark.parametrize('fault', ['timeout', 'boundary', 'nan', 'light_day', 'subset',
    'old_science', 'old_config', 'old_universe', 'failed_guard', 'guard_revision',
    'reused', 'warm', 'inexact', 'oom', 'wrong_workers', 'other_date_argument', 'codes',
    'queue', 'extract', 'row_budget', 'command_revision'])
def test_ineligible_reference_cannot_admit_formal_work(fault):
    proof, guard, receipt, expected = evidence()
    if fault in ('timeout', 'boundary', 'nan'):
        guard['resource_usage']['wall_seconds'] = {'timeout':131.85, 'boundary':60., 'nan':float('nan')}[fault]
    elif fault == 'light_day':proof['date'] = '2025-04-02'
    elif fault == 'subset':receipt['stock_day_count'] = 10
    elif fault == 'old_science':receipt['calibration_lineage']['scientific_code_sha256'] = 'b'*64
    elif fault == 'old_config':receipt['config_hash'] = 'b'*64
    elif fault == 'old_universe':receipt['source_universe_sha256'] = 'b'*64
    elif fault == 'failed_guard':guard['exit_code'] = 1
    elif fault == 'guard_revision':guard['git_revision'] = 'b'*40
    elif fault == 'reused':proof['reused_daily_results'] = True
    elif fault == 'warm':proof['fresh_empty_numba_cache'] = False
    elif fault == 'inexact':proof['candidate_fingerprints_exact'] = False
    elif fault == 'oom':guard['scope']['events_delta']['oom'] = 1
    elif fault == 'wrong_workers':guard['argv'][guard['argv'].index('--compute-workers-after-extraction')+1] = '8'
    elif fault == 'other_date_argument':guard['argv'][guard['argv'].index('--start-date')+1] = '2025-04-02'
    elif fault in ('queue', 'extract', 'row_budget', 'command_revision'):
        option = {'queue':'--compute-queue-depth', 'extract':'--extract-workers',
            'row_budget':'--compute-memory-bytes-per-input-row', 'command_revision':'--revision'}[fault]
        guard['argv'][guard['argv'].index(option)+1] = '2'
    else:guard['argv'] += ['--codes', '000001']
    with pytest.raises(ValueError, match='P75'):
        campaign.validate_p75_performance(proof, guard, receipt, expected)


def test_missing_p75_admission_stops_before_calendar_storage_or_sql(monkeypatch):
    worker = campaign.Campaign.__new__(campaign.Campaign)
    worker.args = SimpleNamespace(expected_revision='a'*40, performance_admission=None)
    worker.progress = {}
    worker.update = lambda **fields: worker.progress.update(fields)
    monkeypatch.setattr(campaign.subprocess, 'check_output', lambda *args, **kwargs: 'a'*40)
    monkeypatch.setattr(campaign, 'scientific_code_identity', lambda: dict(content_sha256='s'*64))
    monkeypatch.setattr(campaign, 'load_history_dates', lambda *args: pytest.fail('未准入不得启动正式日历'))
    with pytest.raises(ValueError, match='P75'):
        worker.run()
    assert worker.progress['status'] == 'failed'
