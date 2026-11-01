"""正式核对深市增量完整批次，不启动取数或因子计算。"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

import _bootstrap
from algobench.durable_control import durable_json
from algobench.formal_factor_bank_acceptance import verify_bank
from algobench.formal_factor_run_schedule import ReceiptStore
from algobench.formal_corrected344_manifest import CURRENT_METHOD_SCOPE, load_corrected344_manifest
from algobench.formal_model328_manifest import content_hash
from algobench.formal_raw_bank_startup import file_identity
from release_model328_order_audits import CleanupPublication
from cleanup_wangly_s3 import Objects
import run_corrected344_factor_production as production


def verify(args):
    launch=json.loads(args.launch.read_text(encoding='utf-8'))
    revision=launch.get('execution_revision') or launch.get('mathematical_revision')
    root=args.source_root.resolve()
    if subprocess.check_output(['git','-C',str(root),'rev-parse','HEAD'],text=True).strip()!=revision:
        raise ValueError('验收源码版本与实际执行版本不一致')
    control,bank,hot=(Path(launch[key]) for key in ('control','output','hot'))
    exit_record=json.loads(Path(launch['exit_path']).read_text())
    units=subprocess.check_output(['systemctl','--user','list-units','--type=scope','--state=running',
        '--no-legend','--no-pager'],text=True)
    absent=launch['guard_scope_prefix'] not in units
    objects=Objects(timeout=20)
    publisher=CleanupPublication('/home/wangly/hdd-store','sirui-wangly/wangly',objects)
    identity=publisher.read_json(bank/'run_identity.json')
    progress,progress_sha=publisher.read_json(bank/'production_progress.json',with_sha256=True)
    preflight=json.loads((control/'input-preflight.json').read_text())
    if (progress!=json.loads((control/'progress.json').read_text()) or progress['status']!='complete'
            or preflight['revision']!=revision or identity['revision']!=revision
            or preflight['content_sha256']!=identity['input_preflight_content_sha256']
            or preflight['content_sha256']!=content_hash({k:v for k,v in preflight.items() if k!='content_sha256'})):
        raise ValueError('批次原生进度、控制进度或预检身份不一致')
    production.verify_preflight_files(preflight)
    scope=json.loads(Path(preflight['production_scope']['path']).read_text())
    if file_identity(Path(preflight['production_scope']['path']))!=preflight['production_scope']:
        raise ValueError('批次生产范围改变')
    dates=scope['dates']
    if (progress['accepted_dates']!=dates or progress['full_reconciliation']['dates']!=len(dates)
            or identity['canonical_dates']!=dates):
        raise ValueError('批次日期未完整签收或未完成整批对账')
    input_ref=preflight['incremental_inputs_complete']
    inputs,input_sha=publisher.read_json(input_ref['path'],with_sha256=True)
    parent_ref=preflight['incremental_parent_acceptance']
    parent_raw=Path(parent_ref['path']).read_bytes();parent=json.loads(parent_raw)
    if (hashlib.sha256(parent_raw).hexdigest()!=parent_ref['file_sha256'] or input_sha!=input_ref['sha256']
            or inputs['identity']['parent_acceptance']['file_sha256']!=parent_ref['file_sha256']
            or hashlib.sha256(Path(preflight['fixed_inputs']['runtime']['path']).read_bytes()).hexdigest()!=parent['runtime_sha256']):
        raise ValueError('批次冻结参数、输入或父结果身份改变')
    from algobench.formal_factor_production_scope import validate_scope
    frozen=json.loads(Path(preflight['fixed_inputs']['runtime']['path']).read_text())
    validate_scope(scope,runtime_sha256=parent['runtime_sha256'],
        calibration_dates=frozen['kernel_calibration']['dates'],exchange='XSHE')
    if scope['inputs_complete_sha256']!=input_sha:
        raise ValueError('生产范围未绑定实际输入完成凭证')
    parent_progress,parent_sha=publisher.read_json(Path(parent['progress']['output_root'])/'production_progress.json',with_sha256=True)
    if parent_progress!=parent['progress'] or parent_sha!=parent['native_progress_sha256']:
        raise ValueError('原父批次结果进度改变')
    phase=preflight['incremental_phase']
    requested=preflight['incremental_requested_dates']
    if not set(requested)<=set(inputs['dates']):raise ValueError('请求范围超出已验收输入')
    expected=requested[:1] if phase=='qualification' else requested[1:]
    if phase not in ('qualification','bulk') or dates!=expected:
        raise ValueError('增量资格和批量日期分区不一致')
    coverage={row['date']:row for row in inputs['coverage'] if row['date'] in dates}
    guard,guard_sha=publisher.read_json(args.guard_manifest,with_sha256=True)
    command=launch['command'];business=command[command.index('--')+1:]
    if guard['argv']!=business:
        raise ValueError('guard不属于本次实际启动命令')
    store=ReceiptStore(bank,hot,identity,load_corrected344_manifest(CURRENT_METHOD_SCOPE),publisher=publisher)
    def inventory(day):
        path=bank/'production_days'/day/'inventory.json'
        record,digest=publisher.read_json(path,with_sha256=True)
        own=production.measure_registered_files(objects,bank,{path},set(),{},identities=True)[0]
        expected=dict(record_path=str(path),record_sha256=digest,record_identity=own,
            objects=len(record['artifacts'])+1,bytes=sum(row['bytes'] for row in record['artifacts'])+own['bytes'])
        production.reconcile_signed_inventory(objects,store,day,expected,record['registered_attempts'])
        return expected
    result=verify_bank(store,dates,coverage,exchange='XSHE',guard=guard,controller_exit=exit_record,
        scope_absent=absent,verify_inventory=inventory,execution_revision=revision)
    result.update(schema_version='corrected344-incremental-bank-acceptance-v1',phase=phase,
        parent_acceptance_sha256=parent_ref['file_sha256'],inputs_complete_sha256=input_sha,
        runtime_sha256=parent['runtime_sha256'],parameter_estimation_calls=0,parent_progress_unchanged=True,
        native_progress_sha256=progress_sha,retained_bytes=progress['retained_bytes'],progress=progress,
        inputs_complete=input_ref,input_retained_bytes=preflight['incremental_input_retained_bytes'],
        requested_dates_sha256=content_hash(requested),
        production_scope=preflight['production_scope'],
        execution_compatibility_sha256=preflight['incremental_execution_compatibility']['file_sha256'],
        guard=dict(path=str(args.guard_manifest),sha256=guard_sha))
    result['content_sha256']=content_hash({k:v for k,v in result.items() if k!='content_sha256'})
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('source-root','launch','guard-manifest','output'):
        parser.add_argument('--'+name,type=Path,required=True)
    args=parser.parse_args(argv)
    if args.output.exists():raise ValueError('验收凭证必须使用新路径')
    result=verify(args)
    durable_json(args.output,result)
    print(json.dumps(dict(status='accepted',phase=result['phase'],dates=len(result['canonical_dates']),columns=result['columns'])))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
