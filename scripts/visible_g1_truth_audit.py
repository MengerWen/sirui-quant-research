"""纯成交资格的逐成员真值审计，只返回股票日计数。"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from unittest.mock import patch

import numpy as np

from algobench.sse_visible_g1_v2 import member_branches
from algobench.visible_candidate_policy import _A_PAIR_LOGICS
from algobench.visible_order_predicates import Truth, decide, marketable, native_truth, price_comparison, types_in


def tally(values):
    counts = Counter(Truth(int(v)).name for v in values)
    return {name: int(counts[name]) for name in ('TRUE', 'FALSE', 'UNKNOWN')}


class MemberTruthAudit:
    """静态资格按纯成交订单计一次，链价格条件按实际已匹配边计。

    静态证明先于竞争和评分，不能解读为最终正分订单数。幅度分支的
    FALSE表示缺少公开A资格，真值是公开发布事实，不是未知价差为零。
    """

    def __init__(self, policy, visible, native_order, members, member_logics):
        self.policy = policy
        self.visible = visible
        self.members = tuple(members)
        self.member_logics = member_logics
        self.native = {}
        for row in native_order.itertuples(index=False):
            kind = row.ord_type.decode('ascii') if isinstance(row.ord_type, bytes) else str(row.ord_type)
            kind = kind.strip().upper()
            self.native[int(row.order_id)] = (kind, int(round(float(row.price)*100)) if kind == 'L' else None, int(row.qty))
        self.conflicts = Counter()
        self.public_quality = Counter()
        self.chain_counts = {m: Counter() for m in members}
        self.chain_conflicts = {m: Counter() for m in members}
        self.common = {name: Counter() for name in ('pair_types', 'marketability', 'limit_type')}
        self.common_conflicts = {name: Counter() for name in self.common}
        facts = visible.classifications.set_index('order_id')
        self.pure_count = len(policy.pure_ids)
        for oid in policy.pure_ids:
            feasible = policy.feasible[oid]
            kind, price, quantity = self.native[oid]
            candidates = ('L',) if kind == 'L' else ('own_best',) if kind == 'U' else tuple(t for t in feasible.types if t != 'L')
            if not any(t in feasible.types and feasible.quantity_by_type[t][0] <= quantity <= feasible.quantity_by_type[t][1] for t in candidates):
                self.conflicts['native_type_or_quantity_outside_feasible_set'] += 1
            if kind == 'L' and ('L' not in feasible.types or price < feasible.limit_lower or (feasible.limit_upper is not None and price > feasible.limit_upper)):
                self.conflicts['native_limit_outside_feasible_set'] += 1
            if bool(facts.at[oid, 'has_visible_add']):
                self.conflicts['pure_order_has_public_add'] += 1
            context = visible.price_contexts[oid]
            if context['opposite_best'] is None:
                self.public_quality['missing_opposite_best_at_public_entry'] += 1
            predicates = [('pair_types', types_in('L', 'own_best', 'five_ioc', 'all_ioc', 'fill_or_kill', 'opposite_best')),
                          ('limit_type', types_in('L'))]
            if context['opposite_best'] is not None:
                predicates.append(('marketability', marketable(context['side'], context['opposite_best'])))
            else:
                self.common['marketability']['UNKNOWN'] += 1
            for name, predicate in predicates:
                decision = decide(predicate, feasible)
                if name == 'marketability' and decision != policy.certificates[oid]:
                    self.conflicts['policy_certificate_differs_from_quantifier'] += 1
                self.common[name][decision.name] += 1
                actual = native_truth(predicate, kind, price)
                if decision != Truth.UNKNOWN:
                    if actual == Truth.UNKNOWN:
                        self.common_conflicts[name]['truth_unresolved'] += 1
                    elif actual != decision:
                        self.common_conflicts[name]['contradiction'] += 1
        self.cancelled_pure = len(set(visible.cancel.order_id) & set(policy.pure_ids))
        self.depth_members = {}
        if self.cancelled_pure:
            self.conflicts['pure_order_has_retained_cancel'] += self.cancelled_pure

    def _audit_signs(self, frame):
        member = self.policy.member
        if member not in self.chain_counts or self.policy.cache_group == 'A':
            return
        for row in frame.itertuples(index=False):
            oid = int(row.replacement_order_id)
            if oid not in self.policy.pure_ids or not np.isfinite(row.old_price_tick):
                continue
            kind, price, _ = self.native[oid]
            for operation in ('gt', 'eq', 'lt'):
                predicate = types_in('L') & price_comparison(operation, int(row.old_price_tick))
                decision = decide(predicate, self.policy.feasible[oid])
                self.chain_counts[member][decision.name] += 1
                if decision != Truth.UNKNOWN:
                    actual = native_truth(predicate, kind, price)
                    if actual == Truth.UNKNOWN:
                        self.chain_conflicts[member]['truth_unresolved'] += 1
                    elif actual != decision:
                        self.chain_conflicts[member]['contradiction'] += 1

    @contextmanager
    def activate(self):
        original = self.policy.price_signs
        def signs(frame):
            self._audit_signs(frame)
            return original(frame)
        with patch.object(self.policy, 'price_signs', signs):
            yield self

    def audit_depth(self, projected):
        counters = {m:Counter() for m in ('dm09', 'dm10')}
        conflicts = {m:Counter() for m in counters}
        for row in projected.itertuples(index=False):
            oid = int(row.order_key.rsplit(':', 1)[-1])
            if oid not in self.policy.pure_ids:
                continue
            proved = bool(row.R2 == 1 and row.Q == row.D1+row.D2 and row.D1 > 0 and row.D2 > 0)
            counters['dm09']['UNKNOWN' if row.A < 0 else 'TRUE' if proved else 'FALSE'] += 1
            counters['dm10']['FALSE'] += 1
            if row.A < 0:
                self.public_quality['depth_book_unknown'] += 1
            if proved and row.A >= 0:
                threshold = int(row.p2)//100
                side = self.visible.price_contexts[oid]['side']
                predicate = ~types_in('L', 'own_best') | (types_in('L') & price_comparison('ge' if side == 'B' else 'le', threshold))
                decision = decide(predicate, self.policy.feasible[oid])
                kind, price, _ = self.native[oid]
                actual = native_truth(predicate, kind, price)
                if decision != Truth.TRUE:
                    conflicts['dm09']['accepted_without_certain_reachability'] += 1
                if actual != Truth.TRUE:
                    conflicts['dm09']['native_reachability_contradiction'] += 1
        for member, counts in counters.items():
            count_values = {k:int(counts[k]) for k in ('TRUE','FALSE','UNKNOWN')}
            self.depth_members[member] = dict(qualification=count_values, condition_counts=count_values,
                unknown_fraction=counts['UNKNOWN']/sum(counts.values()) if sum(counts.values()) else None,
                contradictions=sum(conflicts[member].values()), conflicts=dict(conflicts[member]),
                branches=dict(public_depth_qualification=dict(counts=count_values,
                    proof='dm09公开两档执行及Qv联合门，接受时另核对全可行集及原生限价可达p2；dm10纯成交缺少公开A余量和主动C')))

    def summary(self):
        result = {}
        public_false = dict(TRUE=0, FALSE=self.pure_count, UNKNOWN=0)
        for member in self.members:
            logic = self.member_logics[member]
            qualification = (public_false if logic in _A_PAIR_LOGICS or logic == 'near_touch_fleeting'
                             else self.common['marketability'])
            branches = {}
            conflicts = Counter()
            for branch in member_branches(member):
                if branch.category == '具体幅度' or branch.name in ('front_keep', 'old_passive_at_event'):
                    counts = public_false
                    proof = '公开A或存活主动C资格；纯成交订单不具备该公开事实'
                elif branch.name in ('public_chain', 'event_branches'):
                    counts = {}
                    proof = '不新增纯成交原始属性条件；价格类型证书计入pair_price_lane，具体幅度资格单独登记。公开时序、数量和事件响应仍由原评分器检验'
                else:
                    key = 'limit_type' if branch.name == 'limit_type' else 'pair_types' if branch.name == 'pair_types' else 'marketability'
                    counts = self.common[key]
                    conflicts.update(self.common_conflicts[key])
                    proof = '原类型/限价在合法集上的共同类型及可成交性证书；幅度子分支另限A'
                branches[branch.name] = dict(counts={k:int(counts.get(k,0)) for k in ('TRUE','FALSE','UNKNOWN')}, proof=proof)
            chain = self.chain_counts[member]
            branches['matched_chain_price_relations'] = dict(counts={k:int(chain[k]) for k in ('TRUE','FALSE','UNKNOWN')}, proof='实际已匹配边上L且p_new>、=、<p_old三个布尔条件；旧价和原生价统一为0.01元整数格')
            conflicts.update(self.chain_conflicts[member])
            condition_counts = Counter()
            for branch in branches.values():
                condition_counts.update(branch['counts'])
            total = sum(condition_counts.values())
            result[member] = dict(qualification={k:int(qualification.get(k,0)) for k in ('TRUE','FALSE','UNKNOWN')},
                                  condition_counts=dict(condition_counts), unknown_fraction=condition_counts['UNKNOWN']/total if total else None,
                                  contradictions=sum(conflicts.values()), conflicts=dict(conflicts), branches=branches)
        result.update(self.depth_members)
        total_conflicts = sum(self.conflicts.values()) + sum(r['contradictions'] for r in result.values())
        return dict(schema='visible-g1-member-truth-v1', pure_orders=self.pure_count,
                    count_unit='每成员每纯成交订单的公开资格/共用价格类型证书各一次；链价格比较按实际匹配边每关系一次；不是正分数或候选边数',
                    contradictions=total_conflicts, feasibility_conflicts=dict(self.conflicts),
                    public_quality=dict(self.public_quality),members=result)


def aggregate_truth(records):
    members = {}
    feasibility = Counter()
    quality = Counter()
    total = 0
    for record in records:
        truth = record['truth']
        total += truth['contradictions']
        feasibility.update(truth['feasibility_conflicts'])
        quality.update(truth.get('public_quality',{}))
        for member, value in truth['members'].items():
            result = members.setdefault(member, dict(qualification=Counter(), condition_counts=Counter(), contradictions=0, conflicts=Counter(), branches={}))
            for key in ('qualification','condition_counts','conflicts'):
                result[key].update(value[key])
            result['contradictions'] += value['contradictions']
            for branch, detail in value['branches'].items():
                result['branches'].setdefault(branch, Counter()).update(detail['counts'])
    for result in members.values():
        n = sum(result['condition_counts'].values())
        result['unknown_fraction'] = result['condition_counts']['UNKNOWN']/n if n else None
    return dict(contradictions=total, feasibility_conflicts=dict(feasibility), public_quality=dict(quality),members=members,
                count_unit=records[0]['truth']['count_unit'] if records else None)
