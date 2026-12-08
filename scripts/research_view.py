"""Read-only view of one or more local research ledgers (no evaluation dependencies)."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from research.eval_os.index import read_headers


def _metrics(record):
    m = record.get('metrics') or {}
    return m.get('summary', m)


def _text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True).casefold()


def _matches(value, words):
    return not words or any(word.casefold() in _text(value) for word in words)


def _flags(record):
    return [a.get('code', 'unknown') if isinstance(a, dict) else str(a)
            for a in record.get('anomalies', [])]


def aggregate(roots, *, mechanism=(), status=(), source=(), keyword=(), anomaly=()):
    roots = list(dict.fromkeys(Path(root).resolve() for root in roots))
    all_records = [record for root in roots for record in read_headers(root)]
    selected = [r for r in all_records
                if _matches(r.get('mechanism'), mechanism)
                and _matches(r.get('status'), status)
                and _matches(r.get('data_source') or r.get('source') or r.get('data_sources'), source)
                and _matches(r, keyword)
                and _matches(_flags(r), anomaly)]
    experiments = [r for r in selected if r['record_type'] == 'experiment']
    baselines = {}
    for root in roots:
        baseline = root / 'baseline.json'
        if baseline.is_file():
            prior = json.loads(baseline.read_bytes()).get('base_prior_dev_trials')
            new = sum(r.get('trial_count', 0) for r in all_records if r['ledger_root'] == str(root)
                      and r['record_type'] == 'experiment' and not r.get('diagnostic_only'))
            baselines[str(root)] = dict(base_prior_dev_trials=prior, new_dev_trials=new,
                                        cumulative_dev_trials=prior+new if isinstance(prior, int) else None)
    return dict(facts=dict(ledger_roots=[str(root) for root in roots],
                           per_ledger_trial_counts=baselines,
                           total_experiments=sum(r['record_type'] == 'experiment' for r in all_records),
                           total_historical_assets=sum(r['record_type'] == 'historical_asset' for r in all_records),
                           matching_experiments=len(experiments),
                           matching_historical_assets=len(selected)-len(experiments),
                           matching_new_dev_trials=sum(r.get('trial_count', 0) for r in experiments if not r.get('diagnostic_only')),
                           status_counts=dict(Counter(r.get('status') or 'unspecified' for r in experiments)),
                           anomaly_counts=dict(Counter(flag for r in selected for flag in set(_flags(r)))),
                           mechanism_unspecified=sum(not r.get('mechanism') for r in experiments),
                           source_unspecified=sum(not r.get('data_source') for r in experiments)),
                records=selected)


def _format(value):
    if value is None:
        return '-'
    if isinstance(value, float):
        return f'{value:.5g}'
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value).replace('|', '\\|').replace('\n', ' ')


def _be(record):
    m = _metrics(record)
    gate = record.get('gate') or record.get('candidate_gate') or {}
    cost = record.get('cost') or {}
    if 'excess_break_even_bps' in m:
        return m['excess_break_even_bps'], 'recorded'
    for key in ('exec_1d_excess_be_bps', 'open_excess_break_even_bps'):
        if key in gate:
            return gate[key], key
    if isinstance(cost, dict) and isinstance(cost.get('exec_1d_o2o'), dict):
        return cost['exec_1d_o2o'].get('excess_break_even_bps'), 'exec_1d_o2o (legacy)'
    # T2 break_even_bps lacks a uniform guarantee of beta removal; leave unknown.
    return None, 'not recorded unambiguously'


def _flag_detail(record):
    entries = []
    for item in record.get('anomalies', []):
        if not isinstance(item, dict):
            entries.append(str(item))
            continue
        code = item.get('code', 'unknown')
        detail = {k: v for k, v in item.items() if k not in ('code', 'note')}
        entries.append(code + (f" ({', '.join(f'{k}={_format(v)}' for k, v in detail.items())})" if detail else ''))
    return ', '.join(entries)


def markdown(view):
    facts = view['facts']
    lines = ['# Research ledger (read-only)', '', '## Facts', '',
             *[f'- {k}: {_format(v)}' for k, v in facts.items()], '',
             '| ID | Type | Status | Mechanism | Source | Sample dates | Excess BE bps (basis) | Anomalies |',
             '|---|---|---|---|---|---|---|---|']
    for r in view['records']:
        dates = r.get('sample_dates') or {}
        sample = f"{dates.get('start')} – {dates.get('end')} (n={dates.get('n')})" if dates else r.get('sample_period')
        value, basis = _be(r)
        fields = (r.get('card_id') or r.get('asset_id'), r['record_type'], r.get('status'),
                  r.get('mechanism'), r.get('data_source') or r.get('source'), sample,
                  f'{_format(value)} ({basis})', _flag_detail(r))
        lines.append('| ' + ' | '.join(map(_format, fields)) + ' |')
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('roots', nargs='+', help='ledger root(s); no files are created')
    for option in ('mechanism', 'status', 'source', 'keyword', 'anomaly'):
        parser.add_argument('--' + option, action='append', default=[],
                            help='case-insensitive substring; repeat for OR, different filters AND')
    parser.add_argument('--format', choices=('markdown', 'json'), default='markdown')
    args = parser.parse_args(argv)
    view = aggregate(args.roots, mechanism=args.mechanism, status=args.status, source=args.source,
                     keyword=args.keyword, anomaly=args.anomaly)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    print(json.dumps(view, ensure_ascii=False, allow_nan=False, indent=2) if args.format == 'json' else markdown(view))


if __name__ == '__main__':
    main()
