"""Replay signed V4 checkpoint curves without preparing data or fitting models."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

import _bootstrap
import numpy as np

from algobench.ml.contracts import ContractError
from algobench.ml.szse344_evaluation import CohortStopper, accumulator, metrics, tracked_lanes
from measure_szse344_learning_rates import LANES, OUTPUT, lane_name, read_json, validate_unit

RESULT_SHA = '6aa097227304e3fe7d07e0a74724e5340030e996d9f6f04645f589de83459003'
RESULT_PATH = OUTPUT / 'rounds/rerun-20261104/results.json'
REPO = Path(__file__).resolve().parents[1]
FIELDS = ('mean_bp', 'sharpe')
RULES = (.25, .5, 1.)


def scores_at(point):
    rows = [m for m in point['metrics'] if m['subset'] == 'all'
            and (m['strategy'], m['q']) in LANES]
    result = {(m['strategy'], m['q']): m for m in rows}
    if len(rows) != 4 or len(result) != 4:
        raise ContractError('Checkpoint must contain four distinct reporting lanes')
    return result


def standard_errors(score):
    n, mean, t, sharpe = (score[k] for k in ('days', 'mean_bp', 't', 'sharpe'))
    if n != 104 or not all(v is not None and math.isfinite(v) for v in (mean, t, sharpe)):
        raise ContractError('Standard errors require complete finite 104-day OOF metrics')
    if t == 0 or mean == 0 or mean / t <= 0:
        raise ContractError('Daily variance is not identifiable from this checkpoint')
    if not math.isclose(sharpe, t * math.sqrt(252 / n), rel_tol=1e-10, abs_tol=1e-10):
        raise ContractError('Checkpoint t and annualized Sharpe are inconsistent')
    return dict(mean_bp=abs(mean / t), sharpe=math.sqrt((252 + sharpe * sharpe / 2) / n))


class StandardErrorStopper:
    def __init__(self, learning_rate, lanes, k):
        if not math.isfinite(learning_rate) or learning_rate <= 0 or k not in RULES:
            raise ContractError('Invalid standard-error replay settings')
        self.patience, self.lanes, self.k = math.ceil(20 / learning_rate), tuple(lanes), k
        self.best, self.errors, self.improved_at = {}, {}, {}
        self.previous = 0

    def update(self, iteration, scores):
        if iteration <= self.previous or set(scores) != set(self.lanes):
            raise ContractError('Replay checkpoints must increase with complete tracked lanes')
        for lane in self.lanes:
            errors = standard_errors(scores[lane])
            for field in FIELDS:
                key, value = (lane, field), scores[lane][field]
                if key not in self.best or value > self.best[key] + self.k * self.errors[key]:
                    self.best[key], self.errors[key] = value, errors[field]
                    self.improved_at[lane] = iteration
        self.previous = iteration
        return iteration >= self.patience and all(
            iteration - self.improved_at.get(lane, 0) >= self.patience for lane in self.lanes)


def replay(row, stopper):
    for point in row['checkpoint_curve']:
        complete = scores_at(point)
        if stopper.update(point['iteration'], {lane: complete[lane] for lane in stopper.lanes}):
            return point['iteration']
    return None


def best_before(row, last):
    output = {}
    for lane in LANES:
        values = [(p['iteration'], scores_at(p)[lane]) for p in row['checkpoint_curve']
                  if p['iteration'] <= last]
        output[lane_name(*lane)] = {
            field: dict(value=max(s[field] for _, s in values),
                        iterations=[i for i, s in values if s[field] == max(v[field] for _, v in values)])
            for field in FIELDS}
    return output


def verify_daily(row):
    maximum = 0.
    for lane in LANES:
        name = lane_name(*lane)
        for group in row['best'][name]['groups']:
            daily = group['daily']
            if len(daily) != 104 or len({v['date'] for v in daily}) != 104 or any(
                    v['date'] > '2025-09-30' for v in daily):
                raise ContractError('Best daily OOF dates differ from Development')
            values = np.array([v['value'] for v in daily], float)
            if not np.isfinite(values).all():
                raise ContractError('Best daily OOF contains invalid values')
            expected = metrics(accumulator(values))
            direct_se = float(values.std(ddof=1) * 1e4 / math.sqrt(104))
            points = {p['iteration']: p for p in row['checkpoint_curve']}
            for iteration in group['iterations']:
                score = scores_at(points[iteration])[lane]
                errors = [abs(score[f] - expected[f]) for f in (*FIELDS, 't')]
                errors.append(abs(standard_errors(score)['mean_bp'] - direct_se))
                maximum = max(maximum, *errors)
    if maximum > 1e-10:
        raise ContractError('Daily metrics or reconstructed standard error differ')
    return maximum


def candidate_result(row, candidate, d8, k):
    stopped = replay(row, StandardErrorStopper(row['rate'], tracked_lanes(candidate), k))
    baseline_stop = row['stopped_iteration']
    censored = stopped is None
    visible_end = baseline_stop if censored else stopped
    before, baseline = best_before(row, visible_end), best_before(row, baseline_stop)
    lanes = {}
    for name in before:
        losses = {field: None if censored else baseline[name][field]['value'] - before[name][field]['value']
                  for field in FIELDS}
        spread = d8['post_first_primary_best_variation'][name]['mean_bp']['range']
        lanes[name] = dict(observed_best=before[name], r0_best=baseline[name], loss=losses,
            d8_mean_range_bp=spread,
            mean_loss_exceeds_d8=None if censored or spread is None else losses['mean_bp'] > spread)
    return dict(rule=f'k={k:g}', k=k, id=row['id'], rate=row['rate'], target=row['target'],
        tree=row['tree'], horizon=row['horizon'], r0_stop=baseline_stop, ceiling=row['ceiling'],
        stopped_iteration=stopped, censored=censored, observed_through=visible_end,
        censor_boundary=row['stop_reason'] if censored else None,
        rounds_saved=None if censored else baseline_stop - stopped,
        rounds_saved_fraction=None if censored else (baseline_stop - stopped) / baseline_stop,
        lanes=lanes)


def summarize(rows):
    observed = [r for r in rows if not r['censored']]
    total = sum(r['r0_stop'] for r in observed)
    output = dict(units=len(rows), stopped=len(observed), censored=len(rows) - len(observed),
        censor_boundaries={key: sum(r['censor_boundary'] == key for r in rows)
                           for key in ('round_ceiling', 'complete_oof_patience')},
        observed_r0_rounds=total, rounds_saved=sum(r['rounds_saved'] for r in observed),
        pooled_rounds_saved_fraction=sum(r['rounds_saved'] for r in observed) / total if total else None,
        median_unit_saved_fraction=float(np.median([r['rounds_saved_fraction'] for r in observed])) if observed else None,
        units_any_mean_loss_exceeds_d8=sum(any(l['mean_loss_exceeds_d8'] is True for l in r['lanes'].values()) for r in observed),
        units_d8_undefined=sum(any(l['d8_mean_range_bp'] is None for l in r['lanes'].values()) for r in observed),
        lanes={})
    for name in (lane_name(*lane) for lane in LANES):
        lane_rows = [r['lanes'][name] for r in observed]
        output['lanes'][name] = {
            field: dict(mean_loss=float(np.mean([r['loss'][field] for r in lane_rows])) if lane_rows else None,
                        max_loss=max((r['loss'][field] for r in lane_rows), default=None),
                        positive_loss_units=sum(r['loss'][field] > 0 for r in lane_rows))
            for field in FIELDS}
        output['lanes'][name]['mean_loss_exceeds_d8_units'] = sum(r['mean_loss_exceeds_d8'] is True for r in lane_rows)
        output['lanes'][name]['d8_undefined_units'] = sum(r['d8_mean_range_bp'] is None for r in lane_rows)
    return output


def load_signed_units():
    result = read_json(RESULT_PATH, RESULT_SHA)
    if result['status'] != 'study_complete' or len(result['units']) != 54:
        raise ContractError('V4 result is incomplete')
    pointer = result['plan']
    plan = read_json(Path(pointer['path']), pointer['sha256'])
    if plan['study_hash'] != result['study_hash']:
        raise ContractError('V4 plan and result study identities differ')
    catalog = {r['id']: r for r in plan['science']['plan']}
    if len(catalog) != 54:
        raise ContractError('Frozen catalog must contain exactly 54 units')

    def load(artifact):
        path = Path(artifact['path'])
        if path.parent != OUTPUT / 'units' or path.stem not in catalog:
            raise ContractError('Unit path escaped the signed V4 catalog')
        receipt = artifact['receipt']
        if Path(receipt['path']) != OUTPUT / 'receipts' / path.name:
            raise ContractError('Receipt path escaped the signed V4 catalog')
        bound = read_json(Path(receipt['path']), receipt['sha256'])
        if (bound['id'] != path.stem or bound['study_hash'] != result['study_hash']
                or any(bound['artifact'][key] != artifact[key] for key in ('path', 'sha256', 'bytes'))):
            raise ContractError('Unit receipt and result identities differ')
        value = read_json(path, artifact['sha256'])
        validate_unit(value, catalog[path.stem], result['study_hash'])
        for point in value['checkpoint_curve']:
            for score in scores_at(point).values():
                standard_errors(score)
        return value

    with ThreadPoolExecutor(max_workers=4) as pool:
        units = list(pool.map(load, result['units']))
    if {r['id'] for r in units} != set(catalog):
        raise ContractError('Signed unit coverage differs from frozen catalog')
    return result, catalog, units


def run():
    start, cpu = time.perf_counter(), time.process_time()
    result, catalog, units = load_signed_units()
    r0 = []
    for row in units:
        candidate = catalog[row['id']]['unit']['candidates'][0]
        patience_stop = replay(row, CohortStopper(row['rate'], tracked_lanes(candidate)))
        stopped = row['ceiling'] if patience_stop is None else patience_stop
        reason = 'round_ceiling' if patience_stop is None else 'complete_oof_patience'
        if stopped != row['stopped_iteration'] or reason != row['stop_reason']:
            raise ContractError('R0 differs from actual V4 stopping: ' + row['id'])
        r0.append(dict(id=row['id'], actual_stop=row['stopped_iteration'], replay_stop=stopped,
                       actual_reason=row['stop_reason'], replay_reason=reason))
    if len(r0) != 54:
        raise ContractError('All 54 R0 units must match before candidate replay')
    print(json.dumps(dict(event='r0_all_match', units=54)), flush=True)
    daily_error = max(verify_daily(row) for row in units)
    d8 = {r['id']: r for r in result['analysis']['d8']}
    rows = [candidate_result(row, catalog[row['id']]['unit']['candidates'][0], d8[row['id']], k)
            for k in RULES for row in units]
    summary = {group: {f'k={k:g}': summarize([r for r in rows if r['k'] == k
                  and (r['rate'] == .1 if group == 'primary_lr_0.10' else r['rate'] != .1)])
                  for k in RULES} for group in ('primary_lr_0.10', 'robustness_other_rates')}
    wall, used_cpu = time.perf_counter() - start, time.process_time() - cpu
    return dict(schema='szse344-stop-v5-v1', observed_utc=datetime.now(timezone.utc).isoformat(),
        revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip(),
        python=sys.executable, argv=sys.argv, study_hash=result['study_hash'],
        input=dict(path=str(RESULT_PATH), sha256=RESULT_SHA, plan=result['plan'], units=result['units']),
        r0=dict(matched=len(r0), units=r0), best_daily_max_absolute_error=daily_error,
        method=dict(days=104, mean_se='abs(mean_bp / ordinary_t) = sample_std_bp / sqrt(104)',
            sharpe_se='sqrt((252 + annualized_sharpe**2 / 2) / 104)',
            anchor='per-metric last threshold-qualified best checkpoint, matching M10 state updates',
            d8_boundary='first primary L20 best checkpoint, as published in V4',
            censoring='no patience event before saved curve ends; no extrapolation or terminal loss assigned'),
        summary=summary, candidates=rows,
        resources=dict(wall_seconds=wall, cpu_seconds=used_cpu, effective_cores=used_cpu/wall,
            input_unit_bytes=sum(r['bytes'] for r in result['units']), unit_read_workers=4,
            cpu_threads=1),
        sql_queries=0, test_payloads_read=0, models_fitted=0, s3_writes=0,
        input_paths_read=[str(RESULT_PATH), result['plan']['path'],
                          *[p for a in result['units'] for p in (a['path'], a['receipt']['path'])]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise ContractError('Replay output must be a new file')
    value = run()
    raw = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + '\n').encode()
    if len(raw) > 8 << 20:
        raise ContractError('Replay evidence exceeds 8 MiB budget')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    print(json.dumps(dict(event='v5_complete', output=str(args.output), bytes=len(raw),
                          sha256=hashlib.sha256(args.output.read_bytes()).hexdigest(),
                          resources=value['resources'], summary=value['summary'])))


if __name__ == '__main__':
    main()
