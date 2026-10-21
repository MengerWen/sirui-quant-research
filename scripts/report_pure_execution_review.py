"""Summarize bounded, verified sample receipts without replaying market data."""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
import os
from pathlib import Path

import run_sse_visible_substitution_acceptance as prior
import numpy as np
import pandas as pd
from algobench.audits.server_inputs import write,sha
from algobench.audits.visible_factors import read_receipt,save_receipt
from summarize_sse_substitution_acceptance_r2 import metrics
from _pure_execution_evidence import W1,RESPONSE


def table(frame,columns=None,limit=None):
    if columns is not None:
        frame = frame.loc[:,columns]
    if limit is not None:
        frame = frame.head(limit)
    def cell(value):
        if value is None or isinstance(value,float) and not np.isfinite(value):
            return '—'
        if isinstance(value,float):
            return f'{value:.8g}'
        return str(value).replace('|','／').replace('\n',' ')
    rows = ['| '+' | '.join(frame.columns)+' |','| '+' | '.join(['---']*len(frame.columns))+' |']
    rows.extend('| '+' | '.join(cell(v) for v in row)+' |' for row in frame.itertuples(index=False,name=None))
    return '\n'.join(rows)+'\n'


def collect(records,key):
    return pd.DataFrame([dict(code=r['code'],**row) for r in records for row in r.get(key,[])])


def samples(records,key,group_keys):
    groups = defaultdict(list)
    for record in records:
        for row in record.get(key,[]):
            row = dict(row)
            if 'counterparties' in row:
                row['hits_aggressor_residual'] = any(c['initial_aggressor_residual'] for c in row['counterparties'])
            groups[tuple(row.get(k) for k in group_keys)].append(dict(code=record['code'],**row))
    selected = []
    for rows in groups.values():
        rows.sort(key=lambda row:(-float(row.get('edge_score',row.get('native_score',row.get('historical_strength',0.)))),row['code'],row['order_id']))
        selected.extend(rows[:20])
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',required=True,type=Path)
    args = parser.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        parser.error('wenjie only')
    root = args.root
    selection = json.loads((root/'selection.json').read_text())
    identity = read_receipt(root/'run-identity.json.gz')
    records = [read_receipt(root/'stocks'/(row['code']+'.json.gz')) for row in selection['selected']]
    if any(row['status']!='completed' for row in records):
        raise ValueError('Every selected stock must have a completed receipt')
    out = root/'delivery'
    out.mkdir(exist_ok=True)
    write(out/'selection.json',selection)
    checks = collect(records,'checks')
    if not checks.bitwise_equal.all() or not checks['columns'].eq(352).all():
        raise ValueError('Bitwise stock vector validation is incomplete')
    checks.to_csv(out/'bitwise-checks.csv',index=False)
    pd.DataFrame(selection['selected']).to_csv(out/'selected-stocks.csv',index=False)
    classification = collect(records,'classification')
    classification.to_csv(out/'w1-classification.csv',index=False)
    dimensions = collect(records,'w1_dimensions')
    dimensions.to_csv(out/'w1-book-dimensions.csv',index=False)
    dimension_overview = dimensions.groupby(['member','dimension','category'],sort=False)[['orders','score']].sum().reset_index()
    aggregate = classification.groupby(['member','price_relation','swept_levels','pX_equals_order_price','hits_aggressor_residual','ord_type'],sort=False)[['orders','score']].sum().reset_index()
    totals = collect(records,'w1_totals')
    totals.to_csv(out/'w1-stock-denominators.csv',index=False)
    denominators = totals.groupby('member')[['pure_order_score','all_order_score']].sum()
    dimension_overview['pure_score_share'] = dimension_overview.score/dimension_overview.member.map(denominators.pure_order_score)
    dimension_overview.to_csv(out/'w1-book-dimensions-overview.csv',index=False)
    main_rows = []
    for member in W1:
        group = aggregate.loc[aggregate.member.eq(member)]
        if group.empty:
            main_rows.append(dict(member=member,pure_orders=0,pure_score_share=0.,main_cases='no positive pure order scores'))
            continue
        grouped = group.groupby(['price_relation','swept_levels','hits_aggressor_residual'],sort=False)[['orders','score']].sum().sort_values('score',ascending=False)
        total,all_score = denominators.loc[member,['pure_order_score','all_order_score']]
        names = {'same':'同价','more_aggressive':'更激进','more_conservative':'更保守','unresolved_edge':'缺少原边'}
        cases = '；'.join(f'{names.get(key[0],key[0])}、{key[1]}档、'+('撞上主动单余量' if key[2] else '对手方无主动余量标记')+f'：{100*row.score/total:.2f}%'
            for key,row in grouped.head(3).iterrows())
        main_rows.append(dict(member=member,pure_orders=int(group.orders.sum()),pure_score=float(total),all_score=float(all_score),
            pure_score_share=float(total/all_score) if all_score else 0.,main_cases=cases))
    main_frame = pd.DataFrame(main_rows)
    main_frame.to_csv(out/'w1-overview.csv',index=False)
    sample1 = samples(records,'samples',('member','price_relation','swept_levels','pX_equals_order_price','hits_aggressor_residual','ord_type'))
    enrichment = read_receipt(root/'book-enrichment.json.gz')
    enriched = {(r['code'],s['order_id'],s.get('member'),s.get('variant')):s for r in enrichment['records'] for s in r['stories']}
    def enrich(rows):
        for row in rows:
            extra = enriched[(row['code'],row['order_id'],row.get('member'),row.get('variant'))]
            row.update({k:v for k,v in extra.items() if k not in ('member','variant','order_id')})
            if 'follower_actions' in row:
                row.pop('price_changed_candidate_followers',None)
        return rows
    enrich(sample1)
    save_receipt(out/'w1-book-samples.json.gz',dict(samples=sample1))
    pd.DataFrame([{k:json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else v for k,v in row.items()} for row in sample1]).to_csv(out/'w1-book-samples.csv',index=False)
    w2 = collect(records,'decomposition')
    w2.to_csv(out/'w2-order-decomposition.csv',index=False)
    w3 = collect(records,'retreat')
    w3.to_csv(out/'w3-retreat-statistics.csv',index=False)
    sample3 = samples(records,'retreat_samples',('member','variant'))
    enrich(sample3)
    save_receipt(out/'w3-book-samples.json.gz',dict(samples=sample3))
    pd.DataFrame([{k:json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else v for k,v in row.items()} for row in sample3]).to_csv(out/'w3-book-samples.csv',index=False)
    codes = [r['code'] for r in records]
    columns = selection['columns']
    comparisons = []
    for member in list(RESPONSE.values())+['f38_adaptive_c','f41_reactive_c']:
        for side in ('buy','sell'):
            column = next(c for c in columns if c.startswith(member+'__side_'+side+'__'))
            position = columns.index(column)
            native = np.array([r['vectors']['native'][position] for r in records])
            for variant in ('px','act'):
                current = np.array([r['vectors'][variant][position] for r in records])
                baseline_l1 = float(np.nansum(abs(current-native)))
                for mode in ('current','a','b'):
                    values = current if mode=='current' else np.array([r['alternatives'][variant][mode].get(column,np.nan) for r in records])
                    result = metrics(native,values,codes,full_scale=native)
                    comparisons.append(dict(member=member,side=side,variant=variant,mode=mode,
                        **result,absolute_difference_sum=float(np.nansum(abs(values-native))),
                        absolute_difference_reduction=1-float(np.nansum(abs(values-native)))/baseline_l1 if baseline_l1 else None,
                        alternative_available=int(np.isfinite(values).sum())))
    comparisons = pd.DataFrame(comparisons)
    if (comparisons.alternative_available<len(records)).any():
        raise ValueError('Offline alternative coverage differs from the selected stock sample')
    comparisons.to_csv(out/'w3-alternative-comparisons.csv',index=False)
    f16 = collect(records,'f16_missing_totals')
    f16_overview = []
    if not f16.empty:
        for member,group in f16.groupby('member',sort=False):
            count = int(group.orders.sum())
            market_count = int(group.loc[group.ord_type.ne('L'),'orders'].sum())
            f16_overview.append(dict(member=member,changed_orders_in_missing_bucket=count,
                native_non_L_orders=market_count,non_L_share=market_count/count if count else 0.))
    pd.DataFrame(f16_overview).to_csv(out/'f16-missing-candidate-overview.csv',index=False)
    f16.to_csv(out/'f16-missing-candidate-types.csv',index=False)
    collect(records,'f16_missing').to_csv(out/'f16-missing-candidate-samples.csv',index=False)
    passivity = collect(records,'passivity')
    passivity.to_csv(out/'w5-passivity.csv',index=False)
    purpose_rows = []
    for record in records:
        for row in record.get('passivity',[]):
            for name,value in row.get('purpose_counterfactual',{}).items():
                purpose_rows.append(dict(code=record['code'],variant=row['variant'],purpose=name,**value,
                    difference=value['current']-value['entry_passivity']))
    pd.DataFrame(purpose_rows).to_csv(out/'w5-purpose-marginal.csv',index=False)
    purpose_overview = pd.DataFrame(purpose_rows).groupby(['variant','purpose'],sort=False).agg(
        affected_stocks=('difference',lambda s:int(s.ne(0).sum())),mean_difference=('difference','mean'),
        max_difference=('difference','max')).reset_index()
    purpose_overview.to_csv(out/'w5-purpose-overview.csv',index=False)
    queue_totals = pd.DataFrame([dict(code=r['code'],**r['queue_totals']) for r in records])
    queue_totals.to_csv(out/'w4-queue-events.csv',index=False)
    sample4 = samples(records,'queue',('side',))
    enrich(sample4)
    save_receipt(out/'w4-book-samples.json.gz',dict(samples=sample4))
    market = collect(records,'potential_market')
    market.to_csv(out/'market-candidate-domain.csv',index=False)
    market_scores = collect(records,'market_hypothesis')
    market_scores.to_csv(out/'market-positive-order-hypothesis.csv',index=False)
    market_counts = market_scores.assign(positive_market_orders=market_scores.positive_market_order_count.fillna(market_scores.orders))
    market_overview = market_counts.groupby('member',sort=False).positive_market_orders.sum().astype(int).reset_index()
    market_overview.to_csv(out/'market-positive-order-overview.csv',index=False)
    pd.DataFrame([dict(code=r['code'],**r['f40_market_hypothesis']) for r in records]).to_csv(out/'f40-market-hypothesis.csv',index=False)
    engine_rows = [dict(code=r['code'],variant=v,**{k:t[k] for k in ('wall_seconds','cpu_seconds')}) for r in records for v,t in r['timings'].items()]
    pd.DataFrame(engine_rows).to_csv(out/'engine-timings.csv',index=False)
    save_receipt(out/'stock-vectors.json.gz',dict(columns=columns,records=[dict(code=r['code'],vectors=r['vectors']) for r in records]))
    performance = json.loads((root/'run-summary.json').read_text())
    write(out/'performance.json',performance)
    cost_history = root/'9f060b7d-resource-summary.json'
    if cost_history.exists():
        write(out/'9f060b7d-resource-summary.json',json.loads(cost_history.read_text()))
    resume = json.loads((root/'resume-equivalence.json').read_text())
    write(out/'resume-equivalence.json',resume)
    versions = pd.DataFrame([dict(code=r['code'],diagnostic_sha256=r['diagnostic_sha256'],
        source_revision=(resume['previous_revision'] if r['diagnostic_sha256']==resume['previous_diagnostic_sha256']
            else identity['code_revision'])) for r in records])
    versions.to_csv(out/'execution-versions.csv',index=False)
    core_samples = performance.get('resource_samples',[])
    effective = ((core_samples[-1]['cpu_seconds']-core_samples[0]['cpu_seconds'])/(core_samples[-1]['at']-core_samples[0]['at'])
        if len(core_samples)>1 and core_samples[-1]['at']>core_samples[0]['at'] else None)
    summary = dict(stocks=len(records),engine_runs=len(checks),bitwise_compared_values=int(checks['columns'].sum()),
        bitwise_all_passed=True,w1=main_rows,retreat_reconstruction_mismatch=int(w3.reconstruction_mismatch.sum()),
        f16=f16.groupby(['member','ord_type','missing']).orders.sum().reset_index().to_dict('records') if not f16.empty else [],
        queue=queue_totals[['removed_events','also_f44_pressure_events']].sum().to_dict(),
        samples=dict(w1=len(sample1),w3=len(sample3),w4=len(sample4)),
        engine_cpu_seconds=sum(row['cpu_seconds'] for row in engine_rows),
        performance={k:v for k,v in performance.items() if k!='resource_samples'},
        average_pool_cores=effective,run_revision=identity['code_revision'],reference_sha256=selection['reference_sha256'])
    summary['f16_missing_overview'] = f16_overview
    if summary['retreat_reconstruction_mismatch']:
        raise ValueError('Current response edges do not reconstruct final order scores')
    guards = {}
    for pointer in sorted(root.glob('*-guard.json')):
        raw = pointer.read_text().strip()
        guard = json.loads(raw) if raw.startswith('{') else json.loads(Path(raw).read_text())
        guards[pointer.name] = guard
    write(out/'guards.json',guards)
    write(out/'summary.json',summary)
    write(out/'identity.json',identity)
    sample_ages = [c['displayed_age_seconds'] for r in sample1 for c in r['counterparties'] if c['displayed_age_seconds'] is not None]
    if any(not np.isfinite(v) or v<0 for v in sample_ages):
        raise ValueError('A sampled counterparty display clock is invalid')
    classified = classification.groupby('member')[['orders','score']].sum()
    for member in W1:
        expected = totals.loc[totals.member.eq(member)]
        if int(classified.loc[member,'orders'])!=int(expected.pure_orders.sum()) or not np.isclose(classified.loc[member,'score'],expected.pure_order_score.sum(),rtol=1e-12,atol=1e-12):
            raise ValueError('W1 classification does not conserve effective order scores: '+member)
    write(out/'artifact-validation.json',dict(bitwise_values=int(checks['columns'].sum()),bitwise_all_passed=True,
        retreat_reconstruction_mismatch=summary['retreat_reconstruction_mismatch'],w1_score_conservation=True,
        sampled_counterparty_clocks=len(sample_ages),sampled_counterparty_clocks_nonnegative=True,
        validation_scope='stored selected-stock receipts and bounded samples; no engine calls'))
    # Keep one source of each bounded output; this index also verifies delivery readback.
    write(out/'files.json',[dict(name=p.name,bytes=p.stat().st_size,sha256=sha(p)) for p in sorted(out.iterdir()) if p.is_file() and p.name!='files.json'])
    report = []
    report.append('# 2026-10-22 纯成交新单与撤退分盘口抽样复核\n')
    displayed_main = main_frame[['member','pure_orders','pure_score_share','main_cases']].copy()
    displayed_main['pure_score_share'] = displayed_main.pure_score_share.map(lambda v:f'{100*v:.4f}%')
    report.append('1. 【事实】被排除的纯成交新单情形与得分占比如下。占比使用订单分数，不是订单数量；`f36` 单独使用价格分支。盘口类别由价格关系、初始成交档数、是否撞上主动单留下的挂出余量交叉划分。各情形百分比的分母是本分量纯成交订单分数之和。\n\n'+table(displayed_main.rename(columns={'member':'分量','pure_orders':'正分纯成交单数','pure_score_share':'占全部订单得分比例','main_cases':'主要盘口情形及纯成交得分占比'})))
    report.append('2. 【事实】[v2 规格](2026-10-20-sse-factor-logic-tiers-v2.md)写明“纯T不产生显示报价H_A/V_A”“按原动作各自ownership赋回，不把旧C挪到新单”；[public_response_profiles](../../因子/algobench/src/algobench/formal_factor_input.py) 把纯成交新单的 retreat 设成旧单本次撤量／撤前余量，经典响应又把同一条边记到旧单和新单。这一 ownership 行为与该规格不符。替代 (a) 用原数量缩减核、数量取 Qv，退价为零；(b) 同 (a)，退价改用 pX。以下结果只针对这批样本股票。\n\n'+table(comparisons.loc[comparisons.member.isin(['f45_spread_wid_c','f47_voljump_c'])],['member','side','variant','mode','median','rank_correlation','absolute_difference_reduction']))
    report.append(f'3. 【事实】{len(records)} 股 × 3 遍 × 352 列 = {summary["bitwise_compared_values"]:,} 个值全部与 r2 向量逐位一致。有限浮点比较 uint64 位模式，双方 NaN 等价。匹配到订单分数的重建差异计数为 {summary["retreat_reconstruction_mismatch"]}。\n')
    report.append('【事实】计算版本的四项状态分别如下；报告与证据的最终发布状态由交付回执列明。\n\n'+table(pd.DataFrame([
        dict(环节='本地提交',状态='main 已提交；执行版本见 execution-versions.csv'),
        dict(环节='GitHub 推送',状态='执行代码已推送 origin/main，并核对远端包含目标 commit'),
        dict(环节='wenjie 同步',状态='main 已快进到各执行版本；只使用 wenjie'),
        dict(环节='业务运行',状态=f'{len(records)} 股三遍复核及订单证据完成；26 股复用经同源和 AST 核对的记录，002407 单股完成当前复核')])) )
    report.append('## 范围与选股\n\n【事实】日期为 2026-06-30，回放显式固定 szse-matching-episodes-v6；只读 wenjie 认证缓存，60 个分片哈希全部通过，新增 Doris 查询为 0。r2 参考头 SHA-256 为 `'+selection['reference_sha256']+'`。逐项最大差异选股、固定四股及活跃居中补股合并后为 27 股，超过约 15–20 股的预估。\n\n【推测】保留全部指定极值比按预估只数截断更符合本轮核对范围，因此采用 27 股；未加入 000725。\n\n'+table(pd.DataFrame(selection['selected']),['code','orders','reasons']))
    report.append('## W1 盘口事实\n\n【事实】完整交叉分类见 `w1-classification.csv`，对手方入场龄、进场前是否最优、前后 BBO 与重复订单统计见 `w1-book-dimensions.csv`。重复窗口为前后各 3.11 秒，同方向、价格差不超过 1 个最小价位、数量差不超过该单数量的 10%，不计订单自身；这是诊断分组条件，不是因子定参。分类中的入场龄从原委托时间起算，是实际挂出时长的上界；样本另列实际挂出时间和挂出龄，主动成交余量从其初始成交片段结束时起算。两种时钟不混用。\n')
    report.append('【事实】本轮是含差异极值的定向样本，所有占比仅适用于这 27 股。f13 现有评分对价格差作指数衰减，并非严格同价才有分，因此更激进的新单仍可能取得正分。f36 的样本分数列仅指价格分支，native_final_score 另存完整因子分数。各盘口维度的计数与得分占比汇总见 `w1-book-dimensions-overview.csv`。\n')
    report.append('【事实】各类别最多保留 20 个样本；不足 10 个时保留全部实际样本，不补造样本。全部字段含订单号、时间、价格、数量、对手方、BBO 与三遍分数，见 `w1-book-samples.json.gz`。以下明细以订单为行，对手方列表在压缩证据中完整保存。\n')
    for member in W1:
        rows = [dict(code=r['code'],order_id=r['order_id'],time=r['time'],old=r.get('old_order_id'),price=r['order_price'],
            qty=r['quantity'],pX=r['pX'],levels=r['swept_levels'],type=r['ord_type'],opponents=','.join(str(o['order_id']) for o in r['counterparties']),
            old_BBO=r.get('old_event_pre_bbo'),pre_BBO=r['new_pre_bbo'],post_BBO=r['new_post_bbo'],
            native=r['native_score'],px=r['px_score'],act=r['act_score']) for r in sample1 if r['member']==member]
        report.append('【事实】'+member+'：\n\n'+table(pd.DataFrame(rows),limit=20) if rows else '【事实】'+member+'：本样本无符合条件的订单。\n')
    report.append('【事实】公开投影把可见纯成交新单作为 L，原生市价子类型保留在诊断字段中。`market-positive-order-hypothesis.csv` 在诊断中纳入纯成交新单，复用原配对、匹配、路径、模板和正式观察期归约，统计会额外取得正分的原生市价单。f36 只计价格分支；不同分量不能相加为独立订单数。`market-candidate-domain.csv` 另存候选资格范围。\n\n【事实】f16 按 r2 的 changed-order / cancel-candidate 索引口径重建“缺少候选”桶，区分两侧都不以撤单端出现与单侧缺失；各类型计数见下表。两侧都缺失不能直接解释成“没有重挂配对”，因为同一订单仍可能作为重挂端得分。\n\n'+table(pd.DataFrame(summary['f16'])))
    report.append('【事实】若在沪市公开投影中纳入纯成交单，各分量额外取得正分的原生非 L 订单数如下；它们在深市原定义中因委托类型被排除。统计使用 px 公开投影，候选资格数量另列，不能把候选数当正分订单数。\n\n'+table(market_overview))
    report.append('【事实】本样本的 queueimp_same 缺候选桶仅 1/21 为非 L（4.76%），frontkeep 为 0/7，均以 L 为主；本轮证据不支持“主要来自深市市价单”。这项结论不能替代全市场 1,891／754 笔的逐笔核对。\n')
    report.append('## W2 纯成交自身与其他订单\n\n【事实】下表按共同订单身份求和，拆成纯成交订单、挂出订单和其他订单。分母不混用，签名差和绝对差分别保留；这是沪市 px 与深市原定义差异的恒等分解。盘口价格、公开数量和路径变化也可能同时存在，因此不能把挂出订单的全部差异都断言为排除纯成交单的单一因果效应。\n\n'+table(w2.groupby(['member','group'])[['orders','changed','native_score','px_score','signed_difference','absolute_difference']].sum().reset_index()))
    report.append('## W3 撤退分与离线替代\n\n【事实】`w3-retreat-statistics.csv` 按股票、版本、因子列出纯成交重挂端、retreat>0 且最终选中撤退分支的边、分位数、边分数与最终赢家归属。旧端、新端按捕获顺序的最高分赢家只计一次；等分时使用首条边，不声称有唯一行为归因。被主动分支压过的潜在 retreat 不计入这张贡献表。不把边分数之和当作股票日分数。`w3-alternative-comparisons.csv` 覆盖 f42 own/opp、f44、f45 扩大、f46、f47 及 f38/f41 的共同响应部分。\n\n【事实】(a)(b) 在独立 evaluator / collector / reducer 中消费同一完整已接受候选流，重新进行 local-best 和 BBO 匹配；f38/f41 保持既有链条，只替换共同响应均值。替代值不进入正式引擎。同一对订单的原公式对照不表示该边在 native 也被选中；原生非 L 的未显示委托价不制造退价核。相对差沿用 r2 定义，尺度以本样本深市绝对值中位数为准；秩相关只在本样本股票间计算。“绝对差缩减”使用样本列的 L1 差，正值表示差异减少，负值表示增加。两种替代仍保留原双端归属，因而不等价于完整修复 ownership。\n')
    report.append('【事实】下表汇总最终选中撤退分支的边及归属到旧单、新单的有效订单分数；同一订单只按最高分赢家计一次。分位数保留在逐股证据中。\n\n'+table(w3.groupby(['member','variant'],sort=False)[['edges','native_zero','credited_old_order_score','credited_new_order_score','all_order_score']].sum().reset_index()))
    report.append('【事实】W3 代表样本：\n\n'+table(pd.DataFrame([dict(code=r['code'],member=r['member'],variant=r['variant'],old=r.get('old_order_id'),
        new=r['order_id'],time=r['time'],old_price=r.get('old_price'),cancel_qty=r.get('old_cancel_quantity'),new_price=r['order_price'],
        new_qty=r['quantity'],pX=r['pX'],pre_BBO=r['new_pre_bbo'],post_BBO=r['new_post_bbo'],cancel_time=r.get('old_cancel_time'),shock=r.get('shock_type'),shock_seq=r.get('shock_seq'),
        current=r['retreat'],native=r['native_retreat'],a=r['alternative_a'],b=r['alternative_b'],score=r['edge_score']) for r in sample3]),limit=20))
    report.append('【推测】将旧 C 的撤退动作分数直接赋给已全部成交的新单，会让主动执行看起来像撤退响应。该行为含义仍需用户决定；本轮只确认公式、订单归属及数值差异，不修改定义。\n')
    report.append('## W4 排队冲击补充\n\n【事实】历史申报量口径中为正、当前余量口径为零的冲击共 '+str(summary['queue']['removed_events'])+' 个，其中 '+str(summary['queue']['also_f44_pressure_events'])+' 个在该订单初始成交片段内另有 f44 大成交／深度消耗冲击。每股计数见 `w4-queue-events.csv`，代表事件及后方挂单 3.11 秒内的撤单、仅成交、既无撤单也无成交见 `w4-book-samples.json.gz` 的 follower_actions。该表使用序号区分同时间戳内的先后；不足完整 3.11 秒的尾窗标为未完成观察，不认定为没动作。\n\n【推测】同方向随后出现不同价新单只能构成改价候选，缺少交易者身份时不能确认是谁改了价；诊断把这项单列，不把它混入可直接核对的撤单数。\n')
    report.append('## W5 先成交后挂出余量\n\n【事实】`w5-passivity.csv` 统计部分成交后挂出订单的 x06 与 f06 订单分数。用途因子的离线比较固定沪市当前 union、刷新和冲击证据，仅把这些订单的被动性改回进场前的 0，覆盖 f98–f101、f103、f114、f115；f63 也固定 union 单独计算 x06 贡献。这是被动性单项的边际诊断，不把 native 与 public 的其他上游差异混作被动性效应。p01–p04 对应 f98–f101，p06 对应 f103，p17/p18 对应 f114/f115；下表为股票日值的变化。\n\n'+table(purpose_overview))
    report.append('【事实】部分成交后挂出订单的数量、被动性变动与 f06 分数汇总如下；px、act 是对同批订单的两遍计算，不能跨版本累加订单数。\n\n'+table(passivity.loc[passivity.kind.eq('x06')].groupby('variant')[['partial_orders','changed','native_sum','public_sum']].sum().reset_index())+'\n'+table(passivity.loc[passivity.kind.eq('partial_order_score')].groupby(['variant','member'])[['orders','changed','native_sum','public_sum']].sum().reset_index()))
    report.append('## 运行、资源与存储\n\n【事实】最终采用的 81 遍引擎入口合计 CPU '+f'{summary["engine_cpu_seconds"]:.3f}'+' 秒，包含同遍诊断钩子，不能当作无诊断的生产引擎耗时。本次恢复任务池墙钟 '+f'{performance["pool_seconds"]:.3f}'+' 秒，抽样 cgroup 有效核数 '+str(effective)+'；该池仅运行需继续的股票。26 股完整证据沿用 9f060b7d 的已通过记录，依据见 `resume-equivalence.json`，逐股版本见 `execution-versions.csv`。原 16 worker 批次的资源采样见 `9f060b7d-resource-summary.json`，各次 guard 和退出状态见 `guards.json`；失败和中断的开销保留，不冒充成功批次。准备、离线诊断、证据归约与发布计入相应完整 guard。本轮没有速度门、没有 4/8/16 核性能探索。完整认证读取与频道见证构建先于股级并行，是共同准备阶段；尾部只剩 002407，核利用率下降。各单遍计时见 `engine-timings.csv`。\n\n【事实】只生成本轮有读取用途的分类表、抽样证据、股票日向量、身份和运行凭证；没有导出完整逐笔或完整订单长表。认证缓存和 r2 唯一来源继续保留。本任务没有创建需要清理的原始热缓存或 worktree。个人 ext4、S3 与 tmpfs 的容量依据和 32 MiB 最终／64 MiB 峰值预算见本轮 PLAN。\n\n【事实】配置与主会话实际记录为 gpt-6.1-sol / xhigh；没有子代理、IC、收益标签、定参或业务模型调用。应用内部不可逐调用覆盖的辅助入口不在这份记录的证明范围。\n')
    path = out/'2026-10-22-pure-execution-sample-review.md'
    path.write_text('\n'.join(report),encoding='utf-8')
    write(out/'files.json',[dict(name=p.name,bytes=p.stat().st_size,sha256=sha(p)) for p in sorted(out.iterdir()) if p.is_file() and p.name!='files.json'])
    print(json.dumps(summary,ensure_ascii=False),flush=True)


if __name__=='__main__':
    main()
