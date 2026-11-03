"""完整回读沪市新增期描述符，封存逐日引用和实际尾部名单。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import _bootstrap
from algobench.durable_control import durable_json
from algobench.artifact_io import publish_file
import run_sse_public340_factor_production as production
from inspect_sse_factor_admission import checked_descriptor,day_identity
from assess_sse_factor_tail import is_tail

SCHEMA='sse-factor-admission-inventory-v1'


def validate_inventory(value,preflight):
    days=preflight['dates']
    if (value.get('schema_version')!=SCHEMA or value.get('dates')!=days
            or value.get('stock_days')!=sum(map(len,preflight['members'].values()))
            or value.get('runtime_sha256')!=preflight['runtime_sha256']
            or value.get('scope_sha256')!=preflight['manifest']['scope_sha256']
            or value.get('phase_catalog_sha256')!=preflight['phase_catalog_sha256']
            or value.get('incremental_inputs')!=preflight.get('incremental_inputs')
            or value.get('trade_side_recovery')!=preflight.get('trade_side_recovery')
            or value.get('execution_revision')!=preflight['revision']
            or value.get('content_sha256')!=production.content_hash({k:v for k,v in value.items() if k!='content_sha256'})
            or sorted(value.get('day_references',{}))!=days
            or value.get('factor_production_accepted') is not False):
        raise ValueError('全期候选准入清单与冻结输入不一致')
    if type(value.get('threshold')) is not int or value['threshold']<=0:
        raise ValueError('候选准入缺少已验收的尾部阈值')
    for day,ref in value['day_references'].items():
        if Path(ref['path']).name!=day+'.json.gz' or len(ref['sha256'])!=64:
            raise ValueError('候选描述符日期引用不一致')
    return value


def read_day(preflight,day):
    inventory=preflight.get('admission_inventory')
    if inventory is None:return None
    ref=inventory['day_references'][day]
    value,digest=production.publication().read_json(Path(ref['path']),with_sha256=True)
    if digest!=ref['sha256']:raise ValueError('股票日候选描述符原字节改变')
    expected=day_identity(SimpleNamespace(expected_revision=preflight['revision']),preflight,day)
    checked_descriptor(value,expected,preflight['members'][day])
    return value


def validate_stock(item,phase,row):
    keys_match=row['code']==item.code and row['input_rows']==item.input_rows
    observed=production.stock_input_identity(item,phase) if keys_match and item.input_rows else None
    if keys_match and (not item.input_rows or observed==row['input_sha256']):return
    details=dict(expected_rows=row['input_rows'],observed_rows=item.input_rows,
        expected_sha256=row.get('input_sha256'),observed_sha256=observed)
    if keys_match and item.input_rows:
        from dataclasses import replace
        import pandas as pd
        frames={name:getattr(item,name,None) for name in production.FIELDS}
        if all(isinstance(frame,pd.DataFrame) and 'seq' in frame for frame in frames.values()):
            ordered={name:frame.sort_values('seq',kind='stable').reset_index(drop=True)
                for name,frame in frames.items()}
            normalized=production.stock_input_identity(replace(item,**ordered),phase)
            details['sequence_ordered_sha256']=normalized
            if normalized==row['input_sha256']:
                # 只有全部原始字段、类型、空值和重复行精确复现旧SHA，才恢复其行序。
                for frame in frames.values():frame.sort_values('seq',kind='stable',inplace=True,ignore_index=True)
                if production.stock_input_identity(item,phase)!=normalized:
                    raise ValueError('恢复原生序号行序后的完整输入SHA不一致')
                print(json.dumps(dict(event='sse_input_sequence_restored',date=item.date,code=item.code,**details)),flush=True)
                return
            details['frames']={name:dict(rows=len(frame),dtypes={c:str(t) for c,t in frame.dtypes.items()})
                for name,frame in frames.items()}
    raise ValueError('实际股票输入与完整候选描述符不一致：'+item.date+'/'+item.code+'; '+json.dumps(details))


def build(args):
    production.revision(args.expected_revision)
    preflight=json.loads(args.preflight.read_bytes())
    if (preflight['revision']!=args.expected_revision
            or preflight['content_sha256']!=production.content_hash({k:v for k,v in preflight.items() if k!='content_sha256'})):
        raise ValueError('候选清单需绑定当前完整预检')
    requested_dates=list(preflight['dates'])
    subset=getattr(args,'date_file',None)
    if subset is not None:
        selected=list(production.dates(json.loads(subset.read_bytes()),formal=True))
        if not set(selected)<=set(requested_dates):raise ValueError('分批准入日期越出规范日历')
        preflight={**preflight,'dates':selected,
            'members':{day:preflight['members'][day] for day in selected}}
    pub=production.publication()
    parent,digest=pub.read_json(args.parent_tail_inventory,with_sha256=True)
    if digest!=args.expected_parent_sha256:raise ValueError('尾部阈值的已验收保留源改变')
    threshold=parent['threshold']
    if type(threshold) is not int or threshold<=0:raise ValueError('尾部阈值无效')
    references={};tails=[];cost=[];maxima=[];new_stocks={}
    for day in preflight['dates']:
        path=args.bank_output/'admission'/(day+'.json.gz')
        value,digest=pub.read_json(path,with_sha256=True)
        expected=day_identity(args,preflight,day)
        checked_descriptor(value,expected,preflight['members'][day])
        if pub.readback_sha256(Path(value['clock']['path']))!=value['clock']['sha256']:
            raise ValueError('候选描述符的时钟保留源改变')
        references[day]=dict(path=str(path),sha256=digest)
        for row in value['stocks']:
            if is_tail(row,threshold):
                tails.append(dict(row,date=day,requires_bbo_side_partitions=True,
                    f40_exclusive=40*row['f40_maximum_side_edges']+4*1024**3>60*1024**3))
            elif row['status']=='described' and row['code'] in preflight.get('additional_stock_metadata',{}):
                board='STAR' if row['code'].startswith('688') else 'Main'
                candidate=dict(row,date=day,require_paired_comparison=True,requires_bbo_side_partitions=True)
                if board not in new_stocks or (day,row['candidate_edges'],row['code'])<(
                        new_stocks[board]['date'],new_stocks[board]['candidate_edges'],new_stocks[board]['code']):
                    new_stocks[board]=candidate
        maximum=max(value['stocks'],key=lambda row:row['candidate_edges'])
        maxima.append(dict(date=day,code=maximum['code'],candidate_edges=maximum['candidate_edges'],
            total_candidate_edges=sum(row['candidate_edges'] for row in value['stocks'])))
        cost.append(dict(date=day,worker_cpu_seconds=value['worker_cpu_seconds'],
            worker_wall_seconds=value['worker_wall_seconds']))
    value=dict(schema_version=SCHEMA,dates=preflight['dates'],
        stock_days=sum(map(len,preflight['members'].values())),execution_revision=args.expected_revision,
        runtime_sha256=preflight['runtime_sha256'],scope_sha256=preflight['manifest']['scope_sha256'],
        phase_catalog_sha256=preflight['phase_catalog_sha256'],incremental_inputs=preflight.get('incremental_inputs'),
        day_references=references,threshold=threshold,tails=tails,day_maxima=maxima,descriptor_cost=cost,
        paired_new_stocks=new_stocks,
        qualification_dates=sorted({preflight['dates'][0],
            max(maxima,key=lambda row:row['total_candidate_edges'])['date'],
            *(row['date'] for row in new_stocks.values())}),
        threshold_source=dict(path=str(args.parent_tail_inventory),sha256=args.expected_parent_sha256),
        factor_production_accepted=False,parameters_reestimated=False)
    if preflight.get('trade_side_recovery'):value['trade_side_recovery']=preflight['trade_side_recovery']
    if subset is not None:value['requested_dates']=requested_dates
    value['content_sha256']=production.content_hash(value)
    validate_inventory(value,preflight)
    if args.output.exists():raise ValueError('候选清单须使用独立新路径')
    durable_json(args.output,value)
    publish_file(args.output,args.publish,object_publication=pub,prepare_parent=False)
    print(json.dumps(dict(event='sse_admission_inventory',dates=len(value['dates']),
        stock_days=value['stock_days'],tails=len(tails))),flush=True)
    return value


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--expected-revision',required=True)
    for name in ('preflight','bank-output','parent-tail-inventory','output','publish'):
        p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--expected-parent-sha256',required=True)
    p.add_argument('--date-file',type=Path,help='仅封存本批日期的完整描述符，保留规范日历身份')
    p.add_argument('--control',type=Path)
    p.add_argument('--hot',type=Path)
    build(p.parse_args())


if __name__=='__main__':main()
