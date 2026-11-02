"""把已结束的B2/B3核对材料签收为可恢复的有界归档。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess

import _bootstrap
from algobench.artifact_io import ObjectPublication
from algobench.ml.szse344_contract import immutable_json
from algobench.ml.szse344_runtime import sha256
from cleanup_calibration_storage import no_references
from cleanup_s3_retired_trials import client
from prepare_factor_computation_h0 import portable_snapshot, create_archive, restore_archive
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES

ROOT=Path(__file__).resolve().parents[1]
HOT=Path('/tmp/wangly-szse344-b-20261102-01a1901d')
CONTROL=Path('/home/wangly/.local/state/sirui/szse344-b-20261102-01a1901d')
OUTPUT=Path('/home/wangly/hdd-store/outputs/sirui/model-szse344-b/20261102-01a1901d')
COMPONENTS=('baseline-r01','baseline-r02','topology-r01',
    'b3-cohort-reference-r04','b3-cohort-cached-c-r02',
    'b3-cohort-bins127-cold-r01','b3-cohort-bins127-warm-r01',
    'b3-r5-reference-r01','b3-r5-warm-r01','b3-bins63-cold-r02','b3-bins63-warm-r01',
    'b3-bins255-cold-r01','b3-rank-repeat20-r01','b3-rank-current-reference-r01',
    'b3-rank1-reference-r01','b3-rank1-first-reference-r01','b3-rank1-trio-r01')


def publish_file(publication, source, target):
    """已发布对象只能与当前签收内容相同，不覆盖不同字节。"""
    digest=sha256(source)
    objects=client('wangly')
    exists=not objects.absent(target.relative_to('/home/wangly/hdd-store').as_posix())
    if not exists:publication.upload(source,target)
    if publication.object_size(target)!=source.stat().st_size or publication.readback_sha256(target)!=digest:
        raise ValueError('持久回读与待发布文件不同')
    return dict(path=str(target),bytes=source.stat().st_size,sha256=digest)


def admit(account, *, kept_bytes, covered_bytes, envelope=10*1024**3):
    if not 0<=covered_bytes<=min(envelope,kept_bytes):raise ValueError('签收覆盖与实际保留不一致')
    # 固定基数不含本任务；其余活动任务20GB、atlas1GiB、1c3GiB，迁移8GB、故障20GB。
    projected=max(account['size'],410_773_425_621+kept_bytes)+(envelope-covered_bytes)+20_000_000_000+4*1024**3+8_000_000_000+20_000_000_000
    if projected>account['details']['quota']['quota']:raise ValueError('持久容量准入失败')
    return projected


def run(revision):
    if os.name!='posix' or os.getuid()!=1007 or Path.home()!=Path('/home/wangly'):
        raise ValueError('发布仅使用wangly账户')
    if subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()!=revision:
        raise ValueError('发布执行版本不同')
    no_references([HOT],login_user='wangly',ignored_command_pids=(os.getpid(),))
    quota=subprocess.check_output(['quota','-w'],text=True,stderr=subprocess.DEVNULL)
    row=next(line.split() for line in quota.splitlines() if '/dev/' in line)
    if (int(row[3])-int(row[1]))*1024< SYSTEM_FREE_RESERVE_BYTES+20*1024**2:
        raise ValueError('系统盘余量不足')
    objects=client('wangly');account=objects.account()
    existing=objects.page(OUTPUT.relative_to('/home/wangly/hdd-store').as_posix()+'/',limit=1000)
    if not existing['complete']:raise ValueError('发布根清单超过有界页')
    kept=sum(row['bytes'] for row in existing['rows'])
    projected=admit(account,kept_bytes=kept,covered_bytes=0)
    work=HOT/'publication-r01';work.mkdir(exist_ok=True)
    small=work/'control-evidence'
    if not small.exists():
        small.mkdir()
        for source in sorted(CONTROL.iterdir()):
            if source.is_file() and source.suffix in ('.json','.log','.path'):
                shutil.copy2(source,small/source.name)
        for source in sorted(HOT.glob('*.json')):shutil.copy2(source,small/source.name)
        shutil.copy2(HOT/'benchmark-inputs/inputs.json',small/'benchmark-inputs.json')
    usage=sum(p.stat().st_size for p in HOT.rglob('*') if p.is_file())
    if usage+2*1024**3>16*1024**3:raise ValueError('归档及回读峰值超出热包络')
    publication=ObjectPublication.for_path(OUTPUT)
    restore_text='''# B2/B3核对材料恢复

本目录只保存测速和等价核对证据，不是研究标签、Development结果或test结果。
先完整回读 manifest.json，核对每个 sources[].archive 的 bytes 和 sha256。
将每个原始tar下载到新的有界热目录，调用已发布源码中
scripts.prepare_factor_computation_h0.restore_archive(tar_path, 源目录名, members, 新恢复目录)。
该函数逐成员核对内容、类型和权限，并实际恢复后核对所有普通文件。
恢复后的 model.txt、predictions.npz、result.json/cohort.json 可以直接交给
scripts.benchmark_szse344.compare_runs/compare_cohorts 重做已完成的S2核对。
baseline-r02/summary.json 的 reused 项引用 baseline-r01；恢复时同时恢复两包。
control-evidence 保存输入原SHA、生产凭证、启动/退出、guard、作废与异常的原始记录。
425日NPZ输入和原生分箱没有归档。可由原签收生产因子与atlas收益重建数值，
但不能把重建容器称为原SHA文件；原输入容器的逐字节恢复能力已结束。
不同运行的计时与S2结论以报告为准；归档完整不代表其中作废/不等价轮次有效。
'''
    restore_path=work/'RESTORE.md'
    if not restore_path.exists():restore_path.write_text(restore_text,encoding='utf-8')
    publish_file(publication,restore_path,OUTPUT/'RESTORE.md')
    report=dict(schema='szse344-benchmark-retention-v1',revision=revision,
        utc=datetime.now(timezone.utc).isoformat(),account=account,projected_bytes=projected,
        purpose='timing_and_equivalence_only',sources=[],input_arrays_retained=False,
        input_restoration='从已签收生产因子与atlas收益重建数值；不承诺原NPZ容器字节恢复',
        cache_restoration='原生分箱可重建，缓存二进制不归档',deletion_performed=False)
    for source in [*(HOT/name for name in COMPONENTS),small]:
        if not source.is_dir():continue
        rows=portable_snapshot(source)
        if any(r['kind'] not in ('d','f') for r in rows):raise ValueError('归档只允许普通目录和文件')
        package=work/(source.name+'.tar')
        if package.exists():
            from prepare_factor_computation_h0 import verify_archive
            verify_archive(package,source.name,rows)
        else:create_archive(source,rows,package)
        if package.stat().st_size>512*1024**2:raise ValueError('单个归档超出分片包络')
        retained=publish_file(publication,package,OUTPUT/package.name)
        downloaded=work/(source.name+'.readback.tar')
        if downloaded.exists():
            if sha256(downloaded)!=retained['sha256']:raise ValueError('既有回读字节不同')
        else:publication.stage_verified(OUTPUT/package.name,downloaded,expected_sha256=retained['sha256'],maximum_bytes=512*1024**2)
        restored=work/(source.name+'-restore')
        if restored.exists():
            from prepare_factor_computation_h0 import content_identity
            if content_identity(portable_snapshot(restored/source.name))!=content_identity(rows):
                raise ValueError('已有恢复副本不同')
        else:restore_archive(downloaded,source.name,rows,restored)
        if portable_snapshot(source)!=rows:raise ValueError('原核对材料在发布期间变化')
        report['sources'].append(dict(source=str(source),archive=retained,members=rows,restored_equal=True))
        if sum(r['archive']['bytes'] for r in report['sources'])>1024**3:raise ValueError('基准归档超过1GiB包络')
        immutable_json(work/(source.name+'-receipt.json'),report['sources'][-1])
        print(json.dumps(dict(component=source.name,bytes=retained['bytes'],restored_equal=True)),flush=True)
    if (work/'manifest.json').exists():
        previous=json.loads((work/'manifest.json').read_text())
        if previous['sources']!=report['sources']:raise ValueError('恢复后的发布材料身份不同')
    else:immutable_json(work/'manifest.json',report)
    publish_file(publication,work/'manifest.json',OUTPUT/'manifest.json')
    print(json.dumps(dict(manifest=str(OUTPUT/'manifest.json'),sha256=sha256(work/'manifest.json'))),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision',required=True)
    from benchmark_szse344 import coordination_lock
    with coordination_lock(Path('/home/wangly/hdd-store/scratch/sirui/locks/heavy_task.lock')):
        run(parser.parse_args().revision)
