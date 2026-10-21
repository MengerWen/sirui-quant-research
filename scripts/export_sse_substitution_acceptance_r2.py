"""导出有界验收证据；完整股票日向量保留在 wenjie 的规范分片中。"""
from __future__ import annotations

import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
import shutil
import tarfile

import numpy as np
import pandas as pd

import run_sse_visible_substitution_acceptance as run
from algobench.audits.server_inputs import ROOT, sha, write
from summarize_sse_substitution_acceptance_r2 import exact_equal


def export(root,receipt_path,output):
    receipt=run.read_acceptance_receipt(receipt_path)
    records=[r for r in receipt['records'] if r['status']=='completed']
    summary=json.loads((root/'summary/summary.json').read_text())
    if not summary.get('specification_correctness',summary['full_market_acceptance']) or not summary['dynamic_integrity']:
        raise ValueError('全市场正确性或扰动核对未通过')
    if summary['legacy_unattributed']:
        raise ValueError('旧 v3 仍有未归因的源列')
    if len(records)<30 or summary['legacy_compared_stocks']!=28:
        raise ValueError('代表股票或旧参考股票覆盖不足')
    defaults=summary['scope344_default']
    if {r['code'] for r in defaults}!=set(run.source.NATIVE_CODES) or not all(r['passed'] for r in defaults):
        raise ValueError('最终候选五股默认 344 列未全部通过')
    output.mkdir(parents=True,exist_ok=True)
    for source in sorted((root/'summary').glob('*')):
        if source.suffix=='.csv' and source.stat().st_size>2<<20:
            payload=source.read_bytes()
            target=output/(source.name+'.gz')
            target.write_bytes(gzip.compress(payload,mtime=0))
            if gzip.decompress(target.read_bytes())!=payload:
                raise ValueError('导出 CSV 无损回读失败')
        elif source.is_file():
            shutil.copyfile(source,output/source.name)
    current=pd.read_csv(ROOT/'reports/2026-10/2026-10-21-sse-visible-v3-columns.csv')
    measured=pd.read_csv(output/'columns.csv').set_index('column')
    if set(current.column)!=set(measured.index):
        raise ValueError('逐列注册身份集合发生变化')
    for name in measured:
        current[name]=current.column.map(measured[name])
    current['bounded_error_annotation']=np.where(current.category.isin((1,2)),
        '非DM对原生v6逐位一致；DM原始差异见订单域证据，统一经济域后逐位核对','独立可见定义；差异不作通过条件')
    current['implementation']='public-input-substitution-v1'
    current['replay']='szse-matching-episodes-v6'
    current['old_v3_comparison']='28_stocks_attributed'
    current['native_default_cross_sha_check']='five_344_bitwise_passed'
    current['W5_status']='specification_verified_original_dm_domain_differences_disclosed'
    current['original_class12_all_equal']=summary['full_market_acceptance']
    current['old_reference_available_stock_days']=28
    current['default_reference_available_stock_days']=5
    current['candidate_code_revision']=receipt['identity']['code_revision']
    current['acceptance_report']='2026-10-21-sse-visible-v3-substitution-acceptance-r2.md'
    current=current.drop(columns=['smoke_stock_code','completed_engine_probe_stock_days'],errors='ignore')
    current.to_csv(output/'columns.csv',index=False)
    rules=pd.read_csv(ROOT/'reports/2026-10/2026-10-21-sse-visible-v3-substitution-rules.csv')
    rules['validation_state']=np.where(rules.logical_factor.isin(('dm03','dm04')),
        'disabled_by_contract','specification_verified_original_dm_domain_differences_disclosed')
    rules['candidate_code_revision']=receipt['identity']['code_revision']
    rules['tested_stock_days']=len(records)
    rules.to_csv(output/'substitution-rules.csv',index=False)
    reference=run.read_receipt(run.REFERENCE)
    saved=run.legacy_values(reference)
    supplemental=run.read_receipt(ROOT/'reports/2026-10/2026-10-21-sse-visible-v3-substitution-acceptance-evidence/historical-depth-trace.json.gz')
    final_default_path=root/'final-default-five.json.gz'
    final_default=run.read_receipt(final_default_path)
    if {r['code'] for r in final_default['records']}!=set(run.source.NATIVE_CODES) or not all(
            r['status']=='passed' and r['scope344_comparison']['passed'] for r in final_default['records']):
        raise ValueError('最终发布候选的独立五股默认核对未通过')
    final_values={r['code']:r['scope344_values'] for r in final_default['records']}
    shutil.copyfile(final_default_path,output/'final-default-five.json.gz')
    rows=[]
    for record in records:
        code=record['code']
        if code not in run.source.NATIVE_CODES:continue
        old=dict(zip(receipt['identity']['columns'],saved[code]['native']))
        old.update(supplemental['depth'][code])
        new=final_values[code]
        for column in receipt['scope344_columns']:
            a,b=float(old[column]) if old[column] is not None else np.nan,float(new[column]) if new[column] is not None else np.nan
            rows.append(dict(code=code,column=column,passed=bool(exact_equal([a],[b])[0]),
                reference_value=a,candidate_value=b,reference_float_hex=a.hex(),candidate_float_hex=b.hex()))
    pd.DataFrame(rows).to_csv(output/'default-five-344-comparison.csv',index=False)
    domain_path=root/'dm-domain.json'
    domain=json.loads(domain_path.read_text()) if summary.get('dm_domain_audited',0) else None
    aligned={r['code']:r['domain_aligned_class12_passed'] for r in domain['records']} if domain else {}
    integrity=[]
    class12=[]
    for record in records:
        for variant in ('px','act'):
            class12.append(dict(code=record['code'],version=variant,compared_columns=86,
                reference='native_raw',changed_columns=','.join(record['class12'][variant]),
                passed=not record['class12'][variant],
                economic_domain_passed=not record['class12'][variant] or aligned.get(record['code'],False)))
            for audit in record['audits'][variant]:
                integrity.append(dict(code=record['code'],version=variant,encoding=str(audit['encoding']),
                    input_tables_bitwise_equal=audit['input_tables_bitwise_equal'],
                    output_bitwise_equal=audit['output_columns']['passed'],source_columns=len(receipt['identity']['columns']),
                    dm_recomputed_columns=audit['dm_recomputed_columns'],dm_cpu_seconds=audit['dm_cpu_seconds']))
    pd.DataFrame(class12).to_csv(output/'class12-comparisons.csv',index=False)
    pilot=run.read_receipt(root/'pilot-certified.json.gz')
    representative={r['code'] for r in pilot['records'] if r['status']=='completed'}
    if len(representative)!=30:raise ValueError('代表股票可用范围不是30股')
    pd.DataFrame([r for r in class12 if r['code'] in representative]).to_csv(output/'representative-30-class12.csv',index=False)
    if summary.get('dm_domain_audited',0):
        if not domain['passed'] or domain['receipt_sha256']!=sha(receipt_path):
            raise ValueError('DM订单域证据与完整回执不符')
        shutil.copyfile(domain_path,output/'dm-domain.json')
    pd.DataFrame(integrity).to_csv(output/'dynamic-integrity.csv',index=False)
    stages=next(r for r in records if r['code']=='000725')
    write(output/'stage-000725.json',dict(timing=stages['timing'],cpu_seconds=stages['cpu_seconds'],wall_seconds=stages['wall_seconds']))
    diagnostic=json.loads((root/'w9/diagnosis.json').read_text())
    canonical=json.loads((root/'w9/cache-semantic-verification.json').read_text())
    if not all(r['semantic_equal'] for r in canonical['records']):
        raise ValueError('302132 缓存与 Doris 字段语义不一致')
    for row in canonical['records']:
        diagnostic['daily']['302132:'+row['table']]['opening_equals_cache']=row['semantic_equal']
    lookup=diagnostic.pop('lookup')
    diagnostic['lookup_matches']=len(lookup)
    diagnostic['lookup_by_channel']=dict(Counter(str(r['channel_no']) for r in lookup))
    diagnostic['lookup_original_channel_matches']=sum(str(r['channel_no'])=='2013' for r in lookup)
    diagnostic['query_count']=canonical['total_query_count']
    write(output/'302132-diagnosis.json',diagnostic)
    for source,name in (('cached-evidence.json','302132-cached-evidence.json'),
            ('cache-semantic-verification.json','302132-cache-semantic-verification.json'),
            ('query-ledger.json','302132-query-ledger.json')):
        shutil.copyfile(root/'w9'/source,output/name)
    cached=json.loads((root/'w9/cached-evidence.json').read_text())
    historical=ROOT/'reports/2026-10/2026-10-19-native-replay-entry-migration-evidence/real-full-day-certificate.json'
    full_day=json.loads(historical.read_text())['full_day']['records']
    diagnostic_source=ROOT/'reports/2026-10/2026-10-20-open5m-rejection-diagnosis-evidence/diagnosis.json'
    previous=json.loads(diagnostic_source.read_text())['document']['days']
    progress=ROOT/'reports/2026-10/2026-10-21-kernel-throughput-recovery-evidence/paused-business-progress.json'
    signed=json.loads(progress.read_text())
    runtime=ROOT/'reports/2026-10/2026-10-21-kernel-p75-60s-evidence/formal-runtime.json'
    positive=[dict(date=r['date'],code=r['code'],unknown_references=r['raw_ledger']['unknown_references'],
        status=r['status'],source=str(historical),source_sha256=sha(historical)) for r in full_day
        if r['raw_ledger'].get('unknown_references',0)]
    write(output/'existing-reference-rejection-coverage.json',dict(
        current_certified_cache_rejections=cached['existing_cache_reference_rejections'],
        full_day_existing_materials=positive,
        full_day_materials_records=len(full_day),
        historical_diagnosis_coverage=[dict(date=d['date'],records=len(d['records']),
            reference_rejections=[dict(code=r['code'],unknown_references=r['raw_ledger']['unknown_references'])
                for r in d['records'] if r['raw_ledger'].get('unknown_references',0)]) for d in previous],
        campaign_receipt=dict(source=str(progress),sha256=sha(progress),
            completed_dates=signed['completed_date_count'],expected_dates=signed['expected_date_count'],
            revision=signed['revision'],status=signed['status']),
        latest_campaign_receipt=dict(source=str(runtime),sha256=sha(runtime),document=json.loads(runtime.read_text())),
        complete_601_stock_day_rejection_inventory_available=False,
        coverage_limit='原40日暂停回执及新正式任务回执只证明所记日期；当前可读材料未包含601日逐股拒绝全清单，不能把未覆盖日记为零。未连接wangly，未重新取数。'))
    for name in ('certified-tests','pilot-certified','full-resume','full-summary','cache-semantic2','dm-domain',
            'resume-identity-tests','final-default-five'):
        pointer=root/(name+'-guard.path')
        if pointer.exists():
            guard=Path(pointer.read_text().strip())
            shutil.copyfile(guard,output/(name+'-guard.json'))
    shutil.copyfile(root/'certified-tests.log',output/'tests.log')
    if (root/'resource-observations.jsonl').exists():
        shutil.copyfile(root/'resource-observations.jsonl',output/'resource-observations.jsonl')
    raw_header=run.read_receipt(receipt_path)
    write(output/'canonical-result-source.json',dict(path=str(receipt_path),sha256=sha(receipt_path),
        identity=receipt['identity'],record_count=len(receipt['records']),
        resumed_from=receipt.get('resumed_from'),
        resumed_receipt_sha256=sha(Path(receipt['resumed_from'])) if receipt.get('resumed_from') else None,
        final_default_identity=final_default['identity'],final_default_sha256=sha(final_default_path),
        record_shards=raw_header.get('record_shards',[]),source_rows_exported=0,
        primary_engine_passes=3,additional_dynamic_engine_passes=4,queue_sensitivity_engine_passes=1))
    files=[dict(path=str(p.relative_to(output)),bytes=p.stat().st_size,sha256=sha(p)) for p in sorted(output.iterdir())
        if p.is_file() and p.name!='manifest.json']
    write(output/'manifest.json',dict(files=files,total_bytes=sum(f['bytes'] for f in files),
        canonical_receipt_sha256=sha(receipt_path),identity=receipt['identity']))
    archive=output.with_suffix('.tar.gz')
    with tarfile.open(archive,'w:gz') as stream:
        for path in sorted(output.iterdir()):
            if path.is_file():stream.add(path,arcname=path.name,recursive=False)
    if archive.stat().st_size>64<<20:
        raise ValueError('交付压缩包超过64 MiB')
    print(json.dumps(dict(delivery=str(output),archive=str(archive),bytes=archive.stat().st_size,
        sha256=sha(archive),full_market_acceptance=summary['full_market_acceptance'],
        specification_correctness=summary.get('specification_correctness',summary['full_market_acceptance']))),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-root',type=Path,required=True)
    parser.add_argument('--receipt',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    export(args.run_root,args.receipt,args.output)


if __name__=='__main__':
    main()
