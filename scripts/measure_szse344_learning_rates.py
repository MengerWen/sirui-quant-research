"""V4：签收标签v2的Development五折学习率研究，不读取test或SQL。"""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
import gc
import inspect
import itertools
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import traceback

import _bootstrap
import numpy as np
import pandas as pd
import psutil
import pyarrow as pa

from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.interday_count_comparison import newey_west_standard_error
from algobench.ml.cohort_scheduler import run_cohort_queue
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.open5m_330_candidates import build_formal_candidates
from algobench.ml.szse344_contract import checkpoints, immutable_json, load_contract
from algobench.ml.szse344_data import day_block, index_members
from algobench.ml.szse344_dataset_cache import DatasetCache
from algobench.ml.szse344_evaluation import (CohortStopper, accumulator, evaluate_excess_checkpoint as evaluate_checkpoint,
                                           merge_accumulators, metrics, tracked_lanes)
from algobench.ml.szse344_runtime import NativePath, sha256
from algobench.ml.szse344_search import training_units
from cleanup_s3_retired_trials import client
import measure_szse344_cohort_queue as queue
from measure_szse344_search_design import restore_current_weights
import prepare_szse344_model_inputs as sources
from sirui_trading_window import ActiveTimer
from _szse344_v4_runtime import (AUTHORIZED_ROUND, LIMIT, DispatchMeter, RoundBudget,
                                 projection)

TASK = 'szse344-lr-v4-20261104-01a1a0ce'
REPO = Path(__file__).resolve().parents[1]
CONTROL = Path('/home/wangly/.local/state/sirui') / TASK
HOT = Path('/tmp/wangly-' + TASK)
OUTPUT = Path('/home/wangly/hdd-store/outputs/sirui') / TASK
V3 = OUTPUT.with_name('szse344-quotes-v3-20261104-01a1a0ce')
COLLECTION_SHA = '75d55670c8f2feaea7e0a1f9a8b3b3df6deb96c7beb6b200bba9bc58e39941e5'
LIBRARY_SHA = '573d57e8a2c6290c2271b99b87afa7a802e796eafc9e8d66aefa0913cbc1616a'
LANES = (('L', .05), ('A', .05), ('L', .2), ('A', .2))
RATES = (.01, .03, .05, .1)
FIVE = (2, 5, 8, 11, 14)
PERSISTENT_LIMIT, CONTROL_LIMIT, HOT_LIMIT = 256 << 20, 128 << 20, 8 << 30
_PUBLICATION_LOCK = threading.Lock()


def finite(value):
    return float(value) if value is not None and np.isfinite(value) else None


def read_json(path, expected):
    value, digest = ObjectPublication.for_path(path).read_json(path, with_sha256=True)
    if digest != expected:
        raise ContractError('签收JSON内容不同：' + str(path))
    return value


def catalog(contract, *, supplement=False):
    trees = []
    for name, leaves, minimum, penalty in (('S', 7, 3000, 1000), ('D', 63, 100, 0)):
        for rate in RATES:
            params = dict(contract.science.tree_generation.naive_baseline)
            params.update(num_leaves=leaves, min_data_in_leaf=minimum, lambda_l2=penalty,
                          learning_rate=rate)
            trees.append(dict(**params, tree_id=f'v4-{name}-{rate:g}', roles=['v4_registered'],
                bagging_freq=contract.science.tree_constraints.bagging_freq(params['bagging_fraction']),
                max_boost_round=contract.config['round_ceilings'][f'{rate:.2f}']))
    methods = list(contract.science.methods.method_candidates())
    all_candidates = build_formal_candidates(contract.science, trees, methods)
    rows = []
    targets = ('LONG20',) if supplement else ('R1', 'R3', 'R5', 'LONG20')
    for candidate in all_candidates:
        if candidate['target_id'] not in targets or candidate['history_id'] != 'full_no_decay':
            continue
        if candidate['date_weight_alpha'] != 0:
            continue
        kind = candidate['tree_id'].split('-')[1]
        rate = candidate['learning_rate']
        if candidate['target_id'] == 'LONG20' and (kind != 'S' or (rate != .01 if supplement else rate == .01)):
            continue
        for horizon in ('morning', 'close'):
            identity = f'{candidate["target_id"]}-{kind}-{horizon}-{rate:g}'
            bound = dict(candidate, candidate_id='v4-' + logical_hash(identity)[:24])
            unit = training_units(dict(horizon=horizon, stage=1, input_hash=COLLECTION_SHA,
                                        candidates=[bound]))[0]
            rows.append(dict(id=identity, horizon=horizon, tree=kind, target=candidate['target_id'],
                             rate=rate, unit=unit))
    if supplement:
        if len(rows) != 2:
            raise ContractError('LONG20补测清单不同')
        return rows
    first = ('R1-S-morning-0.01', 'R3-D-close-0.03', 'R5-S-morning-0.05',
             'R1-D-close-0.1', 'LONG20-S-morning-0.05', 'LONG20-S-close-0.1')
    by_id = {r['id']: r for r in rows}
    if len(rows) != 54 or len(by_id) != 54:
        raise ContractError('V4基础清单必须为54单元')
    return [by_id[k] for k in first] + [r for r in rows if r['id'] not in first]


def report_evaluation(candidate, scores, blocks, **kwargs):
    # LONG20的原L20及停止输入保持相同；其余档位用相同收益和选股函数报告。
    reporting = dict(candidate, family='regression') if candidate['family'] == 'ranking' else candidate
    return evaluate_checkpoint(reporting, scores, blocks, **kwargs)


def lane_name(side, q):
    return f'{side}:{q:g}'


class DailyAudit:
    """每折按原检查点归约，只保留各序列最佳均值的逐日OOF。"""
    def __init__(self, plan, folds):
        self.rows = {r['unit']['candidates'][0]['candidate_id']: r for r in plan}
        self.folds = {tuple(str(d) for d in f.validation_dates): f.fold_id for f in folds}
        self.calls = defaultdict(int)
        self.pending = defaultdict(dict)
        self.best = defaultdict(dict)
        self.lock = threading.Lock()

    def observe(self, candidate, blocks, result):
        identity = candidate['candidate_id']
        days = tuple(str(b.trade_date) for b in blocks)
        fold = self.folds[days]
        grid = checkpoints(candidate['learning_rate'], candidate['max_boost_round'])
        with self.lock:
            index = self.calls[identity, fold]
            iteration = grid[index]
            self.calls[identity, fold] += 1
            key = identity, iteration
            if fold in self.pending[key]:
                raise ContractError('检查点OOF折重复')
            self.pending[key][fold] = result
            if len(self.pending[key]) != len(self.folds):
                return
            daily = [r for f in self.folds.values() for r in self.pending[key][f][1] if r['subset'] == 'all']
            records = [r for f in self.folds.values() for r in self.pending[key][f][0] if r['subset'] == 'all']
            del self.pending[key]
            for side, q in LANES:
                values = [dict(date=r['date'], value=finite(r['value']), mid_L=finite(r['mid_L']))
                          for r in daily if r['strategy'] == side and r['q'] == q]
                if len({r['date'] for r in values}) != sum(map(len, self.folds)):
                    raise ContractError('最好检查点OOF日期有缺口或重复')
                score = metrics(merge_accumulators([r['total'] for r in records if r['strategy'] == side and r['q'] == q]))
                mean = score['mean_bp']
                if mean is None:
                    continue
                lane = lane_name(side, q)
                old = self.best[identity].get(lane)
                if old is None or mean > old['metrics']['mean_bp']:
                    old = dict(metrics=score, groups=[])
                    self.best[identity][lane] = old
                if mean != old['metrics']['mean_bp']:
                    continue
                signature = logical_hash(values)
                group = next((g for g in old['groups'] if g['daily_sha256'] == signature), None)
                if group is None:
                    group = dict(iterations=[], daily=values, daily_sha256=signature,
                                 mid_long_mean_bp=finite(np.nanmean([r['mid_L'] for r in values]) * 1e4))
                    old['groups'].append(group)
                group['iterations'].append(iteration)


def paired_best(lower, higher):
    output = []
    for left, right in itertools.product(lower['groups'], higher['groups']):
        a = {r['date']: r['value'] for r in left['daily']}
        b = {r['date']: r['value'] for r in right['daily']}
        if set(a) != set(b):
            raise ContractError('相邻学习率OOF日期不同')
        values = np.array([a[d] - b[d] for d in sorted(a) if a[d] is not None and b[d] is not None])
        se = newey_west_standard_error(values, 1)
        output.append(dict(lower_iterations=left['iterations'], higher_iterations=right['iterations'],
            days=len(values), difference_bp=finite(values.mean() * 1e4),
            nw_lag=1, nw_t=finite(values.mean() / se) if se > 0 else None))
    return output


def comparison_passes(pairs):
    passed = [r['nw_t'] is not None and r['nw_t'] > 2 for r in pairs]
    if passed and any(passed) != all(passed):
        raise ContractError('并列最好检查点产生不同阈值判定，须交用户决定')
    return bool(passed) and all(passed)


def analyze(rows):
    comparisons = []
    groups = defaultdict(list)
    for row in rows:
        groups[row['target'], row['tree'], row['horizon']].append(row)
    for key, cells in sorted(groups.items()):
        for lower, higher in zip(sorted(cells, key=lambda x: x['rate']), sorted(cells, key=lambda x: x['rate'])[1:]):
            for side, q in LANES:
                lane = lane_name(side, q)
                pairs = paired_best(lower['best'][lane], higher['best'][lane])
                comparisons.append(dict(target=key[0], tree=key[1], horizon=key[2],
                    lower_rate=lower['rate'], higher_rate=higher['rate'], lane=lane,
                    pairs=pairs, passes=comparison_passes(pairs)))
    primary = [r for r in comparisons if r['lane'] == 'L:0.2']
    long20 = [r for r in primary if r['target'] == 'LONG20' and r['lower_rate'] == .03 and r['higher_rate'] == .05]
    supplement = len(long20) == 2 and all(r['passes'] for r in long20)
    rules = []
    for low, high in zip(RATES, RATES[1:]):
        horizons = {}
        for horizon in ('morning', 'close'):
            cells = [r for r in primary if r['target'] != 'LONG20' and r['horizon'] == horizon
                     and r['lower_rate'] == low and r['higher_rate'] == high]
            horizons[horizon] = dict(observed=len(cells), wins=sum(r['passes'] for r in cells),
                winning_units=[r['target']+'-'+r['tree'] for r in cells if r['passes']])
        rules.append(dict(lower_rate=low, higher_rate=high, horizons=horizons,
            both_horizons_majority=all(r['observed'] == 6 and r['wins'] >= 4 for r in horizons.values())))
    best_rates = []
    for (target, tree, horizon), cells in sorted(groups.items()):
        maximum = max(r['best']['L:0.2']['metrics']['mean_bp'] for r in cells)
        best_rates.append(dict(target=target, tree=tree, horizon=horizon,
            rates=[r['rate'] for r in cells if r['best']['L:0.2']['metrics']['mean_bp'] == maximum],
            best_mean_bp=maximum))
    ranking, correlations = [], []
    for horizon in ('morning', 'close'):
        values = {}
        for rate in RATES:
            cells = [r for r in rows if r['horizon'] == horizon and r['target'] != 'LONG20' and r['rate'] == rate]
            if len(cells) != 6:
                continue
            series = pd.Series({r['target']+'-'+r['tree']: r['best']['L:0.2']['metrics']['mean_bp'] for r in cells})
            ranks = series.rank(ascending=False, method='average')
            values[rate] = ranks
            ranking.extend(dict(horizon=horizon, rate=rate, unit=k, rank=float(ranks[k]), mean_bp=float(v))
                           for k, v in series.items())
        for low, high in itertools.combinations(values, 2):
            left, right = values[low], values[high]
            correlations.append(dict(horizon=horizon, lower_rate=low, higher_rate=high,
                spearman=finite(left.corr(right)) if left.nunique()>1 and right.nunique()>1 else None))
    stopping = []
    for row in rows:
        best_iterations = sorted(i for g in row['best']['L:0.2']['groups'] for i in g['iterations'])
        after = {}
        for side, q in LANES:
            values = [m for c in row['checkpoint_curve'] if c['iteration'] > best_iterations[0]
                      for m in c['metrics'] if m['subset'] == 'all' and m['strategy'] == side and m['q'] == q]
            stats = {}
            for field in ('mean_bp', 'sharpe'):
                numbers = [v[field] for v in values if v[field] is not None]
                stats[field] = dict(n=len(numbers), minimum=min(numbers) if numbers else None,
                    maximum=max(numbers) if numbers else None, std=finite(np.std(numbers)) if numbers else None,
                    range=max(numbers)-min(numbers) if numbers else None)
            after[lane_name(side, q)] = stats
        stopping.append(dict(id=row['id'], ceiling=row['ceiling'], stopped_iteration=row['stopped_iteration'],
            stop_reason=row['stop_reason'], primary_best_iterations=best_iterations,
            primary_best_ceiling_fractions=[i/row['ceiling'] for i in best_iterations],
            post_first_primary_best_variation=after))
    return dict(paired_comparisons=comparisons, rule1=rules, rule2_best_rates=best_rates,
                rule3_rankings=ranking, rule3_spearman=correlations,
                d8=stopping, long20_supplement_required=supplement, nw_lag=1, primary_lane='L:0.2')


def other_computations(*, task=TASK):
    unexpected = []
    own = str(queue.scope_path()).removeprefix('/sys/fs/cgroup')
    for p in psutil.process_iter(['pid', 'uids', 'cmdline', 'cwd']):
        try:
            if p.info['uids'].real != os.getuid() or p.pid == os.getpid():
                continue
            args = p.info['cmdline'] or []
            if not args or not Path(args[0]).name.startswith(('python', 'mysql', 'lightgbm')):
                continue
            cg = Path(f'/proc/{p.pid}/cgroup').read_text()
            if own in cg:
                continue
            if task in args:
                continue
            if (any(task in a for a in args) and
                    any(Path(a).name in ('run_guarded.py', 'run_guarded_request.py') for a in args)):
                continue
            ticks = p.cpu_times()
            unexpected.append(dict(pid=p.pid, command=args, cwd=p.info['cwd'],
                created=p.create_time(), cpu_seconds=ticks.user+ticks.system))
        except (psutil.NoSuchProcess, FileNotFoundError):
            continue
        except psutil.AccessDenied as error:
            raise ContractError('其他研究进程无法核对') from error
    return unexpected


class ExternalActivity:
    """未知stdin巡检先记录；复用U7的外部CPU门，持续未知进程保守停止。"""
    def __init__(self):
        self.previous = {}

    def observe(self, processes, now):
        current, decisions = {}, []
        for row in processes:
            key = (row['pid'], row['created'])
            args = row['command']
            stdin_python = Path(args[0]).name.startswith('python') and args[1:] == ['-']
            prior = self.previous.get(key)
            first = prior['first'] if prior else now
            interval = now-prior['time'] if prior else 0
            delta = max(0., row['cpu_seconds']-prior['cpu']) if prior else 0.
            cores = delta/interval if interval > 0 else 0.
            stop = not stdin_python or cores > .5 or now-first >= 30
            decisions.append(dict(**row, observed_seconds=now-first, interval_seconds=interval,
                interval_cpu_seconds=delta, effective_cores=cores, stop=stop,
                classification=('external_program' if not stdin_python else
                    'external_cpu' if cores > .5 else
                    'unresolved_stdin' if stop else 'pending_stdin')))
            current[key] = dict(first=first, time=now, cpu=row['cpu_seconds'])
        self.previous = current
        return decisions


class V4Monitor(queue.Monitor):
    def watch(self):
        activity = ExternalActivity()
        try:
            while not self.stop.wait(5):
                decisions = activity.observe(other_computations(), time.monotonic())
                if decisions:
                    with (queue.CONTROL/'external-observations.jsonl').open('a') as stream:
                        stream.write(json.dumps(dict(utc=datetime.now(timezone.utc).isoformat(),
                            processes=decisions), ensure_ascii=False)+'\n')
                stopped = [row for row in decisions if row['stop']]
                if stopped:
                    self.error = 'wangly出现外部程序、CPU重叠或持续未辨明的stdin进程'
                    durable_json(queue.CONTROL/'external-stop.json', dict(reason=self.error, processes=stopped))
                if int((self.group/'memory.current').read_text()) >= 80 << 30:
                    self.error = 'V4达到80GiB主动停止线'
                if time.monotonic() - self.last >= 60:
                    self.sample()
        except BaseException as error:
            self.error = f'V4监控失效：{type(error).__name__}: {error}'


def publish_json(name, document):
    with _PUBLICATION_LOCK:
        return _publish_json(name, document)


def _publish_json(name, document):
    encoded = (json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+'\n').encode()
    retained = 0
    for p in CONTROL.rglob('*'):
        try:
            if p.is_file(): retained += p.stat().st_size
        except FileNotFoundError:
            pass
    path, target = CONTROL/name, OUTPUT/name
    if retained + (0 if path.exists() else len(encoded)) > CONTROL_LIMIT:
        raise ContractError('V4控制目录超预算')
    immutable_json(path, document)
    digest = sha256(path)
    pub = ObjectPublication.for_path(target)
    if client('wangly').absent(target.relative_to('/home/wangly/hdd-store').as_posix()):
        pub.upload(path, target)
    if pub.readback_sha256(target) != digest:
        raise ContractError('V4签收对象内容不同')
    return dict(path=str(target), sha256=digest, bytes=path.stat().st_size)


def validate_unit(value, row, study):
    candidate = row['unit']['candidates'][0]
    grid = checkpoints(candidate['learning_rate'], candidate['max_boost_round'])
    stopped = value['stopped_iteration']
    if (value['study_hash'] != study or value['id'] != row['id'] or value['censored']
            or value['status'] != 'development_complete' or stopped not in grid
            or [c['iteration'] for c in value['checkpoint_curve']] != [i for i in grid if i <= stopped]):
        raise ContractError('已签收V4单元身份或检查点不同')
    if set(value['best']) != {lane_name(s,q) for s,q in LANES}:
        raise ContractError('V4最好检查点缺报告序列')
    stopper = CohortStopper(candidate['learning_rate'], tracked_lanes(candidate))
    seen = False
    for point in value['checkpoint_curve']:
        if seen:
            raise ContractError('V4共同停止后仍有检查点')
        scores = {(m['strategy'],m['q']):m for m in point['metrics']
                  if m['subset']=='all' and (m['strategy'],m['q']) in stopper.lanes}
        seen = stopper.update(point['iteration'], scores)
    if ((value['stop_reason']=='complete_oof_patience') != seen
            or not seen and (value['stop_reason']!='round_ceiling' or stopped!=grid[-1])):
        raise ContractError('V4停止状态与M10不同')
    for best in value['best'].values():
        for group in best['groups']:
            if logical_hash(group['daily']) != group['daily_sha256']:
                raise ContractError('V4最好OOF内容损坏')
            if not set(group['iterations']) <= set(grid) or any(i > stopped for i in group['iterations']):
                raise ContractError('V4最好检查点超出实际路径')


def recover_units(plan, study):
    selected, artifacts = {}, {}
    for row in plan:
        name = 'units/'+row['id']+'.json'; target = OUTPUT/name
        receipt_name = 'receipts/'+row['id']+'.json'; receipt_path = OUTPUT/receipt_name
        storage = client('wangly')
        if storage.absent(receipt_path.relative_to('/home/wangly/hdd-store').as_posix()):
            if storage.absent(target.relative_to('/home/wangly/hdd-store').as_posix()):
                continue
            local = CONTROL/name
            if not local.is_file():
                raise ContractError('未签收单元没有可校验的原控制副本')
            value = read_json(target, sha256(local))
            validate_unit(value, row, study)
            artifact = dict(path=str(target), sha256=sha256(local), bytes=local.stat().st_size)
            receipt = publish_json(receipt_name, dict(id=row['id'], study_hash=study, artifact=artifact))
        else:
            bound, digest = ObjectPublication.for_path(receipt_path).read_json(receipt_path, with_sha256=True)
            if bound['id'] != row['id'] or bound['study_hash'] != study or bound['artifact']['path'] != str(target):
                raise ContractError('V4日收据身份不同')
            artifact = bound['artifact']; value = read_json(target, artifact['sha256'])
            validate_unit(value, row, study)
            receipt = dict(path=str(receipt_path), sha256=digest)
        selected[row['id']] = value; artifacts[row['id']] = dict(**artifact, receipt=receipt)
    return selected, artifacts


def prepare(contract, *, full_development=False, fold_ids=None, horizons=None, workers=8,
            append_day=None, added_columns=()):
    collection = read_json(V3/'collection.json', COLLECTION_SHA)
    if not collection['complete'] or collection['contract_publication']:
        raise ContractError('不是已接受的V3标签集合')
    features = read_json(Path(collection['feature_source']['path']), collection['feature_source']['sha256'])
    dates = collection['development']
    calendar_folds = contract.folds(dates)
    folds = list(calendar_folds) if full_development else [calendar_folds[i] for i in FIVE]
    if not full_development and [f.month_id for f in folds] != ['2024-09', '2024-12', '2025-03', '2025-06', '2025-09']:
        raise ContractError('V4验证月份不同')
    if fold_ids is not None:
        folds = [fold for fold in folds if fold.fold_id in fold_ids]
        if not folds or {fold.fold_id for fold in folds} != set(fold_ids):
            raise ContractError('验证折不在冻结日历内')
        required = {str(d) for fold in folds for d in (*fold.train_dates, *fold.validation_dates)}
        dates = [day for day in dates if day in required]
    by_feature = {r['date']: r for r in features['days']}
    by_label = {r['date']: r for r in collection['days']}
    available = ('morning', 'close', 'm10') if full_development else ('morning', 'close')
    if horizons is not None and (not horizons or not set(horizons) <= set(available)):
        raise ContractError('验证周期不在冻结合同内')
    data = {h: {} for h in available if horizons is None or h in horizons}
    primary = next(iter(data))
    pool_counts = {h: {} for h in data}
    def one(day):
        if day not in dates or day > '2025-09-30':
            raise ContractError('V4禁止读取test载荷')
        fr = by_feature[day]['artifacts']['features']
        panel = sources.read_frame(dict(fr, path=fr.get('persistent_path', fr['path'])))
        blocks, day_counts = {}, {}
        for horizon in data:
            labels = sources.read_frame(by_label[day]['artifacts'][horizon])
            if not labels.date.eq(day).all() or not labels.horizon.eq(horizon).all():
                raise ContractError('标签日期或周期不同')
            blocks[horizon] = day_block(panel, labels, features['columns'])
            if full_development:
                keys = ['new_listing', 'delisting']
                flags = labels.set_index('code')[keys]
                eligible = flags.reindex(blocks[horizon].stock_codes)
                if not eligible.isin([True, False]).all().all():
                    raise ContractError('可选股的S7参考状态缺失')
                blocks[horizon] = replace(blocks[horizon], security_flags={
                    k: eligible[k].to_numpy(bool) for k in keys})
                day_counts[horizon] = dict(stocks=len(labels), eligible=len(eligible),
                    **{k: int(flags[k].eq(True).sum()) for k in keys},
                    missing_reference=int(flags.isna().any(axis=1).sum()))
        left = blocks[primary]
        matrix = left.features
        if append_day is not None:
            extended = append_day(panel)
            if list(extended.columns) != [*panel.columns, *added_columns] or not extended[panel.columns].equals(panel):
                raise ContractError('新增列改变原始因子键或数值')
            added = extended.set_index('code').loc[left.stock_codes, list(added_columns)].to_numpy(dtype=np.float64)
            matrix = np.column_stack((left.features, added))
            np.testing.assert_array_equal(matrix[:, :left.features.shape[1]].view(np.uint64),
                                          left.features.view(np.uint64))
        for horizon, right in blocks.items():
            if not np.array_equal(left.stock_codes, right.stock_codes):
                raise ContractError('周期入场池不同')
            if horizon != primary:
                np.testing.assert_array_equal(left.features, right.features)
            if horizon != primary or append_day is not None:
                blocks[horizon] = replace(right, features=matrix)
        return day, blocks, day_counts
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for day, blocks, counts in pool.map(one, dates):
            for horizon, block in blocks.items():
                data[horizon][day] = block
                if full_development:
                    pool_counts[horizon][day] = counts[horizon]
    source = dict(collection_sha256=COLLECTION_SHA, feature_source=collection['feature_source'],
                  development_dates=dates, validation_dates=[str(d) for f in folds for d in f.validation_dates],
                  columns=[*features['columns'], *added_columns], test_payloads_read=0, sql_queries=0,
                  feature_bytes=sum(b.features.nbytes for b in data[primary].values()))
    if full_development:
        source['s7_pool_counts'] = pool_counts
    return data, folds, source


def prepare_subsets(folds):
    old = read_json(sources.OUTPUT/'inputs.json',
                    '58d62d684e50c19cef59b1a6bb043905b081196842b56f075fefdcc1ca0a0b2c')
    bound = old['constituents']
    snapshots = sources.read_frame(dict(bound, path=bound.get('persistent_path', bound['path'])))
    days = [d for f in folds for d in f.validation_dates]
    return {label:{str(d):index_members(snapshots,d,index) for d in days}
            for label,index in (('zz500','000905.XSHG'),('zz1000','000852.XSHG'))}, bound


def authorize_round(round_id, resume_stop_sha, release_notice_at):
    stop = CONTROL/'operator-stop.json'
    if not stop.exists() or round_id != AUTHORIZED_ROUND or resume_stop_sha != sha256(stop):
        raise ContractError('V4已有停止记录，续跑必须绑定本次授权及原停止记录SHA')
    if not release_notice_at:
        raise ContractError('V4缺少F释放通知')
    root = CONTROL/'rounds'/round_id
    root.mkdir(parents=True, exist_ok=True)
    immutable_json(root/'authorization.json', dict(round_id=round_id, operator_stop_sha256=resume_stop_sha,
        release_notice_at=release_notice_at, plan_revision='b158b760',
        authorization_thread='01a1a715-2330-71c1-b3e5-bcdf1e523dd5'))
    return root


def hard_limit_stop(root, budget, study, selected, expected, group):
    try:
        resource = {}
        for name in ('cpu.stat', 'memory.current', 'memory.peak', 'memory.events', 'memory.swap.current'):
            try:
                resource[name] = (group/name).read_text()
            except OSError as error:
                resource[name] = dict(error=str(error))
        durable_json(root/'stop.json', dict(reason='round_ten_hour_hard_limit',
            elapsed_seconds=budget.elapsed(), completed=sorted(selected),
            remaining=[r['id'] for r in expected if r['id'] not in selected],
            study_hash=study, resource=resource))
    finally:
        os.kill(os.getpid(), signal.SIGTERM)


def run(revision, *, round_id=None, resume_stop_sha=None, release_notice_at=None):
    if os.getuid() != 1007 or subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip() != revision:
        raise ContractError('V4账户或版本不同')
    round_root = authorize_round(round_id, resume_stop_sha, release_notice_at)
    frozen_study = json.loads((CONTROL/'plan.json').read_text())['study_hash']
    budget = RoundBudget(round_root, frozen_study, release_notice_at,
        started_epoch=float(os.environ['SIRUI_V4_ROUND_STARTED_EPOCH'])
        if 'SIRUI_V4_ROUND_STARTED_EPOCH' in os.environ else None)
    if (round_root/'projection.json').exists() and not json.loads((round_root/'projection.json').read_text())['admitted']:
        raise ContractError('V4已知分层代理越线，不启动恢复轮')
    import lightgbm as lgb
    if sha256(lgb.basic._LIB._name) != LIBRARY_SHA:
        raise ContractError('原LightGBM动态库不同')
    CONTROL.mkdir(exist_ok=True); (HOT/'reads').mkdir(parents=True, exist_ok=True)
    sources.HOT = HOT; queue.CONTROL = round_root
    pa.set_cpu_count(1); pa.set_io_thread_count(1)
    other = other_computations()
    if other:
        durable_json(CONTROL/'preflight-stop.json', dict(processes=other))
        raise ContractError('启动前存在其他计算任务，不启动V4')
    group = queue.scope_path()
    cpu_quota, cpu_period = map(int, (group/'cpu.max').read_text().split())
    if (cpu_quota != 16*cpu_period or int((group/'memory.max').read_text()) != 100 << 30
            or int((group/'memory.swap.max').read_text()) != 0):
        raise ContractError('V4实际guard资源与16槽安排不同')
    account = client('wangly').account()
    floor = 494517538071 + PERSISTENT_LIMIT
    if max(account['size'] + PERSISTENT_LIMIT, floor) > account['details']['quota']['quota']:
        raise ContractError('V4 S3容量准入未通过')
    quota = subprocess.check_output(['quota', '-w'], text=True, stderr=subprocess.DEVNULL)
    q = next(line.split() for line in quota.splitlines() if '/dev/' in line)
    if (int(q[3])-int(q[1]))*1024 < (1 << 30) + CONTROL_LIMIT:
        raise ContractError('V4个人系统盘余量不足')
    durable_json(round_root/('admission-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'.json'), dict(revision=revision, account=account,
        projected_bytes=max(account['size'] + PERSISTENT_LIMIT, floor), quota=quota,
        cpu_slots=16, guard_memory_bytes=100 << 30, active_stop_bytes=80 << 30,
        persistent_limit=PERSISTENT_LIMIT, control_limit=CONTROL_LIMIT, hot_limit=HOT_LIMIT,
        allowed_other_scopes=[], interpreter=sys.executable, library_sha256=LIBRARY_SHA,
        dependency_versions={name:__import__('importlib.metadata',fromlist=['version']).version(name)
                             for name in ('numpy','pandas','pyarrow','lightgbm')},
        environment_lock_sha256=sha256(REPO/'requirements/server-py314.lock'),
        arrow_threads=dict(cpu=pa.cpu_count(),io=pa.io_thread_count())))
    contract = load_contract(); plan = catalog(contract)
    science = dict(collection_sha256=COLLECTION_SHA, contract_hash=contract.contract_hash(),
        plan=plan, fold_indices=FIVE, primary_lane='L:0.2', nw_lag=1,
        code={name: __import__('hashlib').sha256(inspect.getsource(value).encode()).hexdigest()
              for name, value in [('catalog', catalog), ('evaluation', report_evaluation), ('audit', DailyAudit)]})
    study = logical_hash(science)
    if study != frozen_study:
        raise ContractError('V4冻结研究身份不同')
    plan_doc = dict(science=science, study_hash=study, execution_revision=revision)
    if (CONTROL/'plan.json').exists():
        original = json.loads((CONTROL/'plan.json').read_text())
        if original['study_hash'] != study or original['science'] != json.loads(json.dumps(science)):
            raise ContractError('冻结研究清单不同')
        plan_doc = original
    plan_record = publish_json('plan.json', plan_doc)
    selected, artifacts = recover_units([*plan, *catalog(contract, supplement=True)], study)
    prefix = 'rounds/'+round_id+'/'
    result_path = OUTPUT/(prefix+'results.json')
    if not client('wangly').absent(result_path.relative_to('/home/wangly/hdd-store').as_posix()):
        existing, digest = ObjectPublication.for_path(result_path).read_json(result_path, with_sha256=True)
        if existing['study_hash'] != study or {r['path'] for r in existing['units']} != {r['path'] for r in artifacts.values()}:
            raise ContractError('已完成V4集合与单元收据不同')
        sources.emit('v4_already_finished', status=existing['status'], sha256=digest, completed=len(selected))
        return
    inherited_path = round_root/'inherited-units.json'
    if not inherited_path.exists():
        immutable_json(inherited_path, sorted(selected))
    inherited = set(json.loads(inherited_path.read_text()))
    if not inherited <= set(selected):
        raise ContractError('V4本轮继承的签收单元出现缺口')
    monitor = V4Monitor(); monitor.completed = len(selected); monitor.sample(); monitor.thread.start()
    gate_box = {}
    gate_path = round_root/'projection.json'
    if gate_path.exists():
        gate_box.update(json.loads(gate_path.read_text()))
    finished_units = threading.Event()
    expected = list(plan)
    def hard_stop():
        if finished_units.is_set():
            return
        hard_limit_stop(round_root, budget, study, selected, expected, monitor.group)
    timer = ActiveTimer(LIMIT-budget.elapsed(), hard_stop, clock=budget.elapsed)
    timer.start()
    cache = None
    started = time.monotonic()
    try:
        data, folds, source = prepare(contract)
        subsets, component_source = prepare_subsets(folds)
        source['constituents'] = component_source
        preparation = time.monotonic()-started
        input_record = publish_json('inputs.json', dict(study_hash=study, **source))
        audit = DailyAudit([*plan, *catalog(contract, supplement=True)], folds)
        cache = DatasetCache(HOT/'bins', study, budget_bytes=4 << 30, entry_limit=2 << 30,
                             bin_threads=1, temporary_root=HOT, temporary_budget=HOT_LIMIT)
        cache.check_fields = restore_current_weights
        cpu = defaultdict(lambda: defaultdict(float)); lock = threading.Lock()
        pending_ids = [r['id'] for r in plan if r['id'] not in selected]
        meter = DispatchMeter(pending_ids[:8], budget, monitor.read_cpu)
        class AccountedPath(NativePath):
            def __init__(self, c, candidate, *args, **kwargs):
                self.identity = candidate['candidate_id']; before = time.thread_time()
                kwargs['memory_limit'] = 80 << 30
                super().__init__(c, candidate, *args, **kwargs)
                from algobench.ml.open5m_330_ranking import assert_effective_identity, effective_parameters
                assert_effective_identity(c.science, self.spec, self.booster)
                actual = effective_parameters(self.booster)
                for field in ('seed','data_random_seed','feature_fraction_seed','bagging_seed','num_threads'):
                    if actual.get(field) != self.spec.parameters[field]:
                        raise ContractError('V4原生模型参数回读不同：'+field)
                with lock: cpu[self.identity]['native_initialization'] += time.thread_time()-before
            def advance(self, iteration):
                before = time.thread_time(); value = super().advance(iteration)
                with lock: cpu[self.identity]['native_advance_and_prediction'] += time.thread_time()-before
                return value
        def event(kind, **fields):
            meter.event(kind, **fields)
            if kind == 'evaluation_process':
                with lock: cpu[fields['candidate_id']]['evaluation_process'] += fields['cpu']
        def observed(*args):
            if args[2] == 'round':
                with monitor.lock: monitor.rounds += 1
            monitor.check()
            budget.check()
        def complete(job, result, states):
            if result['censored']:
                raise ContractError('V4单元未自然停止')
            identity = job['unit']['candidates'][0]['candidate_id']
            row = job['registered']
            curve = [dict(iteration=c['iteration'], metrics=[{k:r[k] for k in
                ('subset', 'strategy', 'q', 'days', 'mean_bp', 'sharpe', 't')}
                for r in c['metrics'] if (r['strategy'], r['q']) in LANES]) for c in result['checkpoint_curve']]
            report = {k:v for k,v in result.items() if k not in ('records', 'checkpoint_curve', 'cpu_seconds', 'effective_cores')}
            report.update({k:row[k] for k in ('id', 'target', 'tree', 'horizon', 'rate')},
                study_hash=study, revision=revision, checkpoint_curve=curve, best=audit.best[identity],
                ceiling=job['unit']['candidates'][0]['max_boost_round'], cpu_components=dict(cpu[identity]))
            report['cpu_seconds'] = sum(cpu[identity].values()) + result['cohort_thread_cpu_seconds']
            report['cpu_boundary'] = 'native model worker threads + evaluation process + cohort coordinating thread; shared input/publication excluded'
            validate_unit(report, row, study)
            artifact = publish_json('units/'+row['id']+'.json', report)
            receipt = publish_json('receipts/'+row['id']+'.json',
                                   dict(id=row['id'], study_hash=study, artifact=artifact))
            with lock:
                selected[row['id']] = report; artifacts[row['id']] = dict(**artifact, receipt=receipt)
                monitor.completed = len(selected)
                durable_json(round_root/'progress.json', dict(study_hash=study, completed=sorted(selected),
                    inherited=sorted(inherited), new_completed=len(set(selected)-inherited),
                    expected_base_units=54, elapsed_seconds=budget.elapsed(),
                    utc=datetime.now(timezone.utc).isoformat()))
                if len(set(selected)-inherited) >= 6 and not gate_box:
                    measured = meter.measurement()
                    gate_box.update(study_hash=study, dispatch_measurement=measured,
                        **projection(plan, list(selected.values()), budget.elapsed(), measured['effective_cores']))
                    publish_json(prefix+'projection.json', gate_box)
                    if not gate_box['admitted']:
                        monitor.error = 'V4分层代理外推超过10小时'
                        durable_json(round_root/'stop.json', dict(reason=monitor.error, projection=gate_box,
                            completed=sorted(selected), remaining=[r['id'] for r in plan if r['id'] not in selected]))
                        raise ContractError(monitor.error)
            sources.emit('v4_unit', id=row['id'], iteration=result['stopped_iteration'], cpu_seconds=report['cpu_seconds'])
        def batch(rows):
            jobs = [dict(id=r['id'], unit=r['unit'], folds=folds, registered=r,
                block_for=lambda d,h=r['horizon']: data[h][str(d)], manifest_hash=study,
                subsets=subsets) for r in rows if r['id'] not in selected]
            if not jobs: return
            run_cohort_queue(contract, jobs, workers=16, cohort_window=min(8, len(jobs)),
                path_factory=AccountedPath, dataset_cache=cache, evaluation_workers=8,
                evaluation_function=report_evaluation, evaluation_observer=audit.observe,
                observer=observed, event=event, on_complete=complete)
        batch(plan)
        result = analyze([selected[r['id']] for r in plan])
        publish_json('supplement-decision.json', dict(study_hash=study, **result))
        if result['long20_supplement_required']:
            supplement = catalog(contract, supplement=True)
            expected.extend(supplement)
            measured = meter.measurement()
            conditional = projection([*plan, *supplement], list(selected.values()),
                                     budget.elapsed(), measured['effective_cores'])
            publish_json(prefix+'conditional-projection.json', dict(study_hash=study, **conditional))
            if not conditional['admitted']:
                durable_json(round_root/'stop.json', dict(reason='conditional_projection_exceeds_ten_hours',
                    projection=conditional, completed=sorted(selected)))
                status = 'conditional_projection_exceeds_ten_hours'
            else:
                batch(supplement); status = 'study_complete'
        else:
            status = 'study_complete'
        finished_units.set(); timer.cancel()
        analysis = analyze(list(selected.values()))
        resource = monitor.finish()
        finished = publish_json(prefix+'results.json', dict(status=status, study_hash=study,
            execution_revision=revision, collection_sha256=COLLECTION_SHA, plan=plan_record, inputs=input_record,
            projection=gate_box, units=[artifacts[k] for k in sorted(artifacts)], analysis=analysis,
            resources=resource, cache=cache.summary(), business_wall_seconds=budget.elapsed(),
            inherited_units=sorted(inherited), round_id=round_id,
            test_payloads_read=0, sql_queries=0, models_persisted=0, training_after_v4=False))
        sources.emit('v4_finished', status=status, completed=len(selected), result=finished)
    except BaseException:
        durable_json(round_root/('failure-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'.json'),
                     dict(revision=revision, traceback=traceback.format_exc(), completed=sorted(selected)))
        raise
    finally:
        timer.cancel()
        monitor.stop.set(); monitor.thread.join(10)
        if cache is not None: cache.close()
        gc.collect()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--round-id', required=True)
    parser.add_argument('--resume-stop-sha', required=True)
    parser.add_argument('--release-notice-at', required=True)
    args = parser.parse_args(); run(args.revision, round_id=args.round_id,
        resume_stop_sha=args.resume_stop_sha, release_notice_at=args.release_notice_at)


if __name__ == '__main__':
    main()
