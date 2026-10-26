"""用已验收的 T1 对照和完整代码身份准备同根续跑声明。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess

import _bootstrap  # noqa: F401
from algobench.durable_control import durable_json
from algobench.formal_calibration_compatibility import load_compatibility_declaration
from algobench.formal_calibration_lineage import scientific_code_identity
from algobench.formal_calibration_scope import FULL_DATES_SHA256
from algobench.formal_model328_manifest import content_hash
from build_open5m_selected_date_calibration_result import resolve_guard_report
import run_open5m_selected_date_calibration as selected
import run_open5m_real_data_calibration as daily

ROOT = Path(__file__).resolve().parents[1]
SOURCE_REVISION = 'a97302885873fc96730357799e04dec3a279f3bb'
CONFIG = ROOT / '因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v8.yaml'
KERNEL_SHA = '3a34afb0fc9303580e6b1a915539552093c316925e202f90b533b0ebe508dbac'
COMPUTE_REVIEW_REVISION = '6edbc3b02b6d96391370048f7214016746ff3109'
INACTIVE_PRODUCTION_REVISIONS = {
    '因子/algobench/src/algobench/formal_parallel_production_pairs.py': 'c8fd23560d7f873daec7d920997aaa1ae6769911',
    '因子/algobench/src/algobench/formal_factor_day_pipeline.py': '597422e295157fd3fa994781b09654511de059eb',
    '因子/algobench/src/algobench/formal_model328_sources.py': '0360fe8567ad030639fb47b2d476769d476ba7ed',
}
CORE_FILES = ('scripts/run_open5m_real_data_calibration.py',
              'scripts/run_open5m_selected_date_calibration.py',
              'scripts/build_open5m_selected_date_calibration_result.py',
              '因子/algobench/src/algobench/formal_real_data_calibration.py',
              '因子/algobench/src/algobench/formal_structural_calibration.py',
              '因子/algobench/src/algobench/formal_calibration_quantiles.py',
              '因子/algobench/src/algobench/formal_pairing.py',
              '因子/algobench/src/algobench/formal_pair_stream.py')


def compatibility_pairs(receipts, *, known_sources, target, contract, config_hash, proofs):
    pairs = {}
    for receipt in receipts:
        lineage = receipt['calibration_lineage']
        source = lineage['scientific_code_sha256']
        if source not in known_sources or receipt['config_hash'] != config_hash:
            raise ValueError('T1 source scientific identity or configuration differs')
        pair = dict(source_scientific_code_sha256=source, target_scientific_code_sha256=target,
            source_calculation_contract_hash=receipt['calculation_contract_hash'],
            target_calculation_contract_hash=contract, config_hash=config_hash,
            feature_scope_identity=lineage['feature_scope_identity'],
            source_replay_options=lineage['replay_options'], target_replay_options=lineage['replay_options'],
            proofs=proofs)
        if source in pairs and pairs[source] != pair:
            raise ValueError('T1 source contracts disagree within a scientific identity')
        pairs[source] = pair
    return list(pairs.values())


def run(args):
    def git(*items):
        return subprocess.check_output(['git', *items], cwd=ROOT)
    revision = git('rev-parse', 'HEAD').decode().strip()
    if revision != args.expected_revision or daily._sha256_file(args.kernel_bundle) != KERNEL_SHA:
        raise ValueError('T1 resume execution or kernel identity differs')
    if args.state_root.exists():
        raise FileExistsError('T1 resume proof directory already exists')
    prior = load_compatibility_declaration(args.prior_declaration, args.expected_prior_sha256)
    science = scientific_code_identity()
    source_files = [name for name in git('ls-tree', '-r', '--name-only', '-z', SOURCE_REVISION).decode().split('\0')
                    if name.endswith('.py') and (name in CORE_FILES or name in science['files']
                        or any(name.startswith(prefix) and 'ml' not in Path(name[len(prefix):]).parts
                               for prefix in ('因子/algobench/src/algobench/', '因子/lowlat/src/lowlat/',
                                              'lv2_snapshot_workspace/src/snapshot/')))]
    source_files = sorted(set(source_files) | {name for name in science['files']
        if name.startswith('scripts/') and git('cat-file', '-t', SOURCE_REVISION + ':' + name).strip() == b'blob'})
    before = {name: hashlib.sha256(git('show', SOURCE_REVISION + ':' + name)).hexdigest()
              for name in source_files}
    source_science = content_hash(dict(schema_version=science['schema_version'], files=before))
    known = {row[name] for row in prior['document']['pairs']
             for name in ('source_scientific_code_sha256', 'target_scientific_code_sha256')}
    if source_science not in known:
        raise ValueError('T1 paused source tree differs from its accepted compatibility identity')
    compute_pipeline = getattr(args, 'compute_pipeline', False)
    unchanged_core = tuple(name for name in CORE_FILES if not compute_pipeline or name not in (
        'scripts/run_open5m_real_data_calibration.py', 'scripts/run_open5m_selected_date_calibration.py',
        '因子/algobench/src/algobench/formal_real_data_calibration.py'))
    for name in unchanged_core:
        if science['files'].get(name) != before.get(name):
            raise ValueError('T1 collection, pairing or exact reduction core changed: ' + name)
    if compute_pipeline:
        for name, digest in science['files'].items():
            reviewed = INACTIVE_PRODUCTION_REVISIONS.get(name, COMPUTE_REVIEW_REVISION)
            if hashlib.sha256(git('show', reviewed + ':' + name)).hexdigest() != digest:
                raise ValueError('T1 compute tree differs from the reviewed execution: ' + name)
    guard_path, guard = resolve_guard_report(args.validation_state / 'guard.path')
    if (guard.get('exit_code') != 0 or guard.get('sentinel_exit_code') != 0
            or guard.get('killed_by_guard') is not False or guard.get('guard_error') is not None):
        raise ValueError('T1 compatibility validation guard did not succeed')
    validated_science = science['content_sha256']
    if compute_pipeline:
        validated_files = {name: hashlib.sha256(git('show', guard['git_revision'] + ':' + name)).hexdigest()
                           for name in science['files']}
        changed = {name for name in science['files'] if validated_files[name] != science['files'][name]}
        if not changed.issubset(INACTIVE_PRODUCTION_REVISIONS):
            raise ValueError('T1 validation and execution differ outside inactive production sharding')
        from algobench.formal_pair_shard_execution import current_pair_shard_execution
        if current_pair_shard_execution().enabled:
            raise ValueError('T1 compatibility requires production sharding to remain inactive')
        validated_science = content_hash(dict(schema_version=science['schema_version'], files=validated_files))
    evidence = []
    for day in ('2024-10-08', '2024-10-30', '2026-03-19'):
        root = args.output_root.parent / (('z2-compute-subset-' if compute_pipeline else 'z2-speed-subset-') + day + '-r01')
        audit = daily.read_artifact_json(root / 'subset-check.json')
        receipt = daily.read_artifact_json(root / 'daily_supports' / ('date=' + day) / 'receipt.json')
        if (audit.get('status') != 'passed' or audit.get('daily_anchor_equal') is not True
                or audit.get('date') != day or audit.get('revision') != guard['git_revision']
                or audit.get('stock_days') != len(audit.get('stocks', [])) or not audit.get('stocks')
                or receipt['calibration_lineage']['scientific_code_sha256'] != validated_science
                or receipt['config_hash'] != daily.calibration_config_identity(CONFIG)):
            raise ValueError('T1 empirical compatibility evidence differs: ' + day)
        evidence.append(dict(date=day, path=str(root / 'subset-check.json'),
            sha256=daily._sha256_file(root / 'subset-check.json'), stock_days=audit['stock_days'],
            reference_audit_sha256=audit['reference_audit_sha256']))
    manifest_path = args.output_root / 'daily_supports/manifest.json'
    manifest = daily.read_artifact_json(manifest_path)
    dates = selected.read_selected_dates(ROOT / '因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt',
        expected_sha256=FULL_DATES_SHA256, expected_count=601)
    rows = manifest['files']
    if (manifest['selected_dates_sha256'] != FULL_DATES_SHA256 or not rows
            or [row['date'] for row in rows] != list(dates[:len(rows)])):
        raise ValueError('T1 accepted manifest is not the authorized date prefix')
    def read_receipt(row):
        path = args.output_root / 'daily_supports' / ('date=' + row['date']) / 'receipt.json'
        if daily._sha256_file(path) != row['receipt_sha256']:
            raise ValueError('T1 accepted receipt SHA differs')
        receipt = daily.read_artifact_json(path)
        if receipt['pack_sha256'] != row['sha256'] or receipt['date'] != row['date']:
            raise ValueError('T1 accepted pack binding differs')
        return receipt
    with ThreadPoolExecutor(max_workers=8) as readers:
        receipts = list(readers.map(read_receipt, rows))
    cfg, _ = selected._load_context(CONFIG, dates)
    identity, _ = selected._expected_day_identity(cfg=cfg, config_path=CONFIG, day=dates[0], revision=revision)
    daily.bind_calibration_dependencies(identity, args.kernel_bundle, None)
    logical = dict(source_revision=SOURCE_REVISION, target_revision=revision,
        source_scientific_code_sha256=source_science, target_scientific_code_sha256=science['content_sha256'],
        unchanged_numerical_core=list(unchanged_core),
        reviewed_compute_revision=COMPUTE_REVIEW_REVISION if compute_pipeline else None,
        inactive_production_revisions=INACTIVE_PRODUCTION_REVISIONS if compute_pipeline else None,
        changed_files={name: dict(source=before.get(name), target=science['files'].get(name))
            for name in sorted(set(before) | set(science['files']))
            if before.get(name) != science['files'].get(name)},
        diff_sha256=hashlib.sha256(git('diff', SOURCE_REVISION, revision)).hexdigest(),
        review=('T1仅省去p03消费的冲击表；两日共用CPU预算，按原逐股回放与精确归约计算；子进程本地暂存，父进程有序完整回读后签收。生产配对分片默认停用；三认证日逐股支持、权重、计数和日锚点均须一致。'
            if compute_pipeline else '账户双路分页保持单股行序；单日调度路径保持任务和归约顺序；生产审计、v3运行包及跨日入口不改变T1两组支持。'),
        prior_declaration=dict(path=str(args.prior_declaration), sha256=args.expected_prior_sha256))
    empirical = dict(status='passed', target_scientific_code_sha256=science['content_sha256'],
        validated_scientific_code_sha256=validated_science,
        validation_guard=str(guard_path), validation_guard_sha256=daily._sha256_file(guard_path),
        dates=evidence, stock_days=sum(row['stock_days'] for row in evidence),
        accepted_dates=len(rows), accepted_manifest_sha256=daily._sha256_file(manifest_path),
        resume_validation='原续跑入口仍须完整回读全部已签收日包和输入；本声明不跳过日级验收')
    args.state_root.mkdir(parents=True, exist_ok=False)
    proofs = {}
    for kind, document in [('logical', logical), ('empirical', empirical)]:
        path = args.state_root / (kind + '-proof.json')
        durable_json(path, document)
        proofs[kind] = dict(path=str(path), sha256=daily._sha256_file(path))
    pairs = compatibility_pairs(receipts, known_sources=known, target=science['content_sha256'],
        contract=identity['calculation_contract_hash'], config_hash=identity['config_hash'], proofs=proofs)
    path = args.state_root / 'compatibility.json'
    durable_json(path, dict(schema_version='open5m-calibration-compatibility-v1', pairs=pairs))
    digest = daily._sha256_file(path)
    load_compatibility_declaration(path, digest)
    result = dict(path=str(path), sha256=digest, target_revision=revision,
                  scientific_code_sha256=science['content_sha256'], accepted_dates=len(rows),
                  pair_count=len(pairs), empirical=empirical)
    durable_json(args.state_root / 'result.json', result)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('output-root', 'state-root', 'kernel-bundle', 'validation-state', 'prior-declaration'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--expected-prior-sha256', required=True)
    parser.add_argument('--compute-pipeline', action='store_true')
    raise SystemExit(run(parser.parse_args()))
