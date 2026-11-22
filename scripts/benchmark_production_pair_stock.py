"""用正式股票消费者保存有界配对性能与逐位参考，不生成全日签收。"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def read_matching_stock_input(plan, *, code, expected=None, maximum_attempts=1,
        telemetry_sink=None, attempt_sink=None):
    """在昂贵评分前核对原始行序身份；行情只在内存中保留。"""
    from algobench.formal_exactness import frame_exactness_identity
    from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE
    from snapshot.query_plan import iter_raw_day_by_code
    if (type(maximum_attempts) is not int or not 1 <= maximum_attempts <= 4
            or expected is None and maximum_attempts != 1):
        raise ValueError('stock input matching requires one to four bounded reference reads')
    if expected is not None and set(expected) != set(FORMAL_L2_COLUMNS_BY_TABLE):
        raise ValueError('stock input reference must cover all production tables')
    for index in range(maximum_attempts):
        items = list(iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=telemetry_sink))
        if len(items) != 1 or items[0].code != code:
            raise ValueError('股票原始输入覆盖不符')
        item = items[0]
        identities = ({table:frame_exactness_identity(getattr(item, table))
            for table in FORMAL_L2_COLUMNS_BY_TABLE} if expected is not None else None)
        matched = expected is None or identities == expected
        if attempt_sink is not None:
            attempt_sink(dict(attempt=index+1, matched=matched, input_tables=identities))
        if matched:
            return item
        del item, items
    raise ValueError('股票输入行序身份与参考不符；未启动评分')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('repo', 'runtime', 'output', 'hot'):
        parser.add_argument('--' + name, type=Path, required=True)
    for name in ('expected-revision', 'date', 'code'):
        parser.add_argument('--' + name, required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--parameter-sources', type=Path)
    source.add_argument('--bounded-runtime-sha256')
    parser.add_argument('--stock-scoring-mode', choices=('reference', 'matrix'), default='reference')
    parser.add_argument('--resource-config', type=Path)
    parser.add_argument('--expected-input-reference', type=Path)
    parser.add_argument('--input-match-attempts', type=int, choices=range(1, 5), default=1)
    parser.add_argument('--require-shards', action='store_true')
    parser.add_argument('--pair-batch-workers', type=int, choices=(1, 3), default=1)
    args = parser.parse_args()
    repo = args.repo.resolve()
    revision = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('股票基线检出版本不符')
    for directory in ('因子/algobench/src', 'lv2_snapshot_workspace/src', 'scripts'):
        sys.path.insert(0, str(repo / directory))
    from algobench.config import load_config
    from algobench.formal_panel import FormalPanelConsumer, FORMAL_L2_COLUMNS_BY_TABLE, _dated_query_intervals
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_engine import load_frozen_gate_bundle
    from algobench.formal_corrected344_manifest import DEFAULT_SCOPE, load_corrected344_manifest
    from algobench.formal_runtime_corrected344 import local_parameter_sources
    from algobench.formal_cancel_source import CancellationConsumer
    from algobench.formal_depth_source import DepthConsumer
    from algobench.formal_factor_resources import observe_scope_resources
    from algobench.formal_f40_execution import F40Execution
    from algobench.formal_pair_batch_execution import PairBatchExecution
    from algobench.formal_pair_shard_execution import PairShardExecution
    from snapshot.resource_ledger import ResourceLedger
    from production_pair_burst_evidence import capture_bursts
    from algobench.replay_options import ReplayOptions
    from algobench.artifact_io import ObjectPublication
    from algobench.formal_raw_bank_startup import native_allocation_environment
    from algobench.formal_reference import load_formal_universe
    from snapshot.query_plan import QueryPlan
    from run_sse_adapter_acceptance import scope_sample
    import numpy as np
    import pandas as pd

    resources = observe_scope_resources()
    if os.getuid() != 1005 or resources['cpu_cores'] != 16 or resources['memory_max_bytes'] != 100*1024**3:
        raise ValueError('股票基线需要 wenjie 的 16 核 / 100 GiB guard')
    allocation = native_allocation_environment(require_no_thp=True)
    args.output.mkdir(parents=True, exist_ok=False)
    args.hot.mkdir(parents=True, exist_ok=False)
    from build_open5m_runtime_parameters import read_document
    runtime, runtime_sha = read_document(args.runtime)
    if args.bounded_runtime_sha256:
        from _factor_speed_storage import SZSE_TRIAL
        campaign = Path('/home/wenjie/hdd-store/outputs/sirui') / SZSE_TRIAL
        if (runtime_sha != args.bounded_runtime_sha256 or campaign not in args.runtime.resolve().parents
                or args.date not in runtime['kernel_calibration']['dates']):
            raise ValueError('bounded stock probe requires its own signed interval and date')
        sources = {}
    else:
        campaign = Path('/home/wenjie/hdd-store/outputs/sirui/pair-shards-20261026')
        sources = {value['sha256']: args.parameter_sources / (name + '.json')
                   for name, value in runtime['source_files'].items()}
    publication = ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie')
    cfg = load_config(repo / '因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v8.yaml')
    universe = load_formal_universe(cfg, [args.date])
    if args.code not in set(universe.code.astype(str)):
        raise ValueError('股票不在当日正式股票池')
    specs = load_formal_evaluation_specs(repo / '因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml')
    window = specs.factor_windows['open5m_v1']
    intervals = specs.consumer_required_time_intervals(['intraday_open5m_vwap0944_0945_v1'], build_labels=False)
    plan = QueryPlan.for_research(args.date, [args.code], tables=tuple(FORMAL_L2_COLUMNS_BY_TABLE),
        columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,
        data_time_intervals_by_table=_dated_query_intervals(args.date, intervals))
    queries = []
    reference = None
    reference_sha256 = None
    if args.expected_input_reference is not None:
        if args.expected_input_reference.stat().st_size > 8*1024**2:
            raise ValueError('stock input reference exceeds eight MiB')
        raw_reference = args.expected_input_reference.read_bytes()
        if len(raw_reference) > 8*1024**2:
            raise ValueError('stock input reference exceeds eight MiB')
        reference_payload = json.loads(raw_reference)
        if (reference_payload['date'], reference_payload['code']) != (args.date, args.code):
            raise ValueError('stock input reference partition differs')
        reference = reference_payload['old']['exactness_evidence']['input_tables']
        reference_sha256 = hashlib.sha256(raw_reference).hexdigest()
    before = scope_sample()
    input_attempts = []
    try:
        item = read_matching_stock_input(plan, code=args.code, expected=reference,
            maximum_attempts=args.input_match_attempts,
            telemetry_sink=lambda row:queries.append(asdict(row)), attempt_sink=input_attempts.append)
    finally:
        (args.output/'input-preflight.json').write_text(json.dumps(dict(date=args.date, code=args.code,
            reference_sha256=reference_sha256, attempts=input_attempts, raw_data_persisted=False),
            ensure_ascii=False, indent=2), encoding='utf-8')
    read_done = scope_sample()
    execution_config = json.loads(args.resource_config.read_bytes()) if args.resource_config else {}
    shards = PairShardExecution(**execution_config.get('production_pair_sharding', {}),
        ledger=ResourceLedger(str(args.hot/'resource-ledger'), 16, 80*1024**3))
    if shards.enabled and args.pair_batch_workers != 1:
        raise ValueError('stock benchmark cannot combine pair sharding and batch threads')
    base_bytes = item.input_rows*execution_config.get('scheduler', {}).get('streaming_memory_bytes_per_input_row', 20000)
    base_lease = shards.ledger.acquire(args.pair_batch_workers, base_bytes, label='stock')
    if base_lease is None:
        raise ValueError('stock benchmark input exceeds its compute memory envelope')
    replay = ReplayOptions(runtime['structural_calibration']['replay_options']['version'], True)
    with base_lease, local_parameter_sources(sources):
        gate = load_frozen_gate_bundle(args.runtime, window_spec=window, bounded_runtime_sha256=args.bounded_runtime_sha256)
        consumer = FormalPanelConsumer(cfg=cfg, output_root=args.hot/'engine',
            preregister_path=repo/'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml',
            feature_manifest_path=DEFAULT_SCOPE, frozen_parameters_path=args.runtime,
            phase='evaluation', emit_progress=True, train_artifact_mode='sufficient',
            bounded_runtime_sha256=args.bounded_runtime_sha256, stock_scoring_mode=args.stock_scoring_mode,
            pair_scoring_mode='stream', event_replay_mode='fused', response_execution_mode='optimized',
            capture_exactness_evidence=True, derived_scratch_root=args.hot/'derived', derived_run_id='stock-benchmark',
            window_spec=window, candidate_gate_config=gate.gate, frozen_gate_bundle_hash=gate.bundle_sha256,
            replay_options=replay, pair_shard_resources=shards,
            pair_batch_resources=PairBatchExecution(workers=args.pair_batch_workers,
                parallel_lock=str(args.hot/'pair-batch.lock')),
            f40_resources=F40Execution(matching_lock=str(args.hot/'matching.lock'),
                candidate_memory_bytes=1024**3, business_revision=revision),
            release_worker_memory=False)
        stock_start = scope_sample()
        with capture_bursts() as burst_evidence:
            old = consumer(item).payload
        stock_done = scope_sample()
    actual_shards = old['pair_reduction_telemetry'].get('production_pair_shards', 0)
    cancel = CancellationConsumer(replay_options=replay)(item).payload
    depth = DepthConsumer(replay_options=replay)(item).payload
    auxiliaries_done = scope_sample()
    manifest = load_corrected344_manifest(DEFAULT_SCOPE)
    source_rows = dict(old=old['row'].iloc[0].to_dict(),
        cancel_buy=cancel['results']['buy'][0], cancel_sell=cancel['results']['sell'][0], depth=depth[0])
    values = {row['model_column']: source_rows[row['source']][row['original_column']] for row in manifest['features']}
    frame = pd.DataFrame([dict(date=args.date, code=args.code, **values)])
    frame.to_parquet(args.output/'factors.parquet', index=False)
    old['row'].to_parquet(args.output/'old-output.parquet', index=False)
    old.pop('row')
    def measure(start, end):
        wall = end['wall'] - start['wall']
        cpu = end['cpu_seconds'] - start['cpu_seconds']
        return dict(wall_seconds=wall, cpu_seconds=cpu, effective_cores=cpu/wall, memory_peak_bytes=end['memory_peak_bytes'])
    result = dict(schema_version='production-pair-stock-benchmark-v1', revision=revision,
        harness_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), date=args.date, code=args.code,
        scientific_identity=dict(runtime_sha256=runtime_sha,
            runtime_content_sha256=runtime['bundle_content_sha256'], feature_scope_sha256=manifest['content_sha256']),
        allocation=allocation, resources=resources, queries=queries, old=old, cancel=cancel, depth=depth,
        burst_evidence=burst_evidence,
        execution=dict(pair_sharding=shards.metadata(), actual_shards=actual_shards, stock_scoring_mode=args.stock_scoring_mode,
            pair_batch_workers=args.pair_batch_workers, ledger=shards.ledger.snapshot(),
            input_reference_sha256=reference_sha256, input_match_attempts=input_attempts),
        measurements=dict(read=measure(before, read_done), old=measure(stock_start, stock_done),
            auxiliary=measure(stock_done, auxiliaries_done), through_scores=measure(before, auxiliaries_done)),
        raw_data_persisted=False, complete_day_receipt=False,
        passed=not args.require_shards or actual_shards >= 2)
    def encode(value):
        if isinstance(value, np.generic): return value.item()
        if isinstance(value, (Path, pd.Timestamp)): return str(value)
        if isinstance(value, np.ndarray): return value.tolist()
        raise TypeError(type(value).__name__)
    (args.output/'result.json').write_text(json.dumps(result, default=encode, ensure_ascii=False, indent=2), encoding='utf-8')
    retained = []
    for root, label in ((args.output, ''), (args.hot/'derived', 'derived')):
        for path in sorted(root.rglob('*')):
            if path.is_file():
                relative = Path(label)/path.relative_to(root)
                target = campaign/args.output.name/relative
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                if sum(row['bytes'] for row in retained)+path.stat().st_size > 2*1024**3:
                    raise ValueError('股票基线产物超过 2 GiB 包络')
                publication.upload(path, target)
                if publication.readback_sha256(target) != digest:
                    raise ValueError('股票基线产物持久回读不符')
                retained.append(dict(path=str(target), local_path=str(path), sha256=digest, bytes=path.stat().st_size))
    (args.output/'retained.json').write_text(json.dumps(retained, indent=2), encoding='utf-8')
    print(json.dumps(dict(passed=result['passed'], measurements=result['measurements'], retained_bytes=sum(r['bytes'] for r in retained))), flush=True)
    if not result['passed']:
        raise ValueError('stock benchmark did not admit required shards; completed serial evidence was retained')


if __name__ == '__main__':
    main()
