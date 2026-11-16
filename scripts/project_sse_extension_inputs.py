"""Project the signed Shanghai candidate values for development and locked inference."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from time import monotonic

import _bootstrap
import pandas as pd
import pyarrow as pa

from algobench.durable_control import durable_json
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_runtime import sha256
from algobench.artifact_io import ObjectPublication
from baseline_base_sources import schedule_inputs
from run_baseline_fill_rules import verify_context
from run_sse_candidate_diagnostics import gather
from sse340_sources import CALENDAR, CALENDAR_SHA
from szse344_d24_inventory import metadata, signed_sources

RUN_NAME = 'sse-factor-extension'
SCOPES = {'stock': ['date', 'code'], 'categorical': ['date', 'code'],
          'market': ['date'], 'industry': ['date', 'industry']}
OWNERS = {'wangly': 130, 'wenjie': 35}


def project(args):
    started = monotonic()
    account, control, _, _, capacity = verify_context(args, run_name=RUN_NAME)
    directory = control / 'projection'
    directory.mkdir(mode=0o700)
    pa.set_cpu_count(4)
    proof = Path('research/factor-candidates/reviews/2026-11-02-batch1a-acceptance.json')
    mirrors = json.loads(proof.read_bytes())['references']
    source = Path(mirrors['source' if account == 'wenjie' else 'target']) / CALENDAR.name
    calendar, digest = ObjectPublication.for_path(source).read_json(source, with_sha256=True)
    if digest != CALENDAR_SHA:
        raise ContractError('Shanghai projection calendar checksum differs')
    inventory = metadata()
    inventory['signed_sources'] = signed_sources(inventory, include_test=True, market='sse')
    replay = schedule_inputs()[0]
    dates = [d for d in (calendar['dates'] if isinstance(calendar, dict) else calendar)
             if '2024-01-02' <= d <= replay[-1]]
    if len(dates) != 683 or dates[-566:] != replay:
        raise ContractError('Shanghai projection has a different 683/566-day calendar')
    items, audit, bounds = gather(account, dates, inventory)
    expected = {name for name, row in inventory['signed_sources'].items() if row['owner'] == account}
    if set(items) != expected or len(items) != OWNERS[account] or audit['failures'] or any(
            set(dates) != days.intersection(dates) for days in bounds.values()):
        raise ContractError(f'Shanghai candidate projection coverage differs: {audit["failures"]}')
    artifacts = {}
    for kind, keys in SCOPES.items():
        columns = {vid: series for vid, (scope, series) in items.items() if scope == kind}
        if not columns:
            continue
        values = pd.concat(columns, axis=1, sort=True).sort_index().reset_index()
        if list(values.columns[:len(keys)]) != keys or values.duplicated(keys).any():
            raise ContractError(f'Shanghai projection keys differ: {kind}')
        path = directory / f'{kind}.parquet'
        values.to_parquet(path, index=False, compression='zstd')
        artifacts[kind] = dict(path=path.name, sha256=sha256(path), bytes=path.stat().st_size,
                               columns=list(columns), rows=len(values))
    receipt = dict(schema='sse-factor-projection-v1', account=account, revision=args.revision,
                   calendar_sha256=digest, dates=dates, capacity=capacity, objects=audit['objects'],
                   sources=audit['variants'], artifacts=artifacts, seconds=monotonic()-started)
    durable_json(directory / 'manifest.json', receipt)
    print(json.dumps(dict(event='projection_complete', variants=len(items), artifacts=artifacts,
                          seconds=receipt['seconds'])), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', type=Path, required=True)
    project(parser.parse_args())
