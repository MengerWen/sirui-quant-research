import signal
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from continue_sse_factor_task import guard_without_trading_pause, signal_verified, read_guard_manifest


def guard_command(control):
    return ['python', 'scripts/run_guarded.py', '--memory-max', '100G', '--memory-swap-max', '0',
        '--cpu-quota', '1600%', '--trading-window', 'freeze', '--manifest-out',
        str(control / 'guards/result.json'), '--', 'python', 'child.py', '--trading-window', 'freeze']


def test_task_exemption_preserves_resource_caps_and_child_arguments(tmp_path):
    before = guard_command(tmp_path)
    after = guard_without_trading_pause(before, tmp_path)
    boundary = before.index('--')
    assert after[boundary:] == before[boundary:]
    assert after[:boundary] == [*before[:8], '--trading-window', 'off', *before[10:boundary]]
    assert before[9] == 'freeze'


def test_foreign_guard_is_rejected(tmp_path):
    with pytest.raises(ValueError, match='仅适用于本接续任务'):
        guard_without_trading_pause(guard_command(tmp_path / 'other'), tmp_path)


@pytest.mark.parametrize('position,value', [(3, '120G'), (5, '1G'), (7, '3200%')])
def test_resource_change_is_rejected(tmp_path, position, value):
    command = guard_command(tmp_path)
    command[position] = value
    with pytest.raises(ValueError, match='资源合同改变'):
        guard_without_trading_pause(command, tmp_path)


def test_non_guard_subprocess_is_unchanged(tmp_path):
    command = ['mc', 'cat', 'quota/wenjie/example']
    assert guard_without_trading_pause(command, tmp_path) is command


def test_pidfd_targets_the_verified_process_and_closes_the_handle():
    expected = dict(uid=1005, start_ticks='9007199254740993', argv_sha256='a' * 64)
    sent, closed = [], []
    signal_verified(42, expected, signal.SIGTERM, read=lambda pid: dict(expected),
        opener=lambda pid: 123, sender=lambda *args: sent.append(args), closer=closed.append)
    assert sent == [(123, signal.SIGTERM, None, 0)]
    assert closed == [123]


@pytest.mark.parametrize('key,value', [('uid', 1006), ('start_ticks', '9007199254740992'),
    ('argv_sha256', 'b' * 64)])
def test_reused_or_changed_process_receives_no_signal(key, value):
    expected = dict(uid=1005, start_ticks='9007199254740993', argv_sha256='a' * 64)
    actual = dict(expected, **{key: value})
    sent, closed = [], []
    with pytest.raises(ValueError, match='身份改变'):
        signal_verified(42, expected, signal.SIGTERM, read=lambda pid: actual,
            opener=lambda pid: 123, sender=lambda *args: sent.append(args), closer=closed.append)
    assert sent == []
    assert closed == [123]


def test_local_guard_hash_seals_original_bytes(tmp_path):
    path=tmp_path/'guard.json';raw=b'{ "exit_code": 0 }\r\n';path.write_bytes(raw)
    reader=Mock(side_effect=AssertionError('local receipt must not use object IO'))
    value,digest=read_guard_manifest(path,SimpleNamespace(mount_root=str(tmp_path/'hdd-store'),read_json=reader),with_sha256=True)
    assert value==json.loads(raw) and digest==hashlib.sha256(raw).hexdigest()


def test_object_guard_hash_uses_native_source(tmp_path):
    mount=tmp_path/'hdd-store';mount.mkdir();path=mount/'guard.json';path.write_text('stale mounted bytes')
    expected=({'exit_code':0},'a'*64);reader=Mock(return_value=expected)
    assert read_guard_manifest(path,SimpleNamespace(mount_root=str(mount),read_json=reader),with_sha256=True)==expected
    reader.assert_called_once_with(path,with_sha256=True)
