"""Audit signed ST transitions and five minute/snapshot boundary samples."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / '因子/algobench/src'), str(REPO / 'lv2_snapshot_workspace/src')]

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

import factor_candidates_round10_support as support
from algobench.anchors.rqdata_fetch import _sha256_file
from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from run_factor_candidates_round8 import native_readback
from run_factor_candidates_round8_reopen import load_states
from sirui_trading_window import BEIJING

SUSPENSIONS = Path('/home/wangly/hdd-store/outputs/sirui/imported/wenjie/factor-candidates-reference/fc-round8-suspensions-20261102-r01')
IMPORTED = Path('/home/wangly/hdd-store/outputs/sirui/imported/wenjie')


def records(frame):
    return json.loads(frame.to_json(orient='records', force_ascii=False))


def st_transitions(frame, calendar, forward_targets, reverse_rows):
    f = frame.sort_values(['code', 'date']).copy()
    indexed = f.set_index(['code', 'date'])
    grouped = f.groupby('code', sort=False)
    f['previous_is_st'] = grouped.is_st.shift()
    f['previous_pool_date'] = grouped.date.shift()
    formal = f.date.between('2024-01-02', '2026-10-30')
    pairs = formal & f.previous_pool_date.notna()
    missing = pairs & (f.is_st.isna() | f.previous_is_st.isna())
    changed = pairs & ~missing & f.is_st.ne(f.previous_is_st)
    events = f.loc[changed].copy()
    events['direction'] = events.previous_is_st.astype(int).astype(str) + '→' + events.is_st.astype(int).astype(str)
    events['year'] = events.date.str[:4]
    counts = events.groupby(['direction', 'year', 'market', support.BOARD], observed=True).agg(
        changes=('code', 'size'), suspended=('is_suspended', 'sum')).reset_index()
    counts['not_suspended'] = counts.changes - counts.suspended
    next_day = dict(zip(calendar, calendar[1:]))
    prev_day = dict(zip(calendar[1:], calendar))
    segments = []
    for code, rows in pd.DataFrame(reverse_rows).groupby('code', sort=False):
        segment = []
        for row in rows.sort_values('date').to_dict('records'):
            if segment and next_day.get(segment[-1]['date']) != row['date']:
                segments.append(segment)
                segment = []
            segment.append(row)
        if segment:
            segments.append(segment)
    singleton_keys = {(rows[0]['code'], rows[0]['date']) for rows in segments if len(rows) == 1}
    targets = {(r['code'], r['date']): 'round10_forward24' for r in forward_targets}
    targets.update({key: 'round10_reverse52' for key in singleton_keys})
    traces, exceptions, event_rows = [], [], []
    for row in events.to_dict('records'):
        code, day = row['code'], row['date']
        main_2023 = row[support.BOARD] == '主板' and day <= '2026-07-03'
        trace = []
        for offset, date in [(-1, prev_day.get(day)), (0, day), (1, next_day.get(day))]:
            if date is None or (code, date) not in indexed.index:
                trace.append(dict(offset=offset, date=date, source_available=False))
                continue
            source = indexed.loc[(code, date)]
            item = records(source[['is_st', 'is_suspended', 'volume', support.LIMIT, 'special_type']].to_frame().T)[0]
            item.update(offset=offset, date=date, source_available=True)
            trace.append(item)
        expected_t = '5%' if row['previous_is_st'] == 1 else '10%'
        following = next_day.get(day)
        expected_next = '5%' if row['is_st'] == 1 and following is not None and following <= '2026-07-03' else '10%'
        band_pass = (trace[1].get(support.LIMIT) == expected_t and trace[2].get(support.LIMIT) == expected_next)
        result = dict(code=code, date=day, market=row['market'], board=row[support.BOARD], direction=row['direction'],
                      suspended=bool(row['is_suspended']), volume=None if pd.isna(row['volume']) else float(row['volume']),
                      previous_pool_date=row['previous_pool_date'], calendar_adjacent=prev_day.get(day) == row['previous_pool_date'],
                      marker=targets.get((code, day)), main_2023=main_2023)
        event_rows.append(result)
        if main_2023:
            traces.append(dict(**result, trace=trace, expected_t=expected_t, expected_next=expected_next, band_pass=band_pass))
            if not row['is_suspended'] and row['volume'] > 0:
                current_expected = '5%' if row['is_st'] == 1 else '10%'
                if trace[1].get(support.LIMIT) != current_expected:
                    exceptions.append(dict(**result, trace=trace, expected_trading_day_band=current_expected))
    retirement = []
    for row in reverse_rows:
        if (row['code'], row['date']) in singleton_keys:
            continue
        source = indexed.loc[(row['code'], row['date'])]
        retirement.append(dict(code=row['code'], date=row['date'], market=row['market'],
                               suspended=bool(source.is_suspended), volume=None if pd.isna(source.volume) else float(source.volume),
                               limit_category=str(source[support.LIMIT])))
    retire = pd.DataFrame(retirement)
    retirement_groups = retire.groupby(['code', 'market'], observed=True).agg(
        first=('date', 'min'), last=('date', 'max'), rows=('date', 'size'), suspended=('suspended', 'sum')).reset_index()
    retirement_groups['trading_rows'] = retirement_groups.rows - retirement_groups.suspended
    retirement_groups['excess_over_14'] = retirement_groups.rows - 14
    present = {(r['code'], r['date']) for r in event_rows}
    verified = bool(event_rows and all(r['suspended'] and r['calendar_adjacent'] for r in event_rows)
                    and all(r['band_pass'] for r in traces) and not exceptions and set(targets) <= present)
    return dict(status='verified_suspension_day_changes' if verified else 'to_check',
                changes=len(events), suspended_changes=int(events.is_suspended.sum()),
                formal_st_missing=int(f.loc[formal, 'is_st'].isna().sum()), adjacent_pairs_with_missing=int(missing.sum()),
                counts=records(counts), events=event_rows, main_2023_traces=traces, trading_day_mismatches=exceptions,
                missing_target_events=[dict(code=k[0], date=k[1], marker=v) for k, v in targets.items() if k not in present],
                target_counts=dict(forward24=len(forward_targets), reverse52=len(singleton_keys)),
                retirement_rows=retirement, retirement_groups=records(retirement_groups),
                retirement_suspended=int(retire.suspended.sum()), retirement_trading=int((~retire.suspended).sum()))


def check_st():
    original, panel = support.controls(preserve_missing_bands=True)
    raw = support.references(original, daily_columns=('volume',))
    manifest, states, proof = load_states(SUSPENSIONS)
    f = panel.merge(raw, on=['date', 'code'], how='left', validate='one_to_one').merge(states, on=['date', 'code'], how='left', validate='one_to_one')
    if f.is_suspended.isna().any():
        raise ValueError('signed suspension state missing from original pool')
    prior = json.loads((REPO / 'research/factor-candidates/reviews/2026-11-03-batch1c-ruleset03-acceptance.json').read_text())
    forward = prior['checks']['forward_summary']
    result = st_transitions(f, original['calendar'], forward, prior['checks']['reverse'])
    result.update(rows=len(f), missing_limit_rows=int(f[support.LIMIT].isna().sum()), source_suspensions_manifest_sha256=_sha256_file(SUSPENSIONS / 'manifest.json'),
                  source_import_proof=proof, source_input_manifest_sha256=original['source_manifest_sha256'],
                  source_control_manifest_sha256=_sha256_file(support.R01 / 'values/manifest.json'),
                  suspension_days=len(manifest['calendar']), new_doris_queries=0)
    return result


def boundary_comparison(trades, snapshots, day, minute_1457, minute_1458):
    times = pd.to_datetime(trades.data_time, format='ISO8601')
    qty = pd.to_numeric(trades.qty, errors='raise')
    clocks = pd.to_datetime(snapshots.source_event_time, format='ISO8601')
    b56, b57, close = [pd.Timestamp(day + ' ' + t) for t in ('14:56:00', '14:57:00', '15:00:00')]
    prior56, prior57 = clocks.loc[clocks < b56], clocks.loc[clocks < b57]
    if prior56.empty or prior57.empty:
        raise ValueError('snapshot boundary has no preceding frame in authorized window')
    s56, s57 = prior56.max(), prior57.max()
    tail = int(qty.loc[(times > s57) & (times < b57)].sum())
    whole = int(qty.loc[(times > s56) & (times <= s57)].sum())
    before_close = int(((times >= b57) & (times < close)).sum())
    return dict(snapshot_before_1456=str(s56), snapshot_before_1457=str(s57),
                minute_1457_volume=int(minute_1457), minute_1458_volume=int(minute_1458),
                expected_1457_volume=whole, expected_1458_volume=tail,
                match_1457=whole == int(minute_1457), match_1458=tail == int(minute_1458),
                pre_closing_match_trade_rows=before_close,
                passed=whole == int(minute_1457) and tail == int(minute_1458) and before_close == 0)


def signed_sample_minutes(sample, seen):
    source = Path(sample['path'])
    relative = source.relative_to('/home/wenjie/hdd-store/outputs/sirui/published')
    path = IMPORTED / relative
    if path.stat().st_size > 64 * 1024**2:
        raise ValueError('minute reference exceeds bounded shard budget')
    if str(path) not in seen:
        actual = _sha256_file(path)
        if actual != sample['sha256']:
            raise ValueError('accepted round6 minute payload differs in wangly import')
        seen[str(path)] = actual
    rq_code = sample['code'] + '.' + sample['market']
    table = pq.read_table(path, filters=[('rq_code', '=', rq_code)], columns=['rq_code', 'timestamp', 'volume', 'close'], use_threads=False).to_pandas()
    clocks = pd.to_datetime(table.timestamp, format='ISO8601')
    if len(table) != 240 or clocks.duplicated().any() or not clocks.dt.strftime('%Y-%m-%d').eq(sample['date']).all():
        raise ValueError('minute sample 240-bar key contract differs')
    return table.assign(clock=clocks.dt.strftime('%H:%M:%S')).set_index('clock')


def batch2_metadata():
    """Inspect sealed import metadata without rescanning payloads or downloading."""
    bindings = [
        ('minutes', 'rqdata-1m/rq1m-full-20261031-r01',
         '213a273157b8a35dbc218afc474958fb69e532d6d80a2c1536a8faf8509902ed',
         '1fdbbf7df987e24e99b07b9eafec37125f2d88bdb9a4aa518232fe56ccc8bc4f'),
        ('components', 'rqdata-index-components/rq-components-202312-202610-r01',
         'a1d39b5c89a7bb7194767f7aa3926e8dec2c349777b30fcafe66a532c228e41d',
         'c939bf4d07b17cdb3b996dc4ef7f2ca521a7bc612a205cfae7b1b954be3f13a2'),
        ('contracts', 'rqdata-futures-contracts/rq-futures-contracts-20261102-r01',
         '8b23e7892546ad62f3165021b028853dbb578188cfd461598abed91406a3ac7d',
         '121199cdfd45bd31205e811183f4e9cd1a9330bea169f39c53f81e42594933ee'),
        ('industry_reference', 'factor-candidates-reference/fc-batch1a-rq-20261102-r01',
         '1abaae96ad2a2d604b84801a0468b77ceade80d0e4df2ce559534137ebdcc0db',
         'eb361c5b593d7d32b6855c194a6e83222098d5244edc12b436d06b4443cf58cb'),
    ]
    results = []
    for name, relative, expected, transfer_sha in bindings:
        root = IMPORTED / relative
        publication = ObjectPublication.for_path(root)
        try:
            manifest = publication.read_json(root / 'manifest.json')
            actual = publication.readback_sha256(root / 'manifest.json')
            marker = publication.read_json(root / '_IMPORT_VERIFIED')
            transfer_actual = publication.readback_sha256(root / 'TRANSFER_MANIFEST.json')
            if actual != expected or marker['manifest_sha256'] != transfer_sha or transfer_actual != transfer_sha:
                raise ValueError('sealed manifest or import marker identity differs')
            scalar = {k: v for k, v in manifest.items() if isinstance(v, (str, int, float, bool)) or v is None}
            calendar = manifest.get('calendar', manifest.get('dates', []))
            results.append(dict(name=name, status='signed_metadata_verified', root=str(root), manifest_sha256=actual,
                                transfer_sha256=transfer_actual, import_marker=marker, fields=list(manifest), scalar=scalar,
                                calendar_summary=dict(count=len(calendar), first=calendar[0] if calendar else None,
                                                      last=calendar[-1] if calendar else None)))
        except (OSError, ValueError, KeyError) as exc:
            results.append(dict(name=name, status='to_check', root=str(root), error_type=type(exc).__name__, reason=str(exc)))
    return results


def check_boundaries():
    from snapshot.external_snapshot import external_gateway
    from snapshot.query_plan import QueryPlan
    from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range
    from snapshot.account_sql import account_sql_limit
    from audit_factor_candidates_gap_coverage import clock_offset
    prior = json.loads((REPO / 'research/factor-candidates/reviews/2026-11-02-round6-checks.json').read_text())
    selected = {(r['code'], r['date']) for r in prior['minute_comparisons'] if r['minute_1458_volume'] > 0}
    samples = [r for r in prior['minute_read']['records'] if (r['code'], r['date']) in selected]
    if len(samples) != 5:
        raise ValueError('approved five stock-day inventory differs')
    results, seen, telemetry = [], {}, []
    columns = ('code', 'source_event_time', 'source_time_basis', 'raw_fields_json', 'decoded_json', 'total_volume')
    for sample in samples:
        day, code = sample['date'], sample['code']
        minutes = signed_sample_minutes(sample, seen)
        metrics = StreamMetrics()
        plan = QueryPlan.for_research(day, [code], tables=('trade',), columns_by_table={'trade': ('code', 'data_time', 'qty', 'seq', 'channel_no')},
            data_time_intervals_by_table={'trade': (DataTimeInterval(day + ' 14:55:00', day + ' 15:00:01'),)})
        parts = load_table_code_range(plan.code_range_spec('trade', [code]), arrow_threads=4, metrics=metrics)
        trades = pd.concat(parts.values(), ignore_index=True) if parts else pd.DataFrame(columns=plan.columns_by_table['trade'])
        telemetry.append(dict(code=code, date=day, table='trade', **asdict(metrics)))
        if trades.duplicated(['channel_no', 'seq']).any():
            raise ValueError('duplicate native trade keys in approved sample')
        metrics = StreamMetrics()
        with external_gateway(day, columns, history=False, date_column='date', physical={}):
            plan = QueryPlan.for_research(day, [code], tables=('snapshot',), columns_by_table={'snapshot': columns},
                data_time_intervals_by_table={'snapshot': (DataTimeInterval(day + ' 14:55:00', day + ' 15:00:01'),
                                                          DataTimeInterval(day + ' 22:55:00', day + ' 23:00:01'))})
            parts = load_table_code_range(plan.code_range_spec('snapshot', [code]), arrow_threads=4, metrics=metrics)
        snapshots = pd.concat(parts.values(), ignore_index=True) if parts else pd.DataFrame(columns=columns)
        telemetry.append(dict(code=code, date=day, table='snapshot', **asdict(metrics)))
        offsets = [clock_offset(row, day)[0] for row in snapshots.to_dict('records')]
        snapshots['source_event_time'] = pd.to_datetime(snapshots.source_event_time, format='ISO8601') - pd.to_timedelta(offsets, unit='h')
        if not snapshots.source_event_time.between(pd.Timestamp(day + ' 14:55:00'), pd.Timestamp(day + ' 15:00:01'), inclusive='left').all():
            raise ValueError('snapshot native clock projection leaves authorized event window')
        result = boundary_comparison(trades, snapshots, day, minutes.loc['14:57:00', 'volume'], minutes.loc['14:58:00', 'volume'])
        result.update(code=code, date=day, market=sample['market'], trade_rows=len(trades), snapshot_rows=len(snapshots),
                      clock_offset_hours=sorted(set(offsets)), minute_reference=sample['path'], minute_sha256=sample['sha256'])
        results.append(result)
        print(json.dumps(dict(stage='minute_boundary_sample', code=code, date=day, passed=result['passed'])), flush=True)
    return dict(status='verified' if all(r['passed'] for r in results) else 'to_check', samples=results, telemetry=telemetry,
                source_files=seen, account_shared_sql_limit=account_sql_limit(),
                queries=sum(r['query_count'] for r in telemetry), raw_rows_persisted=0, new_rq_downloads=0,
                batch2_metadata=batch2_metadata(),
                clock_projection='Each returned source row independently checked with existing clock_offset; native 0h/8h ranges normalize to one authorized event interval')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['st', 'boundaries'])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args()
    start = datetime.now(BEIJING).isoformat()
    wall, cpu = time.perf_counter(), time.process_time()
    admission = support.require_admission(args.root, args.revision, 1 if args.stage == 'st' else 4)
    pa.set_cpu_count(1 if args.stage == 'st' else 4)
    pa.set_io_thread_count(1)
    path = args.root / 'result.json'
    if path.exists():
        raise ValueError('new audit RUN_ID required')
    result = check_st() if args.stage == 'st' else check_boundaries()
    receipt = dict(stage=args.stage, account='wangly', revision=args.revision, start=start, end=datetime.now(BEIJING).isoformat(),
                   admission=admission, result=result, wall_seconds=time.perf_counter() - wall, cpu_seconds=time.process_time() - cpu,
                   factor_outputs_written=0, new_rq_downloads=0)
    durable_json(path, receipt)
    native_readback(args.root, [dict(path=str(path), sha256=_sha256_file(path))])
    print(json.dumps(dict(stage=args.stage, status=result['status'], seconds=receipt['wall_seconds'])), flush=True)


if __name__ == '__main__':
    main()
