"""并发进度发布和完整历史日的校验复用。"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import sys
import threading

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'scripts'))
import run_cancel_phase_prescreen as runner


def test_concurrent_progress_writers_publish_complete_json(tmp_path, monkeypatch):
    barrier = threading.Barrier(2)
    replace_lock = threading.Lock()
    replace = runner.os.replace
    def simultaneous_replace(source, destination):
        barrier.wait(timeout=5)
        # 固定为写入均已结束、替换先后完成的调度，避免 Windows 并发重命名差异。
        with replace_lock:
            replace(source, destination)
    monkeypatch.setattr(runner.os, 'replace', simultaneous_replace)
    path = tmp_path / 'progress.json'
    values = [dict(stage='point_and_market_tables', payload='a' * 10000),
              dict(stage='business_checks', payload='b' * 20000)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(runner.write_json, path, value) for value in values]
        for future in futures:
            future.result()
    assert json.loads(path.read_text()) in values
    assert list(tmp_path.iterdir()) == [path]


@pytest.fixture
def complete_history(tmp_path):
    from run_open5m_cancel_phase_panel import digest
    days = ['2024-01-02', '2024-01-03']
    c = runner.load_contract(ROOT / 'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml')
    c.update(history_days=2, dates_hash=digest(days))
    source = tmp_path / 'source'
    day_run = source / 'output/runs' / days[0]
    day_root = day_run / 'output' / ('day=' + days[0])
    day_root.mkdir(parents=True)
    names = ['factor_diagnostics.parquet', 'market_states.parquet', 'evaluation_labels.parquet',
             'return_diagnostics.parquet', 'uncertainty.parquet', 'support_diagnostics.parquet',
             'age_block_statistics.parquet', 'peak_statistics.parquet', 'descriptor_correlations.parquet',
             'model_protocol.json', 'peak_shapes.svg', 'reduction_timing.json']
    for name in names:
        (day_root / name).write_bytes(name.encode())
    identity = dict(date=days[0], codes=['000001'], contract_hash=c['contract_hash'],
                    dates=days, dates_hash=c['dates_hash'], files={'input.parquet': 'input-hash'})
    runner.write_json(day_root / 'completion.json', dict(status='complete', date=days[0],
        codes=identity['codes'], contract_hash=c['contract_hash'],
        files={name: runner.file_hash(day_root / name) for name in names}))
    runner.write_json(day_run / 'run_manifest.json', dict(business_complete=True, revision='a'*40,
                                                        input_identity=identity, contract=c))
    runner.write_json(day_run / 'correctness.json', dict(passed=True))
    runner.write_json(day_run / 'timing.json', dict(exit_code=0, full_day_wall_seconds=27.))
    runner.write_json(source / 'output/completed_days.json', [dict(date=days[0], run_root=str(day_run))])
    source_approval = dict(approved=True, business_revision='a'*40, approved_by='user', user_message='run',
        output_root=str(source.resolve()), **{k:c[k] for k in
        ('contract_hash','dates_hash','workers','memory_max','source_total','source_directions')})
    runner.write_json(source / 'history_approval.json', source_approval)
    approval = dict(reuse_history_root=str(source.resolve()), reuse_history_revision='a'*40)
    return source, day_run, c, identity, approval


def test_reuse_validates_outputs_without_mutating_source(complete_history):
    source, day_run, c, identity, approval = complete_history
    before = {str(p):runner.file_hash(p) for p in source.rglob('*') if p.is_file()}
    days, revision = runner.reusable_history_days(source, c, approval, identity['dates'])
    assert list(days) == [identity['date']]
    record = runner.validate_history_day(day_run, identity['date'], c, identity, revision)
    assert record['stocks'] == 1 and record['revision'] == 'a'*40
    assert before == {str(p):runner.file_hash(p) for p in source.rglob('*') if p.is_file()}


@pytest.mark.parametrize('fault', ['bytes', 'missing', 'codes', 'input', 'revision', 'exit', 'correctness', 'path'])
def test_reuse_rejects_incomplete_or_incompatible_day(complete_history, fault):
    source, day_run, c, identity, approval = complete_history
    day_root = day_run / 'output' / ('day=' + identity['date'])
    if fault == 'bytes':
        (day_root / 'uncertainty.parquet').write_bytes(b'changed')
    elif fault in ('missing', 'codes', 'path'):
        path = day_root / 'completion.json';value = runner.read_json(path)
        if fault == 'missing':value['files'].pop('uncertainty.parquet')
        elif fault == 'codes':value['codes'] = ['000002']
        else:value['files']['../escape'] = 'bad-hash'
        runner.write_json(path, value)
    elif fault in ('input', 'revision'):
        path = day_run / 'run_manifest.json';value = runner.read_json(path)
        if fault == 'input':value['input_identity']['files']['input.parquet'] = 'changed'
        else:value['revision'] = 'b'*40
        runner.write_json(path, value)
    elif fault == 'exit':runner.write_json(day_run / 'timing.json', dict(exit_code=1))
    else:runner.write_json(day_run / 'correctness.json', dict(passed=False))
    with pytest.raises(ValueError):
        runner.validate_history_day(day_run, identity['date'], c, identity, 'a'*40)


def test_reuse_rejects_calendar_gaps_and_unapproved_root(complete_history):
    source, day_run, c, identity, approval = complete_history
    with pytest.raises(ValueError, match='not approved'):
        runner.reusable_history_days(source, c, {}, identity['dates'])
    runner.write_json(source / 'output/completed_days.json', [dict(date=identity['dates'][1],run_root=str(day_run))])
    with pytest.raises(ValueError, match='calendar prefix'):
        runner.reusable_history_days(source, c, approval, identity['dates'])


def test_history_controller_reuses_prefix_and_launches_first_unfinished_day(complete_history, tmp_path, monkeypatch):
    from types import SimpleNamespace
    import cancel_phase_prescreen_history as history
    source, day_run, c, identity, approval = complete_history
    target = tmp_path / 'target'
    args = SimpleNamespace(input_audit=target/'input.json', approval=target/'approval.json', reuse_history=source,
        output=target/'output', progress_hot_path=tmp_path/'hot/progress.json', scratch=tmp_path/'scratch',
        config=ROOT/'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml', expected_revision='b'*40)
    runner.write_json(args.input_audit, identity);runner.write_json(args.approval, approval)
    projected=[];commands=[]
    class Projection:
        def __init__(self, root):pass
        def __enter__(self):return self
        def __exit__(self, *args):pass
        def add_day(self, root):projected.append(root)
    class Child:
        returncode=1
        def __init__(self, command, **kwargs):commands.append(command)
        def poll(self):return self.returncode
    monkeypatch.setattr(history, 'HistoryProjectionStore', Projection)
    monkeypatch.setattr(runner, 'audit_inputs', lambda c, day, **kwargs: {**identity, 'date':day})
    monkeypatch.setattr(runner.subprocess, 'Popen', Child)
    with pytest.raises(RuntimeError, match='failed on 2024-01-03'):
        runner.run_history(args, c)
    assert projected == [day_run/'output/day=2024-01-02']
    assert len(commands) == 1 and commands[0][commands[0].index('--date')+1] == '2024-01-03'
    assert runner.read_json(args.output/'completed_days.json')[0]['reused'] is True


def test_atomic_write_failure_preserves_published_progress(tmp_path, monkeypatch):
    path = tmp_path / 'progress.json'
    runner.write_json(path, dict(stage='source_and_compute'))
    def fail_replace(*args):
        raise OSError('publication failed')
    monkeypatch.setattr(runner.os, 'replace', fail_replace)
    with pytest.raises(OSError, match='publication failed'):
        runner.write_json(path, dict(stage='business_complete'))
    assert runner.read_json(path) == dict(stage='source_and_compute')
    assert list(tmp_path.iterdir()) == [path]
