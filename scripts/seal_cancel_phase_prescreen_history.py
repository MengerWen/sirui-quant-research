#!/usr/bin/env python3
"""封存已完成日验收、跨日复核、模型参考和研究报告的全历史预检。"""
from __future__ import annotations
import argparse
from datetime import datetime,timezone
from pathlib import Path
import shutil
import socket
import subprocess
import time
from run_cancel_phase_prescreen import ROOT,read_json,write_json,file_hash
from verify_cancel_phase_prescreen import check_guard
from result_transfer_contract import publish,verify


def validate_completion(completion,day,summary,models,research,inventory):
    if completion.get('status')!='complete' or completion.get('history_authorized') is not True:raise ValueError('history completion or authorization missing')
    dates=completion['dates']
    if len(dates)!=601 or len(set(dates))!=601 or dates!=sorted(dates):raise ValueError('history dates incomplete')
    if [v['date'] for v in inventory]!=dates:raise ValueError('day artifact coverage differs')
    if not all(p.get('passed') is True for p in (day,summary,models,research)):raise ValueError('required review incomplete')
    if day['days']!=601 or research['days']!=601 or models['transforms_verified']!=5088 or models['reference_models']!=480:raise ValueError('review scope incomplete')
    for proof in (day,summary,models):
        if proof['contract_hash']!=completion['contract_hash']:raise ValueError('review contract differs')


def hash_progress(args,stage):
    started=time.monotonic();last=[0.]
    def update(files,total,completed_bytes,total_bytes):
        now=time.monotonic()
        if now-last[0]>=10 or files in (0,total):
            write_json(args.hot/'progress.json',dict(stage=stage,files=files,total_files=total,bytes=completed_bytes,total_bytes=total_bytes,
                hash_workers=args.hash_workers,hash_seconds=now-started));last[0]=now
    return update


def finish_delivery(args,head,publication,business_revision):
    r=args.run_root.resolve(strict=True)
    write_json(args.hot/'progress.json',dict(stage='verify_full_inventory'))
    verification=verify(r,expected_producer='mechanical-cancel-prescreen-history',expected_host=socket.gethostname(),expected_revision=business_revision,expected_run_id=r.name,
        hash_workers=args.hash_workers,progress=hash_progress(args,'verify_full_inventory'))
    if publication['manifest_sha256']!=verification['manifest_sha256']:raise ValueError('publication and readback identities differ')
    link=args.formal_link
    if link.exists() or link.is_symlink():
        if not link.is_symlink() or link.resolve()!=r:raise ValueError('formal link already targets another result')
    else:link.symlink_to(r,target_is_directory=True)
    write_json(args.receipt,dict(stage='complete',publication=publication,verification=verification,formal_link=str(link),verification_revision=head))
    write_json(args.hot/'progress.json',dict(stage='sealed_and_verified',file_count=verification['file_count'],total_bytes=verification['total_bytes']))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-root',type=Path,required=True);p.add_argument('--hot',type=Path,required=True)
    p.add_argument('--bundle',type=Path,required=True);p.add_argument('--expected-revision',required=True)
    p.add_argument('--receipt',type=Path,required=True);p.add_argument('--formal-link',type=Path,required=True)
    p.add_argument('--hash-workers',type=int,default=4)
    p.add_argument('--verify-only',action='store_true');p.add_argument('--publication-receipt',type=Path)
    a=p.parse_args();r=a.run_root.resolve(strict=True)
    if a.receipt.resolve().is_relative_to(r) or a.hot.resolve().is_relative_to(r):raise ValueError('sealing telemetry must be outside immutable result')
    head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if head!=a.expected_revision or subprocess.check_output(['git','status','--porcelain=v1'],cwd=ROOT,text=True).strip():raise ValueError('seal checkout mismatch')
    if a.verify_only:
        if a.publication_receipt is None:raise ValueError('publication receipt required for readback')
        result=read_json(r/'PRESCREEN_RESULT.json')
        if not all(result.get(k) is True for k in ('business_complete','correctness_passed','performance_passed','review_ready','research_complete','history_authorized')):raise ValueError('published acceptance incomplete')
        finish_delivery(a,head,read_json(a.publication_receipt)['publication'],result['business_revision'])
        return
    if (r/'_SUCCESS').exists():raise ValueError('result already sealed')
    completion=read_json(r/'output/history_completion.json');inventory=read_json(r/'acceptance/day_inventory.json')
    day=read_json(r/'acceptance/day_acceptance.json');summary=read_json(r/'review/cross_day_verification.json')
    models=read_json(r/'review/model_numeric_reference.json');research=read_json(r/'review/research_collection.json')
    validate_completion(completion,day,summary,models,research,inventory)
    guards=['guard_manifest.json','acceptance/attempts/r02/guard_manifest.json','review-runner/guard_manifest.json',
            'model-reference-runner/guard_manifest.json','research-runner/guard_manifest.json']
    for path in guards:check_guard(read_json(r/path))
    benchmark=r.parent/'day-20260630-2c7fb65a-r16-20260910T010554Z'
    performance=read_json(benchmark/'PRESCREEN_RESULT.json')
    marker=read_json(benchmark/'_SUCCESS');transfer=read_json(benchmark/'TRANSFER_MANIFEST.json')
    benchmark_hash=file_hash(benchmark/'PRESCREEN_RESULT.json')
    if marker['manifest_sha256']!=file_hash(benchmark/'TRANSFER_MANIFEST.json') or not any(v['path']=='PRESCREEN_RESULT.json' and v['sha256']==benchmark_hash for v in transfer['files']):raise ValueError('single-day performance seal mismatch')
    if not all(performance.get(k) is True for k in ('business_complete','correctness_passed','performance_passed','review_ready')) or performance['contract_hash']!=completion['contract_hash'] or performance['full_day_wall_seconds']>30:raise ValueError('single-day performance acceptance missing')
    for row in inventory:
        proof=read_json(r/'acceptance/days'/f"{row['date']}.json")
        artifact=(r/row['artifact_root']).resolve(strict=True)
        if not artifact.is_relative_to(r) or proof['passed'] is not True or proof['artifact_root']!=row['artifact_root']:raise ValueError('day artifact not self-contained and accepted')
    bundle=a.bundle.resolve(strict=True);manifest=read_json(bundle/'report_bundle.json')
    if manifest['research_questions_completed']!=list(range(1,9)):raise ValueError('research report incomplete')
    target=r/'research';target.mkdir(exist_ok=True)
    for name,digest in manifest['files'].items():
        source=(bundle/name).resolve(strict=True)
        if not source.is_relative_to(bundle) or file_hash(source)!=digest:raise ValueError('report bundle hash mismatch')
        destination=target/name;destination.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source,destination)
        if file_hash(destination)!=digest:raise ValueError('report copy mismatch')
    shutil.copyfile(bundle/'report_bundle.json',target/'report_bundle.json')
    (r/'output/prescreen_decisions.md').write_text('# 机械撤单全历史预检结论\n\n完整结论、图表及逐项判断见[研究报告](../research/'+manifest['report']+')。\n',encoding='utf-8')
    projection=Path(models['projection_root']);owned=Path((r/'model-reference-runner/hot_root.txt').read_text().strip())
    if projection.resolve()!=owned.resolve()/'model-projections' or owned.parent!=Path('/tmp') or not owned.name.startswith('sirui-mechanical-model-reference-'):raise ValueError('reference projection ownership unclear')
    if projection.is_symlink():raise ValueError('reference projection is a link')
    if projection.exists():shutil.rmtree(projection)
    write_json(r/'acceptance/final_cleanup.json',dict(reference_projection_removed=not projection.exists(),projection_root=str(projection),
        daily_scratch_checked_by='acceptance/days',completed_guards=guards))
    result=dict(schema_version=1,business_complete=True,correctness_passed=True,performance_passed=True,review_ready=True,
        performance_scope='approved_single_complete_day_benchmark',failure_reasons=[],research_complete=True,history_authorized=True,
        dates=completion['dates'],dates_hash=completion['dates_hash'],contract_hash=completion['contract_hash'],
        business_revision=completion['revision'],acceptance_revision=day['audit_revision'],summary_revision=summary['revision'],
        model_reference_revision=models['revision'],research_revision=research['revision'],seal_revision=head,
        days=601,stock_days=day['stocks'],original_factor_columns=72,descriptors_per_direction=106,
        research_report='research/'+manifest['report'],report_bundle_sha256=file_hash(target/'report_bundle.json'),
        single_day_performance_acceptance=dict(run_root=str(benchmark),result_sha256=benchmark_hash,full_day_wall_seconds=performance['full_day_wall_seconds']),
        full_history_per_day_performance_claim=False,scope='historical diagnostic; no new formal factor or trading deployment',
        sync_to_wenjie='not_requested',sealed_marker='_SUCCESS')
    write_json(r/'PRESCREEN_RESULT.json',result)
    proof_paths=['acceptance/day_acceptance.json','review/cross_day_verification.json','review/model_numeric_reference.json','review/research_collection.json','acceptance/final_cleanup.json']
    write_json(r/'correctness.json',dict(passed=True,days=601,stock_days=day['stocks'],reference_comparisons=day['reference_comparisons'],
        model_transforms=5088,reference_models=480,proofs={v:file_hash(r/v) for v in proof_paths}))
    write_json(r/'timing.json',dict(single_day_benchmark_seconds=performance['full_day_wall_seconds'],
        history_recovery_guard_seconds=read_json(r/'guard_manifest.json')['resource_usage']['wall_seconds'],
        day_audit_seconds=day['seconds'],summary_review_seconds=summary['seconds'],model_reference_seconds=models['seconds'],
        research_collection_seconds=research['seconds'],sealing_timing='external finalization guard manifest'))
    evidence=r/'evidence';evidence.mkdir(exist_ok=True)
    shutil.copyfile(benchmark/'PRESCREEN_RESULT.json',evidence/'single_day_result.json')
    write_json(r/'RUN_SEAL.json',dict(status='sealed',revision=completion['revision'],seal_revision=head,
        result_sha256=file_hash(r/'PRESCREEN_RESULT.json'),final_marker='_SUCCESS',created_at=datetime.now(timezone.utc).isoformat()))
    files=['PRESCREEN_RESULT.json','correctness.json','timing.json','RUN_SEAL.json',*guards,*proof_paths,'research/report_bundle.json','evidence/single_day_result.json']
    (evidence/'SHA256SUMS').write_text(''.join(file_hash(r/name)+'  '+name+'\n' for name in files),encoding='utf-8')
    (r/'STATUS').write_text('ACCEPTANCE_COMPLETE\n',encoding='utf-8')
    write_json(a.hot/'progress.json',dict(stage='publish_full_inventory'))
    publication=publish(r,producer='mechanical-cancel-prescreen-history',producer_host=socket.gethostname(),git_revision=completion['revision'],run_id=r.name,
        hash_workers=a.hash_workers,progress=hash_progress(a,'publish_full_inventory'))
    write_json(a.receipt,dict(stage='published_pending_readback',publication=publication))
    finish_delivery(a,head,publication,completion['revision'])


if __name__=='__main__':main()
