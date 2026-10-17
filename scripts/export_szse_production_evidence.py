"""只导出三日聚合、逐列比较、偏移拟合与运行来源。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

import numpy as np
import pandas as pd

import szse_production_common as C
from sse_stage1_common import write


def checked(path, expected=None):
    path = Path(path)
    if expected is not None and C.sha(path) != expected:
        raise ValueError('evidence source SHA differs: '+str(path))
    return C.read_receipt(path)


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
        for inventory in (('all348', 'frozen328') if row['frozen'] else ('all348',)):
            key = (row['date'], row['coverage'], row['comparison'], inventory, row['category'])
            counts[key] += 1
    return [dict(zip(('date', 'coverage', 'comparison', 'inventory', 'category'), key), columns=value)
        for key, value in sorted(counts.items())]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, default=C.RUN/'public-evidence')
    args = parser.parse_args()
    directory = args.directory.resolve()
    if not directory.is_relative_to(C.RUN.resolve()):
        parser.error('public evidence must stay inside this task result prefix')
    directory.mkdir(parents=True, exist_ok=True)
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
        code_revision=certificate['code_revision'], audit_reference_sources=certificate['audit_reference_sources'],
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
                stock_checks.append(dict(date=day, code=row['code'], **row.get('closure', {}),
                    unknown_trade_references=row.get('unknown_trade_references', 0),
                    AC_conservation_violations=validation.get('conservation_violations', 0),
                    AC_strict_counts=json.dumps(validation.get('counts', {}), sort_keys=True)))
        public = {name: review[name] for name in ('date', 'code_revision', 'diagnostics_measurements',
            'rules', 'snapshot_boards', 'snapshot_telemetry', 'factor_comparison_valid', 'frozen_mismatch_stocks')}
        public['offset_batch_analysis'] = offset_batches([row for row in offsets if row['date'] == day])
        public['source'] = dict(path=str(path), sha256=C.sha(path))
        factor_source = review['factor_receipt']
        factor = checked(factor_source['path'], factor_source['sha256'])
        public['frozen_reference'] = factor['frozen_reference']
        public['cost_estimate'] = factor['cost_estimate']
        public['factor_measurements'] = factor['measurements']
        reviews.append(public)
        write(directory/f'{day}-summary.json', public)
    comparisons = pd.DataFrame(all_comparisons)
    comparisons['relative_difference'] = comparisons.relative_difference.map(lambda row: json.dumps(row, sort_keys=True))
    comparisons.to_csv(directory/'factor-comparisons.csv.gz', index=False, float_format='%.17g')
    pd.DataFrame(offsets).to_csv(directory/'offset-fits.csv.gz', index=False, float_format='%.17g')
    pd.DataFrame(stock_checks).to_csv(directory/'stock-day-checks.csv.gz', index=False)
    pd.DataFrame(impact_counts(all_comparisons)).to_csv(directory/'impact-categories.csv', index=False)
    disagreements = category_disagreements(all_comparisons)
    write(directory/'cross-day-category-disagreements.json', dict(records=disagreements,
        unique_columns=sorted({row['column'] for row in disagreements}),
        valid_dates=[row['date'] for row in reviews if row['factor_comparison_valid']]))
    pilot = checked(C.RUN/'pilot.json.gz')
    write(directory/'performance.json', dict(pilot=pilot['measurements'],
        state_performance=pilot['state_performance'], extrapolation=pilot['cost_estimate'],
        pilot_revision=pilot['code_revision'], daily=[dict(date=row['date'],
            factors=row['factor_measurements'], diagnostics=row['diagnostics_measurements']) for row in reviews]))
    guards = {}
    for path in sorted(C.RUN.glob('*.guard.json')):
        value = json.loads(path.read_text())
        guards[path.name] = dict(path=str(path), sha256=C.sha(path), **{key: value.get(key) for key in
            ('git_revision', 'exit_code', 'killed_by_guard', 'guard_error', 'resource_usage', 'business_command_timing')})
    write(directory/'resources.json', guards)
    write(directory/'delivery-inventory.json', dict(files=[dict(path=path.name, sha256=C.sha(path),
        bytes=path.stat().st_size) for path in sorted(directory.iterdir()) if path.is_file()
        and path.name != 'delivery-inventory.json']))
    print(json.dumps(dict(directory=str(directory), files=len(list(directory.iterdir())),
        disagreement_columns=len({row['column'] for row in disagreements}))), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
