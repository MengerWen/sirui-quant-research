"""从股票日计时日志保存已完成分层的外推贡献，不读取逐订单数据。"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


def summarize(log, guard):
    source = ROOT/'reports/2026-10/2026-10-16-sse-visible-factor-evidence/G0-difference.json.gz'
    baseline = json.loads(gzip.decompress(source.read_bytes()))
    allowed = {r['code'] for r in baseline['records'] if r['status'] == 'complete'}
    activity = ROOT/'reports/2026-10/2026-10-16-sse-factor-error-evidence/Z-stock-day-counts.csv'
    ranked = pd.read_csv(activity, dtype={'code':str})
    ranked = ranked.loc[ranked.code.isin(allowed)].sort_values(['N','code'])
    strata = []
    for group in np.array_split(np.arange(len(ranked)), 16):
        rows = ranked.iloc[group]
        code = rows.iloc[len(rows)//2].code
        if '000725' in set(rows.code):
            code = '000725'
        strata.append(dict(code=code, stocks=len(rows)))
    log_bytes = gzip.decompress(log.read_bytes()) if log.suffix == '.gz' else log.read_bytes()
    records = [json.loads(line) for line in log_bytes.decode('utf8').splitlines()
               if line.startswith('{"code"')]
    completed, construction = {}, {}
    for r in records:
        if r['stage'] == 'scoring_complete':
            completed.setdefault(r['code'], {})[str(r['version'])] = r
        elif r['stage'] == 'policy_construction':
            construction.setdefault(r['code'], {})[str(r['version'])] = r['seconds']
    dual = [dict(s, versions=completed[s['code']]) for s in strata
            if set(completed.get(s['code'], {})) == {'1','2'}]
    contributions = {str(v):sum(r['versions'][str(v)]['engine_seconds']*r['stocks']/16
                               for r in dual) for v in (1,2)}
    return dict(schema='visible-g1-completed-strata-speed-gate-v1',
        status='stopped_one_hour' if sum(contributions.values()) > 3600 else 'inconclusive',
        code_revision=guard['git_revision'], full_day_stocks=len(ranked), cpu_budget=16,
        output_columns_per_completed_version=270,
        completed_dual_version_stock_days=len(dual), strata=strata,
        completed=dual, incomplete_codes=[s['code'] for s in strata if s['code'] not in {d['code'] for d in dual}],
        completed_strata_contributions_seconds=contributions,
        full_day_estimate_partial_sum_seconds=sum(contributions.values()),
        estimate_formula='sum(completed stratum representative v1/v2 engine_seconds * stratum_stocks)/16',
        estimate_scope='分层外推中的已完成层贡献；不是全市场实测时间下界。未完成层和所有引擎外成本取0。',
        heavy_stock_weight_note='000725位于未完成层；本次超时判定不包含该层贡献',
        policy_construction_seconds=construction,
        log_sha256=hashlib.sha256(log_bytes).hexdigest(),
        universe_receipt_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        activity_sha256=hashlib.sha256(activity.read_bytes()).hexdigest(),
        member_truth_acceptance=False, perturbation_acceptance=False,
        full_day_difference_computed=False, new_queries=0, persisted_detail_rows=0)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--log',type=Path,required=True)
    p.add_argument('--guard',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args()
    value=summarize(args.log,json.loads(args.guard.read_text()))
    args.output.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    assert json.loads(args.output.read_text(encoding='utf8')) == value
    print(json.dumps({k:value[k] for k in ('status','completed_dual_version_stock_days',
        'completed_strata_contributions_seconds','full_day_estimate_partial_sum_seconds')}))


if __name__ == '__main__':
    main()
