"""核验已登记的沪市认证输入；不查询数据库，不启动回放。"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import time

import pyarrow.parquet as pq

DATES = ('2024-01-02', '2024-04-01', '2024-07-01', '2024-10-08',
         '2025-01-02', '2025-04-01', '2025-07-01', '2025-10-09',
         '2026-01-05', '2026-04-01', '2026-05-06', '2026-06-01', '2026-06-30')
ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-original-v2-20261013')
HOT = Path('/tmp/wenjie-sse-native-certification-20261022')
OUTPUT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-native-certification-20261022')
REPO = Path(__file__).resolve().parents[1]
A_PREFIXES = ('600', '601', '603', '605', '688')
SNAPSHOT_COLUMNS = frozenset(('nescsecurityid', 'mdtime', 'numtrades',
    'totalvolumetrade', 'buypricequeue', 'buyorderqtyqueue', 'sellpricequeue', 'sellorderqtyqueue'))
LAST_PRICE_COLUMNS = frozenset(('lastprice', 'last_price', 'last_price_tick', 'lastpx', 'last'))


class CacheIntegrityError(ValueError):
    pass


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def save(path, value):
    data = (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()
    if len(data) > 8 * 1024**2:
        raise ValueError('input audit evidence exceeds 8 MiB')
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if path.read_bytes() != data:
        raise IOError('evidence readback differs')


def read_verified(item, hot, recover=None):
    """可读原件内容冲突直接拒绝；仅访问失败时使用对象恢复。"""
    source = Path(item['path'])
    try:
        size = source.stat().st_size
        actual = digest(source)
    except (FileNotFoundError, PermissionError):
        if recover is None:
            from sse_original_v2_cancel_ids import verified_first_stage
            recover = verified_first_stage
        target = Path(hot) / 'restored' / (hashlib.sha256(str(source).encode()).hexdigest() + '.parquet')
        target.parent.mkdir(parents=True, exist_ok=True)
        path, method = recover(source, item, Path(hot) / 'absent-cache', target)
        if Path(path).stat().st_size != item['bytes'] or digest(path) != item['sha256']:
            raise CacheIntegrityError('restored page differs: ' + str(source))
        return Path(path), method
    if size != item['bytes'] or actual != item['sha256']:
        raise CacheIntegrityError('readable registered page differs: ' + str(source))
    return source, 'verified_persistent_file'


def remove_restored(path, item, hot):
    """删除单个已签收的本任务恢复副本，不遍历或删除持久来源。"""
    path, hot = Path(path), Path(hot).resolve()
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(hot / 'restored') or path.is_symlink():
        raise ValueError('restored cleanup outside task boundary')
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        raise ValueError('restored cleanup identity differs')
    if info.st_dev != hot.stat().st_dev or info.st_size != item['bytes'] or digest(path) != item['sha256']:
        raise ValueError('restored cleanup content differs')
    path.unlink()
    if path.exists():
        raise IOError('restored cleanup incomplete')
    return dict(bytes=info.st_size, allocated_bytes=info.st_blocks * 512)


def snapshot_requirements(columns, minimum_time, maximum_time):
    columns = {str(name).lower() for name in columns}
    return dict(last_price_present=bool(columns & LAST_PRICE_COLUMNS),
        cumulative_count_present='numtrades' in columns,
        cumulative_volume_present='totalvolumetrade' in columns,
        ten_level_columns_present=SNAPSHOT_COLUMNS <= columns,
        contains_0925=minimum_time is not None and minimum_time <= 92500000 <= maximum_time,
        starts_after_opening_auction=minimum_time is not None and minimum_time > 92500000)


def inspect_page(task, hot):
    day, table, item, fields = task
    started, cpu = time.perf_counter(), time.thread_time()
    path, method = read_verified(item, hot)
    parquet = pq.ParquetFile(path)
    columns = parquet.schema_arrow.names
    if not set(fields) <= set(columns) or parquet.metadata.num_rows != item['rows']:
        raise CacheIntegrityError('page schema or row count differs: ' + item['path'])
    result = dict(date=day, table=table, path=item['path'], bytes=item['bytes'],
        sha256=item['sha256'], rows=item['rows'], columns=columns, method=method)
    code_column = 'nescsecurityid' if table == 'snapshot' else 'code'
    names = [code_column, 'mdtime'] if table == 'snapshot' else [code_column]
    values = parquet.read(columns=names).to_pydict()
    counts = Counter((v.decode() if isinstance(v, bytes) else str(v)).split('.')[0]
                     for v in values[code_column])
    result['security_row_counts'] = dict(counts)
    if table == 'snapshot':
        times = [int(t) for t in values['mdtime']]
        result.update(time_min=min(times) if times else None, time_max=max(times) if times else None)
    else:
        index = columns.index('data_time')
        bounds = []
        for group in range(parquet.num_row_groups):
            statistics = parquet.metadata.row_group(group).column(index).statistics
            if statistics is None or not statistics.has_min_max:
                times = [str(t) for t in parquet.read(columns=['data_time']).column(0).to_pylist()]
                bounds = [(min(times), max(times))] if times else []
                break
            bounds.append((str(statistics.min), str(statistics.max)))
        if any(lo[:10] != day or hi[:10] != day or hi >= day + ' 09:35:00' for lo, hi in bounds):
            raise CacheIntegrityError('raw page outside exclusive cutoff: ' + item['path'])
        result.update(time_min=min((lo for lo, _ in bounds), default=None),
                      time_max=max((hi for _, hi in bounds), default=None))
    # Parquet handles are closed before a recovered duplicate can be removed.
    parquet.close()
    result['cleanup'] = remove_restored(path, item, hot) if method == 'verified_object_restore' else None
    result.update(wall_seconds=time.perf_counter()-started, cpu_seconds=time.thread_time()-cpu)
    return result


def collect_tasks(root, coverage):
    catalog_path, official_path = root / 'inputs.json', root / 'snapshot-coverage.json'
    catalog, official = json.loads(catalog_path.read_text()), json.loads(official_path.read_text())
    registry = {row['path']: row for row in json.loads((root / 'storage.json').read_text())['files']}
    if official['source'] != 'l2.official_snapshot_history_raw':
        raise CacheIntegrityError('official snapshot source differs')
    tasks, identities = [], []
    for day in DATES:
        entry = next(row for row in catalog['days'] if row['market'] == 'XSHG' and row['date'] == day)
        anchor = next(row for row in coverage['inputs'] if row['market'] == 'XSHG' and row['date'] == day)
        if entry['root'] != anchor['root']:
            raise CacheIntegrityError('source root differs: ' + day)
        for table in ('order', 'trade', 'cancel'):
            manifest_path = Path(entry['root']) / (table + '-complete.json')
            expected = anchor['tables'][table]['manifest_sha256']
            if digest(manifest_path) != expected or entry['manifests'][table] != expected:
                raise CacheIntegrityError('manifest hash differs: ' + str(manifest_path))
            manifest = json.loads(manifest_path.read_text())
            if manifest['date'] != day or manifest['market'] != 'XSHG':
                raise CacheIntegrityError('manifest scope differs: ' + str(manifest_path))
            identities.append(dict(path=str(manifest_path), sha256=expected))
            tasks.extend((day, table, item, manifest['fields']) for item in manifest['files'])
        snapshots = next(row for row in official['days'] if row['date'] == day)
        original = next(row for row in coverage['snapshots'] if row['date'] == day)
        for field in ('rows', 'stocks', 'time_min', 'time_max'):
            if snapshots[field] != original[field]:
                raise CacheIntegrityError('snapshot coverage differs: ' + day + '/' + field)
        for item in snapshots['pages']:
            registered = registry.get(item['path'])
            if registered is None or any(item[k] != registered[k] for k in ('bytes', 'sha256')):
                raise CacheIntegrityError('snapshot page registration differs: ' + item['path'])
            tasks.append((day, 'snapshot', item, item['columns']))
    return tasks, identities, dict(inputs_catalog_sha256=digest(catalog_path),
        snapshot_catalog_sha256=digest(official_path), storage_registry_sha256=digest(root / 'storage.json'))


def summarize(rows):
    days = []
    for day in DATES:
        selected = [row for row in rows if row['date'] == day]
        counts = {table: Counter() for table in ('order', 'trade', 'cancel', 'snapshot')}
        for row in selected:
            counts[row['table']].update(row['security_row_counts'])
        raw_codes = set().union(*(set(counts[t]) for t in ('order', 'trade', 'cancel')))
        official = [row for row in selected if row['table'] == 'snapshot']
        nonempty = [row for row in official if row['rows']]
        columns = sorted(set.intersection(*(set(row['columns']) for row in official)))
        low = min((row['time_min'] for row in nonempty), default=None)
        high = max((row['time_max'] for row in nonempty), default=None)
        days.append(dict(date=day, raw_stock_days=sum(c[:3] in A_PREFIXES for c in raw_codes),
            snapshot_stock_days=sum(c[:3] in A_PREFIXES for c in counts['snapshot']),
            raw_rows={t: sum(q for c, q in count.items() if c[:3] in A_PREFIXES)
                      for t, count in counts.items() if t != 'snapshot'},
            cached_excluded_stock_days=dict(cdr_689=sum(c.startswith('689') for c in raw_codes),
                products_5xx=sum(c.startswith('5') for c in raw_codes),
                other=sum(c[:3] not in A_PREFIXES and not c.startswith(('689', '5')) for c in raw_codes)),
            snapshot_rows=sum(counts['snapshot'].values()), snapshot_columns=columns,
            snapshot_time_min=low, snapshot_time_max=high,
            requirements=snapshot_requirements(columns, low, high)))
    return days


def hot_inventory(hot):
    hot = Path(hot)
    if hot.is_symlink() or hot.resolve() != hot or hot.stat().st_uid != os.getuid():
        raise ValueError('hot root identity differs')
    def allowed(name):
        return name in {'guard', 'restored'} or name.startswith('tests-r') and name[7:].isdigit()
    if any(not allowed(child.name) for child in hot.iterdir()):
        raise ValueError('unexpected hot root member')
    device = hot.stat().st_dev
    rows = []
    for directory, dirs, files in os.walk(hot, followlinks=False):
        for name in dirs + files:
            path = Path(directory) / name
            info = path.lstat()
            if info.st_uid != os.getuid() or info.st_dev != device:
                raise ValueError('hot member owner or device differs')
            if path.is_symlink():
                if not path.resolve().is_relative_to(hot):
                    raise ValueError('hot symlink resolves outside task')
                row = dict(kind='symlink', target=os.readlink(path))
            elif path.is_dir():
                row = dict(kind='directory')
            elif path.is_file() and info.st_nlink == 1:
                row = dict(kind='file', sha256=digest(path))
            else:
                raise ValueError('unsupported hot member')
            rows.append(dict(row, path=str(path), bytes=info.st_size, allocated_bytes=info.st_blocks*512,
                             inode=info.st_ino, mtime_ns=info.st_mtime_ns))
    if sum(row['bytes'] for row in rows if row['kind'] == 'file') > 64 * 1024**2:
        raise ValueError('hot cleanup exceeds bounded metadata budget')
    return sorted(rows, key=lambda row: row['path'])


def hot_references(hot):
    references, unreadable = [], []
    for process in Path('/proc').iterdir():
        if not process.name.isdigit():
            continue
        command = ''
        try:
            if process.stat().st_uid != os.getuid() or int(process.name) == os.getpid():
                continue
            command = (process / 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
            paths = [os.readlink(process / 'cwd')]
            paths.extend(os.readlink(fd) for fd in (process / 'fd').iterdir())
            mapped = (process / 'maps').read_text()
            if any(str(hot) in value for value in (*paths, mapped, command)):
                references.append(dict(pid=int(process.name), command=command))
        except FileNotFoundError:
            continue
        except PermissionError:
            service = command.startswith('/usr/lib/systemd/systemd --user')
            if command.startswith('sshd-session: wenjie@'):
                service = (process / 'comm').read_text().strip() == 'sshd-session'
            if command.strip() == '(sd-pam)':
                parent = next(line.split()[1] for line in (process / 'status').read_text().splitlines()
                              if line.startswith('PPid:'))
                parent_command = (Path('/proc') / parent / 'cmdline').read_bytes().replace(b'\0', b' ').decode()
                service = parent_command.startswith('/usr/lib/systemd/systemd --user')
            unreadable.append(dict(pid=int(process.name), command=command, identified_system_service=service))
    if references:
        raise ValueError('hot root still has running references: ' + str(references))
    # 不可读系统服务单列；其他未知进程不能据此放行。
    if any(not row['identified_system_service'] for row in unreadable):
        raise ValueError('hot references unreadable for a non-system-service process: ' + str(unreadable))
    return dict(references=references, unreadable_system_services=unreadable)


def cleanup_hot(apply=False):
    plan_path = OUTPUT / 'hot-cleanup-plan.json'
    receipt_path = OUTPUT / 'hot-cleanup.json'
    if not HOT.exists():
        raise ValueError('hot root already absent; inspect existing cleanup receipt')
    audit = json.loads((OUTPUT / 'input-audit.json').read_text())
    if audit['failures'] or audit['hot_recovery_remaining']:
        raise ValueError('input audit is not signed off for metadata cleanup')
    for name in ('input-guard.json', 'tests-r03-guard.json'):
        pointer = (OUTPUT / name).read_text().strip()
        guard = json.loads(Path(pointer).read_text())
        if guard['exit_code'] != 0 or guard['killed_by_guard']:
            raise ValueError('guard not successfully finished')
    inventory = hot_inventory(HOT)
    references = hot_references(HOT)
    if not apply:
        save(plan_path, dict(hot_root=str(HOT), inventory=inventory, running=references,
            input_audit_sha256=digest(OUTPUT / 'input-audit.json')))
        print('HOT_CLEANUP_PLAN=' + str(plan_path), flush=True)
        return
    planned = json.loads(plan_path.read_text())
    if inventory != planned['inventory'] or digest(OUTPUT / 'input-audit.json') != planned['input_audit_sha256']:
        raise ValueError('hot cleanup plan changed')
    # 删除前再次检查单独文件身份，符号链接先移除；不跟随链接删除。
    removed = []
    for row in sorted(inventory, key=lambda row: (row['kind'] == 'directory', -len(Path(row['path']).parts))):
        path = Path(row['path'])
        if path.lstat().st_ino != row['inode']:
            raise ValueError('hot cleanup inode changed')
        if row['kind'] == 'directory':
            path.rmdir()
        else:
            path.unlink()
        removed.append(row['path'])
    HOT.rmdir()
    save(receipt_path, dict(hot_root=str(HOT), removed_paths=removed, root_absent=not HOT.exists(),
        file_count=sum(row['kind'] == 'file' for row in inventory),
        logical_bytes=sum(row['bytes'] for row in inventory if row['kind'] == 'file'),
        allocated_file_bytes=sum(row['allocated_bytes'] for row in inventory if row['kind'] == 'file'),
        input_audit_sha256=planned['input_audit_sha256'], running=references))
    print('HOT_CLEANUP_RECEIPT=' + str(receipt_path), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=OUTPUT / 'input-audit.json')
    parser.add_argument('--cleanup-hot', choices=('plan', 'apply'))
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        raise RuntimeError('input certification requires wenjie')
    if args.cleanup_hot:
        cleanup_hot(apply=args.cleanup_hot == 'apply')
        return 0
    started, cpu = time.perf_counter(), time.process_time()
    HOT.mkdir(exist_ok=True)
    coverage_path = REPO / 'reports/2026-10/2026-10-14-sse-original-order-v2-input-evidence/coverage.json'
    output = dict(schema='sse-native-certification-input-audit-v1', account='wenjie',
        revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip(),
        coverage_sha256=digest(coverage_path), workers=16, new_doris_queries=0,
        replay_started=False, pages=[], failures=[])
    try:
        tasks, output['manifests'], output['catalogs'] = collect_tasks(ROOT, json.loads(coverage_path.read_text()))
        if 16 * max(item['bytes'] for _, _, item, _ in tasks) > 1024**3:
            raise ValueError('registered recovery concurrency exceeds 1 GiB')
        with ThreadPoolExecutor(max_workers=16) as pool:
            futures = {pool.submit(inspect_page, task, HOT): task for task in tasks}
            for future in as_completed(futures):
                task = futures[future]
                try:
                    output['pages'].append(future.result())
                except Exception as error:
                    output['failures'].append(dict(date=task[0], table=task[1], path=task[2]['path'],
                        type=type(error).__name__, error=str(error)))
                    for pending in futures:
                        pending.cancel()
                    break
                if len(output['pages']) % 100 == 0:
                    print(json.dumps(dict(verified_pages=len(output['pages']), total=len(tasks))), flush=True)
        if output['failures']:
            output['status'] = 'cache_integrity_failed'
        else:
            output['days'] = summarize(output['pages'])
            missing = [row['date'] for row in output['days'] if not row['requirements']['last_price_present']]
            missing_auction = [row['date'] for row in output['days'] if not row['requirements']['contains_0925']]
            output['blockers'] = dict(missing_external_last_price_dates=missing,
                missing_0925_snapshot_dates=missing_auction,
                decision='stop: W4 requires additional official source data; no new query authorized')
            output['status'] = 'blocked_external_snapshot_contract' if missing or missing_auction else 'input_contract_complete'
    except (ValueError, KeyError, OSError, StopIteration) as error:
        output['status'] = 'cache_integrity_failed'
        output['failures'].append(dict(type=type(error).__name__, error=str(error)))
    for row in output['pages']:
        row.pop('security_row_counts', None)
    output['pages'].sort(key=lambda row: (row['date'], row['table'], row['path']))
    output.update(wall_seconds=time.perf_counter()-started, cpu_seconds=time.process_time()-cpu,
        retained_bytes=sum(row['bytes'] for row in output['pages']),
        restored_files_removed=sum(row['cleanup'] is not None for row in output['pages']),
        hot_recovery_remaining=[str(p) for p in (HOT / 'restored').glob('*')] if (HOT / 'restored').exists() else [])
    save(args.output, output)
    print(json.dumps({k:output[k] for k in ('status', 'wall_seconds', 'cpu_seconds', 'restored_files_removed')}, ensure_ascii=False), flush=True)
    return 2 if output['status'] == 'cache_integrity_failed' else 0


if __name__ == '__main__':
    raise SystemExit(main())
