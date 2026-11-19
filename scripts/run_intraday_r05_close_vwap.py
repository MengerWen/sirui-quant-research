"""Sign strict 14:27–14:57 VWAP labels against the frozen R05 closing model."""
from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
import subprocess
from time import monotonic, process_time

import _bootstrap
import numpy as np
import pandas as pd

from prepare_szse344_model_inputs import SealedImport
from replay_baseline_d2e_fills import publish
from run_baseline_base_position import emit, logical_digest, seal_json, verified_payload
from run_baseline_fill_rules import verify_context
from run_intraday_r05_attribution import (
    PHASES, interval, read_signed_checkpoint, signed_frame, signed_json,
)
from run_intraday_r05_followup_prices import positive, rankics, summarize_frame


MARKETS = {'sse': '.XSHG', 'szse': '.XSHE'}
BASE = {
    'sse': ('prices-shanghai', 'dce30452d0c56a4b203bf3df75e804373c9822d055d2eeb4b823583977369be8'),
    'szse': ('prices', 'b39f13883288766084564a40c56f085ce4948eab907d0e6fb84e50568d5da985'),
}
BAR_FIELDS = ['rq_code', 'timestamp', 'volume', 'total_turnover']
ENTRY = (9 * 60 + 36,)
EXIT = tuple(range(14 * 60 + 28, 14 * 60 + 58))
EXCLUDED = EXIT[-1] + 1
SCOPE_BYTES = 192 << 20


def window_prices(bars, codes, minutes):
    window = bars.loc[bars.minute.isin(minutes)]
    volume, turnover = window.volume, window.total_turnover
    traded = positive(volume) & positive(turnover)
    valid = traded | (volume.eq(0) & turnover.eq(0))
    totals = window.assign(valid=valid).groupby('rq_code', sort=False).agg(
        bars=('minute', 'size'), valid=('valid', 'all'), volume=('volume', 'sum'),
        turnover=('total_turnover', 'sum')).reindex(codes)
    complete = totals.bars.eq(len(minutes))
    well_formed = totals.valid.eq(True)
    has_trade = positive(totals.volume) & positive(totals.turnover)
    price = (totals.turnover / totals.volume).where(complete & well_formed & has_trade)
    status = np.select(
        [~complete, ~well_formed, ~has_trade], ['incomplete_minutes', 'invalid_values', 'no_trade'],
        default='covered')
    return price, pd.Series(status, index=codes)


def close_prices(bars, codes, source_available):
    if bars.duplicated(['rq_code', 'minute']).any():
        raise ValueError('Duplicate signed stock minute')
    entry, entry_status = window_prices(bars, codes, ENTRY)
    exit_, exit_status = window_prices(bars, codes, EXIT)
    extra = bars.loc[bars.minute.eq(EXCLUDED) & positive(bars.volume), 'rq_code']
    return pd.DataFrame({
        'entry_vwap': entry, 'exit_vwap': exit_, 'vwap': exit_ / entry - 1,
        'entry_vwap_status': entry_status.where(source_available, 'source_missing'),
        'exit_vwap_status': exit_status.where(source_available, 'source_missing'),
        'extra_traded_minute': codes.isin(extra),
    }, index=codes)


def source_counts_match(coverage, counts):
    # The published coverage index omits the row count for signed prior shards.
    prior_without_total = coverage.status.eq('prior') & coverage.rows.isna()
    return bool((counts.eq(coverage.rows) | (prior_without_total & counts.gt(0))).all())


class MinuteSource:
    def __init__(self, objects):
        self.objects = objects
        full, prior = SealedImport('full'), SealedImport('prior')
        self.full = full
        self.runs = {source.root.name: source for source in (full, prior)}
        rows = full.json('coverage_index.json')['files']
        self.coverage = {Path(row['path']).stem: row for row in rows}
        if len(self.coverage) != len(rows):
            raise ValueError('Duplicate signed minute coverage date')
        self.identity = dict(full=full.identity, prior=prior.identity,
                             coverage=full.record('coverage_index.json'))

    def prices(self, day, codes):
        coverage = self.coverage[day]
        receipt = self.full.record(coverage['path'])
        if receipt['sha256'] != coverage['sha256']:
            raise ValueError(f'Coverage receipt mismatch for {day}')
        index = signed_frame(receipt, self.objects)
        if len(index) != coverage['rows'] or not index.date.eq(day).all():
            raise ValueError(f'Coverage size or date mismatch for {day}')
        selected = index.set_index('rq_code', verify_integrity=True).reindex(codes)
        served = selected.status.isin(['returned', 'prior'])
        if not selected.loc[served, ['run_id', 'path']].notna().all().all():
            raise ValueError(f'Missing signed origin for {day}')

        pieces = []
        receipts = [receipt]
        for (run, path), group in selected.loc[served].groupby(['run_id', 'path']):
            receipt = self.runs[run].record(path)
            data = signed_frame(receipt, self.objects, columns=BAR_FIELDS)
            data = data.loc[data.rq_code.isin(group.index)]
            counts = data.groupby('rq_code', sort=False).size().reindex(group.index, fill_value=0)
            if not source_counts_match(group, counts):
                raise ValueError(f'Minute coverage changed: {day}/{path}')
            end = pd.to_datetime(data.timestamp)
            if end.dt.tz is not None:
                end = end.dt.tz_convert('Asia/Shanghai').dt.tz_localize(None)
            if not end.dt.normalize().eq(pd.Timestamp(day)).all() or not end.eq(end.dt.floor('min')).all():
                raise ValueError(f'Invalid stock minute timestamp: {day}/{path}')
            minute = end.dt.hour * 60 + end.dt.minute
            keep = minute.isin((*ENTRY, *EXIT, EXCLUDED))
            pieces.append(data.loc[keep, ['rq_code', 'volume', 'total_turnover']].assign(minute=minute[keep]))
            receipts.append(receipt)
        bars = pd.concat(pieces, ignore_index=True) if pieces else pd.DataFrame({
            'rq_code': pd.Series(dtype=str), 'volume': pd.Series(dtype=float),
            'total_turnover': pd.Series(dtype=float), 'minute': pd.Series(dtype=int),
        })
        return close_prices(bars, codes, served), dict(
            objects=len(receipts), bytes=sum(row['bytes'] for row in receipts),
            sha256=logical_digest(receipts))


def market_result(panel, old_rankic):
    rankic = rankics(panel)
    for key in old_rankic:
        if key.startswith('common_') or key in ('own_vwap', 'paired_vwap', 'paired_mid_for_vwap'):
            continue
        old_count, old_value = old_rankic[key]
        count, value = rankic[key]
        if count != old_count or ((value is None) != (old_value is None)):
            raise ValueError(f'Unchanged RankIC coverage differs: {key}')
        if value is not None:
            np.testing.assert_allclose(value, old_value, rtol=1e-10, atol=1e-12)
    valid = int(panel.vwap.notna().sum())
    curve = {str(band): dict(candidates=len(group), **summarize_frame(group, ['vwap']))
             for band, group in panel.groupby('band')}
    if sum(row['vwap'][0] for row in curve.values()) != valid:
        raise ValueError('Strict VWAP curve and label coverage differ')
    return dict(candidates=len(panel), valid=valid,
                entry_status=dict(Counter(panel.entry_vwap_status)),
                exit_status=dict(Counter(panel.exit_vwap_status)),
                extra_traded_minute=int(panel.extra_traded_minute.sum()), curve=curve, rankic=rankic,
                tails={str(tail): summarize_frame(panel.loc[panel['tail'].eq(tail)], ['vwap'])['vwap']
                       for tail in (1, -1)})


def day_result(day, base, minutes):
    panels = {}
    for market, (labels, old) in base.items():
        panel = labels[day].copy()
        panel.index = pd.Index(panel.code + MARKETS[market], name='rq_code')
        panel['market'] = market
        panels[market] = panel
    codes = pd.Index(np.concatenate([panel.index for panel in panels.values()]), name='rq_code')
    if codes.has_duplicates:
        raise ValueError(f'Duplicate frozen candidate for {day}')
    prices, inputs = minutes.prices(day, codes)
    rows = {}
    for market, panel in panels.items():
        panel = panel.drop(columns='vwap').join(prices, validate='one_to_one')
        rows[market] = market_result(panel, base[market][1][day])
        panels[market] = panel.drop(columns='extra_traded_minute').reset_index(drop=True)
    return dict(date=day, inputs=inputs, markets=rows), pd.concat(panels.values(), ignore_index=True)


def month_baseline(month, indices, objects):
    base, dates, receipts = {}, None, {}
    for market, index in indices.items():
        receipt = index['files'][month]
        value = verified_payload(signed_json(receipt['path'], receipt['sha256']))
        close = [row for row in value['rows'] if row['horizon'] == row['window'] == 'close']
        old = {row['date']: row['rankic'] for row in close}
        labels = signed_frame(value['labels'], objects)
        if len(labels) != value['label_rows'] or labels.duplicated(['date', 'horizon', 'code']).any():
            raise ValueError(f'Invalid signed R09 label keys: {market}/{month}')
        labels = {day: panel for day, panel in labels.loc[labels.horizon.eq('close')].groupby('date')}
        if list(labels) != sorted(old) or sorted(old) != value['dates'] or len(close) != len(old):
            raise ValueError(f'Closing label calendar mismatch: {market}/{month}')
        if dates is not None and dates != value['dates']:
            raise ValueError(f'Market calendars differ: {month}')
        if any(panel.vwap.notna().any() for panel in labels.values()):
            raise ValueError(f'Expected frozen closing VWAP gap: {market}/{month}')
        base[market], dates = (labels, old), value['dates']
        receipts[market] = dict(prices=receipt, labels=value['labels'])
    return dates, base, receipts


def stat(values):
    points = np.array([value for _, value in values], dtype=float)
    return dict(observations=sum(count for count, _ in values), **interval(np.zeros(len(points)), points))


def summarize_days(rows):
    out = []
    for market in MARKETS:
        for phase, (lo, hi) in PHASES.items():
            part = [r['markets'][market] for r in rows if lo <= r['date'] <= hi]
            if not part:
                continue
            scans = [row['rankic'] for row in part]
            paired = lambda key: np.array([row[key][1] for row in scans], dtype=float)
            curve = {}
            for band in sorted(set().union(*(row['curve'] for row in part)), key=int):
                groups = [row['curve'].get(band, dict(candidates=0, vwap=[0, None])) for row in part]
                curve[band] = dict(candidates=sum(g['candidates'] for g in groups),
                                   vwap=stat([g['vwap'] for g in groups]))
            counts = {key: dict(sum((Counter(row[key]) for row in part), Counter()))
                      for key in ('entry_status', 'exit_status')}
            out.append(dict(market=market, phase=phase, days=len(part),
                            candidates=sum(row['candidates'] for row in part),
                            valid=sum(row['valid'] for row in part),
                            min_day_coverage=min(row['valid'] / row['candidates'] for row in part),
                            extra_traded_minute=sum(row['extra_traded_minute'] for row in part),
                            curve=curve, tails={key: stat([r['tails'][key] for r in part]) for key in ('1', '-1')},
                            rankic={key: stat([row[key] for row in scans]) for key in scans[0]},
                            vwap_minus_mid=interval(paired('paired_mid_for_vwap'), paired('paired_vwap')),
                            **counts))
    return out


def saved_month(value, month, objects):
    rows = value['rows']
    labels = signed_frame(value['labels'], objects)
    if labels.duplicated(['date', 'market', 'code']).any() or not labels.horizon.eq('close').all():
        raise ValueError(f'Duplicate or wrong R09 keys in {month}')
    if not all(row['date'].startswith(month) for row in rows):
        raise ValueError(f'Signed date is outside {month}')
    expected = {(r['date'], market): (v['candidates'], v['valid'])
                for r in rows for market, v in r['markets'].items()}
    observed = {key: (len(part), int(part.vwap.notna().sum()))
                for key, part in labels.groupby(['date', 'market'])}
    if len(expected) != len(rows) * len(MARKETS) or expected != observed:
        raise ValueError(f'Signed R09 date or coverage changed: {month}')
    return rows


def reused_revisions(args, selected):
    reuse = set(args.reuse_month)
    if not reuse and not args.reuse_revision:
        return {}
    if not reuse or not args.reuse_revision or not reuse.issubset(selected) or args.benchmark_day:
        raise ValueError('Specify the exact signed months and their compatible previous revision')
    if subprocess.run(['git', 'merge-base', '--is-ancestor', args.reuse_revision, args.revision]).returncode:
        raise ValueError('The previous checkpoint revision is outside the published history')
    changed = set(subprocess.check_output(
        ['git', 'diff', '--name-only', args.reuse_revision, args.revision], text=True).splitlines())
    if any(not p.endswith('.md') and p not in (
            'scripts/run_intraday_r05_close_vwap.py', 'scripts/tests/test_intraday_r05_close_vwap.py'
    ) for p in changed):
        raise ValueError('The reused checkpoint has different scientific dependencies')
    return {month: args.reuse_revision for month in sorted(reuse)}


def run(args):
    account, control, output, objects, scope = verify_context(
        args, run_name='intraday-r05-close-vwap', output_limit=SCOPE_BYTES)
    if account != 'wangly' or not 1 <= args.workers <= scope['cores']:
        raise ValueError('Use the signed import account and a bounded worker count')
    control.mkdir(exist_ok=True)
    minutes = MinuteSource(objects)
    old_root = output.parent / 'wangly-intraday-r05-followup-20261119-01a1f382'
    indices, old = {}, {}
    for market, (lane, digest) in BASE.items():
        path = old_root / lane / 'summary.json'
        old[market] = dict(path=str(path), sha256=digest)
        indices[market] = verified_payload(signed_json(path, digest))
    identity = dict(schema='intraday-r05-strict-close-vwap-v1', revision=args.revision,
                    prices=old, minutes=minutes.identity,
                    entry_end_minutes=list(ENTRY), exit_end_minutes=list(EXIT))
    months = sorted(indices['sse']['files'])
    if len(months) != 28 or months != sorted(indices['szse']['files']):
        raise ValueError('Unexpected R05 full calendar')
    selected = sorted({day[:7] for day in args.benchmark_day} or set(args.month) or set(months))
    if not set(selected).issubset(months):
        raise ValueError('Requested month outside R05 full calendar')
    previous_revisions = reused_revisions(args, selected)

    began, cpu = monotonic(), process_time()
    emit('strict_close_start', selected=selected, scope=scope, workers=args.workers, identity=identity)
    files, rows, signed_bytes = {}, [], 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for month in selected:
            tick = monotonic()
            index = output / f'close-{month}.json'
            month_identity = dict(identity, revision=previous_revisions.get(month, args.revision))
            checkpoint = None if args.benchmark_day else read_signed_checkpoint(index, month_identity)
            if month in previous_revisions and checkpoint is None:
                raise ValueError(f'Required compatible checkpoint absent: {month}')
            if checkpoint is None:
                dates, base, receipts = month_baseline(month, indices, objects)
                if args.benchmark_day:
                    dates = [day for day in dates if day in args.benchmark_day]
                payloads = list(pool.map(partial(day_result, base=base, minutes=minutes), dates))
                day_rows = [r for r, _ in payloads]
                if not args.benchmark_day:
                    labels = pd.concat([frame for _, frame in payloads], ignore_index=True)
                    local = control / f'labels-{month}.parquet'
                    labels.to_parquet(local, index=False, compression='zstd')
                    if signed_bytes + local.stat().st_size > SCOPE_BYTES:
                        raise ValueError('Strict VWAP projected publication exceeds admission budget')
                    label_receipt = publish(local, output / local.name, objects)
                    value = dict(identity=identity, base=receipts, rows=day_rows, labels=label_receipt)
                    receipt = seal_json(control / index.name, index, value, objects)
                    files[month] = receipt
                    signed_bytes += receipt['bytes'] + label_receipt['bytes']
                    local.unlink()
                    (control / index.name).unlink()
            else:
                value, receipt = checkpoint
                day_rows = saved_month(value, month, objects)
                files[month] = receipt
                signed_bytes += receipt['bytes'] + value['labels']['bytes']
            rows.extend(day_rows)
            emit('strict_close_month', month=month, days=len(day_rows), reused=checkpoint is not None,
                 input_bytes=sum(r['inputs']['bytes'] for r in day_rows), signed_bytes=signed_bytes,
                 wall_seconds=monotonic() - tick)
    if args.benchmark_day and {r['date'] for r in rows} != set(args.benchmark_day):
        raise ValueError('Not all requested benchmark dates exist')
    if not args.benchmark_day and selected == months:
        dates = [r['date'] for r in rows]
        if len(dates) != 566 or dates != sorted(set(dates)) or (dates[0], dates[-1]) != ('2024-07-01', '2026-10-30'):
            raise ValueError('Strict VWAP output must contain all 566 dates exactly once')
        index = output / 'summary.json'
        value = dict(identity=identity, files=files, days=len(rows), signed_bytes=signed_bytes,
                     input_bytes=sum(r['inputs']['bytes'] for r in rows), summary=summarize_days(rows),
                     r09_inventory_sidecar=indices['sse']['r09_inventory_sidecar'],
                     previous_revisions=previous_revisions)
        checkpoint = read_signed_checkpoint(index, identity)
        if checkpoint is None:
            local = control / index.name
            receipt = seal_json(local, index, value, objects)
            local.unlink()
        else:
            stored, receipt = checkpoint
            if stored != value:
                raise ValueError('Resumed strict VWAP summary differs')
        emit('strict_close_signed', receipt=receipt)
    emit('strict_close_end', days=len(rows), content_sha256=logical_digest(rows),
         wall_seconds=monotonic() - began, cpu_seconds=process_time() - cpu)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', required=True, type=Path)
    parser.add_argument('--workers', type=int, required=True)
    parser.add_argument('--month', action='append', default=[])
    parser.add_argument('--benchmark-day', action='append', default=[])
    parser.add_argument('--reuse-revision')
    parser.add_argument('--reuse-month', action='append', default=[])
    run(parser.parse_args())
