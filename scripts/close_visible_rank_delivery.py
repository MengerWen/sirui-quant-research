"""核验v5定义、验收依赖、资源、指定结果前缀与运行版本。"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.visible_factors import read_receipt, save_receipt
from analyze_visible_factor_ranks import load_values
from algobench.audits.server_inputs import ROOT, sha
from cleanup_calibration_storage import checked_stat,digest,no_references
from finalize_visible_g1_storage import owned_pytest_alias


def cleanup_synthetic_tests(output):
    target=ROOT/'.pytest_tmp/a'
    result=dict(status='passed',root=str(target),removed_files=0,removed_bytes=0,removed_aliases=0)
    if not target.exists():return result
    if target.is_symlink() or target.resolve()!=target or target.stat().st_uid!=os.getuid():raise ValueError('合成测试目录身份不同')
    pointer=output/'trade-price-regression-after.guard.json'
    guard=json.loads(Path(pointer.read_text().strip()).read_text())
    timing=guard['business_command_timing']
    lower,upper=timing['start_epoch']-2,timing['end_epoch']+2
    if not lower<=target.stat().st_mtime<=upper:raise ValueError('测试目录不属于本轮已核验回归时段')
    no_references([target],login_user='wenjie')
    entries=list(target.rglob('*'))
    if len(entries)>1000:raise ValueError('合成测试清单超过有界范围')
    files,links=[],[]
    for path in entries:
        if path.is_symlink():links.append(owned_pytest_alias(path,target));continue
        if path.is_file():
            row=dict(path=str(path),sha256=digest(path),**checked_stat(path,target))
            if not lower*1e9<=row['mtime_ns']<=upper*1e9:raise ValueError('测试文件不属于回归时段：'+str(path))
            files.append(row)
        elif not path.is_dir():raise ValueError('合成暂存含特殊文件')
    save_receipt(output/'synthetic-test-cleanup.json.gz',dict(status='prepared',files=files,aliases=links,root=str(target)))
    for row in links:
        path=Path(row['path'])
        if owned_pytest_alias(path,target)!=row:raise ValueError('测试链接在核对后改变')
        path.unlink()
    for row in files:
        path=Path(row['path'])
        if checked_stat(path,target)['mtime_ns']!=row['mtime_ns'] or digest(path)!=row['sha256']:raise ValueError('测试文件在核对后改变')
        path.unlink()
    for path in sorted((p for p in entries if not p.is_symlink() and p.is_dir()),key=lambda p:len(p.parts),reverse=True):path.rmdir()
    target.rmdir()
    result.update(removed_files=len(files),removed_bytes=sum(r['bytes'] for r in files),removed_aliases=len(links))
    save_receipt(output/'synthetic-test-cleanup.json.gz',dict(**result,files=files,aliases=links))
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output-root',type=Path,required=True)
    args=p.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':p.error('只允许wenjie运行')
    output=args.output_root
    summary=read_receipt(output/'v5-summary.json.gz')
    repair=read_receipt(output/'window-repair-validation.json.gz')
    degen=read_receipt(output/'degeneracy-final.json.gz')
    if summary['status']!='passed' or summary['unexplained_missing_columns']:raise ValueError('v5仍有未解释缺失变化')
    if repair['status']!='passed' or not repair['perturbation_bitwise_270'] or degen['status']!='passed':raise ValueError('验收未完成')
    with (ROOT/'reports/2026-10/2026-10-16-sse-factor-decisions-v4.csv').open(encoding='utf-8-sig',newline='') as stream:
        v4={r['column']:r for r in csv.DictReader(stream)}
    with (output/'factor-decisions-v5.csv').open(encoding='utf-8-sig',newline='') as stream:
        v5={r['column']:r for r in csv.DictReader(stream)}
    if len(v5)!=356 or set(v5)!=set(v4):raise ValueError('v5清单不同')
    for column,row in v5.items():
        for key in ('v1_definition_sha256','v2_definition_sha256','v2_registration_identity','decision','definition_version'):
            if row[key]!=v4[column][key]:raise ValueError('注册字段发生变化：'+column+' '+key)
    definition_path=ROOT/'reports/2026-10/2026-10-16-sse-visible-g1-v2-definitions.csv'
    with definition_path.open(encoding='utf-8-sig',newline='') as stream:definitions=list(csv.DictReader(stream))
    if len(definitions)!=270 or any(hashlib.sha256(r['definition_json'].encode()).hexdigest()!=r['definition_sha256'] for r in definitions):raise ValueError('270列定义SHA不同')
    _,_,identity=load_values()
    guards=[]
    stock_counts={'missing-full':2887,'missing-sample':14,'perturbation-final':50,'f132-detail':1}
    for name in ('ranks','ranks-final','missing-sample','missing-full','degeneracy-final','perturbation-final','f132-detail','v5-tooling-tests','trade-price-regression-after'):
        pointer=output/(name+'.guard.json')
        path=Path(pointer.read_text().strip())
        record=json.loads(path.read_text())
        if name!='trade-price-regression-after' and record['exit_code']!=0:raise ValueError('业务guard未成功：'+name)
        resource=record['resource_usage']
        guards.append(dict(name=name,execution_commit=record['git_revision'],exit_code=record['exit_code'],
            **resource,throughput_stock_days_per_second=stock_counts[name]/resource['wall_seconds'] if name in stock_counts else None,
            manifest_path=str(path),manifest_sha256=sha(path)))
    failed=json.loads((output/'default-failure-comparison.json').read_text())
    if not failed['same_failure_names'] or failed['added_failures']:raise ValueError('深市默认失败集合扩大')
    cleanup=cleanup_synthetic_tests(output)
    files=[]
    for path in output.rglob('*'):
        if path.is_symlink():raise ValueError('本任务结果包含未登记的符号链接')
        if path.is_file():files.append(dict(path=str(path.relative_to(output)),bytes=path.stat().st_size))
    total=sum(r['bytes'] for r in files)
    if total>16*2**20:raise ValueError('结果超过16MiB保留预算')
    quota=subprocess.run(['quota','-w'],text=True,capture_output=True)
    scopes=subprocess.check_output(['systemctl','--user','list-units','--type=scope','--no-pager','--no-legend'],text=True)
    timers=subprocess.check_output(['systemctl','--user','list-timers','--all','--no-pager','--no-legend'],text=True)
    active=[line for line in scopes.splitlines() if 'visible-rank' in line and 'delivery-closeout' not in line]
    pending=[line for line in timers.splitlines() if 'visible-rank' in line and 'delivery-closeout' not in line]
    if active or pending:raise ValueError('仍有本任务业务scope或timer')
    result=dict(status='passed',checked_at_utc=datetime.now(timezone.utc).isoformat(),
        head=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        branch=subprocess.check_output(['git','branch','--show-current'],text=True).strip(),
        working_tree=subprocess.check_output(['git','status','--porcelain=v1','--untracked-files=all'],text=True),
        definitions_unchanged=270,v4_registration_fields_unchanged=356,source_identity=identity,
        guards=guards,active_other_task_scopes=active,pending_other_task_timers=pending,synthetic_cleanup=cleanup,
        storage=dict(prefix=str(output),files=len(files),logical_bytes=total,budget_bytes=16*2**20,
            scope='仅本任务指定前缀，不代表桶容量或物理分配；收尾凭据与日志尾部另加小量字节',
            company_order_or_candidate_files_created=0,deleted_result_bytes=0,retained_until_review='2026-10-24',
            system_quota_stdout=quota.stdout,system_quota_stderr=quota.stderr),
        new_Doris_queries=0,szse_frozen_panel_written=False,sse_production_started=False)
    save_receipt(output/'delivery-closeout.json.gz',result)
    print(json.dumps(dict(status='passed',head=result['head'],storage=result['storage'],resources=guards),ensure_ascii=False),flush=True)


if __name__=='__main__':main()
