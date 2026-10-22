"""独立沪市公开行为定义；原生回放与因子可读属性分别处理。"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
import hashlib
import json

import numpy as np
import pandas as pd

NAMESPACE = 'sse-visible-v3'
EXCLUDED_MEMBERS = frozenset((
    'f14_pricesave_c', 'f15_aggrep_c', 'f16_priceprio_c',
    'f32_reprice_c', 'f35_costsave_c', 'f51_revcycle_c',
))
DISPLAY_LOGICS = frozenset((
    'same_level_refresh', 'bbo_following_run', 'iceberg_like_replenishment',
))


def union_inventory():
    from .formal_consensus import FORMAL_FAMILY_GROUPS
    return {family: tuple(member for group in groups for member in group.members
                          if member not in EXCLUDED_MEMBERS)
            for family, groups in FORMAL_FAMILY_GROUPS.items()}


def public_revision_reasons(column):
    """静态列依赖；数值是否变化不改变该定义的版本归属。"""
    member = column.split('__')[0]
    reasons = []
    if member in ('f38_adaptive_c', 'f41_reactive_c', 'f42_bq_own_c', 'f42_bq_opp_c',
                  'f44_deplete_c', 'f45_spread_wid_c', 'f46_imbflip_c', 'f47_voljump_c', 'f51_revcycle_c'):
        reasons.append('C1')
    if member in ('f13_refresh_c', 'f33_bbofollow_c', 'f40_iceberg_c',
                  'f42_bq_own_targetrepair_c', 'f42_bq_opp_targetrepair_c', 'f36_escalate_c'):
        reasons.append('C2')
    if member == 'f06_touchfleet_c':
        reasons.append('C3')
    number = int(column[1:].split('_')[0]) if column.startswith('f') else 0
    structural_zero = (number in (110,112,114) and '__side_sell' in column
                       or number in (111,113,115) and '__side_buy' in column)
    if number >= 54 and number != 105 and not structural_zero and not member.endswith('_eventmatch_c'):
        if number in (99,100):
            reasons.append('C2/C3 refresh and passivity; no union')
        elif number == 104:
            reasons.append('C1/C2 f13/f33/classic f42; no union')
        elif number in (109,112,113):
            reasons.append('C2 child escalation; no union')
        else:
            reasons.append('union/context/purpose propagation of C1/C2/C3')
    return reasons


def public_revision_construction(column, original):
    member = column.split('__')[0]
    if member == 'f06_touchfleet_c':
        return '纯成交被动性为0；有初始成交的挂出余量按入场前盘口取被动性0。其余按进场前盘口计算原f05×被动性×近触核，沿用Qv、t0和观察期。'
    if member == 'f13_refresh_c':
        return '旧单须有可撤显示报价，新单计入挂出与纯成交。价格分别取pA与pX；沿原配对、价格衰减核、local-best、双端归属及观察期归约。'
    if member == 'f33_bbofollow_c':
        return '公开配对图计入纯成交新单，挂出取pA、纯成交取pX；新旧价变减对应同侧BBO变动的残差套原核，沿原匹配、建链与归约。'
    if member == 'f40_iceberg_c':
        return '完整公开生命周期计入纯成交新单；挂出价取pA、纯成交价取pX。沿原L类型门、成交片段、时间/价格/数量核、精确匹配、简单路径与归属。'
    if member.startswith('f42_') and 'targetrepair' in member:
        return '目标价为对应BBO_after+(旧价-BBO_before)；挂出新单用pA、纯成交新单用pX。原目标距离改善核、1tick目标变化门、new ownership和匹配保持不变。'
    if member == 'f36_escalate_c':
        return 'P_pair价格分支计入全部有公开价格的边，挂出取pA、纯成交取pX；原非零价变符号一致性×正向价变饱和核与原主动性分支取max，再乘原链质量、长度和Qv数量守恒。'
    if member == 'f54_algo_union_strength':
        return '公开方案A的57个保留成员分别在L/P/C/R族内取max，再跨族取max；成员采用sse-public-v4定义。沿原方向、Nv、观察期与可观测性归约。'
    if member.startswith('f99_'):
        return 'max(f13_refresh_c,f40_iceberg_c)×x06_passive_neartouch，沿原side/Nv归约。刷新分量含纯成交pX，x06采用入场前被动性；不乘union。'
    if member.startswith('f100_'):
        return 'max(f13_refresh_c,f40_iceberg_c)×x06_passive_neartouch×原共享恢复强度，沿原联合可观测域及side/Nv归约。刷新分量含纯成交pX，x06采用入场前被动性；不乘union。'
    if member.startswith('f104_'):
        return 'max(f13_refresh_c,f33_bbofollow_c,f42_bq_own_c,f42_bq_opp_c)×x07_stale_quote_250ms；源成员采用sse-public-v4，沿原side/Nv归约，不乘union。'
    if 'C1' in public_revision_reasons(column):
        return (member+'：经典响应边的纯成交新单退价部分为0，数量缩减为sat((撤前余量−Qv)+/撤前余量;c_quantity_reduction)，两者取max。'
                '挂出新单、追价、排队、原事件核、配对、链/匹配、ownership、观察期和归约沿用原式。')
    if public_revision_reasons(column):
        return (original.replace('显示f13','f13（含纯成交pX）').replace('显示f33','f33（含纯成交pX）')
                .replace('f13显示刷新','f13公开刷新（含纯成交pX）').replace('f40显示补量','f40公开补量（含纯成交pX）')
                +' 本列原公式、方向、分母和观察期保持，实际消费的成员、族、union A或上下文采用sse-public-v4。')
    return original


def priorityworse_revision_reasons(column):
    """priorityworse 与实际消费 P 族或 union 的静态列依赖。"""
    member = column.split('__')[0]
    if member == 'f16_priorityworse_c':
        return ['priorityworse_postmatch_zero_pure_replacement']
    if not member.startswith('f') or member.endswith('_eventmatch_c'):
        return []
    number = int(member[1:].split('_')[0])
    independent = (99,100,104,105,109,112,113,118,119,120)
    structural_zero = (number in (110,114) and '__side_sell' in column
                       or number in (111,115) and '__side_buy' in column)
    if number >= 54 and number not in independent and not structural_zero:
        return ['P_family_union_context_purpose_priorityworse_propagation']
    return []


def registration_rows(columns, *, public_definition='v5'):
    """用逐列科学合同绑定身份；dm03/04不产生候选注册。"""
    rows = []
    if public_definition not in ('v3', 'v4', 'v5'):
        raise ValueError('unknown public definition')
    for source in columns.to_dict('records'):
        logical = source['logical_factor']
        if logical in ('dm03', 'dm04'):
            continue
        number = int(logical[1:].split('_')[0]) if logical.startswith('f') else 0
        affected = (number >= 54 or number in (38, 41, 42, 44, 45, 46, 51))
        if number in (99,100,104,105,109,112,113):
            affected = False
        if number == 42 and 'targetrepair' in source['column']:
            affected = False
        if number == 45 and '_wid' in source['column']:
            affected = False
        category = 3 if number in (66, 68, 70, 76, 78, 81) else int(source['recommended_class'])
        for version in ('px', 'act') if affected else ('shared',):
            payload = dict(namespace=NAMESPACE, source_column=source['column'],
                version=version, category=category, union_members=union_inventory(),
                construction=source['single_value_construction'],
                response='pure: K(side*(pX-p_old)) / clip(1-M_old,0,1); active_priority px=max(price,active), act=active',
                common='Qv; first public message t0; actual A display; immediate ahead=0; public trade prices',
                replay='szse-matching-episodes-v6',
                cancel_classification='szse-observable-immediate-residual-v1',
                engine_input='public-input-substitution-v1',
                parameter_contract='current frozen bundle; no refitting')
            from .formal_definition_versions import column_definition
            changed = column_definition(source['column'])
            if changed:
                payload['scientific_definition'] = changed
            if source['column'].startswith(('f16_queueimp_same_', 'f16_frontkeep_')):
                payload['same_price_definition'] = 'pX_equals_old_price_immediate_ahead_zero_v2'
                payload['construction'] = ('同价比较用新单公开价格（无挂单时为最深成交价pX）；'
                    '即时完成新单前排量为0；queueimp_same与frontkeep不要求新单挂出，沿用各自原评分公式。')
            if source['column'].startswith('f105_'):
                payload['same_price_upstream'] = 'f16_pX_equals_old_price_immediate_ahead_zero_v2'
            reasons = public_revision_reasons(source['column'])
            namespace = NAMESPACE
            if public_definition != 'v3' and reasons:
                namespace = 'sse-public-v4'
                payload.update(namespace=namespace, revision_reasons=reasons,
                    construction=public_revision_construction(source['column'], source['single_value_construction']),
                    pure_retreat='max(0, sat((remaining-Qv)+/remaining; c_quantity_reduction)); classic px/act',
                    pure_inclusion='f13/f33/f40/f42 targetrepair/f36 price: public pX; original scoring kernels',
                    passivity='entry pre-BBO; initial execution implies zero passivity; pure=0',
                    upstream_definition='sse-public-v4; same L/P/C/R union A inventory')
            priority_reasons = priorityworse_revision_reasons(source['column'])
            if public_definition == 'v5' and priority_reasons:
                namespace = 'sse-public-v5'
                base_construction = payload['construction'].replace('成员采用sse-public-v4定义',
                    'priorityworse采用sse-public-v5，其余成员采用sse-public-v4定义').replace(
                    '实际消费的成员、族、union A或上下文采用sse-public-v4',
                    '实际消费的成员、族、union A或上下文使用v5的priorityworse，其余根分量沿用v4')
                construction = ("与其余f16分量共用完整候选和local-best匹配；匹配后新单为纯成交单的priorityworse乘子为0。"
                    "挂出新单沿原退价、同价排队劣化、双端归属、观察期及side/Nv归约。"
                    if source['column'].startswith('f16_priorityworse_c__') else
                    base_construction+" priorityworse采用完整候选匹配后纯成交新单置零；本列沿原P族、union A及用途公式传播。")
                payload.update(namespace=namespace,priorityworse_revision_reasons=priority_reasons,
                    construction=construction,
                    priorityworse='same shared f16 local-best edges; zero multiplier for pure new order after matching',
                    upstream_definition='sse-public-v5; only priorityworse changes from v4; same L/P/C/R union A inventory',
                    upstream_priorityworse_definition='sse-public-v5; same L/P/C/R union A inventory')
            definition = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
            digest = hashlib.sha256(definition.encode()).hexdigest()
            suffix = '' if version == 'shared' else '_'+version
            rows.append(dict(source_column=source['column'], column=source['column']+suffix,
                logical_factor=logical, category=category, version=version,
                registration_identity=f'{namespace}:{digest}:{source["column"]}{suffix}',
                definition_sha256=digest, definition_json=definition))
    return rows


def public_order_facts(plan, trade):
    """仅导出可见属性；原始类型仅在回放计划中用于构造公开流。"""
    rows = []
    sequence = {oid: int(row.seq) for oid, row in plan.orders.items()}
    bid_seq = trade.bid_id.map(sequence).to_numpy()
    ask_seq = trade.ask_id.map(sequence).to_numpy()
    active = np.where(bid_seq > ask_seq, trade.bid_id, trade.ask_id)
    executions = trade.assign(_active=active)
    executions = executions.loc[pd.to_datetime(executions.data_time).ge(plan.source_day+' 09:30:00')]
    groups = {int(oid): group for oid, group in executions.groupby('_active', sort=False)}
    for oid, item in plan.classifications.items():
        qv = int(item.initial_quantity)+int(item.published_remainder)
        if qv <= 0:
            continue
        source = plan.orders[oid]
        fills = groups.get(oid)
        p_x = np.nan
        if fills is not None:
            p_x = float(round(float(fills.price.max() if source.side == 'B' else fills.price.min())*10000.))
        first = pd.Timestamp(fills.data_time.iloc[0]) if fills is not None else pd.Timestamp(source.data_time)
        rows.append(dict(order_id=oid, side=source.side, quantity=qv,
            has_add=bool(item.has_visible_add), initial_quantity=int(item.initial_quantity),
            display_price=float(item.resting_price_tick) if item.has_visible_add else np.nan,
            execution_price=p_x, first_time=first,
            initial_end_seq=int(source.initial_end_seq),
            last_initial_time=pd.Timestamp(fills.data_time.iloc[-1]) if fills is not None else first,
            removed_cancel_seq=item.removed_cancel_seq,
            complete=not bool(item.terminal_incomplete)))
    columns = ('order_id','side','quantity','has_add','initial_quantity','display_price',
        'execution_price','first_time','initial_end_seq','last_initial_time','removed_cancel_seq','complete')
    result = pd.DataFrame(rows, columns=columns).set_index('order_id', drop=False)
    # 零可见量订单不入事实表，其自动撤单仍须从公开消息流排除。
    result.attrs['removed_cancel_sequences'] = tuple(sorted({
        int(item.removed_cancel_seq) for item in plan.classifications.values()
        if pd.notna(item.removed_cancel_seq)}))
    return result


class VisibleV3Policy:
    """历史向量审计中的规则计算；引擎入口使用公开输入接口。"""
    version = 3
    online_pair_reduction = True
    enable_trade_price_concentration = True
    pair_execution = 'stream'
    reference_response = False

    def __init__(self, facts, *, variant, placeholder=None, true_prices=None, shared_scores=None):
        if variant not in ('px', 'act'):
            raise ValueError('v3 response variant must be px or act')
        self.facts = facts.copy()
        self.variant, self.placeholder = variant, placeholder
        self.true_prices = true_prices
        self.member = self.logic = ''
        self.counts = defaultdict(Counter)
        self.pure_ids = frozenset(facts.index[~facts.has_add].astype(int))
        self._pure_index = pd.Index(sorted(self.pure_ids), dtype='int64')
        self._certificate_array = np.ones(len(self._pure_index), dtype=np.int8)
        self.candidate_memory_budget = (8 if len(facts) > 200000 else 2)*1024**3
        self.branch_statistics = defaultdict(Counter)
        self.classic_scales = {}
        self.shared_scores = shared_scores
        self.reused_members = set()

    @contextmanager
    def activate(self):
        raise RuntimeError('v3 engine execution requires substitute_public_input and factor_input')
        yield

    @contextmanager
    def scorer(self, member, logic):
        previous = self.member, self.logic
        self.member, self.logic = member, logic
        try:
            yield
        finally:
            self.member, self.logic = previous

    def scope_for(self, logic, params=None):
        display = logic in DISPLAY_LOGICS
        if logic == 'queue_priority_component':
            registered = str(params.registered_logic) if params is not None else self.member
            display = not ('priceprio' in registered or 'price_priority' in registered)
        return 'A' if display else 'public'

    @property
    def cache_group(self):
        return self.scope_for(self.logic)

    def prices(self, ids):
        facts = self.facts.reindex(np.asarray(ids, dtype=np.int64))
        values = np.where(facts.has_add.fillna(False), facts.display_price, facts.execution_price).astype(float)
        if self.true_prices is not None:
            pure = ~facts.has_add.fillna(False).to_numpy(bool)
            reference = pd.Series(self.true_prices).reindex(facts.index).to_numpy(float)
            values[pure] = reference[pure]
        return values

    def score(self, member, params, compute):
        from .formal_scoring_workspace import clone_scorer_output, score_parameters_signature
        root = member.split('_')[0]
        # F40同时交付匹配证据，重用其公共匹配缓存而非单独重用评分向量。
        affected = root in ('f38','f40','f41','f42','f44','f45','f46','f51','f66','f68','f70','f76','f78','f81')
        if self.shared_scores is None or affected:
            return compute()
        key = (member, score_parameters_signature(params))
        if key in self.shared_scores:
            self.reused_members.add(member)
            return clone_scorer_output(self.shared_scores[key])
        output = compute()
        self.shared_scores[key] = clone_scorer_output(output)
        return output

    def lifecycle(self, frame):
        result = frame.loc[frame.order_id.isin(self.facts.index)].copy()
        facts = self.facts.reindex(result.order_id)
        pure = ~facts.has_add.to_numpy(bool)
        # 占位扰动发生于同一回放之后，随后因子投影不得依赖其编码。
        if self.placeholder is not None:
            result['ord_type'] = self.placeholder[1]
            result.loc[pure, 'submit_price_tick'] = self.placeholder[0]
        result['visible_has_add'] = ~pure
        result['ord_type'] = np.where(pure, 'V', 'L')
        prices = self.prices(result.order_id)
        for name in ('submit_price_tick', 'effective_price_tick_pre', 'amount_reference_price_tick_pre'):
            if name in result:
                result[name] = prices
        result['submit_qty'] = facts.quantity.to_numpy(np.int64)
        result['submit_ts'] = pd.to_datetime(facts.first_time.to_numpy())
        removed = set(self.facts.removed_cancel_seq.dropna().astype(int))
        if 'cancel_events' in result:
            result['cancel_events'] = result.cancel_events.map(
                lambda events: [dict(event) for event in (events or ()) if int(event['seq']) not in removed])
            result['cancelled_qty'] = result.cancel_events.map(lambda events: sum(int(event['qty']) for event in events))
            for prefix, index in (('first', 0), ('last', -1)):
                result[prefix+'_cancel_ts'] = result.cancel_events.map(lambda events: events[index]['ts'] if events else pd.NaT)
                result[prefix+'_cancel_seq'] = pd.array(result.cancel_events.map(lambda events: events[index]['seq'] if events else None), dtype='Int64')
        if 'fill_ratio' in result:
            result['fill_ratio'] = result.traded_qty/result.submit_qty
            result['cancel_ratio'] = result.cancelled_qty/result.submit_qty
        return result

    def prestate(self, frame):
        result = frame.copy()
        ids = result.action_order_id
        known = ids.isin(self.facts.index)
        pure = ids.isin(self.pure_ids)
        if self.placeholder is not None:
            result.loc[known, 'ord_type'] = self.placeholder[1]
            result.loc[pure, 'price_tick'] = self.placeholder[0]
        if 'ord_type' in result:
            result.loc[known, 'ord_type'] = np.where(pure[known], 'V', 'L')
        is_order = result.event_leg.eq('order')
        if 'initial_end_seq' in self.facts:
            sequences = result.seq.to_numpy(np.int64)
            for name in ('best_bid_tick_pre', 'best_ask_tick_pre'):
                if name not in result:
                    continue
                result['visible_display_'+name] = result[name].to_numpy(copy=True)
                selected = known & is_order & ids.map(self.facts.initial_quantity).gt(0)
                ends = ids[selected].map(self.facts.initial_end_seq).to_numpy(np.int64)
                positions = np.searchsorted(sequences, ends, side='right')
                valid = positions < len(result)
                targets = np.flatnonzero(selected)[valid]
                result.iloc[targets, result.columns.get_loc('visible_display_'+name)] = result[name].to_numpy()[positions[valid]]
        for name in ('price_tick', 'effective_price_tick_pre', 'amount_reference_price_tick_pre'):
            if name in result:
                selected = known & (is_order if name == 'price_tick' else True)
                result[name] = result[name].astype(float)
                result.loc[selected, name] = self.prices(ids[selected])
        if 'qty_ahead_pre' in result:
            initial_execution = ids.map(self.facts.initial_quantity).fillna(0).gt(0)
            result.loc[known & initial_execution & is_order, 'qty_ahead_pre'] = 0.
        result.loc[known & is_order, 'qty'] = ids[known & is_order].map(self.facts.quantity).to_numpy()
        if 'ts' in result:
            result.loc[known & is_order,'ts'] = pd.to_datetime(ids[known & is_order].map(self.facts.first_time)).to_numpy()
        # T价格来自公开成交字段，不从动作订单的报价列取值。
        trade = result.event_leg.astype(str).str.startswith('trade')
        if 'trade_price_tick' in result:
            result.loc[trade, 'price_tick'] = result.loc[trade, 'trade_price_tick']
        removed = set(self.facts.removed_cancel_seq.dropna().astype(int))
        keep = ~(result.event_leg.eq('cancel') & result.seq.isin(removed))
        keep &= ~is_order | known
        return result.loc[keep].copy()

    def canonical(self, frame):
        """评分器可访问的事件视图也只保留公开属性，回放输入不变。"""
        result = frame.copy()
        order = result.etype.eq('order')
        known = result.order_id.isin(self.facts.index)
        selected = order & known
        result['price_tick'] = pd.to_numeric(result.price_tick,errors='coerce').astype(float)
        if self.placeholder is not None:
            result.loc[selected,'ord_type'] = self.placeholder[1]
            result.loc[selected & result.order_id.isin(self.pure_ids),'price_tick'] = self.placeholder[0]
        result.loc[selected, 'ord_type'] = np.where(result.loc[selected, 'order_id'].isin(self.pure_ids), 'V', 'L')
        result.loc[selected, 'price_tick'] = self.prices(result.loc[selected, 'order_id'])
        result.loc[selected, 'qty'] = result.loc[selected, 'order_id'].map(self.facts.quantity).to_numpy()
        result.loc[selected,'ts'] = pd.to_datetime(result.loc[selected,'order_id'].map(self.facts.first_time)).to_numpy()
        removed = set(self.facts.removed_cancel_seq.dropna().astype(int))
        return result.loc[(~order | known) & ~(result.etype.eq('cancel') & result.seq.isin(removed))].copy()

    def display_marketability(self, lifecycle, prestates, theta, tick):
        aligned = prestates.reindex(lifecycle.order_id)
        facts = self.facts.reindex(lifecycle.order_id)
        buy = facts.side.eq('B').to_numpy()
        bid = pd.to_numeric(aligned.get('visible_display_best_bid_tick_pre', aligned.best_bid_tick_pre), errors='coerce').to_numpy(float)
        ask = pd.to_numeric(aligned.get('visible_display_best_ask_tick_pre', aligned.best_ask_tick_pre), errors='coerce').to_numpy(float)
        opponent = np.where(buy, ask, bid)
        gap = np.where(buy, 1., -1.)*(opponent-facts.display_price.to_numpy(float))
        return np.where(facts.has_add.to_numpy(bool), np.exp(-np.maximum(gap,0.)/(theta*tick)), 1.)

    def escalation_scores(self, artifact, marketability, params):
        """f36按LC030分别评价显示追价与实际方式升级的一致性。"""
        from .formal_primitives import sat
        edges_by_chain = dict(tuple(artifact.edges.groupby('chain_id',sort=False)))
        scores = {}
        for chain in artifact.chains.itertuples(index=False):
            edges = edges_by_chain.get(chain.chain_id)
            price_strength = 0.
            if edges is not None:
                displayed = self.facts.reindex(edges.cancel_order_id).has_add.to_numpy(bool)
                displayed &= self.facts.reindex(edges.replacement_order_id).has_add.to_numpy(bool)
                directed = pd.to_numeric(edges.directed_price_change_ticks,errors='coerce').to_numpy(float)
                selected = directed[displayed & np.isfinite(directed)]
                nonzero = selected[selected != 0.]
                consistency = abs(float(np.sign(nonzero).sum()))/len(nonzero) if len(nonzero) else 0.
                price_strength = consistency*sat(float(np.maximum(selected,0.).sum()),c=params.c_price)
            path = np.array([marketability.get(int(oid),np.nan) for oid in chain.order_ids],float)
            changes = np.diff(path)
            active_strength = 0.
            if np.isfinite(changes).all() and len(changes):
                positive, absolute = float(np.maximum(changes,0.).sum()),float(np.abs(changes).sum())
                active_strength = (positive/absolute if absolute else 0.)*sat(positive,c=params.c_marketability_gain)
            scores[str(chain.chain_id)] = (float(chain.edge_quality_mean)
                *sat(max(int(chain.node_count)-1,0),c=params.theta_chain_length)
                *float(chain.quantity_conservation)*max(price_strength,active_strength))
        return scores

    def classic_profiles(self, profiles, context, arguments):
        """经典响应使用该评分参数的核；旧单在动作时刻的对手BBO上评价。"""
        ids = arguments['replacement_ids']
        pure = np.isin(ids, tuple(self.pure_ids))
        positions = context.order_prestate.positions(ids)
        cancel_positions = context.cancel_prestate.positions(arguments['cancel_ids'], arguments['cancel_sequences'])
        side = self.facts.reindex(ids).side.to_numpy()

        def take(lookup, column, positions):
            source = lookup.columns.get(column)
            result = np.full(len(ids), np.nan)
            if source is not None:
                valid = positions >= 0
                result[valid] = np.asarray(source)[positions[valid]]
            return result

        bids = take(context.order_prestate, 'best_bid_tick_pre', positions)
        asks = take(context.order_prestate, 'best_ask_tick_pre', positions)
        bbo = np.where(side == 'B', asks, bids)
        old_price = self.prices(arguments['cancel_ids'])
        sign = np.where(side == 'B', 1., -1.)
        old_ahead = take(context.cancel_prestate, 'qty_ahead_pre', cancel_positions)
        for signature, (aggressive, retreat, queue) in profiles.items():
            theta = self.classic_scales.get((signature.c_price, signature.c_quantity_reduction,
                                            signature.c_queue_improvement))
            if theta is None:
                raise ValueError('v3 classic response requires its frozen marketability scale')
            active = np.clip(1.-np.exp(-np.maximum(sign*(bbo-old_price), 0.)/(100.*theta)), 0., 1.)
            valid = pure & np.isfinite(active)
            if self.variant == 'act':
                aggressive[valid] = active[valid]
            event_quantity = take(context.cancel_prestate, 'qty', cancel_positions)
            remaining = np.asarray(arguments['cancel_remaining'], dtype=float)
            shrink = np.divide(event_quantity, remaining, out=np.zeros(len(ids)), where=remaining > 0.)
            retreat[pure] = np.clip(shrink[pure], 0., 1.)
            known_queue = pure & np.isfinite(old_ahead) & (old_ahead > 0.)
            queue[pure] = 0.
            queue[known_queue] = 1.-np.exp(-1./signature.c_queue_improvement)
            self.branch_statistics[str(signature.c_price)].update(
                pure_candidates=int(pure.sum()), pure_positive=int(np.count_nonzero(aggressive[pure] > 0.)),
                pure_score_sum=float(np.sum(aggressive[pure])), total_score_sum=float(np.sum(aggressive)))
        return profiles

    def bbo_profiles(self, arrays, positions, params, aggressive, retreat, prestate):
        old_ids = np.asarray(arrays.array('cancel_order_id'))[positions]
        new_ids = np.asarray(arrays.array('replacement_order_id'))[positions]
        pure = np.isin(new_ids, tuple(self.pure_ids))
        order = prestate.loc[prestate.event_leg.eq('order')].drop_duplicates('action_order_id').set_index('action_order_id')
        aligned = order.reindex(new_ids)
        buy = self.facts.reindex(new_ids).side.eq('B').to_numpy()
        bbo = np.where(buy, pd.to_numeric(aligned.best_ask_tick_pre, errors='coerce'),
                       pd.to_numeric(aligned.best_bid_tick_pre, errors='coerce'))
        active = np.clip(1.-np.exp(-np.maximum(np.where(buy,1.,-1.)*(bbo-self.prices(old_ids)),0.)
                                  /(100.*params.theta_marketability_ticks)),0.,1.)
        if self.variant == 'act':
            aggressive[pure] = active[pure]
        event_qty = np.asarray(arrays.array('cancel_event_qty'),float)[positions]
        remaining = np.asarray(arrays.array('cancel_remaining_before'),float)[positions]
        shrink = np.divide(event_qty, remaining, out=np.zeros(len(positions)), where=remaining > 0.)
        retreat[pure] = np.clip(shrink[pure],0.,1.)
        return aggressive, retreat

    def order_contexts(self, ids, prestates, values, coverage, columns, tick, marketability_scale):
        facts = self.facts.reindex(ids)
        initial = facts.initial_quantity.to_numpy() > 0
        values[initial, columns['x15_aggressive']] = 1.
        coverage[initial, columns['x15_aggressive']] = True
        has_add = facts.has_add.to_numpy(bool)
        prices = facts.display_price.to_numpy(float)
        buy = facts.side.eq('B').to_numpy()
        bid = pd.to_numeric(prestates.get('visible_display_best_bid_tick_pre', prestates.best_bid_tick_pre), errors='coerce').to_numpy(float)
        ask = pd.to_numeric(prestates.get('visible_display_best_ask_tick_pre', prestates.best_ask_tick_pre), errors='coerce').to_numpy(float)
        same = np.where(buy, pd.to_numeric(prestates.best_bid_tick_pre, errors='coerce'),
                        pd.to_numeric(prestates.best_ask_tick_pre, errors='coerce'))
        opponent = np.where(buy, ask, bid)
        market = np.exp(-np.maximum(np.where(buy, 1., -1.)*(opponent-prices), 0.)/(tick*marketability_scale))
        valid = has_add & np.isfinite(prices) & np.isfinite(same) & np.isfinite(opponent)
        passive = np.where(valid & (np.abs(prices-same) <= tick+1e-12), 1.-market, 0.)
        values[:, columns['x06_passive_neartouch']] = passive
        coverage[:, columns['x06_passive_neartouch']] = valid | ~has_add

    def filter_pairs(self, frame):
        return frame.loc[~frame.replacement_order_id.isin(self.pure_ids)].copy() if self.cache_group == 'A' else frame

    def price_signs(self, frame):
        return np.sign(pd.to_numeric(frame.directed_price_change_ticks, errors='coerce').to_numpy(float))

    def prepare_pairs(self, arrays):
        ids = arrays['replacement_order_id']
        pure = np.isin(ids, tuple(self.pure_ids))
        if not pure.any():
            return arrays
        output = dict(arrays)
        old = self.prices(arrays['cancel_order_id'])/100.
        new = self.prices(ids)/100.
        sign = np.where(arrays['side'] == 'B', 1., -1.)
        directed = sign*(new-old)
        for name, values in (('old_price_tick', old), ('new_price_tick', new),
                             ('directed_price_change_ticks', directed), ('abs_price_diff_ticks', np.abs(new-old))):
            if name in output:
                changed = np.asarray(output[name], dtype=float).copy()
                changed[pure] = values[pure]
                output[name] = changed
        return output

    def summaries(self, members):
        return {member: dict(self.counts[member]) for member in members}

    def mechanisms(self, ids, scores, observable):
        from .formal_proxy_bank import MechanismEvidence, _aligned_scores, _aligned_observable
        groups = union_inventory()
        families, masks = [], []
        for members in groups.values():
            matrix = np.column_stack([_aligned_scores(scores[member], ids) for member in members])
            valid = np.isfinite(matrix)
            if observable is not None:
                valid &= np.column_stack([_aligned_observable(observable[member], ids) for member in members])
            families.append(np.where(valid, matrix, 0.).max(axis=1))
            masks.append(valid.any(axis=1))
        values, valid = np.column_stack(families), np.column_stack(masks)
        return MechanismEvidence(order_ids=ids, family_ids=tuple(groups), family_values=values,
            union=values.max(axis=1), observable=valid.any(axis=1), family_observable=valid,
            audit=dict(definition=NAMESPACE, variant=self.variant, member_count=57))
