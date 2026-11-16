"""Resolve D24 candidate metadata and accepted object bindings."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, time
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
from tempfile import TemporaryDirectory
from time import perf_counter

import yaml

from validate_factor_candidates import CandidateLoader, load_catalog


ROOT = Path(__file__).resolve().parents[1]
REVIEW = Path('research/factor-candidates/reviews')
DECISION = Path('decisions/2026-11-09-szse344-factor-comparison.md')
BASE = ('batch1', 'batch1c', 'batch2', 'batch3a', 'batch3b', 'batch4a', 'batch4c')
REPLACEMENTS = (
    'batch1b_round18', 'batch1c_round10', 'batch2_round13', 'batch2_round14',
    'batch3a_round19', 'batch3b_round15', 'batch3b_round16', 'batch4c_round21',
)
EXCLUDED = (
    'VAR-ACTIVITY-GRAIN-001-06', 'VAR-REGIME-LISTINGAGE-001-02',
    'VAR-REGIME-RULESET-001-04', 'VAR-CLOSEAUC-RESID-002-04', 'VAR-CLOSEAUC-RESID-002-06',
)

# For other families the documented main measurement is first in variant order.
# These main series have a separate registered instrument or direction.
PRIMARY = {
    'FAM-BASIS-LEAD-002': ('01', '02', '03', '04'),
    'FAM-VOL-LIMITROOM-001': ('03', '04'),
    'FAM-FUTLEAD-DOMINANCE-001': ('01', '04'),
    'FAM-FUT-CURVESTATE-001': ('01', '04', '07', '10'),
    'FAM-FUT-OIMIGRATION-001': ('01', '05', '09', '13'),
}


def metadata(root=ROOT):
    decision = (root / DECISION).read_text(encoding='utf-8')
    group_rows = re.findall(r'^\| (G[1-6]) \| (.*?) \| (\d+) \| ([^|]+) \|$', decision, re.M)
    groups = {}
    for group, label, count, field in group_rows:
        names = ['FAM-' + name.strip() for name in field.split('、')]
        if len(set(names)) != int(count):
            raise ValueError(f'Invalid D24 mapping for {group}')
        groups[group] = dict(label=label, families=names)
    by_family = {f: group for group, entry in groups.items() for f in entry['families']}
    catalog = load_catalog(root / 'research/factor-candidates')
    computed = {f['family_id']: f for f in catalog.families if f['status'] == 'computed'}
    if len(groups) != 6 or len(by_family) != sum(len(g['families']) for g in groups.values()):
        raise ValueError('D24 family mapping is not unique')
    if set(computed) != set(by_family):
        raise ValueError(f'D24 mapping differs from computed families: {sorted(computed.keys() ^ by_family.keys())}')

    effective, registry = {}, {}
    for name in (*BASE, *REPLACEMENTS):
        path = Path(f'PLAN/factor_preregister_candidates_{name}_v1.yaml')
        raw = (root / path).read_bytes().replace(b'\r\n', b'\n')
        document = yaml.load(raw, Loader=CandidateLoader)
        rows = {r['variant_id']: r for r in document['records']}
        if len(rows) != len(document['records']):
            raise ValueError(f'Duplicate IDs in {path}')
        if name in BASE and rows.keys() & effective.keys():
            raise ValueError(f'Duplicate base IDs in {path}')
        if name in REPLACEMENTS and not rows.keys() <= effective.keys():
            raise ValueError(f'Replacement introduced IDs in {path}')
        registry[name] = dict(path=path.as_posix(), sha256=sha256(raw).hexdigest(),
                              version=document['registry_version'], count=len(rows))
        for vid, row in rows.items():
            effective[vid] = dict(row, registry=name)
    actual = {v['variant_id'] for f in computed.values() for v in f['variants'] if not v.get('dropped_reason')}
    declared = set(effective) - set(EXCLUDED)
    if actual != declared:
        raise ValueError(f'D24 IDs differ from active catalog: {sorted(actual ^ declared)}')
    excluded = {v['variant_id']: v['dropped_reason'] for f in computed.values()
                for v in f['variants'] if v['variant_id'] in EXCLUDED}

    rows = []
    for vid in sorted(declared, key=lambda v: (by_family[effective[v]['family_id']], v)):
        r = effective[vid]
        family, scope = r['family_id'], r['scope']
        categorical = r.get('categorical')
        method = ('frozen_native_categories' if categorical else 'broadcast_signed_value' if scope == 'market'
                  else 'robust_cross_section_threshold_6')
        column = r['shared_market_column'] if scope in ('market', 'industry') else r['market_columns']['szse']
        rows.append(dict(variant_id=vid, family_id=family, group=by_family[family], scope=scope,
                         column=column, aliases=r['market_columns'],
                         type='categorical' if categorical else 'continuous',
                         categorical=categorical, transform=method, batch=str(r['batch']),
                         computed_form=r['computed_form'], missing=r['missing_rules'],
                         registry=r['registry']))

    aliases = ('AUCTION-INSTABILITY', 'MARKET-ABSORB', 'GAP-REJECTION', 'AUCTION-IMBALANCE',
               'AUCTION-REVISION', 'CLOSE-CONCENTRATION', 'PREV-CLOSE', 'ETF-PRESSURE',
               'BREADTH-ONESIDED', 'LIQUIDITY-COMMON')
    short_pairs = zip(aliases, ('02', '03', '03', '05', '02', '02', '02', '02', '02', '02'), strict=True)
    preferred = {f'VAR-{family}-001-{loser}': f'VAR-{family}-001-01' for family, loser in short_pairs}
    preferred.update({'VAR-BREADTH-CONSTRAINT-001-08': 'VAR-BREADTH-CONSTRAINT-001-03',
                      'VAR-BREADTH-CONSTRAINT-001-09': 'VAR-BREADTH-CONSTRAINT-001-04'})
    if not (set(preferred) | set(preferred.values())) <= declared:
        raise ValueError('D24 preferred pairs differ from registry')
    priority = [r['variant_id'] for r in sorted(rows, key=lambda r: (
        r['family_id'], r['variant_id'] not in preferred.values(),
        r['variant_id'][-2:] not in PRIMARY.get(r['family_id'], ('01',)), r['variant_id']))]
    return dict(schema='szse344-d24-input-metadata-v1', groups=groups, registries=registry,
                scope_counts=dict(Counter(r['scope'] for r in rows)), candidate_count=len(rows),
                categorical_count=sum(r['type'] == 'categorical' for r in rows),
                candidates=rows, excluded=excluded, dedup_order=priority, preferred=preferred)


def review_file(name, root=ROOT):
    path = REVIEW / (name + '.json')
    raw = (root / path).read_bytes().replace(b'\r\n', b'\n')
    return json.loads(raw), dict(path=path.as_posix(), sha256=sha256(raw).hexdigest())


def part_matches(path, scope, *, include_test=False, market='szse'):
    if market not in {'sse', 'szse'}:
        raise ValueError(f'Unknown candidate market: {market}')
    name = PurePosixPath(path).name
    key = {'stock': market, 'market': 'market', 'industry': 'industry'}[scope]
    years = '[456]' if include_test else '[45]'
    return bool(re.fullmatch(rf'{key}(?:-202{years})?\.parquet', name))


def read_development(path, columns, *, first='2024-01-02', last='2025-09-30'):
    if not '2024-01-02' <= first <= last <= '2025-09-30':
        raise ValueError('Candidate values must stay within Development')
    return read_period(path, columns, first=first, last=last)


def read_period(path, columns, *, first, last):
    import pyarrow as pa
    import pyarrow.parquet as pq

    if not '2024-01-02' <= first <= last <= '2026-10-30':
        raise ValueError('Candidate period is outside the frozen input calendar')
    kind = pq.read_schema(path).field('date').type
    if pa.types.is_dictionary(kind):
        kind = kind.value_type
    if pa.types.is_date(kind):
        first, last = date.fromisoformat(first), date.fromisoformat(last)
    elif pa.types.is_timestamp(kind):
        first = datetime.combine(date.fromisoformat(first), time.min)
        last = datetime.combine(date.fromisoformat(last), time.min)
    elif not (pa.types.is_string(kind) or pa.types.is_large_string(kind)):
        raise ValueError(f'Unsupported signed date type: {kind}')
    return pq.read_table(path, columns=columns, filters=[('date', '>=', first), ('date', '<=', last)])


def signed_sources(inventory, root=ROOT, *, include_test=False, market='szse'):
    by_id = {r['variant_id']: r for r in inventory['candidates']}
    sources = {}

    def bind(ids, report, files=None, receipt=None, manifest=None):
        if receipt and 'native_path' in receipt:
            receipt = dict(receipt, path=receipt['native_path'])
        for variant in set(ids) & by_id.keys():
            scope = by_id[variant]['scope']
            paths = [r for r in files or []
                     if part_matches(r['path'], scope, include_test=include_test, market=market)]
            if not paths and manifest is None:
                raise ValueError(f'{variant}: no Development objects in {report["path"]}')
            loc = PurePosixPath((paths or [manifest])[0]['path'])
            run_id = next(p for p in loc.parts if p.startswith('fc-'))
            sources[variant] = dict(run_id=run_id, owner=loc.parts[2], report=report,
                                    receipt=receipt, manifest=manifest, objects=paths)

    def ids(rows):
        return [r['variant_id'] for r in rows]

    def batch(name):
        return [v for v, r in by_id.items() if r['batch'] == name]

    def native(rows, name):
        return next(r for r in rows if PurePosixPath(r['path']).name == name)

    d, report = review_file('2026-11-02-batch1a-acceptance', root)
    run = d['run_evidence']
    bind(batch('1a'), report, run['manifest']['files'],
         dict(path=run['root']+'/acceptance.json', sha256=run['acceptance_sha256']))
    d, report = review_file('2026-11-02-batch1a-gap-acceptance', root)
    run = d['outputs']
    bind(ids(run['records']), report, run['files'],
         dict(path=d['server_root']+'/acceptance.json', sha256=run['acceptance_sha256']))

    d, report = review_file('2026-11-07-batch1b-acceptance-r2', root)
    run = d['D']
    bind(run['accepted'], report, run['manifest']['files'], manifest=run['manifest_receipt'])

    d, report = review_file('2026-11-02-batch1c-acceptance', root)
    bind(batch('1c-1'), report, d['acceptance']['manifest']['files'],
         native(d['native_control_readback'], 'acceptance.json'))
    d, report = review_file('2026-11-02-batch1c-ruleset06-acceptance', root)
    run = d['acceptance']['manifest']
    bind(ids(run['records']), report, run['files'], native(d['native_control_readback'], 'acceptance.json'))
    d, report = review_file('2026-11-03-batch1c-reopen-w120-acceptance', root)
    run = d['acceptance']['manifest']
    bind(ids(run['records']), report, run['files'], native(d['native_acceptance'], 'acceptance.json'))
    d, report = review_file('2026-11-03-batch1c-2-acceptance', root)
    run = d['acceptance']
    bind(batch('1c-2'), report, run['manifest']['files'],
         manifest=native(run['native_readback'], 'manifest.json'))

    d, report = review_file('2026-11-03-batch2-acceptance', root)
    bind(d['accepted'], report, d['final_files'], native(d['native_receipts'], 'acceptance-r02.json'))
    d, report = review_file('2026-11-05-batch2-tplusone-acceptance-r3', root)
    bind(d['accepted'], report, d['manifest']['files'], d['native_acceptance'])

    d, report = review_file('2026-11-05-batch3a-acceptance-r3', root)
    run = d['E']['production']
    bind(run['accepted'], report, run['manifest']['files'], run['native_acceptance'])
    d, report = review_file('2026-11-04-batch3b-acceptance', root)
    bind(d['accepted'], report, d['value_manifest']['files'], d['full_acceptance'])
    d, report = review_file('2026-11-05-batch3b-acceptance-r2', root)
    bind([v for v in d['accepted'] if v.startswith('VAR-EVENT-AGE-')], report,
         receipt=d['G']['acceptance'], manifest=d['G']['value_manifest'])
    d, report = review_file('2026-11-05-batch3b-acceptance-r3', root)
    for stage in ('B', 'C'):
        run = d[stage]
        bind(run['acceptance']['accepted'], report, run['values'], run['signed_result']['acceptance'])

    d, report = review_file('2026-11-06-batch4a-acceptance', root)
    bind(d['acceptance']['accepted'], report, d['acceptance']['files'])
    d, report = review_file('2026-11-07-batch4c-acceptance', root)
    for instability in (False, True):
        bound = [v for v in d['accepted'] if ('-INSTABILITY-' in v) == instability]
        parts = [r for r in d['files'] if ('/instability/values/' in r['path']) == instability]
        bind(bound, report, parts, d['native_acceptance_receipt'])
    d, report = review_file('2026-11-07-batch4c-round21-acceptance', root)
    bind(d['accepted'], report, d['files'], d['native_acceptance_receipt'])
    return sources


def native_audit(inventory, account, export=None, *, include_test=False, market='szse', consume=None):
    import _bootstrap
    import pyarrow.parquet as pq
    from algobench.artifact_io import ObjectPublication
    from algobench.ml.szse344_runtime import sha256 as file_sha256

    if Path.home() != Path('/home') / account or os.name != 'posix':
        raise ValueError('Read candidate values on their native account')
    if export is not None:
        export = export.absolute()
        prefix = 'wenjie-factor-strategy-comparison-' if include_test else 'wenjie-szse344-d24-p0-'
        if (account != 'wenjie' or export.parent != Path('/tmp')
                or not export.name.startswith(prefix) or export.exists()):
            raise ValueError('Expected a new task-scoped wenjie projection directory')
        export.mkdir(mode=0o700)
    candidates = {r['variant_id']: r for r in inventory['candidates']}
    started = perf_counter()
    objects, control, by_variant, errors = {}, {}, {}, {}

    def check_control(record):
        path = record['path']
        if path not in control:
            try:
                value, digest = ObjectPublication.for_path(path).read_json(path, with_sha256=True)
                if digest != record['sha256']:
                    raise ValueError('signed control hash differs')
                control[path] = (value, None)
            except (OSError, ValueError, RuntimeError) as error:
                control[path] = (None, str(error))
        value, error = control[path]
        if error is not None:
            raise ValueError(f'{path}: {error}')
        return value

    for vid, source in inventory['signed_sources'].items():
        if source['owner'] != account:
            continue
        try:
            if source['receipt']:
                check_control(source['receipt'])
            parts = source['objects']
            if source['manifest']:
                manifest = check_control(source['manifest'])
                declared = manifest['files']
                if not parts:
                    parts = [r for r in declared if part_matches(
                        r['path'], candidates[vid]['scope'], include_test=include_test, market=market)]
                if not {(r['path'], r['sha256']) for r in parts} <= {
                        (r['path'], r['sha256']) for r in declared}:
                    raise ValueError('manifest differs from registered objects')
            if not parts:
                raise ValueError('no signed Development shards')
            by_variant[vid] = parts
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            errors[vid] = str(error)

    by_path = {}
    for vid, parts in by_variant.items():
        for record in parts:
            path = record['path']
            if path not in by_path:
                by_path[path] = (record, [])
            if by_path[path][0]['sha256'] != record['sha256']:
                raise ValueError(f'ambiguous signed identity: {path}')
            by_path[path][1].append(vid)

    task = 'factor-strategy-comparison' if include_test else 'szse344-d24'
    with TemporaryDirectory(prefix=f'{account}-{task}-verify-') as directory:
        for path, (record, variants) in by_path.items():
            local = Path(directory) / PurePosixPath(path).name
            try:
                publication = ObjectPublication.for_path(path)
                size = publication.object_size(path)
                if record.get('bytes', size) != size:
                    raise ValueError('signed size differs')
                publication.stage_verified(path, local, expected_sha256=record['sha256'], maximum_bytes=256 << 20)
                parquet = pq.ParquetFile(local)
                if record.get('rows', parquet.metadata.num_rows) != parquet.metadata.num_rows:
                    raise ValueError('signed row count differs')
                schema = set(parquet.schema_arrow.names)
                resolved = {}
                for vid in variants:
                    row = candidates[vid]
                    keys = {'market': {'date'}, 'stock': {'date', 'code'}, 'industry': {'date', 'industry'}}[row['scope']]
                    if market == 'sse' and row['scope'] == 'stock':
                        names = [row['aliases'].get('sse'), vid]
                    else:
                        names = [row['column'], row['aliases'].get(market), vid]
                    column = next((name for name in names if name in schema), None)
                    if column is None or not keys <= schema:
                        errors[vid] = f'{path}: missing registered column or join key'
                    else:
                        resolved[vid] = column
                part = dict(bytes=size, sha256=record['sha256'], rows=parquet.metadata.num_rows,
                            columns=resolved, status='verified')
                if export is not None and resolved:
                    keys = [name for name in ('date', 'code', 'industry') if name in schema]
                    development = read_period(local, [*keys, *sorted(set(resolved.values()))],
                        first='2024-01-02', last='2026-10-30' if include_test else '2025-09-30')
                    target = export / (record['sha256'] + '.parquet')
                    with target.open('xb') as handle:
                        pq.write_table(development, handle, compression='zstd')
                    part['projection'] = dict(path=str(target), sha256=file_sha256(target),
                                              bytes=target.stat().st_size, rows=development.num_rows)
                objects[path] = part
                parquet.close()
                if consume is not None and resolved:
                    consume(local, record, resolved)
            except (OSError, ValueError, RuntimeError) as error:
                for vid in variants:
                    errors[vid] = f'{path}: {error}'
                objects[path] = dict(status='fault', error=str(error))
            finally:
                local.unlink(missing_ok=True)
    return dict(account=account, objects=objects, control={
        path: 'verified' if error is None else error for path, (_, error) in control.items()},
        variants=by_variant, failures=errors, seconds=perf_counter()-started)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--native', choices=('wenjie', 'wangly'))
    parser.add_argument('--export-development', type=Path)
    parser.add_argument('--include-test', action='store_true')
    parser.add_argument('--group', choices=('G1', 'G2', 'G3', 'G4', 'G5', 'G6'))
    parser.add_argument('--market', choices=('sse', 'szse'), default='szse')
    args = parser.parse_args()
    result = metadata()
    if args.group:
        result['candidates'] = [r for r in result['candidates'] if r['group'] == args.group]
    result['signed_sources'] = signed_sources(result, include_test=args.include_test, market=args.market)
    if args.native:
        result = native_audit(result, args.native, export=args.export_development,
                              include_test=args.include_test, market=args.market)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
