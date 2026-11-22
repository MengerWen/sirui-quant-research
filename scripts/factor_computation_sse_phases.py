"""Verify and retain the authorized SSE phase projection for the 601 dates."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import time

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import numpy as np
import pandas as pd
from algobench.artifact_io import ObjectPublication
from algobench.audits.server_inputs import Budget, cfg, sha
from algobench.durable_control import durable_json
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_reference import load_formal_universe
from algobench.sse_phase import phase_statuses
from snapshot.external_snapshot import load_sse_phase_codes
from cleanup_s3_retired_trials import client
from cleanup_wangly_s3 import StorageError
from inspect_factor_computation_sse_inputs import CONTROL as INVENTORY_CONTROL, OUTPUT as INVENTORY_OUTPUT, storage_inventory

REPO = Path(__file__).resolve().parents[1]
CONTROL = INVENTORY_CONTROL.parent / 'phases'
OUTPUT = INVENTORY_OUTPUT.parent / 'phases'
HOT = Path('/tmp/wenjie-factor-computation-phases-20261026')
Q1 = Path('/home/wenjie/hdd-store/outputs/sirui/sse-native-certification-r3-20261022')
SCHEMA = 'factor-computation-sse-phases-v1'
PHASE_LIMIT = 1_000_000_000
DAY_LIMIT = 64*1024**2
COLUMNS = ['code', 'mdtime', 'tradingphasecode']


def canonical_phase(frame):
    """Keep multiplicity and reject unknown phase values and conflicting keys."""
    code = frame['code'] if 'code' in frame else frame['nescsecurityid']
    result = pd.DataFrame({'code': code.astype('string').str.split('.').str[0]})
    if result.code.isna().any() or not result.code.str.fullmatch(r'(?:600|601|603|605|688|689)\d{3}').all():
        raise ValueError('phase projection contains invalid SSE identities')
    for name in COLUMNS[1:]:
        values = pd.to_numeric(frame[name], errors='raise')
        if values.isna().any() or not np.isfinite(values).all() or not values.eq(np.floor(values)).all():
            raise ValueError('phase projection has unknown or noninteger '+name)
        result[name] = values.astype('int64')
    result = result.loc[result.mdtime.ge(93000000) & result.mdtime.lt(93500000)]
    if result.drop_duplicates().duplicated(['code', 'mdtime']).any():
        raise ValueError('phase projection contains conflicting phase keys')
    return result.sort_values(COLUMNS, kind='stable').reset_index(drop=True)


def content_sha(frame):
    return hashlib.sha256(frame.to_csv(index=False, lineterminator='\n').encode()).hexdigest()


def compare_q1(current, reference):
    reference = canonical_phase(reference)
    current = canonical_phase(current)
    codes = sorted(reference.code.unique())
    selected = current.loc[current.code.isin(codes)].reset_index(drop=True)
    if reference.empty or not selected.equals(reference):
        raise ValueError('SSE phase projection differs from certified Q1 rows')
    return dict(rows=len(reference), codes=len(codes), content_sha256=content_sha(reference))


def projection_summary(frame, codes):
    codes = sorted(set(codes))
    if frame.empty:
        raise ValueError('SSE phase source is missing for the complete date')
    if not set(frame.code).issubset(codes):
        raise ValueError('phase projection contains an unrequested security')
    status = phase_statuses(frame, codes)
    return dict(requested_codes=codes, missing_codes=[c for c in codes if not status[c].present],
        excluded_codes=[c for c in codes if status[c].excluded], rows=len(frame),
        content_sha256=content_sha(frame))


def read_day(publication, entry, *, scratch, root=None):
    target = Path(entry['path'])
    expected_root = OUTPUT if root is None else Path(root)
    if target != expected_root / entry['date'] / 'phases.parquet' or entry['schema_version'] != SCHEMA:
        raise ValueError('phase day immutable identity differs')
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch, prefix='phase-read-') as directory:
        local = Path(directory)/'phases.parquet'
        publication.stage_verified(target, local, expected_sha256=entry['sha256'], maximum_bytes=DAY_LIMIT)
        frame = canonical_phase(pd.read_parquet(local))
    actual = projection_summary(frame, entry['requested_codes'])
    if any(actual[k] != entry[k] for k in actual):
        raise ValueError('phase day coverage or row identity differs')
    return frame


def checked_forecast(rows):
    written = sum(row['bytes'] for row in rows)
    count = len(rows)
    if count > 601 or written < 0:
        raise ValueError('phase campaign has invalid retained counts')
    forecast = written + written / count * (601-count)*1.25 if count >= 5 else None
    return dict(completed=count, retained_bytes=written, forecast_bytes=forecast, limit_bytes=PHASE_LIMIT,
        admitted=written <= PHASE_LIMIT and (forecast is None or forecast <= PHASE_LIMIT))


def publish_day(publication, objects, local, target, digest):
    """An interrupted publish can reuse only the exact already-written bytes."""
    key = str(target.relative_to('/home/wenjie/hdd-store'))
    try:
        present = objects.head(key)
    except StorageError as error:
        if error.status != 404:
            raise
        present = None
    if present is None:
        publication.upload(local, target)
    elif present['bytes'] != local.stat().st_size:
        raise ValueError('unaccepted phase object has a different size')
    if publication.readback_sha256(target) != digest:
        raise ValueError('phase projection persistent readback differs')


def save_control(publication, name, value):
    path = CONTROL / name
    durable_json(path, value)
    publication.upload(path, OUTPUT/name)
    if publication.readback_sha256(OUTPUT/name) != sha(path):
        raise ValueError('phase control persistent readback differs')


def run(expected_revision):
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip()
    resources = observe_scope_resources()
    if (os.name != 'posix' or os.getuid() != 1005 or revision != expected_revision
            or resources['cpu_cores'] != 16 or resources['memory_max_bytes'] != 100*1024**3):
        raise ValueError('SSE phase execution identity differs')
    CONTROL.mkdir(parents=True, exist_ok=True); HOT.mkdir(parents=True, exist_ok=True)
    publication = ObjectPublication('/home/wenjie/hdd-store', 'quota/wenjie')
    inventory, inventory_sha = publication.read_json(INVENTORY_OUTPUT/'result.json', with_sha256=True)
    if not inventory['complete']:
        raise ValueError('SSE reference inventory is not accepted')
    dates = inventory['calendar']['dates']
    if len(dates) != 601:
        raise ValueError('SSE phase calendar is incomplete')
    reference = inventory['certified_phase_projection']
    q1_catalog, q1_sha = publication.read_json(Q1/'q1/catalog.json', with_sha256=True)
    q1_dates = sorted({row['date'] for row in q1_catalog['pages']})
    if (q1_sha != reference['sha256'] or q1_dates != reference['dates'] or len(q1_dates) != 13
            or not set(q1_dates).issubset(dates)):
        raise ValueError('certified Q1 catalog identity differs')
    universe = load_formal_universe(cfg(), dates, exchanges=('XSHG',))
    members = {day: sorted(frame.code) for day, frame in universe.groupby('date')}
    for day in dates:
        actual = hashlib.sha256(('\n'.join(members[day])+'\n').encode()).hexdigest()
        if actual != inventory['universe']['dates'][day]['codes_sha256']:
            raise ValueError('SSE reference members differ')
    identity = dict(schema_version=SCHEMA, inventory_sha256=inventory_sha, q1_catalog_sha256=q1_sha,
        dates=dates, source='l2.official_snapshot_history_raw', interval=['09:30:00','09:35:00'])
    catalog = publication.read_json(OUTPUT/'catalog.json', optional=True)
    if catalog is None:
        catalog = dict(identity=identity, days={}, q1_comparisons={})
    elif catalog['identity'] != identity:
        raise ValueError('phase campaign identity differs')
    if not set(catalog['days']).issubset(dates) or not set(catalog['q1_comparisons']).issubset(q1_dates):
        raise ValueError('phase catalog contains unregistered dates')
    budget = Budget(CONTROL/'query-budget')
    budget.value['XSHG'].update(max_queries=20000, max_bytes=20_000_000_000)
    budget.install('sse-h1-authorized-phase-projection')
    from certify_sse_native_replay_r3 import read_projection
    started = time.perf_counter()
    admission = None
    try:
        for day in [*q1_dates, *(d for d in dates if d not in q1_dates)]:
            admission = storage_inventory(client('wenjie'), task_budget=5_000_000_000,
                hot_path=HOT, hot_budget=128*1024**2, control_budget=100*1024**2, control_within_h2=True)
            if not admission['admitted']:
                raise ValueError('SSE phase storage admission failed')
            prior = None
            selected = members[day]
            if day in q1_dates:
                prior, errors = read_projection(Q1, 'q1', day)
                if errors or prior.empty:
                    raise ValueError('certified Q1 projection is unreadable')
                selected = sorted(set(selected) | set(canonical_phase(prior).code))
            entry = catalog['days'].get(day)
            if entry:
                current = read_day(publication, entry, scratch=HOT)
                if entry['requested_codes'] != selected:
                    raise ValueError('resumed phase members differ')
            else:
                begin = time.perf_counter()
                current, metrics = load_sse_phase_codes(day, selected)
                current = canonical_phase(current)
                summary = projection_summary(current, selected)
                comparison = compare_q1(current, prior) if prior is not None else None
                local = HOT/(day+'.parquet')
                if local.exists():
                    raise ValueError('phase write has an unaccepted hot artifact')
                current.to_parquet(local, index=False, compression='zstd')
                if local.stat().st_size > DAY_LIMIT:
                    raise ValueError('phase day exceeds the bounded publish size')
                target = OUTPUT/day/'phases.parquet'
                digest = sha(local)
                publish_day(publication, client('wenjie'), local, target, digest)
                entry = dict(schema_version=SCHEMA, date=day, path=str(target), sha256=digest,
                    bytes=local.stat().st_size, revision=revision, metrics=metrics, **summary,
                    point_in_time_codes_sha256=inventory['universe']['dates'][day]['codes_sha256'],
                    elapsed_seconds=time.perf_counter()-begin)
                local.unlink()
                catalog['days'][day] = entry
                if comparison is not None:
                    catalog['q1_comparisons'][day] = comparison
                save_control(publication, 'catalog.json', catalog)
            if prior is not None:
                if compare_q1(current, prior) != catalog['q1_comparisons'].get(day):
                    raise ValueError('resumed Q1 comparison differs')
            if day not in q1_dates and len(catalog['q1_comparisons']) != 13:
                raise ValueError('601-day coverage requires all 13 certified Q1 comparisons')
            capacity = checked_forecast(list(catalog['days'].values()))
            admission = storage_inventory(client('wenjie'), task_budget=5_000_000_000,
                hot_path=HOT, hot_budget=128*1024**2, control_budget=100*1024**2, control_within_h2=True)
            elapsed = sum(row['elapsed_seconds'] for row in catalog['days'].values())
            progress = dict(revision=revision, active_date=day, **capacity, q1_comparisons=len(catalog['q1_comparisons']),
                completed_dates=sorted(catalog['days']), elapsed_seconds=elapsed,
                projected_601_seconds=elapsed/len(catalog['days'])*601 if len(catalog['days'])>=10 else None,
                admission=admission, raw_three_table_persisted=False)
            save_control(publication, 'progress.json', progress)
            if not capacity['admitted'] or not admission['admitted']:
                raise ValueError('SSE phase projection storage or forecast budget failed')
            print(json.dumps({k:progress[k] for k in ('active_date','completed','q1_comparisons','forecast_bytes','projected_601_seconds')}), flush=True)
        save_control(publication, 'complete.json', dict(identity=identity, revision=revision,
            catalog_sha256=publication.readback_sha256(OUTPUT/'catalog.json'), stock_days=len(universe), **capacity,
            q1_comparisons=catalog['q1_comparisons'], elapsed_seconds=time.perf_counter()-started,
            raw_three_table_persisted=False, time=datetime.now(timezone.utc).isoformat()))
    except Exception as exc:
        save_control(publication, 'stopped.json', dict(revision=revision, error_type=type(exc).__name__,
            error=str(exc), admission=admission, completed_dates=sorted(catalog['days']),
            capacity=locals().get('capacity'),
            active_date=locals().get('day'), time=datetime.now(timezone.utc).isoformat()))
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision', required=True)
    run(parser.parse_args().expected_revision)
