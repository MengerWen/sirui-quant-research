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


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run-root',type=Path,required=True);p.add_argument('--hot',type=Path,required=True)
    p.add_argument('--bundle',type=Path,required=True);p.add_argument('--expected-revision',required=True)
    p.add_argument('--receipt',type=Path,required=True);p.add_argument('--formal-link',type=Path,required=True)
    p.add_argument('--hash-workers',type=int,default=4)
    a=p.parse_args();r=a.run_root.resolve(strict=True)
    if a.receipt.resolve().is_relative_to(r) or a.hot.resolve().is_relative_to(r):raise ValueError('sealing telemetry must be outside immutable result')
    if (r/'_SUCCESS').exists():raise ValueError('result already sealed')
    head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if head!=a.expected_revision or subprocess.check_output(['git','status','--porcelain=v1'],cwd=ROOT,text=True).strip():raise ValueError('seal checkout mismatch')
    completion=read_json(r/'output/history_completion.json');inventory=read_json(r/'acceptance/day_inventory.json')
    day=read_json(r/'acceptance/day_acceptance.json');summary=read_json(r/'review/cross_day_verification.json')
    models=read_json(r/'review/model_numeric_reference.json');research=read_json(r/'review/research_collection.json')
    validate_completion(completion,day,summary,models,research,inventory)
    guards=['guard_manifest.json','acceptance/attempts/r02/guard_manifest.json','review-runner/guard_manifest.json',
            'model-reference-runner/guard_manifest.json','research-runner/guard_manifest.json']
    for path in guards:check_guard(read_json(r/path))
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
    result=dict(schema_version=1,business_complete=True,correctness_passed=True,research_complete=True,history_authorized=True,
        dates=completion['dates'],dates_hash=completion['dates_hash'],contract_hash=completion['contract_hash'],
        business_revision=completion['revision'],acceptance_revision=day['audit_revision'],summary_revision=summary['revision'],
        model_reference_revision=models['revision'],research_revision=research['revision'],seal_revision=head,
        days=601,stock_days=day['stocks'],original_factor_columns=72,descriptors_per_direction=106,
        research_report='research/'+manifest['report'],report_bundle_sha256=file_hash(target/'report_bundle.json'),
        single_day_performance_acceptance='2026-09-10-mechanical-cancel-optimization-review.md; r16 23.971386s',
        full_history_per_day_performance_claim=False,scope='historical diagnostic; no new formal factor or trading deployment',
        sync_to_wenjie='not_requested',sealed_marker='_SUCCESS')
    write_json(r/'PRESCREEN_RESULT.json',result)
    write_json(r/'RUN_SEAL.json',dict(status='sealed',revision=completion['revision'],seal_revision=head,
        result_sha256=file_hash(r/'PRESCREEN_RESULT.json'),final_marker='_SUCCESS',created_at=datetime.now(timezone.utc).isoformat()))
    (r/'STATUS').write_text('ACCEPTANCE_COMPLETE\n',encoding='utf-8')
    def progress(stage):
        started=time.monotonic();last=[0.]
        def update(files,total,completed_bytes,total_bytes):
            now=time.monotonic()
            if now-last[0]>=10 or files in (0,total):
                write_json(a.hot/'progress.json',dict(stage=stage,files=files,total_files=total,bytes=completed_bytes,total_bytes=total_bytes,
                    hash_workers=a.hash_workers,hash_seconds=now-started));last[0]=now
        return update
    write_json(a.hot/'progress.json',dict(stage='publish_full_inventory'))
    publication=publish(r,producer='mechanical-cancel-prescreen-history',producer_host=socket.gethostname(),git_revision=completion['revision'],run_id=r.name,
        hash_workers=a.hash_workers,progress=progress('publish_full_inventory'))
    write_json(a.receipt,dict(stage='published_pending_readback',publication=publication))
    write_json(a.hot/'progress.json',dict(stage='verify_full_inventory'))
    verification=verify(r,expected_producer='mechanical-cancel-prescreen-history',expected_host=socket.gethostname(),expected_revision=completion['revision'],expected_run_id=r.name,
        hash_workers=a.hash_workers,progress=progress('verify_full_inventory'))
    link=a.formal_link
    if link.exists() or link.is_symlink():
        if not link.is_symlink() or link.resolve()!=r:raise ValueError('formal link already targets another result')
    else:link.symlink_to(r,target_is_directory=True)
    write_json(a.receipt,dict(stage='complete',publication=publication,verification=verification,formal_link=str(link),seal_revision=head))
    write_json(a.hot/'progress.json',dict(stage='sealed_and_verified',file_count=verification['file_count'],total_bytes=verification['total_bytes']))


if __name__=='__main__':main()
