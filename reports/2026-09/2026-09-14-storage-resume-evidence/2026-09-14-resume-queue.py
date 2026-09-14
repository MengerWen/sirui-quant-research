"""接续已启动的发布任务，迁移工作成果，再执行只读资源比较。"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

REPO = Path('/home/wenjie/src/sirui-quant-research')
REVISION = 'e41ed560'
RUN = Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02')
SNAPSHOT = Path('/tmp/sirui-old-factor-20260914-snapshot-r01/outbox/193a4035f0b545a2867203a32128674e/restored')
OUTBOX = Path('/tmp/sirui-old-factor-20260914-publish-r01/outbox')
ADOPT = Path('/tmp/sirui-old-factor-20260914-publish-r03')
LEGACY_DATES = ['2024-04-09', '2024-04-10', '2024-04-11', '2024-04-12', '2024-04-15',
                '2024-04-16', '2024-04-17', '2024-04-18', '2024-04-19', '2024-04-22',
                '2024-04-23', '2024-04-24', '2024-04-25', '2024-04-26', '2024-04-29', '2024-04-30']
sys.path.insert(0, str(REPO / '因子/algobench/src'))
from algobench.prescreen_runtime import ObjectPublication, publish_file


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--control', type=Path, required=True)
    parser.add_argument('--adopt-guard-pid', type=int, required=True)
    args = parser.parse_args()
    control = args.control
    control.mkdir(parents=True, exist_ok=True)
    if (control / 'queue.json').exists():
        raise RuntimeError('queue control already exists')
    publication = ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie')
    destination = RUN / 'control/resume-queue-20260914-r01'
    state = {'status': 'running', 'stage': 'adopt_completed_result_publication', 'completed': [],
             'source_revision': REVISION, 'launcher_sha256': digest(__file__),
             'starts_unfinished_day_retirement': False, 'starts_production': False}

    def publish(path, remote):
        sha = digest(path)
        publish_file(path, remote / 'generations' / sha / path.name, expected_sha256=sha,
                     object_publication=publication, prepare_parent=False)

    def save():
        path = control / 'queue.json'
        temporary = control / 'queue.tmp'
        temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(path)
        publish(path, destination)
        pointer = control / 'queue.commit.json'
        sha = digest(path)
        pointer.write_text(json.dumps({'path': str(destination / 'generations' / sha / path.name),
                                      'sha256': sha}), encoding='utf-8')
        publish_file(pointer, destination / pointer.name, expected_sha256=digest(pointer),
                     object_publication=publication, prepare_parent=False)

    def check():
        if (control / 'STOP').exists():
            raise InterruptedError('user requested a stage-boundary stop')
        revision = subprocess.check_output(['git', 'rev-parse', '--short=8', 'HEAD'], cwd=REPO, text=True).strip()
        dirty = subprocess.check_output(['git', 'status', '--porcelain'], cwd=REPO, text=True).strip()
        if revision != REVISION or dirty:
            raise RuntimeError('deployed checkout changed; preserving progress')

    def publish_guard(root, remote):
        for name in ('guard.path', 'guard.log', 'status.json', 'inventory.json'):
            path = root / name
            if path.is_file():
                publish(path, remote)
        pointer = root / 'guard.path'
        if pointer.is_file():
            publish(Path(pointer.read_text().strip()), remote)

    def guarded(stage, business):
        check()
        root = control / stage
        root.mkdir()
        state.update(stage=stage, command=business)
        save()
        env = os.environ.copy()
        env.update(TMPDIR=str(root), SIRUI_GUARD_RUNTIME_ROOT=str(root / 'guard-runtime'),
                   PYTHONDONTWRITEBYTECODE='1', GOMAXPROCS='1')
        argv = [sys.executable, str(REPO / 'scripts/run_guarded.py'), '--name', 'resume-' + stage,
                '--memory-max', '100G', '--memory-swap-max', '0', '--cpu-quota', '1600%',
                '--lock-name', 'heavy_task', '--watchdog-timeout', '600', '--watchdog-cpu-progress',
                '--manifest-out', str(root / 'guard.path'), '--evidence-root', str(root / 'evidence'),
                '--log', str(root / 'guard.log'), '--', *business]
        result = subprocess.run(argv, cwd=REPO, env=env)
        publish_guard(root, destination / stage)
        if result.returncode:
            raise RuntimeError(f'{stage} failed: exit={result.returncode}')
        state['completed'].append(stage)
        save()

    common = ['--object-publication-mount', '/home/wenjie/hdd-store',
              '--object-publication-prefix', 'quota/wenjie']
    try:
        save()
        while not (ADOPT / 'guard.path').exists():
            check()
            proc = Path(f'/proc/{args.adopt_guard_pid}/cmdline')
            if not proc.exists() or b'old-factor-publish-v2-r03' not in proc.read_bytes():
                raise RuntimeError('adopted publisher exited without final guard evidence')
            time.sleep(5)
        guard = json.loads(Path((ADOPT / 'guard.path').read_text().strip()).read_text())
        status = json.loads((ADOPT / 'status.json').read_text())
        publish_guard(ADOPT, destination / 'adopted-publication')
        if guard.get('exit_code') != 0 or status.get('status') != 'success':
            raise RuntimeError('adopted publisher did not complete successfully')
        state['completed'].append('adopt_completed_result_publication')
        finalize = control / 'finalize-first-day'
        guarded('finalize-first-day', [sys.executable, str(REPO / 'scripts/retire_open5m_raw_bank_audits.py'),
                '--run-root', str(RUN), '--outbox-root', str(OUTBOX), '--mode', 'all',
                '--start', '2024-01-02', '--end', '2024-01-02', '--workers', '16',
                '--inventory-path', str(finalize / 'inventory.json'), '--status-path', str(finalize / 'status.json'),
                '--control-publication-root', str(destination / 'finalize-first-day'), *common])
        guarded('migrate-work-roots', [sys.executable, str(REPO / 'scripts/migrate_old_factor_work_roots.py'),
                '--source-root', '/home/wenjie/.cache/sirui-f40',
                '--runtime-input', '/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-b086eab-r19/runtime_parameters.json',
                '--work', str(control / 'cache-migration'), '--destination', str(destination / 'work-roots'), *common])
        check()
        state['stage'] = 'resource-comparison'
        save()
        comparison = [sys.executable, str(REPO / 'scripts/run_old_factor_resource_comparison.py'),
                      '--work', str(control / 'resources'), '--run-root', str(RUN), '--source-outbox', str(SNAPSHOT),
                      '--destination', str(destination / 'resources'), '--repeats', '3',
                      '--legacy-dates', *LEGACY_DATES, '--audit-dates', '2024-08-01', '2024-10-09', *common]
        result = subprocess.run(comparison, cwd=REPO)
        if result.returncode:
            raise RuntimeError(f'resource comparison failed: exit={result.returncode}')
        state['completed'].append('resource-comparison')
        state.update(status='awaiting_full_business_validation', stage=None)
    except InterruptedError as exc:
        state.update(status='paused_by_user', error=str(exc))
    except Exception as exc:
        state.update(status='failed', error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        save()


if __name__ == '__main__':
    main()
