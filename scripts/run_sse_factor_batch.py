"""按已核验 A/B 清单串行准备超大股，再交给公共跨日生产流水线。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

import _bootstrap
from algobench.durable_control import durable_json
from algobench.formal_f40_cache import index_matching_cache
from algobench.formal_model328_manifest import content_hash
import run_sse_public340_factor_production as production


def validate_schedule(value):
    if value['content_sha256']!=content_hash({k:v for k,v in value.items() if k!='content_sha256'}):
        raise ValueError('A/B 名单内容身份改变')
    a,b=value['a_dates'],value['b_dates']
    combined=sorted(a+b)
    production.dates(combined,formal=True)
    if len(combined)!=601 or len(set(a)&set(b)) or '2025-07-16' not in a:
        raise ValueError('A/B 清单必须完整覆盖 601 日，600930 复用日归 A')
    if a!=sorted(a) or b!=sorted(b):raise ValueError('批次日期必须升序')
    for row in value['stocks']:
        if row['date'] not in (a if row['batch']=='A' else b):
            raise ValueError('尾部股票日与批次日期不一致')
    return value


def f40_exclusive_required(row):
    return bool(row.get('f40_exclusive')) or 40*row['f40_maximum_side_edges']+4*1024**3>60*1024**3


def stage_watch_roots(command,control,hot):
    values=list(map(str,command));roots=[]
    for option,parent in (('--control',control),('--hot',hot)):
        if values.count(option)!=1 or values.index(option)+1>=len(values):
            raise ValueError('计算阶段必须声明唯一的控制与热目录')
        path=Path(values[values.index(option)+1]);parent=Path(parent)
        if path==parent or not path.is_relative_to(parent):
            raise ValueError('watchdog 必须绑定批次根下的计算阶段目录')
        roots.append(path)
    return roots


class StockPreparation:
    def __init__(self,args,*,scope_sha256):
        self.args=args
        production.revision(args.expected_revision)
        if not isinstance(scope_sha256,str) or len(scope_sha256)!=64 or any(c not in '0123456789abcdef' for c in scope_sha256):
            raise ValueError('单股准备必须绑定完整输入范围SHA')
        self.scope_sha256=scope_sha256
        self.pub=production.publication()
        self.cache_roots=list(args.f40_cache_root or [])
        self.result_roots=list(args.stock_result_root or [])
        self.stages=[]

    def state(self,stage,**extra):
        value=dict(task=getattr(self.args,'task_name','sse-factor-production-20261101-01a192e5'),batch=self.args.batch,
            stage=stage,revision=self.args.expected_revision,stages=self.stages,
            input_scope_sha256=self.scope_sha256,updated_epoch=time.time(),
            batch_progress=str(self.args.control/self.args.batch/'progress.json'),**extra)
        durable_json(self.args.control/'progress.json',value)

    def guarded(self,label,command):
        args=self.args
        watch_roots=stage_watch_roots(command,args.control,args.hot)
        control=args.control/'guards';control.mkdir(parents=True,exist_ok=True)
        name=f'{getattr(args,"guard_prefix","sse601")}-{args.batch.lower()}-{label}-{args.attempt}'
        self.state('running',current_label=label,guard_name=name,next_step='wait_for_guard_completion')
        before=time.time()
        argv=[sys.executable,'scripts/run_guarded.py','--name',name,'--memory-max','100G',
            '--memory-swap-max','0','--cpu-quota','1600%','--trading-window','freeze',
            '--manifest-pointer', '--manifest-out',str(control/(name+'.json')),
            '--log',str(control/(name+'.log')),'--watchdog-timeout','7200',
            '--watchdog-cpu-progress','--watchdog-check-interval','30',
            *[value for root in watch_roots for value in ('--watchdog-path',str(root))],
            '--',*map(str,command)]
        status=subprocess.run(argv,cwd=production.ROOT).returncode
        row=dict(label=label,guard_name=name,exit_code=status,started_epoch=before,finished_epoch=time.time(),
            manifest=str(control/(name+'.json')))
        self.stages.append(row)
        durable_json(control/(name+'-controller.json'),row)
        if status:
            self.state('failed',failed_stage=row,next_step='diagnose_first_cause_before_another_attempt')
            raise subprocess.CalledProcessError(status,argv)

    def common(self,name,days,*,formal=False,checkpoint_root=None,checkpoints=True):
        args=self.args
        argv=['--expected-revision',args.expected_revision,'--control',str(args.control/name),
            '--hot',str(args.hot/name),'--output',str(args.output/name),
            '--attempt',args.attempt,'--bbo-native-build',str(args.native_build)]
        if checkpoints:
            argv+=['--bbo-side-checkpoints','--bbo-checkpoint-root',str(checkpoint_root or args.output/'bbo-side-checkpoints')]
        for day in days:argv+=['--date',day]
        for root in self.cache_roots:argv+=['--f40-cache-root',str(root)]
        for root in self.result_roots:argv+=['--stock-result-root',str(root)]
        if getattr(args,'execution_compatibility',None) is not None:
            argv+=['--execution-compatibility',str(args.execution_compatibility)]
        for name in ('incremental_inputs','clock_root','admission_inventory','resource_config','trade_side_recovery'):
            value=getattr(args,name,None)
            if value is not None:argv+=['--'+name.replace('_','-'),str(value)]
        if formal:argv+=['--formal-production','--batch',args.batch,'--tail-inventory',str(args.output/'tail-schedule.json')]
        return argv

    def cached_f40_stocks(self):
        entries=index_matching_cache(self.cache_roots) if self.cache_roots else {}
        return {json.loads(Path(path).read_bytes())['identity']['stock'] for path in entries.values()}

    def stock(self,row):
        args=self.args
        day,code=row['date'],row['code']
        name='stock-'+day.replace('-','')+'-'+code
        root=args.output/name
        key=day+'/'+code
        def check_paired(reference):
            if not row.get('require_paired_comparison'):return
            value,digest=self.pub.read_json(Path(reference['path']),with_sha256=True)
            if (digest!=reference['sha256'] or value['result'].get('paired_reference_verified') is not True
                    or len(value['result'].get('paired_reference_factor_values_sha256',''))!=64):
                raise ValueError('资格新股复用须具备实际同输入逐位对照签收')
        for preserved in self.result_roots:
            index=self.pub.read_json(preserved/'stock_results/index.json')
            if key in index['stocks']:
                check_paired(index['stocks'][key]);return
        existing=self.pub.read_json(root/'stock_results/index.json',optional=True)
        if existing is not None:
            if key not in existing['stocks']:raise ValueError('超大股结果索引缺少目标')
            check_paired(existing['stocks'][key])
            self.result_roots.append(root)
            return
        checkpoint=args.reuse_bbo_root if key=='2025-07-16/600930' else None
        common=self.common(name,[day],checkpoint_root=checkpoint)
        if f40_exclusive_required(row) and key not in self.cached_f40_stocks():
            facts=self.common(name,[day],checkpoints=False)
            self.guarded(name+'-prepare',[sys.executable,'scripts/run_sse_public340_factor_production.py','prepare',*facts])
            self.guarded(name+'-facts',[sys.executable,'scripts/diagnose_sse_stock_memory.py','stock',*facts,
                '--code',code,'--stock-mode','candidate','--prepare-f40-only'])
            self.guarded(name+'-f40',[sys.executable,'scripts/recover_sse_stock_f40.py',
                '--manifest',str(root/'prepared-f40/manifest.json'),'--expected-revision',args.expected_revision,
                '--maximum-positive-edges',str(row['f40_maximum_side_edges']),
                '--control',str(args.control/name/'exclusive'),'--hot',str(args.hot/name/'exclusive'),
                '--output',str(root/'exclusive')])
            self.cache_roots.append(args.hot/name/'exclusive/matches')
            common=self.common(name,[day],checkpoint_root=checkpoint)
        self.guarded(name+'-ready',[sys.executable,'scripts/run_sse_public340_factor_production.py','prepare',*common])
        score=[sys.executable,'scripts/run_sse_public340_factor_production.py','stock',*common,
            '--code',code,'--stock-mode','compare' if row.get('require_paired_comparison') else 'candidate','--save-stock-result']
        if row.get('requires_bbo_side_partitions'):score+=['--stock-bbo-side-partitions']
        self.guarded(name+'-score',score)
        self.result_roots.append(root)

class Batch(StockPreparation):
    def __init__(self,args):
        self.schedule=validate_schedule(json.loads(args.schedule.read_bytes()))
        super().__init__(args,scope_sha256=self.schedule['content_sha256'])

    def state(self,stage,**extra):
        return super().state(stage,schedule_sha256=self.schedule['content_sha256'],**extra)

    def run(self):
        args=self.args
        # 每个超大股票日完整退出 guard 后，才准入下一只。
        for row in sorted(self.schedule['stocks'],key=lambda row:(row['date'],row['code'])):
            if row['batch']==args.batch and (row['tier']=='ultra' or f40_exclusive_required(row)):
                self.stock(row)
        days=self.schedule['a_dates' if args.batch=='A' else 'b_dates']
        if not days:
            self.state('complete',accepted_count=0,next_step='final_acceptance')
            return
        dates_path=args.control/('dates-'+args.batch+'.json')
        durable_json(dates_path,days)
        common=self.common(args.batch,[],formal=True)
        common+=['--date-file',str(dates_path)]
        self.guarded('batch-prepare',[sys.executable,'scripts/run_sse_public340_factor_production.py','prepare',*common])
        for offset in range(0,len(days),4):
            selected=days[offset:offset+4]
            part=args.control/f'dates-{args.batch}-{offset//4:03}.json'
            durable_json(part,selected)
            bounded=list(common)
            bounded[bounded.index('--date-file')+1]=str(part)
            bounded[bounded.index('--attempt')+1]=args.attempt+f'-{offset//4:03}'
            for day in args.skip_date or []:
                if day in selected:bounded+=['--skip-date',day]
            self.guarded(f'batch-run-{offset//4:03}',
                [sys.executable,'scripts/run_sse_public340_factor_production.py','run',*bounded])
        from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES
        root=args.output/args.batch
        identity=self.pub.read_json(root/'factor-bank/run_identity.json')
        store=ReceiptStore(root/'factor-bank',args.hot/args.batch/'batch-readback',identity,
            production.production_manifest(),publisher=self.pub)
        gaps=args.skip_date or []
        for day in days:
            if day in gaps:continue
            if any(store.load(day,source) is None for source in (*SOURCES,'model328')):
                raise ValueError('批次完成后缺少完整日期签收：'+day)
        self.state('complete',accepted_count=len(days)-len(gaps),gaps=gaps,
            next_step='start_batch_B' if args.batch=='A' else 'final_acceptance')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--schedule',type=Path,required=True)
    p.add_argument('--batch',choices=('A','B'),required=True)
    p.add_argument('--expected-revision',required=True)
    p.add_argument('--control',type=Path,required=True)
    p.add_argument('--hot',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--native-build',type=Path,required=True)
    p.add_argument('--reuse-bbo-root',type=Path,required=True)
    p.add_argument('--f40-cache-root',type=Path,action='append')
    p.add_argument('--stock-result-root',type=Path,action='append')
    p.add_argument('--execution-compatibility',type=Path)
    p.add_argument('--skip-date',action='append')
    p.add_argument('--attempt',required=True)
    args=p.parse_args()
    args.control.mkdir(parents=True,exist_ok=True)
    Batch(args).run()


if __name__=='__main__':main()
