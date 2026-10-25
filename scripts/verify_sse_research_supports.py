"""只回读已签收支持，核对历史对象并归约研究用双 λ42。"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
from pathlib import Path

import numpy as np

from algobench.formal_calibration_quantiles import (
    WeightedSupportRun, merge_equal_stock_days, right_continuous_quantiles,
)
from algobench.artifact_io import ObjectPublication


def response_quantiles(summary, archive):
    """沿用正式股票日等权及右连续 P05，不重新评分或估计核尺度。"""
    output = {}
    for variant in ('px', 'act'):
        runs = []
        for row in summary['structural_records']:
            if row['status'] != 'passed':
                continue
            identity = row['variant_identity'][variant]
            key = row['code'] + '__lambda42_' + variant
            values, weights = archive[key + '__values'], archive[key + '__weights']
            if hashlib.sha256(values.tobytes() + weights.tobytes()).hexdigest() != identity['sha256']:
                raise ValueError('response support differs from its signed inventory')
            runs.append(WeightedSupportRun(values, weights, identity['observations']))
        merged = merge_equal_stock_days(runs)
        if not merged.eligible_observations:
            raise ValueError('response support has no positive observations')
        output[variant] = dict(lambda42=right_continuous_quantiles([merged], [.05])[.05],
            observations=merged.eligible_observations, stocks=len(runs), probability=.05,
            method='combined_own_opp_positive_weighted_p05_v1')
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision', required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('support audit requires the published revision')
    publication = ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie')
    root = Path('/home/wenjie/hdd-store/outputs/sirui')
    reference = root / 'sse-p75-60s-20261025/p75-r14'
    expected = {
        'supports.npz': 'cde800d02d74002df3ba491c1a26b51b2d39f378ba28c036d8c9367c1c40ba6a',
        'f40-facts.tar.zst': 'f86ce9cca84f397d203f6d2a9521df098aa7b89e242225ccbd57fba1f79944ff',
    }
    checks = {}
    for name, sha in expected.items():
        actual = publication.readback_sha256(reference / name)
        if actual != sha:
            raise ValueError('retained P75 reference bytes differ')
        checks[name] = dict(sha256=actual, full_readback=True)
    results = {}
    for run in ('tiny-r01', 'p75-r01'):
        target = root / 'sse-marketability-f26-research-20261025' / run
        summary, sha = publication.read_json(target / 'summary.json', with_sha256=True)
        data = subprocess.check_output(['mc', 'cat', str(target / 'supports.npz').replace(
            '/home/wenjie/hdd-store/', 'quota/wenjie/')], stderr=subprocess.DEVNULL)
        support_sha = hashlib.sha256(data).hexdigest()
        if support_sha != summary['bundle_publication']['support_sha256']:
            raise ValueError('signed research support bytes differ')
        with np.load(io.BytesIO(data), allow_pickle=False) as archive:
            quantiles = response_quantiles(summary, archive)
        results[run] = dict(summary_sha256=sha, support_sha256=support_sha, variants=quantiles)
    print(json.dumps(dict(schema_version='sse-research-support-audit-v1', revision=revision,
        intended_use='engineering_method_research_only', engineering_calibration_runs=0,
        research_factor_evaluations=0, research_support_reductions=4,
        formal_601_days_started=False, formal_factor_production_started=False,
        doris_queries=0, retained_reference=checks, results=results), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
