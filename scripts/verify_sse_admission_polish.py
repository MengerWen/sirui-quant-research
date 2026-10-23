"""核对真实沪市准入材料，并接回已封存且通过验证的报价缓存。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import run_sse_adapter_closure as c
from algobench.audits.server_inputs import cfg,sha
from algobench.formal_reference import load_formal_universe
from algobench.formal_quote_tick_cache import load_cached_quote_tick_validations

a,common=c.a,c.common
ROOT=Path('/home/wenjie/hdd-store/outputs/sirui/sse-residual-polish-20261024')


def checked_phase_projection(frame, expected):
    selected=frame.loc[a.pd.to_numeric(frame.mdtime).ge(93000000) &
        a.pd.to_numeric(frame.mdtime).lt(93500000), ['code','mdtime','tradingphasecode']].copy()
    selected['code']=selected.code.astype('string').str.slice(0,6)
    for name in ('mdtime','tradingphasecode'):
        selected[name]=a.pd.to_numeric(selected[name],errors='raise').astype('int64')
    selected=selected.sort_values(['code','mdtime','tradingphasecode'],kind='stable').reset_index(drop=True)
    if a.frame_digest(selected)!=expected:
        raise ValueError('certified phase projection differs from accepted phase rows')
    return selected


def current_phase_and_clock(preparation,codes):
    from certify_sse_native_replay_r3 import read_projection
    from certify_sse_native_replay_r2 import remove_day
    projection_root=Path('/home/wenjie/hdd-store/outputs/sirui/sse-native-certification-r3-20261022')
    frame,errors=read_projection(projection_root,'q1',a.DAY)
    if errors:raise ValueError('certified Q1 source verification failed: '+str(errors))
    phases=checked_phase_projection(frame,preparation['phase_comparison']['r3_hash'])
    statuses=a.phase_statuses(phases,codes)
    phase=dict(status='passed',stocks=len(statuses),present=sum(s.present for s in statuses.values()),
        excluded=sum(s.excluded for s in statuses.values()),missing=sum(not s.present for s in statuses.values()),
        rows=len(phases),content_sha256=a.frame_digest(phases),
        source_catalog=str(projection_root/'q1/catalog.json'),source_catalog_sha256=sha(projection_root/'q1/catalog.json'))
    a.HOT=Path('/tmp/wenjie-sse-admission-polish-20261024')
    tables,paths,identity=a.read_sse_tables()
    try:
        if identity!=preparation['source']:raise ValueError('SSE source identity differs from accepted source')
        indices,timing=a.channel_indices(tables,input_sha256=a.digest(identity['shards']))
        checks=[]
        for item in preparation['indices']:
            manifest=Path(item['path']).with_suffix('.npz.json')
            retained=json.loads(manifest.read_text())
            if retained['payload_sha256']!=item['sha256']:raise ValueError('retained clock payload identity differs')
            expected={k:v for k,v in retained.items() if k!='payload_sha256'}
            index=indices[expected['channel_no']]
            if index.identity!=expected:raise ValueError('rebuilt equity clock differs from accepted identity')
            checks.append(dict(channel=index.channel_no,content_sha256=index.identity['content_sha256'],
                retained_manifest=str(manifest),manifest_sha256=sha(manifest),identical=True))
        clock=dict(status='passed',indices=checks,timing=timing,source=identity,
            method='从认证逐笔源在内存重建，与保留的数组、内容、代码和输入身份逐项相等')
    finally:
        remove_day(a.HOT/a.DAY,paths,ROOT/'admission-input-cleanup')
        if not any(a.HOT.iterdir()):a.HOT.rmdir()
    return phase,clock


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publish-verified-quote',action='store_true')
    args=parser.parse_args()
    if os.environ.get('USER')!='wenjie':parser.error('wenjie only')
    day='2026-06-30';configuration=cfg()
    universe=load_formal_universe(configuration,[day],exchanges=('XSHG',))
    seal_path=a.REPO/'reports/2026-10/2026-10-10-sse-formal-reference-evidence/ACCEPTANCE.json'
    seal=json.loads(seal_path.read_text())
    quote_root=Path(seal['quote_root'])
    source=quote_root/'XSHG'/day/'quote-reference.json'
    target=Path(configuration.output_root)/'XSHG'/day/'quote-reference.json'
    result=dict(revision=a.revision(),date=day,universe=dict(stocks=len(universe),identity=universe.attrs),
        quote=dict(source=str(source),target=str(target),target_present_before=target.exists()),new_doris_queries=0)
    try:
        a.checked_path(source,seal['quote_manifest_hashes'][day])
        approved=load_cached_quote_tick_validations(universe,[day],root=quote_root,window_token='win_0930_0935')[day]
        result['quote'].update(status='passed',validation=approved,source_sha256=sha(source),seal_sha256=sha(seal_path))
        if args.publish_verified_quote:
            raw=source.read_bytes()
            if target.exists() and target.read_bytes()!=raw:
                raise ValueError('canonical quote target exists with different bytes')
            target.parent.mkdir(parents=True,exist_ok=True)
            if not target.exists():
                with target.open('xb') as stream:stream.write(raw)
            if sha(target)!=sha(source):raise ValueError('published quote readback differs')
            actual=load_cached_quote_tick_validations(universe,[day],root=configuration.output_root,window_token='win_0930_0935')[day]
            result['quote'].update(published=True,target_sha256=sha(target),formal_loader_status=actual['status'])
    except (FileNotFoundError,ValueError) as error:
        result['quote'].update(status='blocked',error=str(error))
    preparation=json.loads((a.ROOT/'prepare.json').read_text())
    result['phase'],result['clock']=current_phase_and_clock(preparation,sorted(universe.code.astype(str)))
    parameters=json.loads(Path(common.PARAMETERS).read_text())
    inventory=json.loads((a.ROOT/'smoke-inventory.json').read_text())
    a.checked_path(common.PARAMETERS,inventory['parameters']['sha256'])
    from algobench.formal_structural_binding import resolve_stock_metadata,SSEStructuralCalibrationRequired
    binding={'bundle':parameters['structural_calibration']}
    rejected=[]
    for code in sorted(universe.code.astype(str)):
        try:resolve_stock_metadata(binding,code,date=day)
        except SSEStructuralCalibrationRequired as error:rejected.append(dict(code=code,error=str(error)))
    result['parameters']=dict(path=str(common.PARAMETERS),sha256=sha(common.PARAMETERS),
        declared_policy=inventory['parameters']['policy'],top_level_keys=sorted(parameters),
        production_admitted=not rejected,stocks_checked=len(universe),stocks_rejected=len(rejected),rejection_examples=rejected[:3],
        calibrated_exchanges={k:v.get('calibrated_exchanges',[]) for k,v in binding['bundle']['parameter_groups'].items()},
        reason='用当前实际绑定参数逐股调用正式 XSHG 元数据准入；不会沿冒烟入口使用深市回退')
    # 复用已签收真实沪市向量的运行收据；本次只补来源准入，不重跑同条件冒烟。
    smoke=a.read_receipt(a.ROOT/'smoke.json.gz')
    result['reused_smoke']=dict(path=str(a.ROOT/'smoke.json.gz'),sha256=sha(a.ROOT/'smoke.json.gz'),
        revision=smoke['revision'],status_counts=smoke['status_counts'],timing=smoke['timing'],
        baseline_inventory=inventory['baseline_inventory'])
    result['production_admitted']=(result['quote']['status']=='passed' and result['phase']['missing']==0 and not rejected)
    a.write(ROOT/'real-sse-admission.json',result)
    print(json.dumps(dict(quote={k:v for k,v in result['quote'].items() if k!='validation'},
        phase=result['phase'],parameter_rejections=len(rejected),production_admitted=result['production_admitted'])),flush=True)


if __name__=='__main__':main()
