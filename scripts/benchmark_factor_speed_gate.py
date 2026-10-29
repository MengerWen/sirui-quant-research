"""Run one bounded production configuration for the 601-day wall-clock gate."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, nullcontext
from copy import deepcopy
from dataclasses import asdict
from functools import partial
import json
import os
from pathlib import Path
import re
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
for name in ('scripts', '因子/algobench/src', 'lv2_snapshot_workspace/src'):
    sys.path.insert(0, str(ROOT / name))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.formal_model328_manifest import content_hash
from algobench.formal_raw_bank_startup import file_identity, object_publication_settings
from run_factor_computation_z3 import CONTROL, OUTPUT, HOT, checkpoint, configure_environment


def shared_depth_execution(store, day):
    receipt = store.load(day, 'depth')
    path = next(row['path'] for row in receipt['artifacts'] if Path(row['path']).name == 'telemetry.json')
    rows = store.publisher.read_json(path)['stock_metrics']
    reused = sum(bool(row.get('shared_replay_reused')) for row in rows)
    replays = sum(row.get('native_book_replays') or 0 for row in rows)
    if replays and not reused:
        raise ValueError('enabled shared depth replay did not execute in the production scheduler')
    return dict(stocks=len(rows), reused=reused, native_book_replays=replays,
        replay_plan_builds=sum(row.get('replay_plan_builds') or 0 for row in rows),
        maximum_array_bytes=max((row.get('shared_replay_array_bytes') or 0 for row in rows), default=0))


def reference_business_code(a, baseline_path):
    if baseline_path is None:
        return None
    from algobench.artifact_io import ObjectPublication
    baseline = load_definition(baseline_path)
    publication = ObjectPublication(a.object_publication_mount, a.object_publication_prefix)
    identity = publication.read_json(Path(baseline['output_root'])/'run_identity.json')
    measured = publication.read_json(Path(baseline['output_root'])/'speed_result.json')
    if (identity['canonical_dates'] != a.dates
            or measured.get('status') != 'accepted' or measured.get('identity') != identity
            or [r['date'] for r in measured['completed']] != a.dates
            or baseline['complete_process_sample']['path'] != str(a.complete_process_sample)
            or baseline['expected_sample_sha256'] != a.expected_sample_sha256):
        raise ValueError('candidate reference differs from the accepted baseline selection')
    return identity['business_code']


def prepare(a):
    from benchmark_corrected344_factors import verify_preflight_files
    from run_corrected344_factor_production import current_inputs, current_selection, revision
    from algobench.config import load_config
    from algobench.formal_reference import load_formal_universe
    from algobench.formal_quote_tick_cache import load_cached_quote_tick_validations
    from algobench.formal_model328_sources import resource_settings
    revision(a.expected_revision)
    if not re.fullmatch(r'[a-z0-9-]+', a.attempt):
        raise ValueError('invalid speed attempt')
    seed = json.loads(a.seed_preflight.read_text())
    verify_preflight_files(seed)
    runtime, manifest, binding = current_inputs(seed)
    selection_args = argparse.Namespace(**vars(a))
    selection_args.resource_config = Path(seed['resource_config']['path'])
    current_selection(selection_args, seed,
        expected_business_code=reference_business_code(a, a.baseline_definition))
    queue = speed_execution_dates(a.dates, getattr(a, 'warmup_dates', ()), runtime['kernel_calibration']['dates'])
    if getattr(a, 'warmup_dates', ()) and a.baseline_definition is None:
        raise ValueError('warmup dates require the accepted representative-date baseline')
    resources = json.loads(a.resource_config.read_text())
    resource_settings(resources)
    cfg = load_config(seed['config']['path'])
    universe = load_formal_universe(cfg, queue)
    quotes = load_cached_quote_tick_validations(universe, queue,
        root=seed['quote_tick_validation_root'], window_token='win_0930_0935')
    preflight = deepcopy(seed)
    preflight.update(revision=a.expected_revision, resource_config=file_identity(a.resource_config),
        stock_keys_sha256={day: content_hash(sorted(universe.loc[universe.date.astype(str).eq(day), 'code'].astype(str))) for day in queue})
    preflight.pop('content_sha256')
    preflight['content_sha256'] = content_hash(preflight)
    path = CONTROL / (a.attempt + '-inputs.json')
    atomic_write_json(path, preflight)
    definition = dict(schema_version='factor-speed-bounded-run-v1', revision=a.expected_revision,
        dates=queue, overlap_days=a.overlap_days, attempt=a.attempt,
        input_preflight=file_identity(path), resource_config=file_identity(a.resource_config),
        complete_process_sample=file_identity(a.complete_process_sample),
        expected_sample_sha256=a.expected_sample_sha256, seed_preflight=file_identity(a.seed_preflight),
        quote_hashes={day: row['validation_hash'] for day, row in quotes.items()},
        output_root=str(OUTPUT / a.attempt), hot_root=str(HOT / a.attempt),
        object_publication_prefix=a.object_publication_prefix, object_publication_mount=str(a.object_publication_mount),
        storage=checkpoint())
    if a.baseline_definition is not None:
        definition['baseline_definition'] = file_identity(a.baseline_definition)
    if getattr(a, 'warmup_dates', ()):
        definition.update(comparison_dates=list(a.dates), warmup_dates=list(a.warmup_dates))
    definition['content_sha256'] = content_hash(definition)
    atomic_write_json(CONTROL / (a.attempt + '-definition.json'), definition)
    print(json.dumps(dict(definition=str(CONTROL / (a.attempt + '-definition.json')), dates=queue)))


def validate_speed_dates(dates, calendar):
    if (not 2 <= len(dates) <= 5 or len(set(dates)) != len(dates)
            or dates != sorted(dates) or '2026-03-19' not in dates or '2024-12-30' in dates
            or not set(dates) <= set(calendar)):
        raise ValueError('speed gate requires a bounded stratified queue including Z3-D and excluding the extreme day')


def speed_execution_dates(representatives, warmup, calendar):
    validate_speed_dates(representatives, calendar)
    if not warmup:
        return list(representatives)
    if (len(representatives) != 3 or len(warmup) != 3 or len(set(warmup)) != 3
            or set(warmup) & set(representatives) or not set(warmup) <= set(calendar)
            or '2024-12-30' in warmup):
        raise ValueError('warmup requires three distinct additional non-extreme calendar dates')
    return sorted([*representatives, *warmup])


def comparison_dates(definition):
    selected = definition.get('comparison_dates', definition['dates'])
    if not selected or not set(selected) <= set(definition['dates']):
        raise ValueError('comparison dates must belong to the execution queue')
    return selected


def load_definition(path):
    d = json.loads(path.read_text())
    if d['content_sha256'] != content_hash({k:v for k,v in d.items() if k != 'content_sha256'}):
        raise ValueError('speed definition content identity differs')
    for name in ('input_preflight', 'resource_config', 'complete_process_sample', 'seed_preflight'):
        if file_identity(Path(d[name]['path'])) != d[name]:
            raise ValueError('speed definition file changed: ' + name)
    if d.get('baseline_definition') and file_identity(Path(d['baseline_definition']['path'])) != d['baseline_definition']:
        raise ValueError('speed baseline definition changed')
    return d


def run(a):
    import ctypes
    if os.name != 'posix' or ctypes.CDLL(None).prctl(41, 1, 0, 0, 0) != 0:
        raise ValueError('speed gate requires Linux THP-disabled processes')
    from algobench.formal_factor_performance_contract import business_code_identity
    from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES, business_clock
    from algobench.formal_model328_sources import source_adapters, merge_day
    from algobench.formal_factor_day_pipeline import collect_factor_days
    from algobench.formal_production_audit import ProductionAuditJournal
    from benchmark_corrected344_factors import verify_preflight_files
    from run_corrected344_factor_production import current_inputs, current_selection, revision, counters
    from run_szse_model328_factor_benchmark import complete_current_source
    from release_model328_order_audits import finalize_accepted_day
    d = load_definition(a.definition)
    revision(d['revision'])
    preflight = json.loads(Path(d['input_preflight']['path']).read_text())
    verify_preflight_files(preflight)
    runtime, manifest, binding = current_inputs(preflight)
    selected_args = argparse.Namespace(resource_config=Path(json.loads(Path(d['seed_preflight']['path']).read_text())['resource_config']['path']),
        complete_process_sample=Path(d['complete_process_sample']['path']),
        expected_sample_sha256=d['expected_sample_sha256'],
        object_publication_prefix=d['object_publication_prefix'], object_publication_mount=Path(d['object_publication_mount']))
    selected_args.dates = comparison_dates(d)
    bound_baseline = d.get('baseline_definition')
    if bool(bound_baseline) != bool(a.baseline_definition) or (bound_baseline
            and bound_baseline != file_identity(a.baseline_definition)):
        raise ValueError('candidate must compare against its bound baseline')
    selection = current_selection(selected_args, json.loads(Path(d['seed_preflight']['path']).read_text()),
        expected_business_code=reference_business_code(selected_args, a.baseline_definition))
    resources = json.loads(Path(d['resource_config']['path']).read_text())
    work = argparse.Namespace(input_preflight=Path(d['input_preflight']['path']),
        resource_config=Path(d['resource_config']['path']), output_root=Path(d['output_root']),
        hot_root=Path(d['hot_root']), scratch_root=Path(d['hot_root'])/'scratch',
        feature_manifest=Path(preflight['feature_manifest']['path']), attempt=d['attempt'],
        expected_revision=d['revision'], object_publication_prefix=d['object_publication_prefix'],
        object_publication_mount=Path(d['object_publication_mount']))
    if work.output_root.exists() or work.hot_root.exists():
        raise ValueError('speed gate requires new output and hot roots')
    identity = dict(schema_version='factor-speed-production-identity-v1', revision=d['revision'],
        canonical_dates=d['dates'], priority_dates=[], performance_policy='record_only',
        model_columns=[r['model_column'] for r in manifest['features']], resource_configs=resources,
        stock_keys_sha256=preflight['stock_keys_sha256'], scientific_identity=dict(
            runtime_content_sha256=preflight['runtime_content_sha256'], feature_manifest_sha256=manifest['content_sha256'],
            replay_parameter_binding=binding), business_code=business_code_identity(ROOT, resources),
        selected_trial=selection['complete_process_sample'], overlap_days=d['overlap_days'],
        input_preflight_content_sha256=preflight['content_sha256'])
    if d.get('warmup_dates'):
        identity.update(comparison_dates=comparison_dates(d), warmup_dates=d['warmup_dates'])
    store = ReceiptStore(work.output_root, work.hot_root, identity, manifest, publisher=object_publication_settings(work))
    store.root.mkdir(parents=True, exist_ok=False)
    store.write_json('run_identity.json', identity)
    journal = ProductionAuditJournal(store)
    completed, samples, active, finalizations = [], [], set(), {}
    lock, stop = threading.RLock(), threading.Event()
    def admit(day):
        checkpoint()
        with lock:
            active.add(day)
    def sample():
        while not stop.wait(.5):
            with lock:
                samples.append(dict(clock=business_clock(), cpu_seconds=counters()['cpu_seconds'], active_dates=sorted(active)))
    def source(store_, adapters, day, name, attempt):
        if name == SOURCES[0] and day in comparison_dates(d):
            # Full persisted tables remain available for independent bit comparison.
            (store_.root / 'old256/runs' / day / attempt).mkdir(parents=True, exist_ok=True)
            store_.write_json(Path('old256/runs')/day/attempt/'KEEP_ORDER_AUDITS.json',
                dict(purpose='bounded_speed_gate_bit_comparison', review_date='2026-11-09'))
        return complete_current_source(store_, adapters, day, name, attempt)
    monitor = threading.Thread(target=sample, daemon=True)
    started, before = business_clock(), counters()
    monitor.start()
    shared = (d['overlap_days'] > 1 or resources.get('shared_compute_budget', False)
        or resources.get('production_pair_sharding', {}).get('enabled', False))
    if a.baseline_definition:
        baseline = load_definition(a.baseline_definition)
        if comparison_dates(baseline) != comparison_dates(d) or baseline['output_root'] == d['output_root']:
            raise ValueError('candidate baseline queue or output differs')
        from run_corrected344_factor_production import register_attempts
        attempts = register_attempts(store, CONTROL, work.attempt, fresh=True)
    def finalize(store_, day):
        tick, comparison_seconds = business_clock(), 0.
        depth_execution = shared_depth_execution(store_, day) if resources.get('share_depth_replay', False) else None
        comparison_thread_cpu_seconds = 0.
        if a.baseline_definition and day in comparison_dates(d):
            proof_path = CONTROL / (d['attempt']+'-'+day+'-comparison.json')
            comparison_cpu_started = time.thread_time()
            compare(argparse.Namespace(baseline_definition=a.baseline_definition,
                candidate_definition=a.definition, date=day, output=proof_path))
            comparison_thread_cpu_seconds = time.thread_time()-comparison_cpu_started
            store_.write_json(Path('speed_comparisons')/(day+'.json'), json.loads(proof_path.read_text()))
            comparison_seconds = business_clock()-tick
            from cleanup_precheck_prediction_exports import VersioningObjects
            from release_model328_order_audits import key
            objects = VersioningObjects()
            marker = store_.root/'old256/runs'/day/work.attempt/'KEEP_ORDER_AUDITS.json'
            record = store_.publisher.read_json(marker)
            if record != dict(purpose='bounded_speed_gate_bit_comparison', review_date='2026-11-09'):
                raise ValueError('candidate detail retention marker changed')
            identity_ = objects.head(key(marker))
            objects.delete(identity_)
            if not objects.absent(key(marker)):
                raise ValueError('candidate detail marker remains after conditional deletion')
        released = business_clock()
        finalize_accepted_day(store_, day, shared_worker_runtime=shared)
        finalizations[day] = dict(comparison_seconds=comparison_seconds,
            shared_depth_execution=depth_execution,
            comparison_thread_cpu_seconds=comparison_thread_cpu_seconds,
            release_seconds=business_clock()-released, finalization_seconds=business_clock()-tick)
    try:
        with ExitStack() as stack:
            if shared:
                collection = collect_factor_days(work, identity, manifest, store, d['dates'], admit=admit,
                    counters=counters, complete_source=source, overlap_days=d['overlap_days'])
                stack.callback(collection.close)
                scheduled = ((item.day, item) for item in collection)
            else:
                scheduled = ((day, None) for day in d['dates'])
            for day, item in scheduled:
                if item is None:
                    admit(day)
                    tick = business_clock()
                    adapters = source_adapters(work, identity, manifest)
                    try:
                        for name in SOURCES:
                            source(store, adapters, day, name, work.attempt)
                        receipt = store.accept_completed_day(merge_day(work)(day, work.attempt, store),
                            started=tick, fresh_sources=True, finalize=finalize)
                    finally:
                        store.write_json(Path('production_days')/day/'resource_history.json', work._model_sources.close())
                else:
                    with item.shared_compute.external(4):
                        receipt = store.accept_completed_day(merge_day(item.args)(day, work.attempt, store),
                            started=item.started, fresh_sources=item.fresh_sources,
                            finalize=finalize)
                with item.shared_compute.external(4) if item is not None else nullcontext():
                    journal.record(day)
                    if a.baseline_definition:
                        from cleanup_wangly_s3 import Objects
                        from run_corrected344_factor_production import registered_day_inventory
                        inventory_started = business_clock()
                        inventory = registered_day_inventory(Objects(timeout=20), store, day, attempts)
                        finalizations[day].update(inventory_seconds=business_clock()-inventory_started, inventory=inventory)
                with lock:
                    active.discard(day)
                completed.append(dict(date=day, clock=business_clock(), cpu_seconds=counters()['cpu_seconds'],
                    business_wall_seconds=receipt['business_wall_seconds'], receipt_sha256=store.receipt_hash(day, 'model328')))
                store.write_json('speed_progress.json', dict(completed=completed, storage=checkpoint()))
                print(json.dumps(dict(event='speed_day_accepted', **completed[-1])), flush=True)
    finally:
        stop.set()
        monitor.join()
    after, wall = counters(), business_clock()-started
    result = dict(schema_version='factor-speed-measurement-v1', status='accepted', identity=identity,
        started=started, wall_seconds=wall, cpu_seconds=after['cpu_seconds']-before['cpu_seconds'],
        effective_cores=(after['cpu_seconds']-before['cpu_seconds'])/wall, completed=completed,
        samples=samples, counters_before=before, counters_after=after, storage=checkpoint(),
        finalizations=finalizations, order_details_retained_for_comparison=not bool(a.baseline_definition),
        comparison_work_included=bool(a.baseline_definition))
    store.write_json('speed_result.json', result)
    atomic_write_json(CONTROL / (d['attempt']+'-result.json'), result)
    print(json.dumps(dict(wall_seconds=wall, cpu_seconds=result['cpu_seconds'], effective_cores=result['effective_cores'])))


def canonical_science(science, *, memory_summary_bucket=None, memory_verification=None):
    result = deepcopy(science)
    for row in result['exactness']:
        if set(row.get('input_table_multisets', {})) != {'order', 'trade', 'cancel'}:
            raise ValueError('speed comparison requires complete row-order-independent raw input identities')
        for key in ('input_tables', 'input_tables_sha256', 'stock_day_sha256'):
            row.pop(key)
    if memory_summary_bucket is not None or memory_verification is not None:
        from algobench.formal_order_audit_storage import accepted_summary_inventory
        from algobench.formal_derived_fragments import ORDER_AUDIT_SUMMARY_KIND
        from compare_formal_window_outputs import _stable_artifact_payload
        if memory_summary_bucket is None or memory_verification is None:
            raise ValueError('memory summary normalization requires its complete dual-path proof')
        accepted_summary_inventory(memory_summary_bucket, memory_verification, mode='both')
        expected = _stable_artifact_payload(memory_summary_bucket)
        matches = [row['stable'] for row in result.get('calibration', {}).get('manifests', ())
                   if row['stable'] == expected]
        if len(matches) != 1:
            raise ValueError('scientific bucket projection differs from its verified summary inventory')
        stable = matches[0]
        summaries = stable['entries'].pop(ORDER_AUDIT_SUMMARY_KIND)
        stable['row_count'] -= sum(row['row_count'] for row in summaries.values())
    return result


def canonical_derived_table(fragments):
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc
    table = pa.concat_tables(fragments)
    if not len(table):
        return table
    codes = pc.dictionary_encode(table['code']).combine_chunks()
    if codes.null_count:
        raise ValueError('derived comparison requires complete stock identities')
    labels, positions = codes.dictionary.to_pylist(), codes.indices.to_numpy()
    bounds = np.r_[0, np.flatnonzero(positions[1:] != positions[:-1]) + 1, len(table)]
    runs = sorted(range(len(bounds)-1), key=lambda i:(labels[int(positions[bounds[i]])], i))
    return pa.concat_tables([table.slice(int(bounds[i]), int(bounds[i+1]-bounds[i])) for i in runs])


def comparable_derived_kinds(buckets, audit_verifications):
    """Allow sample summaries only after binding their completed dual-path proof."""
    from algobench.formal_derived_fragments import ORDER_AUDIT_SUMMARY_KIND
    from algobench.formal_order_audit_storage import accepted_summary_inventory
    kinds = []
    for bucket, verification in zip(buckets, audit_verifications, strict=True):
        names = set(bucket['metadata']['entries'])
        if ORDER_AUDIT_SUMMARY_KIND in names:
            accepted_summary_inventory(bucket, verification, mode='both')
            names.remove(ORDER_AUDIT_SUMMARY_KIND)
        kinds.append(names)
    if kinds[0] != kinds[1]:
        raise ValueError('speed comparison derived kinds differ')
    return sorted(kinds[0])


def compare(a):
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    from tempfile import TemporaryDirectory
    from algobench.artifact_io import ObjectPublication
    from algobench.formal_artifact_commit import resolve_artifact_components
    from algobench.formal_day_buckets import formal_day_bucket_root, DAY_BUCKET_SCHEMA_VERSION
    from algobench.formal_factor_run_schedule import ReceiptStore
    from algobench.formal_corrected344_manifest import load_corrected344_manifest, CURRENT_METHOD_SCOPE
    from algobench.formal_model328_sources import source_panel_frame
    from build_szse_model328_performance_gate import scientific_audits
    from algobench.formal_exactness import frame_exactness_identity
    from compare_production_pair_stock import frame_bit_comparison, table_bit_comparison
    definitions = [load_definition(path) for path in (a.baseline_definition, a.candidate_definition)]
    if comparison_dates(definitions[0]) != comparison_dates(definitions[1]):
        raise ValueError('speed comparison queues differ')
    publication = ObjectPublication('/home/wangly/hdd-store', 'sirui-wangly/wangly')
    stores = []
    for d in definitions:
        identity = publication.read_json(Path(d['output_root'])/'run_identity.json')
        stores.append(ReceiptStore(Path(d['output_root']), Path(d['hot_root']), identity,
            load_corrected344_manifest(CURRENT_METHOD_SCOPE), publisher=publication))
    rows = []
    dates = [a.date] if a.date is not None else comparison_dates(definitions[0])
    if not set(dates) <= set(comparison_dates(definitions[0])):
        raise ValueError('comparison date is outside the accepted speed queue')
    for day in dates:
        panels, science, buckets, audit_verifications = [], [], [], []
        for store in stores:
            receipt = store.load(day, 'model328')
            artifact = next(r for r in receipt['artifacts'] if r['role'] == 'panel')
            panels.append(source_panel_frame(store, artifact).sort_values(['date', 'code'], kind='stable').reset_index(drop=True))
            raw_science = scientific_audits(
                dict(date=day, output_root=str(store.root), object_publication=asdict(publication)),
                audit_frame_identity=frame_exactness_identity)
            old = store.load(day, 'old')
            source_manifest = next(row for row in old['artifacts'] if row['role'] == 'manifest')
            source_record, source_digest = publication.read_json(source_manifest['path'], with_sha256=True)
            if source_digest != source_manifest['sha256']:
                raise ValueError('sample summary acceptance differs from source receipt')
            accepted = source_record['acceptance']
            if len(accepted['order_audits']) != 1:
                raise ValueError('speed comparison requires one completed stock-day audit')
            audit_verifications.append(accepted['order_audits'][0])
            raw = store.root/'old256/runs'/day/old['attempt']
            bucket = formal_day_bucket_root(raw, day, window_token='win_0930_0935')
            manifest, manifest_digest = publication.read_json(bucket/'manifest.json', with_sha256=True)
            if accepted['order_audits'][0]['manifest'] != dict(path=str(bucket/'manifest.json'), file_sha256=manifest_digest):
                raise ValueError('comparison bucket differs from completed scientific readback')
            if 'order_audit_summary' in manifest['metadata']['entries']:
                science.append(canonical_science(raw_science, memory_summary_bucket=manifest,
                    memory_verification=accepted['order_audits'][0]))
            else:
                science.append(canonical_science(raw_science))
            components = resolve_artifact_components(bucket, expected_artifact_schema=DAY_BUCKET_SCHEMA_VERSION,
                object_publication=publication, manifest_snapshot=manifest)
            buckets.append((manifest, components))
        comparisons = dict(panel=frame_bit_comparison(*panels))
        kinds = comparable_derived_kinds([bucket for bucket, _ in buckets], audit_verifications)
        for kind in kinds:
            tables = []
            for manifest, components in buckets:
                fragments = []
                with TemporaryDirectory(prefix='derived-compare-', dir=HOT) as temporary:
                    for name, path in sorted(components.items()):
                        if not name.startswith(kind+'__'):
                            continue
                        local = Path(temporary)/(name+'.parquet')
                        size = next(r['byte_size'] for r in manifest['components'] if r['name'] == name)
                        publication.stage_verified(path, local, expected_sha256=manifest['metadata']['component_file_sha256'][name], maximum_bytes=size)
                        schema = pq.read_schema(local)
                        strings = [f.name for f in schema if pa.types.is_string(f.type) or pa.types.is_large_string(f.type)]
                        fragment = pq.ParquetFile(local, read_dictionary=strings).read(use_threads=False)
                        if any((f.type.value_type if pa.types.is_dictionary(f.type) else f.type) != schema.field(f.name).type
                                for f in fragment.schema):
                            raise ValueError('dictionary read changed a derived logical dtype')
                        fragments.append(fragment)
                # Component placement follows completion order; stock-internal rows are causal and retained.
                tables.append(canonical_derived_table(fragments))
            joined = pa.concat_tables(tables).unify_dictionaries()
            comparisons[kind] = table_bit_comparison(joined.slice(0, len(tables[0])), joined.slice(len(tables[0])))
        row = dict(date=day, outputs=comparisons, scientific_receipts_equal=science[0] == science[1],
            science_sha256=[content_hash(s) for s in science])
        row['passed'] = row['scientific_receipts_equal'] and all(r['passed'] for r in comparisons.values())
        rows.append(row)
    result = dict(schema_version='factor-speed-bit-comparison-v1', passed=all(r['passed'] for r in rows), days=rows,
        definitions=[file_identity(path) for path in (a.baseline_definition, a.candidate_definition)])
    atomic_write_json(a.output, result)
    print(json.dumps(dict(passed=result['passed'], days=len(rows), report=str(a.output))))
    if not result['passed']:
        raise SystemExit(1)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='action', required=True)
    prep = sub.add_parser('prepare')
    for name in ('seed-preflight', 'resource-config', 'complete-process-sample', 'object-publication-mount'):
        prep.add_argument('--'+name, type=Path, required=True)
    for name in ('expected-revision', 'expected-sample-sha256', 'attempt', 'object-publication-prefix'):
        prep.add_argument('--'+name, required=True)
    prep.add_argument('--dates', nargs='+', required=True)
    prep.add_argument('--warmup-dates', nargs='+', default=[])
    prep.add_argument('--overlap-days', type=int, choices=(1, 2, 3), default=1)
    prep.add_argument('--baseline-definition', type=Path)
    business = sub.add_parser('run')
    business.add_argument('--definition', type=Path, required=True)
    business.add_argument('--baseline-definition', type=Path)
    comparison = sub.add_parser('compare')
    for name in ('baseline-definition', 'candidate-definition', 'output'):
        comparison.add_argument('--'+name, type=Path, required=True)
    comparison.add_argument('--date')
    a = p.parse_args()
    configure_environment()
    {'prepare':prepare, 'run':run, 'compare':compare}[a.action](a)


if __name__ == '__main__':
    main()
