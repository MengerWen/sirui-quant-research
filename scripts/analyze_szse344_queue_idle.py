"""按事件重建模型池空槽；CPU有效核继续使用cgroup实测值。"""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path


def analyze(events, start, end, slots=16):
    if end <= start:
        raise ValueError('事件窗口必须递增')
    costs=defaultdict(lambda: dict(calls=0,wall=0.,cpu=0.))
    cohorts={};owners={};pending=set();active=Counter();evaluating=set()
    idle=Counter();occupied=0.;last=start

    def account(now):
        nonlocal last,occupied
        seconds=max(0.,now-last);last=now
        running=min(slots,active['initialize']+active['advance'])
        occupied+=running*seconds
        vacant=slots-running
        weights=Counter()
        ready=max(0,len(pending)-active['advance'])
        dispatch=min(vacant,ready)
        if dispatch:
            idle['dispatch_or_slot_budget']+=dispatch*seconds
        vacant-=dispatch
        for key,row in cohorts.items():
            if row['done']:continue
            outstanding=sum(unit==key for unit,_ in pending)
            held=max(0,row['models']-outstanding)
            if held==0:continue
            if row['models']<row['expected']:
                weights['initialization']+=held
            elif key in evaluating:
                weights['checkpoint_evaluation']+=held
            elif outstanding:
                weights['five_fold_barrier']+=held
            else:
                weights['bookkeeping']+=held
        if not weights:
            if not cohorts:weights['input_fill']=1
            elif any(not r['done'] and r['models']<r['expected'] for r in cohorts.values()):
                weights['initialization']=1
            elif any(not r['done'] for r in cohorts.values()):weights['resident_limit_or_unidentified']=1
            else:weights['drain_or_unidentified']=1
        total=sum(weights.values())
        for phase,weight in weights.items():idle[phase]+=vacant*seconds*weight/total

    for event in sorted(events,key=lambda row:row['t']):
        t=event['t']
        if t < start:continue
        if t > end:break
        account(t)
        phase,state=event['phase'],event['state'];tid=event['tid']
        if phase in ('initialize','advance'):
            active[phase]+=1 if state=='start' else -1
        if phase=='evaluate_checkpoint' and tid in owners:
            if state=='start':evaluating.add(owners[tid])
            else:evaluating.discard(owners[tid])
        if state=='end' and phase!='queue':
            cost=costs[phase];cost['calls']+=1;cost['wall']+=event.get('wall',0);cost['cpu']+=event.get('cpu',0)
        if phase!='queue':continue
        key=event.get('id')
        if state=='cohort_start':
            cohorts[key]=dict(models=0,expected=5,done=False);owners[tid]=key
        elif state=='model_initialized':cohorts[key]['models']+=1
        elif state=='advance_queued':pending.add((key,event['path']))
        elif state=='advance_completed':pending.discard((key,event['path']))
        elif state=='cohort_complete':
            cohorts[key]['done']=True;evaluating.discard(key)
            pending={pair for pair in pending if pair[0]!=key}
        elif state=='evaluation_queued' and tid in owners:evaluating.add(owners[tid])
        elif state=='evaluation_returned' and tid in owners:evaluating.discard(owners[tid])
        elif state=='evaluation_process':
            cost=costs['evaluation_process'];cost['calls']+=1;cost['wall']+=event['wall'];cost['cpu']+=event['cpu']
    account(end)
    total=sum(idle.values())
    return dict(window_seconds=end-start,model_slot_capacity_seconds=slots*(end-start),
        occupied_model_slot_seconds=occupied,idle_model_slot_seconds=total,
        idle_allocation=[dict(phase=k,slot_seconds=v,percent=100*v/total if total else 0.) for k,v in sorted(idle.items())],
        phase_costs=dict(costs),
        method='空槽先分给已排队未执行的模型；其余按已驻留、未排队模型的阻塞状态比例分摊；无驻留模型时归输入填充或初始化。',
        limits=['这是模型执行池槽秒的描述性分摊，评价CPU可在池外执行；不等于cgroup未用CPU秒，也不是各原因的独立反事实损失。',
                '五折按本次冻结清单固定为5；缺少事件的旧B5b全程不按短采样比例回填。'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();root=args.root
    measurement=json.loads((root/'measurement.json').read_text())
    budget=json.loads((root/'budget.json').read_text())
    events=[json.loads(line) for line in (root/'phases.jsonl').read_text().splitlines()]
    result=analyze(events,budget['started_monotonic'],budget['started_monotonic']+measurement['elapsed_seconds'])
    result['resources']=measurement['resources']
    result['cgroup_unused_cpu_seconds']=16*measurement['resources']['wall_seconds']-measurement['resources']['cpu_seconds']
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


if __name__=='__main__':main()
