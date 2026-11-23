"""Run and time first-pass SZSE workload receipts with bounded date concurrency."""
from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

from algobench.artifact_io import ObjectPublication
from snapshot.account_sql import account_sql_limit, query_slot
from snapshot.io import wait_for_doris_window


METRICS = ['order', 'trade', 'cancel', 'cancel_submit_1s']
MINUTES = [*range(570, 601), *range(605, 691, 5), *range(780, 881, 5),
           *range(881, 898), 900]
CUTOFFS = [f'{minute // 60:02d}:{minute % 60:02d}' for minute in MINUTES]
MAX_OBJECT_BYTES = 6 * 1024**2
MAX_RAW_RECEIPT_BYTES = 16 * 1024**2


def encode(value):
    return json.dumps(value, separators=(',', ':'), sort_keys=True).encode()


def sha256(value):
    return hashlib.sha256(value).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_references(path):
    references = json.loads(path.read_bytes()) if path else {}
    require(isinstance(references, dict), 'reference manifest must map dates to science SHA-256 digests')
    for day, digest in references.items():
        require(date.fromisoformat(day).isoformat() == day and isinstance(digest, str)
                and re.fullmatch(r'[0-9a-f]{64}', digest), f'{day} invalid reference date or science SHA-256')
    return references


def emit(event, **fields):
    print(json.dumps(dict(event=event, **fields), separators=(',', ':')), flush=True)


def capture_inputs(calendar, publication, root, hot):
    start = time.monotonic()
    lines = calendar.read_bytes()
    days = lines.decode('ascii').splitlines()
    require(days == sorted(set(days)) and all(date.fromisoformat(d).isoformat() == d for d in days),
            'calendar requires sorted unique ISO dates')
    pattern = re.compile(r'[03][0-9]{5}')
    picks, counts = {}, {}
    for day in days:
        sql = f"SELECT code, num_trades FROM l1.daily_bar WHERE date = '{day}' AND exchange = 'XSHE';"
        with query_slot():
            wait_for_doris_window()
            rows = subprocess.check_output(['mysql', '--login-path=' + os.environ['SIRUI_DB_LOGIN_PATH'],
                                            '--batch', '--raw', '--skip-column-names', '-e', sql],
                                           text=True, timeout=30)
        daily_counts = {}
        for row in rows.splitlines():
            code, count = row.split('\t')
            if pattern.fullmatch(code):
                trades = 0 if count in ('NULL', '\\N') else int(count)
                require(code not in daily_counts and 0 <= trades <= 2**32 - 1, f'{day} invalid L1 count')
                daily_counts[code] = trades
        require(bool(daily_counts), f'{day} empty L1 stock pool')
        picks[day] = sorted(daily_counts)
        counts[day] = daily_counts
    sources = {}
    for name, dataset in (('campaign-picks', picks), ('campaign-l1-trades', counts)):
        raw = encode(dataset)
        packed = hot / f'{name}.json.zst'
        target = root / 'inputs' / packed.name
        try:
            with packed.open('xb') as output:
                subprocess.run(['zstd', '-1', '-qc'], input=raw, stdout=output, check=True, timeout=30)
            size = packed.stat().st_size
            require(size <= MAX_OBJECT_BYTES, 'frozen input object exceeds staging limit')
            require(subprocess.check_output(['zstd', '-qdc', packed], timeout=30) == raw,
                    'frozen input compression round trip differs')
            digest = sha256(packed.read_bytes())
            publication.upload(packed, target)
            require(publication.readback_sha256(target) == digest, 'frozen input readback differs')
        finally:
            packed.unlink(missing_ok=True)
        sources[name] = dict(path=str(target), sha256=digest, uncompressed_sha256=sha256(raw), bytes=size)
    return dict(coverage_date_lines_sha256=sha256(('\n'.join(days) + '\n').encode()), dates=len(days),
                actual_eligible_stock_days=sum(map(len, picks.values())), sources=sources,
                total_wall_seconds=time.monotonic() - start)


def read_inputs(path, publication, hot):
    identity = json.loads(path.read_bytes())
    return unpack_inputs(identity, publication, hot)


def unpack_inputs(identity, publication, hot):
    data = []
    for source_name in ('campaign-picks', 'campaign-l1-trades'):
        source = identity['sources'][source_name]
        packed = hot / f'{source_name}.json.zst'
        publication.stage_verified(source['path'], packed, expected_sha256=source['sha256'],
                                   maximum_bytes=MAX_OBJECT_BYTES)
        try:
            raw = subprocess.check_output(['zstd', '-qdc', packed], timeout=30)
            require(sha256(raw) == source['uncompressed_sha256'], 'frozen input content SHA differs')
            data.append(json.loads(raw))
        finally:
            packed.unlink()
    picks, counts = data
    days = sorted(picks)
    require(len(days) == identity['dates'] and set(days) == set(counts), 'frozen dates differ')
    require(sha256(('\n'.join(days) + '\n').encode()) == identity['coverage_date_lines_sha256'],
            'frozen calendar SHA differs')
    for day in days:
        require(picks[day] == sorted(counts[day]), f'{day} frozen stock coverage differs')
    require(sum(map(len, picks.values())) == identity['actual_eligible_stock_days'], 'frozen stock total differs')
    return identity, picks, counts


def validate(raw, day, codes, counts, run, l1_sha):
    require(len(raw) <= MAX_RAW_RECEIPT_BYTES, f'{day} receipt exceeds buffer budget')
    header, result = map(json.loads, raw.splitlines())
    require(header['revision'] == run['revision'] and header['library_sha256'] == run['library_sha256']
            and header['prepared_mysql_sha256'] == run['prepared_mysql_sha256']
            and header['query_workers'] == run['query_workers'] and header['stock_workers'] == run['stock_workers']
            and header['l1_trade_counts_sha256'] == l1_sha and header['cutoffs'] == CUTOFFS
            and header['metrics'] == METRICS, f'{day} collection identity or cutoff contract differs')
    require(result['date'] == day and [stock['code'] for stock in result['stocks']] == codes,
            f'{day} result stock coverage differs')
    queries = result['queries']
    require(queries['max_completed_query_rows'] <= 1_000_000
            and queries['max_completed_query_bytes'] <= 64 * 1024**2, f'{day} query cap exceeded')
    rows, missing, missing_with_l1 = 0, 0, []
    curve = [[0] * len(METRICS) for _ in CUTOFFS]
    for stock in result['stocks']:
        if stock['status'] == 'missing_all_tables':
            missing += 1
            code = stock['code']
            if counts[code]:
                missing_with_l1.append(code)
            continue
        prefix = stock['counts']
        tables = stock['table_rows']
        require(stock['status'] == 'observed' and stock['input_rows'] == sum(tables.values())
                and len(prefix) == len(CUTOFFS), f'{day} invalid result for {stock["code"]}')
        rows += stock['input_rows']
        previous = (0, 0, 0, 0)
        for totals, current in zip(curve, prefix, strict=True):
            for index, (left, right) in enumerate(zip(previous, current, strict=True)):
                if type(right) is not int or right < left:
                    raise ValueError(f'{day} invalid cutoff count for {stock["code"]}')
                totals[index] += right
            previous = current
    require(rows == queries['retained_rows'], f'{day} stock and query row counts differ')
    scientific = [{key: value for key, value in stock.items() if key != 'native_seconds'}
                  for stock in result['stocks']]
    return dict(date=day, stocks=len(codes), missing=missing, missing_with_l1=missing_with_l1,
                rows=rows, curve=curve, science_sha256=sha256(encode(scientific)), queries=queries,
                cpu_seconds=result['cpu_seconds'], receipt_sha256=sha256(raw))


def upload_json(publication, value, file, target):
    raw = encode(value)
    file.write_bytes(raw)
    try:
        publication.upload(file, target)
        require(publication.readback_sha256(target) == sha256(raw), f'control object readback differs: {target}')
    finally:
        file.unlink()


def collect(day, codes, counts, hot, binary_dir, run):
    picks = hot / f'{day}-picks.json'
    hints = hot / f'{day}-counts.json'
    raw_hints = encode({day: counts})
    picks.write_bytes(encode({day: codes}))
    hints.write_bytes(raw_hints)
    start = time.monotonic()
    try:
        raw = subprocess.check_output([
            binary_dir / 'collect_szse_intraday_workload', '--library', binary_dir / 'libszse_intraday_counts.so',
            '--picks', picks, '--prepared-mysql', binary_dir / 'doris_prepared_mysql', '--l1-trade-counts', hints,
            '--query-workers', str(run['query_workers']), '--stock-workers', str(run['stock_workers']),
        ], timeout=240)
    finally:
        picks.unlink()
        hints.unlink()
    receipt = validate(raw, day, codes, counts, run, sha256(raw_hints))
    receipt.update(collect_wall=time.monotonic() - start, l1_sha256=sha256(raw_hints),
                   picks_sha256=sha256(encode({day: codes})))
    return raw, receipt


def publish(raw, receipt, publication, root, hot, run_sha):
    day = receipt['date']
    start = time.monotonic()
    packed = hot / f'{day}.jsonl.zst'
    target = root / 'daily' / packed.name
    try:
        with packed.open('xb') as output:
            subprocess.run(['zstd', '-1', '-qc'], input=raw, stdout=output, check=True, timeout=30)
        size = packed.stat().st_size
        require(size <= MAX_OBJECT_BYTES, f'{day} compressed max size exceeded')
        require(subprocess.check_output(['zstd', '-qdc', packed], timeout=30) == raw,
                f'{day} compression round trip differs')
        digest = sha256(packed.read_bytes())
        publication.upload(packed, target)
        require(publication.readback_sha256(target) == digest, f'{day} result content readback differs')
    finally:
        packed.unlink(missing_ok=True)
    receipt.update(result_bytes=size, result_sha256=digest, publication_wall=time.monotonic() - start,
                   run_sha256=run_sha)
    upload_json(publication, receipt, hot / f'{day}.json', root / 'accepted' / f'{day}.json')
    return receipt


def restore(day, run_sha, publication, root):
    receipt = publication.read_json(root / 'accepted' / f'{day}.json')
    require(receipt['date'] == day and receipt['run_sha256'] == run_sha,
            f'{day} persisted receipt belongs to a different run')
    digest = publication.readback_sha256(root / 'daily' / f'{day}.jsonl.zst')
    require(receipt['result_sha256'] == digest, f'{day} persisted object SHA differs')
    return receipt


def campaign(args):
    start = time.monotonic()
    root, hot, binary_dir = args.output, args.hot, args.binary_dir.resolve()
    references = load_references(args.references)
    publication = ObjectPublication.for_path(root)
    require(publication is not None, 'campaign requires canonical object storage')
    require(account_sql_limit() == args.account_slots, 'account SQL slot count differs')
    if not args.resume:
        require(not publication.directory_has_entries(root), 'fresh run requires a new prefix')
    hot.mkdir(mode=0o700, parents=False, exist_ok=False)
    if args.fresh_calendar:
        require(not args.resume, 'recovery uses the persisted input identity')
        frozen = capture_inputs(args.fresh_calendar, publication, root, hot)
        upload_json(publication, frozen, hot / 'input.json', root / 'inputs' / 'input.json')
        identity, picks, counts = unpack_inputs(frozen, publication, hot)
    elif args.input_identity:
        identity, picks, counts = read_inputs(args.input_identity, publication, hot)
    else:
        require(args.resume, 'fresh run requires an input source')
        frozen = publication.read_json(root / 'inputs' / 'input.json')
        identity, picks, counts = unpack_inputs(frozen, publication, hot)
    weights = {day: sum(values.values()) for day, values in counts.items()}
    dates = args.days or sorted(picks, key=lambda day: (-weights[day], day))
    require(len(set(dates)) == len(dates) and set(dates) <= picks.keys(), 'requested dates differ')
    require(references.keys() <= picks.keys(), 'reference dates outside the frozen calendar')
    run = dict(revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
               library_sha256=sha256((binary_dir / 'libszse_intraday_counts.so').read_bytes()),
               prepared_mysql_sha256=sha256((binary_dir / 'doris_prepared_mysql').read_bytes()),
               collector_sha256=sha256((binary_dir / 'collect_szse_intraday_workload').read_bytes()),
               launcher_sha256=sha256(Path(__file__).read_bytes()), input_sha256=sha256(encode(identity)),
               dates=dates, account_slots=args.account_slots, query_workers=args.query_workers,
               stock_workers=args.stock_workers, lanes=args.lanes, cutoffs=CUTOFFS,
               reference_sha256=sha256(encode(references)))
    run_sha = sha256(encode(run))
    existing = publication.read_json(root / 'run.json', optional=True)
    if args.resume:
        require(existing == run, 'persisted execution identity differs')
        accepted = {p.stem for p in publication.json_paths(root / 'accepted')}
        require(accepted <= set(dates), 'persisted dates outside the run')
    else:
        require(existing is None, 'run control object unexpectedly exists')
        upload_json(publication, run, hot / 'run.json', root / 'run.json')
        accepted = set()
    completed = {}
    if accepted:
        with ThreadPoolExecutor(max_workers=args.lanes) as readers:
            for receipt in readers.map(lambda day: restore(day, run_sha, publication, root), sorted(accepted)):
                completed[receipt['date']] = receipt
    require(account_sql_limit() == args.account_slots, 'account SQL slots changed during campaign preparation')
    emit('start', restored=len(completed), elapsed=time.monotonic() - start, output=str(root), run_sha256=run_sha)

    changed_slots = None
    with ThreadPoolExecutor(max_workers=args.lanes) as collection, \
            ThreadPoolExecutor(max_workers=2) as publishing:
        pending = iter(day for day in dates if day not in completed)
        reads, writes = {}, {}
        def fill():
            while len(reads) < args.lanes and len(reads) + len(writes) < args.lanes + 2:
                day = next(pending, None)
                if day is None:
                    return
                reads[collection.submit(collect, day, picks[day], counts[day], hot, binary_dir, run)] = day
        fill()
        while reads or writes:
            ready, _ = wait((*reads, *writes), timeout=5, return_when=FIRST_COMPLETED)
            if changed_slots is None:
                observed = account_sql_limit()
                if observed != args.account_slots:
                    changed_slots = observed
                    emit('account_slots_changed', expected=args.account_slots, observed=observed,
                         completed=len(completed), elapsed=time.monotonic() - start)
            for future in ready:
                if future in reads:
                    day = reads.pop(future)
                    raw, receipt = future.result()
                    if day in references:
                        current = receipt['science_sha256']
                        expected = references[day]
                        require(current == expected, f'{day} science SHA {current} differs from reference {expected}')
                    writes[publishing.submit(publish, raw, receipt, publication, root, hot, run_sha)] = day
                    del raw
                else:
                    day = writes.pop(future)
                    receipt = completed[day] = future.result()
                    emit('accepted', date=day, completed=len(completed), elapsed=time.monotonic() - start,
                         rows=receipt['rows'], queries=receipt['queries']['query_count'],
                         collect_wall=receipt['collect_wall'], publication_wall=receipt['publication_wall'],
                         l1_trades=weights[day], result_bytes=receipt['result_bytes'])
            if changed_slots is None:
                fill()

    require(changed_slots is None, 'account SQL slot count changed during timed collection')
    require(completed.keys() == set(dates), 'complete receipt set differs')
    rows, size, stock_days = (sum(r[key] for r in completed.values()) for key in ('rows', 'result_bytes', 'stocks'))
    curve = [[sum(r['curve'][t][m] for r in completed.values()) for m in range(len(METRICS))]
             for t in range(len(CUTOFFS))]
    summary = dict(run_sha256=run_sha, rows=rows, object_bytes=size, stock_days=stock_days, cutoffs=CUTOFFS,
                   metrics=METRICS, curve=curve, missing=sum(r['missing'] for r in completed.values()),
                   accepted={day: dict(result_sha256=r['result_sha256'], science_sha256=r['science_sha256'],
                                       missing_with_l1=r['missing_with_l1'], rows=r['rows'])
                             for day, r in sorted(completed.items())})
    if not args.resume or publication.read_json(root / 'complete.json', optional=True) != summary:
        upload_json(publication, summary, hot / 'complete.json', root / 'complete.json')
    emit('complete', output=str(root), elapsed=time.monotonic() - start, dates=len(completed),
         rows=rows, object_bytes=size, stock_days=stock_days, new_dates=len(completed) - len(accepted),
         initial_intake_wall=identity['total_wall_seconds'], intake_included=bool(args.fresh_calendar))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('binary-dir', 'output', 'hot'):
        parser.add_argument(f'--{name}', type=Path, required=True)
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--input-identity', type=Path)
    source.add_argument('--fresh-calendar', type=Path)
    parser.add_argument('--references', type=Path)
    parser.add_argument('--days', nargs='+')
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--lanes', type=int, choices=(1, 2, 3), default=2)
    parser.add_argument('--account-slots', type=int, choices=(3, 4, 5, 6, 7, 8), default=4)
    parser.add_argument('--stock-workers', type=int, choices=(2, 3, 4, 6), default=4)
    parser.add_argument('--query-workers', type=int, choices=(1, 2, 3), default=2)
    args = parser.parse_args()
    campaign(args)


if __name__ == '__main__':
    main()
