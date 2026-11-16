"""Prepare signed market inputs, evaluate 64 CSI 2000 configurations, and export aggregates."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict, replace
import hashlib
import json
import multiprocessing as mp
from pathlib import Path
import time

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa

from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.ml.contracts import ContractError
from algobench.ml.baseline_fill_rules import BUY_FEE, SELL_FEE
from audit_base_position_events import COMPONENTS
from audit_csi2000_pit import EVIDENCE
from baseline_base_evaluation import CONFIGURATIONS, STAGES, WEIGHTS, base_path, evaluate, summarize, verify_rows
from baseline_base_sources import (
    FACTOR_SOURCE, SUFFIX, build_price_days, model_days, previous_replay, read_price_sources,
    replay_month, schedule_inputs, select_predictions,
)
from baseline_fill_inputs import FillInputs
from replay_baseline_d2e_fills import ROOT, publish, scope_sample
from run_baseline_fill_rules import verify_context


SCHEMA = 'csi2000-base-position-v1'
RUN_NAME = 'csi2000-base-position-20261116'
OUTPUT_LIMIT = 600 << 20
PILOT_DAYS = ('2024-07-01', '2024-07-02', '2024-09-02', '2026-07-01', '2026-10-30')
WORK = None


def configurations(cfg):
    fractions = cfg.get('trade_fractions', [.1])
    if (not isinstance(fractions, list) or not fractions or len(set(fractions)) != len(fractions)
            or any(value not in (.1, .2, .3) for value in fractions)):
        raise ContractError('Invalid T fraction configuration')
    return tuple(replace(config, trade_fraction=fraction)
                 for fraction in fractions for config in CONFIGURATIONS)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def emit(event, **fields):
    print(json.dumps(dict(event=event, **fields), allow_nan=False), flush=True)


def read_artifact(record, local_root):
    path = Path(record['path'])
    local = local_root / path.name
    if local.is_symlink() or not local.is_file() or local.stat().st_size != record['bytes']:
        raise ContractError(f'Missing or invalid transferred file: {local.name}')
    if digest(local) != record['sha256']:
        raise ContractError(f'Transferred file SHA differs: {local.name}')
    return pd.read_parquet(local)


def checkpoint_path(output, lane, name):
    return output / lane / (name + '.json')


def seal_json(path, target, value, objects):
    durable_json(path, dict(value=value, payload_sha256=logical_digest(value)))
    return publish(path, target, objects)


def logical_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


def verified_payload(checkpoint):
    if checkpoint['payload_sha256'] != logical_digest(checkpoint['value']):
        raise ContractError('Signed result payload hash differs')
    return checkpoint['value']


def previous_checkpoint(output, lane, name, identity):
    path = checkpoint_path(output, lane, name)
    checkpoint = ObjectPublication.for_path(path).read_json(path, optional=True)
    if checkpoint is None:
        return None
    value = verified_payload(checkpoint)
    if value['identity'] != identity:
        raise ContractError(f'Signed checkpoint identity differs: {lane}/{name}')
    return value


def science_identity(revision):
    sources = [COMPONENTS, FACTOR_SOURCE, EVIDENCE / 'rq-monthly-snapshots.json.xz',
               EVIDENCE / 'rq-trading-calendar.json.xz', ROOT / 'decisions/2026-11-11-base-position.md',
               ROOT / 'decisions/2026-11-11-fill-rules.md']
    return dict(schema=SCHEMA, revision=revision,
                sources={path.relative_to(ROOT).as_posix(): digest(path) for path in sources})


def prepare(args, cfg, account, control, output, objects, identity):
    inputs = FillInputs(account, control)
    dates, members, _, plan, pending = schedule_inputs()
    if args.pilot:
        dates = list(PILOT_DAYS)
    opens, old_artifacts, old_summary = previous_replay(inputs, cfg['old_readback_sha256'])
    months = sorted({day[:7] for day in dates})
    identity = dict(science=identity, account=account, signed=inputs.identity,
                    fill_summary_sha256=old_summary, opens={month: opens[month]['sha256'] for month in months},
                    dates=dates)
    lane = 'prepare-pilot' if args.pilot else 'prepare'
    local = control / lane
    local.mkdir(exist_ok=True)
    scores, stages = None, None
    staged = []
    manifest = []
    stats = Counter()
    carry = inputs.read(old_artifacts['carry-results'])
    carry = carry.loc[carry['mode'].eq('main') & carry.date.isin(dates)].copy()
    suffix = SUFFIX[account]
    allowed = {(date, code[:6]) for date in dates for code in members[date] if code.endswith(suffix)}
    carry = carry.loc[pd.MultiIndex.from_frame(carry[['date', 'code']]).isin(allowed)]
    correction = old_artifacts.get('open-state-correction')
    corrections = inputs.read(correction) if correction else pd.DataFrame()
    for month in months:
        day_list = [d for d in dates if d.startswith(month)]
        target = checkpoint_path(output, lane, month)
        old = previous_checkpoint(output, lane, month, identity)
        if old is not None:
            item = Path(old['artifact']['path'])
            if ObjectPublication.for_path(item).readback_sha256(item) != old['artifact']['sha256']:
                raise ContractError(f'Signed market month hash differs: {month}')
            stats.update(old['stats'])
            manifest.append(old['artifact'])
            staged.append(old['artifact']['sha256'])
            continue
        if scores is None:
            scores, stages = select_predictions(inputs, dates, members)
        frame, month_stats = replay_month(inputs, day_list, opens[month], corrections, carry, scores)
        path = local / f'signals-{account}-{month}.parquet'
        frame.to_parquet(path, index=False, compression='zstd')
        record = publish(path, output / lane / path.name, objects)
        checkpoint = dict(identity=identity, artifact=record, stats=month_stats)
        seal_json(local / target.name, target, checkpoint, objects)
        stats.update(month_stats)
        manifest.append(record)
        emit('market_month', account=account, month=month, rows=len(frame), stats=month_stats)

    if stages is None:
        stages = {}
        for stage in STAGES:
            cov = inputs.registry['coverage'][stage]
            stages.update({day: stage for day in dates if cov['start'] <= day <= cov['end']})
    if list(sorted(stages)) != dates:
        raise ContractError('Market preparation did not cover the evaluation dates')
    carry_path = local / f'carry-{account}.parquet'
    carry = carry.drop(columns=['return_', 'mode'])
    carry.to_parquet(carry_path, index=False, compression='zstd')
    record = publish(carry_path, output / lane / carry_path.name, objects)
    manifest.append(record)
    result = dict(identity=identity, stages=stages, artifacts=manifest,
                  weight_schedule=plan, pending_events=pending, stats=dict(stats),
                  reused_months=len(staged), scope=scope_sample())
    # The manifest is immutable. A resumed run that did no new work returns the
    # existing manifest after examining each sealed month.
    target = checkpoint_path(output, lane, 'manifest')
    old = previous_checkpoint(output, lane, 'manifest', identity)
    if old is not None:
        if old['artifacts'] != manifest:
            raise ContractError('Market manifest and checkpoints differ')
        record = dict(path=str(target), sha256=ObjectPublication.for_path(target).readback_sha256(target))
    else:
        record = seal_json(local / f'manifest-{account}.json', target, result, objects)
    emit('market_prepare_complete', account=account, manifest=record)


def load_market(cfg, account, control, output, dates, science, *, pilot):
    lane = 'prepare-pilot' if pilot else 'prepare'
    local = control / ('import-pilot' if pilot else 'import')
    if account == 'wangly':
        path = checkpoint_path(output, lane, 'manifest')
        publication = ObjectPublication.for_path(path)
        checkpoint, original_sha = publication.read_json(path, with_sha256=True)
        value = verified_payload(checkpoint)
        local = control / lane
        local.mkdir(exist_ok=True)
        for record in value['artifacts']:
            source = Path(record['path'])
            dest = local / source.name
            if not dest.is_file():
                publication.stage_verified(source, dest, expected_sha256=record['sha256'],
                                           maximum_bytes=OUTPUT_LIMIT)
    else:
        path = local / 'manifest-wenjie.json'
        raw = path.read_bytes()
        original_sha = hashlib.sha256(raw).hexdigest()
        if original_sha != cfg['wenjie_manifest_sha256']:
            raise ContractError('Transferred manifest SHA differs')
        value = verified_payload(json.loads(raw))
    if (value['identity']['account'] != account or value['identity']['science'] != science
            or value['identity']['dates'] != dates or sorted(value['stages']) != dates):
        raise ContractError(f'Prepared market identity differs: {account}')
    matches = [r for r in value['artifacts'] if Path(r['path']).name.startswith('signals-')]
    month_names = {f'signals-{account}-{day[:7]}.parquet' for day in dates}
    if {Path(r['path']).name for r in matches} != month_names or len(matches) != len(month_names):
        raise ContractError(f'Market month coverage differs: {account}')
    signals = pd.concat([read_artifact(r, local) for r in matches], ignore_index=True)
    carry, = [r for r in value['artifacts'] if Path(r['path']).name == f'carry-{account}.parquet']
    return value, original_sha, signals, read_artifact(carry, local)


def _evaluate(config):
    days, books, models, shanghai, nominal, fees = WORK
    start = time.process_time()
    rows = evaluate(config, days, books[config.weight], models[config.horizon], shanghai, nominal, fee_rates=fees)
    if any(fees) and config.trade_fraction == .1:
        gross = evaluate(config, days, books['gross-' + config.weight], models[config.horizon], shanghai, nominal)
        for row, reference in zip(rows, gross, strict=True):
            row['gross_reference'] = {k: reference[k] for k in (
                'base', 'addition', 'wealth', 'markets', 'selected_sh', 'selected_sz', 'filled')}
    return rows, time.process_time() - start


def attribution_source(cfg):
    path = Path(cfg['attribution_source'])
    expected = Path.home() / 'hdd-store/outputs/sirui'
    if path.parent != expected or not path.name.startswith('wangly-' + RUN_NAME + '-'):
        raise ContractError('Market attribution needs a signed prior result root')
    return path


def run_evaluation(args, cfg, account, control, output, objects, science):
    if account != 'wangly':
        raise ContractError('The two-market L1 source and aggregate results are held by wangly')
    calendar, members, snapshots, plan, pending = schedule_inputs()
    market_dates = list(PILOT_DAYS) if args.pilot else calendar
    dates = calendar[:calendar.index(max(market_dates)) + 1] if args.pilot else calendar
    lane = 'evaluate-pilot' if args.pilot else 'evaluate'
    source = attribution_source(cfg) if args.market_attribution else output
    prepared = science_identity(cfg['prepared_revision']) if args.market_attribution else science
    if args.tax_fees:
        signed, source_sha = ObjectPublication.for_path(source).read_json(source / 'aggregate.json', with_sha256=True)
        if source_sha != cfg['aggregate_sha256'] or signed['identity']['science']['revision'] != cfg['prepared_revision']:
            raise ContractError('Prepared source identity differs')
        prepared = signed['identity']['science']
    west, west_sha, west_signals, west_carry = load_market(
        cfg, 'wangly', control, source, market_dates, prepared, pilot=args.pilot)
    east, east_sha, east_signals, east_carry = load_market(
        cfg, 'wenjie', control, source, market_dates, prepared, pilot=args.pilot)
    if west['stages'] != east['stages']:
        raise ContractError('The frozen markets use different evaluation segments')
    nominal = float(cfg.get('nominal', 1.))
    identity = dict(science=science, manifests={'wangly': west_sha, 'wenjie': east_sha},
                    dates=dates, nominal=nominal)
    if args.market_attribution:
        identity['aggregate_sha256'] = cfg['aggregate_sha256']
    local = control / lane
    local.mkdir(exist_ok=True)
    todo = []
    reused = 0
    for config in configurations(cfg):
        old = previous_checkpoint(output, lane, config.key, identity)
        if old is None:
            todo.append(config)
        else:
            verify_rows(old['rows'], dates, config, nominal)
            reused += 1
    if reused and not args.resume:
        raise ContractError('Use --resume to reuse signed configuration results')
    if not todo:
        emit('evaluation_complete', reused=reused, site_ready=not args.pilot, identity=identity)
        return
    full_codes = sorted(set().union(*members.values()))
    codes = [name[:6] for name in full_codes]
    if len(set(codes)) != len(codes):
        raise ContractError('Market security identifiers overlap')
    inputs = FillInputs(account, control)
    price_dates = sorted(set(dates) | {row['snapshot_date'] for row in plan})
    prices, reference = read_price_sources(inputs, price_dates, codes)
    stage = {d: name for name in STAGES for d in dates
             if inputs.registry['coverage'][name]['start'] <= d <= inputs.registry['coverage'][name]['end']}
    days = build_price_days(prices, codes, dates, members, snapshots, plan, stage)
    shanghai = np.asarray([code.endswith('.XSHG') for code in full_codes])
    market = (~shanghai).astype(np.int8) if args.market_attribution else None
    fees = (BUY_FEE, SELL_FEE) if args.tax_fees else (0., 0.)
    books = {k: base_path(days, k, nominal, market=market, fee_rates=fees) for k in WEIGHTS}
    if args.tax_fees:
        books.update({'gross-' + k: base_path(days, k, nominal, market=market) for k in WEIGHTS})
    signals = pd.concat([west_signals, east_signals], ignore_index=True)
    carry = pd.concat([west_carry, east_carry], ignore_index=True)
    models = model_days(signals, carry, days, codes, inactive=dates if args.pilot else ())
    global WORK
    WORK = days, books, models, shanghai, nominal, fees
    cpu = {}
    with ProcessPoolExecutor(max_workers=int(cfg['workers']), mp_context=mp.get_context('fork')) as pool:
        active = {pool.submit(_evaluate, config): config for config in todo}
        for future in as_completed(active):
            config = active[future]
            rows, cpu[config.key] = future.result()
            verify_rows(rows, dates, config, nominal)
            target = checkpoint_path(output, lane, config.key)
            record = seal_json(local / target.name, target, dict(identity=identity, rows=rows,
                cpu_seconds=cpu[config.key], initial_by_market=books[config.weight][0].initial), objects)
            emit('configuration_signed', config=config.key, rows=len(rows), receipt=record)
    emit('evaluation_complete', reused=reused, site_ready=not args.pilot,
         evaluation_cpu_seconds=sum(cpu.values()), price_source_files=reference,
         weight_schedule=plan, pending_events=pending, identity=identity, scope=scope_sample())


def export_summary(cfg, control, output, objects, science):
    nominal = float(cfg.get('nominal', 1.))
    dates, _, _, plan, pending = schedule_inputs()
    all_rows, summaries = [], []
    contract = None
    for config in configurations(cfg):
        path = checkpoint_path(output, 'evaluate', config.key)
        value = verified_payload(ObjectPublication.for_path(path).read_json(path))
        identity = value['identity']
        if (identity['science'] != science or identity['dates'] != dates
                or identity['nominal'] != nominal or (contract is not None and contract != identity)):
            raise ContractError(f'Signed result identity differs: {config.key}')
        contract = identity
        rows = value['rows']
        verify_rows(rows, dates, config, nominal)
        stats = summarize(rows, nominal)
        if [r['days'] for r in stats] != [308, 176, 82]:
            raise ContractError(f'Incomplete segment coverage: {config.key}')
        summaries.extend(stats)
        all_rows.extend(rows)
    result = dict(schema=SCHEMA, nominal=nominal, identity=contract, dates=dates,
                  configurations=[dict(key=c.key, **asdict(c)) for c in configurations(cfg)],
                  daily=all_rows, statistics=summaries, weight_schedule=plan, pending_events=pending)
    path = control / 'aggregate.json'
    durable_json(path, result)
    receipt = publish(path, output / path.name, objects)
    emit('aggregate_complete', daily_rows=len(all_rows), statistics=len(summaries), artifact=receipt)


def export_attribution(cfg, control, output, objects, science):
    origin = attribution_source(cfg) / 'aggregate.json'
    signed, digest = ObjectPublication.for_path(origin).read_json(origin, with_sha256=True)
    if digest != cfg['aggregate_sha256'] or signed['identity']['science']['revision'] != cfg['prepared_revision']:
        raise ContractError('Original aggregate identity differs')
    dates, original = signed['dates'], signed['daily']
    nominal = signed['nominal']
    result = dict(schema='csi2000-market-attribution-v2' if cfg.get('tax_fees') else 'csi2000-market-attribution-v1', nominal=nominal, dates=dates,
                  stages=[r['stage'] for r in original[:len(dates)]], original_sha256=digest,
                  revision=science['revision'], base={}, initial={}, series={})
    if cfg.get('tax_fees'):
        result.update(fees=dict(buy=BUY_FEE, sell=SELL_FEE), trading={})
    expected = dict(science=science, manifests=signed['identity']['manifests'], dates=dates,
                    nominal=nominal, aggregate_sha256=digest)
    result['trade_fractions'] = cfg.get('trade_fractions', [.1])
    originals = {(row['config'], row['date']): row for row in original}
    offset = 0
    for config in configurations(cfg):
        checkpoint = previous_checkpoint(output, 'evaluate', config.key, expected)
        if checkpoint is None:
            raise ContractError(f'Missing market evaluation: {config.key}')
        rows = checkpoint['rows']
        verify_rows(rows, dates, config, nominal)
        bases, overlay = [], []
        initial = checkpoint['initial_by_market']
        np.testing.assert_allclose(sum(initial), nominal, rtol=1e-10, atol=1e-12)
        for row in rows:
            b, a, fills = row['markets']
            if config.trade_fraction == .1:
                old = originals[config.key, row['date']]
                reference = row.get('gross_reference', row)
                for key in ('date', 'stage', 'config', 'selected_sh', 'selected_sz', 'filled'):
                    if reference.get(key, row[key]) != old[key]:
                        raise ContractError(f'Original discrete result differs: {key}')
                rb, ra, rf = reference['markets']
                np.testing.assert_allclose([sum(rb), sum(ra), sum(rf), reference['wealth']],
                                           [old['base'], old['addition'], old['filled'], old['wealth']],
                                           rtol=1e-10, atol=1e-12)
            np.testing.assert_allclose([sum(b), sum(a), sum(fills)],
                                       [row['base'], row['addition'], row['filled']], rtol=1e-10, atol=1e-12)
            if row['filled'] != sum(fills) or any(
                    n < 0 or n > row[key] for n, key in zip(fills, ('selected_sh', 'selected_sz'), strict=True)):
                raise ContractError('Market fills differ from the signed totals')
            bases.append(b)
            overlay.append([*a, row['selected_sh'], row['selected_sz'], *fills])
        if config.weight in result['base'] and (bases != result['base'][config.weight]
                                                  or initial != result['initial'][config.weight]):
            raise ContractError('Market base path differs across configurations')
        result['base'][config.weight] = bases
        result['initial'][config.weight] = initial
        result['series'][config.key] = overlay
        if cfg.get('tax_fees'):
            result['trading'][config.key] = [row['trading'] for row in rows]
        offset += len(dates)
    if offset != len(configurations(cfg)) * len(dates) or len(original) != len(CONFIGURATIONS) * len(dates):
        raise ContractError('Aggregate configuration coverage differs')
    path = control / 'market-comparison.json'
    durable_json(path, result)
    receipt = publish(path, output / path.name, objects)
    emit('attribution_complete', daily_rows=offset, configurations=len(result['series']), artifact=receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--stage', choices=('prepare', 'evaluate', 'summarize'), required=True)
    parser.add_argument('--pilot', action='store_true')
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--tax-fees', action='store_true')
    parser.add_argument('--market-attribution', action='store_true',
                        help='Attribute the existing 11.16 replay to Shanghai and Shenzhen')
    args = parser.parse_args()
    if args.market_attribution and (args.pilot or args.stage == 'prepare'):
        parser.error('Market attribution consumes the signed full evaluation inputs')
    cfg = json.loads(args.config.read_bytes())
    if args.tax_fees and (not args.market_attribution or args.pilot or args.stage == 'prepare'):
        parser.error('Tax evaluation consumes signed full market inputs')
    if bool(cfg.get('tax_fees')) != args.tax_fees:
        parser.error('Tax option and recorded configuration must agree')
    args.control = Path(cfg['control'])
    account, control, output, objects, admission = verify_context(
        args, run_name=RUN_NAME, output_limit=OUTPUT_LIMIT)
    if cfg['account'] != account or not 1 <= int(cfg['workers']) <= admission['cores']:
        raise ContractError('Invalid account or worker count')
    started = time.monotonic()
    pa.set_cpu_count(4)
    pa.set_io_thread_count(1)
    control.mkdir(mode=0o700, exist_ok=True)
    science = science_identity(args.revision)
    if 'trade_fractions' in cfg:
        configurations(cfg)
        science['trade_fractions'] = cfg['trade_fractions']
    if args.tax_fees:
        science['fees'] = dict(buy=BUY_FEE, sell=SELL_FEE)
    emit('started', account=account, stage=args.stage, pilot=args.pilot,
         control=str(control), output=str(output), admission=admission, science=science)
    if args.stage == 'prepare':
        prepare(args, cfg, account, control, output, objects, science)
    elif args.stage == 'evaluate':
        run_evaluation(args, cfg, account, control, output, objects, science)
    elif account == 'wangly' and not args.pilot:
        if args.market_attribution:
            export_attribution(cfg, control, output, objects, science)
        else:
            export_summary(cfg, control, output, objects, science)
    else:
        raise ContractError('Summary requires a complete evaluation on wangly')
    emit('finished', stage=args.stage, elapsed=time.monotonic() - started, scope=scope_sample())


if __name__ == '__main__':
    main()
