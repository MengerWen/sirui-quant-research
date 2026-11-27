"""Stream verified historical Stage 1 projections over SSH into local scratch.

Run on the workstation. The embedded reader uses the installed account MinIO
client and Arrow, runs with one CPU and creates no server files. All research
statistics are computed locally by the C++ stage.
"""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import hashlib
import io
import json
from pathlib import Path
import shlex
import struct
import subprocess
import sys
import time


START, END = '2024-07-01', '2026-10-30'
ROOT = Path(__file__).resolve().parents[1]
BANK = 'published/szse-model328-factor-bank/szse-incremental-completion-20261101/'
REF = 'published/factor-candidates-reference/fc-batch1a-rq-20261102-r01/'
AUCTION = 'factor-candidates/batch3a/fc-batch3a-20261105-r01/runs/full-r15-r02/'
REF_SHA = '1abaae96ad2a2d604b84801a0468b77ceade80d0e4df2ce559534137ebdcc0db'
META = {
    'wangly': {
        'factors': (BANK + 'result-collection-final.json', '3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6'),
        'labels': ('szse344-quotes-v3-20261104-01a1a0ce/collection.json', '75d55670c8f2feaea7e0a1f9a8b3b3df6deb96c7beb6b200bba9bc58e39941e5'),
        'load': ('szse-full683-20261124/complete.json', '97db72f73ff37f85aeeab4c0bbc5403b742c358b7e6f2c3555463d0359732cbb'),
        'auction': (AUCTION + 'values/manifest.json', '06448178f38c9eb5845c53df5f634d971f808a29953565cecb041958935e3465'),
        'l1': ('factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs/manifest.json', 'ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a'),
        'industry': ('imported/wenjie/factor-candidates-reference/fc-batch1a-rq-20261102-r01/manifest.json', REF_SHA),
    },
    'wenjie': {
        'factors': ('sse-latest-20261103-01a19eb6/collections/2026-10-30/collection.json', 'cbb07fd89a3a3a6c451bd81c34cf4834ad670cb688c07acdb7d86595b1cbd158'),
        'labels': ('sse340-20261108-01a1bb92/labels/collection.json', '3233be64d5542a4e4e72617aff6fafa771269aa0907055834e927d9f182552c1'),
        'industry': (REF + 'manifest.json', REF_SHA),
    },
}
REGISTRY = {
    'wangly': ('2026-11-08-model-szse344', 'f321b99d03d16b509b833c393ef64957b60da0c6ce78cf9f4ff8726a9c55810c'),
    'wenjie': ('2026-11-09-model-sse340', '9adb0fe811eb11590ff49e3ed26741ecc09b8e00f4aa6cbf1a654c3e0fcd42be'),
}
# Both sides are projected exactly as signed. f70 and f72 are event-alignment
# and aggressiveness proxies, with no volume unit implied.
PEERS = ('f02_', 'f04_', 'f54_', 'f55_', 'f56_', 'f57_', 'f60_', 'f61_', 'f66_',
         'f70_', 'f71_', 'f72_', 'f106_', 'f114_', 'f115_')
LOAD_CUTS = ('09:30', '09:31', '09:32', '09:33', '09:34', '09:35', '11:25', '11:30',
             '13:00', '13:05', '14:52', '14:57')
LABEL_FIELDS = ('date', 'code', 'selection_eligible', 'mid_return', 'raw_return')
WINDOW_FIELDS = ('code', 'window', 'bid_mean', 'ask_mean', 'window_seconds', 'no_bid_seconds',
                 'no_ask_seconds', 'uncovered_seconds', 'missing_quote', 'snapshot_count')


def sha(blob):
    return hashlib.sha256(blob).hexdigest()


def bound(blob, digest):
    if sha(blob) != digest:
        raise ValueError('signed content SHA-256 differs')
    return json.loads(blob)


def safe_date(value):
    if date.fromisoformat(value).isoformat() != value or not '2024-05-01' <= value <= END:
        raise ValueError(f'date outside authorized window and prewarm: {value}')
    return value


def projection_worker(account):
    """Server read-only projection. Uses inherited account-native S3 signing."""
    import os
    import resource
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    import zstandard
    from cleanup_s3_retired_trials import client

    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    if os.nice(0) != 19 or len(os.sched_getaffinity(0)) != 1:
        raise ValueError('projection process exceeds CPU admission')
    objects = client(account)
    mount = f'/home/{account}/hdd-store/'
    config = json.load(sys.stdin)
    maximum = 256 << 20

    def read(path, expected=None):
        if not path.startswith(mount + 'outputs/sirui/') or '..' in path.split('/'):
            raise ValueError('source path outside frozen account output')
        with objects.request('GET', '/' + account + '/' + path[len(mount):]) as response:
            blob = response.read(maximum + 1)
        if len(blob) > maximum or (expected and sha(blob) != expected):
            raise ValueError(f'object bound or SHA differs: {path}')
        return blob

    def frame(record, columns=None):
        parcel = pq.ParquetFile(io.BytesIO(read(record['path'], record['sha256'])))
        wanted = list(columns) if columns else None
        return parcel.read(columns=wanted, use_threads=False)

    def output(name, table, ordinal_only):
        buf = io.BytesIO()
        if ordinal_only:
            encoding = {k: 'DELTA_BINARY_PACKED' for k in table.column_names if k not in ('date', 'code')}
            pq.write_table(table, buf, compression='zstd', compression_level=3,
                           use_dictionary=False, column_encoding=encoding)
        else:
            pq.write_table(table, buf, compression='zstd', compression_level=1)
        blob = buf.getvalue()
        header = json.dumps(dict(name=name, rows=len(table), sha256=sha(blob))).encode()
        sys.stdout.buffer.write(struct.pack('<II', len(header), len(blob)) + header + blob)
        sys.stdout.buffer.flush()

    def factors(job):
        day = safe_date(job['date'])
        path = f"{job['root']}/day_receipts/{day}/model328/"
        marker = json.loads(read(path + 'COMMIT.json'))
        receipt = bound(read(path + 'receipt.json'), marker['receipt_sha256'])
        if (receipt['date'] != day or receipt['status'] != 'accepted'
                or marker['run_identity_sha256'] != job['identity']
                or receipt['run_identity_sha256'] != job['identity']
                or not receipt['business_correctness_passed'] or not receipt['resource_passed']):
            raise ValueError(f'factor acceptance differs: {day}')
        record, = [r for r in receipt['artifacts'] if r['role'] == 'panel']
        selected = frame(record, ['date', 'code', *job['columns']])
        codes = selected['code'].to_pylist()
        if sha(json.dumps(sorted(codes), ensure_ascii=True, separators=(',', ':')).encode()) != receipt['stock_keys_sha256']:
            raise ValueError(f'factor stock identity differs: {day}')
        if job.get('ordinal_only'):
            # Preserve every strict order, tie and null at 16 bits per cell.
            # The workstation still computes the paired ranks and statistics.
            columns = {k: selected[k] for k in ('date', 'code')}
            for k in job['columns']:
                values = selected[k].to_numpy()
                valid = np.isfinite(values)
                encoded = np.zeros(len(values), dtype=np.uint16)
                _, order = np.unique(values[valid], return_inverse=True)
                encoded[valid] = order.astype(np.uint16)
                columns[k] = pa.array(encoded, mask=~valid)
            return pa.table(columns)
        return selected

    def predictions(job):
        is_oof = job['stage'] == 'oof'
        frames = []
        for row in job['records']:
            current = frame(row, ['date', 'code', 'score' if is_oof else 'ensemble'])
            if frames and not current.select(['date', 'code']).equals(frames[0].select(['date', 'code'])):
                # Arrow dictionary layout can differ while logical values match.
                if not all(pc.cast(current[k], pa.string()).equals(pc.cast(frames[0][k], pa.string()))
                           for k in ('date', 'code')):
                    raise ValueError('B0 prediction stock-date order differs')
            values = current.column(2).to_numpy()
            if values.dtype != (np.float32 if is_oof else np.float64) or not np.isfinite(values).all():
                raise ValueError('B0 prediction type or validity differs')
            frames.append(current)
        first = frames[0]
        if is_oof:
            average = np.mean([f.column(2).to_numpy() for f in frames], axis=0, dtype=np.float64)
            return first.select(['date', 'code']).append_column('ensemble', pa.array(average))
        return first

    def workload(job):
        day = safe_date(job['date'])
        record = job['record']
        compressed = read(f"{record['root']}/daily/{day}.jsonl.zst", record['result_sha256'])
        rows = []
        with zstandard.ZstdDecompressor().stream_reader(io.BytesIO(compressed)) as unpacked:
            lines = io.BufferedReader(unpacked)
            for line in lines:
                document = json.loads(line)
                if 'date' in document and document['date'] != day:
                    raise ValueError(f'workload date differs: {day}')
                for row in document.get('stocks', [document]):
                    if row.get('status') != 'observed' or not row.get('counts'):
                        continue
                    fields = {'date': day, 'code': str(row['code'])}
                    for cut, index in job['cuts'].items():
                        for metric, count in zip(('order', 'trade', 'cancel', 'cancel_submit_1s'),
                                                 row['counts'][index], strict=True):
                            fields[f'{metric}_{cut}'] = count
                    rows.append(fields)
        if not rows:
            raise ValueError(f'no workload rows: {day}')
        return pa.Table.from_pylist(rows)

    for job in config['jobs']:
        if 'columns' in job:
            job['columns'] = config['column_sets'][job['columns']]
        kind = job['kind']
        if kind == 'factors':
            table = factors(job)
        elif kind == 'predictions':
            table = predictions(job)
        elif kind == 'load':
            table = workload(job)
        else:
            table = frame(job['record'], job.get('columns'))
            if job.get('min_date'):
                values = pc.cast(table['date'], pa.string())
                valid = pc.and_(pc.greater_equal(values, job['min_date']), pc.less_equal(values, END))
                table = table.filter(valid)
        output(job['name'], table, job.get('ordinal_only', False))
    print(f'remote_maxrss_kib={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}', file=sys.stderr)


def remote(account, command):
    return ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', f'sirui-server-{account}', command]


def metadata(account, scratch):
    docs = {}
    for key, (path, digest) in META[account].items():
        target = scratch / f'{account}-{key}.json'
        if not target.exists():
            alias = 'sirui-wangly' if account == 'wangly' else 'usage'
            blob = subprocess.check_output(remote(account, 'nice -n 19 mc cat ' + shlex.quote(
                f'{alias}/{account}/outputs/sirui/{path}')))
            bound(blob, digest)
            target.write_bytes(blob)
        docs[key] = bound(target.read_bytes(), digest)
    name, digest = REGISTRY[account]
    registry = (ROOT / 'reports/2026-11' / f'{name}-baseline-registration.json').read_bytes()
    docs['registry'] = bound(registry if sha(registry) == digest else registry.replace(b'\r\n', b'\n'), digest)
    return docs


def jobs(account, docs, *, sample=False, all_peers=False):
    f, label, industry = (docs[x] for x in ('factors', 'labels', 'industry'))
    dates = [d for d in f['dates'] if START <= d <= END]
    if len(dates) != 566 or dates != [d for d in label['dates'] if START <= d <= END]:
        raise ValueError('frozen market calendar differs')
    warm = f['dates'][f['dates'].index(START) - 20:f['dates'].index(START)]
    for day in warm + dates:
        safe_date(day)
    if sample:
        warm, dates = warm[-1:], dates[:1]
    prefix = 'sz' if account == 'wangly' else 'sh'
    prefix_path = f'/home/{account}/hdd-store/outputs/sirui/'
    out = []

    def add(kind, key, **fields):
        out.append(dict(kind=kind, name=f'{prefix}-{kind}-{key}', **fields))

    if not all_peers:
        registry = docs['registry']
        for horizon in ('morning', 'close'):
            for stage in ('oof', 'seen', 'unseen'):
                records = [r for r in registry['objects'] if r.get('horizon') == horizon and (
                    stage == 'oof' and r['kind'] == 'oof_prediction' or
                    stage != 'oof' and r['kind'] == 'test_prediction' and r['id'] in (stage, f'{horizon}-{stage}'))]
                if len(records) != (25 if stage == 'oof' else 1) or len({r['id'] for r in records}) != len(records):
                    raise ValueError('frozen B0 member identity differs')
                if not sample:
                    add('predictions', f'{horizon}-{stage}', stage=stage, records=records)
        stamps = {r['snapshot_date']: r for r in industry['files'] if r['kind'] == 'industry'}
        selected = {max(s for s in stamps if s < (date.fromisoformat(d) - timedelta(days=1)).isoformat())
                    for d in dates}
        industry_root = prefix_path + META[account]['industry'][0].rsplit('/', 1)[0]
        for stamp in sorted(selected):
            row = stamps[stamp]
            add('industry', stamp, record=dict(row, path=industry_root + '/' + row['path']),
                columns=['code', 'industry', 'mode'])
        if account == 'wangly':
            for r in docs['l1']['files']:
                if warm[0][:7] <= r['month'] <= dates[-1][:7]:
                    add('l1', r['month'], record=r, columns=['date', 'code', 'market', 'open', 'high', 'low',
                        'close', 'prev_close', 'volume', 'limit_up', 'limit_down'], min_date=warm[0])
            for market in ('sse', 'szse'):
                for r in docs['auction']['files']:
                    if Path(r['path']).stem in {f'{market}-{d[:4]}' for d in dates}:
                        add('auction', Path(r['path']).stem, record=r, min_date=dates[0],
                            columns=['date', 'code', f'fc__auction_imbalance_001_01__mkt_{market}'])

    banks = {d: r for r in f['banks'] for d in r['dates']}
    labels = {r['date']: r['artifacts'] for r in label['days']}
    columns = [c for c in f['columns'] if all_peers != c.removeprefix('old__').startswith(PEERS)]
    for day in dates if all_peers else warm + dates:
        bank = banks[day]
        add('factors', day, date=day, root=bank['root'], identity=bank['identity_sha256'], columns=columns,
            ordinal_only=all_peers)
        if all_peers:
            out[-1]['name'] = f'{prefix}-wide-{day}'
            continue
        if day in dates:
            for horizon in ('morning', 'close'):
                add(horizon, day, record=labels[day][horizon], columns=LABEL_FIELDS)
            add('windows', day, record=labels[day]['windows'], columns=WINDOW_FIELDS)
        if account == 'wangly' and day >= warm[-1]:
            workload = docs['load']
            add('load', day, date=day, record=workload['accepted'][day],
                cuts={c.replace(':', ''): workload['cutoffs'].index(c) for c in LOAD_CUTS})
    return out


def run_jobs(account, scratch, pending):
    todo = [job for job in pending if not (scratch / (job['name'] + '.parquet')).exists()]
    if not todo:
        return
    column_ids = {}
    wire_jobs = []
    for job in todo:
        entry = dict(job)
        if 'columns' in entry:
            key = tuple(entry['columns'])
            entry['columns'] = column_ids.setdefault(key, len(column_ids))
        wire_jobs.append(entry)
    request = json.dumps(dict(jobs=wire_jobs, column_sets=list(column_ids))).encode()
    # Transfer the read-only projection expression on stdin-free command text.
    # The checked-out server utility remains the native signing implementation.
    source = Path(__file__).read_text(encoding='utf-8')
    expression = source + f'\nprojection_worker({account!r})'
    payload = base64.b64encode(expression.encode()).decode()
    execute = ('import base64; __file__="stage1_eclock_sources.py"; '
               f'exec(base64.b64decode({payload!r}))')
    interpreter = ('/home/wenjie/hdd-store/.venvs/sirui/bin/python' if account == 'wenjie' else
                   '/tmp/wangly-sirui-server-environment/ca84a8498b019bf0/venv/bin/python')
    command = ('cd ~/src/sirui-quant-research/scripts && ulimit -v 4000000 && '
               "core=$(awk '/^Cpus_allowed_list:/ {print $2}' /proc/self/status) && "
               'exec nice -n 19 taskset -c "${core%%[-,]*}" env OMP_NUM_THREADS=1 '
               'OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1 '
               f'{interpreter} -c {shlex.quote(execute)}')
    def exact(stream, size):
        output = bytearray()
        while len(output) < size:
            blob = stream.read(size - len(output))
            if not blob:
                raise EOFError(f'short projection stream ({len(output)} of {size} bytes)')
            output.extend(blob)
        return bytes(output)

    # The reader consumes its entire request before streaming frames.
    command = command + ' --remote-reader'
    with subprocess.Popen(remote(account, command), stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        try:
            process.stdin.write(request)
            process.stdin.close()
            started = time.monotonic()
            for index, job in enumerate(todo, 1):
                hs, bs = struct.unpack('<II', exact(process.stdout, 8))
                if not 0 < hs < 4096 or not 0 < bs <= 128 << 20:
                    raise ValueError('invalid projection frame size')
                header = json.loads(exact(process.stdout, hs))
                blob = exact(process.stdout, bs)
                if header['name'] != job['name'] or header['sha256'] != sha(blob):
                    raise ValueError('projection frame identity differs')
                target = scratch / (job['name'] + '.parquet')
                temporary = target.with_suffix('.partial')
                temporary.write_bytes(blob)
                temporary.replace(target)
                if index % 75 == 0 or index == len(todo):
                    print(f'{account} {index}/{len(todo)} {job["name"]} {time.monotonic()-started:.1f}s', flush=True)
            if process.wait():
                raise RuntimeError(f'{account} projection exited {process.returncode}')
        finally:
            if process.poll() is None:
                process.terminate()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scratch', type=Path)
    parser.add_argument('--sample', action='store_true')
    parser.add_argument('--all-peers', action='store_true')
    parser.add_argument('--account', choices=META)
    args = parser.parse_args()
    args.scratch.mkdir(parents=True, exist_ok=True)
    accounts = [args.account] if args.account else list(META)

    def process(account):
        docs = metadata(account, args.scratch)
        run_jobs(account, args.scratch, jobs(account, docs, sample=args.sample, all_peers=args.all_peers))

    with ThreadPoolExecutor(max_workers=len(accounts)) as pool:
        list(pool.map(process, accounts))


if __name__ == '__main__' and '--remote-reader' not in sys.argv:
    main()
