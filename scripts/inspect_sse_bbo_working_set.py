"""从正式单股入口核对BBO工作集，不枚举候选或发布因子结果。"""
from __future__ import annotations

from dataclasses import asdict
import hashlib
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path.cwd() / 'scripts'))
import _bootstrap
sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np
import pandas as pd
import recover_sse_bbo_exclusive as exclusive
from algobench.formal_bbo_side_execution import BboSideSink
from algobench.formal_pair_reducers import PairReductionPlan
from algobench.formal_worker_memory import _resident_bytes, reclaim_worker_memory


class WorkingSetInspected(BaseException):
    pass


def interval_geometry(orders, event_ts):
    monotonic = bool(np.all(event_ts[1:] >= event_ts[:-1]))
    if not monotonic:
        return dict(monotonic_event_time=False, potential_cells=None)
    submitted = pd.to_datetime(orders['submit_ts'], errors='coerce').to_numpy(
        dtype='datetime64[ns]').astype(np.int64)
    valid = submitted != np.iinfo(np.int64).min
    lower = np.maximum(submitted[valid], np.iinfo(np.int64).min + 6220000000) - 6220000000
    starts = np.searchsorted(event_ts, lower, side='left')
    stops = np.searchsorted(event_ts, submitted[valid], side='right')
    return dict(monotonic_event_time=True, potential_cells=int((stops - starts).sum()),
        orders_with_submission=int(valid.sum()), maximum_order_cells=int((stops - starts).max(initial=0)),
        interval_seconds=6.22, outside_interval_candidates_still_required=True)


def inspect(args, preflight):
    production = exclusive.production
    def capture(*, lifecycle, prestate, context, sink, settings, **kwargs):
        source, prepared = exclusive.complete_side_source(
            lifecycle, prestate, context, sink.plan, settings, kwargs)
        if source.get('bbo_checkpoint_identity') != args.expected_bbo_identity:
            raise ValueError('BBO工作集与保留的三个断点不是同一完整来源')
        spec = source['bbo_specs'][args.specification]
        side = BboSideSink(PairReductionPlan((spec.signature,), bbo_specs=(spec,)),
            response_execution_mode='optimized')
        side.bind_context(context)
        collector = next(iter(side._bbo_collectors.values()))
        reclaim_worker_memory()
        value = dict(passed=True, diagnostic=True, factor_production_accepted=False,
            source_identity=source['bbo_checkpoint_identity'], specification=args.specification,
            logic=spec.params.registered_logic, parameters=asdict(spec.params),
            resident_bytes=_resident_bytes(), lifecycle_rows=len(lifecycle),
            event_rows=len(collector.ts), order_rows=len(collector.orders),
            prepared_order_rows=len(prepared.orders.order_id), cancel_rows=len(prepared.cancels.cancel_old_position),
            unique_event_seq=bool(len(np.unique(collector.seq)) == len(collector.seq)),
            sequence_min=int(collector.seq.min(initial=0)), sequence_max=int(collector.seq.max(initial=0)),
            interval=interval_geometry(collector.orders, collector.ts),
            initial_collector_retained_bytes=collector.retained_bytes(),
            candidate_enumeration_performed=False, production_revision=args.expected_revision,
            operation_revision=args.helper_revision)
        production.save(args, Path('bbo-working-set.json'), value)
        import json
        print(json.dumps(value), flush=True)
        raise WorkingSetInspected()
    with patch.object(exclusive.parallel, 'produce_parallel_production_pairs', capture):
        try:
            production.stock_probe(args, preflight)
        except WorkingSetInspected:
            return
    raise ValueError('正式入口没有到达BBO工作集边界')


def main():
    p = exclusive.production.parser(commands=('stock',))
    p.add_argument('--helper-revision', required=True)
    p.add_argument('--expected-bbo-identity', required=True)
    p.add_argument('--specification', type=int, required=True)
    args = p.parse_args()
    if len(args.date or []) != 1 or len(args.code or []) != 1 or args.stock_mode != 'candidate':
        raise ValueError('BBO工作集检查仅接受单日单股candidate')
    exclusive.production.revision(args.expected_revision)
    for name in ('inspect_sse_bbo_working_set.py', 'recover_sse_bbo_exclusive.py'):
        raw = subprocess.check_output(['git', 'show', args.helper_revision + ':scripts/' + name],
            cwd=exclusive.production.ROOT)
        if hashlib.sha256(raw).digest() != hashlib.sha256(Path(__file__).with_name(name).read_bytes()).digest():
            raise ValueError('BBO工作集入口与已发布Git对象不一致：' + name)
    inspect(args, exclusive.production.load_preflight(args))


if __name__ == '__main__':
    main()
