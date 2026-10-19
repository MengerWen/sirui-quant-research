"""清理本任务的合成测试暂存，并核对指定结果前缀的保留规模。"""
import argparse
from collections import Counter
import os
from pathlib import Path

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.visible_factors import save_receipt
from cleanup_calibration_storage import checked_stat, digest, no_references
from compact_visible_g1_logs import ROOT


TEMP_NAMES = ('vector-tests-temp', 'array-tests-temp', 'stream-tests-temp',
              'f63-context-tests-temp', 'delivery-tests-temp', 'storage-tests-temp')


def owned_pytest_alias(path, root):
    info = path.lstat()
    target = path.resolve()
    if (not path.name.endswith('current') or info.st_uid != os.getuid()
            or info.st_dev != root.stat().st_dev or not target.is_relative_to(root) or not target.is_dir()):
        raise ValueError('pytest链接不在自有暂存边界')
    return dict(path=str(path),target=os.readlink(path),bytes=info.st_size)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('requires wenjie')
    roots = [ROOT/name for name in TEMP_NAMES]
    if ROOT.is_symlink() or ROOT.resolve() != ROOT:
        raise ValueError('结果根目录身份不同')
    no_references(roots, login_user='wenjie')
    removed, aliases = [], []
    for root in roots:
        if not root.exists():
            continue
        if root.is_symlink() or root.resolve().parent != ROOT or root.stat().st_uid != os.getuid():
            raise ValueError('合成测试目录不在本任务范围')
        entries = list(root.rglob('*'))
        files = []
        links = []
        for path in entries:
            if path.is_symlink():
                links.append(owned_pytest_alias(path,root))
                continue
            if not path.resolve().is_relative_to(root):
                raise ValueError('合成测试暂存含外部路径')
            if path.is_file():
                files.append(dict(path=str(path),sha256=digest(path),**checked_stat(path,root)))
        removed.extend(files)
        aliases.extend(links)
        save_receipt(args.output,dict(status='cleaning',synthetic_files=removed,synthetic_aliases=aliases))
        for row in links:
            path = Path(row['path'])
            if owned_pytest_alias(path,root) != row:
                raise ValueError('pytest链接在核对后改变')
            path.unlink()
        for row in files:
            path = Path(row['path'])
            if digest(path) != row['sha256'] or checked_stat(path,root)['mtime_ns'] != row['mtime_ns']:
                raise ValueError('暂存文件在核对后改变')
            path.unlink()
        for path in sorted((p for p in entries if p.is_dir()),key=lambda p:len(p.parts),reverse=True):
            path.rmdir()
        root.rmdir()
    sizes, counts = Counter(), Counter()
    for path in ROOT.rglob('*'):
        if path.is_symlink():
            raise ValueError('结果前缀含未登记的符号链接')
        if path.is_file():
            key = path.relative_to(ROOT).parts[0] if path.parent != ROOT else '[root]'
            sizes[key] += path.stat().st_size
            counts[key] += 1
    save_receipt(args.output,dict(status='passed',synthetic_files=removed,synthetic_aliases=aliases,
        synthetic_removed_bytes=sum(r['bytes'] for r in removed),retained_bytes=sum(sizes.values()),
        retained_files=sum(counts.values()),prefix_bytes=dict(sizes),prefix_files=dict(counts),
        retained_budget_bytes=64*2**20,within_retained_budget=sum(sizes.values()) <= 64*2**20,
        inventory_scope=str(ROOT),scope_note='仅指定任务前缀，未遍历桶或删除输入、共享依赖、股票日结果和运行收据'))


if __name__ == '__main__':
    main()
