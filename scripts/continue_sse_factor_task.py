"""保留在途单股计算，使用无交易冻结的guard接续整日及全期签收。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time
import traceback
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path.cwd() / 'scripts'))
import _bootstrap


def process_identity(pid):
    root = Path('/proc') / str(pid)
    fields = (root / 'stat').read_text().rsplit(')', 1)[1].split()
    raw = (root / 'cmdline').read_bytes()
    return dict(pid=pid, uid=root.stat().st_uid, state=fields[0],
        ppid=int(fields[1]), start_ticks=fields[19],
        argv_sha256=hashlib.sha256(raw).hexdigest(),
        argv=[part.decode() for part in raw.split(b'\0') if part])


def verify_process(pid, expected, *, read=process_identity):
    actual = read(pid)
    for key in ('uid', 'start_ticks', 'argv_sha256'):
        if actual[key] != expected[key]:
            raise ValueError('在途控制进程身份改变：' + key)
    return actual


def signal_verified(pid, expected, sig, *, read=process_identity, opener=None, sender=None, closer=os.close):
    opener = opener or getattr(os, 'pidfd_open', None)
    sender = sender or getattr(signal, 'pidfd_send_signal', None)
    if opener is None or sender is None:
        raise RuntimeError('控制交接需要Linux pidfd接口')
    fd = opener(pid)
    try:
        verify_process(pid, expected, read=read)
        sender(fd, sig, None, 0)
    finally:
        closer(fd)


def read_guard_manifest(location, publication, *, with_sha256=False):
    location = Path(os.path.abspath(location))
    if location.is_relative_to(Path(os.path.abspath(publication.mount_root))):
        return publication.read_json(location, with_sha256=True) if with_sha256 else publication.read_json(location)
    raw = location.read_bytes()
    value = json.loads(raw)
    return (value, hashlib.sha256(raw).hexdigest()) if with_sha256 else value


def guard_without_trading_pause(argv, control):
    values = list(map(str, argv))
    if len(values) < 2 or Path(values[1]).name != 'run_guarded.py':
        return argv
    boundary = values.index('--')
    prefix = values[:boundary]
    for flag, expected in (('--memory-max', '100G'), ('--memory-swap-max', '0'), ('--cpu-quota', '1600%')):
        if prefix.count(flag) != 1 or prefix[prefix.index(flag) + 1] != expected:
            raise ValueError('接续guard的资源合同改变：' + flag)
    output = Path(prefix[prefix.index('--manifest-out') + 1])
    if not output.is_relative_to(Path(control) / 'guards'):
        raise ValueError('交易时段豁免仅适用于本接续任务的guard')
    if prefix.count('--trading-window') != 1:
        raise ValueError('接续guard必须显式声明交易时段策略')
    prefix[prefix.index('--trading-window') + 1] = 'off'
    return [*prefix, *values[boundary:]]


def request_namespace(request, control, retained_roots):
    argv = request['command']
    if (len(argv) - 3) % 2:
        raise ValueError('来源请求不是完整的参数对')
    values = {}
    for index in range(3, len(argv), 2):
        if not argv[index].startswith('--'):
            raise ValueError('来源请求参数格式改变')
        values[argv[index][2:].replace('-', '_')] = argv[index + 1]
    for key in ('control', 'hot', 'output', 'native_build', 'reuse_bbo_root', 'incremental_inputs',
                'parent_tail_inventory', 'source_deferrals', 'resource_config'):
        if values.get(key) is not None:
            values[key] = Path(values[key])
    values.update(control=control, attempt='tk14n', execution_compatibility=None, date_file=None,
        trade_side_recovery=None, f40_cache_root=None, stock_result_root=list(retained_roots))
    return SimpleNamespace(**values)


def continue_task(args):
    import run_sse_factor_batch as batch
    import run_sse_public340_factor_production as production
    from run_sse_incremental_factor_campaign import Campaign

    production.revision(args.expected_revision)
    published = subprocess.check_output(['git', 'show', args.helper_revision + ':scripts/continue_sse_factor_task.py'],
        cwd=production.ROOT)
    if hashlib.sha256(published).digest() != hashlib.sha256(Path(__file__).read_bytes()).digest():
        raise ValueError('接续入口与已发布Git对象不一致')
    authorization = json.loads(args.authorization.read_text())
    if authorization.get('passed') is not True or authorization.get('worker_preserved') is not True:
        raise ValueError('接续任务缺少用户授权的在途控制凭证')
    source = args.source_control.resolve(strict=True)
    if (Path(authorization['task_root']) != source
            or args.control.parent.resolve(strict=True) != source.parent):
        raise ValueError('交易时段豁免与接续控制根不属于同一任务')
    if args.control.exists() and (args.control / 'progress.json').exists():
        raise ValueError('接续必须使用新的控制根')
    request = json.loads((source / 'operator-request.json').read_text())
    launch = json.loads((source / 'launch.json').read_text())
    controller = process_identity(launch['pid'])
    guard = process_identity(authorization['guard_pid'])
    if (controller['uid'] != os.getuid() or guard['uid'] != os.getuid()
            or guard['ppid'] != controller['pid']
            or guard['start_ticks'] != authorization['guard_start_ticks']
            or controller['argv'] != launch['command']):
        raise ValueError('来源控制器、guard或所属账户改变')
    source_progress = json.loads((source / 'progress.json').read_text())
    if source_progress.get('current_label') != 'large27-score' or source_progress.get('stage') != 'running':
        raise ValueError('来源不在预期的在途单股评分阶段')
    source_manifest = source / 'guards' / (source_progress['guard_name'] + '.json')
    c = Campaign(request_namespace(request, args.control, args.retained_stock_root))
    if c.args.expected_revision != args.expected_revision or c.args.end_date != '2026-10-30':
        raise ValueError('接续的评分版本或截止日改变')
    target = set(c.target_dates())
    if args.date not in target or '2026-11-02' in target:
        raise ValueError('接续日期超出已授权的冻结范围')
    original_guarded = c.guarded
    def routed(label, command):
        command = list(command)
        if len(command) > 1 and Path(command[1]).name == 'run_sse_public340_factor_production.py':
            command = [command[0], request['channel_helper_path'], '--channel-helper-revision',
                request['channel_helper_revision'], '--entry', 'production', *command[2:]]
        return original_guarded(label, command)
    c.guarded = routed
    run = subprocess.run
    def continuous(argv, *positional, **keywords):
        return run(guard_without_trading_pause(argv, args.control), *positional, **keywords)
    plan = dict(source_control=str(source),
        controller={key:value for key,value in controller.items() if key != 'argv'},
        guard={key:value for key,value in guard.items() if key != 'argv'},
        user_authorization=str(args.authorization), stock_result_root=str(args.stock_result_root),
        helper_revision=args.helper_revision, expected_revision=args.expected_revision,
        future_guard_trading_window='off', numerical_parameters_reestimated=False)
    production.durable_json(args.control / 'handoff-plan.json', plan)
    paused = retired = False
    fd = os.pidfd_open(guard['pid'])
    try:
        verify_process(guard['pid'], guard)
        c.state('waiting_for_stock_guard', current_label='large27-score-from-r13',
            guard_name=source_progress['guard_name'], external_guard_control=str(source),
            trading_window='off', pending_dates=[args.date])
        signal_verified(controller['pid'], controller, signal.SIGSTOP)
        paused = True
        production.durable_json(args.control / 'ready.json', dict(controller_paused=True,
            current_stock_worker_preserved=True, guard_pid=guard['pid'], phase='wait_existing_guard_exit'))
        select.select([fd], [], [])
        location = Path(source_manifest.read_text().strip())
        result = read_guard_manifest(location, c.pub)
        if (result.get('exit_code') != 0 or result.get('guard_error') is not None
                or result.get('killed_by_guard') or result.get('sentinel_exit_code') != 0):
            raise ValueError('来源单股guard未正常完成；保留现有结果并恢复原控制器记录首因')
        stock_key = args.date + '/' + args.code
        index = c.pub.read_json(args.stock_result_root / 'stock_results/index.json')
        operation = c.pub.read_json(args.stock_result_root / 'exclusive-bbo-operation.json')
        if (stock_key not in index['stocks'] or operation.get('passed') is not True
                or operation.get('factor_production_accepted') is not True):
            raise ValueError('在途股票尚未形成完整正式结果')
        if verify_process(controller['pid'], controller)['state'] not in ('T', 't'):
            raise ValueError('来源控制器已由其他操作恢复，停止重复派发')
        signal_verified(controller['pid'], controller, signal.SIGKILL)
        retired = True
        production.durable_json(args.control / 'handoff-complete.json', dict(plan,
            source_guard_manifest=str(location), source_guard_exit=0, source_stock_result_verified=True,
            old_controller_termination='SIGKILL after source guard exit; no factor process killed',
            finished_epoch=time.time()))
        c.result_roots.append(args.stock_result_root)
        c.inventory_path = args.inventory
        c.load_inventory([args.date])
        accepted = set(c.accepted_dates())
        if target - accepted != {args.date}:
            raise ValueError('接续的完整日缺口改变')
        with patch.object(batch.subprocess, 'run', continuous):
            c.prepare_normal('large27-day-ready')
            binding = c.run_dates([args.date], 'large27-day')
            c.finish(binding)
    except BaseException:
        cause = traceback.format_exc()
        rollback_error = None
        if paused and not retired:
            try:
                signal_verified(controller['pid'], controller, signal.SIGCONT)
            except (ProcessLookupError, ValueError) as error:
                rollback_error = str(error)
        c.state('failed', first_cause=cause, rollback_error=rollback_error,
            next_step='preserve_source_stock_and_native_checkpoints_then_diagnose')
        raise
    finally:
        os.close(fd)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('source-control', 'control', 'authorization', 'inventory', 'stock-result-root'):
        p.add_argument('--' + name, type=Path, required=True)
    p.add_argument('--retained-stock-root', type=Path, action='append', default=[])
    for name in ('expected-revision', 'helper-revision', 'date', 'code'):
        p.add_argument('--' + name, required=True)
    continue_task(p.parse_args())


if __name__ == '__main__':
    main()
