from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import psutil
import pytest


pytestmark = pytest.mark.skipif(os.name != 'nt', reason='Windows console isolation')
ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize('mode', ['exit', 'timeout'])
def test_isolated_pytest_failure_is_reported_to_live_parent(tmp_path, mode):
    probe = tmp_path / 'test_process_probe.py'
    body = 'os._exit(37)' if mode == 'exit' else 'time.sleep(60)'
    probe.write_text(f'import os, time\ndef test_probe():\n    {body}\n', encoding='utf-8')
    log = tmp_path / 'worker.log'
    result = subprocess.run(
        [sys.executable, str(ROOT / 'scripts/run_windows_pytest.py'),
         '--log', str(log), '--timeout', '5' if mode == 'timeout' else '30',
         '--', str(probe), '-q'],
        capture_output=True, text=True, timeout=45,
        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    receipt = json.loads(log.with_suffix('.log.json').read_text(encoding='utf-8'))
    assert result.returncode == (124 if mode == 'timeout' else 37), result.stderr
    assert receipt['timed_out'] is (mode == 'timeout')
    if mode == 'exit':
        assert receipt['exit_code'] == 37
    first_line = json.loads(log.read_text(encoding='utf-8').splitlines()[0])
    assert first_line['console_isolated'] is True
    assert first_line['console_pids'] == [receipt['pid']]
    assert not psutil.pid_exists(receipt['pid'])
    assert psutil.pid_exists(os.getpid())
