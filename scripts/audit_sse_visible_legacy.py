"""从指定的已发布只读检出补核历史 DM，并记录响应分支充分统计。"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import sys
from unittest.mock import patch


def branch_trace(stack, facts, rows):
    import numpy as np
    import algobench.formal_scorers as scorers
    from algobench.formal_response_engine import ResponseBatchEvaluator
    import algobench.formal_f40_stages as stages
    original_profiles = ResponseBatchEvaluator._batch_action_profiles
    original_unified = scorers._unified_response_scores_for_edges
    original_match = stages.match_f40_sources
    pure_ids = facts.index[~facts.has_add].to_numpy()

    def stats(values, pure):
        values = np.asarray(values, float)
        return dict(rows=len(values), finite=int(np.isfinite(values).sum()),
                    positive=int((values > 0).sum()), sum=float(np.nansum(values)),
                    pure_rows=int(pure.sum()), pure_finite=int(np.isfinite(values[pure]).sum()),
                    pure_positive=int((values[pure] > 0).sum()), pure_sum=float(np.nansum(values[pure])))

    def profiles(evaluator, **kwargs):
        output = original_profiles(evaluator, **kwargs)
        pure = np.isin(kwargs['replacement_ids'], pure_ids)
        for signature, values in output.items():
            rows.append(dict(kind='action_profiles', signature=str(signature),
                profiles={name: stats(value, pure) for name, value in zip(('aggressive','retreat','queue'), values)}))
        return output

    def unified(artifacts, params, edges, **kwargs):
        output = original_unified(artifacts, params, edges, **kwargs)
        rows.append(dict(kind='unified_response', member=params.registered_logic,
            **stats(output, edges.replacement_order_id.isin(pure_ids).to_numpy())))
        return output

    def match(episodes, orders, parameters, **kwargs):
        output, telemetry = original_match(episodes, orders, parameters, **kwargs)
        rows.append(dict(kind='f40_matching', candidates=len(orders),
            pure_candidates=int(orders.order_id.isin(pure_ids).sum()), episodes=len(episodes),
            matches=len(output), pure_matches=int(output.replacement_order_id.isin(pure_ids).sum()),
            telemetry=telemetry))
        return output, telemetry

    stack.enter_context(patch.object(ResponseBatchEvaluator, '_batch_action_profiles', profiles))
    stack.enter_context(patch.object(scorers, '_unified_response_scores_for_edges', unified))
    stack.enter_context(patch.object(stages, 'match_f40_sources', match))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    if os.environ.get('USER') != 'wenjie':
        parser.error('只能在 wenjie 执行')
    root = args.source_root.resolve()
    sys.path.insert(0, str(root/'scripts'))
    os.chdir(root)
    import run_sse_visible_substitution as source
    from dataclasses import replace
    from algobench.depth_match_panel import project_depth_match_events
    from algobench.depth_match_factors import aggregate_depth_match
    from algobench.audits.visible_factors import read_receipt, save_receipt
    from algobench.sse_visible_v3 import VisibleV3Policy
    common = source.common
    identity = common.prepare()
    if identity['code_revision'] != '1bc8b4ed8a7a43a2f13530718a0738f2b36d0a51':
        raise ValueError('历史核对必须使用 1bc8b4ed')
    common.ENGINE.config = replace(common.ENGINE.config, replay_options=source.REPLAY)
    identity['replay'] = source.REPLAY.metadata()
    receipt = dict(identity=identity, source_module=source.__file__, depth={}, trace={})
    for code in source.NATIVE_CODES:
        _, events, plan, facts, baselines = source.stock_inputs(code)
        depth, _ = aggregate_depth_match(project_depth_match_events(events, replay_plan=plan))
        receipt['depth'][code] = depth
        if code == '300577':
            golden = read_receipt(Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-substitution-20261021/delivery/reference.json.gz'))
            saved = next(r for r in golden['records'] if r['code'] == code)
            for variant in ('px', 'act'):
                rows = []
                with ExitStack() as stack:
                    branch_trace(stack, facts, rows)
                    values, capture, timing = common.evaluate(events, baselines, plan,
                        policy=VisibleV3Policy(facts, variant=variant))
                # DM 已由原参考单独保存，此处只核对引擎和相位列。
                columns = common.COLUMNS
                compared = [c for c in columns if not c.startswith('dm')]
                import numpy as np
                old = np.array([saved['values'][variant][columns.index(c)] for c in compared], float)
                new = np.array([values[c] for c in compared], float)
                equal = (old.view(np.uint64) == new.view(np.uint64)) | (np.isnan(old) & np.isnan(new))
                receipt['trace'][variant] = dict(rows=rows, timing=timing,
                    saved_vector_equal=bool(equal.all()),
                    member_scores={name:dict(finite=int(np.isfinite(v).sum()), positive=int((v > 0).sum()),
                        sum=float(np.nansum(v))) for name, v in capture['scores'].items()
                        if name.startswith(('f38_', 'f40_', 'f43_', 'f51_'))})
        save_receipt(args.output, receipt)
    print('历史 DM 与 300577 分支统计已保存', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
