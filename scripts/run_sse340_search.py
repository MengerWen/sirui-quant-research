"""Execute the approved SSE340 B6 and D19 sequence under the account guard."""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import contextmanager
from functools import cached_property, partial
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pyarrow as pa

import finish_szse344_d19 as finish
import report_szse344_d19 as report
import run_szse344_d19 as d19
import run_szse344_w5 as w5
from select_szse344_d19 import source_payload
import sse340_search as selection
import sse340_sources as sources
from audit_sse340_reference import CONTROL as LABEL_CONTROL, OUTPUT as LABEL_OUTPUT, admission
from build_factor_result_collection import ObjectPublication
from cleanup_s3_retired_trials import client
from prepare_szse344_model_inputs import listing
from run_sse340_labels import H13_APPROVAL
from sse340_evaluation import bind, evaluate_report, evaluate_search, search_specs
from sse340_model_inputs import COMPONENTS_SHA, LABEL_SHA, MarketInputs
from algobench.durable_control import durable_json
from algobench.ml import szse344_search as shared_search, szse344_stage1 as shared_stage1
from algobench.ml.cohort_scheduler import EvaluationWorkers, run_cohort_queue
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.open5m_330_candidates import build_formal_candidates
from algobench.ml.szse344_contract import Szse344Contract
from algobench.ml.szse344_runtime import training_spec
from sirui_trading_window import active_monotonic


CONTROL = LABEL_CONTROL/'search'
OUTPUT = LABEL_OUTPUT/'search'
HOT = Path('/tmp/wenjie-sse340-search-20261109')
CLOSE_HOT = Path('/tmp/wenjie-sse340-close-20261109')
CLOSE_MANIFEST_SHA = 'db84d2a9a9a3a848b0342adff355ff4c7bdf9f02e1fc2abead4ae7f7211c83b4'
CLOSE_SELECTION_SHA = 'edee740eef237344fd21dec438eb48496d4dc7c95b7a3b9738d40aa6abebcbce'
CONTRACT_SHA = '6f5a200fa16331410f096851ffb5f62cf423818bf906546c898af5c15a29f426'
BASE_CONTRACT_HASH = '2d813985066d575f231032f8d25379eafcea45b88a2e9962ea668b16c4b21527'
LIMIT = 20*3600


class SearchContract(Szse344Contract):
    @cached_property
    def identity(self):
        policy = {name: w5.sha256(Path(__file__).with_name(name))
                  for name in ('sse340_evaluation.py', 'sse340_search.py')}
        return logical_hash(dict(config=self.config, policy=policy))

    def contract_hash(self):
        return self.identity


def load_contract(*, close_only=False):
    base = w5.load_contract(w5.V2_CONFIG)
    if not close_only and base.contract_hash() != BASE_CONTRACT_HASH:
        raise ContractError('已签收深市合同身份不同')
    contract = SearchContract(dict(base.config, schema_version='sse340_multih_v1', study_id='sse340_multih_v1',
        market='XSHG', feature_count=340, feature_sha256=sources.COLLECTION_SHA, label_sha256=LABEL_SHA,
        component_manifest_sha256=COMPONENTS_SHA, industry_manifest_sha256=report.INDUSTRY_SHA,
        base_contract_hash=BASE_CONTRACT_HASH, approval=H13_APPROVAL, return_basis='D20/D23/H12'), base.science)
    if close_only:
        # H14 inherits the signed search configuration. T2 tests the current
        # shared runtime against the signed original-seed accumulators.
        signed = sources.read_json(OUTPUT/'contract.json', CONTRACT_SHA)
        if signed['config'] != contract.config or signed['contract_hash'] != contract.contract_hash():
            raise ContractError('H14 的沪市科学合同不同')
    return contract


class Store(w5.first.Store):
    def __init__(self, root=OUTPUT, control=CONTROL/'published', hot=HOT):
        self.root, self.control, self.hot = root, control, hot
        self.objects = client('wenjie')
        self.publish_lock = threading.Lock()
        self.published_bytes = sum(row['bytes'] for row in listing(self.objects,
            root.relative_to(sources.MOUNT).as_posix()+'/'))
        self.control.mkdir(parents=True, exist_ok=True)
        (self.hot/'reads').mkdir(parents=True, exist_ok=True)

    def absent(self, path):
        return self.objects.absent(Path(path).relative_to(sources.MOUNT).as_posix())

    def optional(self, name):
        return None if self.absent(self.root/name) else self.read(name)


def training_units(manifest):
    if manifest['stage'] == 1:
        return shared_search.training_units(manifest)
    # H6 promotes one method, including an individual ranking head.
    return [dict(unit_id=logical_hash((manifest['horizon'], manifest['stage'],
                    manifest['input_hash'], (c['tree_id'], c['method_id'])))[:24],
                 method_id=c['method_id'], tree_id=c['tree_id'], candidates=[c])
            for c in manifest['candidates']]


verify_unit = bind(shared_stage1.verify_unit, summarize_development=bind(
    shared_search.summarize_development, training_units=training_units, strategy_specs=search_specs))
run_queue = partial(run_cohort_queue, evaluation_function=evaluate_search)
phase = bind(w5.Run.phase, verify_unit=verify_unit, run_cohort_queue=run_queue)
jobs_for = bind(w5.jobs_for, training_units=training_units)


def stage2_manifest(contract, first, method, trees, *, maximum):
    methods = list(contract.science.methods.method_candidates())
    candidates, skipped = [], []
    for row in build_formal_candidates(contract.science, trees, methods):
        if row['method_id'] != method:
            continue
        try:
            training_spec(contract, row, threads=1, maximum=maximum)
        except ContractError as exc:
            if row['family'] != 'ranking':
                raise
            skipped.append(dict(tree_id=row['tree_id'], reason=str(exc)))
            continue
        candidate = dict(row, horizon=first['horizon'])
        candidates.append(dict(candidate, candidate_id='sse340-'+logical_hash(
            (first['input_hash'], 2, candidate))[:24]))
    if len(candidates)+len(skipped) != len(trees) or not candidates:
        raise ContractError('第二段候选树覆盖不同')
    return dict(first, stage=2, candidates=candidates, skipped_trees=skipped,
                fold_indices=list(range(15)), parent_hash=logical_hash(first))


def candidate_results(manifest, results):
    output = {}
    for unit in training_units(manifest):
        result = results[unit['unit_id']]
        for idx, candidate in enumerate(unit['candidates']):
            name = 'paired-short-head' if idx else 'all'
            rows = [dict(row, subset='all') for row in result['records']
                    if (row['subset'], row['strategy'], row['q']) == (name, 'L', .05)]
            output[candidate['candidate_id']] = dict(unit_id=unit['unit_id'], records=rows)
    return output


def group(job):
    return job['unit']['tree_id'], job['unit']['candidates'][0]['family']


def projection(all_jobs, sampled_costs, elapsed, cpu, wall, *, completed=()):
    if not 0 < cpu <= 16.1*wall:
        raise ContractError('H10 缺少有效的 scope CPU 与业务时间')
    measured = defaultdict(list)
    by_horizon = defaultdict(list)
    for job in all_jobs:
        if job['id'] in sampled_costs:
            cost = sampled_costs[job['id']]
            measured[group(job)].append(cost['raw_cpu_seconds'])
            if cost['model_rounds']:
                by_horizon[job['unit']['candidates'][0]['horizon']].append(
                    cost['raw_cpu_seconds']/cost['model_rounds'])
    cores = cpu/wall
    remaining = sum(statistics.mean(measured[group(job)]) for job in all_jobs
                    if job['id'] not in completed and job['id'] not in sampled_costs) / cores
    round_cost = max(statistics.median(values) for values in by_horizon.values())
    # Each halving wave replays the earlier rounds. Fifteen folds and
    # 425-day refits carry a measured five-fold cost plus a row reserve.
    w5_rounds = 15*2*(31*50 + 16*100 + 8*150 + 4*200 + 2*1000)
    stage2 = w5_rounds*round_cost*1.1/cores
    selection_test = ((50*15*200 + 50*200*2)*round_cost*1.1/cores + 1200.)
    predicted = elapsed+remaining+stage2+selection_test
    return dict(sampled=len(sampled_costs), elapsed_seconds=elapsed, scope_cpu_seconds=cpu,
        measured_seconds=wall, effective_cores=cores, stage1_remaining_seconds=remaining,
        stage2_seconds=stage2, selection_test_seconds=selection_test, projected_seconds=predicted,
        rate_seconds_per_model_round=round_cost, admitted=predicted <= LIMIT)


class BusinessClock:
    def __init__(self, path, identity):
        self.path, self.identity = path, identity
        prior = json.loads(path.read_text()) if path.exists() else {}
        if prior and prior['contract_hash'] != identity:
            raise ContractError('业务时钟所属合同不同')
        self.prior = prior.get('active_seconds', 0.)
        self.start = active_monotonic()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.watch, daemon=True)

    def elapsed(self):
        return self.prior+active_monotonic()-self.start

    def save(self):
        durable_json(self.path, dict(contract_hash=self.identity, active_seconds=self.elapsed()))

    def watch(self):
        while not self.stop.wait(30):
            self.save()


@contextmanager
def meter(name, monitor):
    wall, cpu = active_monotonic(), monitor.read_cpu()
    try:
        yield
    finally:
        seconds, used = active_monotonic()-wall, monitor.read_cpu()-cpu
        result = dict(event='phase_resources', phase=name, active_seconds=seconds,
            scope_cpu_seconds=used, effective_cores=used/max(seconds, .001),
            scope_memory_peak_bytes=int((monitor.group/'memory.peak').read_text()))
        print(json.dumps(result), flush=True)


def run_first_stage(run, manifests, data, folds, store):
    jobs = {h: jobs_for(manifest, folds, data[h], None) for h, manifest in manifests.items()}
    for rows in jobs.values():
        for job in rows:
            run.ledger.candidates.update({c['candidate_id']: job['id'] for c in job['unit']['candidates']})
    groups = {h: defaultdict(list) for h in jobs}
    for h, rows in jobs.items():
        for job in rows:
            groups[h][group(job)].append(job)
    def stratified(rows):
        indexes = [0, len(rows)//2, len(rows)-1]
        return [rows[i] for i in indexes]

    sample = {h: [j for rows in groups[h].values() for j in stratified(rows)] for h in jobs}
    sampled_ids = {j['id'] for rows in sample.values() for j in rows}
    optimized = {h: [j for rows in groups[h].values()
                     for j in [j for j in rows if j['id'] not in sampled_ids][:2]] for h in jobs}
    all_jobs = [j for rows in jobs.values() for j in rows]
    caches = {h: {} for h in jobs}
    for name, cohort in [('speed', sample), ('speed-optimized', optimized)]:
        gate = store.optional(f'{name}.json')
        if name == 'speed-optimized':
            run.settings.update(cohort_window=6, bin_slots=8)
        before, cpu = run.elapsed(), run.monitor.read_cpu()
        costs = {}
        for h, rows in cohort.items():
            values, per_job = phase(run, f'{h}-{name}', manifests[h], rows, None)
            caches[h].update(values)
            costs.update(per_job)
        if gate is None:
            gate = projection(all_jobs, costs, run.elapsed(), run.monitor.read_cpu()-cpu,
                              run.elapsed()-before, completed={uid for values in caches.values() for uid in values})
            store.put(f'{name}.json', gate)
        print(json.dumps(dict(event=name, **gate)), flush=True)
        if gate['admitted']:
            break
    else:
        return None
    rankings = {}
    for h, manifest in manifests.items():
        remaining = [j for j in jobs[h] if j['id'] not in caches[h]]
        values, _ = phase(run, f'{h}-stage1', manifest, remaining, None)
        values.update(caches[h])
        ranking = selection.rank_methods(manifest, candidate_results(manifest, values))
        rankings[h] = dict(ranking=ranking, winner=selection.select_method(ranking))
        store.put(f'{h}-stage1-ranking.json', rankings[h])
    return rankings


def run_second_stage(run, manifest, data, folds, store):
    horizon = manifest['horizon']
    jobs = {job['id']: job for job in jobs_for(manifest, folds, data, None)}
    for uid, job in jobs.items():
        run.ledger.candidates[job['unit']['candidates'][0]['candidate_id']] = uid
    latest, references, active, halving = {}, {}, list(jobs), []
    for through in (*w5.ROUNDS, None):
        name = f'{horizon}-stage2-{through or "final"}'
        pending = []
        for uid in active:
            prefix = latest.get(uid)
            if prefix is None or prefix['status'] == 'development_checkpoint':
                pending.append(dict(jobs[uid], through=through, prefix=prefix))
        results, _ = phase(run, name, manifest, pending, through)
        latest.update(results)
        for uid in results:
            path = Path('phases')/name/(uid+'.json')
            receipt = store.read(path)
            references[uid] = dict(path=str(store.root/path), payload_path=receipt['path'],
                                   payload_sha256=receipt['sha256'], through=receipt['through'])
        if through is not None:
            step = selection.halve_l5({uid: latest[uid] for uid in active}, through)
            store.put(f'{name}-halving.json', step)
            halving.append(step)
            active = step['survivors']
    selected = selection.select_members({uid: dict(value, tree_id=jobs[uid]['unit']['tree_id'])
                                         for uid, value in latest.items()})
    for row in selected['members']:
        uid = row['unit_id']
        row.update(candidate=jobs[uid]['unit']['candidates'][0], source=references[uid],
                   halving_eliminated=uid not in active)
    return dict(**selected, halving=halving, source_receipts=references, last_survivors=active)


def leg_rows(daily):
    fields = ('date', 'subset', 'q', 'L', 'S', 'L_trades', 'S_trades', 'value')
    return [{key: None if isinstance(row[key], float) and not math.isfinite(row[key]) else row[key]
             for key in fields} for row in daily if row['strategy'] == 'A']


def score_report(blocks, scores, subsets, *, controls=None):
    legs = []

    def evaluate(*args, **kwargs):
        records, daily = evaluate_report(*args, **kwargs)
        legs.append(leg_rows(daily))
        return records, daily

    value = bind(report.score_report, evaluate_checkpoint=evaluate)(
        blocks, scores, subsets, controls=controls)
    value['metrics'] = [r for r in value['metrics'] if r['strategy'] in ('L', 'A')]
    value['daily_legs'] = dict(raw=legs[0], **({'neutralized': legs[1]} if controls else {}))
    return value


def finish_model(contract, members, store, cache, monitor, check, inputs, data, folds, receipt, revision,
                 *, control=CONTROL):
    horizons = tuple(h for h in w5.HORIZONS if members['members'][h])
    if not horizons:
        return
    days = [str(day) for fold in folds for day in fold.validation_dates]
    subsets = inputs.subsets(days)
    market = SimpleNamespace(HORIZONS=horizons, first=w5.first, W5TimeLimit=w5.W5TimeLimit,
        ObjectPublication=ObjectPublication, MEMORY_LINE=w5.MEMORY_LINE,
        v4=SimpleNamespace(prepare=lambda *a, **k: (data, folds, receipt),
            prepare_subsets=lambda _: (None, dict(sha256=COMPONENTS_SHA)),
            read_json=w5.v4.read_json, sources=SimpleNamespace(read_frame=inputs.read_frame),
            LIBRARY_SHA=w5.v4.LIBRARY_SHA))
    recover = bind(d19.recover, OUTPUT=store.root)
    member_jobs = bind(d19.member_jobs, w5=market)
    expected_replay_rows = lambda job: len(folds)*len(search_specs(job['unit']['candidates'][0]))

    def report_totals(job, states, scores):
        rows, daily = [], []
        for fold, blocks, _ in states:
            values, observations = evaluate_report({'family': 'regression'}, scores[fold.fold_id][0],
                                                   blocks, subsets=subsets)
            rows.extend(dict(r, fold_id=fold.fold_id, iteration=job['fixed_rounds'])
                        for r in values if r['strategy'] in ('L', 'A'))
            daily.extend(leg_rows(observations))
        return dict(records=rows, daily_legs=daily)

    train_oof = bind(d19.train_oof, w5=market, member_jobs=member_jobs, recover=recover,
                    run_cohort_queue=run_queue, HOT=store.hot, CONTROL=control, OUTPUT=store.root)
    with meter('T2', monitor):
        train_oof(contract, members, store, cache, monitor, check,
                  expected_replay_rows=expected_replay_rows, report_totals=report_totals)
    with meter('T3', monitor):
        development = store.optional('development.json')
        if development is None:
            runner = SimpleNamespace(member_jobs=member_jobs, SEEDS=d19.SEEDS)
            read_oof = bind(report.read_oof, w5=market)
            development = bind(report.development_report, w5=market, run=runner,
                read_oof=read_oof, industry_and_size=inputs.controls, score_report=score_report)(
                store, members, data, folds, subsets, check, expected_replay_rows=expected_replay_rows)
            store.put('development.json', development)
        elif development['members_hash'] != logical_hash(members):
            raise ContractError('Development 与冻结成员不同')
    with meter('T4', monitor):
        final_jobs = bind(finish.final_jobs, w5=market)
        runner = SimpleNamespace(recover=recover, fixed_cohort=d19.fixed_cohort)
        refit = bind(finish.final_refits, w5=market, run=runner, final_jobs=final_jobs,
            optional=lambda _, name: store.optional(name), run_cohort_queue=run_queue,
            HOT=store.hot, CONTROL=control, OUTPUT=store.root)
        frozen = refit(contract, members, store, cache, monitor, check, data,
                       receipt['development_dates'], revision)
    data.clear()
    frozen_hash = logical_hash(frozen)
    with meter('T5', monitor):
        previous = store.optional('test.json')
        if previous is not None:
            if previous['frozen_hash'] != frozen_hash:
                raise ContractError('已签收 test 与冻结模型身份不同')
            return
        store.put('test-inputs.json', dict(days=inputs.test_dates, end=inputs.test_end,
            frozen_hash=frozen_hash, factor=inputs.feature_ref, labels=inputs.label_ref,
            constituent_sha256=COMPONENTS_SHA, calendar_sha256=sources.CALENDAR_SHA))
        test_subsets = inputs.subsets(inputs.test_dates)
        controls = inputs.controls(inputs.test_dates)
        prepare_test = bind(finish.prepare_test, w5=SimpleNamespace(
            HORIZONS=horizons, v4=market.v4))
        report_market = SimpleNamespace(check_time=report.check_time, keys_for_blocks=report.keys_for_blocks,
            split_scores=report.split_scores, score_report=score_report)
        test_segment = bind(finish.test_segment, w5=market, report=report_market,
            optional=lambda _, name: store.optional(name), HOT=store.hot, CONTROL=control, OUTPUT=store.root,
            test_predictions=bind(finish.test_predictions, HOT=store.hot),
            EvaluationWorkers=partial(EvaluationWorkers, evaluator=evaluate_report))
        rows = []
        for segment, start, stop in finish.SEGMENTS:
            selected = [d for d in inputs.test_dates if start <= d <= (stop or inputs.test_end)]
            blocks = prepare_test(selected, inputs.feature_rows, inputs.labels, inputs.columns, check)
            for horizon in horizons:
                models = [r for r in frozen['models'] if r['horizon'] == horizon]
                if len(models) != 25:
                    raise ContractError('test 每周期须用 25 个冻结模型')
                row = test_segment(store, check, frozen_hash, horizon, segment,
                    [day[horizon] for day in blocks], models, test_subsets, controls)
                rows.append(dict(row, models=[dict(m, metrics=[
                    r for r in m['metrics'] if r['strategy'] in ('L', 'A')]) for m in row['models']]))
        store.put('test.json', dict(status='complete', end=inputs.test_end, days=len(inputs.test_dates),
                                  frozen_hash=frozen_hash, controls=controls[2], rows=rows, training_calls=0))


def close_members(contract, folds, check):
    """Freeze H14 from the latest cumulative, signed payload of each H7 tree."""
    manifest = sources.read_json(OUTPUT/'close-stage2-manifest.json', CLOSE_MANIFEST_SHA)
    selection_record = sources.read_json(OUTPUT/'close-stage2-selection.json', CLOSE_SELECTION_SHA)
    contract_hash = contract.contract_hash()
    units = training_units(manifest)
    expected = {fold.fold_id: len(fold.validation_dates) for fold in folds}
    references = selection_record['source_receipts']
    if (manifest['contract_hash'] != contract_hash
            or manifest['horizon'] != 'close' or manifest['stage'] != 2
            or len(units) != 31 or len({u['tree_id'] for u in units}) != 31
            or {u['method_id'] for u in units} != {'R1-a0-full_hl120'}
            or set(references) != {u['unit_id'] for u in units}
            or len(expected) != 15 or sum(expected.values()) != 308):
        raise ContractError('H14 的已签收合同、候选或折覆盖不同')
    ranking = []
    for unit in units:
        check()
        uid = unit['unit_id']
        source = references[uid]
        value = source_payload(source)
        verify_unit(manifest, unit, value, expected, through=source['through'])
        point = best_close_checkpoint(value['records'])
        ranking.append(dict(**point, unit_id=uid, tree_id=unit['tree_id'],
            candidate=unit['candidates'][0], source=source,
            halving_eliminated=uid not in selection_record['last_survivors']))
    ranking.sort(key=lambda row: (-row['mean_bp'], row['tree_id']))
    return dict(schema='sse340-h14-members-v1', input_hash=LABEL_SHA, contract_hash=contract_hash,
        rule='H14', sharpe_threshold=None, seeds=list(d19.SEEDS), eligible=dict(morning=0, close=len(ranking)),
        members=dict(morning=[], close=ranking[:5]), close_ranking=ranking)


def best_close_checkpoint(records):
    point = min(selection.l5_points(records), key=lambda row: (-row['mean_bp'], row['iteration']))
    return dict(iteration=point['iteration'], mean_bp=point['mean_bp'], sharpe=point['sharpe'],
                days=point['days'], se_bp=selection.standard_errors(point)['mean_bp'])


def native_probe(run, contract, design, data, folds):
    first = design['manifests'][1]
    manifest = stage2_manifest(contract, first, 'R1-a0-full_no_decay', design['second_stage_trees'],
                               maximum=max(block.size for block in data['close'].values()))
    job = max(jobs_for(manifest, folds, data['close'], None),
              key=lambda j: (j['unit']['candidates'][0]['max_bin'],
                             j['unit']['candidates'][0]['num_leaves']))
    uid = job['id']
    run.ledger.candidates[job['unit']['candidates'][0]['candidate_id']] = uid
    first_prefix, _ = phase(run, 'native-50', manifest, [dict(job, through=50)], 50)
    continued, _ = phase(run, 'native-100', manifest,
                         [dict(job, through=100, prefix=first_prefix[uid])], 100)
    fixed = {k: v for k, v in job.items() if k != 'stopping_rule'}
    fixed.update(fixed_rounds=100, seed=d19.SEEDS[0])
    replayed, = run_queue(contract, [fixed], workers=16, evaluation_workers=8, **run.settings,
                         path_factory=run.ledger.path_factory(), dataset_cache=run.cache,
                         deadline=run.expired, event=run.ledger.event, runner=d19.fixed_cohort)
    replay_rows = d19.verify_replay(continued[uid]['records'], replayed['records'], 100)
    first_folds = [folds[i] for i in selection.FIVE]
    run.expected = {f.fold_id: len(f.validation_dates) for f in first_folds}
    pair = next(j for j in jobs_for(first, first_folds, data['close'], None)
                if len(j['unit']['candidates']) == 2)
    run.ledger.candidates.update({c['candidate_id']: pair['id'] for c in pair['unit']['candidates']})
    paired, _ = phase(run, 'native-paired-20', first, [dict(pair, through=20)], 20)
    for subset in ('all', 'paired-short-head'):
        selection.l5_points([dict(r, subset='all') for r in paired[pair['id']]['records']
                             if r['subset'] == subset])
    return dict(replay_rows=replay_rows, probe_tree=job['unit']['tree_id'],
                fold_count=len(folds), pair_fold_count=len(first_folds), native_rounds=100)


def main():
    import lightgbm as lgb

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase', choices=('probe', 'business', 'close-h14'), required=True)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if (os.getuid() != 1005 or Path.home() != Path('/home/wenjie') or revision != args.revision
            or subprocess.check_output(['git', 'branch', '--show-current'], text=True).strip() != 'main'
            or subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all'], text=True).strip()
            or subprocess.run(['git', 'merge-base', '--is-ancestor', revision, 'origin/main']).returncode):
        raise ContractError('沪市入口须使用 wenjie 已发布的清洁 main')
    library_sha = w5.sha256(lgb.basic._LIB._name)
    if os.environ.get('MALLOC_ARENA_MAX') != '2' or library_sha != w5.v4.LIBRARY_SHA:
        raise ContractError('原生库或分配器身份不同')
    close_only = args.phase == 'close-h14'
    hot, control = (CLOSE_HOT, CONTROL/'close-h14') if close_only else (HOT, CONTROL)
    for path in (hot, control):
        if any(p.is_symlink() for p in (path, *path.parents)) or path.exists() and path.stat().st_uid != os.getuid():
            raise ContractError('沪市热根或控制根边界不同')
        path.mkdir(mode=0o700, exist_ok=True)
    capacity = admission()
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    monitor = w5.queue.Monitor()
    scope_name = monitor.group.name
    w5.queue.CONTROL = control/'attempts'/scope_name
    w5.queue.CONTROL.mkdir(parents=True, exist_ok=True)
    quota, period = map(int, (monitor.group/'cpu.max').read_text().split())
    if (quota != 16*period or int((monitor.group/'memory.max').read_text()) != 100 << 30
            or int((monitor.group/'memory.swap.max').read_text()) != 0):
        raise ContractError('沪市搜索要求 16 核、100GiB、swap 0')
    contract = load_contract(close_only=close_only)
    probe_path = CONTROL/'probe-acceptance.json'
    clock = None
    started = active_monotonic()
    if args.phase == 'business':
        probe = json.loads(probe_path.read_text())
        if (probe['revision'] != revision or probe['contract_hash'] != contract.contract_hash()
                or probe['peak_bytes'] >= 80 << 30 or probe['active_seconds'] > 1800):
            raise ContractError('沪市原库准入身份不同')
        clock = BusinessClock(CONTROL/'business-clock.json', contract.contract_hash())
        clock.thread.start()

    def elapsed():
        return clock.elapsed() if clock else active_monotonic()-started

    def expired():
        monitor.check()
        return not close_only and elapsed() >= (LIMIT if clock else 1750)

    monitor.sample()
    monitor.thread.start()
    cache = w5.DatasetCache(hot/'bins', LABEL_SHA, budget_bytes=4 << 30,
                            bin_threads=8, temporary_root=hot, temporary_budget=8 << 30)
    cache.check_fields = w5.restore_current_weights
    try:
        with meter('inputs', monitor):
            inputs = MarketInputs(hot)
            data, folds, receipt = inputs.development(contract)
        if close_only:
            store = Store(OUTPUT/'close-h14', control/'published', hot)
            peak = int((monitor.group/'memory.peak').read_text())
            if peak+12*(1 << 30) >= w5.MEMORY_LINE:
                raise ContractError('沪市收盘含预留的内存准入未通过')
            store.put(Path('execution')/(scope_name+'.json'), dict(revision=revision,
                scope=scope_name, library_sha256=library_sha, interpreter=sys.executable,
                capacity=capacity, initial_peak_bytes=peak, dispatch_limit_bytes=w5.MEMORY_LINE))
            with meter('T1', monitor):
                members = close_members(contract, folds, monitor.check)
                store.put('members.json', members)
                print(json.dumps(dict(event='close_members_frozen',
                    member_hash=logical_hash(members), members=members['members']['close'])), flush=True)
            finish_model(contract, members, store, cache, monitor, expired, inputs, data, folds, receipt,
                         revision, control=control)
            done = dict(status='complete', member_hash=logical_hash(members), test_horizons=['close'])
            store.put('complete.json', done)
            print(json.dumps(dict(event='sse340_close_complete', **done)), flush=True)
            return 0
        design = selection.prepared_design(contract, sources.COLLECTION_SHA, LABEL_SHA, executable=True)
        ledger = w5.first.CpuLedger({}, monitor.check, resident_limit=60)
        settings = dict(cohort_window=3, bin_slots=8, fold_parallel=True)
        store = None if clock is None else Store()
        run = w5.Run(contract, monitor, ledger, cache, expired, elapsed, folds, store,
                     control=CONTROL, hot=HOT, settings=settings, capacity_check=admission)
        if clock is None:
            with meter('P2-native', monitor):
                proof = native_probe(run, contract, design, data, folds)
            peak = int((monitor.group/'memory.peak').read_text())
            if peak+12*(1<<30) >= 80*(1<<30):
                raise ContractError('沪市原生探针含预留的内存准入未通过')
            durable_json(probe_path, dict(**proof, revision=revision, contract_hash=contract.contract_hash(),
                active_seconds=elapsed(), peak_bytes=peak, capacity=capacity,
                library_sha256=library_sha, interpreter=sys.executable, feature_bytes=receipt['feature_bytes']))
            print(json.dumps(dict(event='native_probe_passed', **proof, peak_bytes=peak)), flush=True)
            return 0
        store.put('contract.json', dict(config=contract.config, contract_hash=contract.contract_hash(), design=design))
        store.put('inputs.json', receipt)
        store.put(Path('execution')/revision/(scope_name+'.json'),
                  dict(revision=revision, scope=scope_name, library_sha256=library_sha,
                       executable=sys.executable, capacity=capacity, probe=probe))
        first = {m['horizon']: m for m in design['manifests']}
        five = [folds[i] for i in selection.FIVE]
        run.expected = {f.fold_id: len(f.validation_dates) for f in five}
        run.settings['cohort_window'] = 4
        with meter('P3', monitor):
            ranked = run_first_stage(run, first, data, five, store)
        if ranked is None:
            print(json.dumps(dict(event='speed_gate_stop', active_seconds=elapsed())), flush=True)
            return 3
        run.expected = {f.fold_id: len(f.validation_dates) for f in folds}
        run.settings['cohort_window'] = 3
        selected = {}
        with meter('P4', monitor):
            for horizon in w5.HORIZONS:
                manifest = stage2_manifest(contract, first[horizon], ranked[horizon]['winner']['method_id'],
                    design['second_stage_trees'], maximum=max(b.size for b in data[horizon].values()))
                store.put(f'{horizon}-stage2-manifest.json', manifest)
                selected[horizon] = run_second_stage(run, manifest, data[horizon], folds, store)
                store.put(f'{horizon}-stage2-selection.json', selected[horizon])
        with meter('T1', monitor):
            members = dict(schema='sse340-d19-members-v1', input_hash=LABEL_SHA,
                contract_hash=contract.contract_hash(), sharpe_threshold=3., seeds=list(d19.SEEDS),
                eligible={h: row['eligible'] for h, row in selected.items()},
                members={h: row['members'] for h, row in selected.items()})
            store.put('members.json', members)
        finish_model(contract, members, store, cache, monitor, expired, inputs, data, folds, receipt, revision)
        done = dict(status='complete', member_hash=logical_hash(members),
                    active_seconds=elapsed(), eligible=members['eligible'],
                    test_horizons=[h for h in w5.HORIZONS if members['members'][h]])
        if store.optional('complete.json') is None:
            store.put('complete.json', done)
        print(json.dumps(dict(event='sse340_complete', **done)), flush=True)
        return 0
    finally:
        try:
            cache.close()
            monitor.finish()
        finally:
            if clock is not None:
                clock.stop.set()
                clock.thread.join()
                clock.save()


if __name__ == '__main__':
    raise SystemExit(main())
