"""Measure ordered T1 collection with one or two dates sharing sixteen CPU slots."""
import argparse
import json
import os
from pathlib import Path
import threading
from unittest.mock import patch

import _bootstrap  # noqa: F401
import run_open5m_selected_date_calibration as selected
import run_open5m_t1_subset_check as subset
from _open5m_t1_storage import T1StorageBudget
from benchmark_open5m_calibration_v7 import scope_path, pinned_revision
from run_guarded import _read_cgroup_resource_snapshot, _resource_usage_delta
from algobench.durable_control import durable_json

DATES = ('2024-10-08', '2026-03-19')
ROOT = Path(__file__).resolve().parents[1]


def pack(root, day):
    directory = root / 'daily_supports' / ('date=' + day)
    receipt = selected.day_runner.read_artifact_json(directory / 'receipt.json')
    result = selected.day_runner.load_reusable_day_pack(directory / 'day_pack.arrow', directory / 'receipt.json',
        expected_identity={name: receipt[name] for name in selected.day_runner.RESUME_IDENTITY_FIELDS})
    if result is None:
        raise ValueError('pipeline benchmark daily pack failed complete readback')
    return result


def run(args):
    pinned_revision(args.expected_revision)
    campaign = Path('/home/wangly/hdd-store/outputs/sirui/szse-t1-structural-20261026')
    control = Path('/home/wangly/.local/state/sirui') / campaign.name
    scratch = Path('/tmp/wangly-' + campaign.name)
    state = control / ('z2-pipeline-comparison-' + args.run_id)
    state.mkdir(exist_ok=False)
    scope = scope_path()
    results = []
    for concurrency in (1, 2):
        name = f'z2-pipeline-{concurrency}-{args.run_id}'
        output, hot, local = campaign / name, scratch / name, control / name
        if any(path.exists() for path in (output, hot, local)):
            raise FileExistsError('pipeline benchmark requires fresh owned run roots')
        local.mkdir()
        os.environ.update(SIRUI_STRUCTURAL_CHILD_RUNS_IN_SCRATCH='1',
            SIRUI_STRUCTURAL_CPU_SLOT_ROOT=str(local/'slots'),
            SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY='16', SIRUI_STRUCTURAL_DAY_MEMORY_BUDGET_BYTES=str(32*1024**3))
        argv = ['--config', str(ROOT/'因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v8.yaml'),
            '--dates-file', str(ROOT/'因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt'),
            '--expected-dates-sha256', selected.FULL_DATES_SHA256, '--expected-date-count', '601',
            '--output-root', str(output), '--scratch-root', str(hot), '--kernel-bundle', str(args.kernel_bundle),
            '--expected-revision', args.expected_revision, '--progress-path', str(local/'progress.json'),
            '--collection-day-concurrency', str(concurrency), '--collection-only-dates', *DATES,
            '--mode', 'selected-date-calibration']
        trace, samples, lock = [], {}, threading.Lock()
        child, checkpoint = selected._run_child, T1StorageBudget.checkpoint
        def measured_child(**kwargs):
            with lock:
                if 'start' not in samples: samples['start'] = _read_cgroup_resource_snapshot(scope)
                trace.append(dict(date=kwargs['day'], phase='child_start', monotonic=_read_cgroup_resource_snapshot(scope)['monotonic']))
            callback = kwargs.get('source_complete')
            if callback is not None:
                def ready():
                    with lock: trace.append(dict(date=kwargs['day'], phase='source_complete', monotonic=_read_cgroup_resource_snapshot(scope)['monotonic']))
                    callback()
                kwargs['source_complete'] = ready
            return child(**kwargs)
        def measured_checkpoint(budget, rows, **kwargs):
            value = checkpoint(budget, rows, **kwargs)
            if kwargs.get('day'):
                samples['end'] = _read_cgroup_resource_snapshot(scope)
                trace.append(dict(date=kwargs['day'], phase='accepted', monotonic=samples['end']['monotonic']))
            return value
        before = _read_cgroup_resource_snapshot(scope)
        with patch.object(selected, '_run_child', measured_child), patch.object(T1StorageBudget, 'checkpoint', measured_checkpoint):
            if selected.main(argv) != 0: raise RuntimeError('pipeline benchmark collection failed')
        after = _read_cgroup_resource_snapshot(scope)
        for day in DATES:
            suffix = 'r02' if day == '2024-10-08' else 'r01'
            subset.compare_pack(pack(output, day), pack(campaign / f'z1-check-{day}-{suffix}', day))
        summary = selected.day_runner.read_artifact_json(output / 'run_summary.json')
        measured = _resource_usage_delta(samples['start'], samples['end'])
        result = dict(concurrency=concurrency, output_root=str(output), dates=DATES,
            daily_supports_equal=True, stock_days=summary['stock_days'], rows=summary['rows'],
            collection=measured, complete_entrypoint=_resource_usage_delta(before, after), trace=trace,
            collection_boundary='first child launch through last daily capacity receipt; includes publication and readback',
            complete_boundary='full entrypoint including initial full inventory and final daily readback',
            memory_boundary='cumulative guard scope high-water mark',
            stock_days_per_second=summary['stock_days']/measured['wall_seconds'])
        results.append(result)
        durable_json(state/'result.json', dict(revision=args.expected_revision, measurements=results))
        print(json.dumps(result), flush=True)
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--kernel-bundle', type=Path, required=True)
    parser.add_argument('--run-id', choices=('r01', 'r02', 'r03'), required=True)
    raise SystemExit(run(parser.parse_args()))
