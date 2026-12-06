"""Run one complete Z3 configuration through the registered day benchmark."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
for name in ('scripts', '因子/algobench/src', 'lv2_snapshot_workspace/src'):
    sys.path.insert(0, str(ROOT / name))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES

TASK = 'szse-z3-speed-20261027'
HOME = Path('/home/wangly')
CONTROL = HOME / '.local/state/sirui' / TASK
OUTPUT = HOME / 'hdd-store/outputs/sirui/published/szse-model328-factor-bank' / TASK
HOT = Path('/tmp') / ('wangly-' + TASK)
ENVELOPE = 20 * 1024**3


def checkpoint():
    from cleanup_wangly_s3 import Objects
    from _storage_reads import storage_read
    from _open5m_t1_storage import local_bytes
    evidence = ROOT / 'reports/2026-10/2026-10-26-factor-computation-evidence/z2-final-delivery-audit.json'
    reference = json.loads(evidence.read_text())['storage']['budget']
    account = storage_read(Objects(timeout=20).account)
    quota = account['details']['quota']['quota']
    if reference['quota_bytes'] != quota:
        raise ValueError('bounded task account quota differs from the capacity evidence')
    used = max(account['size'], reference['conservative_bytes'])
    peak = used + ENVELOPE + 8_000_000_000 + 20_000_000_000
    quota_text = subprocess.check_output(['quota', '-w'], text=True, stderr=subprocess.PIPE)
    row = next((line.split() for line in quota_text.splitlines() if re.match(r'\s*/dev/', line)), None)
    if row is None:
        raise ValueError('bounded task system quota unavailable')
    available = (int(row[3]) - int(row[1])) * 1024
    control, hot = local_bytes(CONTROL), local_bytes(HOT)
    required = SYSTEM_FREE_RESERVE_BYTES + max(0, 64 * 1024**2 - control)
    if (peak > quota or available < required
            or control > 64 * 1024**2 or hot > 8 * 1024**3):
        raise ValueError('bounded task storage admission failed')
    return dict(account=account, reference=dict(path=str(evidence), sha256=sha256_file(evidence)),
        conservative_bytes=used, quota_bytes=quota, planned_peak_bytes=peak,
        retained_envelope_bytes=ENVELOPE, control_bytes=control, hot_bytes=hot,
        system_available_bytes=available, required_system_free_bytes=required,
        system_free_reserve_bytes=SYSTEM_FREE_RESERVE_BYTES)


def command(body, *, label):
    pointer = CONTROL / (label + '-guard.path')
    subprocess.run(['/usr/bin/python3.14', str(ROOT / 'scripts/run_guarded.py'),
        '--name', label, '--memory-max', '100G', '--memory-swap-max', '0',
        '--cpu-quota', '1600%', '--lock-name', 'heavy_task', '--trading-window', 'freeze',
        '--watchdog-cpu-progress', '--watchdog-timeout', '600', '--watchdog-check-interval', '30',
        '--manifest-pointer', '--manifest-out', str(pointer), '--log', str(CONTROL / (label + '.log')),
        '--', sys.executable, *map(str, body)], cwd=ROOT, check=True)
    guard = Path(pointer.read_text().strip())
    if json.loads(guard.read_text()).get('exit_code') != 0:
        raise ValueError('Z3 guarded command did not succeed')
    return guard


def configure_environment():
    os.environ['PYTHONPATH'] = os.pathsep.join(str(ROOT / name) for name in
        ('scripts', '因子/algobench/src', 'lv2_snapshot_workspace/src', '因子/lowlat/src'))
    os.environ.update(NUMBA_CACHE_DIR=str(HOT / 'numba'), PYTHONPYCACHEPREFIX=str(HOT / 'pycache'),
        SIRUI_GUARD_RUNTIME_ROOT=str(CONTROL / 'guard-runtime'),
        SIRUI_OBJECT_REFERENCE_BARRIER=str(HOT / '.object-reference.lock'),
        NUMPY_MADVISE_HUGEPAGE='0', MIMALLOC_ALLOW_THP='0', ARROW_DEFAULT_MEMORY_POOL='mimalloc',
        OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1', NUMEXPR_NUM_THREADS='1', NUMBA_NUM_THREADS='1')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--configuration', choices=('B', 'C', 'D'), required=True)
    p.add_argument('--attempt', required=True)
    p.add_argument('--expected-revision', required=True)
    p.add_argument('--resource-config', type=Path, default=ROOT / '因子/algobench/configs/szse_model328_resources_v1.json')
    a = p.parse_args()
    if not re.fullmatch(r'[a-z0-9-]+', a.attempt):
        raise ValueError('invalid Z3 attempt')
    if Path.home() != HOME or subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip() != a.expected_revision:
        raise ValueError('Z3 account/revision differs')
    if subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all'], text=True).strip():
        raise ValueError('Z3 requires the clean published checkout')
    CONTROL.mkdir(parents=True, exist_ok=True)
    configure_environment()
    atomic_write_json(CONTROL / (a.attempt + '-capacity.json'), checkpoint())
    config = ROOT / '因子/algobench/configs'
    old = HOME / 'hdd-store/outputs/sirui/f40-full-period-20261024/calibration/runtime_parameters.json'
    new = HOME / 'hdd-store/outputs/sirui/szse-t1-structural-20261026/structural-601-v8/runtime_parameters.json'
    runtime = new if a.configuration == 'D' else old
    expected = ('5b608dd623287cce07666741b6d158230c8aa43b7323e48d77181dd6bc0c6aeb' if a.configuration == 'D'
        else '7e086abb8abf3f33a1e97228c8cc9e6ba115e9a9c5a0de2fcfa6ab604d59dd25')
    if sha256_file(runtime) != expected:
        raise ValueError('Z3 frozen runtime SHA differs')
    inputs = CONTROL / (a.attempt + '-inputs')
    bank, hot = OUTPUT / a.attempt, HOT / a.attempt
    publication = ['--object-publication-prefix', 'sirui-wangly/wangly', '--object-publication-mount', HOME / 'hdd-store']
    benchmark = ROOT / 'scripts/benchmark_corrected344_factors.py'
    command([benchmark, 'prepare', '--collection-root',
        HOME / 'hdd-store/outputs/sirui/corrected-replay-344-recalibration-20261020/structural-601-v7-r01',
        '--config', config / 'formal_scoring_open5m_model328_v1.yaml', '--runtime-parameters', runtime,
        '--expected-runtime-sha256', expected, '--expected-revision', a.expected_revision,
        '--feature-manifest', config / ('open5m_corrected_344_scope_v1.json' if a.configuration == 'B' else 'open5m_corrected_344_scope_v3.json'),
        '--quote-tick-validation-root', HOME / 'hdd-store/outputs/sirui/published/szse-model328-factor-bank/model328-preparation-20261012T0328Z/quote-validation',
        '--resource-config', a.resource_config, '--output-root', inputs,
        *(['--comparison-old-runtime'] if a.configuration == 'C' else []), *publication], label=a.attempt + '-prepare')
    guard = command([benchmark, 'run', '--input-preflight', inputs / 'input-preflight.json',
        '--resource-config', a.resource_config, '--output-root', bank,
        '--hot-root', hot, '--scratch-root', hot / 'scratch', '--expected-revision', a.expected_revision,
        '--date', '2026-03-19', '--attempt', a.attempt, *publication], label=a.attempt)
    command([benchmark, 'accept', '--output-root', bank, '--hot-root', hot,
        '--guard-manifest', guard, *publication], label=a.attempt + '-accept')
    atomic_write_json(CONTROL / (a.attempt + '-completed.json'), dict(configuration=a.configuration,
        revision=a.expected_revision, guard=str(guard), sample=str(bank / 'complete_process_sample.json'), storage=checkpoint()))


if __name__ == '__main__':
    main()
