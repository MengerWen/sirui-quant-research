"""复用正式guard和单股准备，分阶段推进沪市冻结参数新增期。"""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import sys

import _bootstrap
from algobench.durable_control import durable_json
from algobench.formal_sse_incremental import validate_inputs
from run_sse_factor_batch import StockPreparation
import run_sse_public340_factor_production as production


def bounded_dates(days,size):
    production.dates(days,formal=True)
    if size not in (2,4):raise ValueError('描述符最多四日，正式生产最多两日')
    return [days[offset:offset+size] for offset in range(0,len(days),size)]


def campaign_dates(inputs,deferred,path=None):
    available=[day for day in inputs['dates'] if day not in deferred]
    if path is None:return available
    selected=list(production.dates(json.loads(Path(path).read_bytes()),formal=True))
    if not selected or not set(selected)<=set(available):
        raise ValueError('追加日期必须属于完整输入中可计算的日期')
    return selected


def qualification_acceptance(value,inputs,inventory):
    if (value.get('status')!='accepted' or value.get('exchange')!='XSHG'
            or value.get('canonical_dates')!=inventory['qualification_dates']
            or value.get('inputs_complete')!=inputs
            or value.get('all_stock_float_bits_verified') is not True
            or value.get('all_sources_and_merged_native_verified') is not True
            or value.get('monthly_scientific_audits_passed') is not True
            or value.get('guard_accepted') is not True
            or value.get('content_sha256')!=production.content_hash({k:v for k,v in value.items() if k!='content_sha256'})):
        raise ValueError('新增期批量运行需先完成绑定同一输入的资格验收')


def source_deferrals(path,inputs):
    if path is None:return {},None
    raw=Path(path).read_bytes();value=json.loads(raw)
    if (value.get('schema_version')!='sse-trade-side-readiness-probe-v1'
            or value.get('input_content_sha256')!=inputs['content_sha256']
            or [r['date'] for r in value['rows']]!=inputs['dates']):
        raise ValueError('待补成交方向的日期或输入身份不一致')
    deferred={}
    for row in value['rows']:
        if row['status']=='candidate_compatible':continue
        if (row['status']!='blocked_source_trade_side' or row.get('rows',0)<=0
                or not row.get('telemetry') or not row.get('side_counts')
                or all(side in ('B','S') for side in row['side_counts'])):
            raise ValueError('待补成交方向缺少真实不合法值证据')
        deferred[row['date']]=row
    import hashlib
    return deferred,dict(path=str(path),sha256=hashlib.sha256(raw).hexdigest())


class Campaign(StockPreparation):
    def __init__(self,args):
        pub=production.publication()
        inputs,digest=pub.read_json(args.incremental_inputs,with_sha256=True)
        validate_inputs(inputs,runtime_sha256=production.RUNTIME_SHA,
            scope_sha256=production.production_manifest()['scope_sha256'])
        self.inputs=inputs;self.input_reference=dict(path=str(args.incremental_inputs),sha256=digest)
        self.deferred_days,self.deferral_reference=source_deferrals(getattr(args,'source_deferrals',None),inputs)
        self.days=campaign_dates(inputs,self.deferred_days,getattr(args,'date_file',None))
        if not self.days:raise ValueError('没有可继续计算的完整日期')
        self.recovery=production.trade_side_recovery(getattr(args,'trade_side_recovery',None),self.days)
        self.inventory_path=args.output/'admission-inventory.json'
        args.batch='A';args.task_name='sse683-incremental-01a19b6a';args.guard_prefix='sse683-incremental'
        args.clock_root=args.hot/'A/clocks';args.admission_inventory=None
        args.control.mkdir(parents=True,exist_ok=True)
        super().__init__(args,scope_sha256=inputs['content_sha256'])
        self.dates_path=args.control/'dates-A.json';durable_json(self.dates_path,self.days)

    def state(self,stage,**extra):
        scope=dict(pending_compute_dates=sorted(self.deferred_days),source_deferrals=self.deferral_reference,
            target_end_date=getattr(self.args,'end_date',None),active_compute_dates=self.target_dates(),
            excluded_dates=[day for day in self.days if day not in self.target_dates()],
            pending_dates=self.pending_dates())
        super().state(stage,**{**scope,**extra})

    def normal(self):
        argv=self.common('A',[])
        # 单股准备的共享时钟和匹配缓存不进入正常日固定资源合同。
        for flag in ('--clock-root','--f40-cache-root'):
            while flag in argv:
                index=argv.index(flag);del argv[index:index+2]
        return [*argv,'--formal-production','--batch','A','--date-file',str(self.dates_path)]

    def prepare_normal(self,label):
        self.guarded(label,[sys.executable,'scripts/run_sse_public340_factor_production.py','prepare',*self.normal()])

    def describe(self):
        args=self.args;self.prepare_normal('descriptor-prepare')
        common=self.normal()
        for number,days in enumerate(bounded_dates(self.days,4)):
            part=args.control/f'descriptor-dates-{number:03}.json';durable_json(part,days)
            selected=list(common);selected[selected.index('--date-file')+1]=str(part)
            selected[selected.index('--attempt')+1]=args.attempt+f'-descriptor-{number:03}'
            self.guarded(f'descriptor-{number:03}',[sys.executable,'scripts/inspect_sse_factor_admission.py','inspect',*selected])
        self.guarded('inventory',[sys.executable,'scripts/build_sse_admission_inventory.py',
            '--expected-revision',args.expected_revision,'--preflight',str(args.control/'A/preflight.json'),
            '--bank-output',str(args.output/'A'),'--parent-tail-inventory',str(args.parent_tail_inventory),
            '--expected-parent-sha256',args.expected_parent_sha256,
            '--output',str(args.control/'admission-inventory.json'),'--publish',str(self.inventory_path),
            '--control',str(args.control/'inventory'),'--hot',str(args.hot/'inventory')])
        self.state('descriptors_complete',next_step='review_full_period_admission_then_qualify')

    def load_inventory(self,days=None):
        from build_sse_admission_inventory import validate_inventory
        days=self.days if days is None else days
        value=self.pub.read_json(self.inventory_path)
        preflight=dict(dates=days,members={day:self.inputs['phase_catalog']['days'][day]['requested_codes'] for day in days},
            runtime_sha256=production.RUNTIME_SHA,manifest=production.production_manifest(),
            phase_catalog_sha256=self.inputs['phase_catalog_reference']['sha256'],
            incremental_inputs=self.input_reference,revision=self.args.expected_revision)
        if self.recovery is not None:preflight['trade_side_recovery']=self.recovery
        validate_inventory(value,preflight)
        self.args.admission_inventory=self.inventory_path
        return value

    def run_dates(self,days,label):
        args=self.args;common=self.normal()
        for number,part_days in enumerate(bounded_dates(days,2)):
            part=args.control/f'{label}-dates-{number:03}.json';durable_json(part,part_days)
            selected=list(common);selected[selected.index('--date-file')+1]=str(part)
            selected[selected.index('--attempt')+1]=args.attempt+f'-{label}-{number:03}'
            self.guarded(f'{label}-run-{number:03}',[sys.executable,'scripts/run_sse_public340_factor_production.py','run',*selected])
        return self.stages[-1]

    def verify(self,label,binding,days=None):
        args=self.args
        pointer=Path(binding['manifest']).read_text().strip()
        command=[sys.executable,'scripts/verify_sse_factor_bank.py','--expected-revision',args.expected_revision,
            '--bank',str(args.output/'A/factor-bank'),'--preflight',str(args.control/'A/preflight.json'),
            '--guard-manifest',pointer,'--exit-record',str(Path(binding['manifest']).with_name(
                Path(binding['manifest']).stem+'-controller.json')),
            '--control',str(args.control/label),'--hot',str(args.hot/label),
            '--output',str(args.control/label/'acceptance.json'),'--publish',str(args.output/(label+'.json'))]
        if days is not None:
            path=args.control/(label+'-dates.json');durable_json(path,days)
            command+=['--date-file',str(path)]
        self.guarded(label,command)

    def qualify(self):
        inventory=self.load_inventory();days=inventory['qualification_dates']
        for row in inventory['tails']:
            if row['date'] in days:self.stock(row)
        for row in inventory['paired_new_stocks'].values():self.stock(row)
        self.prepare_normal('qualification-prepare')
        binding=self.run_dates(days,'qualification')
        self.verify('qualification-acceptance',binding,days)
        self.state('qualification_complete',next_step='review_qualification_resources_then_run_remaining_dates')

    def run(self):
        inventory=self.load_inventory();args=self.args
        accepted=self.pub.read_json(args.output/'qualification-acceptance.json')
        qualification_acceptance(accepted,self.input_reference,inventory)
        for row in [*inventory['tails'],*inventory['paired_new_stocks'].values()]:self.stock(row)
        self.prepare_normal('production-prepare')
        binding=self.run_dates(self.days,'production')
        self.finish(binding)

    def finish(self,binding):
        args=self.args
        selected=self.target_dates()
        command=[sys.executable,'scripts/reconcile_sse_factor_audits.py',
            '--expected-revision',args.expected_revision,'--bank',str(args.output/'A/factor-bank'),
            '--control',str(args.control/'monthly-reconciliation'),'--hot',str(args.hot/'monthly-reconciliation'),
            '--output',str(args.output/'monthly-reconciliation')]
        subset=selected!=self.days
        if subset:
            path=args.control/'final-dates.json';durable_json(path,selected)
            command+=['--date-file',str(path)]
        self.guarded('monthly-reconciliation',command)
        self.verify('final-acceptance',binding,selected if subset else None)
        cutoff=getattr(args,'end_date',None)
        included=lambda days:[day for day in days if cutoff is None or day<=cutoff]
        self.state('available_dates_complete' if self.deferred_days else 'complete',accepted_count=len(selected),
            pending_phase_dates=included(self.inputs.get('pending_dates',[])),
            requested_dates=len(included(self.inputs.get('requested_dates',self.days))),
            target_end_date=cutoff,excluded_dates=[day for day in self.days if day not in selected],
            next_step='resolve_pending_trade_sides' if self.deferred_days else
                'resolve_pending_phase_sources' if self.inputs.get('pending_dates') else 'combine_original_and_incremental_banks')

    def target_dates(self):
        cutoff=getattr(self.args,'end_date',None)
        if cutoff is None:return self.days
        if date.fromisoformat(cutoff).isoformat()!=cutoff or cutoff>self.days[-1]:
            raise ValueError('派发截止日必须为冻结日历范围内的ISO日期')
        selected=[day for day in self.days if day<=cutoff]
        if not selected:raise ValueError('派发截止日没有留下可计算日期')
        return selected

    def accepted_dates(self):
        from algobench.formal_factor_run_schedule import ReceiptStore
        root=self.args.output/'A/factor-bank'
        identity=self.pub.read_json(root/'run_identity.json',optional=True)
        if identity is None:return []
        if (identity['canonical_dates']!=self.days
                or identity.get('incremental_inputs')!=self.input_reference):
            raise ValueError('断点的规范日历或增量输入身份改变')
        store=ReceiptStore(root,self.args.hot/'accepted-readback',identity,
            production.production_manifest(),publisher=self.pub)
        return [day for day in self.days if store.load(day,'model328') is not None]

    def pending_dates(self):
        pending=sorted(set(getattr(self.args,'defer_date',None) or []))
        if not set(pending)<=set(self.target_dates()):
            raise ValueError('待查日期必须属于当前截止日内的完整计算目标')
        return pending

    def window_inventory(self,days,label):
        args=self.args;args.admission_inventory=None
        self.prepare_normal(label+'-describe-ready')
        part=args.control/(label+'-dates.json');durable_json(part,days)
        common=self.normal();common[common.index('--date-file')+1]=str(part)
        common[common.index('--attempt')+1]=args.attempt+'-'+label
        self.guarded(label+'-describe',[sys.executable,'scripts/inspect_sse_factor_admission.py','inspect',*common])
        name=args.attempt+'-'+label+'.json'
        self.inventory_path=args.output/'admission-inventories'/name
        local=args.control/'admission-inventories'/name
        self.guarded(label+'-inventory',[sys.executable,'scripts/build_sse_admission_inventory.py',
            '--expected-revision',args.expected_revision,'--preflight',str(args.control/'A/preflight.json'),
            '--bank-output',str(args.output/'A'),'--parent-tail-inventory',str(args.parent_tail_inventory),
            '--expected-parent-sha256',args.expected_parent_sha256,'--date-file',str(part),
            '--output',str(local),'--publish',str(self.inventory_path),
            '--control',str(args.control/'inventory'), '--hot',str(args.hot/'inventory')])
        return self.load_inventory(days)

    def advance(self):
        accepted=set(self.accepted_dates());paired_boards=set();binding=None;ordinary_checked=bool(accepted)
        target=set(self.target_dates())
        pending=set(self.pending_dates())-accepted
        for number,window in enumerate(bounded_dates(self.days,2)):
            days=[day for day in window if day in target and day not in accepted and day not in pending]
            if not days:continue
            label=f'w{number:03}'
            inventory=self.window_inventory(days,label)
            if not ordinary_checked:
                self.compare_ordinary(inventory);ordinary_checked=True
            for row in inventory['tails']:self.stock(row)
            for board,row in inventory['paired_new_stocks'].items():
                if board not in paired_boards:
                    self.stock(row);paired_boards.add(board)
            self.prepare_normal(label+'-production-ready')
            binding=self.run_dates(days,label)
            accepted.update(days)
            self.state('batch_complete',accepted_dates=sorted(accepted&target),accepted_count=len(accepted&target),
                preserved_outside_target=sorted(accepted-target),target_end_date=getattr(self.args,'end_date',None),
                next_step='produce_next_ready_window')
        if pending:
            self.state('pending_dates_remaining',accepted_dates=sorted(accepted&target),
                accepted_count=len(accepted&target),pending_dates=sorted(pending),
                next_step='resolve_input_evidence_and_resume_pending_dates')
            return
        if binding is None:
            raise ValueError('全部日期已有签收；请使用已有最终计算guard执行收尾')
        self.finish(binding)

    def compare_ordinary(self,inventory):
        tails={(row['date'],row['code']) for row in inventory['tails']}
        for day,reference in inventory['day_references'].items():
            descriptor=self.pub.read_json(Path(reference['path']))
            candidates=[row for row in descriptor['stocks'] if row['status']=='described'
                and 80_000<=row['input_rows']<=250_000 and (day,row['code']) not in tails]
            if candidates:
                row=min(candidates,key=lambda row:(abs(row['input_rows']-120_000),row['code']))
                self.stock(dict(row,date=day,require_paired_comparison=True))
                return
        raise ValueError('首批缺少覆盖普通股串行门槛的代表样本')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=('describe','qualify','run','advance'))
    p.add_argument('--expected-revision',required=True)
    p.add_argument('--attempt',required=True)
    for name in ('control','hot','output','native-build','reuse-bbo-root','incremental-inputs','parent-tail-inventory'):
        p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--expected-parent-sha256',required=True)
    p.add_argument('--execution-compatibility',type=Path)
    p.add_argument('--source-deferrals',type=Path)
    p.add_argument('--date-file',type=Path,help='完整输入内独立追加批次的显式日期')
    p.add_argument('--end-date',help='advance只派发截止日及以前日期，保留既有银行身份及所有签收结果')
    p.add_argument('--defer-date',action='append',help='advance显式暂缓的待查日期；保留目标及断点，阻止完整验收')
    p.add_argument('--trade-side-recovery',type=Path)
    p.add_argument('--resource-config',type=Path)
    p.add_argument('--f40-cache-root',type=Path,action='append')
    p.add_argument('--stock-result-root',type=Path,action='append')
    args=p.parse_args()
    if (args.end_date is not None or args.defer_date) and args.stage!='advance':
        p.error('--end-date和--defer-date仅用于按断点分批派发的advance阶段')
    campaign=Campaign(args)
    getattr(campaign,args.stage)()


if __name__=='__main__':main()
