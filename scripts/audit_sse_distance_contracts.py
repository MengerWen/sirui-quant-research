"""Inventory source-bound event/time arithmetic without reading research labels."""
from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / '因子/algobench/src/algobench'
INCLUDED = ('formal_', 'event_', 'sse_', 'cancel_phase', 'cancel_lag',
            'depth_match', 'historical_', 'algorithm_purpose')
RESEARCH = ('sse_censored', 'sse_hidden', 'sse_original_v2', 'sse_order_research',
            'sse_order_validation')
TIMING = ('perf_counter', 'active_monotonic', 'monotonic', 'process_time')


def names(node):
    return {part.id.lower() for part in ast.walk(node) if isinstance(part, ast.Name)} | {
        part.attr.lower() for part in ast.walk(node) if isinstance(part, ast.Attribute)}


def kind(node):
    tokens = names(node)
    if tokens.intersection(TIMING):
        return None
    event = any('seq' in token or token in ('theta_events', 'event_distance', 'event_time_distance',
                                           'corrected_event_distance', 'event_count') for token in tokens)
    wall = any(re.search(r'timestamp|(^|_)ts($|_)|wall|seconds|timedelta|lifetime|lag_ns|age_ns|time_distance|time_kernel', token)
               for token in tokens)
    return 'event_and_time' if event and wall else 'event' if event else 'time' if wall else None


def review_contract(path, owner):
    stem = path.stem
    relative = path.relative_to(SOURCE)
    if len(relative.parts) > 1 and relative.parts[0] == 'formal':
        stem = 'formal_' + stem
    if stem.startswith(RESEARCH):
        return 'hidden_attribute_research_excluded', '不属于本次执行路径'
    if stem == 'formal_engine' or stem == 'formal_event_replay' and owner.endswith('_build_fused'):
        return 'execution_telemetry_excluded', '执行计时归因，不是业务时间或事件距离'
    if stem in ('formal_quote_tick_cache', 'formal_quote_tick_evidence', 'formal_reference'):
        return 'calendar_coverage_or_eligibility', '历史日历覆盖或上市资格，不是事件时钟'
    if stem in ('sse_clock', 'sse_clock_gaps', 'sse_clock_runtime', 'sse_clock_audit', 'sse_clock_gap_audit', 'sse_truth_mask'):
        return 'descriptive_or_masking_only', '描述性时钟或掩码；不得作为正式 Q_equity 输入'
    if stem == 'sse_order_flow':
        return 'explicit_sequence_projection', '补进场、归并残量；源业务时间不缩放'
    if stem == 'sse_channel_sequence':
        return 'observed_channel_identity', '同日同通道观测股票消息；原生位置与重建编号分别核对'
    if stem == 'sse_channel_effect':
        return 'causal_distance_option', '先减端点再乘前序历史 κ；整数序号不缩放'
    if stem.startswith('formal_f40') or stem == 'formal_structural_calibration' and 'f40' in owner:
        return 'f40_positive_gap', 'F40 使用正序号差；episode/search 门与核尺度须同一合同'
    if stem == 'formal_response_templates' or stem == 'formal_structural_calibration' and 'f42' in owner:
        return 'response_action_positive_gap', '响应模板动作使用正序号差；不机械套用普通核减一'
    if stem == 'formal_candidate_gate_calibration':
        return 'candidate_calibration_separate', '既有候选标定含固定参考尺度；不得直接用于沪市独立标定'
    if stem == 'formal_recovery':
        return 'recovery_positive_gap', '恢复原语保留原始正序号差；默认深市冻结尺度不得直接用于沪市'
    if stem == 'formal_real_data_calibration':
        return 'calibration_primitives_not_executed', '观测的端点与评分合同一致；本次不执行参数标定'
    if stem == 'formal_response_audit':
        return 'response_action_audit', '核对响应模板的原始正差，不改写为普通核减一'
    if stem == 'formal_response_batch_arrays':
        return 'response_search_window', '纳秒搜索窗口的左右开闭与候选谓词一致'
    if stem.startswith('event_prestate'):
        return 'lagged_book_state', '一般asof使用<=目标时间；深度匹配的1s严格前态使用<目标时间'
    if stem.startswith('cancel_phase') or stem == 'cancel_lag_distribution':
        return 'cancel_lifetime_and_phase', '源撤单时间减提交时间；年龄筛选和整数10ms相位格分别保留'
    if stem.startswith('depth_match') or stem == 'sse_reconstruction':
        return 'depth_lifecycle_and_strict_lag', '源业务时间；严格1s前态、100ms撤余及60s衰减按各公式'
    if stem == 'historical_baselines':
        return 'historical_time_distribution', '源寿命与响应时差保留纳秒；直方图格点及前序历史资格保持'
    if stem in ('formal_response_engine', 'formal_bbo_matching', 'formal_bbo_response_features'):
        return 'response_kernel_and_search', '普通响应核减一；索引及上界偏移须与最终核一致'
    if stem in ('formal_pairing', 'formal_pair_reducers', 'formal_pair_counts', 'formal_pair_stream'):
        return 'pair_gap_and_candidate_search', '候选搜索原始差与普通核严格中间事件数分别保留'
    if stem in ('formal_primitives', 'formal_cancel_primitives', 'formal_scorers', 'formal_chains'):
        return 'ordinary_kernel_and_lifecycle', '普通事件核 max(abs(delta)-1,0)；时间为源业务时间；生命周期有向差须非负'
    return 'observable_time_or_event_consumer', '按该函数定义核对；纳秒/毫秒/秒转换、方向和截止窗口不得混用'


class Inventory(ast.NodeVisitor):
    def __init__(self, path, source):
        self.path, self.source = path, source
        self.owners = []
        self.rows = []

    def visit_FunctionDef(self, node):
        self.owners.append(node.name)
        self.generic_visit(node)
        self.owners.pop()

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef

    def record(self, node, operation):
        distance_kind = kind(node)
        if distance_kind is None and self.path.stem == 'sse_channel_sequence':
            distance_kind = 'event_index'
        if distance_kind is None:
            return
        owner = '.'.join(self.owners) or '<module>'
        contract, rule = review_contract(self.path, owner)
        self.rows.append(dict(path=self.path.relative_to(ROOT).as_posix(), line=node.lineno,
                              function=owner, operation=operation, distance_kind=distance_kind,
                              contract=contract, review_rule=rule, expression=ast.unparse(node),
                              source_sha256=hashlib.sha256(self.source.encode()).hexdigest()))

    def visit_BinOp(self, node):
        if isinstance(node.op, ast.Sub):
            self.record(node, 'subtract')
        self.generic_visit(node)

    def visit_Call(self, node):
        function = ast.unparse(node.func)
        if any(token in function for token in ('time_distance', 'event_distance', 'time_kernel',
                                               'wall_kernel', 'hybrid_kernel', 'map_sequence',
                                               'corrected_event', 'total_seconds')):
            self.record(node, 'call')
        self.generic_visit(node)


def inventory():
    rows = []
    for path in sorted(SOURCE.rglob('*.py')):
        relative = path.relative_to(SOURCE)
        in_formal = len(relative.parts) > 1 and relative.parts[0] == 'formal'
        if not in_formal and (len(relative.parts) != 1 or not path.stem.startswith(INCLUDED)):
            continue
        source = path.read_text(encoding='utf-8')
        scan = Inventory(path, source)
        scan.visit(ast.parse(source))
        rows.extend(scan.rows)
    return sorted(rows, key=lambda row: (row['path'], row['line'], row['operation']))


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    rows = inventory()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(json.dumps(dict(rows=len(rows), files=len({r['path'] for r in rows}),
                          output=str(args.output)), ensure_ascii=False))


if __name__ == '__main__':
    main()
