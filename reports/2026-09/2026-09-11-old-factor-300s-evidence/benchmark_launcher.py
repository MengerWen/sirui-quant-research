"""复用正式入口和保护器，保存完整单日与独立验收证据。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

REPO = Path('/home/wenjie/src/sirui-quant-research')
OUTPUTS = Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank')


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def diagnostic_reference_panel(current, previous, code):
    previous = previous.loc[previous.code.eq(code)].reset_index(drop=True)
    omitted = previous.columns.difference(current.columns)
    # 全日无证据股票可引入全空 diag__ 列，单个有证据股票不会生成这些列。
    if any(not name.startswith('diag__') for name in omitted) or not previous[omitted].isna().all().all():
        raise ValueError('diagnostic comparison cannot omit formal or populated columns')
    return previous.loc[:, current.columns]


def acceptance(root, reference, *, comparison_only=False):
    sys.path[:0] = [str(REPO/'scripts'), str(REPO/'因子/algobench/src')]
    from build_open5m_raw_bank_acceptance import build
    from algobench.formal_panel import resolve_day_manifest
    from algobench.formal_day_buckets import formal_day_bucket_root
    from algobench.formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
    import pandas as pd
    import pyarrow.parquet as pq
    result = json.loads((root/'FACTOR_BANK_RESULT.json').read_text()) if comparison_only else build(root)
    comparison = dict(passed=False, source=str(reference))
    try:
        current = json.loads((root/'result.json').read_text())
        previous = json.loads((reference/'result.json').read_text())
        current_frame = pq.ParquetFile(current['output_files'][0]['path']).read().to_pandas()
        previous_frame = pq.ParquetFile(previous['output_files'][0]['path']).read().to_pandas()
        diagnostic_stock = current.get('diagnostic_stock')
        if diagnostic_stock:
            assert not current['full_factor_bank_benchmark'] and not result['performance_passed']
            assert current_frame.code.tolist() == [diagnostic_stock]
            previous_frame = diagnostic_reference_panel(current_frame, previous_frame, diagnostic_stock)
        pd.testing.assert_frame_equal(current_frame, previous_frame, check_exact=True)
        date = current['dates'][0]
        current_manifest = resolve_day_manifest(current['factor_manifests'][0])
        previous_manifest = resolve_day_manifest(previous['factor_manifests'][0])
        if diagnostic_stock:
            assert current_manifest['expected_codes'] == [diagnostic_stock]
            assert len(current_manifest['stock_day_exactness_evidence']) == 1
        entries = []
        for directory, manifest in ((root, current_manifest), (reference, previous_manifest)):
            p = formal_day_bucket_root(directory, date, window_token=manifest['factor_window_token'])/'manifest.json'
            entries.append(json.loads(p.read_text())['metadata']['entries'])
        counts = {}
        for kind in RAW_BANK_AUDIT_SCHEMAS:
            fields = ('row_count', 'logical_fingerprint', 'schema_version')
            normalize = lambda rows: {code: {f: row[f] for f in fields} for code, row in rows.items()
                if not diagnostic_stock or code == diagnostic_stock}
            if normalize(entries[0][kind]) != normalize(entries[1][kind]):
                raise ValueError('order audit differs from reference: '+kind)
            counts[kind] = sum(row['row_count'] for row in entries[0][kind].values())
        def identities(manifest):
            return {row['code']: {key: row[key] for key in ('input_tables', 'factor_events', 'shared_artifacts',
                'response_winners')} for row in manifest['stock_day_exactness_evidence']
                if not diagnostic_stock or row['code'] == diagnostic_stock}
        if identities(current_manifest) != identities(previous_manifest):
            raise ValueError('input, shared-artifact or response identity differs from reference')
        comparison.update(passed=True, diagnostic_stock=diagnostic_stock,
            full_day_performance_scope=not bool(diagnostic_stock), rows=len(current_frame), audit_rows=counts,
            input_artifact_identity_stocks=len(current_manifest['stock_day_exactness_evidence']))
    except Exception as exc:
        comparison.update(error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        save(root/'factor_exact_comparison.json', comparison)
    print(json.dumps(dict(passed=result['passed'], performance_passed=result['performance_passed'],
        comparison=comparison), ensure_ascii=False))


def run(args):
    root = OUTPUTS/args.run_name
    root.mkdir(parents=True, exist_ok=False)
    local = Path('/home/wenjie/.cache/sirui-f40')/args.run_name
    local.mkdir(parents=True, exist_ok=False)
    bulk = Path('/tmp')/('sirui-raw-bank-'+args.run_name)
    bulk.mkdir(mode=0o700, parents=True, exist_ok=False)
    scratch = Path('/home/wenjie/hdd-store/scratch/sirui/old-factor-bank')/args.run_name
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip()
    if not revision.startswith(args.revision):
        raise ValueError('unexpected deployment revision')
    env = os.environ.copy()
    env['NUMBA_CACHE_DIR'] = str(args.numba_cache_root or local/'numba')
    env['SIRUI_PROGRESS_HOT_ROOT'] = str(local/'progress')
    (local/'matching-events').mkdir()
    env['SIRUI_F40_TELEMETRY_DIR'] = str(local/'matching-events')
    for name in ('NUMBA_NUM_THREADS', 'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
        env[name] = '1'
    command = [sys.executable, 'scripts/run_open5m_raw_bank.py',
        '--config', str(REPO/'因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml'),
        '--runtime-parameters', '/home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-b086eab-r19/runtime_parameters.json',
        '--output-root', str(root), '--scratch-root', str(scratch), '--expected-revision', revision,
        '--date', args.date, '--local-temp-root', str(local), '--extract-workers', str(args.extract_workers),
        '--local-spool-root', str(bulk),
        '--compute-workers', str(args.compute_workers), '--compute-queue-depth', str(args.queue_depth), '--parser-threads', '1',
        '--materialized-day-limit', '1', '--execution-variant', 'optimized', '--local-derived-scratch',
        '--compute-memory-budget-gib', str(args.memory_budget), '--compute-memory-bytes-per-input-row', str(args.row_bytes),
        '--publication-workers', str(args.publication_workers), '--python-runtime-manifest',
        '/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/python-runtime-stage-r02/result.json',
        '--release-worker-memory', '--worker-reclaim-threshold-mib', str(args.reclaim_threshold_mib)]
    if args.candidate_spool:
        command += ['--f40-candidate-spool']
    if args.streaming_dispatch_after_extraction:
        command += ['--streaming-dispatch-after-extraction']
    if args.profile_stock:
        command += ['--profile-stock', args.profile_stock]
    if args.diagnostic_stock:
        command += ['--diagnostic-stock', args.diagnostic_stock]
    if args.direct_object_publication:
        command += ['--object-publication-prefix', 'quota/wenjie',
            '--object-publication-mount', '/home/wenjie/hdd-store']
    if args.compress_day_manifests:
        command += ['--compress-day-manifests']
    guard = [sys.executable, 'scripts/run_guarded.py', '--memory-max', '100G', '--lock-name', 'heavy_task',
        '--watchdog-timeout', '600', '--watchdog-check-interval', '30', '--watchdog-cpu-progress',
        '--watchdog-path', str(root/'progress.json')]
    business = [*guard, '--name', 'rawbank-'+args.run_name[:48], '--manifest-out', str(root/'guard_manifest.path'),
        '--log', str(root/'business.log'), '--', *command]
    save(root/'launcher_identity.json', dict(argv=business, pid=os.getpid(), revision=revision,
        started_unix=time.time(), reference=str(args.reference), local_hot=str(local),
        orchestration_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        numba_cache_dir=env['NUMBA_CACHE_DIR'], jit_cache_mode='persistent' if args.numba_cache_root else 'new'))
    save(root/'storage_preflight.json', dict(local_hot=str(local), bulk_spool=str(bulk),
        filesystems=subprocess.run(['df','-h',str(local),str(bulk),str(root)],capture_output=True,text=True).stdout,
        quota=subprocess.run(['quota','-vs'],capture_output=True,text=True).stdout,
        bulk_spool_charged_to_100_gib_guard=True))
    with (root/'preflight.log').open('w') as log:
        subprocess.run([*command, '--preflight-only'], cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
    started = time.monotonic()
    with (root/'launcher.log').open('w') as log:
        code = subprocess.run(business, cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
    record = dict(exit_code=code, business_outer_seconds=time.monotonic()-started, completed_unix=time.time())
    save(root/'launcher_result.json', record)
    if code == 0:
        accept = [*guard, '--name', 'accept-'+args.run_name[:48], '--manifest-out', str(root/'acceptance_guard.path'),
            '--log', str(root/'acceptance.log'), '--', sys.executable, str(Path(__file__).resolve()),
            '--acceptance-root', str(root), '--reference', str(args.reference)]
        with (root/'acceptance_launcher.log').open('w') as log:
            record['acceptance_exit_code'] = subprocess.run(accept, cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
        save(root/'launcher_result.json', record)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--run-name')
    parser.add_argument('--date')
    parser.add_argument('--revision')
    parser.add_argument('--reference', type=Path, required=True)
    parser.add_argument('--profile-stock')
    parser.add_argument('--diagnostic-stock')
    parser.add_argument('--direct-object-publication', action='store_true')
    parser.add_argument('--compress-day-manifests', action='store_true')
    parser.add_argument('--streaming-dispatch-after-extraction', action='store_true')
    parser.add_argument('--memory-budget', type=int, default=64)
    parser.add_argument('--row-bytes', type=int, default=50000)
    parser.add_argument('--extract-workers', type=int, default=8)
    parser.add_argument('--compute-workers', type=int, default=16)
    parser.add_argument('--queue-depth', type=int, default=24)
    parser.add_argument('--publication-workers', type=int, default=8)
    parser.add_argument('--reclaim-threshold-mib', type=int, default=1536)
    parser.add_argument('--candidate-spool', action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument('--numba-cache-root', type=Path)
    parser.add_argument('--acceptance-root', type=Path)
    parser.add_argument('--comparison-only', action='store_true')
    args = parser.parse_args()
    if args.acceptance_root:
        acceptance(args.acceptance_root, args.reference, comparison_only=args.comparison_only)
    else:
        run(args)
