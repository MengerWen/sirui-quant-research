"""复用已完成整日及月度审计，只接续尚未签发的批次验收。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import traceback
from unittest.mock import patch

sys.path.insert(0,str(Path.cwd()/'scripts'))
import _bootstrap
sys.path.insert(0,str(Path(__file__).resolve().parent))
import run_sse_public340_factor_production as production
import run_sse_factor_batch as batch
from continue_sse_factor_task import read_guard_manifest,request_namespace,guard_without_trading_pause
from run_sse_incremental_factor_campaign import Campaign
from run_sse_channel_production import published_source
sys.path.insert(0,str(Path(__file__).resolve().parent))
from verify_sse_factor_bank import checked_bank_command


def monthly_reuse(pointer,pub,bank,revision,days):
    location=Path(pointer.read_text().strip())
    guard,digest=read_guard_manifest(location,pub,with_sha256=True)
    argv=guard['argv']
    if (len(argv)<2 or Path(argv[1]).name!='reconcile_sse_factor_audits.py'
            or guard.get('exit_code')!=0 or guard.get('sentinel_exit_code')!=0
            or guard.get('guard_error') is not None or guard.get('killed_by_guard')):
        raise ValueError('月度审计没有正常完成')
    for flag,value in (('--bank',str(bank)),('--expected-revision',revision)):
        if argv.count(flag)!=1 or argv[argv.index(flag)+1]!=value:
            raise ValueError('月度审计的银行或科学版本改变')
    if argv.count('--date-file')!=1:
        raise ValueError('月度审计缺少明确日期范围')
    dates=Path(argv[argv.index('--date-file')+1])
    if json.loads(dates.read_bytes())!=days:
        raise ValueError('月度审计日期范围改变')
    return dict(passed=True,guard_path=str(location),guard_sha256=digest,
        dates_sha256=hashlib.sha256(dates.read_bytes()).hexdigest(),dates=days)


def run(args):
    production.revision(args.expected_revision)
    helper=Path(__file__).resolve().parent
    if Path(checked_bank_command.__code__.co_filename).resolve()!=helper/'verify_sse_factor_bank.py':
        raise ValueError('验收接续须加载同版已发布验证模块')
    for name in ('resume_sse_factor_bank_acceptance.py','verify_sse_factor_bank.py',
            'continue_sse_factor_task.py','run_sse_channel_production.py'):
        published_source(args.helper_revision,name,helper/name)
    source=args.source_control.resolve(strict=True)
    expected=Path('/home/wenjie/.local/state/sirui/sse-latest-20261103-01a19eb6/takeover-01a19ff8')
    if (source.parent!=expected or args.control.parent.resolve(strict=True)!=source.parent
            or args.control.exists() or args.production_guard.parent.resolve()!=source/'guards'
            or args.monthly_guard.parent.resolve()!=source/'guards'):
        raise ValueError('验收接续必须使用同任务的新控制目录和原guard')
    failed=json.loads((source/'progress.json').read_bytes())
    if failed['stage']!='failed' or 'final-acceptance' not in failed.get('first_cause',''):
        raise ValueError('来源不在未完成的最终验收阶段')
    pub=production.publication()
    day_guard=read_guard_manifest(Path(args.production_guard.read_text().strip()),pub)
    preflight_raw=(source/'A/preflight.json').read_bytes();preflight=json.loads(preflight_raw)
    bank=Path(day_guard['argv'][day_guard['argv'].index('--output')+1])/'factor-bank'
    checked_bank_command(day_guard,bank,preflight)
    retained=[Path(day_guard['argv'][i+1]) for i,v in enumerate(day_guard['argv'][:-1]) if v=='--stock-result-root']
    request=json.loads((source.parent/'r13/operator-request.json').read_bytes())
    namespace=request_namespace(request,args.control,retained);namespace.attempt=args.control.name+'-acceptance'
    campaign=Campaign(namespace);days=campaign.target_dates()
    if (len(days)!=80 or days[-1]!='2026-10-30' or campaign.args.expected_revision!=args.expected_revision
            or bank!=campaign.args.output/'A/factor-bank'):
        raise ValueError('最终验收范围或科学版本改变')
    reuse=monthly_reuse(args.monthly_guard,pub,bank,args.expected_revision,days)
    (args.control/'A').mkdir(exist_ok=True);(args.control/'A/preflight.json').write_bytes(preflight_raw)
    production.durable_json(args.control/'source-reuse.json',dict(source_control=str(source),
        production_guard=str(args.production_guard),monthly=reuse,operation_revision=args.helper_revision))
    guarded=campaign.guarded
    def routed(label,command):
        if label=='monthly-reconciliation':
            production.durable_json(args.control/'monthly-reconciliation-reused.json',reuse)
            return None
        if len(command)>1 and Path(command[1]).name=='verify_sse_factor_bank.py':
            command=[command[0],str(helper/'verify_sse_factor_bank.py'),*command[2:],'--helper-revision',args.helper_revision]
        return guarded(label,command)
    campaign.guarded=routed
    run_command=subprocess.run
    def continuous(argv,*positional,**keywords):
        return run_command(guard_without_trading_pause(argv,args.control),*positional,**keywords)
    try:
        with patch.object(batch.subprocess,'run',continuous):
            campaign.finish(dict(manifest=str(args.production_guard)))
    except BaseException:
        campaign.state('failed',first_cause=traceback.format_exc(),next_step='preserve_results_then_diagnose_acceptance')
        raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('source-control','control','production-guard','monthly-guard'):
        parser.add_argument('--'+name,type=Path,required=True)
    for name in ('expected-revision','helper-revision'):
        parser.add_argument('--'+name,required=True)
    run(parser.parse_args())


if __name__=='__main__':main()
