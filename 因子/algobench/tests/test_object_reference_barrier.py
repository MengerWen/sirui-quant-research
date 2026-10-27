import os
import subprocess
import sys
from threading import Event, Thread

import pytest

from algobench.object_reference_barrier import publication_operation, publication_reference_barrier


def test_unconfigured_publication_preserves_results_and_errors(monkeypatch):
    monkeypatch.delenv('SIRUI_OBJECT_REFERENCE_BARRIER', raising=False)
    @publication_operation
    def operation(value):
        if value is None:
            raise ValueError('source')
        return value
    expected = object()
    assert operation(expected) is expected
    with pytest.raises(ValueError, match='source'):
        operation(None)


@pytest.mark.skipif(os.name != 'posix', reason='production uses POSIX flock')
def test_scan_waits_for_other_process_and_holds_future_publications(tmp_path, monkeypatch):
    lock = tmp_path/'publication.lock'
    monkeypatch.setenv('SIRUI_OBJECT_REFERENCE_BARRIER', str(lock))
    program = """from algobench.object_reference_barrier import publication_reference_barrier
import sys
with publication_reference_barrier():
 print('publishing',flush=True)
 sys.stdin.readline()
"""
    environment = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
    child = subprocess.Popen([sys.executable, '-c', program], env=environment,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    scanning, finish_scan, published = Event(), Event(), Event()
    def scan():
        with publication_reference_barrier(exclusive=True):
            scanning.set()
            assert finish_scan.wait(5)
    def publish():
        with publication_reference_barrier():
            published.set()
    scanner, writer = Thread(target=scan), Thread(target=publish)
    try:
        assert child.stdout.readline().strip() == 'publishing'
        scanner.start()
        assert not scanning.wait(.1)
        child.communicate('\n', timeout=5)
        assert child.returncode == 0 and scanning.wait(5)
        writer.start()
        assert not published.wait(.1)
        finish_scan.set()
        scanner.join(5)
        writer.join(5)
        assert not scanner.is_alive() and not writer.is_alive() and published.is_set()
    finally:
        finish_scan.set()
        if child.poll() is None:
            child.kill()
            child.wait()


@pytest.mark.skipif(os.name != 'posix', reason='production uses POSIX flock')
def test_lock_rejects_links_and_does_not_change_existing_permissions(tmp_path, monkeypatch):
    target = tmp_path/'target'
    target.write_text('retained')
    lock = tmp_path/'lock'
    lock.symlink_to(target)
    monkeypatch.setenv('SIRUI_OBJECT_REFERENCE_BARRIER', str(lock))
    with pytest.raises(OSError):
        with publication_reference_barrier():
            pytest.fail('symlink lock accepted')
    lock.unlink()
    lock.write_text('retained')
    lock.chmod(0o644)
    with pytest.raises(ValueError, match='identity'):
        with publication_reference_barrier():
            pytest.fail('insecure lock accepted')
    assert target.read_text() == lock.read_text() == 'retained'
    assert lock.stat().st_mode & 0o777 == 0o644
