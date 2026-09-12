"""Run the frozen 601-day bank and its independent acceptance in a detached checkout."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

REVISION = '2c5cc452098ca51ebe758eaf2d7205392ae91419'
REPO = Path('/home/wenjie/src/sirui-raw-bank-production-2c5cc452')
RUN = 'history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02'
OUTPUT = Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank') / RUN
HOT = Path('/home/wenjie/.cache/sirui-f40') / RUN
BULK = Path('/tmp') / ('sirui-raw-bank-' + RUN)
PROGRESS = Path('/tmp') / ('sirui-raw-bank-progress-' + RUN)
RUNTIME = Path('/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-b086eab-r19/runtime_parameters.json')
RUNTIME_SHA = '40513893b34f31abf82ea5c7e54aa5d3be15456169e05ef0a52cd84f68826f27'


def save(name, value):
    path = OUTPUT / name
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def verified_environment():
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip()
    assert revision == REVISION
    assert not subprocess.check_output(['git', 'status', '--porcelain'], cwd=REPO).strip()
    runtime = json.loads(RUNTIME.read_text())
    dates = runtime['kernel_calibration']['dates']
    assert runtime['bundle_content_sha256'] == RUNTIME_SHA
    assert len(dates) == 601 and dates == sorted(set(dates))
    assert (dates[0], dates[-1]) == ('2024-01-02', '2026-06-30')
    env = os.environ.copy()
    env['PYTHONPATH'] = ':'.join(str(REPO / p) for p in (
        '因子/algobench/src', 'lv2_snapshot_workspace/src', '因子/lowlat/src'))
    env['SIRUI_REPO_ROOT'] = str(REPO)
    env['NUMBA_CACHE_DIR'] = str(HOT / 'numba')
    env['SIRUI_PROGRESS_HOT_ROOT'] = str(PROGRESS)
    env['SIRUI_F40_TELEMETRY_DIR'] = str(HOT / 'matching-events')
    for name in ('NUMBA_NUM_THREADS', 'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS',
                 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'BLIS_NUM_THREADS'):
        env[name] = '1'
    return env, dates


def commands():
    business = [sys.executable, 'scripts/run_open5m_raw_bank.py',
        '--config', str(REPO / '因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml'),
        '--runtime-parameters', str(RUNTIME), '--output-root', str(OUTPUT),
        '--scratch-root', '/home/wenjie/hdd-store/scratch/sirui/old-factor-bank/' + RUN,
        '--expected-revision', REVISION, '--local-temp-root', str(HOT),
        '--local-spool-root', str(BULK), '--extract-workers', '8', '--compute-workers', '16',
        '--compute-queue-depth', '24', '--parser-threads', '1', '--materialized-day-limit', '1',
        '--execution-variant', 'optimized', '--local-derived-scratch',
        '--compute-memory-budget-gib', '80', '--compute-memory-bytes-per-input-row', '20000',
        '--publication-workers', '16', '--python-runtime-manifest',
        '/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/python-runtime-stage-r02/result.json',
        '--release-worker-memory', '--worker-reclaim-threshold-mib', '1536',
        '--f40-candidate-spool', '--streaming-dispatch-after-extraction',
        '--object-publication-prefix', 'quota/wenjie', '--object-publication-mount',
        '/home/wenjie/hdd-store', '--compress-day-manifests']
    guard = [sys.executable, 'scripts/run_guarded.py', '--memory-max', '100G',
        '--lock-name', 'heavy_task', '--watchdog-timeout', '600',
        '--watchdog-check-interval', '30', '--watchdog-cpu-progress',
        '--watchdog-path', str(OUTPUT / 'progress.json')]
    guarded = [*guard, '--name', 'rawbank-history-2c5cc452-601d-r02',
        '--manifest-out', str(OUTPUT / 'guard_manifest.path'),
        '--log', str(OUTPUT / 'business.log'), '--', *business]
    acceptance = [*guard, '--name', 'accept-history-2c5cc452-601d-r02',
        '--manifest-out', str(OUTPUT / 'acceptance_guard.path'),
        '--log', str(OUTPUT / 'acceptance.log'), '--', sys.executable,
        'scripts/build_open5m_raw_bank_acceptance.py', '--run-root', str(OUTPUT)]
    return business, guarded, acceptance


def prepare():
    env, dates = verified_environment()
    quote_gate_path = Path('/home/wenjie/.cache/sirui-f40/history-recovery-20260912/full-calendar-result.json')
    quote_gate = json.loads(quote_gate_path.read_text())
    assert quote_gate['status'] == 'passed' and quote_gate['date_count'] == len(dates)
    assert quote_gate['first_date'] == dates[0] and quote_gate['last_date'] == dates[-1]
    assert quote_gate['business_revision'] == REVISION
    assert quote_gate['runtime_content_sha256'] == RUNTIME_SHA
    assert quote_gate['unresolved_exemptions'] == 0
    catalog = REPO / '因子/algobench/configs/szse_quote_tick_exemptions_v1.yaml'
    assert quote_gate['catalog_sha256'] == hashlib.sha256(catalog.read_bytes()).hexdigest()
    for p in (OUTPUT, HOT, BULK, PROGRESS):
        p.mkdir(parents=True, exist_ok=False)
    (HOT / 'matching-events').mkdir()
    business, guarded, acceptance = commands()
    plan = dict(run_name=RUN, business_revision=REVISION, checkout=str(REPO),
        output_root=str(OUTPUT), local_hot=str(HOT), bulk_spool=str(BULK), progress_hot_root=str(PROGRESS),
        date_count=len(dates), first_date=dates[0], last_date=dates[-1], dates=dates,
        runtime_content_sha256=RUNTIME_SHA, labels_built=False, profile_instrumented=False,
        full_universe=True, business_argv=guarded, acceptance_argv=acceptance,
        launcher_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        codex_monitoring=False, failure_policy='stop and retain completed dates and evidence',
        prepared_unix=time.time())
    plan['full_calendar_quote_preflight'] = quote_gate
    plan['full_calendar_quote_preflight_sha256'] = hashlib.sha256(quote_gate_path.read_bytes()).hexdigest()
    save('production_launch_plan.json', plan)
    with (OUTPUT / 'preflight.log').open('w') as log:
        subprocess.run([*business, '--preflight-only'], cwd=REPO, env=env,
            stdout=log, stderr=subprocess.STDOUT, check=True)
    preflight = json.loads((OUTPUT / 'startup_preflight.json').read_text())
    assert preflight['selected_dates']['dates'] == dates
    assert preflight['registry']['formal_column_count'] == 284
    assert preflight['registry']['diagnostic_column_count'] == 4
    assert preflight['runtime']['content_sha256'] == RUNTIME_SHA
    assert preflight['day_bucket_publication']['object_publication']['remote_mapping_verified']
    save('production_status.json', dict(phase='ready', prepared_unix=time.time(), date_count=601))
    print(json.dumps(dict(preflight_passed=True, output_root=str(OUTPUT), date_count=601)), flush=True)


def run():
    env, dates = verified_environment()
    plan = json.loads((OUTPUT / 'production_launch_plan.json').read_text())
    assert plan['launcher_sha256'] == hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    assert json.loads((OUTPUT / 'production_status.json').read_text())['phase'] == 'ready'
    _, guarded, acceptance = commands()
    assert guarded == plan['business_argv'] and acceptance == plan['acceptance_argv']
    # Exclusive claim prevents a second launcher from starting the same fresh run.
    with (HOT / 'launcher.claim').open('x') as f:
        f.write(str(os.getpid()))
    status = dict(phase='business_running', launcher_pid=os.getpid(), started_unix=time.time(),
        business_revision=REVISION, date_count=len(dates), output_root=str(OUTPUT))
    save('production_status.json', status)
    try:
        with (OUTPUT / 'launcher.log').open('w') as log:
            process = subprocess.Popen(guarded, cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT)
            status['business_guard_pid'] = process.pid
            save('production_status.json', status)
            status['business_exit_code'] = process.wait()
        if status['business_exit_code'] != 0:
            raise RuntimeError('business guard exited with code ' + str(status['business_exit_code']))
        status['phase'] = 'acceptance_running'
        save('production_status.json', status)
        with (OUTPUT / 'acceptance_launcher.log').open('w') as log:
            process = subprocess.Popen(acceptance, cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT)
            status['acceptance_guard_pid'] = process.pid
            save('production_status.json', status)
            status['acceptance_exit_code'] = process.wait()
        if status['acceptance_exit_code'] != 0:
            raise RuntimeError('acceptance guard exited with code ' + str(status['acceptance_exit_code']))
        result = json.loads((OUTPUT / 'FACTOR_BANK_RESULT.json').read_text())
        assert result['business_correctness_passed'] and result['full_universe']
        assert result['dates'] == dates and len(result['factor_files']) == 601
        status.update(phase='complete', completed_unix=time.time(), accepted=True)
    except BaseException as exc:
        status.update(phase='failed', failed_unix=time.time(), error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        save('production_status.json', status)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare', action='store_true')
    args = parser.parse_args()
    prepare() if args.prepare else run()

