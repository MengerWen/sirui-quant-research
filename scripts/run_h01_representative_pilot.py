"""为 H01 代表日补齐历史依赖，复用沪市快照探针与十档残差计算。"""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

import _bootstrap
import numpy as np
import pandas as pd

from algobench.durable_control import durable_json
from algobench.high_frequency_open_depth import residual_flow
from probe_sse_high_frequency_depth import CODES, COLUMNS, OPEN, STOP, reduce_day
from run_p1_sse_degradation_ablation import DEFAULT_CONFIG, load_schedule, read_day

LOOKBACK = 20
MINIMUM = 10
MAX_QUERY_DAYS = 4
SCHEMA = 'h01-representative-daily-summary-v1'


def plan_dates(calendar, selected):
    """保留日历行和间隙。历史归一化与回归各需前 20 个交易日。"""
    position = {day: i for i, day in enumerate(calendar)}
    required = set()
    for day in selected:
        at = position[day]
        required.update(calendar[max(0, at-2*LOOKBACK):at+1])
    return [day for day in calendar if day in required]


def nullable(values):
    return [float(x) if np.isfinite(x) else None for x in values]


def receipt(day, codes, frames, source, stats):
    if not set(frames) <= set(codes):
        raise ValueError(f'{day}: 快照包含未登记证券')
    rows = {}
    for code in codes:
        flows, depths, profile = reduce_day(day, frames.get(code, pd.DataFrame()))
        rows[code] = dict(ofi=nullable(flows), depth=nullable(depths), profile=profile)
    return dict(schema=SCHEMA, date=day, source=source, codes=rows, query=dict(stats))


def validate_receipt(result, day, codes, source):
    if (result.get('schema') != SCHEMA or result.get('date') != day
            or result.get('source') != source or set(result.get('codes', {})) != set(codes)):
        raise ValueError(f'{day}: H01 缓存身份不一致')
    for row in result['codes'].values():
        if len(row['ofi']) != 10 or len(row['depth']) != 10:
            raise ValueError(f'{day}: H01 缓存缺少十档数据')


def materialize(days, codes, cache, source, load, limit=None):
    receipts = {}
    missing = []
    for day in days:
        path = cache / f'{day}.json'
        if not path.exists():
            missing.append(day)
            continue
        doc = json.loads(path.read_text(encoding='utf-8'))
        result = doc['summary']
        if summary_hash(result) != doc['sha256']:
            raise ValueError(f'{day}: H01 缓存 SHA 不一致')
        validate_receipt(result, day, codes, source)
        receipts[day] = result
    if load is None:
        return receipts, missing
    for day in (missing if limit is None else missing[:limit]):
        frames, stats = load(day)
        result = receipt(day, codes, frames, source, stats)
        durable_json(cache / f'{day}.json', dict(summary=result, sha256=summary_hash(result)))
        receipts[day] = result
    return receipts, [d for d in missing if d not in receipts]


def summary_hash(result):
    raw = json.dumps(result, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return sha256(raw).hexdigest()


def compute(calendar, selected, codes, receipts):
    positions = {d: at for at, d in enumerate(calendar)}
    rows = []
    for code in codes:
        flows = np.full((len(calendar), 10), np.nan)
        depths = np.full_like(flows, np.nan)
        for day, doc in receipts.items():
            i = positions[day]
            row = doc['codes'][code]
            flows[i], depths[i] = row['ofi'], row['depth']
        residuals = residual_flow(flows, depths, lookback=LOOKBACK, minimum_days=MINIMUM)
        for day in selected:
            i = positions[day]
            values = nullable(residuals[i])
            first = max(0, i-2*LOOKBACK)
            history = calendar[first:i]
            missing = [d for d in history if d not in receipts]
            profile = receipts[day]['codes'][code]['profile'] if day in receipts else None
            # 未装载日与查询证实无数据的日分别处理。部分缓存只签收依赖完备的日期。
            if missing:
                values = [None, None]
            rows.append(dict(date=day, code=code, profile=profile,
                prior_calendar_days=len(history), missing_prior_summaries=len(missing),
                ofi_l2_to_l5=values[0], ofi_l6_to_l10=values[1]))
    return rows


def fixtures(root):
    def load(day):
        frame = read_day(root, day)
        return {code: part for code, part in frame.groupby('code')}, {}
    return load


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default=DEFAULT_CONFIG, type=Path)
    parser.add_argument('--day', action='append', default=[])
    parser.add_argument('--codes', nargs='+', default=list(CODES))
    parser.add_argument('--cache', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--fixture-root', type=Path, help='逐日 parquet 或获准的已验签快照导出目录')
    parser.add_argument('--source-id', help='输入清单 SHA 或等价的不可变标识。缓存按该身份校验')
    parser.add_argument('--doris-budget-days', type=int, default=0)
    parser.add_argument('--revision')
    parser.add_argument('--control', type=Path)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    doc, rows = load_schedule(args.config, args.day)
    selected = [row['date'] for row in rows]
    calendar = doc['calendar']
    required = plan_dates(calendar, selected)
    codes = tuple(sorted(set(args.codes)))
    if len(codes) != len(args.codes) or any(
            len(code) != 6 or not code.isascii() or not code.isdigit() or not code.startswith(('60', '688'))
            for code in codes):
        parser.error('证券须为沪市六位代码且不得重复')
    if not 0 <= args.doris_budget_days <= MAX_QUERY_DAYS or (args.fixture_root and args.doris_budget_days):
        parser.error(f'每轮最多 {MAX_QUERY_DAYS} 个 Doris 交易日，夹具与 Doris 互斥')
    estimate = dict(target_days=len(selected), summary_days=len(required),
        history_only_days=len(required)-len(selected), codes=codes,
        previous_pilot_nominal_queries=2*len(required),
        previous_pilot_linear_wall_seconds=round(227.09*len(required)/24, 1),
        required_dates=required)
    if args.dry_run:
        print(json.dumps(estimate, ensure_ascii=False))
        return
    if not (args.cache and args.output and args.source_id):
        parser.error('运行需要 --cache、--output 和 --source-id')
    if args.output.resolve().is_relative_to(args.cache.resolve()):
        parser.error('--output 须与逐日缓存目录分开')
    load = None
    query_limit = None
    source = args.source_id
    if args.fixture_root:
        load = fixtures(args.fixture_root)
    if args.doris_budget_days:
        from baseline_fill_inputs import query
        from run_baseline_fill_rules import verify_context

        if not args.revision or args.control is None or codes != tuple(sorted(CODES)):
            parser.error('Doris 仅支持原三只登记证券，并需要 --revision 与 --control')
        account, control, _, _, capacity = verify_context(
            args, run_name='h01-representative', output_limit=8 << 20)
        if account != 'wangly' or capacity['cores'] > 4:
            parser.error('Doris 样本须在 Wangly 4 核 guard 内运行')
        if any(not path.resolve().is_relative_to(control) for path in (args.cache, args.output)):
            parser.error('Doris 样本的缓存和结果须在经核对的 --control 下')
        query_limit = args.doris_budget_days

        def load(day):
            telemetry = Counter()
            found = dict(query(day, codes, [(OPEN, STOP)], telemetry, columns=COLUMNS))
            return found, telemetry

    start = monotonic()
    receipts, missing = materialize(required, codes, args.cache, source, load, query_limit)
    result = compute(calendar, selected, codes, receipts)
    durable_json(args.output, dict(schema='h01-representative-pilot-v1', source=source,
        status='incomplete' if missing else 'complete', elapsed_seconds=monotonic()-start,
        plan=estimate, missing_dates=missing, rows=result,
        cached_source_queries=sum(doc['query'].get('sql', 0) for doc in receipts.values())))


if __name__ == '__main__':
    main()
