import json
from pathlib import Path
import pstats
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]


def test_diagnostic_profiles_include_child_main_and_threads(tmp_path):
    output = tmp_path / 'profiles'
    program = '''import threading
def numerical_work():
 return sum(i*i for i in range(10000))
t=threading.Thread(target=numerical_work)
t.start();numerical_work();t.join()
'''
    result = subprocess.run([sys.executable, str(ROOT / 'scripts/profile_factor_processes.py'),
        '--output-root', str(output), '--', sys.executable, '-c', program], capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    receipts = [json.loads(path.read_text()) for path in output.glob('*.json')]
    assert len(receipts) == 1
    for row in receipts:
        stats = pstats.Stats(str(output / row['path']))
        calls = sum(value[1] for key, value in stats.stats.items() if key[2] == 'numerical_work')
        assert calls == 2
        assert stats.total_tt >= 0
        assert row['timer'] == 'time.process_time'


def test_forkserver_workers_have_independent_cpu_profiles(tmp_path):
    if sys.platform != 'linux':
        import pytest
        pytest.skip('formal worker start method is Linux forkserver')
    program = tmp_path / 'worker_program.py'
    program.write_text('''import multiprocessing,time
from concurrent.futures import ProcessPoolExecutor
def numerical_work(value):
 time.sleep(.05)
 return sum(i*i for i in range(value))
if __name__ == '__main__':
 with ProcessPoolExecutor(max_workers=2,mp_context=multiprocessing.get_context('forkserver')) as pool:
  assert len(list(pool.map(numerical_work,[10000]*4))) == 4
''')
    output = tmp_path / 'profiles'
    result = subprocess.run([sys.executable, str(ROOT / 'scripts/profile_factor_processes.py'),
        '--output-root', str(output), '--', sys.executable, str(program)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    workers = []
    for path in output.glob('*.pstats'):
        stats = pstats.Stats(str(path))
        if any(key[2] == 'numerical_work' for key in stats.stats):
            workers.append(path)
    assert len(workers) == 2
