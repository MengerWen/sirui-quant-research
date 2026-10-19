"""将本任务已结束会话的诊断日志无损压缩，保留回读SHA及原路径映射。"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.visible_factors import save_receipt


ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-g1-overnight-20261017')
GUARDS = Path('/home/wenjie/src/sirui-quant-research/.local-output/outputs/algobench/reports/guard')
REGISTERED_GUARD_NAMES = {
    'baseline13': 'g1-overnight-baseline13',
    'degeneracy270': 'g1-overnight-degeneracy270',
    'optimized13-r1': 'g1-optimized13-r1',
    'profile-r1': 'g1-overnight-profile-r1',
    'response-opt-tests': 'g1-response-opt-tests',
    'speed4': 'g1-overnight-speed4',
}


def digest(stream):
    result = hashlib.sha256()
    size = 0
    for block in iter(lambda:stream.read(1<<20),b''):
        result.update(block)
        size += len(block)
    return result.hexdigest(),size


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('requires wenjie')
    records = []
    names = {path.name.removesuffix('.gz') for pattern in ('*.log','*.log.gz') for path in ROOT.glob(pattern)}
    for name in sorted(names):
        log = ROOT/name
        pointer = ROOT/(log.stem+'.guard.json')
        if not pointer.exists():
            continue
        manifest_path = Path(pointer.read_text().strip())
        if manifest_path.parent.resolve() != GUARDS.resolve() or manifest_path.suffix != '.json':
            raise ValueError('guard收据路径不在本账户登记目录')
        manifest = json.loads(manifest_path.read_text())
        if manifest['name'] != REGISTERED_GUARD_NAMES.get(log.stem,'sse-g1-'+log.stem):
            raise ValueError('日志与guard身份不同')
        if not manifest.get('end_ts') or manifest.get('exit_code') is None:
            continue
        target = log.with_suffix('.log.gz')
        for path in (log,target):
            if path.exists() and (path.is_symlink() or path.resolve().parent != ROOT.resolve() or path.stat().st_uid != os.getuid()):
                raise ValueError('日志及压缩件必须是本任务拥有的普通文件')
        source_exists = log.exists()
        if source_exists:
            with log.open('rb') as stream:
                original = digest(stream)
            if not target.exists():
                with log.open('rb') as source, target.open('xb') as destination:
                    with gzip.GzipFile(filename='',mode='wb',fileobj=destination,mtime=0) as compressed:
                        for block in iter(lambda:source.read(1<<20),b''):
                            compressed.write(block)
        with gzip.open(target,'rb') as stream:
            archived = digest(stream)
        if source_exists and archived != original:
            raise ValueError('日志压缩回读SHA不同')
        records.append(dict(original=str(log),compressed=str(target),original_bytes=archived[1],
            compressed_bytes=target.stat().st_size,uncompressed_sha256=archived[0],guard=str(manifest_path),
            verification='source_and_archive_sha256' if source_exists else 'existing_archive_sha256'))
        save_receipt(args.output,dict(status='in_progress',records=records))
        if source_exists:
            log.unlink()
    save_receipt(args.output,dict(status='passed',records=records,
        released_logical_bytes=sum(row['original_bytes']-row['compressed_bytes'] for row in records),
        policy='仅压缩本任务已结束会话日志；逐字节回读SHA一致后移除原文件，不处理输入、结果或运行中日志'))
    print(json.dumps(dict(status='passed',logs=len(records),released_logical_bytes=sum(row['original_bytes']-row['compressed_bytes'] for row in records))),flush=True)


if __name__ == '__main__':
    main()
