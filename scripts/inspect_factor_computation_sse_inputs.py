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
import time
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
from _open5m_t1_storage import local_bytes

REPO = Path(__file__).resolve().parents[1]
CONTROL = Path('/home/wenjie/.local/state/sirui/sse-public340-calibration-20261026/h1-inventory')
OUTPUT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-public340-calibration-20261026/h1-inventory')
LEGACY_SSE_CALIBRATION_PREFIX = 'outputs/sirui/sse-public340-calibration-20261026/'


def storage_inventory(objects, *, task_budget=16*1024**2, hot_path=None, hot_budget=64*1024**2,
                      control_budget=8*1024**2, control_within_h2=False, inventory_prefix=None):
    prefixes = ('outputs/sirui/system-disk-archive/2026-10-26/h0-ide-rollback-r01/',
                LEGACY_SSE_CALIBRATION_PREFIX)
    measured = {}
    for prefix in prefixes:
        if inventory_prefix is not None:
            measured[prefix] = inventory_prefix(prefix)
            continue
        token, tokens, seen, size = None, set(), set(), 0
        for _ in range(8):
            page = objects.page(prefix, token=token)
            for row in page['rows']:
                if row['key'] in seen or row['bytes'] < 0:
                    raise ValueError('SSE storage inventory has invalid objects')
                seen.add(row['key']); size += row['bytes']
            if page['complete']:
                break
            token = page['next_token']
            if not token or token in tokens:
                raise ValueError('SSE storage inventory did not advance')
            tokens.add(token)
        else:
            raise ValueError('SSE storage inventory exceeds its bounded pages')
        measured[prefix] = dict(bytes=size, objects=len(seen))
    account, system = objects.account(), quota()
    known = sum(row['bytes'] for row in measured.values())
    # Counting all known writes is conservative if the summary has already caught up.
    peak = account['size'] + known + task_budget + 8_000_000_000 + 64_000_000_000
    control = local_bytes(CONTROL.parent)
    hot = local_bytes(hot_path or Path('/tmp/wenjie-factor-computation-test-evidence-20261026'))
    required_system_free = (REQUIRED_FREE - min(control, control_budget)
        if control_within_h2 else REQUIRED_FREE+8*1024**2)
    return dict(account=account, system_quota=system, measured_prefixes=measured,
        known_write_bytes=known, conservative_peak_bytes=peak, control_bytes=control, hot_bytes=hot,
        required_system_free_bytes=required_system_free,
        admitted=(peak <= account['details']['quota']['quota'] and control <= control_budget
            and hot <= hot_budget and measured[prefixes[1]]['bytes'] <= task_budget
            and system['available_bytes'] >= required_system_free))


def run(expected_revision):
    if os.name != 'posix' or os.getuid() != 1005 or Path.home() != Path('/home/wenjie'):
        raise ValueError('SSE inventory requires wenjie')
    revision = subprocess.check_output(['git','rev-parse','HEAD'], cwd=REPO, text=True).strip()
    resources = observe_scope_resources()
    if (revision != expected_revision or resources['cpu_cores'] != 16
            or resources['memory_max_bytes'] != 100*1024**3):
        raise ValueError('SSE inventory execution or guard differs')
    CONTROL.mkdir(parents=True, exist_ok=True)
    if (CONTROL/'result.json').exists():
        raise ValueError('SSE inventory already has a retained result')
    record = dict(schema_version='factor-computation-sse-input-inventory-v1', revision=revision,
        time=datetime.now(timezone.utc).isoformat(), resources=resources, complete=False,
        raw_three_table_persisted=False, labels_or_returns_read=False)
    try:
        record['storage'] = storage_inventory(client('wenjie'))
        if not record['storage']['admitted']:
            raise ValueError('SSE input inventory storage admission failed')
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


def phase_probe(expected_revision):
    """Inspect one required stock-day through the bounded current-snapshot gateway."""
    import pandas as pd
    from snapshot.external_snapshot import external_gateway
    from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range
    from snapshot.query_plan import QueryPlan
    revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()
    resources = observe_scope_resources()
    if (os.getuid()!=1005 or revision!=expected_revision or resources['cpu_cores']!=16
            or resources['memory_max_bytes']!=100*1024**3):
        raise ValueError('SSE phase probe execution identity differs')
    publication=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    prior=publication.read_json(OUTPUT/'result.json')
    if not prior['complete'] or not storage_inventory(client('wenjie'))['admitted']:
        raise ValueError('SSE phase probe input or storage admission failed')
    day=prior['calendar']['dates'][0]
    universe=load_formal_universe(cfg(),[day],exchanges=('XSHG',))
    code=sorted(universe.code)[0]
    columns=('code','source_event_time','source_time_basis','mapping_status','schema_version',
             'raw_fields_json','decoded_json','payload_b64')
    budget=Budget(CONTROL/'phase-query-budget')
    budget.install('sse-h1-current-snapshot-phase-probe')
    started=time.perf_counter()
    with external_gateway(day,columns,history=False,date_column='date',physical={}):
        plan=QueryPlan.for_research(day,(code,),tables=('snapshot',),columns_by_table={'snapshot':columns},
            data_time_intervals_by_table={'snapshot':(DataTimeInterval(day+' 09:30:00',day+' 09:35:00'),)})
        spec=plan.code_range_spec('snapshot',(code,));metrics=StreamMetrics()
        parts=load_table_code_range(spec,arrow_threads=4,metrics=metrics)
    frame=pd.concat(parts.values(),ignore_index=True) if parts else pd.DataFrame(columns=columns)
    def values(column):
        return [str(v) for v in frame[column] if pd.notna(v) and str(v).strip() not in ('','NULL','null','\\N')]
    payload={key:dict(non_null_rows=len(values(key)),bytes=sum(len(v.encode()) for v in values(key)))
        for key in ('raw_fields_json','decoded_json','payload_b64')}
    record=dict(schema_version='factor-computation-sse-current-phase-probe-v1',revision=revision,
        date=day,code=code,source='l2.snapshot',interval=['09:30:00','09:35:00'],rows=len(frame),
        payload_fields=payload,metadata={key:sorted(set(values(key))) for key in
            ('source_time_basis','mapping_status','schema_version')},metrics=asdict(metrics),
        elapsed_seconds=time.perf_counter()-started,query_budget=budget.value,
        current_snapshot_has_phase_column=any('phase' in r['Field'].lower() for r in prior['snapshot_schema']),
        phase_source_qualified=False,raw_three_table_persisted=False)
    record['status']=('stopped_missing_phase_source' if not len(frame) or not any(
        value['non_null_rows'] for value in payload.values()) else 'payload_schema_requires_inspection')
    path=CONTROL/'phase-probe.json'
    if path.exists():raise ValueError('SSE phase probe result already exists')
    durable_json(path,record);publication.upload(path,OUTPUT/path.name)
    if publication.readback_sha256(OUTPUT/path.name)!=sha(path):
        raise ValueError('SSE phase probe readback differs')
    print(json.dumps(record),flush=True)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--phase-probe',action='store_true')
    args=parser.parse_args()
    (phase_probe if args.phase_probe else run)(args.expected_revision)
