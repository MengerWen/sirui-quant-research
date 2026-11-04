import signal

import pytest

from continue_sse_factor_task import guard_without_trading_pause, signal_verified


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
