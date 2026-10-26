"""任务退出必须覆盖旧 running 快照，并保留已有签收信息。"""
import json
from pathlib import Path
import signal
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_open5m_kernel_calibration_szse_history as kernel


@pytest.mark.parametrize('error', [None, ValueError('quantity mismatch'), SystemExit(143), KeyboardInterrupt()])
def test_every_run_exit_writes_terminal_progress(tmp_path, monkeypatch, error):
    path = tmp_path/'progress.json'
    path.write_text(json.dumps(dict(status='running', completed_dates=['2024-01-02'], completed_date_count=1)))
    def business(args):
        if error is not None:
            raise error
        return 0
    monkeypatch.setattr(kernel, '_run', business, raising=False)
    args = SimpleNamespace(output_root=tmp_path, manifest_only=False, revision='a'*40)
    if error is None:
        assert kernel.run(args) == 0
    else:
        with pytest.raises(type(error)):
            kernel.run(args)
    row = json.loads(path.read_text())
    assert row['terminal']
    assert row['status'] == ('complete' if error is None else 'interrupted'
        if isinstance(error, (SystemExit, KeyboardInterrupt)) else 'failed')
    assert row['completed_dates'] == ['2024-01-02']
    assert row['completed_date_count'] == 1
    assert row['exit_code'] == (0 if error is None else 143 if isinstance(error, SystemExit)
        else 130 if isinstance(error, KeyboardInterrupt) else 1)


def test_guard_failure_replaces_running_state_without_losing_receipts():
    old = dict(status='running', completed_dates=['2024-01-02'], completed_date_count=1)
    row = kernel.terminal_progress_payload(old, exit_code=137, error='guard killed scope')
    assert row['status'] == 'failed' and row['terminal'] and row['exit_code'] == 137
    assert row['completed_dates'] == old['completed_dates']
    assert row['error'] == 'guard killed scope'
    assert old['status'] == 'running'


def test_termination_signal_is_recordable_as_a_process_exit():
    with pytest.raises(SystemExit) as caught:
        kernel.calibration_termination_signal(signal.SIGTERM, None)
    assert caught.value.code == 128+signal.SIGTERM


def test_success_keeps_progress_bytes_bound_by_completion_receipt(tmp_path, monkeypatch):
    path = tmp_path/'progress.json'
    payload = kernel.terminal_progress_payload(dict(completed_dates=['2024-01-02']), exit_code=0)
    original = json.dumps(payload).encode()
    path.write_bytes(original)
    monkeypatch.setattr(kernel, '_run', lambda args: 0)
    assert kernel.run(SimpleNamespace(output_root=tmp_path, manifest_only=False, revision='a'*40)) == 0
    assert path.read_bytes() == original


@pytest.mark.parametrize('manifest_present', [True, False])
def test_external_collector_records_scope_exit_after_business_cannot_write(tmp_path, monkeypatch, manifest_present):
    import run_open5m_kernel_campaign as module
    old = dict(status='running', completed_dates=['2024-01-02'], completed_date_count=1)
    (tmp_path/'progress.json').write_text(json.dumps(old))
    guard_path = tmp_path/'guard.path'
    guard_manifest = tmp_path/'guard.json'
    guard_path.write_text(str(guard_manifest))
    if manifest_present:
        guard_manifest.write_text(json.dumps(dict(exit_code=137, termination_reason='scope_killed')))
    campaign = module.Campaign.__new__(module.Campaign)
    campaign.hot = tmp_path
    campaign.progress = dict(old)
    campaign.publication = None
    campaign.args = SimpleNamespace(guard_pid=999999999, guard_start_ticks='0',
        guard_path=guard_path, control_root=tmp_path/'control')
    captured = {}
    campaign.update = lambda **values: captured.update(values)
    campaign.save = lambda name, values: None
    monkeypatch.setattr(module, 'publish_file', lambda *args, **kwargs: None)
    assert campaign.collect() == 0
    assert captured['terminal'] and captured['status'] == 'failed'
    assert captured['completed_dates'] == old['completed_dates']
    assert captured['exit_code'] == (137 if manifest_present else 1)
    assert captured['guard_manifest_available'] == manifest_present


def test_early_guard_failure_can_publish_when_business_progress_does_not_exist(tmp_path, monkeypatch):
    import run_open5m_kernel_campaign as module
    class Publication:
        def read_json(self, path, *, optional=False):
            assert optional
            return None
    campaign = module.Campaign.__new__(module.Campaign)
    campaign.hot = tmp_path
    campaign.args = SimpleNamespace(output_root=tmp_path/'missing-business')
    campaign.publication = Publication()
    campaign.progress = dict(completed_dates=[], completed_date_count=0, selected_date_count=601)
    campaign.save = lambda name, values: None
    captured = {}
    def publish(source, target, **kwargs):
        captured.update(json.loads(source.read_text()))
    monkeypatch.setattr(module, 'publish_file', publish)
    campaign.update(status='failed', terminal=True, exit_code=137)
    assert captured['terminal'] and captured['status'] == 'failed'
    assert captured['selected_date_count'] == 601
    assert captured['completed_date_count'] == 0


def test_campaign_uses_the_canonical_string_mount_for_native_object_reads(tmp_path, monkeypatch):
    import run_open5m_kernel_campaign as module
    def publication(mount, prefix, **kwargs):
        assert type(mount) is str
        assert mount.replace('\\', '/') == '/home/wangly/hdd-store'
        assert prefix == 'sirui-wangly/wangly' and kwargs['native_control_reads']
        return object()
    monkeypatch.setattr(module, 'ObjectPublication', publication)
    campaign = module.Campaign(SimpleNamespace(control_hot=tmp_path, expected_revision='a'*40,
        output_root=tmp_path/'business', control_root=tmp_path/'control'))
    assert campaign.progress['selected_date_count'] == 601


@pytest.mark.parametrize('status,expected_calls', [(0, 3), (503, 3), (403, 1)])
def test_capacity_reads_have_bounded_transport_recovery(tmp_path, monkeypatch, status, expected_calls):
    import run_open5m_kernel_campaign as module
    from cleanup_wangly_s3 import StorageError
    monkeypatch.setattr(module, 'MOUNT', tmp_path)
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: None)
    campaign = module.Campaign.__new__(module.Campaign)
    campaign.hot = tmp_path/'hot'
    campaign.args = SimpleNamespace(output_root=tmp_path/'output', control_root=tmp_path/'control', work_hot=tmp_path/'work')
    campaign.progress = {}
    campaign.date_publications = {}
    calls = []
    class Objects:
        def head(self, key):
            calls.append(key)
            raise StorageError(status, 'TimeoutError' if status == 0 else 'ServiceUnavailable')
    with pytest.raises(StorageError):
        campaign.check_storage(Objects(), check_account=False)
    assert len(calls) == expected_calls


def test_capacity_accounts_known_objects_when_directory_listing_is_unavailable(tmp_path, monkeypatch):
    import run_open5m_kernel_campaign as module
    from cleanup_wangly_s3 import StorageError
    monkeypatch.setattr(module, 'MOUNT', tmp_path)
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: None)
    campaign = module.Campaign.__new__(module.Campaign)
    campaign.hot = tmp_path/'hot'
    campaign.args = SimpleNamespace(output_root=tmp_path/'output', control_root=tmp_path/'control', work_hot=tmp_path/'work')
    campaign.progress = {}
    campaign.date_publications = {'2024-01-02': dict(bytes=19, receipt_sha256='a'*64)}
    calls = []
    class Objects:
        def page(self, *args, **kwargs):
            raise AssertionError('directory listing is unavailable')
        def head(self, key):
            calls.append(key)
            if len(calls) == 1:
                raise StorageError(0, 'TimeoutError')
            if key == 'output/RESEARCH_MANIFEST.json':
                return dict(bytes=5)
            raise StorageError(404, 'NoSuchKey')
    campaign.check_storage(Objects(), check_account=False)
    assert calls[:2] == ['output/RESEARCH_MANIFEST.json']*2
    assert campaign.progress['persistent_bytes'] == 24
    assert campaign.progress['persistent_budget_bound_bytes'] == 19+module.NONDATE_PUBLICATION_LIMIT
    assert campaign.progress['storage_retry_count'] == 1


@pytest.mark.parametrize('mismatch', [None, 'size', 'path', 'archive', 'oversize', 'missing'])
def test_date_publication_accounting_binds_signed_artifact_paths_and_sizes(tmp_path, monkeypatch, mismatch):
    import run_open5m_kernel_campaign as module
    from cleanup_wangly_s3 import StorageError
    monkeypatch.setattr(module, 'MOUNT', tmp_path)
    campaign = module.Campaign.__new__(module.Campaign)
    campaign.args = SimpleNamespace(output_root=tmp_path/'output')
    campaign.date_publications = {};campaign.progress = {}
    day = '2024-01-02'
    receipt = dict(candidate_retention_policy='none', archive_retained=False,
        summary_path=str(tmp_path/'output/stock_day_medians/date=2024-01-02.parquet'), summary_bytes=5,
        date_median_path=str(tmp_path/'output/date_medians/date=2024-01-02.parquet'), date_median_bytes=7)
    if mismatch == 'path':receipt['summary_path'] = str(tmp_path/'other/summary.parquet')
    if mismatch == 'archive':receipt['archive_retained'] = True
    if mismatch == 'oversize':receipt['summary_bytes'] = module.DATE_PUBLICATION_LIMIT+1
    class Objects:
        def head(self, key):
            if mismatch == 'missing':raise StorageError(404, 'NoSuchKey')
            return dict(bytes=(9 if mismatch == 'size' else
                receipt['summary_bytes'] if 'stock_day_medians' in key else
                7 if '/date_medians/' in key else 3))
    if mismatch:
        with pytest.raises((ValueError, RuntimeError)):
            campaign.account_date_publication(Objects(), day, receipt, 'a'*64)
        assert not campaign.date_publications
    else:
        campaign.account_date_publication(Objects(), day, receipt, 'a'*64)
        campaign.account_date_publication(Objects(), day, receipt, 'a'*64)
        assert campaign.date_publications == {day: dict(bytes=15, receipt_sha256='a'*64)}


def test_publication_accounting_enforces_nondaily_output_budget(tmp_path, monkeypatch):
    import run_open5m_kernel_campaign as module
    monkeypatch.setattr(module, 'MOUNT', tmp_path)
    campaign = module.Campaign.__new__(module.Campaign)
    campaign.args = SimpleNamespace(output_root=tmp_path/'output', work_hot=tmp_path/'work')
    campaign.hot = tmp_path/'hot';campaign.date_publications = {};campaign.progress = {}
    class Objects:
        def head(self, key):
            return dict(bytes=module.NONDATE_PUBLICATION_LIMIT+1)
    with pytest.raises(RuntimeError, match='storage budget'):
        campaign.check_storage(Objects(), check_account=False)


def test_collector_preserves_specific_business_error(tmp_path, monkeypatch):
    import run_open5m_kernel_campaign as module
    old = dict(status='failed', terminal=True, exit_code=1, error='StorageError: capacity listing timed out',
        completed_dates=['2024-01-26'], completed_date_count=1)
    (tmp_path/'progress.json').write_text(json.dumps(old))
    manifest = tmp_path/'guard.json';manifest.write_text(json.dumps(dict(exit_code=1, termination_reason='command_nonzero_exit')))
    pointer = tmp_path/'guard.path';pointer.write_text(str(manifest))
    campaign = module.Campaign.__new__(module.Campaign)
    campaign.hot = tmp_path;campaign.progress = dict(old);campaign.publication = None
    campaign.args = SimpleNamespace(guard_pid=999999999, guard_start_ticks='0', guard_path=pointer, control_root=tmp_path/'control')
    captured = {};campaign.update = lambda **fields: captured.update(fields);campaign.save = lambda *args: None
    monkeypatch.setattr(module, 'publish_file', lambda *args, **kwargs: None)
    assert campaign.collect() == 0
    assert captured['error'] == old['error']
    assert captured['guard_termination_reason'] == 'command_nonzero_exit'


@pytest.mark.parametrize('failure', [None, 'business', 'capacity', 'publication-head'])
@pytest.mark.parametrize('overlap_days', [1, 2])
def test_campaign_uses_one_full_period_runner_and_preserves_signed_dates(tmp_path, monkeypatch, failure, overlap_days):
    from datetime import date, timedelta
    import run_open5m_kernel_campaign as module
    dates = [(date(2024, 1, 2)+timedelta(days=i)).isoformat() for i in range(601)]
    revision, science = 'a'*40, 'b'*64
    saved = {}
    class Publication:
        def read_json(self, path, *, with_sha256=False, optional=False):
            if optional:
                return {}
            return dict(status='complete', revision=revision, stock_day_count=2,
                calibration_lineage=dict(scientific_code_sha256=science)), 'c'*64
    monkeypatch.setattr(module, 'ObjectPublication', lambda *args, **kwargs: Publication())
    monkeypatch.setattr(module, 'load_history_dates', lambda root: dates)
    monkeypatch.setattr(module, 'scientific_code_identity', lambda: dict(content_sha256=science))
    monkeypatch.setattr(module.subprocess, 'check_output', lambda *args, **kwargs: revision)
    monkeypatch.setattr(module, 'Objects', lambda **kwargs: object())
    monkeypatch.setattr(module, 'publish_file', lambda *args, **kwargs: None)
    args = SimpleNamespace(control_hot=tmp_path/'hot', expected_revision=revision,
        output_root=tmp_path/'business', control_root=tmp_path/'control', config=tmp_path/'config.yaml',
        scratch_root=tmp_path/'scratch', work_hot=tmp_path/'work', reference_root=tmp_path/'reference',
        reuse_root=[], reuse_compatible_revision=[], overlap_days=overlap_days)
    campaign = module.Campaign(args)
    campaign.check_performance_admission = lambda science: dict(date='2026-04-22', whole_command_seconds=59.)
    campaign.save = lambda name, value: saved.update({name: dict(value)})
    checks = []
    def check(*args, **kwargs):
        checks.append(campaign.progress['completed_date_count'])
        if failure == 'capacity' and checks[-1] == 2:
            raise RuntimeError('capacity read exhausted')
    campaign.check_storage = check
    def account(*args):
        if failure == 'publication-head' and campaign.progress['completed_date_count'] == 2:
            raise RuntimeError('object head unavailable')
    campaign.account_date_publication = account
    runs = []
    def business(args, *, date_complete_observer):
        runs.append(args)
        assert args.start_date == dates[0] and args.end_date == dates[-1]
        assert args.compute_workers == 12 and args.compute_workers_after_extraction == 16
        assert args.compute_memory_budget_gib == 64 and args.materialized_day_limit == 1
        assert args.overlap_days == overlap_days
        for i, day in enumerate(dates):
            date_complete_observer(day, dates[:i+1], reused=i == 0)
            if failure == 'business' and i == 1:
                raise ValueError('ledger mismatch')
        return 0
    monkeypatch.setattr(module.kernel, 'run', business)
    if failure:
        with pytest.raises((ValueError, RuntimeError)):
            campaign.run()
        assert campaign.progress['completed_dates'] == dates[:2]
        assert campaign.progress['completed_date_count'] == 2
        assert campaign.progress['status'] == 'failed' and campaign.progress['terminal']
    else:
        assert campaign.run() == 0
        assert campaign.progress['completed_date_count'] == 601
        assert campaign.progress['status'] == 'six-kernel-stage-complete'
        assert len(checks) == 602
    assert len(runs) == 1
    assert saved['dates/date='+dates[0]+'.json']['reused']
    assert saved['dates/date='+dates[0]+'.json']['signed_date_interval_seconds'] is None
