"""在固定合成候选上比较现行数组打分与原生多签名组件。"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
for directory in ('因子/algobench/src', 'lv2_snapshot_workspace/src', '因子/algobench/tests'):
    sys.path.insert(0, str(ROOT/directory))

import numpy as np
import pandas as pd
from algobench.formal_pair_native import PairNativeExecution, pair_native_execution, score_many, current_native_library
from algobench.formal_pair_reducers import PairReductionPlan, PairReducerSink
from algobench.formal_pairing import PairCandidateBatchView
from algobench.formal_tolerance import frame_tolerance_comparison
from snapshot.resource_ledger import ResourceLedger
from test_formal_pair_native import columns, signature


def measured(function):
    wall, cpu = time.perf_counter(), time.process_time()
    value = function()
    wall, cpu = time.perf_counter()-wall, time.process_time()-cpu
    return value, dict(wall_seconds=wall, cpu_seconds=cpu, effective_cores=cpu/wall)


def reference_score(data, specs):
    view = PairCandidateBatchView.from_arrays(data, metadata={})
    sink, cache = PairReducerSink(PairReductionPlan(tuple(specs))), {}
    return {spec: {name: arrays.array(name) for name in
            ('time_similarity', 'quantity_similarity', 'price_similarity', 'edge_score')}
        for spec in specs for arrays in [sink._score_view_signature_arrays(view, spec, component_cache=cache)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build-manifest', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--rows', type=int, default=250_000)
    args = parser.parse_args()
    if not 1 <= args.rows <= 1_000_000:
        raise ValueError('component probe requires one to one million synthetic rows')
    if args.output.exists():
        raise FileExistsError(args.output)
    specs = [replace(signature(), p=power, include_price=price, sequence=sequence)
        for power in (1., 2.) for price in (True, False) for sequence in ('seq_both', 'seq_cancel_first')]
    data = columns(args.rows)
    settings = PairNativeExecution(True, args.build_manifest, maximum_workspace_bytes=512*1024**2)
    reference_score(columns(17), specs)
    with pair_native_execution(settings):
        score_many(columns(17), specs)
        identity = current_native_library().identity
    reference, baseline = measured(lambda: reference_score(data, specs))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    ledger = ResourceLedger(str(args.output.parent/'component-ledger'), 16, 4*1024**3)
    stages, first = [], None
    for threads in (1, 4, 8, 16):
        with ledger.acquire(1, 512*1024**2, label='component-parent'):
            with pair_native_execution(replace(settings, threads=threads, ledger=ledger, minimum_parallel_rows=1)):
                actual, timing = measured(lambda: score_many(data, specs))
        comparisons = []
        for spec in specs:
            mask = np.ones(args.rows, bool) if spec.sequence == 'seq_both' else data['sequence_mode'] == spec.sequence[4:]
            comparison = frame_tolerance_comparison(pd.DataFrame(reference[spec]),
                pd.DataFrame({name: value[mask] for name, value in actual[spec].items()}))
            comparisons.append(dict(signature=list(spec.cache_key), passed=comparison['passed'], columns=comparison['columns'],
                discrete_differences=comparison['discrete_differences'], boundary_flips=comparison['boundary_flips']))
        deterministic = first is None or all(np.array_equal(first[spec][name].view(np.uint64), actual[spec][name].view(np.uint64))
            for spec in specs for name in actual[spec])
        if first is None:
            first = actual
        stages.append(dict(threads=threads, measurements=timing, comparisons=comparisons,
            bitwise_equal_to_one_thread=deterministic, rows_per_second=args.rows/timing['wall_seconds']))
        if not deterministic or not all(row['passed'] for row in comparisons):
            raise ValueError('native component comparison failed')
    payload = dict(schema_version='pair-native-synthetic-component-v1', synthetic=True, raw_data_persisted=False,
        rows=args.rows, signatures=len(specs), build_identity=identity, reference=baseline, native=stages,
        ledger=ledger.snapshot(), completed=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    print(json.dumps(dict(completed=True, rows=args.rows, reference=baseline,
        native=[dict(threads=s['threads'], **s['measurements']) for s in stages])))


if __name__ == '__main__':
    main()
