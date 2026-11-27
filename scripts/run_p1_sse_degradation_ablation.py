"""配对评估深市完整流与三版沪市公开流。逐日读取已签收输入或调用研究适配器。"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
from importlib import import_module
from json import dumps, loads
from math import ceil
from pathlib import Path

import _bootstrap
import numpy as np
import pandas as pd

from algobench.durable_control import durable_json
from algobench.ml.metrics import daily_rankic

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / 'configs/p1_representative_days_v1.json'
FIRST, LAST = '2024-07-01', '2026-10-30'
ARMS = {
    'a': ('native', 'native'),
    'b': ('strict', 'legacy_tier4'),
    'c': ('public_qv', 'legacy_tier4'),
    'd': ('public_qv', 'pure_t'),
}
BUCKETS = (0.01, 0.025, 0.05)
KEYS = ['code', 'horizon']


def check_days(days):
    if (not days or list(days) != sorted(set(days))
            or any(not isinstance(d, str) or date.fromisoformat(d).isoformat() != d
                   or not FIRST <= d <= LAST for d in days)):
        raise ValueError(f'交易日须唯一、递增且处于 {FIRST} 至 {LAST}')



def build_schedule():
    """以签收日历、逐日负载和已发布开盘状态生成固定代表日配置。"""
    from hashlib import sha256

    sources = {
        'calendar': 'reports/2026-11/2026-11-21-n01-p1-calendar.csv',
        'load': 'reports/2026-11/2026-11-23-szse-intraday-workload-preflight-evidence/daily-coverage.csv',
        'market': 'reports/2026-10/2026-10-29-signal-horizon-decay-evidence/state_values.csv',
    }
    dates = pd.read_csv(ROOT / sources['calendar'], usecols=['date', 'segment_id'])
    load = pd.read_csv(ROOT / sources['load'], usecols=['date', 'max_stock_pairs', 'l1_full_trade_count',
        'full_order_manifest_rows', 'full_trade_manifest_rows', 'full_cancel_manifest_rows'])
    state = pd.read_csv(ROOT / sources['market'], usecols=['date', 'M1'])
    dates = dates.loc[dates.date.between(FIRST, LAST)].sort_values('date')
    check_days(dates.date.tolist())
    load = load.loc[load.date.between(FIRST, LAST)]
    state = state.loc[state.date.between(FIRST, LAST)]
    grid = dates.merge(load, validate='one_to_one').merge(state, how='left', validate='one_to_one')
    if len(grid) != 566 or grid.segment_id.value_counts().to_dict() != {
            'development_oof': 308, 'historical_176': 176, 'historical_82': 82}:
        raise ValueError('负载日历与冻结的 308/176/82 日不吻合')
    grid['relative_trade_count'] = grid.l1_full_trade_count / grid.l1_full_trade_count.shift().rolling(
        20, min_periods=10).median()
    grid['full_rows'] = grid[['full_order_manifest_rows', 'full_trade_manifest_rows',
                              'full_cancel_manifest_rows']].sum(axis=1)
    grid['cohort'] = grid.segment_id
    grid.loc[grid.segment_id.eq('development_oof'), 'cohort'] = (
        grid.loc[grid.segment_id.eq('development_oof'), 'date'].str[:4] + '_oof')
    wanted = []
    population = Counter()
    for cohort, frame in grid.groupby('cohort', sort=True):
        candidates = frame.copy()
        tails = []
        for measure in ('max_stock_pairs', 'full_rows'):
            chosen = candidates.sort_values([measure, 'date'], ascending=[False, True]).iloc[0].copy()
            chosen['stratum'] = f'{cohort}/extreme'
            chosen['selected_by'] = f'max_{measure}'
            tails.append(chosen)
            candidates = candidates.drop(chosen.name)
        wanted.extend(tails)
        population[f'{cohort}/extreme'] = len(tails)
        low_boundary = candidates.relative_trade_count.quantile(1/3)
        candidates['activity'] = np.where(candidates.relative_trade_count.isna(), 'unknown',
            np.where(candidates.relative_trade_count.le(low_boundary), 'low', 'ordinary'))
        candidates['market_direction'] = np.where(candidates.M1.isna(), 'unknown',
                                                  np.where(candidates.M1.ge(0), 'up', 'down'))
        if set(candidates.market_direction) == {'up', 'down'}:
            group_count = 4
        elif set(candidates.market_direction) == {'unknown'}:
            group_count = 8
        else:
            raise ValueError(f'{cohort}: 市场状态日期覆盖与分层设计不符')
        for (activity, direction), sample in candidates.groupby(['activity', 'market_direction'], sort=True):
            stratum = f'{cohort}/{activity}/{direction}'
            population[stratum] = len(sample)
            count = group_count
            if 'unknown' in set(candidates.activity):
                count = 2 if activity == 'unknown' else 7
            if len(sample) < count:
                raise ValueError(f'{stratum}: 分层样本不足')
            ordered = sample.sort_values('date')
            for i in range(count):
                chosen = ordered.iloc[(2*i+1)*len(ordered)//(2*count)].copy()
                chosen['stratum'] = stratum
                chosen['selected_by'] = 'calendar_midpoint'
                wanted.append(chosen)
    items = []
    for row in sorted(wanted, key=lambda x: x.date):
        items.append(dict(date=row.date, cohort=row.cohort, stratum=row.stratum, selected_by=row.selected_by,
            max_stock_pairs=int(row.max_stock_pairs), full_rows=int(row.full_rows),
            l1_full_trade_count=int(row.l1_full_trade_count),
            relative_trade_count=None if pd.isna(row.relative_trade_count) else round(row.relative_trade_count, 6),
            pool_open_return=None if pd.isna(row.M1) else float(row.M1)))
    return dict(schema='p1-representative-days-v1',
        sources={k: dict(path=path, normalized_sha256=sha256(
            (ROOT/path).read_bytes().replace(b'\r\n',b'\n')).hexdigest()) for k, path in sources.items()},
        calendar=dates.date.tolist(), population_by_stratum=dict(sorted(population.items())), days=items)


def load_schedule(config_path, chosen=()):
    doc = loads(config_path.read_text(encoding='utf-8'))
    if doc['schema'] != 'p1-representative-days-v1':
        raise ValueError('代表日清单版本不符')
    dates = [row['date'] for row in doc['days']]
    check_days(dates)
    check_days(doc['calendar'])
    if not 60 <= len(dates) <= 80 or not set(dates) <= set(doc['calendar']):
        raise ValueError('代表日清单须含 60–80 个已登记的交易日')
    if len(chosen) != len(set(chosen)) or not set(chosen) <= set(dates):
        raise ValueError('所选日期必须在代表日清单内且不得重复')
    return doc, [row for row in doc['days'] if not chosen or row['date'] in chosen]


def read_day(root, day):
    path = root / f'{day}.parquet'
    frame = pd.read_parquet(path)
    if 'date' not in frame or not frame['date'].astype(str).eq(day).all():
        raise ValueError(f'{path} 的日期与分片不符')
    return frame


class ParquetProvider:
    """base/<day>.parquet 和 a 至 d 的逐日输出。每份产物须由上游先验签。"""

    def __init__(self, root):
        self.root = root

    def base(self, day):
        return read_day(self.root / 'base', day)

    def native(self, day):
        return read_day(self.root / 'a', day)

    def public(self, day, *, depth_mode, aggression):
        arm, = [key for key in ('b', 'c', 'd') if ARMS[key] == (depth_mode, aggression)]
        return read_day(self.root / arm, day)



class MaskedProvider(ParquetProvider):
    """用同一份真实深市三表生成同一公开前缀，适配器仅消费遮罩后字段。"""

    def __init__(self, root, adapter):
        super().__init__(root)
        self.adapter = adapter

    def public_arms(self, day, keys):
        from algobench.sse_truth_mask import szse_to_sse_publication

        cutoff = pd.Timestamp(f'{day} 09:35')
        bank = {arm: [] for arm in ('b', 'c', 'd')}
        for code in keys.get_level_values('code').unique():
            source = self.adapter.raw(day, code)
            if len(source) != 3:
                raise ValueError(f'{day}/{code}: 适配器须返回委托、成交、撤单三表')
            tables = opening_prefix(source, code, cutoff)
            order, trade, cancel, _ = szse_to_sse_publication(*tables)
            public = (order, trade, cancel)
            stock_keys = keys[keys.get_level_values('code') == code]
            for arm, rows in bank.items():
                depth_mode, aggression = ARMS[arm]
                factors = self.adapter.public_features(day, code, public, depth_mode=depth_mode,
                                                       aggression=aggression)
                if {'date', 'code', 'horizon', 'score'} & factors.keys():
                    raise ValueError('公开因子映射含保留列名')
                rows.extend(dict(date=day, code=code, horizon=horizon, **factors)
                            for _, horizon in stock_keys)
        result = {}
        for arm, rows in bank.items():
            frame = pd.DataFrame(rows)
            frame['score'] = self.adapter.score(day, arm, frame)
            result[arm] = frame
        return result


def opening_prefix(tables, code, cutoff):
    """Require both exchange and reception time before the decision."""
    prefix = []
    for frame in tables:
        if not frame['code'].astype(str).eq(code).all():
            raise ValueError('unexpected security in opening source')
        ts = pd.to_datetime(frame['data_time'], format='mixed')
        received = pd.to_datetime(frame['received_time'], format='mixed')
        if ts.isna().any() or received.isna().any() or not ts.dt.normalize().eq(cutoff.normalize()).all():
            raise ValueError('invalid opening source date or reception time')
        prefix.append(frame.loc[ts.lt(cutoff) & received.lt(cutoff)])
    return prefix


def legacy_mask_stock_day(order, trade, cancel, *, cutoff):
    """复用旧研究遮罩，调用方还须按已锁定合同将可见三表重编码为 A/D/T。"""
    from algobench.audits.legacy_visibility import mask_tables

    tables = [frame.loc[pd.to_datetime(frame.data_time).lt(cutoff)] for frame in (order, trade, cancel)]
    return mask_tables(*tables)


def indexed(frame, day, *, expected=None):
    if 'date' not in frame or not frame['date'].astype(str).eq(day).all():
        raise ValueError(f'{day}: 适配器返回了其他日期')
    keys = frame[KEYS]
    if (keys.isna().any().any() or not keys.code.astype(str).str.fullmatch(r'(00|30)\d{4}').all()
            or keys.horizon.astype(str).str.strip().eq('').any()):
        raise ValueError(f'{day}: 股票代码须保留深市六位编码且周期非空')
    result = frame.drop(columns='date').set_index(KEYS, verify_integrity=True)
    if expected is not None:
        if len(result) != len(expected) or not result.index.isin(expected).all():
            raise ValueError(f'{day}: 四组须覆盖完全相同的股日和周期键，未知值用 NA')
        return result.reindex(expected)
    return result.sort_index()


def numbers(frame, columns):
    return frame[list(columns)].apply(pd.to_numeric, errors='raise').to_numpy(dtype=float, na_value=np.nan)


def pearson(x, y):
    if not len(x) or np.ptp(x) == 0.0 or np.ptp(y) == 0.0:
        return None
    x = x - x.mean()
    y = y - y.mean()
    energy = float(np.linalg.norm(x) * np.linalg.norm(y))
    return float(np.clip(x @ y / energy, -1, 1)) if energy > 0 else None


def partial_design(controls):
    if not len(controls):
        return np.empty((0, 0))
    centered = controls - controls.mean(axis=0)
    scales = np.linalg.norm(centered, axis=0)
    design = np.column_stack([np.ones(len(controls)), centered[:, scales > 0] / scales[scales > 0]])
    u, s, _ = np.linalg.svd(design, full_matrices=False)
    return u[:, s > s[0] * max(design.shape) * np.finfo(float).eps]


def signal_rows(frame, panels, controls, minimum):
    label = frame['gross_bp'].to_numpy()
    design = numbers(frame, controls)
    for factor in sorted(set().union(*(set(panel.columns) for panel in panels.values())) - {'score'}):
        values = {arm: numbers(panel, [factor])[:, 0] for arm, panel in panels.items() if factor in panel}
        individual = {arm: np.isfinite(x) for arm, x in values.items()}
        # 有效四组共同比较与相邻配对同时输出，strict 整列缺失时仍能比较 c/d。
        comparisons = {'available_arms': tuple(values)}
        for left, right in (('a', 'b'), ('b', 'c'), ('c', 'd'), ('a', 'd')):
            if left in values and right in values:
                comparisons[f'{left}{right}'] = (left, right)
        for comparison, arms in comparisons.items():
            mask = np.isfinite(label) & np.logical_and.reduce([individual[arm] for arm in arms])
            complete = mask & np.isfinite(design).all(axis=1)
            basis = partial_design(design[complete])
            for arm in arms:
                x, y = values[arm][mask], label[mask]
                ic = pearson(x, y) if len(y) >= minimum else None
                rank = daily_rankic(x, y, minimum_count=minimum) if ic is not None and np.ptp(x) > 1e-12 else None
                pic = None
                if complete.sum() >= minimum and complete.sum() - basis.shape[1] > 2:
                    px, py = values[arm][complete], label[complete]
                    rx, ry = px - basis @ (basis.T @ px), py - basis @ (basis.T @ py)
                    tol = np.finfo(float).eps * max(basis.shape)
                    if (np.linalg.norm(rx) > tol*np.linalg.norm(px)
                            and np.linalg.norm(ry) > tol*np.linalg.norm(py)):
                        pic = pearson(rx, ry)
                yield dict(factor=factor, comparison=comparison, arm=arm, pool_rows=len(label),
                           finite_rows=int(individual[arm].sum()), paired_rows=int(mask.sum()),
                           pic_rows=int(complete.sum()), ic=ic, rankic=rank, pic=pic)


def portfolio_rows(frame, panels):
    scores = {arm: numbers(panel, ['score'])[:, 0] for arm, panel in panels.items()}
    common = np.logical_and.reduce([np.isfinite(x) for x in scores.values()])
    codes = frame.index.get_level_values('code').astype(str).to_numpy()
    eligible = np.flatnonzero(common)
    comparisons = {'abcd': eligible}
    for left, right in (('a', 'b'), ('b', 'c'), ('c', 'd'), ('a', 'd')):
        comparisons[f'{left}{right}'] = np.flatnonzero(np.isfinite(scores[left]) & np.isfinite(scores[right]))
    for comparison, population in comparisons.items():
        for arm in comparison:
            score = scores[arm]
            ranking = population[np.lexsort((codes[population], -score[population]))]
            for q in BUCKETS:
                selected = frame.iloc[ranking[:ceil(q * len(ranking))]]
                gross = selected.gross_bp.to_numpy()
                fees = selected.fee_bp.to_numpy()
                valued = np.isfinite(gross) & np.isfinite(fees)
                yield dict(arm=arm, comparison=comparison, top_pct=100*q, pool_rows=len(frame),
                           finite_rows=int(np.isfinite(score).sum()), paired_rows=len(population),
                           selected=len(selected), valued=int(valued.sum()),
                           gross_bp=float(gross[valued].mean()) if valued.any() else None,
                           net_bp=float((gross[valued]-fees[valued]).mean()) if valued.any() else None)


def grouped_summary(rows, by, metrics, paired_by):
    if not rows:
        return []
    values = pd.DataFrame(rows)
    for metric in metrics:
        values[metric] = pd.to_numeric(values[metric]).astype(float)
        shared = values.groupby(['date', *paired_by], dropna=False)[metric].transform('size')
        observed = values.groupby(['date', *paired_by], dropna=False)[metric].transform('count')
        values.loc[shared.ne(observed), metric] = np.nan
    result = []
    for group, daily in values.groupby(by, sort=True):
        sums = {k: int(daily[k].sum()) for k in ('pool_rows', 'finite_rows', 'paired_rows', 'pic_rows',
                                                'selected', 'valued') if k in daily}
        stats = {m: (float(daily[m].mean()) if daily[m].count() else None) for m in metrics}
        counts = {f'{m}_days': int(daily[m].count()) for m in metrics}
        result.append(dict(zip(by, group, strict=True), pool_days=len(daily), **sums, **stats, **counts))
    return result


def native_columns():
    path = ROOT / '因子/algobench/configs/open5m_corrected_344_scope_v3.json'
    columns = {row['model_column'] for row in loads(path.read_text(encoding='utf-8'))['features']}
    if len(columns) != 344:
        raise ValueError('深市冻结模型列清单异常')
    return columns


def evaluate(provider, schedule, *, controls, minimum, fee_bp=None):
    factor_rows, top_rows = [], []
    expected_columns = native_columns()
    for row in schedule:
        day = row['date']
        base = indexed(provider.base(day), day)
        if base.empty:
            raise ValueError(f'{day}: 股票池为空')
        base['gross_bp'] = numbers(base, ['gross_bp'])[:, 0]
        base['fee_bp'] = fee_bp if fee_bp is not None else numbers(base, ['fee_bp'])[:, 0]
        if base.fee_bp.lt(0).any():
            raise ValueError(f'{day}: 费用不能为负')
        raw = {'a': provider.native(day)}
        if isinstance(provider, MaskedProvider):
            raw.update(provider.public_arms(day, base.index))
        else:
            for arm in ('b', 'c', 'd'):
                depth_mode, aggression = ARMS[arm]
                raw[arm] = provider.public(day, depth_mode=depth_mode, aggression=aggression)
        panels = {arm: indexed(frame, day, expected=base.index) for arm, frame in raw.items()}
        if set(panels['a']) != expected_columns | {'score'}:
            raise ValueError(f'{day}: 完整深市参照的因子名须与冻结 344 列一致')
        for horizon, frame in base.groupby(level='horizon', sort=True):
            subset = {arm: panel.loc[frame.index] for arm, panel in panels.items()}
            meta = dict(date=day, horizon=horizon, stratum=row['stratum'])
            factor_rows.extend({**meta, **r} for r in signal_rows(frame, subset, controls, minimum))
            top_rows.extend({**meta, **r} for r in portfolio_rows(frame, subset))
    return factor_rows, top_rows


def decomposition(portfolios, benchmark):
    if benchmark is not None:
        keys = ['date', 'horizon', 'top_pct']
        if (not benchmark.date.astype(str).isin({row['date'] for row in portfolios}).all()
                or benchmark.duplicated(keys).any()):
            raise ValueError('沪市基准记录须在本次样本内且键唯一')
        observed = benchmark.set_index(keys)['net_bp']
    groups = {}
    for row in portfolios:
        if row['comparison'] == 'abcd':
            key = (row['date'], row['horizon'], row['top_pct'], row['stratum'])
            groups.setdefault(key, {})[row['arm']] = row['net_bp']
    output = []
    for (day, horizon, top, stratum), net in groups.items():
        if any(value is None for value in net.values()):
            continue
        a, b, c, d = (net[arm] for arm in ARMS)
        sse = None if benchmark is None else observed.get((day, horizon, top))
        if sse is not None:
            sse = float(sse)
            if not np.isfinite(sse):
                sse = None
        output.append(dict(date=day, horizon=horizon, top_pct=top, stratum=stratum,
                           visibility_bp=a-b, p0_recovery_bp=c-b, p3a_recovery_bp=d-c,
                           residual_mask_bp=a-d, observed_sse_bp=sse,
                           cross_market_gap_bp=None if sse is None else a-sse,
                           unexplained_cross_market_bp=None if sse is None else b-sse))
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    parser.add_argument('--day', action='append', default=[])
    parser.add_argument('--input', type=Path)
    adapters = parser.add_mutually_exclusive_group()
    adapters.add_argument('--provider', help='逐日面板 module:factory，接收 --input 路径')
    adapters.add_argument('--public-adapter', help='事件流 module:factory，接收 --input 路径')
    parser.add_argument('--controls', nargs='+', default=['log_float_cap', 'beta'])
    parser.add_argument('--minimum', type=int, default=30)
    parser.add_argument('--fee-bp', type=float, help='明确覆盖输入费用，使用固定往返费率')
    parser.add_argument('--sse-benchmark', type=Path, help='可选，同日同周期同档的净收益 CSV')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--daily-factors', action='store_true', help='同时保存逐因子逐日明细')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--build-config', type=Path, help='写出由仓内证据生成的代表日清单')
    args = parser.parse_args(argv)
    if args.build_config:
        durable_json(args.build_config, build_schedule())
        return
    config, schedule = load_schedule(args.config, args.day)
    counts = Counter(row['stratum'] for row in schedule)
    coverage = [
        dict(stratum=key, population_days=count, scheduled_days=counts[key], rate=counts[key]/count)
        for key, count in sorted(config['population_by_stratum'].items())
    ]
    if args.dry_run:
        print(dumps(dict(dates=[row['date'] for row in schedule], coverage=coverage), ensure_ascii=False))
        return
    if args.input is None or args.output is None:
        parser.error('运行需要 --input 和 --output')
    if args.minimum < 4 or (args.fee_bp is not None and (not np.isfinite(args.fee_bp) or args.fee_bp < 0)):
        parser.error('--minimum 至少为 4 且费率须有限非负')
    provider = ParquetProvider(args.input)
    factory_ref = args.provider or args.public_adapter
    if factory_ref:
        module, separator, name = factory_ref.partition(':')
        if not separator or not module or not name:
            parser.error('适配器须为 module:factory')
        adapter = getattr(import_module(module), name)(args.input)
        provider = MaskedProvider(args.input, adapter) if args.public_adapter else adapter
    factors, portfolios = evaluate(provider, schedule, controls=args.controls,
                                   minimum=args.minimum, fee_bp=args.fee_bp)
    benchmark = pd.read_csv(args.sse_benchmark) if args.sse_benchmark else None
    detail = decomposition(portfolios, benchmark)
    factor_keys = ['horizon', 'stratum', 'comparison', 'factor']
    top_keys = ['horizon', 'stratum', 'comparison', 'top_pct']
    decomposition_keys = ['horizon', 'stratum', 'top_pct']
    decomposition_metrics = ('visibility_bp', 'p0_recovery_bp', 'p3a_recovery_bp', 'residual_mask_bp',
                             'observed_sse_bp', 'cross_market_gap_bp', 'unexplained_cross_market_bp')
    durable_json(args.output, dict(schema='p1-sse-degradation-ablation-v1',
        controls=args.controls, fee_bp_override=args.fee_bp, coverage=coverage,
        factor_summary=grouped_summary(factors, [*factor_keys, 'arm'], ('ic', 'rankic', 'pic'), factor_keys),
        portfolio_summary=grouped_summary(portfolios, [*top_keys, 'arm'], ('gross_bp', 'net_bp'), top_keys),
        decomposition_summary=grouped_summary(detail, decomposition_keys, decomposition_metrics, decomposition_keys),
        decomposition=detail, daily_portfolio=portfolios, daily_factors=factors if args.daily_factors else None))


if __name__ == '__main__':
    main()
