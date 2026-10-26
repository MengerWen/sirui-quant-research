"""Measure bounded production stock arrival order without retaining raw market rows."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
for directory in ('因子/algobench/src', 'lv2_snapshot_workspace/src', 'scripts'):
    sys.path.insert(0, str(ROOT/directory))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', required=True)
    parser.add_argument('--codes', nargs='+', required=True)
    parser.add_argument('--priority', choices=('off', 'on'), required=True)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--resource-config', type=Path, required=True)
    args = parser.parse_args()
    if not 2 <= len(args.codes) <= 4 or len(set(args.codes)) != len(args.codes):
        raise ValueError('priority benchmark requires two to four distinct stocks')
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('priority benchmark revision differs')

    from algobench.artifact_io import ObjectPublication
    from algobench.config import load_config
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_exactness import frame_exactness_identity
    from algobench.formal_factor_resources import observe_scope_resources
    from algobench.formal_panel import FORMAL_L2_COLUMNS_BY_TABLE, _dated_query_intervals
    from algobench.formal_raw_bank_startup import native_allocation_environment
    from algobench.formal_reference import load_formal_universe
    from algobench.formal_workload_priority import HeavyStockPriority, automatic_stock_priority
    from run_sse_adapter_acceptance import scope_sample
    from snapshot.query_plan import QueryPlan, iter_raw_day_by_code

    resources = observe_scope_resources()
    if os.getuid() != 1005 or resources['cpu_cores'] != 16 or resources['memory_max_bytes'] != 100*1024**3:
        raise ValueError('priority benchmark requires the wenjie 16 CPU / 100 GiB guard')
    allocation = native_allocation_environment(require_no_thp=True)
    if args.output.exists():
        raise ValueError('priority benchmark requires a fresh output directory')
    args.output.mkdir(parents=True)
    before = scope_sample()
    cfg = load_config(ROOT/'因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v8.yaml')
    universe = load_formal_universe(cfg, [args.date])
    codes = sorted(universe.code.astype(str))
    if not set(args.codes).issubset(codes):
        raise ValueError('priority benchmark stock is outside the formal universe')
    config = json.loads(args.resource_config.read_bytes())
    settings = HeavyStockPriority(**dict(config.get('heavy_stock_priority', {}), enabled=True))
    priority = automatic_stock_priority(cfg, args.date, codes, settings) if args.priority == 'on' else None
    selected = [code for code in priority['priority_codes'] if code in args.codes] if priority else []
    specs = load_formal_evaluation_specs(ROOT/'因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml')
    intervals = specs.consumer_required_time_intervals(['intraday_open5m_vwap0944_0945_v1'], build_labels=False)
    plan = QueryPlan.for_research(args.date, args.codes, tables=tuple(FORMAL_L2_COLUMNS_BY_TABLE),
        columns_by_table=FORMAL_L2_COLUMNS_BY_TABLE,
        data_time_intervals_by_table=_dated_query_intervals(args.date, intervals),
        range_priority_codes=selected)
    prepared = scope_sample()
    items, arrivals, queries = [], [], []
    for item in iter_raw_day_by_code(plan, arrow_threads=4,
            telemetry_sink=lambda row:queries.append(asdict(row))):
        observed = scope_sample()
        arrivals.append(dict(code=item.code, input_rows=item.input_rows,
            seconds_from_start=observed['wall']-before['wall'],
            seconds_from_query=observed['wall']-prepared['wall']))
        items.append(item)
    extracted = scope_sample()
    if sorted(item.code for item in items) != sorted(args.codes):
        raise ValueError('priority benchmark input coverage differs')
    identities = {item.code:{table:frame_exactness_identity(getattr(item, table))
        for table in FORMAL_L2_COLUMNS_BY_TABLE} for item in items}
    del items
    finished = scope_sample()

    def measure(start, stop):
        wall, cpu = stop['wall']-start['wall'], stop['cpu_seconds']-start['cpu_seconds']
        return dict(wall_seconds=wall, cpu_seconds=cpu, effective_cores=cpu/wall,
            memory_peak_bytes=stop['memory_peak_bytes'])

    result = dict(schema_version='production-stock-priority-benchmark-v1', revision=revision,
        date=args.date, codes=sorted(args.codes), priority_enabled=args.priority == 'on',
        priority=priority, actual_priority_codes=selected, arrivals=arrivals, input_identities=identities,
        resources=resources, allocation=allocation, queries=queries,
        measurements=dict(prepare=measure(before, prepared), extraction=measure(prepared, extracted),
            exactness=measure(extracted, finished), through_extraction=measure(before, extracted)),
        raw_data_persisted=False, factor_scoring_calls=0, complete_day_receipt=False)
    path = args.output/'result.json'
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    target = Path('/home/wenjie/hdd-store/outputs/sirui/pair-shards-20261026')/args.output.name/'result.json'
    publication = ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie')
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    publication.upload(path, target)
    if publication.readback_sha256(target) != digest:
        raise ValueError('priority benchmark durable readback differs')
    (args.output/'retained.json').write_text(json.dumps(dict(path=str(target), sha256=digest,
        bytes=path.stat().st_size), indent=2), encoding='utf-8')
    print(json.dumps(dict(arrivals=arrivals, measurements=result['measurements'], result_sha256=digest)), flush=True)


if __name__ == '__main__':
    main()
