"""Compare published full-precision factor evaluations on matched definitions."""
from __future__ import annotations

import argparse
import base64
from collections import Counter
import csv
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import time

import numpy as np

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / '因子/algobench/src'))
from algobench.formal_raw_bank_evaluation import mean_uncertainty


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def clean(value):
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, np.generic):
        return clean(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def stats(values):
    x = np.asarray(values, dtype=float)
    x = x[np.isfinite(x)]
    s = mean_uncertainty(x, nw_lag=1)
    mean, se = s['mean'], s['newey_west_standard_error']
    t = mean / se if np.isfinite(se) and se > 0 else np.nan
    return dict(mean=mean, nw_se=se, nw_t=t, n=len(x),
                ci_low=mean - 1.96 * se, ci_high=mean + 1.96 * se,
                p_two_sided=math.erfc(abs(t) / math.sqrt(2)) if np.isfinite(t) else np.nan)


def load_page(root, day, inputs):
    path = root / 'content/daily' / (day + '.show.html')
    raw = path.read_bytes()
    match = re.search(r'<script[^>]*id="report-gzip"[^>]*>(.*?)</script>', raw.decode('utf-8'), re.S)
    payload = gzip.decompress(base64.b64decode(match.group(1)))
    inputs.append(dict(path=str(path), bytes=len(raw), sha256=digest(raw), payload_sha256=digest(payload)))
    return json.loads(payload)


def asset(root, directory, meta, inputs):
    definition = meta.get('definition_key', meta['factor_id'].split('__')[0])
    path = root / 'content/assets' / directory / 'factors' / (definition + '__' + meta['projection'] + '.js')
    raw = path.read_bytes()
    source = raw.decode('utf-8')
    assert source.startswith('window.rawbankFactorLoaded(') and source.strip().endswith(');')
    args = json.loads('[' + source[source.index('(') + 1:source.rindex(')')] + ']')
    assert args[0] == definition + '__' + meta['projection']
    value = json.loads(gzip.decompress(base64.b64decode(args[1])))
    assert value['metadata']['factor_id'] == meta['factor_id']
    inputs.append(dict(path=str(path), bytes=len(raw), sha256=digest(raw)))
    return value


def main(root, output):
    start, cpu_start = time.perf_counter(), time.process_time()
    inputs = []
    old = load_page(root, '2026-09-16', inputs)
    new = load_page(root, '2026-10-18', inputs)
    for key in ['dates', 'periods', 'label', 'label_contract', 'statistics_schema']:
        assert old[key] == new[key], key
    assert [(v['date'], v['rows'], v['valid_labels']) for v in old['label_alignment']] == [
        (v['date'], v['rows'], v['valid_labels']) for v in new['label_alignment']]
    assert len(old['dates']) == 601 and len(old['periods']) == 44
    by_id = {f['metadata']['factor_id']: f for f in old['factors']}
    matched = [f for f in new['factors'] if f['metadata']['source'] == 'old']
    assert len(matched) == 256 and len({f['metadata']['original_column'] for f in matched}) == 256
    dates = np.asarray(old['dates'])
    rows, cases, joint_hashes, paired_rank_series, paired_spread_series = [], {}, [], [], []
    validation = Counter()
    for nf in matched:
        nm = nf['metadata']
        of = by_id[nm['original_column']]
        o = asset(root, 'raw-bank-2026-09-16', of['metadata'], inputs)
        n = asset(root, new['asset_directory'], nm, inputs)
        for f, page in [(o, of), (n, nf)]:
            assert f['distribution'] == page['distribution']
            assert all(f['periods'][p][k] == page['periods'][p][k] for p in range(44) for k in ['ic', 'spread'])
            assert len(f['daily_ic']) == len(f['daily_spread']) == len(f['daily_health']) == 601
            for key, count in [('ic', 2), ('spread', 3)]:
                daily = np.asarray(f['daily_' + key], dtype=float)
                for p in range(4):
                    period = old['periods'][p]
                    mask = (dates >= period['start']) & (dates <= period['end'])
                    for j in range(count):
                        computed = stats(daily[mask, j])
                        ref = f['periods'][p][key][j]
                        np.testing.assert_allclose(computed['mean'], np.nan if ref[0] is None else ref[0], atol=2e-15, rtol=1e-11)
                        np.testing.assert_allclose(computed['nw_se'], np.nan if ref[2] is None else ref[2], atol=2e-15, rtol=1e-11)
                        assert computed['n'] == ref[4]
                        validation['daily_to_page_statistics_checks'] += 1
        oi, ni = [np.asarray(f['daily_ic'], dtype=float) for f in [o, n]]
        os, ns = [np.asarray(f['daily_spread'], dtype=float) for f in [o, n]]
        oh, nh = [np.asarray(f['daily_health'], dtype=float) for f in [o, n]]
        validation['same_total_pair_count_columns'] += o['distribution']['pairs'] == n['distribution']['pairs']
        validation['same_daily_pair_count_columns'] += np.array_equal(oh[:, 3], nh[:, 3])
        rank_sign = np.sign(o['periods'][0]['ic'][1][0])
        spread_sign = np.sign(o['periods'][0]['spread'][0][0] or 0)
        rank_difference = rank_sign * (ni[:, 1] - oi[:, 1])
        spread_difference = spread_sign * (ns[:, 0] - os[:, 0])
        paired_rank_series.append(rank_difference)
        paired_spread_series.append(spread_difference)
        joint_hashes.append(digest(np.nan_to_num(np.column_stack([oi, ni, os, ns]), nan=9.9e99).tobytes()))
        for p in range(4):
            period = old['periods'][p]
            mask = (dates >= period['start']) & (dates <= period['end'])
            row = dict(factor=nm['definition_key'], side=nm['projection'], layer=nm['layer'], period=period['id'],
                       old_pair_count=o['distribution']['pairs'], new_pair_count=n['distribution']['pairs'],
                       pair_count_changed_days=int(np.sum(oh[:, 3] != nh[:, 3])))
            for label, key, j, a, b in [('rank', 'ic', 1, oi, ni), ('pearson', 'ic', 0, oi, ni),
                                      ('g10', 'spread', 0, os, ns), ('g40', 'spread', 1, os, ns), ('g20pct', 'spread', 2, os, ns)]:
                ost, nst = o['periods'][p][key][j], n['periods'][p][key][j]
                row.update({label + '_old': ost[0], label + '_new': nst[0], label + '_old_t': ost[3], label + '_new_t': nst[3],
                            label + '_old_n': ost[4], label + '_new_n': nst[4],
                            label + '_abs_delta': abs(nst[0]) - abs(ost[0]) if ost[0] is not None and nst[0] is not None else np.nan})
                sign = np.sign(o['periods'][0][key][j][0] or 0)
                result = stats(sign * (b[mask, j] - a[mask, j]))
                row.update({label + '_paired_' + k: v for k, v in result.items()})
            rows.append(row)
        key = nm['definition_key'] + '__' + nm['projection']
        if key in {'f100_maker_depletion_refill__sell', 'f99_maker_refresh__sell',
                   'f123_algo_refill_100ms__sell', 'f124_algo_refill_500ms__sell',
                   'f125_algo_refill_1000ms__sell', 'f63_algo_passive_neartouch__sell',
                   'f72_algo_aggressive__buy', 'f72_algo_aggressive__sell',
                   'f82_algo_same_book_frontloaded__buy', 'f82_algo_same_book_frontloaded__sell'}:
            cases[key] = dict(old=o['periods'][:4], new=n['periods'][:4],
                              old_diagnostics=o['details']['group_diagnostics'][:4],
                              new_diagnostics=n['details']['group_diagnostics'][:4])
    full = [r for r in rows if r['period'] == 'full']
    for r in rows:
        for label in ['rank', 'pearson', 'g10', 'g40', 'g20pct']:
            p = r[label + '_paired_p_two_sided']
            r[label + '_paired_p_bonferroni_256'] = min(1., p * 256) if math.isfinite(p) else np.nan

    def aggregate(records):
        out = {}
        for label in ['rank', 'pearson', 'g10', 'g40', 'g20pct']:
            a = np.asarray([r[label + '_old'] for r in records], dtype=float)
            b = np.asarray([r[label + '_new'] for r in records], dtype=float)
            delta = abs(b) - abs(a)
            common = np.isfinite(a) & np.isfinite(b)
            out[label] = dict(old_mean_abs=np.nanmean(abs(a[common])), new_mean_abs=np.nanmean(abs(b[common])),
                old_median_abs=np.nanmedian(abs(a[common])), new_median_abs=np.nanmedian(abs(b[common])),
                old_finite=int(np.isfinite(a).sum()), new_finite=int(np.isfinite(b).sum()),
                improved=int(np.sum(delta > 1e-12)), worsened=int(np.sum(delta < -1e-12)),
                unchanged=int(np.sum(abs(delta) <= 1e-12)), both_finite=int(np.sum(np.isfinite(delta))),
                sign_flips=int(np.sum(a * b < 0)),
                old_abs_t_ge2=sum(r[label + '_old_t'] is not None and abs(r[label + '_old_t']) >= 2 for r in records),
                new_abs_t_ge2=sum(r[label + '_new_t'] is not None and abs(r[label + '_new_t']) >= 2 for r in records),
                paired_raw_improvements=sum(r[label + '_paired_nw_t'] >= 1.96 for r in records),
                paired_raw_deteriorations=sum(r[label + '_paired_nw_t'] <= -1.96 for r in records),
                paired_bonferroni_improvements=sum(r[label + '_paired_p_bonferroni_256'] < .05 and r[label + '_paired_mean'] > 0 for r in records),
                paired_bonferroni_deteriorations=sum(r[label + '_paired_p_bonferroni_256'] < .05 and r[label + '_paired_mean'] < 0 for r in records))
        return out

    top_old = sorted(full, key=lambda r: abs(r['rank_old']), reverse=True)[:20]
    added = {}
    for source in ['phase', 'depth']:
        fs = [f for f in new['factors'] if f['metadata']['source'] == source]
        added[source] = dict(columns=len(fs), rank_abs_t_ge2=sum(abs(f['periods'][0]['ic'][1][3]) >= 2 for f in fs),
            g10_abs_t_ge2=sum(f['periods'][0]['spread'][0][3] is not None and abs(f['periods'][0]['spread'][0][3]) >= 2 for f in fs),
            best_rank=[dict(factor=f['metadata']['definition_key'], side=f['metadata']['projection'], periods=f['periods'][:4]) for f in sorted(fs, key=lambda f: abs(f['periods'][0]['ic'][1][0]), reverse=True)[:3]])
    unique_indexes = [joint_hashes.index(h) for h in dict.fromkeys(joint_hashes)]
    rank_matrix = np.asarray(paired_rank_series)
    spread_matrix = np.asarray(paired_spread_series)
    summary = dict(schema='matched-factor-performance-comparison-v1', dates=601, columns=256,
        same_label_and_date_contract=True, validation=dict(validation), full=aggregate(full),
        annual={old['periods'][p]['id']: aggregate([r for r in rows if r['period'] == old['periods'][p]['id']]) for p in range(1, 4)},
        by_layer={layer: aggregate([r for r in full if r['layer'] == layer]) for layer in sorted({r['layer'] for r in full})},
        by_side={side: aggregate([r for r in full if r['side'] == side]) for side in ['buy', 'sell']},
        old_top20=aggregate(top_old), old_top20_names=[r['factor'] + '__' + r['side'] for r in top_old],
        aggregate_old_oriented_daily_rank_delta=stats(np.nanmean(rank_matrix, axis=0)),
        aggregate_old_oriented_daily_g10_delta=stats(np.nanmean(spread_matrix, axis=0)),
        jointly_unique_statistical_series=len(unique_indexes), unique_series_full=aggregate([full[i] for i in unique_indexes]),
        added=added,
        removed=[dict(factor=f['metadata']['factor_id'], diagnostic=f['diagnostic'], rank=f['periods'][0]['ic'][1][0])
                 for f in old['factors'] if f['metadata']['factor_id'] not in {n['metadata']['original_column'] for n in matched}],
        strongest_rank_improvements=sorted(full, key=lambda r: r['rank_abs_delta'], reverse=True)[:12],
        strongest_rank_deteriorations=sorted(full, key=lambda r: r['rank_abs_delta'])[:12],
        execution=dict(wall_seconds=time.perf_counter() - start, cpu_seconds=time.process_time() - cpu_start,
                       input_bytes=sum(v['bytes'] for v in inputs), input_files=len(inputs)))
    output.mkdir(parents=True, exist_ok=True)
    for name, value in [('summary.json', summary), ('input-manifest.json', inputs)]:
        (output / name).write_text(json.dumps(clean(value), ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    (output / 'factor-details.json.gz').write_bytes(gzip.compress(
        json.dumps(clean(cases), ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8'), mtime=0))
    with (output / 'matched-performance.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(clean(rows))
    print(json.dumps(clean({k: summary[k] for k in ['validation', 'full', 'aggregate_old_oriented_daily_rank_delta',
          'aggregate_old_oriented_daily_g10_delta', 'jointly_unique_statistical_series', 'execution']}), ensure_ascii=True))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--dashboard', type=Path, required=True)
    args = parser.parse_args()
    main(args.dashboard, Path(__file__).resolve().parent)
