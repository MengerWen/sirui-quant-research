"""Build the Stage 1 evidence and Chinese report from the two native runs."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

from stage1_eclock_sources import META, REGISTRY


HORIZONS = ('morning', 'close', 't1', 't3')
SEGMENTS = ('oof', 'seen', 'late82')
MARKETS = {'szse': '深市', 'sse': '沪市'}
BOARDS = {'sz_main': '深主板', 'chinext': '创业板', 'sh_main': '沪主板', 'star': '科创板'}
CN = {
    'relay_lag': '加权滞后流', 'relay_product': '接力乘积', 'relay_run_days': '连续同向天数',
    'relay_acceleration': '开盘新发差', 'relay_impact_decay': '昨方向×今跳空残差',
    'crowd_residual': '开盘共同流残差', 'crowd_market': '市场残差拥挤门控',
    'crowd_industry': '行业残差拥挤门控', 'crowd_old_direction': '旧族方向代理门控',
    'load_cancel_order_slope': '撤单/挂单比斜率', 'load_cancel_submit_acceleration': '撤后提交加速度',
    'load_prior_lunch_restart': '昨午后重启/午前负载', 'load_prior_lunch_to_close': '昨午后重启/尾段负载',
    'price_prior_intraday_reversal': '昨开盘至收盘反转', 'price_prior_range': '昨高低振幅',
    'price_prior_volume_surprise': '昨成交量异常', 'price_prior_close_location': '昨收盘区间位置',
    'price_prior_5d_reversal': '过去五日反转',
}
for flow in ('f54', 'f70', 'f72'):
    for form, label in [('product', '标准化乘积'), ('agree', '符号一致'), ('difference', '标准化差')]:
        CN[f'auction_{flow}_{form}'] = f'竞价×{flow.upper()} {label}'


def primary(name):
    prefixes = ('auction_', 'crowd_', 'load_cancel_')
    return 'morning' if name.startswith(prefixes) else 'close'


def head_of(metrics, name):
    return metrics['quality'][primary(name)]['heads'][2]


def corr_max(metrics, subset):
    choices = [(abs(v[1]), k, v[0]) for k, v in metrics['overlap'].items() if subset(k) and v[0] >= 20]
    return max(choices, default=(None, None, 0))


def gate(name):
    return name in ('crowd_market', 'crowd_industry', 'crowd_old_direction')


def selected_stat(head, name):
    return head.get('delta_random' if gate(name) else 'delta', (0, None, None))


def holm(groups):
    tests = []
    for market in MARKETS:
        for name, metrics in groups[market]['oof']['candidates'].items():
            if name == 'crowd_old_direction':
                continue
            n, value, se = selected_stat(head_of(metrics, name), name)
            p = math.erfc(value / (se * math.sqrt(2))) / 2 if n >= 20 and se and value is not None else 1.
            tests.append((min(1., p), market, name))
    adjusted = {}
    maximum = 0.
    for i, (p, market, name) in enumerate(sorted(tests)):
        maximum = max(maximum, min(1., p * (len(tests) - i)))
        adjusted[market, name] = maximum
    return adjusted


def decide(groups):
    pvals = holm(groups)
    results = {}
    for (market, name), p in pvals.items():
        periods = groups[market]
        stats = [periods[segment]['candidates'][name] for segment in SEGMENTS]
        deltas = [selected_stat(head_of(s, name), name) for s in stats]
        overlap = corr_max(stats[0], lambda k: True)
        reasons = []
        if overlap[0] is not None and overlap[0] >= .95:
            reasons.append(f'与 {overlap[1]} 折外绝对秩相关 {overlap[0]:.4f}')
        n, delta, _ = deltas[0]
        if n < 20 or delta is None:
            reasons.append(f'折外净收益仅 {n} 个配对日')
        elif delta <= 0:
            reasons.append(f'折外主指标 {delta:+.2f} bp')
        elif p >= .05:
            reasons.append(f'折外主指标 {delta:+.2f} bp，Holm p={p:.3g}')
        for label, (_, observed, _) in zip(('已看', '末82日'), deltas[1:], strict=True):
            if observed is None:
                reasons.append(f'{label}没有有效配对')
            elif observed < 0:
                reasons.append(f'{label}反向 {observed:+.2f} bp')
        if gate(name):
            for label, s in zip(('折外', '已看', '末82日'), stats, strict=True):
                primary_net = head_of(s, name)['delta'][1]
                if primary_net is not None and primary_net < 0:
                    reasons.append(f'{label}对完整 B0 下降 {primary_net:+.2f} bp')
        else:
            pic = stats[0]['quality'][primary(name)]['pic'][1]
            if pic is None or pic <= 0:
                reasons.append('折外同周期 PIC ' + ('缺值' if pic is None else f'{pic:+.4f}'))
        results[market, name] = dict(market=market, candidate=name, primary_horizon=primary(name),
            promotion=not reasons, holm_p=p, day_count_mean_se=deltas, decision_reasons=reasons)
    return results


def number(value, nd=2, signed=True):
    return '—' if value is None else f'{value:+.{nd}f}' if signed else f'{value:.{nd}f}'


def overlap_cell(m, test):
    v, key, n = corr_max(m, test)
    return '—' if v is None else f'{v:.3f} / `{key.split("__win_")[0]}` / {n}'


def rank_cell(m):
    return ' · '.join('/'.join(number(m['quality'][h][k][1], 3) for k in ('rank', 'pic')) for h in HORIZONS)


def head_cell(m, horizon, stat='delta'):
    values = [head.get(stat, (0, None, None)) for head in m['quality'][horizon]['heads']]
    return ' / '.join(f'{number(value[1])}[{value[0]}]' for value in values)


def write_tables(lines, groups, evaluations, legacy_names, synchronization):
    lines.extend(['## 1. 覆盖与旧列排重', '',
        '覆盖为因子有限值的交易日和股日。两个市场和四个板块的评价日日历均为 566 日。旧列相关取逐日、同板块同股交集 Spearman 的时间平均，再按列取绝对值最大者。表中分组和列名后的整数为有效相关日数。', '',
        '| 候选 | 深主板 日/股日 | 创业板 日/股日 | 沪主板 日/股日 | 科创板 日/股日 |',
        '| --- | ---: | ---: | ---: | ---: |'])
    for name in CN:
        row = [CN[name]]
        for board in BOARDS:
            s = groups[board]['full']['candidates'].get(name)
            row.append(f'{s["days"]} / {s["rows"]:,}' if s else '—')
        lines.append('| ' + ' | '.join(row) + ' |')
    lines.extend(['', '各板块的精确旧列、B0 与原输入相关矩阵及股日分母见 JSON。下表按市场列出全窗最大相关，同时列出 OOF 最接近的旧族、原 I25、跳空或日收益对照中的一项。', ''])
    for market, label in MARKETS.items():
        lines.extend([f'### {label}', '', '| 候选 | 全窗 340/344 旧列 ρ | 全窗 B0 ρ | 折外原值或旧族 ρ |',
            '| --- | --- | --- | --- |'])
        for name, m in groups[market]['full']['candidates'].items():
            oof = groups[market]['oof']['candidates'][name]
            cells = [overlap_cell(m, lambda k: k in legacy_names[market]), overlap_cell(m, lambda k: k.startswith('b0_')),
                     overlap_cell(oof, lambda k: k not in legacy_names[market] and not k.startswith('b0_'))]
            lines.append(f'| {CN[name]} | ' + ' | '.join(cells) + ' |')
        lines.append('')
    lines.extend(['## 2. 四周期残差收益与控制后信息系数', '',
        '每格依次列上午、尾盘、T+1、T+3，周期内写 **RankIC / PIC**。前者对行业中性化标签做截面平均秩相关，后者同时从因子秩与标签秩剥离 B0、昨收益、跳空和适用的 I25、F、旧接力。均为交易日等权。每个值的配对日数及 HAC(5) 标准误见 JSON。T+ 各分段删失越过分段末日的持有期。', ''])
    for market, label in MARKETS.items():
        lines.extend([f'### {label}', '', '| 候选 | 折外 308 | 已看 176 | 末 82 日 |', '| --- | --- | --- | --- |'])
        for name in groups[market]['oof']['candidates']:
            cells = [rank_cell(groups[market][s]['candidates'][name]) for s in SEGMENTS]
            lines.append(f'| {CN[name]} | ' + ' | '.join(cells) + ' |')
        lines.append('')
    lines.extend(['## 3. B0 的配对扣费增量', '',
        '每格按 Top 1% / 2.5% / 5% 列净增量 bp，方括号内为配对日数。排序候选与 B0 在同股交集比较，各自取截面平均秩后按 1:1 相加。选股数向上取整并纳入边界并列，分别在沪、深市场或板块内排名。用签收报价窗恢复买卖侧的可见比例和价格，按计划资金计入成交与剩余持仓估值。跨日列使用历史收盘标记估值并估扣卖出费用。主判决窗口为竞价、拥挤与开盘负载的上午，其余为尾盘。JSON 保留四周期全部三档及板块结果。', ''])
    for market, label in MARKETS.items():
        for horizon, name_cn in [('morning', '上午'), ('close', '尾盘')]:
            lines.extend([f'### {label} {name_cn}', '', '| 候选 | 折外 308 | 已看 176 | 末 82 日 |', '| --- | --- | --- | --- |'])
            for name in groups[market]['oof']['candidates']:
                cells = [head_cell(groups[market][s]['candidates'][name], horizon) for s in SEGMENTS]
                lines.append(f'| {CN[name]} | ' + ' | '.join(cells) + ' |')
            lines.append('')
    lines.extend(['## 4. 冻结 B0 门控与等预算随机删减', '',
        '门控保留冻结 B0 的原 Top 名单。最多削减拥挤贡献最高的 20%，并把对应名义预算放现金。净值以原冻结头部名义额为分母。随机组从原名单等概率删除同数量的股票，报告解析期望净增量和同日期固定种子的随机样本风险。下尾为最差 5% 日期的平均净收益。', '',
        '| 市场 | 分段 | 市场加权残差成对积 | 行业加权残差成对积的行业均值 | 旧方向代理同符号比例 |',
        '| --- | --- | ---: | ---: | ---: |'])
    for market, label in MARKETS.items():
        for segment in SEGMENTS:
            vals = synchronization[market][segment]
            formatted = [f'{number(v, 4, False)} [{n}]' for n, v, _ in vals]
            lines.append(f'| {label} | {segment} | ' + ' | '.join(formatted) + ' |')
    lines.extend(['',
        '| 市场 | 门控 | 分段 | Top 1%/2.5%/5% 对等预算随机 bp[日] | Top 5% 胜率 B0→门控→随机 | Top 5% 下尾 bp B0→门控→随机 |',
        '| --- | --- | --- | --- | --- | --- |'])
    for market, label in MARKETS.items():
        for name in ('crowd_market', 'crowd_industry', 'crowd_old_direction'):
            for segment in SEGMENTS:
                m = groups[market][segment]['candidates'][name]
                h = head_of(m, name)
                risks = [h.get(k + '_risk', (None, None)) for k in ('base', 'candidate', 'random_draw')]
                wins = ' → '.join(number(100*r[0] if r[0] is not None else None, 1, False) + '%' for r in risks)
                tails = ' → '.join(number(r[1]) for r in risks)
                lines.append(f'| {label} | {CN[name]} | {segment} | {head_cell(m, "morning", "delta_random")} | {wins} | {tails} |')
    lines.extend(['', 'T+1 与 T+3 收盘估值净差按每个周期的 Top 1% / 2.5% / 5% 展示，方括号为有效配对日。', ''])
    for market, label in MARKETS.items():
        lines.extend([f'### {label} 跨日估值', '', '| 候选 | 折外 T+1 / T+3 | 已看 T+1 / T+3 | 末段 T+1 / T+3 |',
                      '| --- | --- | --- | --- |'])
        for name in groups[market]['oof']['candidates']:
            cells = [' · '.join(head_cell(groups[market][s]['candidates'][name], h) for h in ('t1', 't3'))
                     for s in SEGMENTS]
            lines.append(f'| {CN[name]} | ' + ' | '.join(cells) + ' |')
    lines.extend(['', '## 5. 晋级与淘汰', '',
        '每个市场和候选预先固定主统计为 Top 5% 日内净增量。门控以相同预算的随机期望为主统计，另核对完整 B0。采用折外单侧 HAC(5) 及跨市场候选 Holm 校正。晋级要求 p<0.05、通过 0.95 排重、两段历史核验均无负增量。排序候选额外要求折外 PIC 为正。', ''])
    promotions = [d for d in evaluations.values() if d['promotion']]
    if promotions:
        for d in promotions:
            lines.append(f'- **晋级 {MARKETS[d["market"]]} {CN[d["candidate"]]}**。折外 {d["day_count_mean_se"][0][1]:+.2f} bp，Holm p={d["holm_p"]:.3g}。进入二级前补 R-clock 审计。')
    else:
        lines.append('**晋级名单为空。**')
    lines.extend(['', '| 市场 | 淘汰候选 | 硬因 |', '| --- | --- | --- |'])
    for d in evaluations.values():
        if not d['promotion']:
            lines.append(f'| {MARKETS[d["market"]]} | {CN[d["candidate"]]} | ' + '，'.join(d['decision_reasons']) + ' |')


def attach_peers(result, peers):
    if not peers['peers_only'] or set(peers['groups']) != set(result['groups']):
        raise ValueError('peer pass does not belong to this market')
    for g, periods in result['groups'].items():
        for segment, block in periods.items():
            validated = peers['groups'][g][segment]['candidates']
            for name, metrics in block['candidates'].items():
                wider = validated.get(name, {}).get('overlap', {})
                if any(wider.get(k) != value for k, value in metrics['overlap'].items()):
                    raise ValueError(f'peer pass changed common statistic for {g} {segment} {name}')
                metrics['overlap'] = wider
    result['legacy_columns'] = peers['legacy_columns']
    result['legacy_names'] = peers['legacy_names']
    result['peer_pass_seconds'] = peers['compute_wall_seconds']


def write_atomic(path, contents):
    temporary = path.with_suffix(path.suffix + '.partial')
    temporary.write_text(contents, encoding='utf-8', newline='\n')
    temporary.replace(path)


def build(scratch, out, *, sh_file='sh-metrics.json', sz_file='sz-metrics.json', test_log='pytest-final.log',
          sh_peers=None, sz_peers=None):
    records = {k: json.loads((scratch / name).read_bytes()) for k, name in [('sse', sh_file), ('szse', sz_file)]}
    for key, name in [('sse', sh_peers), ('szse', sz_peers)]:
        if records[key]['peers_only']:
            raise ValueError('quality results missing')
        if name:
            attach_peers(records[key], json.loads((scratch / name).read_bytes()))
    groups = {g: block for result in records.values() for g, block in result['groups'].items()}
    if set(groups) != {*MARKETS, *BOARDS}:
        raise ValueError('both markets and all four boards are required')
    legacy_names = {k: frozenset(v['legacy_names']) for k, v in records.items()}
    evaluations = decide(groups)
    columns = {m: v['legacy_columns'] for m, v in records.items()}
    test_report = json.loads((scratch / (test_log + '.json')).read_bytes())
    if test_report['exit_code'] != 0:
        raise ValueError('Windows regression has not passed')
    full_old = columns == {'sse': 340, 'szse': 344}
    if not full_old:
        raise ValueError('both complete legacy panels are required')
    test_report = {k: test_report[k] for k in ('started_at', 'creation_flags', 'exit_code', 'wall_seconds')}
    test_report['stdout_sha256'] = hashlib.sha256((scratch / test_log).read_bytes()).hexdigest()
    execution = scratch / 'execution.json'
    metadata = dict(schema='sirui.stage1.eclock.v1', analysis_clock='historical_E_clock_offline',
        start='2024-07-01', end='2026-10-30', segments_days=dict(zip(SEGMENTS, (308, 176, 82))),
        top_fraction=(.01, .025, .05), metric_tuple=('n_dates', 'mean', 'HAC5_SE'),
        fee_bp={'buy': .9, 'sell': 5.9}, holdout_dates_read=0, doris_queries=0, server_temp_files_created=0,
        legacy_bank_complete=full_old, legacy_columns=columns, legacy_names={k: sorted(v) for k, v in legacy_names.items()},
        source_manifests=META, b0_registries=REGISTRY,
        native_compute_seconds={k: v['compute_wall_seconds'] for k, v in records.items()},
        native_peer_pass_seconds={k: v.get('peer_pass_seconds') for k, v in records.items()},
        execution=json.loads(execution.read_bytes()) if execution.exists() else None, windows_test=test_report,
        market_sync_order=('market_weighted_pairs', 'mean_industry_weighted_pairs', 'old_market_same_sign_pairs'),
        market_sync={k: v['market_sync'] for k, v in records.items()}, decisions=list(evaluations.values()), groups=groups)
    machine = out.with_suffix('.json')
    count = sum(d['promotion'] for d in evaluations.values())
    lines = ['# 二代开盘因子 Stage 1 双市 E-clock 全窗初筛', '',
        f'**在 566 个历史交易日完成两市四板初筛，{count} 个市场×候选过线。** 研究窗为 2024-07-01 至 2026-10-30。候选选择只使用 308 个研发折外日。176 个已看日与末 82 日用于检验稳健性。结果采用历史 **E-clock 离线初筛口径**。所有晋级项进入二级前须补 R-clock 接收、水位和计算完成凭证。 [结构化证据](' + machine.name + ')', '',
        '复用双方已签收的 09:30–09:35 开盘银行、B0 冻结登记和已有报价窗口。`I25` 取 `fc__auction_imbalance_001_01__mkt_{szse,sse}`。F54、F70、F72 分别为算法证据占比、算法方向与交易流对齐、算法主动性三组原列的买侧减卖侧。沪市使用 `f54_algo_union_strength`、`f70_algo_tradeflow8_align`、`f72_algo_aggressive`，每列拼接 `__side_{buy,sell}__den_all_orders__win_0930_0935`。深市对应列另带 `old__` 前缀。列值是有正负方向的证据差。', '',
        f'排重使用深市 {columns["szse"]}/344 列、沪市 {columns["sse"]}/340 列。研发折外为 2024-07-01–2025-09-30，已看为 2025-10-09–2026-06-30，末段为 2026-07-01–2026-10-30。7 月 1 日前有 20 个交易日仅用于特征预热。停牌、缺证、零分母和未成熟标签按实际口径保留缺值。盘中多截点分向流和母单进度按任务分工归 Stage 2。', '']
    for label, prefix in [('竞价承接', 'auction_'), ('跨日接力', 'relay_'), ('拥挤门控', 'crowd_'),
                          ('深市负载', 'load_'), ('双市日线量价', 'price_')]:
        choices = [d for d in evaluations.values() if d['candidate'].startswith(prefix)
                   and (prefix != 'crowd_' or gate(d['candidate'])) and d['day_count_mean_se'][0][1] is not None]
        if choices:
            first = max(choices, key=lambda d: d['day_count_mean_se'][0][1])
            d0, d1, d2 = first['day_count_mean_se']
            h = head_of(groups[first['market']]['oof']['candidates'][first['candidate']], first['candidate'])
            benchmark = '等预算随机' if gate(first['candidate']) else 'B0'
            benchmark_level = h['random_expected' if gate(first['candidate']) else 'base'][1]
            lines.append(f'- **{label}**。主指标折外最高为{MARKETS[first["market"]]} {CN[first["candidate"]]} '
                         f'{number(d0[1])} bp（{d0[0]} 日，{benchmark} {number(benchmark_level)} bp，'
                         f'候选 {number(h["candidate"][1])} bp），已看和末 82 日分别 {number(d1[1])}、{number(d2[1])} bp。')
    lines.append('')
    write_tables(lines, groups, evaluations, legacy_names, metadata['market_sync'])
    lines.extend(['', '## 6. 科学口径与复现', '',
        '- 竞价 `I25` 和三个 F 按市场当日截面做均值标准化。接力对最近三交易日同股 F54 权重 1、1/2、1/4。旧接力用正式定义的 T−5 至 T−1 等权 F54，五日均须有效。衰减代理乘昨方向符号，今开盘跳空以同板块所属申万行业当日均值或市场均值作对照。',
        '- F54 的过去 20 日标准差须有至少 10 个样本。当日 F54 除历史尺度后截在 ±8。市场及行业超出市场的共同流均剔除自身，用过去 20 日中至少 10 日估计两项载荷，固定岭惩罚 0.05。成对残差按昨收×昨量的平方根加权。市场及行业的逐股拥挤度是本股残差乘其余证券的加权残差均值。把单股贡献最高者削减后和等预算随机比较。旧 `FAM-CROWD-SYNC-001` 以方向和市场共同流代理重建，分钟级共同启动项缺签收。',
        '- 深市负载从累计计数差分，使用 09:31–09:35 五个开盘撤单/挂单比做直线斜率，09:30、09:32、09:35 三个累计撤后提交点做时间二阶差。前日 13:00 至 13:05 分别比 11:25 至 11:30、14:52 至 14:57 挂单增量。日线对照只用历史日闭合值，分别为昨开收反转、昨振幅、昨量相对更早历史对数均量、昨收在昨高低中的相对位置、五日官方前收口径反转。',
        '- 上午使用 11:00–11:30，尾盘使用 14:27–14:57 的原 B0 报价窗。进场为 09:35–09:36。签收窗先估买入比例，再估已买数量可卖比例。回转部分按价格差和实际两腿费计入，卖出费按卖出额扣。未回转部分只扣买入费。上午先用签收中间价，在不能从已投影字段恢复时依次用同窗实际买一或卖一价作盯市。尾盘余仓用同日收盘价。未买入预算留现金，组合以原计划资金为分母。报价未知且组合涉及该股时，整日留缺。报价复盘未建账户级现金、旧库存和排队账簿。T+1/T+3 乘逐日 `close / prev_close` 串接，以收盘标记估扣两腿费用，退出成交量未获签收。',
        '- `stage1_eclock_sources.py` 复用原生 MinIO 账户读取，按 `matrix_day` 的 COMMIT/receipt、列集合及股票键合同读取开盘银行，按 `Inputs.predictions` 的 25 成员 float64 等权合同复原 OOF，直接使用签收 Test 集成。申万快照沿用 `industry_for_days` 的严格历史选择。`stage1_eclock_pack.py` 用签收标签的适格股键对账 B0，直接复用 `window_side_fill` 恢复报价。C++ 使用前序 C2 的 `relay`、`CrossSection`、双侧 `partial_rank_ic`、交易日 HAC 及公共 `c1::average_rank`。',
        '- 服务器一账户一个只读读取进程，单核亲和、`nice 19`，地址空间限制约 3.81 GiB，Arrow 与 BLAS 单线程。全程零 Doris，零新增服务器临时文件。宽列只传保留精确并列及缺失的序数，工作站计算交集秩和全窗统计。',
        '- Windows 使用 `run_windows_pytest.py` 的独立进程，覆盖未来扰动、当日收盘字段扰动、滞后缺失、未成熟标签、费用、覆盖报价和越窗拒绝。C++ 原生评价入口清空 PATH 和 Python 环境运行。',
        '', '```bash', 'python scripts/stage1_eclock_sources.py "$scratch"',
        'python scripts/stage1_eclock_sources.py "$scratch" --all-peers',
        'c++ -std=c++20 -O3 -pthread scripts/native/stage1_eclock.cpp 因子/algobench/native/intraday_ml/evaluation.cpp -o stage1_eclock',
        'python scripts/stage1_eclock_pack.py "$scratch" sz "$scratch/sz.bin" --wide',
        'python scripts/stage1_eclock_pack.py "$scratch" sh "$scratch/sh.bin" --wide',
        './stage1_eclock "$scratch/sz.bin" sz > "$scratch/sz-metrics.json"',
        './stage1_eclock "$scratch/sh.bin" sh > "$scratch/sh-metrics.json"',
        'python scripts/stage1_eclock_report.py "$scratch" reports/2026-11/2026-11-27-v2-stage1-eclock-prescreen.md',
        '```', '', 'Windows 验证命令使用本轮独立的临时目录。', '', '```powershell',
        'python scripts/run_windows_pytest.py --log "$scratch/pytest-final.log" --timeout 300 -- scripts/tests/test_stage1_eclock.py --basetemp "$scratch/pytest-final" -v --tb=short',
        '```', ''])
    write_atomic(machine, json.dumps(metadata, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n')
    write_atomic(out, '\n'.join(lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scratch', type=Path)
    parser.add_argument('report', type=Path)
    parser.add_argument('--sh-file', default='sh-metrics.json')
    parser.add_argument('--sz-file', default='sz-metrics.json')
    parser.add_argument('--sh-peers')
    parser.add_argument('--sz-peers')
    parser.add_argument('--test-log', default='pytest-final.log')
    args = parser.parse_args()
    build(args.scratch, args.report, sh_file=args.sh_file, sz_file=args.sz_file, test_log=args.test_log,
          sh_peers=args.sh_peers, sz_peers=args.sz_peers)


if __name__ == '__main__':
    main()
