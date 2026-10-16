"""G1 v2逐分支合同；v1定义模块及其CSV保持独立、不可变。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json

from .sse_visible_definitions import visible_union_inventory


VERSION = 'sse-visible-g1-three-valued-v2'
COMMON = (
    '删除Z及R自动撤单，Qv=成交量+已发布余量；A订单按挂单价L处理。'
    '纯成交进场取首笔成交；公开前态不含该单自身。深市按XSHE规则、沪市按XSHG规则构造合法可行集F。'
    '每个价格/类型条件在F上全真才纳入，全假排除，混合或无原始限价可比较时记无法确定并排除。'
    '复合条件在同一合法赋值上求值，保留类型与价格的相关性；市价保护价不充当原始限价。'
    '具体距离、改价幅度、排队改善幅度和目标修复距离只用A，不把成交价格填入原始属性。'
    '先筛候选再做原local-best、精确匹配和建链，不能从旧赢家删节点。'
    'A分支保留冻结原公式、软marketability、参数、时钟、序列、ownership、horizon和归约顺序。'
    '纯成交marketability仅在全部合法类型均可成交且L价格界可达对手BBO时为1；不能用它推断原类型为M。'
    '未知条件的零贡献与数据质量缺失分别登记；Nv分母仍含有效纯成交订单。'
)


@dataclass(frozen=True)
class Branch:
    name: str
    category: str
    condition: str
    decision: str
    source: str


def branch(name, category, condition, decision, source):
    return Branch(name, category, condition, decision, source)


PAIR_GATE = branch('pair_price_lane', '规则下界',
    'special=(market_type OR type_changed OR own_best OR marketable); '
    'marketable_L=(buy:p>=ask_pre;sell:p<=bid_pre); ordinary=both_L AND NOT marketable',
    '纯成交所有可行市价类型均可成交；L下界>=ask_pre（卖上界<=bid_pre）则special全真、M=1；'
    '否则对special/ordinary及原限价距离门整式在F求值；普通价格相似度需要具体幅度，限A',
    'formal_pairing._evaluate_candidate_gates_vectorized;score_candidate_components')
PAIR_TYPE = branch('pair_types', '只涉及类型',
    '原候选旧/新类型属于L/M/U且满足本列顺序、数量、残量与存活门',
    '原生M大类展开为本市场合法市价子类型；own_best在已有主动执行时排除；'
    '创业板Qv>150000可排除市价，Qv<=150000本身不能识别类型；未知类型条件全真/全假/混合分别计数',
    'sse_original_order_rules.feasible_set;formal_pairing._evaluate_candidate_gates_vectorized')
PRICE_AMOUNT = branch('price_magnitude', '具体幅度',
    'exp(-abs(p_new-p_old)/theta)、sat(正/负有向价差)、累计/平均改价幅度',
    '涉及的每个订单必须有A；沿用原式与p_A，否则该幅度分支不合格；不得改为成交下界幅度',
    'formal_scorers.build_pair_stream_transform;formal_chains.build_order_chains')
QUEUE_AMOUNT = branch('queue_magnitude', '具体幅度',
    '旧/新同价及前排量、改善/劣化比例、qty_ahead的分式',
    '公开A价位及动作前公开队列必须均已知；纯成交不提供假设挂单队列，不纳入此幅度分支',
    'formal_structural_calibration.build_f16_priority_primitives;formal_response_templates.response_queue_improvement_strength')
MARKETABILITY = branch('marketability', '规则下界',
    'M(L)=exp(-max(sign*(opposite_pre-p),0)/theta_M); M(合法市价)=1',
    '买L下界>=opposite_pre或卖L上界<=opposite_pre且全部市价类型可成交，则M恒为1；'
    '只有部分可行赋值达到阈值时未知并排除；A分支保留原软M',
    'formal_primitives.marketability;formal_scorers._marketability_for_order')
TYPE_LIMIT = branch('limit_type', '只涉及类型', 'type==L（可与价格布尔条件组合）',
    'F.types全为L时真，不含L时假，L和市价并存时未知；不将保护价视作L',
    'sse_original_order_rules.feasible_set;visible_order_predicates.types_in')
OLD_PASSIVE = branch('old_passive_at_event', '规则下界',
    '旧单在事件前存活且buy:p_old<ask_event;sell:p_old>bid_event',
    '有主动C的旧单必须有先行A；直接用p_A及事件前公开BBO。纯成交没有存活撤单动作，'
    '若仅作条件节点则对L区间和市价语义整式求值，不能读取原始限价',
    'formal_response_templates._old_order_passive_at_event;formal_bbo_response_features._linear_features')
ACTIVE_GAIN = branch('active_gain', '规则下界',
    'max(M_new(opposite_action_pre)-M_old(opposite_action_pre),0)',
    '旧A价格和动作前BBO已知、纯成交M_new在全部F上恒1时，保留原已确定的增量；'
    'chase幅度与queue幅度分别按A资格过滤后再按原max合并，不能因为某幅度未知删除确定的active分支',
    'formal_response_actions._replacement_features;formal_response_templates.response_marketability_gain')
TARGET = branch('target_repair', '具体幅度',
    'target=BBO_after+(p_old-BBO_before); max(abs(p_old-target)-abs(p_new-target),0)',
    '旧/新均有A、原target_changed门和new_not_market条件成立；使用p_A及公开BBO，纯成交不参与距离评分',
    'formal_response_templates._profile_strength;response_target_repair_strength')
PUBLIC_CHAIN = branch('public_chain', '规则下界',
    '边的时序、数量、存活、完成率、公开响应和进场间隔等条件',
    '直接按公开值；含纯成交的边还必须通过pair_price_lane；重新匹配和建连通/简单路径。'
    '链内需要幅度的子分支单独要求A，不能把该要求扩展成全链统一排除纯成交',
    'formal_chains.build_order_chains;formal_simple_paths.simple_path_quality')


def member_branches(member: str) -> tuple[Branch, ...]:
    """每个成员显式选择分支；没有按前缀兜底成A-only。"""
    root = member.split('_')[0]
    if root == 'f06':
        return (TYPE_LIMIT, MARKETABILITY, branch('near_touch_distance', '具体幅度',
            'exp(-abs(p_A-own_BBO_pre)/theta_BBO)*(1-M)*f05',
            '有A保留原式；纯成交无主动C且M恒1时该分支确定为0，无需伪造近触价距离',
            'formal_scorers.score_near_touch_fleeting'))
    if root in ('f10', 'f11', 'f12', 'f19'):
        return (PAIR_TYPE, PAIR_GATE, MARKETABILITY) if root == 'f19' else (PAIR_TYPE, PAIR_GATE)
    if root in ('f13', 'f14', 'f15'):
        return (PAIR_TYPE, PAIR_GATE, PRICE_AMOUNT)
    if root == 'f16':
        if 'priceprio' in member:
            return (PAIR_TYPE, PAIR_GATE, PRICE_AMOUNT)
        if 'frontkeep' in member:
            return (PAIR_TYPE, PAIR_GATE, branch('front_keep', '规则下界',
                'type has effective limit AND p_new==p_old AND queue_old<=0 AND queue_new<=0',
                '旧单p_A和queue已知；类型与相等价格在F整式求值，L区间不含p_old即假，含多种可能即未知；'
                '仅当限价和所需公开队列均确定时纳入，不能为纯成交设零队列',
                'formal_scorers.score_queue_priority_component'))
        return (PAIR_TYPE, PAIR_GATE, PRICE_AMOUNT, QUEUE_AMOUNT)
    if root == 'f51':
        return (PAIR_TYPE, PAIR_GATE, PRICE_AMOUNT, QUEUE_AMOUNT, OLD_PASSIVE)
    if root in ('f28', 'f29', 'f30', 'f31', 'f37', 'f38', 'f41'):
        return (PAIR_TYPE, PAIR_GATE, PUBLIC_CHAIN, MARKETABILITY) if root == 'f28' else (PAIR_TYPE, PAIR_GATE, PUBLIC_CHAIN)
    if root in ('f32', 'f33', 'f35'):
        return (PAIR_TYPE, PAIR_GATE, PUBLIC_CHAIN, PRICE_AMOUNT)
    if root == 'f34':
        return (PAIR_TYPE, PAIR_GATE, PUBLIC_CHAIN, PRICE_AMOUNT, QUEUE_AMOUNT)
    if root == 'f36':
        return (PAIR_TYPE, PAIR_GATE, PUBLIC_CHAIN, PRICE_AMOUNT, MARKETABILITY)
    if root == 'f40':
        return (PAIR_TYPE, branch('f40_price_kernel', '具体幅度',
            '公开补量episode与新订单abs(p_new-p_old)距离、同价/近价门及价格相似度',
            '价格核两端均须有A；只用Qv、保留C、实际成交重建净权重图和精确匹配',
            'formal_scorers.score_iceberg_like_replenishment;formal_f40_stages'))
    if root == 'f42':
        return (PAIR_TYPE, PAIR_GATE, OLD_PASSIVE, TARGET) if 'targetrepair' in member else (PAIR_TYPE, PAIR_GATE, OLD_PASSIVE, PRICE_AMOUNT)
    if root == 'f43':
        return (PAIR_TYPE, PAIR_GATE, OLD_PASSIVE, PRICE_AMOUNT, QUEUE_AMOUNT)
    if root in ('f44', 'f45', 'f46', 'f47', 'f66', 'f67', 'f68', 'f69', 'f70', 'f71', 'f76', 'f77', 'f78', 'f79', 'f81'):
        # Exact branch/profile lists come from the native response registry.
        from .formal_response_templates import RESPONSE_TEMPLATE_SPECS
        native = next((s for s in RESPONSE_TEMPLATE_SPECS if s.factor_id == member), None)
        profiles = set(native.branch_to_action_profile.values()) if native else {
            'active_priority', 'retreat'} if root == 'f44' or (root == 'f45' and '_nar' in member) else {'chase', 'retreat'}
        result = [PAIR_TYPE, PAIR_GATE, OLD_PASSIVE, PRICE_AMOUNT]
        if 'active_priority' in profiles:
            result.append(ACTIVE_GAIN)
        result.append(branch('event_branches', '规则下界',
            json.dumps(dict(native.branch_to_action_profile) if native else {'source': member}, sort_keys=True),
            '本列触发、方向和ownership沿用源规格；触发流只取公开A/T/保留C。'
            '逐动作分支资格在匹配前判断，chase/retreat具体价差仅A；主动撤量退让仍使用公开C',
            'formal_response_templates.RESPONSE_TEMPLATE_SPECS;formal_scorers._score_response_pairs'))
        return tuple(result)
    if member == 'dm09':
        return (branch('two_levels_reachable', '规则下界',
            'Qv==D1+D2 AND D1,D2>0 AND 初始公开执行量==Qv AND 无A余量 AND 可达p2',
            '公开初始成交确实消耗两档时，买L下界>=p2、卖L上界<=p2；'
            '不支持两档的市价类型已由可行集排除，其余类型均可达，故纳入；否则按F三值判定',
            'depth_match_factors.score_depth_match;depth_match_panel.project_depth_match_events'),)
    if member == 'dm10':
        return (branch('first_level_price_cap', '规则下界',
            '只吃完第一档且Qv>D1、随后公开同价A余量、无被动成交且100ms内主动全撤',
            '有A用p_A判断B1；纯成交无A余量且无保留主动C，此联合条件确定为假。R已删除，不作为快撤证据',
            'depth_match_factors.score_depth_match;depth_match_panel._execution_scan'),)
    raise ValueError(f'member lacks explicit v2 branches: {member}')


def branch_inventory():
    result = {}
    for group in visible_union_inventory().values():
        for member in group['G1_visible']:
            result[member] = member_branches(member)
    result.update({name: member_branches(name) for name in ('dm09', 'dm10')})
    if len(result) != 59:
        raise ValueError('expected 57 members and two depth definitions')
    return result


def definition_v2(row, *, v1, union_sha256):
    alias = row['column'].split('__')[0]
    logical, family = row['logical_factor'], row['family']
    member = alias if family == 'base_scorer_projection' else logical if logical in ('dm09', 'dm10') else None
    branches = [asdict(b) for b in member_branches(member)] if member else []
    body = dict(version=VERSION, column=row['column'], direction=row['direction'],
        source_record_id=row['source_record_id'], parameter_contract=row['parameter_contract'] or v1['parameter_contract'],
        source_numerator=row['numerator_definition'], source_population=row['population_definition'],
        source_denominator=row['denominator_definition'], source_weight=row['weight_definition'],
        common=COMMON, branches=branches, union_sha256=union_sha256,
        upper_contract='63成员保持四族；U_v为族内/族间max。上层沿用源公式、公开状态和冻结参数，'
            '所有成员权重改用v2评分；具体价格/队列幅度只用A；其他纯成交条件按F量词判断。'
            'f55/f56/f57保留四族均值/第二强/第三强；refresh和child保留独立结构权重；'
            'f131活动量分母、f132双侧0.8交集门、f133双方向压力分母沿用，不能统一除Nv。')
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    digest = hashlib.sha256(encoded).hexdigest()
    return dict(column=row['column'], P_group='G1', decision='重新设计', version=VERSION,
        definition_sha256=digest, registration_identity=f'{VERSION}:{digest}',
        definition_json=encoded.decode('utf-8'),
        v1_definition=v1['visible_definition'], v1_registration_identity=v1['registration_identity'],
        implementation_status='定义已登记；评分实现及数值验收待完成')
