"""在已认证单日缓存上检验 G0 的合法 P 扰动和可见定义差。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import time

import numpy as np
import pandas as pd

from algobench.audits.server_inputs import ROOT, OLD, cfg, load_raw, sha, universe, write
from algobench.audits.visibility_reuse import DAY, LEGACY, PARAMETERS, compare_row
from algobench.audits.comparison import error_summary
from algobench.data import events_from_tables
from algobench.formal_engine import EngineConfig, PreregisterCatalog, load_frozen_gate_bundle
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_scorers import build_formal_scorer_registry
from algobench.visible_order_flow import szse_visible_tables
from algobench.visible_factor_contract import (dependency_groups, legal_price_scenarios,
    source_projection_engine, compute_candidate_values)

TABLES, INDICES, METADATA = {}, {}, {}
CONFIG, ENGINE, COLUMNS = None, None, ()
MODE = 'pilot'
STATIC = ROOT / 'reports/2026-10/2026-10-16-sse-factor-static-dependencies.csv'


def read_receipt(path):
    return json.loads(gzip.decompress(Path(path).read_bytes()))


def save_receipt(path, value):
    def clean(item):
        if isinstance(item, dict):
            return {str(k): clean(v) for k, v in item.items()}
        if isinstance(item, (tuple, list)):
            return [clean(v) for v in item]
        if isinstance(item, float) and not np.isfinite(item):
            return None
        if hasattr(item, 'item'):
            return clean(item.item())
        return item
    payload = json.dumps(clean(value), sort_keys=True, allow_nan=False).encode()
    compressed = gzip.compress(payload, mtime=0)
    if len(compressed) > 5*(1<<20):
        raise ValueError('derived receipt exceeds bounded storage budget')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(compressed)
    if gzip.decompress(path.read_bytes()) != payload:
        raise ValueError('receipt readback differs')


def worker(code):
    begin, cpu = time.perf_counter(), time.process_time()
    try:
        raw = [TABLES[t].iloc[INDICES[t].get(code, [])] for t in ('order', 'trade', 'cancel')]
        visible = szse_visible_tables(*raw, day=DAY, capture_price_context=True)
        variants, receipt = legal_price_scenarios(visible, day=DAY, code=code, metadata=METADATA[code])
        values, durations, telemetry = [], [], []
        for order in variants[:1 if MODE == 'difference' else 2]:
            start = time.perf_counter()
            events = events_from_tables(order, visible.trade, visible.cancel, CONFIG,
                continuous_only=False, passthrough_vendor_side=True)
            row, detail = compute_candidate_values(events, engine=ENGINE, day=DAY, code=code, columns=COLUMNS)
            values.append(row)
            durations.append(time.perf_counter() - start)
            telemetry.append(detail)
        comparison = compare_row(values[1], pd.Series(values[0]), COLUMNS) if len(values) == 2 else None
        result = dict(code=code, status='complete', values=values[0], comparison=comparison,
            endpoints=receipt, visible_diagnostics=visible.diagnostics, scenario_seconds=durations,
            telemetry=telemetry)
    except Exception as error:
        result = dict(code=code, status='unavailable', error_type=type(error).__name__, error=str(error))
    result.update(wall_seconds=time.perf_counter() - begin, cpu_seconds=time.process_time() - cpu)
    print(json.dumps({k: result[k] for k in ('code', 'status', 'wall_seconds')}, sort_keys=True), flush=True)
    return result


def reference_values(columns, *, primary_universe=False):
    """只读既有原始面板；不重算冻结因子。"""
    result = json.loads((LEGACY / f'orig-{DAY}/result.json').read_text())
    original = result['output_files'][0]
    if sha(original['path']) != original['sha256']:
        raise ValueError('certified original panel checksum differs')
    sources = [dict(path=original['path'], sha256=original['sha256'])]
    parts = [pd.read_parquet(original['path']).set_index('code')]
    base = Path('/home/wenjie/hdd-store/outputs/sirui/imported/wangly')
    for direction in ('buy', 'sell'):
        path = base / 'open5m-cancel-phase-directions/cancel-phase-bs-63e21702470e-20260909T033315Z' / direction / f'panel/days/{DAY}/factors.parquet'
        frame = pd.read_parquet(path).set_index('code')
        frame = frame.rename(columns={c: f'{c}__side_{direction}' for c in frame if c.startswith('cph')})
        parts.append(frame[[c for c in frame if c in columns]])
        sources.append(dict(path=str(path), sha256=sha(path)))
    path = base / f'open5m-depth-match/20260908T100452Z-full-history-i01-147ab55/panel/days/{DAY}/factors.parquet'
    frame = pd.read_parquet(path).set_index('code')
    parts.append(frame[[c for c in frame if c in columns]])
    sources.append(dict(path=str(path), sha256=sha(path)))
    combined = pd.concat(parts, axis=1)
    if primary_universe:
        combined=combined.reindex(parts[0].index)
    if not set(columns).issubset(combined):
        raise ValueError('retained original panels lack candidate columns')
    return combined[list(columns)], sources


def price_bound_input_audit(config):
    """只核对已有正式L1与v2目录提供的字段，不恢复或查询新来源。"""
    import pyarrow.parquet as pq
    from algobench.paths import rqdata_batch_manifest_path
    from algobench.sse_order_research import project_stock_day
    manifest = rqdata_batch_manifest_path(config.output_root)
    entries = [json.loads(line) for line in manifest.read_text().splitlines() if line.strip()]
    selected = [r for r in entries if r.get('dataset') == 'daily_price'
                and r.get('date_min', '') <= DAY <= r.get('date_max', '') and r.get('status') == 'fetched']
    files = []
    for record in selected:
        path = Path(record['path'])
        files.append(dict(path=str(path), sha256=sha(path), columns=pq.read_schema(path).names,
                          accepted_content_sha256=record['content_sha256']))
    frame = universe(DAY, 'XSHE')
    required = {'limit_down', 'limit_up'}
    return dict(schema='visible-P-price-bound-preflight-v1', date=DAY, new_queries=0,
        status='available' if required.issubset(frame) else 'needs_certified_daily_price_bounds',
        universe_columns=list(frame.columns), universe_rows=len(frame), daily_price_sources=files,
        manifest=dict(path=str(manifest), sha256=sha(manifest)),
        v2_projection=dict(path=str(Path(project_stock_day.__code__.co_filename)), sha256=sha(project_stock_day.__code__.co_filename)),
        missing_columns=sorted(required-set(frame.columns)),
        rule_qualification='full legal endpoints require time-valid daily bands or an explicit certified absent-band state')


def main():
    global TABLES, INDICES, METADATA, CONFIG, ENGINE, COLUMNS, MODE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('preflight', 'pilot', 'sample', 'difference'), required=True)
    parser.add_argument('--pilot-receipt', type=Path)
    parser.add_argument('--price-reference', type=Path)
    parser.add_argument('--runtime-cache', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if os.environ.get('USER') != 'wenjie' or os.name != 'posix':
        parser.error('execution requires wenjie')
    if args.output.suffix != '.gz':
        parser.error('derived receipt must use gzip JSON')
    MODE = args.mode
    if MODE == 'preflight':
        result = price_bound_input_audit(cfg())
        result.update(code_revision=subprocess.check_output(['git','rev-parse','HEAD'], text=True).strip(),
                      script_sha256=sha(__file__))
        save_receipt(args.output, result)
        print(json.dumps(result), flush=True)
        return 0 if result['status'] == 'available' else 2
    if args.price_reference is None:
        parser.error('factor audit requires a certified price reference receipt')
    if args.runtime_cache is None:
        parser.error('factor audit requires the existing compiled-runtime identity')
    import importlib.metadata as packages
    from algobench.event_prestate_accel import NUMBA_EVENT_PRESTATE_AVAILABLE
    if not NUMBA_EVENT_PRESTATE_AVAILABLE:
        raise ValueError('G0 depth audit requires the registered Numba runtime')
    runtime_manifest = json.loads(args.runtime_cache.read_text())
    required_packages = ('numpy', 'pandas', 'pyarrow', 'numba', 'llvmlite')
    runtime_versions = {name: packages.version(name) for name in required_packages}
    registered_versions = {item['package']: item['version'] for item in runtime_manifest['packages']}
    if any(runtime_versions[name] != registered_versions[name] for name in required_packages):
        raise ValueError('compiled runtime versions differ from registered cache')
    price_receipt = json.loads(args.price_reference.read_text())
    if price_receipt['date'] != DAY or price_receipt['status'] != 'passed':
        raise ValueError('daily price reference has not passed existing-price checks')
    reference_item = price_receipt['reference']
    if sha(reference_item['path']) != reference_item['sha256']:
        raise ValueError('daily price reference checksum differs')
    price_metadata = pd.read_parquet(reference_item['path']).set_index('code')
    source = pd.read_csv(STATIC).fillna('')
    groups = dependency_groups(source)
    candidates = source.loc[groups.eq('G0')]
    COLUMNS = tuple(candidates.column)
    fingerprint = {name: sha(ROOT / path) for name, path in {
        'script': Path(__file__).relative_to(ROOT).as_posix(), 'static': str(STATIC.relative_to(ROOT)),
        'visible': 'lv2_snapshot_workspace/src/snapshot/replay/visible.py',
        'contract': '因子/algobench/src/algobench/visible_factor_contract.py',
        'engine': '因子/algobench/src/algobench/formal_engine.py',
        'reduction': '因子/algobench/src/algobench/formal_proxy_bank.py'}.items()}
    fingerprint['price_reference_receipt'] = sha(args.price_reference)
    fingerprint['runtime_cache'] = sha(args.runtime_cache)
    prior = None
    if MODE != 'pilot':
        if args.pilot_receipt is None:
            parser.error('sample/difference requires a passed pilot receipt')
        prior = read_receipt(args.pilot_receipt)
        if prior['fingerprint'] != fingerprint or prior['status'] != 'passed':
            raise ValueError('pilot identity or stop condition forbids expansion')
        if prior['full_day_estimated_seconds'] > 3600:
            raise ValueError('full-day estimate exceeds authorized one-hour limit')
    import pyarrow as pa
    pa.set_cpu_count(1)
    begin = time.perf_counter()
    sources = {}
    for table in ('order', 'trade', 'cancel'):
        manifest = OLD / 'szse-input' / f'{table}-complete.json'
        sources[table] = dict(path=str(manifest), sha256=sha(manifest))
        TABLES[table] = load_raw(manifest.parent, table)
        INDICES[table] = TABLES[table].groupby('code', sort=False).indices
    metadata = universe(DAY, 'XSHE').set_index('code').join(
        price_metadata[['prev_close','limit_down','limit_up','band_status']], how='left')
    METADATA = metadata.to_dict('index')
    risk_exceptions = []
    for item in price_receipt['ratio_exceptions']:
        code = item['code']
        daily_st = METADATA.get(code, {}).get('is_st')
        daily_st = None if pd.isna(daily_st) else bool(daily_st)
        matching = []
        for percent in (5, 10, 20):
            from algobench.sse_original_order_rules import half_up_ratio
            previous = int(round(price_metadata.at[code, 'prev_close']*100))
            if (half_up_ratio(previous,100-percent),half_up_ratio(previous,100+percent)) == (item['actual_down_tick'],item['actual_up_tick']):
                matching.append(percent)
        risk_exceptions.append(dict(item, cached_daily_is_st=daily_st, actual_matching_percent=matching,
            explanation='instrument special_type does not establish the effective daily risk status; retain verified daily_bar bounds'))
    CONFIG = cfg()
    window = load_formal_evaluation_specs(ROOT / '因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml').factor_windows['open5m_v1']
    gate = load_frozen_gate_bundle(PARAMETERS, window_spec=window)
    catalog = PreregisterCatalog.from_path(ROOT / 'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml',
        frozen_parameters_path=PARAMETERS, window_spec=window)
    ENGINE = source_projection_engine(catalog, build_formal_scorer_registry(), EngineConfig(
        phase='score', event_replay_mode='fused', pair_scoring_mode='stream', response_execution_mode='optimized',
        window_spec=window, output_root=LEGACY / f'orig-{DAY}',
        pair_candidate_window_seconds=gate.gate.pair_horizon_seconds,
        pair_candidate_window_events=gate.gate.event_horizon, quantity_gate_fraction=gate.gate.quantity_gate_fraction,
        limit_price_gate_ticks=gate.gate.limit_price_gate_ticks, response_lookback_seconds=gate.gate.response_lookback_seconds,
        frozen_gate_bundle_hash=gate.bundle_sha256), tuple(candidates.source_record_id[candidates.source_record_id.ne('')].unique()))
    if ENGINE.historical_baseline_kinds:
        raise ValueError('candidate source scope unexpectedly requires historical baselines')
    reference, reference_sources = reference_values(COLUMNS)
    read_seconds = time.perf_counter() - begin
    price_qualified = set(metadata.index[metadata.band_status.eq('known')])
    available = sorted((set(INDICES['order']) & price_qualified & set(reference.index)) - {'302132'})
    if MODE == 'pilot':
        codes = ['000001', '000636', '300750']
    elif MODE == 'sample':
        activity = pd.read_csv(ROOT / 'reports/2026-10/2026-10-16-sse-factor-error-evidence/Z-stock-day-counts.csv', dtype={'code':str})
        codes = set(activity.loc[activity.Z.gt(0) & activity.code.isin(available), 'code'])
        for prefix in ('000', '001', '002', '003', '300', '301', '302'):
            ranked = activity.loc[activity.code.str.startswith(prefix) & activity.code.isin(available)].sort_values(['N', 'code'])
            codes.update(ranked.code.iloc[np.linspace(0, len(ranked)-1, min(5, len(ranked)), dtype=int)])
        ranked = activity.loc[activity.code.isin(available)].sort_values(['N', 'code'])
        codes.update(ranked.code.iloc[np.linspace(0, len(ranked)-1, 20, dtype=int)])
        required = set(activity.loc[activity.Z.gt(0) & activity.code.isin(available), 'code'])
        optional = sorted(codes - required)
        codes = sorted(required | {optional[i] for i in np.linspace(0, len(optional)-1, 50-len(required), dtype=int)})
    else:
        codes = available
    compute_begin = time.perf_counter()
    with ProcessPoolExecutor(max_workers=1 if MODE == 'pilot' else 16, mp_context=multiprocessing.get_context('fork')) as pool:
        records = list(pool.map(worker, codes, chunksize=1))
    compute_seconds = time.perf_counter() - compute_begin
    complete = [r for r in records if r['status'] == 'complete']
    failures = [r for r in records if r['status'] != 'complete']
    mismatches = sorted(set().union(*(set(r['comparison']['mismatched_columns']) for r in complete if r['comparison'])))
    single_scenario_seconds = sum(r['wall_seconds'] - sum(r['scenario_seconds'][1:]) for r in complete)
    estimate = read_seconds + single_scenario_seconds / len(complete) * len(available) / 16 if complete else None
    status = ('stopped_P_dependence' if len(mismatches) > .1 * len(COLUMNS) else
              'stopped_one_hour' if estimate is not None and estimate > 3600 else 'incomplete' if failures else 'passed')
    metrics = []
    selected_codes = [r['code'] for r in complete]
    values = pd.DataFrame([r['values'] for r in complete], index=selected_codes)
    for column in COLUMNS:
        summary = error_summary(reference.loc[selected_codes, column], values[column], scale_reference=reference[column]) if complete else {}
        position = summary.pop('maximum_position', None)
        summary.update(column=column, maximum_code=selected_codes[position] if position is not None else None,
            affected_stock_day_fraction=1-summary['equal_fraction'] if complete else None)
        metrics.append(summary)
    output = dict(schema='visible-factor-dependency-audit-v1', date=DAY, mode=MODE, status=status,
        code_revision=subprocess.check_output(['git','rev-parse','HEAD'], text=True).strip(), fingerprint=fingerprint,
        parameters=dict(path=str(PARAMETERS), sha256=sha(PARAMETERS)), new_queries=0, sources=sources,
        price_reference=dict(path=str(args.price_reference), sha256=sha(args.price_reference),
            statuses=price_metadata.band_status.value_counts().to_dict(),
            excluded_codes=sorted(set(INDICES['order'])-price_qualified), risk_exceptions=risk_exceptions),
        runtime=dict(path=str(args.runtime_cache), sha256=sha(args.runtime_cache), packages=runtime_versions,
                     numeric_replay_available=NUMBA_EVENT_PRESTATE_AVAILABLE),
        reference_sources=reference_sources, columns=list(COLUMNS), candidate_count=len(COLUMNS),
        static_group_counts=groups.value_counts().to_dict(), mismatched_columns=mismatches,
        failures=failures, records=records, metrics=metrics, requested_stock_days=len(codes),
        complete_stock_days=len(complete), read_seconds=read_seconds, compute_seconds=compute_seconds,
        compute_cpu_seconds=sum(r['cpu_seconds'] for r in records), full_day_stocks=len(available),
        full_day_estimated_seconds=estimate, wall_seconds=time.perf_counter()-begin,
        pilot_receipt=dict(path=str(args.pilot_receipt), sha256=sha(args.pilot_receipt)) if prior else None)
    for record in records:
        if record['status'] == 'complete':
            record['values'] = [record['values'][column] for column in COLUMNS]
    save_receipt(args.output, output)
    print(json.dumps({k: output[k] for k in ('status','mismatched_columns','failures','complete_stock_days',
        'read_seconds','compute_seconds','full_day_estimated_seconds')}), flush=True)
    return 0 if status == 'passed' else 2


if __name__ == '__main__':
    raise SystemExit(main())
