"""Render the checked two-market F1–F9 summary as Markdown and JSON."""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path


MARKETS = {'wangly': '深市', 'wenjie': '沪市'}
STAGES = {'development': '开发 OOF', 'seen': '已看', 'unseen': '未看'}
HORIZONS = {'morning': '11:30', 'close': '收盘'}
SIDES = {'long': '多头', 'short': '空头'}
BOOK = {'no_bid': '缺买一', 'no_ask': '缺卖一', 'both': '两侧都有',
        'neither': '两侧均缺', 'no_snapshot': '无快照'}
NO_EXIT = {'full_day_halt': '全天停牌', 'no_counterparty_whole_window': '整窗无对手价',
           'snapshot_gap_with_minute_trade': '快照不足，分钟线有成交',
           'snapshot_gap_no_minute_trade': '快照不足，分钟线无成交证据',
           'no_valid_price_or_stale_quote': '有快照，未形成有效执行价'}


def table(headers, rows):
    yield '| ' + ' | '.join(headers) + ' |'
    yield '| ' + ' | '.join(['---'] * len(headers)) + ' |'
    for row in rows:
        yield '| ' + ' | '.join(map(str, row)) + ' |'


def number(value):
    return f'{value:.2f}' if value is not None else '—'


def percent(n, d):
    return f'{n:,}（{n/d:.2%}）' if d else f'{n:,}（—）'


def returns(row, keys=('mean_bp', 'sharpe', 't')):
    return ' / '.join(number(row.get(key)) for key in keys)


def distribution(row, keys=('mean', 'p05', 'p25', 'p50', 'p75', 'p95')):
    return ' / '.join(number(row.get(key)) for key in keys)


def group(row):
    return (HORIZONS[row['horizon']], STAGES[row['stage']], f'{row["q"]:.0%}',
            row['strategy'])


def report(day, accounts, runs):
    lines = [f'# {day} 两市冻结基准按 F1–F9 重算',
        '',
        '沪市 SSE340 和深市 SZSE344 使用两份登记的冻结预测与标签。原登记路径逐格核对通过后，'
        '使用 [F1–F9](../../decisions/2026-11-11-fill-rules.md) 回放。对照使用之后每个'
        ' 11:00–11:30 和 14:27–14:57 窗口，其他条件与主口径一致。',
        '',
        '## 未看段全市场 L5 与 A5', '']
    focus = [(MARKETS[a], *group(r)[:1], r['strategy'], number(r['original']['mean_bp']),
              number(r['main']['mean_bp']), number(r['scheduled']['mean_bp']),
              returns(r['main_minus_original'], ('mean_bp', 't')), r['main']['days'])
             for a, summary in accounts.items() for r in summary['metrics']
             if r['stage'] == 'unseen' and r['q'] == .05]
    lines.extend(table(('市场', '周期', '组合', '原登记 bp', '主口径 bp', '对照 bp',
                        '主口径配对差 bp / t', '主口径日数'), focus))
    lines.extend(('', '## 原选股中需要顺延的 L5 持仓', '',
                  '合并三个样本段。09:35 仍有两侧报价的持仓说明，开盘过滤只能挡住其中一部分。'
                  ' 主口径在过滤后仍用同一组冻结分数。', ''))
    diagnosis = []
    for account, summary in accounts.items():
        for horizon, label in HORIZONS.items():
            counts = dict.fromkeys(BOOK, 0)
            for r in summary['original_audit']:
                if r['horizon'] == horizon and r['strategy'] == 'L' and r['q'] == .05:
                    for key, row in r['morning_states'].items():
                        counts[key] += row['lots']
            n = sum(counts.values())
            adjusted = [r for r in summary['exposures'] if r['horizon'] == horizon and r['mode'] == 'main'
                        and r['strategy'] == 'L' and r['q'] == .05]
            diagnosis.append((MARKETS[account], label, n, percent(n - counts['both'], n),
                              percent(counts['both'], n),
                              percent(sum(r['carry'] for r in adjusted), sum(r['selected'] for r in adjusted))))
    lines.extend(table(('市场', '周期', '原选股需顺延', '09:35 缺侧或无快照', '09:35 两侧都有',
                        '主口径需顺延及占比'), diagnosis))
    for account, summary in accounts.items():
        name = MARKETS[account]
        lines.extend(('', f'## {name}全市场成绩', '',
            '三种口径均报日均 bp / 年化 Sharpe / t。配对差只使用对应两列均有值的同日样本。', ''))
        rows = [(*group(r), returns(r['original']), returns(r['main']), returns(r['scheduled']),
                 returns(r['main_minus_original'], ('mean_bp', 't')),
                 returns(r['main_minus_scheduled'], ('mean_bp', 't')),
                 f'{r["original"]["days"]} / {r["main"]["days"]} / {r["scheduled"]["days"]} / {r["calendar_days"]}')
                for r in summary['metrics']]
        lines.extend(table(('周期', '样本', 'q', '组合', '原登记', '主口径', '对照',
                            '主−原 bp / t', '主−对照 bp / t', '原 / 主 / 对照 / 应有日数'), rows))
        missing = [(*group(r), mode, '、'.join(r[mode + '_missing_dates']))
                   for r in summary['metrics'] for mode in ('original', 'main', 'scheduled')
                   if r[mode + '_missing_dates']]
        if missing:
            lines.extend(('', '下表逐格列出缺失日期。原登记的缺失出自既有评价路径。', ''))
            lines.extend(table(('周期', '样本', 'q', '组合', '口径', '日期'), missing))
        lines.extend(('', f'## {name}选股前过滤', '',
            '分别列全市场参考范围和有冻结分数的候选池。各条件可重叠。'
            ' F2d 随周期、组合、q 和腿变化，见顺延及占用表。', ''))
        filters = []
        for key, scope in (('market_filters', '全市场参考'), ('static_filters', '冻结分数候选池')):
            for stage, row in summary[key].items():
                n = row['stock_days']
                filters.append((scope, STAGES[stage], n, *(percent(row[k], n) for k in ('a', 'b', 'c', 'e')),
                                row['risk_warning'], row['delisting_period'], row['risk_unknown'],
                                row['delisting_unknown'], row['no_snapshot']))
        lines.extend(table(('分母范围', '样本', '股票日', '全天停牌', '09:35 缺侧', '参考缺失', '风险警示或退市整理',
                            '风险警示', '退市整理', '风险状态未知', '整理状态未知', '无快照'), filters))
        lines.extend(('', f'## {name}原选股的顺延来源', '',
            '按原冻结分数选股，沿用并列处理。分母为各腿需要顺延的已开仓股票日。'
            ' 收益为原标签及使用 F5 顺延后的计划资金收益，单位 bp，依次列均值、P5、P25、中位数、P75、P95。', ''))
        states, reasons, effects = [], [], []
        for row in summary['original_audit']:
            key = (*group(row), SIDES[row['side']])
            status = row['morning_states']
            n = sum(v['lots'] for v in status.values())
            for code, label in BOOK.items():
                info = status.get(code, {'lots': 0, 'original': {}, 'main': {}})
                states.append((*key, label, percent(info['lots'], n),
                               distribution(info['original']), distribution(info['main'])))
            found = row['no_exit_reasons']
            reasons.append((*key, row['original_selected'], sum(found.values()),
                            *(found.get(k, 0) for k in NO_EXIT)))
            decomposition = row['previous_decomposition'] or {}
            diff = row['comparable_single_snapshot_delta_bp']
            effects.append((*key, decomposition.get('days', 0),
                            *(number(decomposition.get(k)) for k in ('entry', 'window', 'carry')),
                            diff['n'], distribution(diff)))
        lines.extend(table(('周期', '样本', 'q', '组合', '腿', '09:35 状态', '笔数及占比',
                            '原标签 bp', '顺延后 bp'), states))
        lines.extend(('', '### 出场没有有效价格', '',
            '整窗缺对手价与快照覆盖不足分别列示。分钟线有成交只说明快照和分钟线的覆盖不一致。'
            ' 缺少分钟成交证据的情形可能包含盘中临停。', ''))
        lines.extend(table(('周期', '样本', 'q', '组合', '腿', '原入选', '无有效出场价',
                            *NO_EXIT.values()), reasons))
        lines.extend(('', '### 原口径与上一轮的配对分解', '',
            '在上一轮可配对日期上，以原登记有价持仓分母分别计入进场未成交、窗内成交定价与窗后顺延三项。'
            ' 改用实际入场均价的影响随对应的出场份额计入后两项。',
            '逐股比较列仅含上一轮有顺延成交价的共同持仓。', ''))
        lines.extend(table(('周期', '样本', 'q', '组合', '腿', '配对日', '进场 bp', '窗内 bp',
                            '窗后 bp', '可比笔数', '主口径减单快照 bp'), effects))
        lines.extend(('', '### 09:35 缺侧股票的冻结分数排名', '',
            '括号内为同日市场冻结分数池的基准占比。缺侧包括无快照。分组与 q 和策略腿无关。', ''))
        rank_rows = []
        for row in summary['rank_profile']:
            cells = []
            for tail in ('top', 'bottom'):
                for q in (.01, .05, .20):
                    key = f'{tail}/{q:g}'
                    missing = row['missing']
                    cells.append(f'{row[key+"/missing"]/missing:.2%}（{row[key]/row["scored"]:.2%}）'
                                 if missing else '—')
            rank_rows.append((HORIZONS[row['horizon']], STAGES[row['stage']], row['scored'],
                              row['missing'], *cells))
        lines.extend(table(('周期', '样本', '股票日', '缺侧', '头部 1%', '头部 5%', '头部 20%',
                            '尾部 1%', '尾部 5%', '尾部 20%'), rank_rows))
        lines.extend(('', f'## {name}主口径顺延与资金占用', '',
            '占用比例按入场日原计划资金加权，读取每日 09:35 尚未平仓的旧仓本金，表中报'
            '均值 / 中位数 / P95 / 最大值。组合间同一股票日可重复计数。'
            ' F2d 的占比以通过其他 F2 条件的候选股票日为分母。', ''))
        exposure = []
        for r in summary['exposures']:
            if r['mode'] != 'main':
                continue
            delays = r['delays']
            occupancy = ' / '.join(f'{r["occupied"][k]:.2%}' for k in ('mean', 'p50', 'p95', 'max'))
            static = summary['static_filters'][r['stage']]
            base = static['stock_days'] - static['any_static_exclusion']
            exposure.append((*group(r), SIDES[r['side']], r['selected'], percent(r['carry'], r['selected']),
                             *(delays[k] for k in ('delay_0', 'delay_1', 'delay_2_5', 'delay_6_plus', 'terminal_lots')),
                             percent(r['blocked_old'], base), occupancy))
        lines.extend(table(('周期', '样本', 'q', '组合', '腿', '入选', '需顺延', '当天', '1 日',
                            '2–5 日', '6 日及以上', '全损或未平', 'F2d 剔除', '旧仓本金占比'), exposure))
        lines.extend(('', '### 退市全损与数据末尾未平', ''))
        if summary['terminal']:
            terminal = [(r['date'], r['code'], HORIZONS[r['horizon']], SIDES[r['side']],
                         '退市' if r['status'] == 'delisted' else '期末估值', r['mark_time'],
                         f'{r["remaining"]:.4%}', number(r['selected_return'] * 1e4), r['configurations'])
                        for r in summary['terminal']]
            lines.extend(table(('进场日', '代码', '周期', '腿', '处置', '估值时点',
                                '剩余开仓份额', '计划资金收益 bp', '入选配置数'), terminal))
        else:
            lines.append('该市场主口径的全市场组合未出现退市全损或期末未平。')
    lines.extend(('', '## 状态、时点与成交处理', '',
        '- 风险警示使用签收的逐日 `is_st` 生效状态，退市整理使用逐日证券简称和签收标签的整理期标记。'
        ' 按历史交易规则中事先公告的生效状态使用，覆盖主板、创业板和科创板。公告原件未逐份回查。'
        ' 有有效参考的评价股票日均有这两项状态，未知项已落在参考缺失。'
        ' 未使用 5% 限幅代理。依据见 [交易规则的历史对照](../../docs/trading-rules.md#6-风险警示与退市整理)。',
        '- 没有 09:35 快照的股票按缺侧处理。签收窗口不能恢复有效价格时只补取该股票和窗口。'
        ' 无原始快照证据的入场份额留作现金。出场时按 F6 顺延。',
        '- 按实际快照更新间隔积分。明示空盘口的时段及全天停牌不成交。'
        ' 快照缺档本身无法区分临停、无报价和源数据缺口，未取得独立盘中状态时以观测盘口为准。'
        ' 窗后每次成交按该次窗口有效秒数除以完整窗口长度，'
        ' 作用于当时剩余份额。窗内和顺延以窗口结束时点入账。',
        '- 只对剩余未平份额计退市损失或期末估值。期末估值单独列示，费用只按实际成交金额估算。'
        ' 基准成绩使用毛收益，估值价格和成交段明细可从服务器逐股结果复核。',
        '',
        '## 执行及保留', ''))
    for account, summary in accounts.items():
        run = runs[account]
        open_book = run['open']
        phases = (('09:35 状态', open_book, open_book['totals']),
                  ('顺延和组合回放', summary, {k: sum(summary[field].get(k, 0) for field in
                      ('endpoint_sql', 'window_sql', 'carry_sql', 'mark_sql')) for k in ('sql', 'rows', 'bytes')}))
        lines.extend((f'### {MARKETS[account]} {account}', '',
            f'数据末日 {summary["data_through"]}。运行目录 `{run["root"]}`。', ''))
        lines.extend(table(('阶段', '执行 SHA', '核数上限', '墙钟秒', 'CPU 秒', '内存峰值 MiB',
                            'SQL 条数', '返回行', '传输字节'),
            ((name, obj['revision'], obj['admission']['cores'], number(obj['elapsed']),
              number(obj['scope']['cpu_seconds']), number(obj['scope']['memory_peak_bytes']/2**20),
              sql.get('sql', 0), sql.get('rows', 0), sql.get('bytes', 0)) for name, obj, sql in phases)))
        lines.extend(('', run['retention_note'], ''))
        if run.get('resume_note'):
            lines.extend((run['resume_note'], ''))
        if run.get('tests'):
            lines.extend((run['tests'], ''))
    return '\n'.join(lines).rstrip() + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for account in MARKETS:
        parser.add_argument('--' + account, type=Path, required=True)
    parser.add_argument('--runs', type=Path, required=True)
    parser.add_argument('--date', required=True, type=date.fromisoformat)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    sources = {a: json.loads(getattr(args, a).read_text(encoding='utf-8')) for a in MARKETS}
    runs = json.loads(args.runs.read_text(encoding='utf-8'))
    for account, payload in sources.items():
        if payload['account'] != account or len(payload['metrics']) != 48:
            raise ValueError(f'Unexpected or incomplete market summary: {account}')
        for r in payload['metrics']:
            if any(r[key]['days'] != r['calendar_days'] for key in ('main', 'scheduled')):
                raise ValueError(f'Corrected calendar differs: {account}')
        for row in payload['terminal']:
            row.pop('price', None)
    root = args.output
    path = root / f'{args.date}-baseline-fill-rules-rerun.md'
    path.write_text(report(args.date, sources, runs), encoding='utf-8', newline='\n')
    path.with_suffix('.json').write_text(json.dumps(
        dict(date=str(args.date), schema='two-market-baseline-fill-rules-v1', markets=sources, runs=runs),
        ensure_ascii=False, allow_nan=False, indent=2) + '\n', encoding='utf-8', newline='\n')


if __name__ == '__main__':
    main()
