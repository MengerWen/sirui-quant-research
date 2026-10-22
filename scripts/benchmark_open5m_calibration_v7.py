"""Admit v7 structural collection and each F40 dependency stage on complete days."""
from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import asdict
import gc
import hashlib
import json
from pathlib import Path
import subprocess
import time

import _bootstrap  # noqa: F401
import run_open5m_real_data_calibration as daily
import run_open5m_selected_date_calibration as selected
from algobench.ml.artifacts import atomic_write_json
from algobench.formal_calibration_lineage import scientific_code_identity
from algobench.formal_f40_stages import file_sha256
from run_guarded import _read_cgroup_resource_snapshot, _resource_usage_delta

DATES = ('2025-04-02', '2024-12-30')


def structural_profiles(action_mode):
    if action_mode == 'batch':
        return (('4-batch', 4, False), ('8-batch', 8, False), ('16-batch', 16, False))
    if action_mode == 'whole':
        return (('4-batch', 4, False), ('4-whole', 4, True), ('8-whole', 8, True), ('16-whole', 16, True))
    raise ValueError('unknown structural action mode')


def reference_manifest(args):
    path = getattr(args, 'reference_manifest', None)
    if path is None:
        return None
    digest = file_sha256(path)
    if digest != args.expected_reference_manifest_sha256:
        raise ValueError('structural reference manifest SHA-256 differs')
    document = json.loads(path.read_text())
    if document.get('schema_version') != 'structural-v7-complete-reference-manifest-v1' or not set(document['dates']).issubset(DATES):
        raise ValueError('structural reference manifest inventory differs')
    return dict(document=document, sha256=digest, path=str(path))


def completed_reference(reference, *, day, identity, scientific_code_sha256, kernel_sha256):
    from compare_open5m_structural_observations import observation_identity
    if (reference['document'].get('scientific_code_sha256') != scientific_code_sha256
            or reference['document'].get('kernel_sha256') != kernel_sha256):
        raise ValueError('structural reference declaration dependencies differ')
    row = reference['document']['dates'].get(day)
    if row is None:
        raise ValueError('requested date has no complete reference proof')
    result_path = Path(row['admission_result'])
    if file_sha256(result_path) != row['result_sha256']:
        raise ValueError('structural reference result SHA-256 differs')
    result = json.loads(result_path.read_text())
    if (result.get('scientific_code_sha256') != scientific_code_sha256
            or result.get('kernel_sha256') != kernel_sha256
            or result.get('revision') != identity['business_revision']):
        raise ValueError('structural reference scientific dependencies differ')
    root = Path(row['day_root'])
    receipt_path = root/'receipt.json'
    if file_sha256(receipt_path) != row['receipt_sha256']:
        raise ValueError('structural reference receipt SHA-256 differs')
    if json.loads(receipt_path.read_text()).get('pack_sha256') != row['pack_sha256']:
        raise ValueError('structural reference declared pack SHA-256 differs')
    if daily.load_reusable_day_pack(root/'day_pack.arrow', receipt_path,
            expected_identity=identity, materialize=False) is None:
        raise ValueError('structural reference day pack is incomplete')
    observed = observation_identity(root)
    if observed['date'] != day:
        raise ValueError('structural reference observation date differs')
    profile = result['measurements'][day]['profiles']['4-batch']
    settings = profile['execution_settings']
    if settings['bbo_whole_day_actions'] or settings['compute_workers'] != 4 or settings['streaming_compute_workers_after_extraction'] != 4:
        raise ValueError('structural reference must be a complete four-worker batch profile')
    return root, {**deepcopy(profile), 'reused': True, 'reference_manifest_sha256': reference['sha256'],
        'reference_result_sha256': row['result_sha256'], 'reference_day_root': str(root)}


def scope_path():
    rows = Path('/proc/self/cgroup').read_text().splitlines()
    relative = next(row.split(':', 2)[2] for row in rows if row.startswith('0::'))
    scope = Path('/sys/fs/cgroup') / relative.lstrip('/')
    if not scope.name.startswith('guard-'):
        raise ValueError('resource admission requires the authorized guard scope')
    return scope


def timed(scope, action):
    before = _read_cgroup_resource_snapshot(scope)
    result = action()
    after = _read_cgroup_resource_snapshot(scope)
    usage = _resource_usage_delta(before, after)
    usage.update(start_monotonic=before['monotonic'], end_monotonic=after['monotonic'],
        wall_boundary='complete operation including pool shutdown, merge, publication and reread',
        memory_peak_boundary='guard scope high-water mark through this operation')
    return result, usage


def pinned_revision(expected):
    actual = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if actual != expected:
        raise ValueError('calibration admission checkout differs from pinned revision')


def structural_admission(args):
    pinned_revision(args.expected_revision)
    from algobench.config import load_config
    from algobench.paths import ensure_reuse_paths
    from algobench.formal_reference import load_formal_universe
    from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE
    from snapshot.replay.inputs import iter_channel_closed_inputs
    from compare_open5m_structural_observations import compare
    cfg = load_config(args.config)
    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    raw = daily._load_raw_config(args.config)
    scope = scope_path()
    args.output_root.mkdir(parents=True, exist_ok=False)
    args.hot_root.mkdir(parents=True, exist_ok=False)
    dates = selected.read_selected_dates(args.dates_file, expected_sha256=args.expected_dates_sha256, expected_count=601)
    cfg_context, _ = selected._load_context(args.config, dates)
    profiles = structural_profiles(getattr(args, 'action_mode', 'batch'))
    reference = reference_manifest(args)
    benchmark_dates = tuple(getattr(args, 'benchmark_dates', DATES))
    if not benchmark_dates or len(benchmark_dates) != len(set(benchmark_dates)) or not set(benchmark_dates).issubset(DATES):
        raise ValueError('structural admission requires distinct authorized benchmark dates')
    results = dict(status='running', revision=args.expected_revision,
        scientific_code_sha256=scientific_code_identity()['content_sha256'], dates=list(benchmark_dates),
        kernel_sha256=file_sha256(args.kernel_bundle), raw_data_persisted=False,
        input_memory_limit_bytes=32*1024**3, profiles=[row[0] for row in profiles],
        reference_manifest_sha256=reference['sha256'] if reference else None, measurements={}, comparisons={})
    seed_rows = {}
    for day in DATES:
        if day in benchmark_dates:
            continue
        identity, _ = selected._expected_day_identity(cfg=cfg_context,
            config_path=args.config, day=day, revision=args.expected_revision)
        daily.bind_calibration_dependencies(identity, args.kernel_bundle)
        row = selected._validate_completed_day(output_root=args.formal_seed_root,
            day=day, expected_identity=identity, selected_dates_sha256=args.expected_dates_sha256,
            read_only=True)
        if row is None:
            raise ValueError('unrequested benchmark date requires a verified complete formal seed: '+day)
        seed_rows[day] = row
    results['reused_seed_dates'] = sorted(seed_rows)
    for day in benchmark_dates:
        identity, metadata = selected._expected_day_identity(cfg=cfg_context,
            config_path=args.config, day=day, revision=args.expected_revision)
        daily.bind_calibration_dependencies(identity, args.kernel_bundle)
        prior, prior_profile = (completed_reference(reference, day=day, identity=identity,
            scientific_code_sha256=results['scientific_code_sha256'], kernel_sha256=results['kernel_sha256'])
            if reference else (None, None))
        existing_seed = selected._validate_completed_day(output_root=args.formal_seed_root,
            day=day, expected_identity=identity, selected_dates_sha256=args.expected_dates_sha256,
            read_only=True) if (args.formal_seed_root/'daily_supports'/('date='+day)/'receipt.json').exists() else None
        universe = load_formal_universe(cfg, (day,))
        codes = tuple(sorted(universe.code.astype(str).str.zfill(6).unique()))
        plan = daily.structural_query_plan(day, codes, FORMAL_L2_COLUMNS_BY_TABLE)
        queries, retained = [], []
        def read():
            size = 0
            for item in iter_channel_closed_inputs(plan, arrow_threads=4,
                    telemetry_sink=lambda row: queries.append(asdict(row))):
                size += sum(int(frame.memory_usage(index=True, deep=True).sum())
                    for frame in (item.order, item.trade, item.cancel))
                if size > results['input_memory_limit_bytes']:
                    raise RuntimeError('bounded structural admission input exceeds memory budget')
                retained.append(item)
            return size
        input_bytes, read_usage = timed(scope, read)
        results['measurements'][day] = dict(input_bytes=input_bytes, read_resources=read_usage,
            queries=queries, input_stock_count=len(retained), expected_stock_count=len(codes), profiles={})
        for label, workers, whole_day in profiles:
            if label == '4-batch' and prior_profile is not None:
                results['measurements'][day]['profiles'][label] = prior_profile
                atomic_write_json(args.output_root/'result.json', results)
                continue
            root = (args.formal_seed_root / '.day_runs' / ('date='+day) if workers == 16 and existing_seed is None
                else args.output_root / label / ('date='+day))
            scratch = args.hot_root / label / ('date='+day)
            config = deepcopy(raw)
            config['structural_calibration']['bbo_whole_day_actions'] = whole_day
            resource = config['structural_calibration']['resource']
            resource.update(compute_workers=min(workers, 12), compute_workers_after_extraction=workers,
                compute_queue_depth=32)
            daily.collection_scheduler_settings(resource)
            def in_memory_loader(*unused_args, **unused_kwargs):
                yield from retained
            namespace = argparse.Namespace(config=args.config, date=day, output_root=root,
                daily_output_root=None, scratch_root=scratch, expected_revision=args.expected_revision,
                kernel_bundle=args.kernel_bundle, reuse_depth_root=None, progress_path=root/'progress.json')
            _, usage = timed(scope, lambda: daily._run(namespace, config, time.perf_counter(),
                streaming_loader=in_memory_loader))
            summary = json.loads((root/'run_summary.json').read_text())
            pack_root = root/'daily_supports'/('date='+day)
            facts = json.loads((pack_root/'f40_sources.json').read_text())
            result = dict(resources=usage, rows=summary['rows'],
                business_seconds=summary['business_command_wall_seconds'],
                support_pack_bytes=(pack_root/'day_pack.arrow').stat().st_size,
                f40_fact_bytes=facts['archive']['bytes'],
                throughput_events_per_second=summary['rows']['events']/usage['wall_seconds'])
            result['execution_settings'] = summary['execution_settings']
            results['measurements'][day]['profiles'][label] = result
            if prior is None:
                prior = pack_root
            else:
                results['comparisons'].setdefault(day, {})[label] = compare(prior, pack_root)
            atomic_write_json(args.output_root/'result.json', results)
            if workers == 16:
                if existing_seed is not None:
                    results.setdefault('seed_comparisons', {})[day] = compare(
                        args.formal_seed_root/'daily_supports'/('date='+day), pack_root)
                    seed_rows[day] = existing_seed
                    results['reused_seed_dates'] = sorted(set((*results['reused_seed_dates'], day)))
                else:
                    seed_rows[day] = selected._publish_child_day(output_root=args.formal_seed_root,
                        scratch_root=args.hot_root/label, child_root=root, scratch_day=scratch,
                        day=day, expected_identity=identity, expected_metadata=metadata,
                        selected_dates_sha256=args.expected_dates_sha256, daily_output_root=root)
        retained.clear()
        gc.collect()
    selected._write_manifest(output_root=args.formal_seed_root, dates=dates,
        selected_dates_sha256=args.expected_dates_sha256, rows_by_date=seed_rows)
    results.update(status='complete', passed=True, seeded_dates=sorted(seed_rows),
        formal_seed_root=str(args.formal_seed_root), admission_scope='complete requested benchmark dates; exact supports, coverage and all F40 facts; SHA-pinned complete references when specified')
    atomic_write_json(args.output_root/'result.json', results)
    return results


def admit_f40_stage(*, output_root, sources, stage, parameters, theta_length, progress_path):
    from benchmark_open5m_f40_resource_pipeline import compare_stage
    from calibrate_open5m_f40_stages import _matching_pool, _day_stage, stage_parameters
    scope = scope_path()
    identity = dict(stage=stage, parameters=stage_parameters(stage, parameters),
        theta40_L=theta_length, scientific_code_sha256=scientific_code_identity()['content_sha256'],
        source_manifest_sha256_by_date={day: file_sha256(path) for day, (path, _) in sources.items()})
    result_path = output_root/'result.json'
    if result_path.exists():
        prior = json.loads(result_path.read_text())
        if prior.get('passed') is not True or any(prior.get(key) != value for key, value in identity.items()):
            raise ValueError('F40 admission proof is incomplete or has different dependencies')
        for relative, digest in prior['file_sha256s'].items():
            if file_sha256(output_root/relative) != digest:
                raise ValueError('F40 admission evidence SHA-256 differs')
        return prior
    output_root.mkdir(parents=True, exist_ok=False)
    results = dict(**identity, profiles={}, comparisons={}, file_sha256s={}, passed=False)
    baseline = {}
    for workers in (1, 4, 8, 16):
        root = output_root/f'workers-{workers}'
        def run():
            values = {}
            with _matching_pool(workers, 1) as pool:
                for day, (path, source) in sources.items():
                    supports, receipt = _day_stage(root=root, day=day, source_path=path, source=source,
                        stage=stage, parameters=parameters, theta_length=theta_length,
                        pool=pool, progress_path=progress_path)
                    audit = root/'f40_stages'/stage/('date='+day)/'stock_audit.jsonl'
                    value = supports, audit, receipt
                    if workers == 1:
                        baseline[day] = value
                    else:
                        results['comparisons'].setdefault(str(workers), {})[day] = compare_stage(baseline[day], value)
                    values[day] = dict(counts=receipt['counts'], eligible=receipt['eligible'])
                    for name in ('receipt.json', 'supports.npz', 'stock_audit.jsonl'):
                        path = audit.parent/name
                        results['file_sha256s'][path.relative_to(output_root).as_posix()] = file_sha256(path)
            return values
        values, usage = timed(scope, run)
        results['profiles'][str(workers)] = dict(resources=usage, dates=values)
        atomic_write_json(output_root/'result.json', results)
    results.update(passed=True, status='complete', exact_reference_workers=1)
    atomic_write_json(output_root/'result.json', results)
    return results


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('config', 'kernel-bundle', 'dates-file', 'output-root', 'hot-root', 'formal-seed-root'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--expected-dates-sha256', required=True)
    parser.add_argument('--action-mode', choices=('batch', 'whole'), default='batch')
    parser.add_argument('--reference-manifest', type=Path)
    parser.add_argument('--expected-reference-manifest-sha256')
    parser.add_argument('--benchmark-dates', nargs='+', choices=DATES, default=DATES,
        help='Run only the named complete benchmark dates when other dates already have exact proofs')
    args = parser.parse_args(argv)
    if len(args.benchmark_dates) != len(set(args.benchmark_dates)):
        parser.error('benchmark dates must be distinct')
    if bool(args.reference_manifest) != bool(args.expected_reference_manifest_sha256):
        parser.error('reference manifest and expected SHA-256 are required together')
    return args


def main():
    structural_admission(parse_args())
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
