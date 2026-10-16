"""沪市可见口径的逐列科学定义；注册身份与冻结深市面板分离。"""
from __future__ import annotations

import hashlib
import json
import re

CONTRACT = 'visible-orders-v2'
QUALIFICATION = ('仅普通A股、09:30≤t<09:35，包含已核验开盘前上下文；原页身份匹配、单证券单通道及原生序号可靠；'
    '全部撤单有更早A，主动方向和初始撮合块可确定，公开盘口与余量守恒；截止未闭合单只取截止前公开执行并保留标记；其他来源资格不足的股票日单列，不填零。'
    '10-16剩余误差合同仍用于时间/序列等剩余来源；本注册的精确性针对可见定义中的Z/R和P，不替代其他来源验收。')
COMMON = ('排除零成交自动全撤Z及成交后自动撤余R，保留主动撤单；Qv=初始公开执行量+已发布A余量；'
    '有A按L、价格为A挂单价，无A纯成交单原始限价/类型未知。订单进场前态取首次公开执行/A前的公开盘口，不含主动单自身委托价。')

BASE_G0 = {
    'f02': 's_i=保留的主动撤销量合计/Qv_i',
    'f03': 's_i=Σ保留撤单(q_c/Qv_i)·K_hybrid(进场→撤单)',
    'f04': 's_i=Σ保留撤单(q_c/Qv_i)·K_wall(进场→撤单)；1s/3s尺度分别沿用本列冻结规格',
    'f05': 's_i=Σ保留撤单(q_c/Qv_i)·K_hybrid(进场→撤单)·q_c/撤前可见余量',
    'f07': 's_i=Σ最后公开成交之后保留撤单(q_c/最后成交后可见余量)·K_hybrid(最后成交→撤单)；无成交或无随后撤单为0',
    'f26': '对实际初始主动成交形成的同方向簇：s_cluster=sat(n−1,theta_length)·GM(相邻执行时间质量,Qv稳定性,初始主动成交量/首节点对手公开深度的饱和量)，投影到簇成员',
    'f27': '对实际初始主动成交形成的同方向簇：s_cluster=sat(n−1,theta_length)·GM(相邻执行时间质量,Qv稳定性,初始主动成交总量/ΣQv)·(0.5+0.5·max(后续公开状态响应,公开市场成交量对齐))，投影到簇成员',
}

DEPTH_G0 = {
    'dm01': '初始公开执行恰好消耗进场前对手一档D1，Qv=D1且无已发布余量，记1，否则0',
    'dm02': 'dm01可见定义并满足原E初始执行确认条件',
    'dm05': 'D1≥100，Qv=100·floor(D1/100)，初始公开执行量=Qv且没有已发布余量',
    'dm06': '初始公开执行量=Qv、无已发布余量、0<Qv≤D1时为max(0,1−(D1−Qv)/(0.01·D1))，否则0',
    'dm07': 'dm01可见定义，并满足同方向对手一档D1相对1秒滞后公开状态变化、档价p1不变；沿用原滞后可观察门',
    'dm08': '本单与同方向前一有初始公开主动执行的订单均满足dm01可见定义，两单进场间隔≤1000ms，且Qv不同；未知前节点沿用原可观察门',
    'dm11': 'dm01可见定义乘2^(-(09:35−可见进场时刻)/60秒)',
    'dm12': 'C为本方向满足dm01可见定义的订单数，五个一分钟格的占比为p_m；贡献=C·[-Σp_m·log(p_m)/log(5)]，单格集中为0',
}


def registered_definition(row, *, definition, group, decision, implementation_status):
    parameters = row['parameter_contract']
    if not parameters and row['logical_factor'].startswith('cph'):
        period = re.search(r'__period_(\d+)ms', row['column']).group(1)
        kernel = re.search(r'__kernel_(.+?)__den_', row['column']).group(1)
        parameters = f'age_ms=[1000,10000)；period_ms={period}；kernel={kernel}；频率归一常数沿用cancel_phase_kernel固定定义'
    elif not parameters and row['logical_factor'].startswith('dm'):
        parameters = ('window=[09:30,09:35)；最小整手100股；soft_under宽度0.01；滞后1000ms；'
            '相邻执行订单间隔上限1000ms；近期半衰期60秒；持续性5个一分钟格、熵除log(5)；布尔精确匹配不拟合参数')
    elif not parameters:
        parameters = '按源列固定参数与已冻结R19结构参数；'+row['weight_definition']
    payload = dict(contract=CONTRACT, source_column=row['column'], group=group, definition=definition,
        direction=row['direction'], parameters=parameters, common=COMMON, qualification=QUALIFICATION)
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    return dict(column=row['column'], P_group=group,
        registration_namespace='sse_visible_open5m_v1', definition_sha256=digest,
        registration_identity=f"sse_visible_open5m_v1:{digest}:{row['column']}",
        visible_definition=definition, common_contract=COMMON, sse_data_qualification=QUALIFICATION,
        parameter_contract=parameters, decision=decision, implementation_status=implementation_status,
        source_record_id=row['source_record_id'], source_direct=row['direct_source'], source_upstream=row['upstream_source'])


def g0_definition(row):
    logical, direction = row['logical_factor'], row['direction']
    if logical in BASE_G0:
        definition = (BASE_G0[logical] + f'；本列=Σ{direction}方向有效可见订单s_i/Nv，Nv为买卖两侧全部有效可见订单数。'
            '逐单资格、冻结核参数、horizon及右删失门沿用源规格，不读取纯成交单原始限价或类型。')
    elif logical.startswith('cph'):
        denominator = 'Nv_side²乘本列原kernel normalizer' if logical == 'cph04' else row['denominator_definition']
        definition = (f"本方向保留主动撤单中年龄[1s,10s)的事件；{row['numerator_definition']}；"
            f"分母={denominator}；{row['weight_definition']}。Z/R年龄为0，不进入本分子；"
            'Nv_side为本方向可见订单生命周期质量门后的订单数。')
    elif logical in DEPTH_G0:
        definition = DEPTH_G0[logical] + f'；本列按{direction}方向加总，以买卖两侧全部有效可见订单数Nv为分母；深度和滞后状态仅用公开盘口。'
    else:
        raise ValueError(f'no explicit G0 definition for {row["column"]}')
    return registered_definition(row, definition=definition, group='G0', decision='可见口径精确',
        implementation_status='公共可见变换及现有P不变评分函数；研究验收，未启用沪市生产')


G0_UNION_MEMBERS = {
    'L': ('f03_curg_hybrid_c','f04_fastcancel_1s_c','f05_fleet_c','f07_pfexit_c'),
    'P': (),
    'C': ('f26_aggburst_c','f27_childseq_c'),
    'R': (),
}


def _all_visible_members():
    from .formal_consensus import FORMAL_FAMILY_GROUPS
    return {family:tuple(name for group in groups for name in group.members)
            for family,groups in FORMAL_FAMILY_GROUPS.items()}


VISIBLE_UNION_MEMBERS = _all_visible_members()

VISIBLE_PRIMITIVES = ('A_i表示订单实际发布过挂单，p_A为其挂单价；queue_A为A发布/动作时公开簿在该价位的前排量。'
    'E_i为初始公开主动成交量，m_v=I(E_i>0)，passive_v=I(A_i且E_i=0)。'
    'speed_v=Σ本单公开成交q·K_hybrid(可见进场→成交)/Qv，严格只用截止前事件。'
    'L_v/P_v/C_v/R_v分别为本次63成员登记表对应族内全部可见版本的逐单max，U_v=max(L_v,P_v,C_v,R_v)。'
    '成员由六个G0版本和57个G1可见版本组成；f02与f04_3s原本不在63成员内，仍不加入。'
    '上述fXX用于权重时均指逐订单分数，分子完成后才按本列分母归约。成员沿用冻结资格及horizon掩码：未知成员不贡献分数，族内保留可观察标记；'
    '63成员均不可观察时U_v不可观察，按原raw-bank合同不贡献分子、保留Nv，不将缺失属性填为已知值。'
    '公开微价格mu=(卖一价·买一量+买一价·卖一量)/(买一量+卖一量)，仅在双侧公开报价和量有效时使用。'
    'x01_v至x28_v按序对应本登记表f58至f85的上下文分量（不含U_v及列级归约），例如x15_v=m_v、x16_v为公开深度消耗、x17_v为实际扫档、x18_v=speed_v。'
    '队列和报价轨迹只含此前发布的A、实际T和保留C。')

QUOTE_GRAPH = ('重挂/匹配/建链使用的价格或排队边只在两端均发布A的订单间构造，单订单有价分支只要求本单有A；价差用p_A，数量与撤前余量用可见量，排队量用queue_A；'
    '先过滤候选，再重新竞争local-best、匹配和建链；不沿用含纯成交单P候选的赢家。'
    '无A纯成交单不进入该价格/排队分支，贡献按新定义为0，但保留在Nv分母和公开成交触发流中。')

BASE_G1_POLICY = {
    'f06': '只保留有A订单，以p_A与入场前同侧公开BBO计算接近度；原类型L/U分支替换为A资格，原委托价marketability替换为m_v，乘f05_v。',
    'f10_repost_cf_c': '仅保留撤单严格先于新挂单的公开撤单—A重挂候选；两端均有A，按可见价格、余量、时间核重新选local-best。',
    'f10_repost_rf_c': '仅保留新A先于旧单撤销、且旧A余量存活/未提前被成交的重叠候选；两端A价与可见存量确定重叠资格，重新选local-best。',
    'f10_repost_both_c': '对上述可见cancel_first与replace_first候选合并后统一竞争local-best，不能分别沿用旧赢家。',
    'f11': '在A到A的新重挂图上，边质量再乘旧单可见进场至主动撤单的紧迫性核。',
    'f12': '在A到A重挂图上，数量基准为新Qv/旧单撤前可见余量；删除纯成交新节点的价格配对分支。',
    'f13': '只按旧/新p_A相同价位的公开撤单—重挂边计算刷新；纯成交节点不提供“同价”证据。',
    'f14': '节约价差只比较两个p_A的有向下降幅度；未发布A的执行价格不当作申报价参与节约分支。',
    'f15': '主动改价只比较两个p_A的有向上升幅度；删除纯成交节点原始限价提升分支。',
    'f16_queueimp_same_c': '两端p_A相同、旧queue_A>0且新queue_A更小时，按公开排队改善比例评分；删除未知价位/排队节点。',
    'f16_priceprio_c': '价优先分量仅比较旧/新p_A的有向改善；保留源残量与时间配对核。',
    'f16_frontkeep_c': '两端p_A相同且公开前排量均不大于0时保留前排维持分支；纯成交节点不能成为前排订单。',
    'f16_priorityworse_c': '劣化分量由p_A变差或同价queue_A增加构成；使用公开A节点重建候选。',
    'f19': '取消后转入实际有初始执行且发布过A的新订单，强度为m_v·speed_v；删除“原市价类型”识别，不将无A执行单补成有价replacement。',
    'f51': '逆转周期在A到A图上重建，五项分别使用公开BBO接近度、可见撤量/年龄、可见边质量、p_A或queue_A改善、后续公开状态响应。',
    'f28': '流动性切换链首节点须有A且E=0，后继以实际E判定主动性；价差边仍只用A节点，原marketability提升改为m_v提升。',
    'f29': '软链节点的incident强度仅累加新可见A图的边；删除纯成交P节点后重新建连通分量。',
    'f30': '长链只在新可见A图上选严格cancel_first、至少两边、无分支环的简单路径，再按原几何均值和长度核评分。',
    'f31': '高置信长链在新可见A图上按原tau_hc筛最弱边并重建路径，不能只从旧路径删掉未知节点。',
    'f32': '改价频率、方向一致性与平均幅度仅用相邻A节点p_A；数量稳定性用Qv。',
    'f33': 'BBO跟随残差为相邻p_A位移减对应公开BBO位移；不使用主动执行单未公布的委托价。',
    'f34': '排队优化使用A图数量守恒与旧/新公开queue_A改善；不以成交价推断队列位置。',
    'f35': '成本节约链的累计价差只由p_A构成，链完整性和数量守恒按Qv及保留撤单核对。',
    'f36': '升级链的累计改价取p_A，主动性提升取m_v，删除原始限价跨档与原类型分支。',
    'f37': '完成率在可见A图上按公开成交、保留主动撤单与Qv构造终点，不把隐藏撤余补成链完成。',
    'f38': '适应性链在可见A图上，以后续公开盘口响应评分；状态对象不包含主动单自身未发布的价量。',
    'f40': '冰山补量以可见A撤单episode和新A节点构造净权重图后重新做精确匹配；节点量为Qv及可见撤前余量，不允许纯成交P节点进入竞争。',
    'f41': '反应链采用可见A路径、公开状态响应及可见进场间隔CV；删除未发布申报时点/价格驱动的链分支。',
    'f43': '触发只取存活旧A订单在公开簿中的queue_A严格增加；动作候选新A，重建公开前排改善和replacement唯一性竞争。',
    'f44': '冲击由实际公开成交及公开前五档净消耗触发，动作价差/排队分支仅用A节点，主动性取m_v。',
    'f45': '价差收窄/扩大触发与方向沿用本列源规格，状态只取公开簿；响应动作图只含A价节点，主动/退让用实际执行和保留撤单。',
    'f46': '不平衡翻转从公开买卖深度构造；响应动作在可见A图重选，原限价主动性分支改为m_v。',
    'f47': '波动跳升只用公开盘口轨迹；响应动作在可见A图重选，保留实际动作订单归属及本列事件时间窗。',
    'f66': 'OFI8同向触发从公开A/T/主动C流计算，动作价差关系限A图，保留本列ownership和replacement唯一性。',
    'f67': 'OFI8反向触发从公开A/T/主动C流计算，动作价差关系限A图，保留本列ownership和replacement唯一性。',
    'f68': 'OFI32同向触发从公开A/T/主动C流计算，动作价差关系限A图，保留本列ownership和replacement唯一性。',
    'f69': 'OFI32反向触发从公开A/T/主动C流计算，动作价差关系限A图，保留本列ownership和replacement唯一性。',
    'f70': 'tradeflow8同向触发使用实际公开成交方向和量，动作价差关系限A图，纯成交单可触发但不充当未知限价动作节点。',
    'f71': 'tradeflow8反向触发使用实际公开成交方向和量，动作价差关系限A图，纯成交单可触发但不充当未知限价动作节点。',
    'f76': 'trend8同向触发使用公开盘口轨迹，A动作图内按源事件匹配规则分配订单证据。',
    'f77': 'trend8反向触发使用公开盘口轨迹，A动作图内按源事件匹配规则分配订单证据。',
    'f78': 'trend32同向触发使用公开盘口轨迹，A动作图内按源事件匹配规则分配订单证据。',
    'f79': 'trend32反向触发使用公开盘口轨迹，A动作图内按源事件匹配规则分配订单证据。',
    'f81': '近期跳变触发使用公开盘口轨迹，A动作图内按源事件匹配规则分配订单证据。',
}


def visible_union_inventory():
    from .formal_consensus import FORMAL_FAMILY_GROUPS
    result = {}
    for family, groups in FORMAL_FAMILY_GROUPS.items():
        old = [name for group in groups for name in group.members]
        retained = list(VISIBLE_UNION_MEMBERS[family])
        if not set(retained).issubset(old):
            raise ValueError('visible union member outside original frozen family')
        result[family] = dict(retained=retained, removed=[name for name in old if name not in retained],
            G0_retained=list(G0_UNION_MEMBERS[family]),
            G1_visible=[name for name in retained if name not in G0_UNION_MEMBERS[family]])
    return result


def _visible_formula(text):
    text = text.replace('原Q','Qv').replace('marketability','m_v').replace('execution_speed','speed_v')
    text = text.replace('effective_price','p_A').replace('有效价','p_A').replace('类型L/U','A已发布')
    text = text.replace('市场replacement不合格','无A的replacement不合格')
    text = re.sub(r'\bQ\b','Qv',text)
    text = re.sub(r'\bU_i\b','U_v(i)',text)
    text = re.sub(r'\bU\b','U_v',text)
    return text


def g1_definition(row):
    logical, family, direction = row['logical_factor'], row['family'], row['direction']
    alias = row['column'].split('__')[0]
    base = 'f'+re.match(r'f(\d+)', alias).group(1) if alias.startswith('f') else logical
    numerator = _visible_formula(row['numerator_definition'])
    denominator = 'Nv为买卖两侧全部有效可见订单数；方向只筛分子'
    population = '全部有效可见订单；无A纯成交单仍留在Nv'
    weight = '见本列分子与冻结参数；不读取纯成交原始限价/类型'
    removed, decision = '', '重新设计'
    if logical in ('dm03','dm04') or base == 'f91':
        reason = '沿用10-08沪市停用决定' if logical in ('dm03','dm04') else '按10-08授权不实施该窗口统计列'
        definition = reason+'；不注册可执行沪市因子，不用约定价格补齐原委托价统计。'
        result = registered_definition(row, definition=definition, group='G1', decision='停用', implementation_status='停用')
        result.update(removed_P_branch=reason, needs_user_decision=False, visible_numerator='', visible_population='', visible_denominator='', visible_weight='')
        return result
    if family == 'base_scorer_projection':
        if base == 'f42':
            side = '本方' if '_own' in alias else '对手方'
            if 'targetrepair' in alias:
                removed = f'{side}BBO目标修复仅用旧/新p_A：target=事件后BBO+(旧p_A−事件前BBO)，按公开距离缩短评分；纯成交replacement不合格。'
            else:
                removed = f'{side}BBO单边变动触发只来自公开簿，动作价差用p_A；保留本列源ownership、动作归属、严格先行和事件窗，重新竞争匹配。'
        else:
            key = alias if alias in BASE_G1_POLICY else base
            if key not in BASE_G1_POLICY:
                raise ValueError(f'no explicit base P redesign for {alias}')
            removed = BASE_G1_POLICY[key]
        numerator += '；'+removed+'；'+QUOTE_GRAPH
    elif family == 'continuous_consensus':
        if base == 'f54':
            numerator = f'Σ{direction}方向U_v(i)'
        elif base == 'f55':
            numerator = f'Σ{direction}方向(L_v(i)+P_v(i)+C_v(i)+R_v(i))/4；仍为四个评分族的连续强度均值'
        elif base == 'f56':
            numerator = f'Σ{direction}方向第二强(L_v(i),P_v(i),C_v(i),R_v(i))'
        elif base == 'f57':
            numerator = f'Σ{direction}方向第三强(L_v(i),P_v(i),C_v(i),R_v(i))；最终四族均有可见成员，仍表示第三评分族'
        else:
            raise ValueError('unregistered consensus factor')
        removed = '原63成员全部切换为已登记的可见版本；保留L/P/C/R族归属，原未知P的候选、类型及价差分支按成员新定义删除或重建'
        weight = '63成员可见union及L/P/C/R四族可见强度'
    elif family == 'order_context_interaction':
        if base == 'f59':
            numerator = f'Σ{direction}方向 U_v(i)·I(A_i)·queue_A/(queue_A+Qv_i+eps)'
            removed = '排队拥挤只在有A且queue_A可见时计算；无A分支贡献定义为0，保留Nv分母'
        elif base == 'f63':
            numerator = f'Σ{direction}方向 U_v(i)·I(A_i且|p_A−入场前同侧公开BBO|≤1tick)·passive_v'
            removed = '近触价被动性改为I(A已发布且|p_A−入场前同侧公开BBO|≤1tick)·passive_v，删除原L/U类型判定'
        elif base == 'f72':
            numerator = f'Σ{direction}方向 U_v(i)·m_v(i)'
            removed = '原始限价/类型决定的主动性分支改为实际初始主动成交指示m_v'
        elif base == 'f73':
            numerator = f'Σ{direction}方向 U_v(i)·m_v(i)·[1−exp(−E_i/(进场前对手公开TopN深度·c_depth))]'
            removed = '深度消耗改用E_i/进场前对手公开深度的饱和量，替换原Q与执行速度的合成项，不读取原限价'
        elif base == 'f74':
            numerator = f'Σ{direction}方向 U_v(i)·m_v(i)·min(1,speed_v)·sat(初始公开成交不同价位数−1,c_level)'
            removed = '扫档量只统计初始公开成交的不同价位数，不使用委托价能触及的潜在档位'
        elif base == 'f75':
            numerator = f'Σ{direction}方向 U_v(i)·speed_v(i)'
            removed = '即时执行使用speed_v，分母Qv、成交价量和核时钟均为可见口径'
        else:
            removed = '本列上下文原公式的公开盘口/成交统计保留；其63成员权重替换为U_v；所有事件前态只含此前已发布的公开簿'
        weight = 'U_v；上下文的本列门见分子，不反向改变Nv'
        numerator += '；'+removed
    elif family == 'window_state_interaction':
        if base == 'f92':
            numerator = f'mean(实际主动成交方向_t·sign(实际成交价_t−实际成交价_(t−1)))·Σ{direction}方向U_v；有效相邻公开成交对≥10，沿用本列coverage门'
            removed = '删除trade_bid委托价差与主动单自身委托价前态；仅比较实际公开成交价'
        else:
            removed = '窗口状态沿用本列统计公式和coverage门，盘口轨迹由公开A/T/主动C流生成；成交价格对象为实际T，不含主动单自身委托价；注意力改为U_v'
        numerator += '；'+removed
        weight = 'A_v_side=Σside U_v/Nv，窗口状态coverage不足时整列缺失'
    elif family == 'algorithm_purpose':
        purpose = {
            'f98':'U_v·passive_v·x01_v',
            'f99':'refresh_A·passive_v',
            'f100':'refresh_A·passive_v·公开冲击强度·sat(公开耗尽量,theta_p03)·clip(已发布新增深度/公开耗尽量,0,1)',
            'f101':'U_v·passive_v·max(−x04_v,0)',
            'f103':'买卖列同值：min(Σbuy U_v·passive_v·x01_v,Σsell U_v·passive_v·x01_v)',
            'f104':'max(f13_A,f33_A,f42_own_A,f42_opp_A)·x07_v',
            'f105':'max(f16_queueimp_same_A,f34_A)·x02_A',
            'f106':'U_v·m_v', 'f107':'U_v·x16_v', 'f108':'U_v·x17_v',
            'f109':'child_v·m_v',
            'f110':'U_v·m_v·x09_v·I(side=buy)', 'f111':'U_v·m_v·x09_v·I(side=sell)',
            'f112':'child_v·x21_v·I(side=buy)', 'f113':'child_v·x21_v·I(side=sell)',
            'f114':'U_v·passive_v·x10_v·I(side=buy)', 'f115':'U_v·passive_v·x10_v·I(side=sell)',
            'f118':'max(L_v,R_v)·retreat_v·先行公开价差扩大强度',
            'f119':'max(L_v,R_v)·retreat_v·先行公开波动跳升强度',
            'f120':'max(L_v,R_v)·retreat_v·先行公开不平衡翻转强度',
            'f121':'U_v·cancel_v·side_sign·tanh((首撤后250ms前最后公开mu−首撤前公开mu)/max(首撤公开价差,tick))',
            'f122':'U_v·cancel_v·abs(tanh((首撤后250ms前最后公开mu−首撤前公开mu)/max(首撤公开价差,tick)))',
            'f123':'U_v·passive_v·可见进场前100ms内最强公开流动性冲击',
            'f124':'U_v·passive_v·可见进场前500ms内最强公开流动性冲击',
            'f125':'U_v·passive_v·可见进场前1000ms内最强公开流动性冲击',
            'f126':'U_v·retreat_v·实际主动撤单动作前1000ms内公开流动性冲击',
            'f127':'U_v·进场前250ms内最强公开方向冲击·I(side=冲击方向)',
            'f128':'U_v·进场前250ms内最强公开方向冲击·I(side=−冲击方向)',
            'f129':'U_v·illiquidity_v', 'f130':'(1−U_v)·illiquidity_v',
            'f131':'同方向joint_maker内ΣU_v·passive_v−ΣU_v·m_v',
            'f132':'同方向joint_recovery内Σp03_v−Σp29_v',
            'f133':'本方向ΣU_v·m_v·x09_v，买卖门分别取p13_v/p14_v',
        }
        if base not in purpose:
            raise ValueError(f'no explicit visible purpose formula: {base}')
        numerator = purpose[base]
        if base not in ('f103','f131','f132','f133'):
            numerator = f'Σ{direction}方向贡献：'+numerator
        removed = ('涉及U的用途采用63成员可见U_v；各列原有独立结构权重仍独立，refresh_A=max(f13_A,f40_A)，child_v=max(f27_v,f32_A,f36_A)，'
            'A后缀评分严格使用本表定义的可见A图。cancel_v为本单全部保留主动撤量/Qv。'
            'retreat_v·shock按每个保留C动作c计算(q_c/撤前可见余量)·shock(c)，再对本单动作取max；无C为0，删除仅靠未知原始限价判断的退让动作。'
            'illiquidity_v=h/(1+h)，h为有效相邻实际成交的|公开微价格变化|/max(成交前公开价差,tick)均值；沿用窗口coverage门。')
        if base == 'f131':
            denominator = '同方向joint_maker内ΣU_v·passive_v+ΣU_v·m_v，总活动0则结果0；不除Nv'
            population = '同方向可见base且U_v、passive_v和m_v均可观测的交集'
        elif base == 'f132':
            denominator = '同方向joint_recovery内Σp03_v+Σp29_v，分母0输出0；两方向joint_recovery订单数/Nv≥0.8才出值'
            population = '可见base中refill_v与withdrawal_v均可观测的交集；p03_v=本表f100贡献，p29_v=本表f126贡献'
        elif base == 'f133':
            denominator = '全方向Σbuy压力_v+Σsell压力_v，总压力0输出0；不除Nv'
            population = '可见base双方向压力全域；分子选择本方向'
        weight = '本列显式U_v/1−U_v及结构活动权重；见分子，不沿用原63成员活动量'
    elif logical == 'dm09':
        numerator = f'Σ{direction}方向：初始公开执行恰好消耗进场前两档，D1/D2均存在、Qv=D1+D2且无已发布余量时为1'
        removed = '删除原限价可触及第二档R2分支，以实际两档公开执行确认取代'
    elif logical == 'dm10':
        numerator = f'Σ{direction}方向：初始公开执行恰好吃完进场前一档；随后发布同价A余量、Qv>D1，该余量在100ms内由主动撤单全撤且期间无被动成交时为1'
        removed = '删除原始限价封顶B1及隐藏自动撤余分支；只定义有A的公开挂单余量主动快撤'
    else:
        raise ValueError(f'no G1 visible definition for {row["column"]}')
    definition = f'分子：{numerator}；委托/事件域：{population}；分母：{denominator}；权重：{weight}。{VISIBLE_PRIMITIVES}'
    result = registered_definition(row, definition=definition, group='G1', decision=decision,
        implementation_status='定义已登记，未实施或计算沪市生产')
    result.update(removed_P_branch=removed, needs_user_decision=False, visible_numerator=numerator,
        visible_population=population, visible_denominator=denominator, visible_weight=weight)
    return result
