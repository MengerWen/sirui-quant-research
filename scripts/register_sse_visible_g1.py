"""登记G1可见定义及原63成员的逐项union映射，不启动因子计算。"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '因子/algobench/src'))
from algobench.sse_visible_definitions import g0_definition, g1_definition, visible_union_inventory
from algobench.visible_factor_contract import dependency_groups

REPORTS = ROOT / 'reports/2026-10'
EVIDENCE = REPORTS / '2026-10-16-sse-visible-factor-evidence'
STATIC = REPORTS / '2026-10-16-sse-factor-static-dependencies.csv'
G1_NAME = '2026-10-16-sse-visible-g1-definitions.csv'
UNION_NAME = '2026-10-16-sse-visible-union-members.csv'
REPORT_NAME = '2026-10-16-sse-visible-g1-and-union.md'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build_tables(source):
    groups = dependency_groups(source)
    definitions = {}
    for row in source.to_dict('records'):
        group = groups.loc[source.index[source.column.eq(row['column'])][0]]
        definitions[row['column']] = (g0_definition if group == 'G0' else g1_definition)(row)
    g1 = [definitions[column] for column in source.loc[groups.eq('G1'), 'column']]
    if len(g1) != 276 or Counter(r['decision'] for r in g1) != {'重新设计':270, '停用':6}:
        raise ValueError('G1 inventory differs from 356-column contract')
    for row in g1:
        row.update(P_perturbation='未测；采用不读取P的新定义，不主张原列不变性',
            szse_difference_status='未测；W4仅登记定义',
            evidence=f'{REPORT_NAME};2026-10-16-sse-factor-static-dependencies.csv;'
                '../../因子/algobench/src/algobench/sse_visible_definitions.py')
    inventory = visible_union_inventory()
    members = []
    for family, item in inventory.items():
        for member in item['retained']:
            matching = source.loc[source.column.str.split('__').str[0].eq(member)]
            if len(matching) != 2 or set(matching.direction) != {'buy','sell'}:
                raise ValueError(f'member lacks both directional definitions: {member}')
            directional = {r['direction']:definitions[r['column']] for r in matching.to_dict('records')}
            buy, sell = directional['buy'], directional['sell']
            is_g0 = member in item['G0_retained']
            if any(r['decision'] == '停用' or r['needs_user_decision'] for r in directional.values() if 'needs_user_decision' in r):
                raise ValueError(f'unresolved visible member: {member}')
            if is_g0 != (buy['P_group'] == 'G0') or buy['P_group'] != sell['P_group']:
                raise ValueError(f'family/dependency group mismatch: {member}')
            members.append(dict(member=member, family=family, P_group=buy['P_group'],
                conclusion='G0保留' if is_g0 else 'G1可见版本',
                reason='不依赖P；50股逐位一致，采用可见数量及保留主动撤单' if is_g0 else buy['removed_P_branch'],
                visible_member_definition=buy['visible_definition'],
                score_scope='使用此成员逐订单分数；不把已除Nv的股票日列当作union成员',
                P_perturbation=buy.get('P_perturbation','50股票日逐位一致'),
                source_record_id=buy['source_record_id'],
                buy_column=buy['column'], sell_column=sell['column'],
                buy_registration_identity=buy['registration_identity'],
                sell_registration_identity=sell['registration_identity'],
                implementation_status=buy['implementation_status']))
    if len(members) != len({r['member'] for r in members}):
        raise ValueError('union member inventory is not unique')
    if len(members) != 63 or Counter(r['conclusion'] for r in members) != {'G0保留':6, 'G1可见版本':57}:
        raise ValueError('63-member visible union coverage differs')
    return g1, members, inventory


def write_csv(name, rows):
    path = REPORTS / name
    path.write_bytes(pd.DataFrame(rows).to_csv(index=False, lineterminator='\n').encode('utf-8-sig'))
    return path


def report_text(g1, members, inventory):
    lines = [
        '# 沪市可见口径：G1逐列定义与63成员union', '',
        '日期：2026-10-16。W4只登记新定义，没有计算或启用沪市生产因子。', '',
        '## 最终union：63成员、4族', '',
        '原63成员全部有可见版本：6个G0保留、57个G1采用下表的新定义；G1原列不变性保留0个、去掉0个。'
        '族归属仍为L/P/C/R，P族是原评分族名称，和“纯成交原始限价与类型”的依赖标记P不是同一个概念。', '',
        f'完整成员定义、买卖两列的新注册身份和状态见[{UNION_NAME}]({UNION_NAME})。'
        '表内每个成员均按逐订单分数进入族内max，再取四族max得到U_v；股票日的计数归约不进入union。', '',
        '| 族 | 全部可见成员 | G0保留 | G1可见版本 |', '| --- | ---: | ---: | ---: |',
    ]
    for family, item in inventory.items():
        lines.append(f"| {family} | {len(item['retained'])} | {len(item['G0_retained'])} | {len(item['G1_visible'])} |")
    lines += ['', '### 逐项成员与理由', '',
        '| 成员 | 族 | 结论 | 可见定义或保留理由 |', '| --- | --- | --- | --- |']
    for row in members:
        reason = row['reason'].replace('|','∣').replace('\n',' ')
        lines.append(f"| {row['member']} | {row['family']} | {row['conclusion']} | {reason} |")
    lines += ['', 'f55仍为四族连续强度均值，f56仍为四族第二强，f57仍为四族第三强。'
        '四族均有成员，六列含义成立。'
        'f02及f04的3秒规格不在原63成员内，本次仍不加入。', '',
        '## G1的276列', '',
        f'逐列定义及分子、委托域、分母、权重见[{G1_NAME}]({G1_NAME})。'
        '270列重新设计；dm03、dm04、f91的买卖方向共6列停用。没有把G1原列登记为“不变性保留”。', '',
        '| 源列族 | G1列数 | 处理 |', '| --- | ---: | --- |']
    source = pd.read_csv(STATIC).fillna('')
    subset = source.loc[dependency_groups(source).eq('G1')]
    for family, count in subset.groupby('family',sort=False).size().items():
        action = '停用' if family.startswith(('dm03','dm04')) else '逐列可见定义；f91两方向停用' if family == 'window_state_interaction' else '逐列可见定义'
        lines.append(f'| {family} | {count} | {action} |')
    lines += ['', '## 新定义如何去掉P依赖', '',
        '所有价格、排队、重挂和链图分支，先限制为实际发布过A的节点，价格取p_A，量取Qv及公开撤前余量，队列取公开queue_A。'
        '两端价格关系必须两端都有A。先按新资格构造候选，再做local-best、匹配或建链；不能从旧赢家中删节点。'
        '纯成交订单仍进入可见分母及实际成交触发流，在需要A的分支贡献为0。', '',
        '原类型/隐藏限价决定的主动性，改为初始公开主动成交指示m_v；即时执行用公开成交核加权量/Qv，扫档只数实际初始成交价位。'
        '有A订单一律按L及A挂单价。纯成交订单不补价格或类型，也不以成交价冒充委托价。', '',
        '这些规则逐层构成可见观测O的函数：成员评分s_v(O)、四族max、U_v(O)、上下文/窗口状态/用途。'
        '给定同一个O而改变合法的纯成交P，不改变任何新定义的输入。这里证明的是新定义不读取P；'
        '没有证明原G1列在合法P可行集内不变，也没有把定义审查称为数值扰动检验。', '',
        '共识8列、上下文56列、窗口状态24列、用途66列共154列跟随可见成员及公开状态重写，其中f91两列停用。'
        '独立结构权重refresh_A、child_v继续独立，f130取1−U_v；f131/f132/f133分别保留活动总量分母、双方向0.8交集门和双方向压力分母。'
        'f92只用实际主动成交方向与相邻实际成交价，事件前态取首次公开执行/A前的盘口，不含主动单自身委托价。', '',
        'dm09改为“初始公开执行恰好消耗进场前两档且无已发布余量”；dm10改为“一档执行后公开挂出同价余量，再于100ms内主动全撤且无被动成交”。'
        '两者均不保留隐藏原限价或自动撤余分支。', '',
        '## 实施边界与复用', '',
        '复用静态表的源record、冻结公式和参数，逐列附加可见候选与输入合同；复用G0注册函数生成新身份。'
        '复用formal_consensus的原族/成员表核对完整性，未另建评分引擎。'
        'G1实现状态全部明确为定义登记或停用；生产开关未启用，冻结深市328列及面板不改。'
        '本轮已能用可见信息给出明确新定义的列没有遗留用户选择；将来若改变成员定义或删去某族，须重新核对f55–f57并生成新注册身份。', '',
        '登记器的检查覆盖276列唯一身份、270/6决定、63成员双方向身份、6/57分组及四族覆盖；'
        '定义模块测试覆盖逐列登记、成员清单、f55–f57和三个特殊比例分母。G1数值计算不在W4范围。', '',
        '证据：[静态依赖表](2026-10-16-sse-factor-static-dependencies.csv)、'
        '[G0实测](2026-10-16-sse-visible-g0-audit.md)、'
        '[公共定义模块](../../因子/algobench/src/algobench/sse_visible_definitions.py)、'
        '[登记器](../../scripts/register_sse_visible_g1.py)、'
        '[登记校验](2026-10-16-sse-visible-factor-evidence/G1-registration-validation.json)。', '']
    return '\n'.join(lines)


def main():
    source = pd.read_csv(STATIC).fillna('')
    g1, members, inventory = build_tables(source)
    g1_path, union_path = write_csv(G1_NAME,g1), write_csv(UNION_NAME,members)
    (REPORTS / REPORT_NAME).write_bytes(report_text(g1,members,inventory).encode())
    result = dict(schema='sse-visible-g1-registration-validation-v1', columns=len(g1),
        decisions=dict(Counter(r['decision'] for r in g1)), unique_registration_identities=len({r['registration_identity'] for r in g1}),
        union_members=len(members), union_families=len(inventory), union_inventory=inventory,
        member_conclusions=dict(Counter(r['conclusion'] for r in members)),
        static_sha256=sha(STATIC), g1_sha256=sha(g1_path), union_sha256=sha(union_path),
        definition_module_sha256=sha(ROOT/'因子/algobench/src/algobench/sse_visible_definitions.py'),
        unresolved_user_decisions=sum(r['needs_user_decision'] for r in g1),
        original_G1_invariance_claimed=False, G1_numeric_computation=False,
        frozen_szse_panels_modified=False, sse_production_enabled=False)
    (EVIDENCE / 'G1-registration-validation.json').write_bytes((json.dumps(result,ensure_ascii=False,indent=2)+'\n').encode())
    print(json.dumps({k:v for k,v in result.items() if k!='union_inventory'},ensure_ascii=False))


if __name__ == '__main__':
    main()
