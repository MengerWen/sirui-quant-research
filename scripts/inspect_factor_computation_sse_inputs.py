"""Inspect accepted SSE references and the current official snapshot schema."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
from datetime import datetime, timezone

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
from algobench.audits.server_inputs import Budget, bounded_snapshot_sql, cfg, sha
from algobench.formal_reference import load_formal_dates, load_formal_universe
from algobench.formal_calibration_scope import FULL_DATES_SHA256
from algobench.formal_price_units import resolve_quote_tick_metadata, load_quote_tick_rules, SSE_RULE_CATALOG
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.formal_factor_resources import observe_scope_resources
from cleanup_s3_retired_trials import client
from release_factor_computation_h0 import quota, REQUIRED_FREE

REPO = Path(__file__).resolve().parents[1]
CONTROL = Path('/home/wenjie/.local/state/sirui/sse-public340-calibration-20261026/h1-inventory')
OUTPUT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-public340-calibration-20261026/h1-inventory')


def run(expected_revision):
    if os.name != 'posix' or os.getuid() != 1005 or Path.home() != Path('/home/wenjie'):
        raise ValueError('SSE inventory requires wenjie')
    revision = subprocess.check_output(['git','rev-parse','HEAD'], cwd=REPO, text=True).strip()
    resources = observe_scope_resources()
    if (revision != expected_revision or resources['cpu_cores'] != 16
            or resources['memory_max_bytes'] != 100*1024**3):
        raise ValueError('SSE inventory execution or guard differs')
    account, system = client('wenjie').account(), quota()
    if (account['size'] + 16*1024**2 + 8_000_000_000 + 64_000_000_000 > account['details']['quota']['quota']
            or system['available_bytes'] < REQUIRED_FREE + 8*1024**2):
        raise ValueError('SSE input inventory storage admission failed')
    CONTROL.mkdir(parents=True, exist_ok=True)
    if (CONTROL/'result.json').exists():
        raise ValueError('SSE inventory already has a retained result')
    record = dict(schema_version='factor-computation-sse-input-inventory-v1', revision=revision,
        time=datetime.now(timezone.utc).isoformat(), resources=resources, account=account, system_quota=system, complete=False,
        raw_three_table_persisted=False, labels_or_returns_read=False)
    try:
        configuration = cfg()
        dates = load_formal_dates(configuration, start_date='2024-01-02', end_date='2026-06-30')
        date_sha = hashlib.sha256(('\n'.join(dates)+'\n').encode()).hexdigest()
        if len(dates) != 601 or date_sha != FULL_DATES_SHA256:
            raise ValueError('SSE accepted calendar differs from the exact 601 dates')
        record['calendar'] = dict(dates=dates, sha256=date_sha)
        universe = load_formal_universe(configuration, dates, exchanges=('XSHG',))
        if (set(universe.date) != set(dates) or not universe.exchange.eq('XSHG').all()
                or not universe.security_type.eq('CS').all()
                or not universe.code.str.fullmatch(r'(?:600|601|603|605|688)\d{3}').all()
                or universe.duplicated(['date','code']).any()):
            raise ValueError('SSE point-in-time universe coverage differs')
        record['universe'] = dict(identity=universe.attrs['xshg_reference_identity'], stock_days=len(universe),
            dates={str(day):dict(stocks=len(frame), codes_sha256=hashlib.sha256(
                ('\n'.join(sorted(frame.code))+'\n').encode()).hexdigest()) for day,frame in universe.groupby('date')})
        rules = load_quote_tick_rules(SSE_RULE_CATALOG)
        record['quote'] = dict(path=str(SSE_RULE_CATALOG), sha256=sha(SSE_RULE_CATALOG),
            dates={day:asdict(resolve_quote_tick_metadata(date=day,code='all_ordinary_A_shares',
                exchange='XSHG',security_type='A股',rules=rules)) for day in dates})
        budget = Budget(CONTROL/'schema-budget')
        fields = bounded_snapshot_sql('DESCRIBE l2.snapshot',
            ('Field','Type','Null','Key','Default','Extra'), budget, stage='sse-h1-snapshot-schema')
        record['snapshot_schema'] = fields.to_dict('records')
        record['schema_query_budget'] = budget.value
        publication = ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
        old_path = Path('/home/wenjie/hdd-store/outputs/sirui/sse-native-certification-r3-20261022/q1/catalog.json')
        old = publication.read_json(old_path)
        covered = sorted({row['date'] for row in old['pages']})
        record['certified_phase_projection'] = dict(path=str(old_path), source=old['source'],
            sha256=publication.readback_sha256(old_path), dates=covered,
            remaining_dates=[day for day in dates if day not in covered])
        record.update(complete=True, status='metadata_inspected_phase_adapter_not_yet_qualified')
    except Exception as exc:
        record.update(status='stopped_source_inventory', error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        target = CONTROL/'result.json'
        durable_json(target, record)
        if target.stat().st_size > 8*1024**2:
            raise ValueError('SSE inventory control budget exceeded')
        publication = ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
        publication.upload(target, OUTPUT/'result.json')
        if publication.readback_sha256(OUTPUT/'result.json') != sha(target):
            raise ValueError('SSE inventory persistent readback differs')
        print(json.dumps(dict(status=record['status'], complete=record['complete'],
            control=str(target), persistent=str(OUTPUT/'result.json'), sha256=sha(target))), flush=True)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    run(parser.parse_args().expected_revision)
