"""同一窗口输入的来源情景核验；只保留不可逆统计及支持。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import time

import _bootstrap  # noqa: F401
import numpy as np

from audit_open5m_002409_source import DAY, CODE, read_source
from diagnose_open5m_replay_rejections import diagnose_source
from algobench.formal_calibration_lineage import scientific_code_identity
from run_open5m_kernel_calibration_szse_history import (
    CalibrationStockDayConsumer, CANDIDATE_RETENTION_NONE,
)
from snapshot.replay.szse import ChannelClosureEvidence
from snapshot.scheduler import CodeDayInput


def exact_differences(left, right):
    """NaN 缺失状态相同，其他统计逐项精确比较。"""
    if set(left) != set(right):
        raise ValueError('scenario sufficient-statistic fields differ')
    return [key for key in left if not (
        left[key] == right[key] or left[key] is None and right[key] is None
        or isinstance(left[key], float) and isinstance(right[key], float)
        and np.isnan(left[key]) and np.isnan(right[key]))]


def validate_source_proof(diagnosis):
    ledger = diagnosis['raw_ledger']
    if any(ledger[key] for key in ('duplicate_order_ids', 'unknown_references', 'negative_remaining_orders')):
        raise ValueError('source ambiguity has an inconsistent independent quantity ledger')
    if ledger['submitted_quantity'] != sum(ledger[key] for key in (
        'executed_legs_quantity', 'cancelled_quantity', 'remaining_quantity')):
        raise ValueError('source ambiguity quantity conservation failed')
    evidence = diagnosis['classification_evidence']
    checks = ('native_reference_prefix_invariants_passed', 'independent_prefix_ledger_known_nonnegative',
        'independent_full_depth_equal', 'native_limit_opposite_depth_equal',
        'cancel_native_adjacent', 'cancel_same_timestamp', 'cancel_full_remainder')
    if not diagnosis['canonical_identity_equal'] or diagnosis['terminal_after'] or not evidence:
        raise ValueError('source ambiguity is not independently closed and normalized')
    if diagnosis['classification_labels'] != {'R_c': len(evidence)} or not all(
        all(row[key] for key in checks) for row in evidence):
        raise ValueError('source ambiguity requires known R_c category and matching reference book')


def run(args):
    started = time.perf_counter()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('source-scenario revision differs from admission')
    args.output_root.mkdir(parents=True, exist_ok=False)
    queries = []
    source = read_source(queries)
    if sum(row['query_count'] for row in queries) > 3 or sum(row['bytes_read'] for row in queries) > 64*1024**2:
        raise ValueError('source-scenario query budget exceeded')
    closure = ChannelClosureEvidence.from_tables(*source, cutoff=DAY+' 09:35:00', start=DAY+' 09:30:00')
    diagnosis = diagnose_source(DAY, CODE, source, closure)
    validate_source_proof(diagnosis)
    if diagnosis['source_identity'] != '9dcb13de9180a2f8fa852eef91d6d7ef23856d45c6c96c7975a43c5bdfd38739':
        raise ValueError('002409 source differs from independently checked input')
    item = CodeDayInput(DAY, CODE, *source, closure)
    scenarios = {}
    for scenario in ('automatic', 'manual'):
        root = args.output_root/scenario
        consumer = CalibrationStockDayConsumer(str(args.kernel_config), str(root/'kernel'),
            str(root/'scratch'), scenario, revision, CANDIDATE_RETENTION_NONE, source_scenario=scenario)
        out = consumer(item)
        marker = json.loads(Path(out.artifact_paths[0]).read_text())
        scenarios[scenario] = dict(kernel=marker['summary_row'], kernel_metrics=out.payload)
        print(json.dumps(dict(stage='kernel', scenario=scenario, candidate_edges=marker['summary_row']['candidate_edge_count'])), flush=True)
    different = exact_differences(scenarios['automatic']['kernel'], scenarios['manual']['kernel'])
    # 六核已出现反例即不能宣称全部统计不变；结构支持必须绑定正式上游尺度后另行核验。
    result = dict(schema_version='open5m-source-scenario-comparison-v1', date=DAY, code=CODE,
        business_revision=revision, scientific_code=scientific_code_identity(), diagnosis=diagnosis,
        source_label_status='undetermined', scenarios=scenarios, kernel_differing_fields=different,
        all_statistics_invariant=False if different else None,
        structural_status='requires_frozen_upstream_kernels',
        admission_status='source_ambiguous' if different else 'pending_structural_invariance',
        queries=queries, raw_rows_persisted=False, future_messages_read=False,
        wall_seconds=time.perf_counter()-started)
    (args.output_root/'result.json').write_text(json.dumps(result, indent=2, allow_nan=False)+'\n')
    print(json.dumps(dict(admission_status=result['admission_status'], kernel_differing_fields=different)), flush=True)
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--kernel-config', type=Path, required=True)
    parser.add_argument('--output-root', type=Path, required=True)
    raise SystemExit(run(parser.parse_args()))
