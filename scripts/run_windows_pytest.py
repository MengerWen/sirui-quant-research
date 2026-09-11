"""在独立的无窗口进程中运行 Windows pytest，并保存退出证据。"""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import psutil


def worker(args: list[str]) -> int:
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    processes = (ctypes.c_ulong * 16)()
    count = kernel.GetConsoleProcessList(processes, 16)
    # CREATE_NO_WINDOW 可提供仅属于新进程的隐藏控制台；禁止继承其他进程的控制台。
    if count != 1 or processes[0] != os.getpid():
        raise RuntimeError(f'pytest console must be isolated: count={count}, error={ctypes.get_last_error()}')

    def audit(event, values):
        if event == 'os.kill' and values[1] in (0, 1):
            raise RuntimeError('Windows console control events are forbidden in this test runner')

    sys.addaudithook(audit)
    print(json.dumps({'console_isolated': True, 'console_pids': [processes[0]], 'pid': os.getpid(),
                      'console_signal_audit': True}), flush=True)
    import pytest
    return int(pytest.main(args))


def main() -> int:
    if os.name != 'nt':
        raise SystemExit('This entrypoint requires Windows')
    if sys.argv[1:2] == ['--worker']:
        return worker(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--log', type=Path, required=True)
    parser.add_argument('--timeout', type=float, default=300)
    parser.add_argument('pytest_args', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    test_args = args.pytest_args
    if test_args[:1] == ['--']:
        test_args = test_args[1:]
    if not test_args or args.timeout <= 0:
        parser.error('provide explicit pytest paths and a positive timeout')
    root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS',
                 'NUMEXPR_NUM_THREADS', 'NUMBA_NUM_THREADS'):
        env[name] = '1'
    env['PYTHONPATH'] = str(root / '因子/algobench/src') + os.pathsep + env.get('PYTHONPATH', '')
    env['PYTHONUNBUFFERED'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    command = [sys.executable, str(Path(__file__).resolve()), '--worker', *test_args]
    args.log.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    record = {'started_at': datetime.now(timezone.utc).isoformat(), 'command': command,
              'cwd': str(root), 'timeout_seconds': args.timeout, 'timed_out': False,
              'creation_flags': ['CREATE_NO_WINDOW', 'CREATE_NEW_PROCESS_GROUP']}
    with args.log.open('x', encoding='utf-8') as log:
        process = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
        record['pid'] = process.pid
        owned = psutil.Process(process.pid)
        try:
            code = process.wait(timeout=args.timeout)
        except subprocess.TimeoutExpired:
            record['timed_out'] = True
            # 只结束本次启动进程及其后代；psutil 校验进程身份，Windows 使用进程句柄结束。
            try:
                descendants = owned.children(recursive=True)
            except psutil.NoSuchProcess:
                descendants = []
            for child in reversed(descendants):
                try:
                    child.kill()
                except psutil.NoSuchProcess:
                    pass
            process.kill()
            code = process.wait(timeout=10)
            psutil.wait_procs(descendants, timeout=10)
    record.update(exit_code=code, wall_seconds=time.monotonic() - started)
    args.log.with_suffix(args.log.suffix + '.json').write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(record))
    return 124 if record['timed_out'] else code


if __name__ == '__main__':
    raise SystemExit(main())
