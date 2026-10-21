"""在同一份服务器内存输入上比较4/8/16进程精确六核充分统计。"""
from __future__ import annotations

import argparse
import ast
from contextlib import contextmanager, ExitStack
import hashlib
import re
from unittest.mock import patch
import cProfile
import pstats
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
import json
import multiprocessing
from pathlib import Path
import subprocess
import tempfile

import _bootstrap  # noqa: F401
import numpy as np
import pyarrow as pa
import pandas as pd

import run_open5m_kernel_calibration_szse_history as kernel
from algobench.formal_artifact_graph import Artifact
from algobench.formal_calibration_lineage import scientific_code_identity, observed_replay_lineage
from algobench.formal_engine import build_shared_artifacts
from algobench.replay_options import DEFAULT_REPLAY_OPTIONS
from algobench.formal_factor_resources import observe_scope_resources
from snapshot.replay.inputs import iter_channel_closed_inputs, replay_plan_for_input
from snapshot.scheduler import CodeDayInput
from run_guarded import _read_cgroup_resource_snapshot, _resource_usage_delta
from sirui_trading_window import active_monotonic


@contextmanager
def reference_preparation(revision):
    """同一内存输入采用已发布函数正文作参考，不创建第二套回放。"""
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('reference revision must be a full commit')
    subprocess.run(['git', 'merge-base', '--is-ancestor', revision, 'HEAD'], check=True)
    from snapshot.replay import szse, visible
    from algobench import event_prestate_accel
    targets = [
        (kernel, kernel, 'scripts/run_open5m_kernel_calibration_szse_history.py', None, 'build_calibration_event_block'),
        (szse, szse.ReplayPlan, 'lv2_snapshot_workspace/src/snapshot/replay/szse.py', 'ReplayPlan', 'from_events'),
        (szse, szse.ReplayPlan, 'lv2_snapshot_workspace/src/snapshot/replay/szse.py', 'ReplayPlan', 'from_tables'),
        (visible, szse, 'lv2_snapshot_workspace/src/snapshot/replay/visible.py', None, 'szse_visible_tables'),
        (event_prestate_accel, event_prestate_accel, '因子/algobench/src/algobench/event_prestate_accel.py', None, '_prepare_episodes')]
    sources = {};identities = {}
    with ExitStack() as stack:
        for module, owner, filename, class_name, name in targets:
            if filename not in sources:
                raw = subprocess.check_output(['git', 'show', revision+':'+filename])
                if len(raw) > 1024**2:
                    raise ValueError('reference module exceeds source budget')
                sources[filename] = ast.parse(raw.decode('utf-8'))
                identities[filename] = hashlib.sha256(raw).hexdigest()
            body = sources[filename].body
            if class_name:
                body = next(n for n in body if isinstance(n, ast.ClassDef) and n.name == class_name).body
            node = next(n for n in body if isinstance(n, ast.FunctionDef) and n.name == name)
            namespace = {}
            exec(compile(ast.Module(body=[node], type_ignores=[]), '<reference '+filename+'>', 'exec'), module.__dict__, namespace)
            stack.enter_context(patch.object(owner, name, namespace[name]))
        yield dict(revision=revision, source_sha256=identities, functions=[t[-1] for t in targets])


def prepare_context(item, config, *, replay_options=DEFAULT_REPLAY_OPTIONS):
    events = kernel.build_calibration_event_block(item.order, item.trade, item.cancel,
        date=item.date, code=item.code, include_preopen_context=True)
    window = kernel._load_open5m_window_cached()
    prepared = build_shared_artifacts(events, required_artifacts={Artifact.LIFECYCLE},
        replay_options=replay_options,
        replay_plan=replay_plan_for_input(events, item, replay_options=replay_options), window_spec=window,
        event_prestate_projected_columns=kernel.PAIR_CANDIDATE_PRESTATE_COLUMNS,
        event_prestate_emitted_legs=kernel.PAIR_CANDIDATE_PRESTATE_LEGS,
        build_pair_stock_context_on_return=False, pair_lifecycle_projection=True, pair_direct_preparation=True)
    return kernel._ParallelCalibrationContext(events=events, event_prestate=prepared.event_prestate,
        lifecycle=prepared.lifecycle, config=config, window=window, date=item.date, code=item.code)


def _shard(index):
    return kernel._run_parallel_calibration_shard(index, 16)


def merge_states(states, context):
    sink = kernel._StreamingCalibrationSummarySink('.', run_id='pure_compute_benchmark',
        date=context.date, code=context.code, config=context.config)
    sink.begin(schema=pa.schema([]), metadata={'date': context.date, 'code': context.code})
    for state in states:
        sink.merge_state(state)
    return dict(sink.finish(stats=None).summary)


def load_reference(args, config):
    from algobench.artifact_io import ObjectPublication
    publication = ObjectPublication('/home/wangly/hdd-store', 'sirui-wangly/wangly', native_control_reads=True)
    receipt, receipt_sha = publication.read_json(args.reference_receipt, with_sha256=True)
    if receipt['date'] != args.date or receipt['candidate_retention_policy'] != 'none':
        raise ValueError('测速需要同日充分统计签收')
    with tempfile.TemporaryDirectory(prefix='kernel-shard-reference-') as directory:
        summary_path = Path(directory)/'summary.parquet'
        publication.stage_verified(receipt['summary_path'], summary_path,
            expected_sha256=receipt['summary_sha256'], maximum_bytes=64*1024**2)
        frame = pd.read_parquet(summary_path)
    selected = frame.loc[frame.code.astype(str).str.zfill(6).eq(args.code)]
    if len(selected) != 1:
        raise ValueError('测速签收缺少唯一股票日')
    row = selected.iloc[0]
    names = ['date', 'code', 'candidate_edge_count', 'sequence_cancel_first_count', 'sequence_replace_first_count']
    names += [name+'__'+suffix for name in config.scale_names
        for suffix in ('median', 'positive_count', 'zero_count', 'missing_count')]
    return {'date': str(row.date), 'code': str(row.code).zfill(6), 'input_identity': row.input_identity,
        'summary_row': row[names].to_dict()}, {'receipt_sha256': receipt_sha,
        'summary_sha256': receipt['summary_sha256'], 'source_revision': receipt['revision']}


def run(args):
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('测速代码版本不符')
    resources = observe_scope_resources()
    scope = Path(resources['scope'])
    config = kernel.load_full_period_calibration_config(args.config)
    marker, reference_identity = load_reference(args, config)
    if (marker['date'], marker['code']) != (args.date, args.code):
        raise ValueError('测速股票日与签收不符')
    args.output_root.mkdir(parents=True, exist_ok=False)
    before_read = _read_cgroup_resource_snapshot(scope, clock=active_monotonic)
    queries = []
    query = kernel.build_calibration_query_plan(args.date, [args.code], include_preopen_context=True)
    items = list(iter_channel_closed_inputs(query, arrow_threads=4,
        telemetry_sink=lambda row: queries.append(asdict(row))))
    if len(items) != 1 or items[0].code != args.code:
        raise ValueError('测速输入缺失')
    raw = items[0]
    item = CodeDayInput(raw.date, raw.code, raw.order, raw.trade, raw.cancel,
        channel_closure_evidence=raw.channel_closure_evidence)
    input_identity = kernel.input_frames_identity(item)
    if getattr(args, 'inspect_input_only', False):
        from dataclasses import replace
        ordered = replace(item, **{name: getattr(item, name).sort_values('seq', kind='stable').reset_index(drop=True)
            for name in ('order', 'trade', 'cancel')})
        sorted_identity = kernel.input_frames_identity(ordered)
        result = dict(status='input-inspection-complete', performance_acceptance_eligible=False,
            business_revision=revision, reference_identity=reference_identity, raw_data_persisted=False,
            input_identity=input_identity, stored_input_identity=marker['input_identity'],
            transport_identity_matches=input_identity == marker['input_identity'],
            native_sorted_identity=sorted_identity, native_sorted_identity_matches=sorted_identity == marker['input_identity'],
            tables={name: dict(rows=len(getattr(item, name)), native_sequence_ordered=getattr(item, name).seq.is_monotonic_increasing,
                dtypes={str(k): str(v) for k, v in getattr(item, name).dtypes.items()}) for name in ('order', 'trade', 'cancel')},
            queries=queries)
        kernel.atomic_write_json(args.output_root/'result.json', result)
        print(json.dumps(result), flush=True)
        return 0
    reference_revision = getattr(args, 'compare_preparation_reference', None)
    if input_identity != marker['input_identity'] and not reference_revision:
        raise ValueError('测速源身份与真实单线程签收不符')
    if sum(row.get('query_count', 1) for row in queries) > 6 or sum(row['bytes_read'] for row in queries) > 384*1024**2:
        raise ValueError('测速取数预算超限')
    after_read = _read_cgroup_resource_snapshot(scope, clock=active_monotonic)
    profiling = getattr(args, 'profile_preparation_only', False)
    reference_context = None
    reference_usage = reference_functions = None
    if reference_revision:
        if not profiling:
            raise ValueError('fresh reference comparison is preparation-only')
        with reference_preparation(reference_revision) as reference_functions:
            reference_context = prepare_context(item, config)
        after_reference = _read_cgroup_resource_snapshot(scope, clock=active_monotonic)
        reference_usage = _resource_usage_delta(after_read, after_reference)
        after_read = after_reference
    profile = cProfile.Profile() if profiling else None
    context = profile.runcall(prepare_context, item, config) if profiling else prepare_context(item, config)
    if reference_context is not None:
        frames = [(name, getattr(reference_context, name), getattr(context, name))
            for name in ('event_prestate', 'lifecycle')]
        frames.append(('events', reference_context.events.frame, context.events.frame))
        for name, reference_frame, actual_frame in frames:
            try:
                pd.testing.assert_frame_equal(reference_frame, actual_frame, check_exact=True)
            except AssertionError:
                columns = sorted(set(reference_frame).symmetric_difference(actual_frame))
                columns += [column for column in reference_frame if column in actual_frame
                    and not reference_frame[column].equals(actual_frame[column])]
                raise ValueError('fresh preparation differs: '+name+' fields='+','.join(columns)) from None
        del reference_context
    observed = observed_replay_lineage(context.event_prestate)
    if not context.event_prestate.attrs.get('szse_replay_accelerated'):
        raise ValueError('测速必须运行实际编译回放')
    after_prepare = _read_cgroup_resource_snapshot(scope, clock=active_monotonic)
    result = {'business_revision': revision, 'scientific_code': scientific_code_identity(),
        'reference_identity': reference_identity,
        'input_identity': marker['input_identity'], 'date': args.date, 'code': args.code,
        'raw_data_persisted': False, 'candidate_rows_persisted': False, 'shards': 16,
        'read_resources': _resource_usage_delta(before_read, after_read),
        'preparation_resources': _resource_usage_delta(after_read, after_prepare),
        'observed_replay': observed, 'queries': queries, 'variants': [], 'passed': False,
        'peak_memory_boundary': '各阶段结束时整个guard的累计峰值',
        'fresh_reference_preparation_exact': reference_revision is not None,
        'reference_functions': reference_functions, 'reference_preparation_resources': reference_usage,
        'stored_reference_input_identity_matches': input_identity == marker['input_identity']}
    if profiling:
        rows = []
        for (filename, line, name), (primitive, calls, own, cumulative, callers) in pstats.Stats(profile).stats.items():
            try:
                filename = str(Path(filename).relative_to(kernel.REPO_ROOT))
            except ValueError:
                filename = Path(filename).name
            rows.append(dict(file=filename, line=line, function=name, primitive_calls=primitive,
                calls=calls, own_seconds=own, cumulative_seconds=cumulative))
        result.update(status='preparation-profile-complete', performance_acceptance_eligible=False,
            preparation_profile=dict(cumulative=sorted(rows, key=lambda r: r['cumulative_seconds'], reverse=True)[:80],
                own=sorted(rows, key=lambda r: r['own_seconds'], reverse=True)[:40]))
        kernel.atomic_write_json(args.output_root/'result.json', result)
        print(json.dumps(dict(status=result['status'], resources=result['preparation_resources'])), flush=True)
        return 0
    kernel._PARALLEL_CALIBRATION_CONTEXT = context
    try:
        for workers in (4, 8, 16):
            before = _read_cgroup_resource_snapshot(scope, clock=active_monotonic)
            with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('fork')) as pool:
                parts = list(pool.map(_shard, range(16)))
            summary = merge_states([part[0] for part in parts], context)
            np.testing.assert_equal(summary, marker['summary_row'])
            usage = _resource_usage_delta(before, _read_cgroup_resource_snapshot(scope, clock=active_monotonic))
            row = {'workers': workers, 'resources': usage, 'summary_exact': True,
                'candidate_edges': summary['candidate_edge_count'],
                'candidates_per_second': summary['candidate_edge_count']/usage['wall_seconds'],
                'summary': summary, 'shard_phases': [part[1] for part in parts]}
            result['variants'].append(row)
            kernel.atomic_write_json(args.output_root/'result.json', result)
            print(json.dumps({'workers': workers, 'resources': usage, 'summary_exact': True}), flush=True)
        result['passed'] = True
        result['total_resources'] = _resource_usage_delta(before_read, _read_cgroup_resource_snapshot(scope, clock=active_monotonic))
        kernel.atomic_write_json(args.output_root/'result.json', result)
    finally:
        kernel._PARALLEL_CALIBRATION_CONTEXT = None
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('config', 'reference-receipt', 'output-root'):
        parser.add_argument('--'+name, type=Path, required=True)
    for name in ('date', 'code', 'expected-revision'):
        parser.add_argument('--'+name, required=True)
    parser.add_argument('--profile-preparation-only', action='store_true')
    parser.add_argument('--inspect-input-only', action='store_true')
    parser.add_argument('--compare-preparation-reference')
    return run(parser.parse_args())


if __name__ == '__main__':
    raise SystemExit(main())
