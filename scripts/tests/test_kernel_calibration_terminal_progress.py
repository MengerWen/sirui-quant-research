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
