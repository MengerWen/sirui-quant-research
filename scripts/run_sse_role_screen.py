"""读取签收窄面板，调用本地 C++ 截面计算，再按冻结日历汇总。"""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
import gzip
from hashlib import file_digest, sha256
import json
from pathlib import Path
import struct
import subprocess

import _bootstrap
import numpy as np
import pandas as pd

from algobench.ml.baseline_fill_rules import BUY_FEE, SELL_FEE, ExitSlice, Position
from algobench.ml.contracts import logical_hash
from algobench.ml.szse344_comparison import _moment_products, _pearson_from_moments
from algobench.ml.szse344_comparison_metrics import holm, paired_hac
from baseline_base_sources import FACTOR_SOURCE
from candidate_diagnostic_statistics import finite_spearman
from run_sse_candidate_diagnostics import merged_returns


ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / 'configs/p3a_sse_candidate_roles_v1.csv'
EVIDENCE = ROOT / 'reports/2026-11/2026-11-27-sse-44fam-role-decoupling-evidence'
START, END = '2024-07-01', '2026-10-30'
HORIZONS = ['morning', 'close', 't1', 't2', 't3', 'close_minus_morning', 'scheduled_exit_failure']
BUDGETS = [1, 2.5, 5]
END_EXCLUSIVE_NS = pd.Timestamp(END, tz='Asia/Shanghai').value + 86_400_000_000_000
ATLAS = {
    'wangly': '45df020040a9ed778ec9a54bc80d3af563a1a47477de55c30bd3904ceeeda737',
    'wenjie': '4d78eb238034e7cc5fd3750189749c5fee2c7ace0a312b450e01289ea36e219d',
}


def load_catalog():
    with CATALOG.open(encoding='utf-8', newline='') as stream:
        return {row['variant_id']: row for row in csv.DictReader(stream)}


def file_sha(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def check_inputs(directory, catalog):
    evidence = json.loads((EVIDENCE / 'extension-dedup.json').read_bytes())
    raw = (directory / 'inputs.json').read_bytes()
    complete = (directory / 'complete.json').read_bytes()
    if (sha256(raw).hexdigest() != evidence['inputs']['sha256']
            or sha256(complete).hexdigest() != evidence['completion']['sha256']):
        raise ValueError('冻结对象 SHA-256 不一致')
    frozen = json.loads(raw)
    scheme = frozen['scheme'].copy()
    identity = scheme.pop('input_hash')
    if not (logical_hash(scheme) == identity == evidence['input_hash']
            == json.loads(complete)['input_hash'] == frozen['probe']['input_hash']):
        raise ValueError('冻结输入逻辑指纹不一致')
    retained = set(scheme['dedup']['retained'])
    removed = {pair['candidate']: pair['representative'] for pair in scheme['dedup']['removed']}
    if (len(retained) != 144 or len(removed) != 21 or set(catalog) != retained | removed.keys()
            or retained & removed.keys()):
        raise ValueError('冻结去重名单与 165 列目录不一致')
    for variant, row in catalog.items():
        if (row['sse_ext_status'] != ('retained' if variant in retained else 'removed')
                or row['sse_ext_dedup_peer'] != removed.get(variant, '')
                or row['sse_ext_inputs_sha256'] != evidence['inputs']['sha256']):
            raise ValueError('目录签收列与冻结去重不一致：' + variant)
    return frozen


def read_panel(path, keys):
    data = pd.read_parquet(path)
    data['date'] = data.date.astype(str).str[:10]
    if 'code' in keys:
        data['code'] = data.code.astype(str).str.split('.').str[0].str.zfill(6)
    return data.loc[data.date.between(START, END)].set_index(keys, verify_integrity=True).sort_index()


def prepare_labels(raw, carries):
    keys = ['date', 'horizon', 'code']
    late = carries.terminal_stamp.ge(END_EXCLUSIVE_NS) | carries.exit_stamp.map(
        lambda stamps: any(int(stamp) >= END_EXCLUSIVE_NS for stamp in stamps))
    censored = pd.MultiIndex.from_frame(carries.loc[late & carries.side.eq('long'), keys])
    mature_carries = carries.loc[~late]
    labels = merged_returns(raw, mature_carries)
    values = raw.set_index(keys, verify_integrity=True)
    entry = values.long_entry_fraction
    valued = entry.gt(0) & values.long_exit_fraction.gt(0)
    sell = pd.Series(0., index=values.index)
    sell.loc[valued] = (entry[valued] * values.long_exit_fraction[valued]
                        * values.long_exit_price[valued] / values.long_entry_price[valued])
    exit_failed = (entry > 0) & (values.long_exit_fraction < 1)
    for row in mature_carries.loc[mature_carries.side.eq('long')].itertuples(index=False):
        slices = [ExitSlice(int(t), float(q), float(p)) for t, q, p in zip(
            row.exit_stamp, row.exit_fraction, row.exit_price, strict=True)]
        lot = Position('long', row.entry_fraction, row.entry_price, 1 - row.realized_fraction,
                       slices, row.terminal, row.terminal_stamp, row.terminal_price)
        key = (row.date, row.horizon, row.code)
        if key in sell.index:
            _, sell.loc[key] = lot.turnover()
    labels = labels.set_index(keys, verify_integrity=True)
    labels['net'] = labels.label - BUY_FEE * entry - SELL_FEE * sell
    labels['exit_failed'] = exit_failed.astype(float)
    labels['censored_after_cutoff'] = labels.index.isin(censored)
    labels.loc[labels['censored_after_cutoff'], ['label', 'net']] = np.nan
    return labels.unstack('horizon')


def forward_labels(quotes, dates, maturity_groups, action_rows):
    """按交易日移位。没有报价、停牌和跨折成熟留缺失。"""
    close = quotes.close.where(quotes.close.gt(0) & quotes.volume.gt(0)).unstack('code')
    close = close.reindex(dates)
    events = defaultdict(dict)
    for row in action_rows:
        day = row['ex_date'][:10]
        if day <= END:
            events[row['order_book_id'][:6]][day] = row['ex_cum_factor']
    for code in close:
        if code in events:
            factor = pd.Series(events[code], dtype=float).sort_index()
            close[code] *= factor.reindex(dates, method='ffill').fillna(1.)
    group = pd.Series(maturity_groups, index=dates)
    result = {}
    for horizon in (1, 2, 3):
        end = close.shift(-horizon)
        returns = end.div(close).sub(1.).where(group.eq(group.shift(-horizon)), axis=0)
        result[f't{horizon}'] = returns.stack()
    return result


def read_atlases(directory, dates):
    market, raw = {}, {}
    for owner, expected in ATLAS.items():
        path = directory / f'sse-{owner}-atlas.json.gz'
        if file_sha(path) != expected:
            raise ValueError(f'签收单因子归约 SHA-256 不一致：{owner}')
        with gzip.open(path, 'rt', encoding='utf-8') as stream:
            atlas = json.load(stream)
        if atlas['dates'] != dates or atlas['account'] != owner:
            raise ValueError(f'签收单因子归约日历不一致：{owner}')
        for variant, record in atlas['variants'].items():
            if record['kind'] == 'market':
                a = [row[0] for row in record['results']['morning']['daily']]
                b = [row[0] for row in record['results']['close']['daily']]
                if not np.array_equal(a, b):
                    raise ValueError('市场状态跨周期不一致：' + variant)
                market[variant] = np.asarray(a, dtype=float)
            else:
                raw[variant] = record
    return market, raw


def read_prices(directory, dates, groups):
    path = directory / 'quotes.parquet'
    if not path.is_file():
        return {}, pd.DataFrame()
    import lzma

    manifest = json.loads((FACTOR_SOURCE.parent / 'manifest.json').read_bytes())
    record, = (item for item in manifest['files'] if item['path'] == FACTOR_SOURCE.name)
    if file_sha(FACTOR_SOURCE) != record['sha256']:
        raise ValueError('复权事件源 SHA-256 不一致')
    with lzma.open(FACTOR_SOURCE, 'rt', encoding='utf-8') as stream:
        actions = json.load(stream)
    if actions['cutoff'] != END:
        raise ValueError('复权事件截止日不一致')
    quotes = read_panel(path, ['date', 'code'])
    forward = forward_labels(quotes, dates, groups, actions['events'])
    one_day = forward_labels(quotes, dates, ['all'] * len(dates), actions['events'])['t1']
    lag = one_day.unstack('code').reindex(dates).shift(2).stack()
    lag_cap = (quotes.close * quotes.circulation_a).where(quotes.close.gt(0)
        & quotes.circulation_a.gt(0)).unstack('code').reindex(dates).shift(1).stack()
    return forward, pd.DataFrame({'previous_return': lag, 'prior_cap': lag_cap})


def make_panel(directory, scratch, labels, cross, controls, catalog, dates):
    frames = []
    for filename in ('wangly-stock.parquet', 'wenjie-stock.parquet', 'categorical.parquet'):
        path = directory / filename
        if path.is_file():
            frames.append(read_panel(path, ['date', 'code']).reindex(labels.index))
    industry_map = directory / 'industry-map.parquet'
    industry = (read_panel(industry_map, ['date', 'code']).industry.reindex(labels.index)
                if industry_map.is_file() else pd.Series(index=labels.index, dtype='object'))
    industry_values = directory / 'industry.parquet'
    if industry_values.is_file() and industry_map.is_file():
        by_industry = read_panel(industry_values, ['date', 'industry'])
        by_industry.index = pd.MultiIndex.from_arrays(
            [by_industry.index.get_level_values('date'), by_industry.index.get_level_values('industry').astype(str)])
        key = pd.MultiIndex.from_arrays([labels.index.get_level_values('date'), industry.astype('string')])
        frames.append(by_industry.reindex(key).set_axis(labels.index))
    factors = pd.concat(frames, axis=1, verify_integrity=True)
    if not set(factors.columns) <= set(catalog):
        raise ValueError('有候选列未在目录登记')
    expanded = {}
    identity = []
    for variant in catalog:
        if variant not in factors:
            continue
        values = factors[variant]
        if catalog[variant]['type'] == 'categorical':
            for level in sorted(values.dropna().astype(str).unique()):
                identity.append((variant, level))
                expanded[len(identity) - 1] = values.astype('string').eq(level).to_numpy(
                    dtype=float, na_value=np.nan)
        else:
            identity.append((variant, ''))
            expanded[len(identity) - 1] = values.to_numpy(dtype=float, na_value=np.nan)
    base_columns = [labels[key].to_numpy() for key in [
        ('score', 'morning'), ('score', 'close'), ('label', 'morning'), ('net', 'morning'),
        ('label', 'close'), ('net', 'close')]]
    for h in ['t1', 't2', 't3']:
        arr = cross[h].reindex(labels.index).to_numpy() if h in cross else np.full(len(labels), np.nan)
        base_columns.append(arr)
    base_columns.append((labels[('net', 'close')] - labels[('net', 'morning')]).to_numpy())
    base_columns.append(labels[('exit_failed', 'close')].to_numpy())
    aligned_controls = controls.reindex(index=labels.index, columns=['prior_cap', 'previous_return'])
    industry_codes = pd.Series(pd.Categorical(industry).codes.astype(float), index=industry.index)
    industry_codes = industry_codes.where(industry.notna())
    base_columns.extend([*aligned_controls.to_numpy().T, industry_codes.to_numpy()])
    matrix = np.asarray([*base_columns, *expanded.values()], dtype='<f8')
    groups = labels.groupby(level='date', sort=True).indices
    path = scratch / 'role-screen.bin'
    with path.open('wb') as stream:
        stream.write(struct.pack('<II', len(dates), len(matrix)))
        stream.write(bytes(bool(level) for _, level in identity))
        for date in dates:
            positions = groups[date]
            stream.write(struct.pack('<I', len(positions)))
            np.ascontiguousarray(matrix[:, positions]).tofile(stream)
    expanded_frame = pd.DataFrame(expanded, index=labels.index, copy=False)
    return path, identity, expanded_frame


def metric_stats(series):
    values = series.to_numpy(dtype=float)
    hac = paired_hac(np.zeros(len(values)), values, lags=(5,))
    finite = values[np.isfinite(values)]
    if not len(finite):
        return dict(days=0, mean=None, p=None, es5=None, drawdown=None)
    es = np.sort(finite)[:max(1, int(np.ceil(.05 * len(finite))))].mean()
    total = np.r_[0., np.cumsum(finite)]
    return dict(days=len(finite), mean=float(finite.mean()), p=hac['lags'].get('5', {}).get('p_normal'),
                es5=float(es), drawdown=float(np.min(total - np.maximum.accumulate(total))))


def add_market(daily, states, periods, dates, marker):
    rows = []
    for (h, budget, metric), base in daily.loc[daily.variant.eq(marker)].groupby(
            ['horizon', 'budget', 'metric'], sort=False, observed=True):
        values = base.set_index('day').value.reindex(range(len(dates)))
        unit = metric.removeprefix('b0_')
        for variant, state in states.items():
            state = pd.Series(state)
            window = state.shift(1).rolling(60, min_periods=20)
            low, high = window.quantile(.25), window.quantile(.75)
            for direction, drop in [(1, state.lt(low)), (-1, state.gt(high))]:
                comparable = state.notna() & low.notna() & high.notna() & values.notna()
                for segment, positions in periods.items():
                    active = comparable.iloc[positions]
                    veto = drop.iloc[positions] & active
                    count = active.sum()
                    if not count or not 0 < veto.sum() < count:
                        continue
                    original = values.iloc[positions].where(active)
                    gated = original.mask(veto, 0.)
                    random_expected = original * (1 - veto.sum() / count)
                    measures = {f'market_gate_{unit}': gated,
                                f'market_gate_ref_{unit}': random_expected,
                                f'market_gate_delta_{unit}': gated - random_expected}
                    for name, data in measures.items():
                        rows.append(dict(variant_id=variant, level='', horizon=HORIZONS[h],
                            budget=BUDGETS[budget], direction=direction, segment=segment, metric=name,
                            veto_days=int(veto.sum()), **metric_stats(data)))
    return rows


def summarize(daily, identity, market, atlas_raw, dates, periods, catalog, censored_dates=()):
    marker = len(identity) + 14
    reference = daily.loc[(daily.variant == marker) & (daily.horizon == 1)
                          & daily.metric.eq('b0_net')]
    baseline_by_budget = {
        budget: group.set_index('day').value.reindex(range(len(dates)))
        for budget, group in reference.groupby('budget', sort=False)
    }
    output = []
    for key, group in daily.groupby(['variant', 'horizon', 'metric', 'budget', 'direction'],
                                   sort=False, observed=True):
        encoded, horizon, metric, budget, direction = key
        variant, level = identity[encoded] if encoded < len(identity) else ('B0', '')
        array = group.set_index('day').value.reindex(range(len(dates)))
        joint = metric == 'top_gross' and horizon in (2, 3, 4)
        baseline = baseline_by_budget[budget] if joint else None
        for segment, positions in periods.items():
            part = array.iloc[positions]
            row = dict(variant_id=variant, level=level, horizon=HORIZONS[horizon],
                       budget=BUDGETS[budget] if budget >= 0 else None,
                       direction=direction, segment=segment, metric=metric, **metric_stats(part))
            if joint:
                net = (1 + part) * (1 - SELL_FEE) - (1 + BUY_FEE)
                b0 = baseline.iloc[positions]
                common = net.notna() & b0.notna()
                rho, n = finite_spearman(net, b0)
                row.update(cross_close_net_proxy_mean=metric_stats(net)['mean'],
                           corr_b0_intraday_net=rho if np.isfinite(rho) else None, common_pnl_days=n,
                           both_loss_fraction=float((net[common].lt(0) & b0[common].lt(0)).mean())
                           if n else None)
            output.append(row)
    output.extend(add_market(daily, market, periods, dates, marker))
    for variant, record in atlas_raw.items():
        if record['kind'] not in ('stock', 'industry'):
            continue
        for h in ('morning', 'close'):
            if h not in record['results']:
                continue
            values = pd.Series([row[1] for row in record['results'][h]['daily']])
            values.loc[[i for i, day in enumerate(dates) if day in censored_dates]] = np.nan
            for segment, positions in periods.items():
                output.append(dict(variant_id=variant, level='', horizon=h, budget=None, direction=0,
                    segment=segment, metric='signed_original_rank_ic', **metric_stats(values.iloc[positions])))
    for row in output:
        row['initial_role'] = catalog.get(row['variant_id'], {}).get('role_for_first_trial', '')
    return output


def recommendations(results, catalog, maximum):
    oof = [r for r in results if r['segment'] == 'oof' and r['days'] >= 100]
    stock_oof = [r for r in oof if catalog.get(r['variant_id'], {}).get('scope') == 'stock']
    tests = {
        'main': [r for r in stock_oof if r['metric'] == 'controlled_pic' and r['horizon'] in ('morning', 'close')],
        'cross': [r for r in stock_oof if r['metric'] == 'controlled_pic' and r['horizon'] in ('t1', 't3')],
        'gate': [r for r in oof if r['metric'] in ('gate_delta_net', 'market_gate_delta_net')],
        'exit': [r for r in stock_oof if r['metric'] == 'exit_head_rank_ic'],
    }
    passed = defaultdict(dict)
    candidates = defaultdict(list)
    for role, rows in tests.items():
        adjusted = holm({index: r['p'] for index, r in enumerate(rows)})
        for index, row in enumerate(rows):
            p = adjusted[index]
            if p is None:
                continue
            row['oof_holm_p'] = p
            variant = row['variant_id']
            candidates[variant].append(dict(role=role, adjusted_p=p, horizon=row['horizon'],
                                           budget=row['budget'], mean=row['mean']))
            if p < .05 and (role != 'gate' or row['mean'] > 0):
                previous = passed[variant].get(role)
                if previous is None or p < previous['oof_holm_p']:
                    passed[variant][role] = row
    output = []
    for variant, item in catalog.items():
        provisionally = list(passed[variant])
        corr = maximum.get(variant)
        stock = item['scope'] == 'stock'
        rejected = stock and corr is not None and corr['abs_r'] >= .95
        confirmed = provisionally if not stock or corr is not None and not rejected else []
        if provisionally and stock and corr is None:
            route = '留待旧列去重'
        elif candidates[variant]:
            route = 'OOF 未过线'
        else:
            route = '可检验覆盖不足'
        if item['role_for_first_trial'] == 'control' and not provisionally:
            route = '仅作控制项'
        if rejected:
            route = '旧列强相关复核'
        if confirmed:
            route = '兼职' if len(confirmed) > 1 else (
                '留班' if confirmed[0] == item['role_for_first_trial'] else '转学')
        provisional_route = ''
        if provisionally:
            provisional_route = '兼职' if len(provisionally) > 1 else (
                '留班' if provisionally[0] == item['role_for_first_trial'] else '转学')
        output.append(dict(variant_id=variant, scope=item['scope'], type=item['type'],
            initial_role=item['role_for_first_trial'], provisional_oof_roles=provisionally,
            provisional_route=provisional_route, recommended_roles=confirmed, route=route,
            max_abs_corr_340=corr,
            signals=sorted(candidates[variant], key=lambda r: r['adjusted_p'])[:3]))
    return output


def maximum_correlations(path, factors, identity, catalog, frozen, dates):
    """按相同股票日计算所有成对 Pearson 矩，逐列记录有效分母。"""
    names = frozen['source']['columns'][:340]
    if len(names) != 340 or len(set(names)) != 340:
        raise ValueError('旧栏的冻结身份不同')
    stock = [i for i, (name, _) in enumerate(identity) if catalog[name]['scope'] == 'stock']
    source = read_panel(path, ['date', 'code'])
    if list(source.columns) != names:
        raise ValueError('旧栏输入必须按冻结顺序提供 340 列')
    index = factors.index.get_level_values('date').isin(dates)
    joined = source.reindex(factors.index[index]).join(factors.loc[index, stock])
    if joined.index.get_level_values('date').nunique() != len(dates):
        raise ValueError('旧栏与 OOF 日历不一致')
    values = joined.to_numpy(dtype=float)
    positions = np.arange(340, values.shape[1])
    totals = np.zeros((6, len(positions), values.shape[1]))
    for start in range(0, len(values), 8192):
        totals += np.stack(_moment_products(values[start:start + 8192], positions))
    corr = _pearson_from_moments(totals)[:, :340]
    out = {}
    for at, index in enumerate(stock):
        if np.isfinite(corr[at]).any():
            peer = int(np.nanargmax(np.abs(corr[at])))
            variant, level = identity[index]
            absolute = float(abs(corr[at, peer]))
            if variant not in out or absolute > out[variant]['abs_r']:
                out[variant] = dict(abs_r=absolute, peer=names[peer], level=level,
                    r=float(corr[at, peer]), pairs=int(totals[0, at, peer]))
    return out


def run_native(engine, use_wsl, scratch, panel, output):
    if use_wsl:
        # WSL 的 Windows 挂载读取大矩阵时可能发生短读，计算文件放 Linux 本地。
        shell = (
            'set -eu\n'
            'cache=$(mktemp -d /tmp/sse-role-screen-XXXXXX)\n'
            'trap \'rm -f -- "$cache/panel" "$cache/metrics"; rmdir -- "$cache"\' EXIT\n'
            'cp -- "$2" "$cache/panel"\n'
            '"$1" "$cache/panel" "$cache/metrics"\n'
            'cp -- "$cache/metrics" "$3"\n'
        )
        command = ['wsl', '-e', 'sh', '-c', shell, 'sse-role-screen', engine]
    else:
        command = [engine]
    subprocess.run([*command, panel.name, output.name], cwd=scratch, check=True)


def write_results(output, results, result):
    output.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(results).to_csv(output / 'role-metrics.csv', index=False, lineterminator='\n')
    grade_frame = pd.DataFrame(result['grades']).drop(columns=['signals'])
    for field in ('provisional_oof_roles', 'recommended_roles', 'max_abs_corr_340'):
        grade_frame[field] = grade_frame[field].map(
            lambda value: json.dumps(value, ensure_ascii=False) if value is not None else '')
    grade_frame.to_csv(output / 'four-subject-grades.csv', index=False, lineterminator='\n')
    (output / 'role-screen.json').write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def run(args):
    directory = args.inputs
    scratch = args.scratch or directory
    scratch.mkdir(parents=True, exist_ok=True)
    catalog = load_catalog()
    frozen = check_inputs(directory, catalog)
    signal, carry = (read_panel(directory / f'{name}.parquet', ['date', 'code', 'horizon']
                    + (['side'] if name == 'carry' else [])).reset_index()
                     for name in ('signals', 'carry'))
    labels = prepare_labels(signal, carry).sort_index()
    censored = labels['censored_after_cutoff'].eq(True)
    censored_dates = sorted(set(censored.index[censored.any(axis=1)].get_level_values('date')))
    dates = sorted(labels.index.get_level_values('date').unique())
    oof = frozen['source']['validation_dates']
    if len(dates) != 566 or dates[:308] != oof or dates[0] != START or dates[-1] != END:
        raise ValueError('签收的 308/176/82 日期切片不一致')
    periods = {name: np.arange(lo, hi) for name, lo, hi in (
        ('oof', 0, 308), ('seen', 308, 484), ('headwind', 484, 566))}
    # OOF 15 个逐月验证折，两个历史 Test 子段也各自处理成熟边界。
    if len({d[:7] for d in oof}) != 15:
        raise ValueError('开发折数量不同')
    maturity = [d[:7] if i < 308 else 'seen' if i < 484 else 'headwind'
                for i, d in enumerate(dates)]
    cross, controls = read_prices(directory, dates, maturity)
    market, atlas_raw = read_atlases(args.atlases, dates)
    path, identity, factors = make_panel(directory, scratch, labels, cross, controls, catalog, dates)
    daily_path = scratch / 'daily-metrics.csv'
    run_native(args.engine, args.wsl, scratch, path, daily_path)
    daily = pd.read_csv(daily_path, dtype={'metric': 'category'})
    results = summarize(daily, identity, market, atlas_raw, dates, periods, catalog, censored_dates)
    maximum = maximum_correlations(args.baseline, factors, identity, catalog, frozen, oof) if args.baseline else {}
    grades = recommendations(results, catalog, maximum)
    missing = sorted(set(catalog) - set(market) - {variant for variant, _ in identity})
    source_hashes = {name: file_sha(directory / name) for name in (
        'signals.parquet', 'carry.parquet', 'wangly-stock.parquet', 'wenjie-stock.parquet',
        'categorical.parquet', 'industry.parquet', 'industry-map.parquet', 'quotes.parquet')
        if (directory / name).is_file()}
    result = dict(schema='sse-role-screen-v1', dates=[dates[0], dates[-1]],
        segments={key: [dates[pos[0]], dates[pos[-1]], len(pos)] for key, pos in periods.items()},
        cross_maturity_days={key: int(value.index.get_level_values('date').nunique())
                             for key, value in cross.items()},
        full_panel_missing=missing, max_corr_measurements=len(maximum), input_hashes=source_hashes,
        censored_long_labels=int(censored.to_numpy().sum()), censored_entry_dates=censored_dates,
        buy_fee=BUY_FEE, sell_fee=SELL_FEE, grades=grades)
    write_results(args.output, results, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs', type=Path, required=True)
    parser.add_argument('--atlases', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--scratch', type=Path)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--engine', required=True)
    parser.add_argument('--wsl', action='store_true')
    run(parser.parse_args())


if __name__ == '__main__':
    main()
