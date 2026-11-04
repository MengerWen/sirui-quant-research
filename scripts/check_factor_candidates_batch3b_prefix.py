"""Check the approved ETF minute boundaries with one full-day Doris trade query."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import time

import check_factor_candidates_batch3b as prior
from algobench.read_cache import set_read_cache_policy, sha256_file, release_read_cache

DAY = '2026-07-03'
CODE = '510300'


def evaluate(trades, minutes):
    from check_factor_candidates_round12 import prefix_check
    checked = prefix_check(trades, minutes, DAY, price_check=False)
    selected = {'09:31', '09:32', '09:33', '09:34', '09:35'} | {f'14:{n}' for n in range(50, 60)}
    decisive = [r for r in checked.pop('checks') if r['boundary'] in selected]
    if len(decisive) != len(selected):
        raise ValueError('approved ETF boundary coverage differs')
    return dict(checked, decisive=decisive, passed=all(r['passed'] for r in decisive),
        rule='沪2023版2.4.2、4.1.3；基金连续竞价至15:00，14:59非零成交量合法',
        decision='only the approved early and late boundaries gate ETF-LEAD')


def report_summary(ledger):
    """Export derived decisions while keeping trade evidence on the company server."""
    result = ledger.get('result', {})
    source = ledger.get('source', {})
    flags = ('boundary', 'prefix_match', 'before_boundary', 'close_match', 'passed')
    return dict(identity=ledger['identity'], status=ledger.get('status'),
        started_at=ledger['started_at'], completed_at=ledger.get('completed_at'),
        business_queries=len(ledger['attempts']), telemetry=ledger.get('telemetry'),
        wall_seconds=ledger.get('wall_seconds'), cpu_seconds=ledger.get('cpu_seconds'),
        error_type=ledger.get('error_type'), result={
            **{k: result.get(k) for k in ('passed', 'all_day_passed', 'all_day_total', 'trade_rows', 'rule')},
            'decisive': [{k: row[k] for k in flags} for row in result.get('decisive', [])]},
        source={k: source[k] for k in ('root', 'manifest_sha256', 'full_period_import') if k in source},
        full_trade_pages_persisted=False,
        bounded_trade_evidence_entries=ledger.get('bounded_trade_evidence_entries', 0),
        trade_evidence_location='company server only')


def signed_minutes(root, expected):
    import pandas as pd
    from result_transfer_contract import _manifest_inventory
    manifest_path = root/'TRANSFER_MANIFEST.json'
    if sha256_file(manifest_path) != expected:
        raise ValueError('ETF imported manifest differs')
    manifest = json.loads(manifest_path.read_text())
    marker = json.loads((root/'_IMPORT_VERIFIED').read_text())
    release_read_cache(manifest_path)
    release_read_cache(root/'_IMPORT_VERIFIED')
    producers = {'wenjie': 'dataserver-1', 'wangly': 'dataserver-2'}
    if (manifest['producer'] not in producers or manifest['producer_host'] != producers[manifest['producer']]
            or marker['manifest_sha256'] != expected or marker['run_id'] != root.name
            or manifest['run_id'] != root.name or marker['producer'] != manifest['producer']
            or marker['producer_host'] != manifest['producer_host']):
        raise ValueError('ETF target acceptance identity differs')
    _, files = _manifest_inventory(manifest)
    if 'sample.json' in files:
        from prepare_factor_candidates_batch3b_prefix_sample import SCHEMA, validate_sample
        path = root/'sample.json'
        if sha256_file(path) != files['sample.json']['sha256']:
            raise ValueError('signed single-day sample header differs')
        header = json.loads(path.read_text(encoding='utf-8'))
        release_read_cache(path)
        if (header['schema'] != SCHEMA or header['date'] != DAY or header['code'] != CODE+'.XSHG'
                or header['revision'] != manifest['git_revision']):
            raise ValueError('single-day sample identity differs')
        payload = header['payload']
        if files[payload['path']]['sha256'] != payload['sha256'] or sha256_file(root/payload['path']) != payload['sha256']:
            raise ValueError('signed single-day sample payload differs')
        frame = pd.read_parquet(root/payload['path'])
        release_read_cache(root/payload['path'])
        return validate_sample(frame), dict(root=str(root), manifest_sha256=expected,
                                            sample=header, full_period_import=False)
    path = root/'downloads.json'
    if sha256_file(path) != files['downloads.json']['sha256']:
        raise ValueError('signed download ledger differs')
    ledger = json.loads(path.read_text())
    release_read_cache(path)
    if not ledger['stages']['etf_minutes']['complete']:
        raise ValueError('ETF minutes have not completed')
    candidates = [p for p in ledger['parts'] if p['stage'] == 'etf_minutes'
                  and p['parameters']['start'] <= DAY <= p['parameters']['end']]
    if len(candidates) != 1:
        raise ValueError('ETF sample day has no unique signed minute part')
    part = candidates[0]
    path = root/part['path']
    if files[part['path']]['sha256'] != part['sha256'] or sha256_file(path) != part['sha256']:
        raise ValueError('ETF minute payload differs')
    frame = pd.read_parquet(path, columns=['rq_code', 'date', 'timestamp', 'volume', 'close'],
                            filters=[('rq_code', '=', CODE+'.XSHG'), ('date', '=', DAY)])
    release_read_cache(path)
    return frame, dict(root=str(root), manifest_sha256=expected, part=part)


def run(args):
    import pandas as pd
    import pyarrow as pa
    from snapshot.query_plan import QueryPlan
    from snapshot.io import StreamMetrics, load_table_code_range
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    set_read_cache_policy(drop_cache=True)
    peers = prior.admit('wangly', args.revision)
    ledger = prior.CallLedger(args.output, dict(account='wangly', revision=args.revision, peers=peers),
                              {'etf_prefix_doris': 1})
    wall, cpu = time.perf_counter(), time.process_time()
    try:
        minutes, source = signed_minutes(args.import_root, args.manifest_sha256)
        spec = QueryPlan.for_research(DAY, [CODE], tables=('trade',),
            columns_by_table={'trade': ('code', 'data_time', 'qty', 'price', 'seq', 'channel_no')})
        metrics = StreamMetrics()

        def counted(*a, **kw):
            prior.admit('wangly', args.revision)
            ledger.reserve('etf_prefix_doris', dict(day=DAY, code=CODE, table='trade'))
            return subprocess.Popen(*a, **kw)

        parts = load_table_code_range(spec.code_range_spec('trade', [CODE]), arrow_threads=1,
            metrics=metrics, query_timeout_seconds=90, popen_factory=counted)
        trades = pd.concat(parts.values(), ignore_index=True)
        result = evaluate(trades, minutes)
        evidence = sum(int('last_trade' in r)+len(r.get('boundary_trades', [])) for r in result['decisive'])
        ledger.value.update(status='checked', result=result, source=source, telemetry=asdict(metrics),
                            full_trade_pages_persisted=False, bounded_trade_evidence_entries=evidence)
        ledger.value['results'].append(dict(date=DAY, code=CODE, passed=result['passed']))
    except Exception as exc:
        ledger.value.update(status='blocked', error_type=type(exc).__name__)
        raise
    finally:
        ledger.value.update(completed_at=prior.moment().isoformat(),
            wall_seconds=time.perf_counter()-wall, cpu_seconds=time.process_time()-cpu)
        ledger.save()


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--revision', required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--import-root', type=Path, required=True)
    p.add_argument('--manifest-sha256', required=True)
    run(p.parse_args())
