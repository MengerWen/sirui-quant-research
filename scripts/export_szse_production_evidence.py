"""只导出三日聚合、逐列比较、偏移拟合与运行来源。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import numpy as np
import pandas as pd

import szse_production_common as C
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import write
from export_szse_snapshot_diagnosis import csv as write_csv


def checked(path, expected=None):
    path = Path(path)
    if expected is not None and C.sha(path) != expected:
        raise ValueError('evidence source SHA differs: '+str(path))
    return C.read_receipt(path)


def guard_record(pointer):
    from build_open5m_real_data_calibration_result import resolve_guard_report
    target, value = resolve_guard_report(pointer)
    return dict(path=str(pointer), sha256=C.sha(pointer), manifest_path=str(target),
        manifest_sha256=C.sha(target), **{key: value.get(key) for key in
        ('git_revision', 'exit_code', 'mode', 'termination_reason', 'killed_by_guard',
         'guard_error', 'resource_usage', 'resource_evidence', 'business_command_timing')})


def offset_batches(rows):
    fitted = sorted((row for row in rows if row.get('status') == 'fitted'), key=lambda row: row['offset_ms'])
    groups = []
    for row in fitted:
        if not groups or row['offset_ms']-groups[-1][-1]['offset_ms'] > 40:
            groups.append([])
        groups[-1].append(row)
    labels, batches = {}, []
    for index, group in enumerate(groups):
        values = [row['offset_ms'] for row in group]
        codes = sorted(row['code'] for row in group)
        labels.update({code: index for code in codes})
        batches.append(dict(batch=index, stocks=len(group), first_code=codes[0], last_code=codes[-1],
            median_offset_ms=float(np.median(values)), p10_ms=float(np.quantile(values, .1)),
            p90_ms=float(np.quantile(values, .9))))
    ordered = [labels[row['code']] for row in sorted(fitted, key=lambda row: row['code'])]
    inversions = int(np.count_nonzero(np.diff(ordered) < 0)) if len(ordered) > 1 else 0
    medians = np.asarray([row['median_offset_ms'] for row in batches])
    return dict(fitted_stocks=len(fitted), batches=batches, code_order_backward_transitions=inversions,
        adjacent_batch_step_ms=np.diff(medians).tolist(),
        median_batch_step_ms=float(np.median(np.diff(medians))) if len(medians) > 1 else None)


def category_disagreements(rows):
    groups = defaultdict(dict)
    for row in rows:
        if row.get('valid', True):
            key = (row['column'], row['comparison'], row['coverage'])
            groups[key][row['date']] = row['category']
    return [dict(column=column, comparison=comparison, coverage=coverage,
        days=len(values), categories=values) for (column, comparison, coverage), values in sorted(groups.items())
        if len(values) >= 2 and len(set(values.values())) > 1]


def impact_counts(rows):
    counts = Counter()
    for row in rows:
        if not row.get('valid', True):
            continue
        for inventory in (('all348', 'frozen328') if row['frozen'] else ('all348',)):
            key = (row['date'], row['coverage'], row['comparison'], inventory, row['category'])
            counts[key] += 1
    return [dict(zip(('date', 'coverage', 'comparison', 'inventory', 'category'), key), columns=value)
        for key, value in sorted(counts.items())]


def retire_hot(directory):
    """正式三日证据回读后，释放本任务的测试和编译暂存。"""
    from cleanup_calibration_storage import checked_stat, digest, no_references, verify_row
    root = C.HOT
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        raise ValueError('hot retirement requires wenjie')
    receipt = directory/'hot-retirement.json'
    if not root.exists() and not root.is_symlink():
        if not receipt.exists():
            raise ValueError('hot staging missing without a retirement receipt')
        record = json.loads(receipt.read_text())
        if record.get('status') != 'retired' or record.get('root') != str(root):
            raise ValueError('hot retirement receipt identity differs')
        if any(digest(row['path']) != row['sha256'] for row in record['retained']):
            raise ValueError('retained review changed after hot retirement')
        return record
    if root.is_symlink() or root.resolve() != root or root.stat().st_uid != os.getuid():
        raise ValueError('task hot root identity differs')
    if root.stat().st_dev != Path('/tmp').stat().st_dev:
        raise ValueError('task hot root filesystem differs')
    retained = []
    for day in C.DATES:
        path = C.RUN/f'{day}-review.json.gz'
        if checked(path).get('status') != 'complete':
            raise ValueError('all three days must be accepted before hot retirement')
        retained.append(dict(path=str(path), sha256=digest(path)))
    no_references([root], login_user='wenjie')
    targets, links, directories = [], [], []
    for here, subdirs, files in os.walk(root, followlinks=False):
        here = Path(here)
        directories.append(here)
        for name in [*subdirs, *files]:
            path = here/name
            value = path.lstat()
            if value.st_uid != os.getuid() or value.st_dev != root.stat().st_dev:
                raise ValueError('hot child owner or filesystem differs')
            if stat.S_ISLNK(value.st_mode):
                target = os.readlink(path)
                resolved = (path.parent/target).resolve()
                if not resolved.is_relative_to(root):
                    raise ValueError('hot link leaves task root')
                links.append(dict(path=str(path), target=target))
                if name in subdirs:
                    subdirs.remove(name)
            elif stat.S_ISREG(value.st_mode):
                targets.append(dict(path=str(path), root=str(root), **checked_stat(path, root), sha256=digest(path)))
            elif not stat.S_ISDIR(value.st_mode):
                raise ValueError('unexpected special file in task hot root')
    record = dict(status='prepared', root=str(root), retained=retained, targets=targets, links=links,
        lost_capability='测试夹具和编译缓存原字节；源码、正式股票日数值和运行证据保留')
    write(receipt, record)
    if json.loads(receipt.read_text()) != record:
        raise ValueError('hot retirement receipt readback differs')
    for row in targets:
        verify_row(row)
        Path(row['path']).unlink()
    for row in links:
        path = Path(row['path'])
        if not path.is_symlink() or os.readlink(path) != row['target']:
            raise ValueError('hot link identity changed')
        path.unlink()
    for path in sorted(directories, key=lambda path: len(path.parts), reverse=True):
        path.rmdir()
    if root.exists() or any(digest(row['path']) != row['sha256'] for row in retained):
        raise ValueError('hot retirement postcondition differs')
    record.update(status='retired', removed_logical_bytes=sum(row['bytes'] for row in targets),
        removed_allocated_bytes=sum(row['allocated_bytes'] for row in targets), files=len(targets),
        filesystem='tmpfs; 不计为系统盘或S3配额释放')
    write(receipt, record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, default=C.RUN/'public-evidence')
    parser.add_argument('--retire-hot', action='store_true')
    args = parser.parse_args()
    directory = args.directory.resolve()
    if not directory.is_relative_to(C.RUN.resolve()):
        parser.error('public evidence must stay inside this task result prefix')
    directory.mkdir(parents=True, exist_ok=True)
    columns, frozen, inventory = C.column_inventory()
    contract = C.execution_contract(inventory)
    for day in C.DATES:
        if C.accepted_review(day, contract, columns, frozen) is None:
            raise ValueError('all three accepted day reviews are required')
    all_comparisons, offsets, stock_checks, reviews = [], [], [], []
    certificate = checked(C.RUN/'certification.json.gz')
    if certificate.get('status') != 'passed':
        raise ValueError('complete production/audit certification is required')
    accepted = C.load_records(certificate)
    state = Counter()
    factors = Counter()
    for row in accepted.values():
        for name, proof in row['state_parity'].items():
            if not proof['passed']:
                raise ValueError('state certification contains a failed stock')
            state[name+'_stocks'] += 1
            state[name+'_pre_rows'] += proof['pre_rows']
            state[name+'_post_rows'] += proof['post_rows']
        for name, proof in row['factor_parity'].items():
            if not proof['passed']:
                raise ValueError('factor certification contains a failed stock')
            factors[name+'_stocks'] += 1
    write(directory/'certification.json', dict(stocks=len(accepted), state=dict(state), factors=dict(factors),
        code_revision=certificate['code_revision'], identity=certificate['identity'],
        inputs=certificate['inputs'], audit_reference_sources=certificate['audit_reference_sources'],
        f40_memory_reuse=dict(**{name: sum(row.get('f40_memory_reuse', {}).get(name, 0)
            for row in accepted.values()) for name in ('calls', 'hits', 'misses')},
            max_retained_bytes_per_stock=max(row.get('f40_memory_reuse', {}).get('retained_bytes', 0)
                for row in accepted.values())),
        receipt=dict(path=str(C.RUN/'certification.json.gz'), sha256=C.sha(C.RUN/'certification.json.gz'))))
    for day in C.DATES:
        path = C.RUN/f'{day}-review.json.gz'
        review = checked(path)
        if review.get('status') != 'complete':
            raise ValueError('day review is not complete: '+day)
        source = review['comparison_receipt']
        comparison = checked(source['path'], source['sha256'])
        for row in comparison['records']:
            all_comparisons.append(dict(date=day, valid=review['factor_comparison_valid'], **row))
        for part in review['diagnostics_parts']:
            for row in checked(part['path'], part['sha256'])['records']:
                snapshot = row.get('snapshot') or {}
                fit = snapshot.get('offset_fit') or {}
                if fit:
                    offsets.append(dict(date=day, code=row['code'], board=row['code'][:3], **fit))
                validation = snapshot.get('validation', {}).get('AC', {})
                counts = snapshot.get('counts', {})
                stock_checks.append(dict(date=day, code=row['code'], **row.get('closure', {}),
                    unknown_trade_references=row.get('unknown_trade_references', 0),
                    AC_conservation_violations=validation.get('conservation_violations', 0),
                    **{name: counts.get(name, 0) for name in ('snapshots', 'quiet_snapshots',
                        'AC_quiet_feasible_compared', 'AC_quiet_feasible_equal',
                        'AC_quiet_heldout_offset_compared', 'AC_quiet_heldout_offset_equal')},
                    AC_strict_counts=json.dumps(validation.get('counts', {}), sort_keys=True)))
        public = {name: review[name] for name in ('date', 'code_revision', 'diagnostics_measurements',
            'rules', 'snapshot_boards', 'snapshot_telemetry', 'factor_comparison_valid', 'frozen_mismatch_stocks')}
        public['snapshot_source'] = review.get('snapshot_source')
        public['offset_batch_analysis'] = offset_batches([row for row in offsets if row['date'] == day])
        public['source'] = dict(path=str(path), sha256=C.sha(path))
        factor_source = review['factor_receipt']
        factor = checked(factor_source['path'], factor_source['sha256'])
        public['identity'] = factor['identity']
        public['inputs'] = factor['inputs']
        public['frozen_reference'] = factor['frozen_reference']
        public['cost_estimate'] = factor['cost_estimate']
        public['factor_measurements'] = factor['measurements']
        public['factor_wall_seconds'] = factor['wall_seconds']
        reviews.append(public)
        write(directory/f'{day}-summary.json', public)
    comparisons = pd.DataFrame(all_comparisons)
    comparisons['relative_difference'] = comparisons.relative_difference.map(lambda row: json.dumps(row, sort_keys=True))
    write_csv(directory, 'factor-comparisons', comparisons, float_format='%.17g')
    write_csv(directory, 'offset-fits', offsets, float_format='%.17g')
    write_csv(directory, 'stock-day-checks', stock_checks)
    pd.DataFrame(impact_counts(all_comparisons)).to_csv(directory/'impact-categories.csv', index=False)
    disagreements = category_disagreements(all_comparisons)
    write(directory/'cross-day-category-disagreements.json', dict(records=disagreements,
        unique_columns=sorted({row['column'] for row in disagreements}),
        valid_dates=[row['date'] for row in reviews if row['factor_comparison_valid']]))
    disagreement_table = [dict(column=row['column'], comparison=row['comparison'], coverage=row['coverage'],
        **{day: row['categories'].get(day) for day in C.DATES}) for row in disagreements]
    write_csv(directory, 'cross-day-category-disagreements',
        pd.DataFrame(disagreement_table, columns=['column', 'comparison', 'coverage', *C.DATES]))
    pilot = checked(C.RUN/'pilot.json.gz')
    no_memo_path = C.RUN/'pilot-no-memo.json.gz'
    no_memo = checked(no_memo_path) if no_memo_path.exists() else None
    write(directory/'performance.json', dict(pilot=pilot['measurements'],
        state_performance=pilot['state_performance'], extrapolation=pilot['cost_estimate'],
        no_memo_baseline=dict(measurements=no_memo['measurements'], code_revision=no_memo['code_revision'],
            sha256=C.sha(no_memo_path)) if no_memo is not None else None,
        pilot_revision=pilot['code_revision'], daily=[dict(date=row['date'],
            factors=row['factor_measurements'], factor_wall_seconds=row['factor_wall_seconds'],
            diagnostics=row['diagnostics_measurements']) for row in reviews]))
    guards = {}
    for path in sorted(C.RUN.glob('*.guard.json')):
        guards[path.name] = guard_record(path)
    write(directory/'resources.json', guards)
    from importlib.metadata import version
    from datetime import datetime, timezone
    runtime_manifest = Path('/tmp/wenjie-sse-sequence-audit-deps/runtime_cache.json')
    write(directory/'runtime.json', dict(observed_utc=datetime.now(timezone.utc).isoformat(),
        export_code_revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        python=sys.version, executable=sys.executable,
        packages={name: version(name) for name in ('numpy', 'pandas', 'pyarrow', 'numba', 'llvmlite', 'scipy', 'pytest')},
        shared_runtime_manifest=dict(path=str(runtime_manifest), sha256=C.sha(runtime_manifest))
            if runtime_manifest.exists() else None))
    if args.retire_hot:
        retire_hot(directory)
    write(directory/'delivery-inventory.json', dict(files=[dict(path=path.name, sha256=C.sha(path),
        bytes=path.stat().st_size) for path in sorted(directory.iterdir()) if path.is_file()
        and path.name != 'delivery-inventory.json']))
    print(json.dumps(dict(directory=str(directory), files=len(list(directory.iterdir())),
        disagreement_columns=len({row['column'] for row in disagreements}))), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
