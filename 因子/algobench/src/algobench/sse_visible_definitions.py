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
