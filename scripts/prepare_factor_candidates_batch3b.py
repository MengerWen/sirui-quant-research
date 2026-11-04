"""Export signed PIT membership and public calendar metadata without new data queries."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

import check_factor_candidates_batch3b as prior
import run_factor_candidates_batch1a as base
from algobench.formal_model328_manifest import content_hash
from algobench.read_cache import set_read_cache_policy, release_read_cache, sha256_file

RAW_MANIFEST_SHA = 'ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a'
CALENDAR_SHA = '0c589f6cd9036f9d3f82389520f4ba5867366ebfbe28c0776ff118ca4b235066'
COLUMNS = ['date', 'code', 'listed_date', 'de_listed_date']


def metadata(raw, days, public_calendar):
    import pandas as pd
    if len(days) != len(set(days)) or days != sorted(days) or not set(days) <= set(public_calendar):
        raise ValueError('research calendar differs from public calendar')
    pool = base.lifecycle_grid(raw[COLUMNS], days)
    pool = pool.loc[pool.pool, ['date', 'code']]
    if pool.duplicated(['date', 'code']).any():
        raise ValueError('duplicate PIT pool identity')
    last = {}
    for day in public_calendar:
        if '2023-06' <= day[:7] <= '2026-08':
            last[day[:7]] = day
    if len(last) != 39 or last.get('2023-06') != '2023-06-30':
        raise ValueError('39 required month ends are missing')
    formal = pool.loc[pool.date.ge('2024-01-02')]
    codes = sorted(pool.code.unique())
    return dict(days=days, public_calendar=public_calendar, month_ends=list(last.values()),
        announcement_codes=[c + ('.XSHG' if c.startswith('6') else '.XSHE') for c in codes],
        company_counts={str(d): int(n) for d, n in pool.groupby('date').size().items()},
        pool_keys_sha256={str(d): content_hash(sorted(g.code)) for d, g in pool.groupby('date')},
        formal_days=formal.date.nunique(), formal_rows=len(formal),
        code_count=len(codes), pool_rows=len(pool),
        calendar_sha256=content_hash(public_calendar), research_calendar_sha256=content_hash(days))


def run(args):
    import pandas as pd
    import pyarrow as pa
    prior.admit('wangly', args.revision)
    group = Path('/proc/self/cgroup').read_text().strip().split(':')[-1]
    memory = (Path('/sys/fs/cgroup')/group.lstrip('/')/'memory.max').read_text().strip()
    if memory == 'max' or int(memory) > 8 << 30:
        raise ValueError('metadata export requires an at-most-8GiB memory guard')
    if args.output.exists():
        raise ValueError('metadata output already exists')
    set_read_cache_policy(drop_cache=True)
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    wall, cpu = time.perf_counter(), time.process_time()
    source = Path('/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs/manifest.json')
    if sha256_file(source) != RAW_MANIFEST_SHA:
        raise ValueError('signed raw input manifest differs')
    manifest = json.loads(source.read_text())
    release_read_cache(source)
    if not manifest['complete']:
        raise ValueError('raw input stage is incomplete')
    calendar_path = base.REPO/'research/factor-candidates/reviews/2026-11-02-round7-checks.json'
    public_calendar = json.loads(calendar_path.read_text())['B3']['calendar']
    release_read_cache(calendar_path)
    if content_hash(public_calendar) != CALENDAR_SHA:
        raise ValueError('public trading calendar differs')
    parts = []
    for row in manifest['files']:
        prior.admit('wangly', args.revision)
        frame = base.read_checked(row)
        parts.append(frame[COLUMNS].copy())
        del frame
        release_read_cache(row['path'])
    result = metadata(pd.concat(parts, ignore_index=True), manifest['days'], public_calendar)
    if result['formal_days'] != 683 or result['formal_rows'] != 3517578 or len(result['days']) != 764:
        raise ValueError('metadata pool counts differ from signed 1a/1c acceptance')
    result.update(complete=True, purpose='announcement universe and denominator; public weight-month calendar',
        account='wangly', revision=args.revision, source_manifest_sha256=RAW_MANIFEST_SHA,
        source_parts=[dict(path=r['path'], sha256=r['sha256'], bytes=r['bytes']) for r in manifest['files']],
        cpu_seconds=time.process_time()-cpu, wall_seconds=time.perf_counter()-wall,
        completed_at=prior.moment().isoformat(), new_queries=0, new_rqdata_calls=0)
    prior.write(args.output, result)
    release_read_cache(args.output)
    print(json.dumps(dict(path=str(args.output), sha256=sha256_file(args.output),
        bytes=args.output.stat().st_size, formal_rows=result['formal_rows'],
        code_count=result['code_count'], wall_seconds=result['wall_seconds']), ensure_ascii=False))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--revision', required=True)
    p.add_argument('--output', type=Path, required=True)
    run(p.parse_args())
