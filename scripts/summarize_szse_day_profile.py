"""Summarize a complete SZSE process CPU profile without qualifying a speed run."""
from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path
import pstats
from tempfile import TemporaryDirectory

import _bootstrap
from summarize_sse_day_profile import summarize_directory
from algobench.artifact_io import ObjectPublication
from algobench.formal_factor_run_schedule import ReceiptStore
from algobench.formal_corrected344_manifest import CURRENT_METHOD_SCOPE, load_corrected344_manifest
from algobench.ml.artifacts import atomic_write_json, sha256_file
from compare_production_pair_stock import frame_bit_comparison
from verify_factor_computation_z3 import read_day


def summarize_profiles(root):
    # Reuse the market-independent profile merge, self ranking and classification.
    summary = summarize_directory(root)
    summary['profiled_process_cpu_seconds'] = summary.pop('profiled_thread_cpu_seconds')
    files = sorted(root.glob('*.pstats'))
    merged = pstats.Stats(str(files[0]))
    stock_pids, stock_calls = [], 0
    for index, path in enumerate(files):
        stats = pstats.Stats(str(path))
        if index:
            merged.add(stats)
        calls = sum(value[1] for key, value in stats.stats.items()
                    if key[0].endswith('formal_engine.py') and key[2] == 'run_stock_day')
        if calls:
            stock_pids.append(int(path.name.split('-')[0]))
            stock_calls += calls

    def cumulative(file, name):
        return sum(value[3] for key, value in merged.stats.items()
                   if key[0].endswith(file) and key[2] == name)

    aggregate = cumulative('formal_engine.py', '_aggregate_specification')
    engine = cumulative('formal_engine.py', 'run_stock_day')
    shared = cumulative('formal_engine.py', '_build_artifacts')
    score = (cumulative('formal_engine.py', '_score_specifications')
             + cumulative('formal_engine.py', '_prepare_scorers') - aggregate)
    reduce = aggregate + cumulative('formal_engine.py', '_reduce_outputs')
    stages = dict(shared_artifact_build=shared, scoring=score, aggregation=reduce,
        stock_engine_other=engine-shared-score-reduce,
        depth_source=cumulative('formal_depth_source.py', '__call__'),
        cancellation_source=cumulative('formal_cancel_source.py', '__call__'),
        persisted_order_audit=cumulative('formal_raw_bank_diagnostics.py', '_verify_order_audit_component'))
    stages['other_process_startup_input_publication_and_acceptance'] = (
        summary['profiled_process_cpu_seconds'] - sum(stages.values()))
    summary['stage_cpu_seconds'] = stages
    pair_roots = dict(
        pair_enumeration_scoring_and_reducers=cumulative('formal_engine.py', 'build_pairs'),
        f40_candidates_scoring_matching=cumulative('formal_scorers.py', '_compute_f40_path_score'),
        response_template_factor_bank=cumulative('formal_response_templates.py', 'score_response_factor_bank'))
    summary.update(pair_flow_roots_cpu_seconds=pair_roots,
        pair_flow_cpu_seconds=sum(pair_roots.values()),
        pair_flow_share=sum(pair_roots.values())/summary['profiled_process_cpu_seconds'],
        stock_worker_pids=sorted(stock_pids), stock_calls=stock_calls,
        profile_files=[dict(path=str(path), bytes=path.stat().st_size, sha256=sha256_file(path)) for path in files])
    summary['nested_diagnostic_cpu_seconds'] = dict(
        event_prestate=cumulative('event_prestate_accel.py', 'build_event_prestate_accelerated'),
        lifecycle=cumulative('formal_lifecycle.py', 'build_formal_lifecycle'),
        market_impacts=cumulative('formal_impacts.py', 'build_market_impacts'),
        exactness=cumulative('formal_engine.py', '_capture_exactness'),
        per_specification_alignment_and_reduce=aggregate)
    modules = ('formal_scorers.py', 'formal_proxy_bank.py', 'formal_aggregation.py',
               'formal_contexts.py', 'formal_chains.py', 'algorithm_purpose_factors.py')
    summary['top50_scoring_and_aggregation_cumulative'] = sorted((
        dict(file=key[0], line=key[1], function=key[2], calls=value[1],
             self_cpu_seconds=value[2], cumulative_cpu_seconds=value[3])
        for key, value in merged.stats.items() if key[0].endswith(modules)),
        key=lambda row:-row['cumulative_cpu_seconds'])[:50]
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile-root', type=Path, required=True)
    parser.add_argument('--run-root', type=Path, required=True)
    parser.add_argument('--guard-manifest', type=Path, required=True)
    parser.add_argument('--z3-reference', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    publication = ObjectPublication('/home/wangly/hdd-store', 'sirui-wangly/wangly')
    identity = publication.read_json(args.run_root/'run_identity.json')
    header = publication.read_json(args.run_root/'benchmark_startup.json')
    business = publication.read_json(args.run_root/'BENCHMARK_BUSINESS_RESULT.json')
    guard = publication.read_json(args.guard_manifest)
    if (header['role'] != 'diagnostic' or not header['profile_instrumented']
            or business['status'] != 'accepted' or guard['exit_code'] != 0
            or guard['git_revision'] != identity['revision']):
        raise ValueError('complete diagnostic profile evidence differs')
    with TemporaryDirectory(prefix='profile-summary-', dir=args.profile_root.parent) as temporary:
        hot = Path(temporary)
        store = ReceiptStore(args.run_root, hot, identity, load_corrected344_manifest(CURRENT_METHOD_SCOPE), publisher=publication)
        day = header['dates'][0]
        receipt = store.load(day, 'old')
        runner = publication.read_json(args.run_root/'old256/runs'/day/receipt['attempt']/'result.json')
        reference = runner['factor_manifests'][0]['manifest_reference']
        local = hot/'manifest'
        publication.stage_verified(reference['path'], local, expected_sha256=reference['sha256'], maximum_bytes=512*1024**2)
        data = local.read_bytes()
        manifest = json.loads(gzip.decompress(data) if reference.get('compression') == 'gzip' else data)
        summary = summarize_profiles(args.profile_root)
        if summary['stock_calls'] != len(manifest['available_codes']):
            raise ValueError('profile stock call coverage differs from complete scientific manifest')
        panels = [read_day(root, hot/name, CURRENT_METHOD_SCOPE, publication)[0]
                  for root, name in ((args.run_root, 'profile'), (args.z3_reference, 'reference'))]
        panel_comparison = frame_bit_comparison(*(frame.sort_values(['date', 'code']).reset_index(drop=True) for frame in panels))
        if not panel_comparison['passed']:
            raise ValueError('profiled complete day differs from Z3-D')
    result = dict(schema_version='szse-complete-day-function-profile-v1', revision=identity['revision'],
        date=day, guard=dict(path=str(args.guard_manifest), sha256=publication.readback_sha256(args.guard_manifest)),
        resources=identity['resource_configs'], timer='cProfile time.process_time; independent process histories',
        attribution='Shared process CPU timer across Python threads; native work resolved at its Python call boundary',
        intended_use='Function cost ranking, excluded from speed gate', all_stock_calls_profiled=True,
        expected_stock_calls=len(manifest['available_codes']), total_stocks=len(manifest['expected_codes']),
        guard_cpu_seconds=guard['resource_usage']['cpu_usage_seconds'],
        business_wall_seconds=business['continuous_day_wall_seconds'], panel_bit_comparison=panel_comparison,
        stock_phase_wall_sums={key:value['sum'] for key,value in manifest['stock_day_phase_timing_seconds'].items()},
        **summary)
    result['unattributed_guard_cpu_seconds'] = result['guard_cpu_seconds']-result['profiled_process_cpu_seconds']
    atomic_write_json(args.output, result)
    print(json.dumps({key:result[key] for key in ('revision','date','business_wall_seconds','guard_cpu_seconds',
        'profiled_process_cpu_seconds','unattributed_guard_cpu_seconds','stage_cpu_seconds','category_cpu_seconds',
        'pair_flow_cpu_seconds','pair_flow_share','stock_worker_pids','stock_calls')}))


if __name__ == '__main__':
    main()
