"""用正式共享调度管线执行一天的函数边界 CPU 诊断。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import _bootstrap
from benchmark_corrected344_factors import load_identity
from run_factor_computation_z3 import checkpoint
from run_corrected344_factor_production import counters
from run_szse_model328_factor_benchmark import complete_current_source
from release_model328_order_audits import finalize_accepted_day
from algobench.formal_factor_day_pipeline import collect_factor_days
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_factor_run_schedule import ReceiptStore, business_clock
from algobench.formal_model328_sources import merge_day
from algobench.formal_raw_bank_startup import object_publication_settings, profiling_active


def run(args):
    if not profiling_active():
        raise ValueError('boundary measurement requires an explicit diagnostic process')
    observe_scope_resources()
    manifest, identity = load_identity(args)
    args.feature_manifest = Path(json.loads(args.input_preflight.read_text())['feature_manifest']['path'])
    for path in (args.output_root, args.hot_root):
        if path.exists():
            raise FileExistsError(path)
    store = ReceiptStore(args.output_root, args.hot_root, identity, manifest,
        publisher=object_publication_settings(args))
    store.root.mkdir(parents=True, exist_ok=False)
    store.write_json('run_identity.json', identity)
    store.write_json('benchmark_startup.json', dict(role='diagnostic',
        profile_instrumented=True, identity=identity, dates=[args.date]))
    started, before = business_clock(), counters()
    def admit(day):
        checkpoint()
    collection = collect_factor_days(args, identity, manifest, store, [args.date],
        admit=admit, counters=counters, complete_source=complete_current_source, overlap_days=1)
    try:
        for item in collection:
            with item.shared_compute.external(4):
                store.accept_completed_day(merge_day(item.args)(item.day, args.attempt, store),
                    started=item.started, fresh_sources=item.fresh_sources,
                    finalize=lambda current, day: finalize_accepted_day(current, day, shared_worker_runtime=True))
    finally:
        collection.close()
    result = dict(role='diagnostic', profile_instrumented=True, identity=identity,
        wall_seconds=business_clock()-started, counters_before=before, counters_after=counters())
    store.write_json('boundary_result.json', result)
    print(json.dumps(result), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('input-preflight', 'resource-config', 'output-root', 'scratch-root', 'hot-root', 'object-publication-mount'):
        parser.add_argument('--'+name, type=Path, required=True)
    for name in ('expected-revision', 'date', 'attempt', 'object-publication-prefix'):
        parser.add_argument('--'+name, required=True)
    args = parser.parse_args()
    run(args)


if __name__ == '__main__':
    main()
