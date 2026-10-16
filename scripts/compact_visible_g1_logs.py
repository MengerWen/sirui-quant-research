"""将本任务已结束会话的诊断日志无损压缩，保留回读SHA及原路径映射。"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path

from audit_visible_factor_dependencies import save_receipt


ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-visible-g1-overnight-20261017')
GUARDS = Path('/home/wenjie/src/sirui-quant-research/.local-output/outputs/algobench/reports/guard')


def digest(stream):
    result = hashlib.sha256()
    for block in iter(lambda:stream.read(1<<20),b''):
        result.update(block)
    return result.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('requires wenjie')
    records = []
    for log in sorted(ROOT.glob('*.log')):
        pointer = ROOT/(log.stem+'.guard.json')
        if not pointer.exists():
            continue
        manifest_path = Path(pointer.read_text().strip())
        if manifest_path.parent.resolve() != GUARDS.resolve() or manifest_path.suffix != '.json':
            raise ValueError('guard收据路径不在本账户登记目录')
        manifest = json.loads(manifest_path.read_text())
        if manifest['name'] != 'sse-g1-'+log.stem or not manifest.get('end_ts') or manifest.get('exit_code') is None:
            raise ValueError('日志仍属于未结束会话')
        if log.is_symlink() or log.resolve().parent != ROOT.resolve() or log.stat().st_uid != os.getuid():
            raise ValueError('日志不属于本任务的普通文件')
        target = log.with_suffix('.log.gz')
        if target.is_symlink():
            raise ValueError('压缩目标不能是符号链接')
        with log.open('rb') as stream:
            sha256 = digest(stream)
        if not target.exists():
            with log.open('rb') as source, target.open('xb') as destination:
                with gzip.GzipFile(filename='',mode='wb',fileobj=destination,mtime=0) as compressed:
                    for block in iter(lambda:source.read(1<<20),b''):
                        compressed.write(block)
        with gzip.open(target,'rb') as stream:
            if digest(stream) != sha256:
                raise ValueError('日志压缩回读SHA不同')
        records.append(dict(original=str(log),compressed=str(target),original_bytes=log.stat().st_size,
            compressed_bytes=target.stat().st_size,uncompressed_sha256=sha256,guard=str(manifest_path)))
        log.unlink()
    save_receipt(args.output,dict(status='passed',records=records,
        released_logical_bytes=sum(row['original_bytes']-row['compressed_bytes'] for row in records),
        policy='仅压缩本任务已结束会话日志；逐字节回读SHA一致后移除原文件，不处理输入、结果或运行中日志'))
    print(json.dumps(dict(status='passed',logs=len(records),released_logical_bytes=sum(row['original_bytes']-row['compressed_bytes'] for row in records))),flush=True)


if __name__ == '__main__':
    main()
