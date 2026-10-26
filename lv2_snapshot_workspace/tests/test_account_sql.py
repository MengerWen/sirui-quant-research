from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from snapshot import account_sql as admission

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Linux account admission')


@pytest.fixture
def account(tmp_path, monkeypatch):
    monkeypatch.setattr(admission, '_account_path', lambda suffix: tmp_path / ('sql'+suffix))
    return tmp_path


def child(account, source):
    setup = ('from pathlib import Path\nfrom snapshot import account_sql as a\n'
             f'a._account_path=lambda suffix: Path({str(account)!r})/("sql"+suffix)\n')
    return subprocess.Popen([sys.executable, '-c', setup+source],
        env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_unconfigured_account_uses_the_measured_two_query_default(account):
    assert admission.account_sql_limit() == 2


def test_limit_is_shared_between_independent_processes_and_released_on_exit(account):
    admission.configure_account_sql(2)
    children = [child(account, 'import time,json,os\nwith a.query_slot():\n'
        ' start=time.monotonic();time.sleep(.12);print(json.dumps([start,time.monotonic()]))\n')
        for _ in range(6)]
    intervals = []
    for process in children:
        out, error = process.communicate(timeout=15)
        assert process.returncode == 0, error
        intervals.append(json.loads(out))
    events = sorted([(start, 1) for start, _ in intervals]+[(end, -1) for _, end in intervals])
    active = maximum = 0
    for _, delta in events:
        active += delta
        maximum = max(maximum, active)
    assert maximum == 2 and active == 0


def test_lowering_limit_waits_for_live_sql_and_all_clients_read_new_limit(account):
    admission.configure_account_sql(3)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with admission.query_slot():
            future = pool.submit(admission.configure_account_sql, 1)
            time.sleep(.03)
            assert not future.done()
        assert future.result(timeout=2)['limit'] == 1
    process = child(account, 'print(a.account_sql_limit())\n')
    out, error = process.communicate(timeout=10)
    assert process.returncode == 0 and out.strip() == '1', error


def test_legacy_exclusive_gate_blocks_all_new_slots(account):
    import fcntl
    admission.configure_account_sql(4)
    with (account/'sql.lock').open('a+b') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        process = child(account, 'print("ready",flush=True)\nwith a.query_slot(): print("acquired")\n')
        assert process.stdout.readline().strip() == 'ready'
        time.sleep(.03)
        assert process.poll() is None
    out, error = process.communicate(timeout=10)
    assert process.returncode == 0 and out.strip() == 'acquired', error


def test_process_failure_does_not_leak_a_slot(account):
    admission.configure_account_sql(1)
    process = child(account, 'import os\nwith a.query_slot(): os._exit(7)\n')
    assert process.wait(timeout=10) == 7
    with admission.query_slot():
        assert admission.account_sql_limit() == 1


@pytest.mark.parametrize('value', [0, 17, True, 2.0])
def test_invalid_limits_are_rejected(account, value):
    with pytest.raises(ValueError):
        admission.configure_account_sql(value)


def test_damaged_shared_configuration_fails_closed(account):
    (account/'sql.json').write_text('{"schema":"wrong"}')
    with pytest.raises(ValueError):
        with admission.query_slot():
            pytest.fail('invalid configuration admitted SQL')
