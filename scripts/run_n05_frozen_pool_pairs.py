"""Evaluate frozen B0 and enhanced scores on the same effective index constituents."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from hashlib import sha256
import json
import lzma
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from scipy.stats import rankdata

from algobench.durable_control import durable_json
from algobench.factor_candidates_batch1c import lagged_float_a_market_cap
from algobench.ml.contracts import logical_hash
from algobench.ml.open5m_330_evaluation import select_quantile_group
from algobench.ml.szse344_comparison_metrics import holm, paired_hac
from baseline_fill_inputs import LABEL_FIELDS
from cleanup_s3_retired_trials import client
from freeze_n05_membership import INDEXES, SCHEMA, csi2000_calendar, expand
from replay_baseline_d2e_fills import Inputs, ROOT, STAGES, publish, scope_sample
from report_szse344_d19 import INDUSTRY_SHA, REFERENCE as SZ_INDUSTRY, industry_for_days
from run_baseline_g2_comparison import D24, read_g2
from run_factor_model_comparison import read_test_predictions
from run_intraday_r05_attribution import signed_frame, signed_json
from sse340_evaluation import bind
from sse340_model_inputs import REFERENCE as SH_INDUSTRY


MARKETS = {'wenjie': 'XSHG', 'wangly': 'XSHE'}
REGISTRATIONS = {'wenjie': '9adb0fe811eb11590ff49e3ed26741ecc09b8e00f4aa6cbf1a654c3e0fcd42be',
                 'wangly': 'f321b99d03d16b509b833c393ef64957b60da0c6ce78cf9f4ff8726a9c55810c'}
EVIDENCE = ROOT / 'reports/2026-11/2026-11-16-factor-evaluation-and-strategy-comparison-evidence'
HORIZONS = ('morning', 'close')
PHASE_ENDS = ('2025-09-30', '2026-06-30', '2026-10-30')
DIMENSIONS = ('coverage', 'cap', 'industry', 'liquidity')
METRICS = ('ic', 'rank', 'top5_bp')
MIN_CROSS_SECTION = 20
N05_VERSION = 'n05-p1-v1'


def verify_frame(frame, keys, dates, column):
    if (frame.duplicated(keys).any() or sorted(frame.date.unique()) != dates
            or not frame.code.str.fullmatch(r'\d{6}').all()
            or frame[column].dtype != np.float64 or not np.isfinite(frame[column]).all()):
        raise ValueError(f'Invalid frozen prediction frame: {column}')


def input_membership(path, expected):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError('Frozen roster source SHA differs')
    value = json.loads(lzma.decompress(raw))
    dates, reference = csi2000_calendar()
    if value['schema'] != SCHEMA or value['dates'] != dates or value['indexes'] != INDEXES:
        raise ValueError('Frozen roster schema or calendar differs')
    pools = {pool: expand(value['effective_sets'][pool], dates) for pool in INDEXES}
    if pools['csi2000'] != reference:
        raise ValueError('CSI 2000 changed from R01')
    return dates, pools


def model_inputs(inputs, dates, pool):
    development = dates[:308]
    test = dates[308:]
    ordered = [dates[:308], dates[308:484], dates[484:]]
    if tuple(part[-1] for part in ordered) != PHASE_ENDS:
        raise ValueError('R01 historical segment endpoints differ')
    if inputs.identity['registry_sha256'] != REGISTRATIONS[inputs.account]:
        raise ValueError('R01 B0 registration SHA mismatch')
    b0 = {}
    for horizon in HORIZONS:
        parts = [inputs.predictions(horizon, stage, pool) for stage in STAGES]
        for part, expected in zip(parts, ordered, strict=True):
            verify_frame(part, ['date', 'code'], expected, 'ensemble')
        b0[horizon] = pd.concat(parts, ignore_index=True).rename(columns={'ensemble': 'b0'})
    if inputs.account == 'wenjie':
        source = json.loads((EVIDENCE / 'sse-model-ledger.json').read_bytes())['model']
        if (source['status'] != 'complete' or source['version_id'] != 'SSE+'
                or source['oof_days'] != 308 or source['test_days'] != 258):
            raise ValueError('SSE+ registration differs')
        candidate = inputs.read(source['scores'])
        identity = source
    else:
        d24_raw = D24.read_bytes()
        candidate_oof, receipts = read_g2(inputs, json.loads(d24_raw), development)
        first, source, *_ = (EVIDENCE / 'g2-model-readback.jsonl').read_bytes().splitlines()
        identity = json.loads(source)
        frozen = signed_json(identity['frozen']['path'], identity['frozen']['sha256'])
        test_source = signed_json(identity['test']['path'], identity['test']['sha256'])
        observed = {(r['horizon'], r['segment']): r['prediction'] for r in json.loads(first)['test_rows']}
        declared = {(r['horizon'], r['segment']): r['prediction'] for r in test_source['rows']}
        if identity['version_id'] != 'G2' or observed != declared:
            raise ValueError('G2 test objects differ from readback')
        candidate_test = read_test_predictions(test_source, dates=test, read_frame=inputs.read,
                                               expected_frozen_hash=logical_hash(frozen),
                                               frozen_models=frozen['models'])
        candidate = pd.concat([candidate_oof, candidate_test], ignore_index=True)
        identity.update(oof_receipt_sha256=sha256(d24_raw).hexdigest(), oof_objects=len(receipts))
    if set(candidate.horizon) != set(HORIZONS):
        raise ValueError('Unexpected enhanced horizon')
    scored = {}
    for horizon, base in b0.items():
        new = candidate.loc[candidate.horizon.eq(horizon), ['date', 'code', 'score']]
        verify_frame(new, ['date', 'code'], dates, 'score')
        merged = base.merge(new.rename(columns={'score': 'enhanced'}), on=['date', 'code'],
                            how='outer', validate='one_to_one')
        scored[horizon] = merged
    return scored, identity


def controls(inputs, dates, pool):
    fields = ['date', 'code', 'close', 'volume', 'circulation_a']
    def reference(record):
        if inputs.account == 'wenjie':
            return inputs.read(record, columns=fields)
        part = inputs.read(record, columns=[*fields, 'market'])
        return part.loc[part.market.eq('szse'), fields]

    records = [row for month, row in sorted(inputs.reference_records.items())
               if '2024-01' <= month <= dates[-1][:7]]
    raw = pd.concat(pool.map(reference, records), ignore_index=True)
    raw.date = raw.date.astype(str).str[:10]
    for field in fields[2:]:
        raw[field] = pd.to_numeric(raw[field], errors='coerce')
    wide = raw.set_index(['date', 'code'], verify_integrity=True).unstack('code').reindex(inputs.dates)
    cap = lagged_float_a_market_cap(wide)
    turnover = (wide.close * wide.volume).where(wide.close.gt(0) & wide.volume.ge(0))
    liquidity = turnover.shift(1).rolling(20, min_periods=15).median()
    reader = SimpleNamespace(read_json=signed_json, sources=SimpleNamespace(read_frame=inputs.read))
    industry, stamps = bind(industry_for_days, REFERENCE=SH_INDUSTRY if inputs.account == 'wenjie'
                            else SZ_INDUSTRY, w5=SimpleNamespace(v4=reader))(dates)
    return cap, liquidity, industry, stamps


def coverage_history(scores, dates):
    morning, close = (scores[h].dropna(subset=['b0']).set_index(['date', 'code']).b0 for h in HORIZONS)
    both = morning.index.intersection(close.index).to_frame(index=False)
    present = both.assign(present=True).pivot(index='date', columns='code', values='present')
    return present.reindex(dates).fillna(False).astype(np.int8).shift(1).rolling(20).sum()


def terciles(values):
    valid = values.where(np.isfinite(values) & values.gt(0))
    rank = valid.rank(pct=True, method='average')
    return pd.cut(rank, [0., 1/3, 2/3, 1.], labels=['low', 'middle', 'high']).astype(
        'string').fillna('unknown')


def roster_for_day(day, membership, exposure, history, market):
    flags = {pool: {code[:6] for code in members[day] if code.endswith('.' + market)}
             for pool, members in membership.items()}
    names = pd.Index(sorted(set().union(*flags.values())), name='code')
    roster = pd.DataFrame({pool: names.isin(codes) for pool, codes in flags.items()}, index=names)
    cap, liquidity, industries, stamps = exposure
    roster['cap'] = terciles(cap.loc[day].reindex(names))
    roster['liquidity'] = terciles(liquidity.loc[day].reindex(names))
    industry = industries[day].reindex(names).astype('string').fillna('unknown')
    roster['industry'] = industry.mask(industry.str.strip().eq(''), 'unknown')
    counts = history.loc[day].reindex(names)
    is_warmup = pd.isna(history.loc[day]).all()
    if not is_warmup:
        counts = counts.fillna(0)
    roster['b0_both_prior20'] = counts.astype('Int8')
    roster['coverage'] = np.select([counts.ge(16), counts.gt(0), counts.eq(0)],
                                   ['old_covered', 'thin', 'zero'], default='warmup')
    roster['industry_asof'] = stamps[day]
    roster['date'] = day
    return roster


def signed_labels(inputs, day, horizon):
    records = inputs.labels[day]
    fields = [field for field in LABEL_FIELDS if field in
              ('date', 'code', 'horizon', 'selection_eligible', 'mid_return', 'exclusion_reason')]
    table = inputs.read(records[horizon], columns=fields)
    if (not table.date.eq(day).all() or not table.horizon.eq(horizon).all()
            or table.code.duplicated().any() or not table.selection_eligible.isin([True, False]).all()):
        raise ValueError(f'Invalid registered labels: {day}/{horizon}')
    return table.set_index('code')


def standardize(values):
    if np.ptp(values) == 0:
        return None
    centered = values - values.mean()
    scale = np.sqrt(np.mean(centered ** 2))
    return centered / scale if scale > 0 else None


def quality(scores, target):
    if len(target) < MIN_CROSS_SECTION:
        return {metric: None for metric in METRICS}, None
    score = standardize(scores)
    outcome = standardize(target)
    if score is None or outcome is None:
        return {metric: None for metric in METRICS}, None
    contributions = standardize(rankdata(scores)) * standardize(rankdata(target))
    selected = select_quantile_group(scores, quantile=.05, tail='top').members
    return dict(ic=float(np.mean(score * outcome)), rank=float(contributions.mean()),
                top5_bp=float((target[selected].mean() - target.mean()) * 1e4)), contributions


def evaluate_cross_section(frame):
    b0 = np.isfinite(frame.b0.to_numpy(float))
    enhanced = np.isfinite(frame.enhanced.to_numpy(float))
    target = frame.target.to_numpy(float)
    label = np.isfinite(target)
    joint = b0 & enhanced
    paired = joint & label
    scores = (frame.b0.to_numpy(float), frame.enhanced.to_numpy(float))
    row = dict(members=len(frame), b0=int(b0.sum()), enhanced=int(enhanced.sum()),
               joint=int(joint.sum()), label=int(label.sum()), b0_label=int((b0 & label).sum()),
               enhanced_label=int((enhanced & label).sum()), paired=int(paired.sum()))
    values, contributions = {}, []
    for name, score, supported in zip(('b0', 'enhanced'), scores, (b0, enhanced), strict=True):
        common, terms = quality(score[paired], target[paired])
        own_subset = supported & label
        own = common if np.array_equal(own_subset, paired) else quality(score[own_subset], target[own_subset])[0]
        contributions.append(terms)
        for metric in METRICS:
            values[f'own_{metric}_{name}'] = own[metric]
            values[f'pair_{metric}_{name}'] = common[metric]
    return row | values, frame.loc[paired, list(DIMENSIONS)], contributions


def day_results(day, labels, score_days, roster):
    rows = []
    for horizon, target in zip(HORIZONS, labels, strict=True):
        scores = score_days[horizon][day]
        have_b0 = set(scores.index[scores.b0.notna()])
        if have_b0 != set(target.index[target.selection_eligible]):
            raise ValueError(f'B0 and signed label universe differ: {day}/{horizon}')
        outcomes = target.mid_return.reindex(roster.index)
        outcomes = pd.to_numeric(outcomes, errors='raise').rename('target')
        frame = roster.join(scores[['b0', 'enhanced']]).join(outcomes)
        roster[f'{horizon}_b0'] = frame.b0.notna()
        roster[f'{horizon}_enhanced'] = frame.enhanced.notna()
        roster[f'{horizon}_label'] = np.isfinite(frame.target.to_numpy(float))
        reason = target.exclusion_reason.reindex(frame.index).astype('string').fillna('outside_signed_universe')
        reason = reason.mask(reason.str.len().eq(0), 'signed_exclusion_or_unavailable')
        roster[f'{horizon}_b0_status'] = reason.mask(frame.b0.notna(), 'scored')
        for pool in INDEXES:
            part = frame.loc[frame[pool]]
            main, paired, terms = evaluate_cross_section(part)
            common = dict(date=day, pool=pool, horizon=horizon)
            rows.append(common | dict(dimension='all', group='all') | main)
            for dimension in DIMENSIONS:
                indices = paired.groupby(dimension, observed=True).indices
                dimension_rows = []
                for group, subset in part.groupby(dimension, observed=True, sort=True):
                    segment, _, _ = evaluate_cross_section(subset)
                    positions = indices.get(group, [])
                    for name, vector in zip(('b0', 'enhanced'), terms, strict=True):
                        segment[f'rank_share_{name}'] = (float(vector[positions].sum() / len(paired))
                                                         if vector is not None else None)
                    segment['weight'] = len(positions) / len(paired) if len(paired) else None
                    row = common | dict(dimension=dimension, group=group) | segment
                    dimension_rows.append(row)
                for name in ('b0', 'enhanced'):
                    total = main[f'pair_rank_{name}']
                    if total is not None and not np.isclose(
                            sum(row[f'rank_share_{name}'] for row in dimension_rows), total, atol=1e-12):
                        raise ValueError('Rank contributions do not reconcile')
                if sum(row['members'] for row in dimension_rows) != main['members']:
                    raise ValueError('Stratum member counts do not reconcile')
                rows.extend(dimension_rows)
    return rows


def index_audit(daily, dates):
    keys = ['pool', 'horizon', 'dimension', 'group', 'date']
    if daily.duplicated(keys).any():
        raise ValueError('Duplicate daily result')
    main = daily.loc[daily.dimension.eq('all')]
    for _, group in main.groupby(['pool', 'horizon']):
        if sorted(group.date) != dates:
            raise ValueError('Missing pool evaluation day')
    if (main.paired.gt(main.joint).any() or main.joint.gt(main.b0).any()
            or main.joint.gt(main.enhanced).any() or main.b0.gt(main.members).any()
            or main.enhanced.gt(main.members).any()):
        raise ValueError('Invalid coverage denominator hierarchy')


def mean(values):
    return float(values.mean()) if values.notna().any() else None


def summarize(daily, dates):
    periods = {'all': dates, 'oof': dates[:308], 'test_seen': dates[308:484], 'test_unseen': dates[484:]}
    count_fields = ['members', 'b0', 'enhanced', 'joint', 'label', 'b0_label', 'enhanced_label', 'paired']
    result = []
    for (pool, horizon, dimension, name), frame in daily.groupby(['pool', 'horizon', 'dimension', 'group']):
        indexed = frame.set_index('date')
        for period, calendar in periods.items():
            sample = indexed.reindex(calendar)
            if sample.members.notna().sum() == 0:
                continue
            totals = sample[count_fields].sum().astype(int).to_dict()
            row = dict(pool=pool, horizon=horizon, dimension=dimension, group=name, period=period,
                       days=len(calendar), member_days=int(sample.members.notna().sum()), **totals)
            for metric in METRICS:
                before, after = sample[f'pair_{metric}_b0'], sample[f'pair_{metric}_enhanced']
                common = before.notna() & after.notna()
                stats = paired_hac(before, after, lags=(5,))
                lag = stats['lags'].get('5', {})
                radius = 1.96 * lag['se'] if lag.get('se') is not None else None
                row[metric] = dict(b0=mean(before[common]), enhanced=mean(after[common]), n=stats['n'],
                                   own_b0=mean(sample[f'own_{metric}_b0']),
                                   own_enhanced=mean(sample[f'own_{metric}_enhanced']),
                                   delta=stats['mean'], p=lag.get('p_normal'),
                                   ci95=[stats['mean']-radius, stats['mean']+radius] if radius is not None else None,
                                   b0_ci95=level_ci(before.where(common)),
                                   enhanced_ci95=level_ci(after.where(common)))
            result.append(row)
    for period in periods:
        group = [row for row in result if row['dimension'] == 'all' and row['period'] == period]
        for metric in ('rank', 'top5_bp'):
            adjusted = holm({(row['pool'], row['horizon']): row[metric]['p'] for row in group})
            for row in group:
                row[metric]['holm_p_within_market_period'] = adjusted[row['pool'], row['horizon']]
    return result


def level_ci(values):
    stats = paired_hac(np.zeros(len(values)), values, lags=(5,))
    lag = stats['lags'].get('5', {})
    if lag.get('se') is None:
        return None
    return [stats['mean']-1.96*lag['se'], stats['mean']+1.96*lag['se']]


def cross_pool(daily, dates):
    """Split the gap versus CSI 2000 into composition, within-group, and exclusive groups."""
    main = daily.loc[daily.dimension.eq('all')]
    periods = {'all': dates, 'oof': dates[:308], 'test_seen': dates[308:484], 'test_unseen': dates[484:]}
    output = []
    for horizon, rows in main.groupby('horizon'):
        for pool in sorted(INDEXES.keys() - {'csi2000'}):
            for period, calendar in periods.items():
                eligible = rows.loc[rows.date.isin(calendar)].pivot(index='date', columns='pool',
                    values=['pair_rank_b0', 'pair_rank_enhanced'])
                available = eligible.loc[:, (slice(None), [pool, 'csi2000'])].dropna().index
                if not len(available):
                    continue
                relevant = daily.loc[daily.date.isin(available) & daily.horizon.eq(horizon)
                    & daily.pool.isin([pool, 'csi2000']) & daily.dimension.ne('all')]
                for dimension, group in relevant.groupby('dimension'):
                    sums = group.groupby(['pool', 'group'])[
                        ['weight', 'rank_share_b0', 'rank_share_enhanced']].sum().unstack('pool', fill_value=0.)
                    weight = sums['weight'].reindex(columns=[pool, 'csi2000'], fill_value=0.).fillna(0.) / len(available)
                    for metric in ('b0', 'enhanced', 'delta'):
                        terms = sums['rank_share_b0' if metric == 'b0' else 'rank_share_enhanced'].reindex(
                            columns=weight.columns, fill_value=0.).fillna(0.) / len(available)
                        if metric == 'delta':
                            terms -= sums.rank_share_b0.reindex(columns=weight.columns, fill_value=0.).fillna(0.) / len(available)
                        common = weight[pool].gt(0) & weight.csi2000.gt(0)
                        level = terms.loc[common] / weight.loc[common]
                        mix = ((weight[pool]-weight.csi2000)[common] * level.mean(axis=1)).sum()
                        within = ((level[pool]-level.csi2000) * weight.loc[common].mean(axis=1)).sum()
                        exclusive = (terms[pool]-terms.csi2000)[~common].sum()
                        gap = (terms[pool]-terms.csi2000).sum()
                        source = eligible.loc[available]
                        left = source['pair_rank_b0' if metric == 'b0' else 'pair_rank_enhanced']
                        expected = (left[pool] - left.csi2000).mean()
                        if metric == 'delta':
                            old = source['pair_rank_b0']
                            expected -= (old[pool] - old.csi2000).mean()
                        if not np.isclose(mix + within + exclusive, expected, atol=1e-12):
                            raise ValueError('Cross-pool attribution does not reconcile')
                        output.append(dict(pool=pool, reference='csi2000', horizon=horizon, period=period,
                            dimension=dimension, metric=metric, days=len(available), gap=float(gap),
                            composition=float(mix), within=float(within), exclusive=float(exclusive)))
    return output


def run(args):
    started = time.monotonic()
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    dates, membership = input_membership(args.membership, args.membership_sha)
    account = Path.home().name
    exchange = MARKETS[account]
    stage = args.work
    stage.mkdir(exist_ok=True)
    checkpoint = stage / 'roster.parquet'
    inputs = Inputs(account, stage)
    objects = client(account)
    inputs.read = partial(signed_frame, objects=objects)
    receipt = dict(version=N05_VERSION, exchange=exchange, revision=subprocess.check_output(
        ['git', 'rev-parse', 'HEAD'], text=True).strip(), python=sys.executable,
        pandas=pd.__version__, arrow=pa.__version__, source=inputs.identity,
        membership_sha256=args.membership_sha, workers=args.workers, phases={})
    execution = {key: receipt[key] for key in ('version', 'exchange', 'revision', 'membership_sha256', 'source')}
    execution_path = stage / 'execution.json'
    if execution_path.exists():
        if json.loads(execution_path.read_bytes()) != execution:
            raise ValueError('Existing work directory belongs to another execution')
    else:
        durable_json(execution_path, execution)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        scores, receipt['model'] = model_inputs(inputs, dates, pool)
        receipt['phases']['scores_seconds'] = time.monotonic() - started
        print(json.dumps(dict(stage='signed_scores', seconds=receipt['phases']['scores_seconds'])), flush=True)
        split = {h: {day: part.set_index('code') for day, part in frame.groupby('date', sort=False)}
                 for h, frame in scores.items()}
        exposure = controls(inputs, dates, pool)
        history = coverage_history(scores, dates)
        receipt['source']['industry_sha256'] = INDUSTRY_SHA
        receipt['phases']['controls_seconds'] = time.monotonic() - started - receipt['phases']['scores_seconds']
        daily_parts = []
        roster_parts = []
        for month in sorted({day[:7] for day in dates}):
            month_days = [day for day in dates if day.startswith(month)]
            roster_path = stage / f'roster-{month}.parquet'
            daily_path = stage / f'daily-{month}.parquet'
            receipt_path = stage / f'month-{month}.json'
            paths = (roster_path, daily_path)
            roster_parts.append(roster_path)
            if receipt_path.exists():
                expected = json.loads(receipt_path.read_bytes())
                if expected != {path.name: sha256(path.read_bytes()).hexdigest() for path in paths}:
                    raise ValueError(f'Local monthly checkpoint SHA differs: {month}')
                daily_parts.append(pd.read_parquet(daily_path))
                print(json.dumps(dict(stage='reused_month', month=month)), flush=True)
                continue
            jobs = [(day, horizon) for day in month_days for horizon in HORIZONS]
            labels = dict(zip(jobs, pool.map(lambda pair: signed_labels(inputs, *pair), jobs), strict=True))
            roster_rows, daily_rows = [], []
            for day in month_days:
                roster = roster_for_day(day, membership, exposure, history, exchange)
                daily_rows.extend(day_results(day, [labels[day, h] for h in HORIZONS], split, roster))
                roster_rows.append(roster.reset_index())
            roster_table = pd.concat(roster_rows, ignore_index=True)
            daily_table = pd.DataFrame(daily_rows)
            index_audit(daily_table, month_days)
            for path, table in zip(paths, (roster_table, daily_table), strict=True):
                table.to_parquet(path, compression='zstd', index=False)
            durable_json(receipt_path, {path.name: sha256(path.read_bytes()).hexdigest() for path in paths})
            daily_parts.append(daily_table)
            print(json.dumps(dict(stage='daily_metrics', month=month, seconds=time.monotonic()-started)),
                  flush=True)
    daily = pd.concat(daily_parts, ignore_index=True)
    index_audit(daily, dates)
    schema = pq.ParquetFile(roster_parts[0]).schema_arrow
    with pq.ParquetWriter(checkpoint, schema, compression='zstd') as writer:
        for path in roster_parts:
            writer.write_table(pq.ParquetFile(path).read().cast(schema))
    roster = pq.ParquetFile(checkpoint)
    daily_path = stage / 'daily.parquet'
    daily.to_parquet(daily_path, compression='zstd', index=False)
    receipt['daily_rows'] = len(daily)
    receipt['roster_rows'] = roster.metadata.num_rows
    receipt['summary'] = summarize(daily, dates)
    receipt['decomposition'] = cross_pool(daily, dates)
    receipt['resources'] = scope_sample()
    receipt['wall_seconds_through_aggregation'] = time.monotonic() - started
    if args.output:
        retained = [checkpoint, daily_path]
        if account == 'wangly':
            retained.append(args.membership)
        receipt['objects'] = [publish(path, args.output / path.name, objects) for path in retained]
    summary = stage / 'summary.json'
    summary.write_text(json.dumps(receipt, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    if args.output:
        print(json.dumps(publish(summary, args.output / summary.name, objects)), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--membership', type=Path, required=True)
    parser.add_argument('--membership-sha', required=True)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--workers', type=int, choices=range(1, 9), default=4)
    run(parser.parse_args())


if __name__ == '__main__':
    main()
